import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class WorkspaceInstanceTests(unittest.TestCase):
    def test_source_command_uses_full_client_and_workspace_identity(self):
        from macroflow.execution.workspace_instance import workspace_command

        with patch.object(sys, 'executable', r'C:\Python313\python.exe'), \
                patch.object(Path, 'is_file', return_value=True):
            args, cwd, env = workspace_command('MacroFlowWorkspace-test', 'Default', 123)
        self.assertEqual(args[:3], [r'C:\Python313\pythonw.exe', '-m', 'macroflow.ui.app'])
        self.assertEqual(args[3:], ['--private-desktop', 'MacroFlowWorkspace-test', 'Default', '123'])
        self.assertTrue((Path(cwd) / 'src').is_dir())
        self.assertIn(str(Path(cwd) / 'src'), env['PYTHONPATH'])

    def test_frozen_command_uses_same_executable(self):
        from macroflow.execution.workspace_instance import workspace_command

        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, 'executable', r'C:\App\MacroFlow.exe'):
            args, _, _ = workspace_command('MacroFlowWorkspace-test', 'Default', 123)
        self.assertEqual(args[0], r'C:\App\MacroFlow.exe')
        self.assertNotIn('-m', args)

    def test_show_waits_for_companion_before_switch_and_reuses_it(self):
        from macroflow.services.private_desktop import PrivateDesktop

        desktop = Mock(name='desktop', name_property='MacroFlowWorkspace-test')
        desktop.name = 'MacroFlowWorkspace-test'
        desktop.prepare_workspace_home.return_value = 'Default'
        desktop.workspace_visible.return_value = True
        companion = Mock()
        with patch('macroflow.services.private_desktop.current_workspace', return_value=None), \
                patch('macroflow.services.private_desktop.BackgroundDesktop', return_value=desktop), \
                patch('macroflow.services.private_desktop.WorkspaceCompanion', return_value=companion):
            service = PrivateDesktop()
            order = Mock()
            order.attach_mock(companion.ensure_ready, 'ready')
            order.attach_mock(desktop.show, 'show')
            self.assertTrue(service.show())
            self.assertTrue(service.show())
            self.assertEqual([call[0] for call in order.mock_calls], ['ready', 'show', 'ready', 'show'])
            self.assertIs(service._companion, companion)
            service.close()
        companion.close.assert_called_once()

    def test_failed_companion_never_switches_desktop(self):
        from macroflow.services.private_desktop import PrivateDesktop

        desktop = Mock()
        with patch('macroflow.services.private_desktop.current_workspace', return_value=None), \
                patch('macroflow.services.private_desktop.BackgroundDesktop', return_value=desktop), \
                patch('macroflow.services.private_desktop.WorkspaceCompanion') as create:
            create.return_value.ensure_ready.side_effect = RuntimeError('启动失败')
            service = PrivateDesktop()
            with self.assertRaisesRegex(RuntimeError, '启动失败'):
                service.show()
            desktop.show.assert_not_called()
            service.close()

    def test_child_reuses_attached_workspace_without_starting_companion(self):
        from macroflow.services.private_desktop import PrivateDesktop

        session = Mock()
        session.desktop.workspace_visible.return_value = True
        with patch('macroflow.services.private_desktop.current_workspace', return_value=session), \
                patch('macroflow.services.private_desktop.BackgroundDesktop') as create, \
                patch('macroflow.services.private_desktop.WorkspaceCompanion') as spawn:
            service = PrivateDesktop()
            self.assertTrue(service.show())
            self.assertIs(service._desktop, session.desktop)
            create.assert_not_called()
            spawn.assert_not_called()
            service.close()


class WorkspaceLifecycleTests(unittest.TestCase):
    def setUp(self):
        from macroflow.execution.workspace_instance import WorkspaceCompanion
        import win32event

        self.native_events = [Mock(), Mock(), Mock()]
        self.enterContext(patch('win32event.CreateEvent', side_effect=self.native_events))
        self.enterContext(patch('win32event.ResetEvent'))
        self.signal = self.enterContext(patch('win32event.SetEvent'))
        self.wait_many = self.enterContext(patch('win32event.WaitForMultipleObjects',
                                                return_value=win32event.WAIT_OBJECT_0 + 1))
        self.wait = self.enterContext(patch('win32event.WaitForSingleObject',
                                           return_value=win32event.WAIT_OBJECT_0))
        self.desktop = Mock()
        self.desktop.name = 'MacroFlowWorkspace-test'
        self.process = self.desktop.start.return_value
        self.process.poll.return_value = None
        self.companion = WorkspaceCompanion(self.desktop, 'Default')
        self.enterContext(patch('macroflow.execution.workspace_instance.workspace_command',
                                return_value=(['pythonw.exe'], 'C:\\test', {})))

    def test_ready_live_process_is_reused_and_activation_requested(self):
        self.companion.ensure_ready()
        self.companion.ensure_ready()
        self.desktop.start.assert_called_once()
        self.assertEqual(self.signal.call_args_list[-1].args, (self.native_events[2],))
        self.companion.close()
        self.assertEqual(self.signal.call_args_list[-1].args, (self.native_events[1],))
        self.process.handle.Close.assert_called_once()
        for handle in self.native_events:
            handle.Close.assert_called_once()

    def test_ready_timeout_requests_graceful_stop_and_keeps_handles_for_retry(self):
        import win32event
        self.wait_many.return_value = win32event.WAIT_TIMEOUT
        with self.assertRaisesRegex(RuntimeError, '启动超时'):
            self.companion.ensure_ready()
        self.signal.assert_called_with(self.native_events[1])
        self.process.handle.Close.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, '正在退出'):
            self.companion.ensure_ready()
        self.companion.close()

    def test_process_exit_before_ready_releases_all_handles(self):
        import win32event
        self.wait_many.return_value = win32event.WAIT_OBJECT_0
        with self.assertRaisesRegex(RuntimeError, '启动失败'):
            self.companion.ensure_ready()
        self.process.handle.Close.assert_called_once()
        self.assertIsNone(self.companion.process)
        for handle in self.native_events:
            handle.Close.assert_called_once()

    def test_failed_native_launch_releases_event_handles(self):
        self.desktop.start.side_effect = OSError('denied')
        with self.assertRaises(OSError):
            self.companion.ensure_ready()
        for handle in self.native_events:
            handle.Close.assert_called_once()

    def test_slow_shutdown_keeps_process_and_can_finish_on_retry(self):
        import win32event
        self.companion.ensure_ready()
        self.wait.return_value = win32event.WAIT_TIMEOUT
        with self.assertRaisesRegex(RuntimeError, '正在退出'):
            self.companion.close()
        self.process.handle.Close.assert_not_called()
        self.process.poll.return_value = 0
        self.companion.close()
        self.process.handle.Close.assert_called_once()

    def test_exited_child_can_be_replaced_on_next_entry(self):
        self.companion.ensure_ready()
        self.process.poll.return_value = 0
        replacement_events = [Mock(), Mock(), Mock()]
        with patch('win32event.CreateEvent', side_effect=replacement_events):
            self.companion.ensure_ready()
        self.assertEqual(self.desktop.start.call_count, 2)
        for event in self.native_events:
            event.Close.assert_called_once()
        self.process.poll.return_value = 0
        self.companion.close()


class WorkspaceSessionTests(unittest.TestCase):
    def setUp(self):
        from macroflow.execution import workspace_instance
        self.module = workspace_instance
        self.borrowed = Mock()
        self.owner = Mock()
        self.events = [Mock(), Mock(), Mock()]
        self.enterContext(patch('win32api.GetCurrentThreadId', return_value=7))
        self.enterContext(patch('win32service.GetThreadDesktop', return_value=self.borrowed))
        self.enterContext(patch('win32service.GetUserObjectInformation', return_value='MacroFlowWorkspace-test'))
        self.enterContext(patch('win32api.OpenProcess', return_value=self.owner))
        self.enterContext(patch('win32event.OpenEvent', side_effect=self.events))
        self.attached = self.enterContext(patch('macroflow.execution.adventure_desktop.BackgroundDesktop.open_workspace'))
        self.wait = self.enterContext(patch('win32event.WaitForSingleObject', return_value=258))
        self.signal = self.enterContext(patch('win32event.SetEvent'))
        self.reset = self.enterContext(patch('win32event.ResetEvent'))

    def session(self):
        session = self.module.WorkspaceSession('MacroFlowWorkspace-test', 'Default', 123)
        self.addCleanup(session.close)
        return session

    def test_attaches_before_ui_and_never_closes_borrowed_thread_handle(self):
        session = self.session()
        self.borrowed.Detach.assert_called_once()
        self.borrowed.CloseDesktop.assert_not_called()
        self.attached.assert_called_once_with('MacroFlowWorkspace-test', 'Default')
        session.ready()
        self.signal.assert_called_once_with(self.events[0])

    def test_owner_exit_requests_normal_shutdown(self):
        session = self.session()
        self.wait.return_value = 0
        self.assertEqual(session.requested_action(), 'stop')

    def test_activation_signal_is_consumed_and_shutdown_has_priority(self):
        session = self.session()
        self.wait.side_effect = [258, 258, 0]
        self.assertEqual(session.requested_action(), 'activate')
        self.reset.assert_called_once_with(self.events[2])
        self.wait.side_effect = [258, 0]
        self.assertEqual(session.requested_action(), 'stop')

    def test_wrong_startup_desktop_is_rejected_before_attachment(self):
        with self.assertRaisesRegex(RuntimeError, '未在指定私有桌面'):
            self.module.WorkspaceSession('MacroFlowWorkspace-other', 'Default', 123)
        self.attached.assert_not_called()
        self.borrowed.Detach.assert_called_once()

    def test_close_returns_before_releasing_lifecycle_handles(self):
        session = self.session()
        session.desktop.close.side_effect = RuntimeError('return failed')
        with self.assertRaises(RuntimeError):
            session.close()
        self.owner.Close.assert_not_called()
        session.desktop.close.side_effect = None
        session.close()
        self.owner.Close.assert_called_once()
        for handle in self.events:
            handle.Close.assert_called_once()

    def test_internal_arguments_are_consumed_and_session_released(self):
        args = ['macroflow', '--private-desktop', 'MacroFlowWorkspace-test', 'Default', '123', '--new-script']
        with patch.object(self.module, '_session', None):
            session = self.module.prepare_workspace(args)
            self.assertIs(self.module.current_workspace(), session)
            self.assertEqual(args, ['macroflow', '--new-script'])
            self.module.release_workspace()
            self.assertIsNone(self.module.current_workspace())

    def test_incomplete_internal_arguments_are_rejected(self):
        with self.assertRaises(ValueError):
            self.module.prepare_workspace(['macroflow', '--private-desktop', 'one'])


class WorkspaceEntryTests(unittest.TestCase):
    def test_ready_signal_follows_full_window_show_and_startup_completion(self):
        from macroflow.ui.qt import app
        order = []
        application, progress, window, session = Mock(), Mock(), Mock(), Mock()
        application.exec.return_value = 0
        window.show.side_effect = lambda: order.append('window')
        progress.complete.side_effect = lambda stage: order.append(stage)
        progress.close.side_effect = lambda: order.append('progress-closed')
        session.ready.side_effect = lambda: order.append('signal')
        with patch.object(app.QApplication, 'instance', return_value=application), \
                patch.object(app, 'AppContext'), patch.object(app, 'apply_theme'), \
                patch.object(app, 'MainWindow', return_value=window), \
                patch.object(app, 'current_workspace', return_value=session):
            self.assertEqual(app.run(['macroflow'], startup=progress), 0)
        self.assertLess(order.index('window'), order.index('signal'))
        self.assertLess(order.index('ready'), order.index('signal'))
        self.assertLess(order.index('progress-closed'), order.index('signal'))

    def test_entry_identifies_workspace_before_creating_qt_and_releases_after_run(self):
        from macroflow.ui.app import __main__ as entry
        order = []
        progress = Mock()
        with patch('macroflow.execution.workspace_instance.prepare_workspace',
                   side_effect=lambda _args: order.append('attach')), \
                patch('macroflow.execution.workspace_instance.release_workspace',
                      side_effect=lambda: order.append('release')), \
                patch('macroflow.ui.qt.startup.begin_startup',
                      side_effect=lambda _args: (order.append('qt'), progress)), \
                patch('macroflow.ui.qt.app.run',
                      side_effect=lambda *_args, **_kwargs: (order.append('run'), 17)[1]), \
                patch('multiprocessing.freeze_support'):
            self.assertEqual(entry.main(['macroflow']), 17)
        self.assertEqual(order, ['attach', 'qt', 'run', 'release'])
        progress.close.assert_called_once()

    def test_qt_startup_failure_releases_workspace_attachment(self):
        from macroflow.ui.app import __main__ as entry
        with patch('macroflow.execution.workspace_instance.prepare_workspace'), \
                patch('macroflow.execution.workspace_instance.release_workspace') as release, \
                patch('macroflow.ui.qt.startup.begin_startup', side_effect=RuntimeError('Qt failed')), \
                patch('multiprocessing.freeze_support'):
            with self.assertRaisesRegex(RuntimeError, 'Qt failed'):
                entry.main(['macroflow'])
        release.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
