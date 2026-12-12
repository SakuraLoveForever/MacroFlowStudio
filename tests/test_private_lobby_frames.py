"""Private lobby capture uses independent worker desktop handles."""
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from macroflow.execution import adventure_entry as entry_module
from macroflow.execution import background_game_actions as actions
from macroflow.execution.background_policy import NoFocusError


class PrivateFrameWorkerTests(unittest.TestCase):
    def setUp(self):
        self.desktop = Mock()
        self.original = Mock()
        self.open_desktop = self.enterContext(patch('win32service.OpenDesktop', return_value=self.desktop))
        self.enterContext(patch('win32service.GetThreadDesktop', return_value=self.original))
        self.enterContext(patch('win32api.GetCurrentThreadId', return_value=41))
        self.attach = self.enterContext(patch(
            'macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True))
        self.capture = self.enterContext(patch.object(entry_module, 'background_frame', return_value='frame'))

    def test_capture_attaches_to_owned_handle_then_restores_and_releases(self):
        import win32con

        def capture(*_, **_options):
            self.attach.assert_called_once_with(self.desktop)
            self.desktop.CloseDesktop.assert_not_called()
            return 'frame'

        self.capture.side_effect = capture
        entry = entry_module.AdventureEntry(capture_timeout=.5, capture_desktop='MacroFlowAdventure-test')
        self.assertEqual(entry._paint(11, 1024, 650), 'frame')
        self.open_desktop.assert_called_once_with('MacroFlowAdventure-test', 0, False, win32con.GENERIC_ALL)
        self.assertEqual(self.attach.call_args_list, [call(self.desktop), call(self.original)])
        self.original.Detach.assert_called_once_with()
        self.original.CloseDesktop.assert_not_called()
        self.desktop.CloseDesktop.assert_called_once_with()

    def test_slow_capture_retains_its_handle_and_never_queues_another_worker(self):
        entered, release = threading.Event(), threading.Event()

        def capture(*_, **_options):
            entered.set()
            release.wait(3)
            return 'late'

        self.capture.side_effect = capture
        entry = entry_module.AdventureEntry(capture_timeout=.01, capture_desktop='MacroFlowAdventure-test')
        try:
            self.assertIsNone(entry._paint(11, 1024, 650))
            self.assertTrue(entered.wait(1))
            self.assertIsNone(entry._paint(12, 1024, 650))
            self.capture.assert_called_once_with(11, 1024, 650, copy_client_dc=True)
            self.desktop.CloseDesktop.assert_not_called()
        finally:
            release.set()
            entry._paint_thread.join(1)
        self.desktop.CloseDesktop.assert_called_once_with()
        self.original.Detach.assert_called_once_with()

    def test_attachment_failure_never_reads_a_frame(self):
        self.attach.return_value = False
        entry = entry_module.AdventureEntry(capture_timeout=.5, capture_desktop='MacroFlowAdventure-test')
        with self.assertRaisesRegex(NoFocusError, '绑定桌面失败'):
            entry._paint(11, 1024, 650)
        self.capture.assert_not_called()
        self.desktop.CloseDesktop.assert_called_once_with()
        self.original.Detach.assert_called_once_with()

    def test_open_failure_is_a_non_retrying_policy_error(self):
        self.open_desktop.side_effect = OSError('desktop closed')
        entry = entry_module.AdventureEntry(capture_timeout=.5, capture_desktop='MacroFlowAdventure-test')
        with self.assertRaisesRegex(NoFocusError, 'desktop closed'):
            entry._paint(11, 1024, 650)
        self.capture.assert_not_called()

    def test_paint_failure_restores_the_worker_before_reporting(self):
        self.capture.side_effect = OSError('paint failed')
        entry = entry_module.AdventureEntry(capture_timeout=.5, capture_desktop='MacroFlowAdventure-test')
        with self.assertRaisesRegex(NoFocusError, 'paint failed'):
            entry._paint(11, 1024, 650)
        self.assertEqual(self.attach.call_args_list, [call(self.desktop), call(self.original)])
        self.original.Detach.assert_called_once_with()
        self.desktop.CloseDesktop.assert_called_once_with()

    def test_original_desktop_query_failure_releases_the_reopened_handle(self):
        with patch('win32service.GetThreadDesktop', side_effect=OSError('thread unavailable')):
            entry = entry_module.AdventureEntry(capture_timeout=.5, capture_desktop='MacroFlowAdventure-test')
            with self.assertRaisesRegex(NoFocusError, 'thread unavailable'):
                entry._paint(11, 1024, 650)
        self.capture.assert_not_called()
        self.desktop.CloseDesktop.assert_called_once_with()

    def test_restore_failure_is_reported_and_does_not_publish_the_frame(self):
        self.attach.side_effect = [True, False]
        entry = entry_module.AdventureEntry(capture_timeout=.5, capture_desktop='MacroFlowAdventure-test')
        with self.assertRaisesRegex(NoFocusError, '恢复桌面失败'):
            entry._paint(11, 1024, 650)
        self.capture.assert_called_once_with(11, 1024, 650, copy_client_dc=True)
        self.original.Detach.assert_called_once_with()
        self.desktop.CloseDesktop.assert_called_once_with()

    def test_completed_matching_late_frame_is_collected_without_repainting(self):
        release = threading.Event()

        def capture(*_, **_options):
            release.wait(1)
            return 'late-frame'

        self.capture.side_effect = capture
        entry = entry_module.AdventureEntry(capture_timeout=.01, capture_desktop='MacroFlowAdventure-test')
        try:
            self.assertIsNone(entry._paint(11, 1024, 650))
        finally:
            release.set()
            entry._paint_thread.join(1)
        self.assertEqual(entry._paint(11, 1024, 650), 'late-frame')
        self.capture.assert_called_once_with(11, 1024, 650, copy_client_dc=True)

    def test_completed_late_frame_is_discarded_when_target_size_or_desktop_changes(self):
        for changed, desktop in (((12, 1024, 650), 'MacroFlowAdventure-test'),
                                 ((11, 1280, 800), 'MacroFlowAdventure-test'),
                                 ((11, 1024, 650), 'MacroFlowAdventure-new')):
            with self.subTest(target=changed, desktop=desktop):
                release = threading.Event()
                calls = []

                def capture(*target, **options):
                    self.assertEqual(options, {'copy_client_dc': True})
                    calls.append(target)
                    if len(calls) == 1:
                        release.wait(1)
                        return 'stale-frame'
                    return 'fresh-frame'

                self.capture.side_effect = capture
                entry = entry_module.AdventureEntry(capture_timeout=.01, capture_desktop='MacroFlowAdventure-test')
                try:
                    self.assertIsNone(entry._paint(11, 1024, 650))
                finally:
                    release.set()
                    entry._paint_thread.join(1)
                entry.capture_desktop = desktop
                self.assertEqual(entry._paint(*changed), 'fresh-frame')
                self.assertEqual(calls, [(11, 1024, 650), changed])

    def test_completed_late_capture_failure_is_reported_on_collection(self):
        release = threading.Event()

        def capture(*_, **_options):
            release.wait(1)
            raise OSError('late paint failed')

        self.capture.side_effect = capture
        entry = entry_module.AdventureEntry(capture_timeout=.01, capture_desktop='MacroFlowAdventure-test')
        try:
            self.assertIsNone(entry._paint(11, 1024, 650))
        finally:
            release.set()
            entry._paint_thread.join(1)
        with self.assertRaisesRegex(NoFocusError, 'late paint failed'):
            entry._paint(11, 1024, 650)
        self.capture.assert_called_once_with(11, 1024, 650, copy_client_dc=True)


class PrivateFrameCandidateTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from macroflow.input.wininput import WindowInfo

        self.surface = WindowInfo(3, '', 'ApolloRuntimeContentWindow', 'lobby.exe',
                                  (10, 20, 640, 400), (640, 400))
        self.host = WindowInfo(9, '', 'NativeWrapper', 'client.exe',
                               (0, 0, 800, 600), (800, 600))
        self.pixels = np.arange(600 * 800 * 3, dtype=np.uint8).reshape(600, 800, 3)
        self.enterContext(patch('macroflow.input.wininput.user32.GetAncestor', return_value=9))
        self.enterContext(patch('macroflow.input.wininput.get_window_info', side_effect=lambda hwnd: {
            3: self.surface, 9: self.host}[hwnd]))
        self.enterContext(patch('win32gui.ClientToScreen', side_effect=lambda hwnd, point: {
            3: self.surface.window_rect[:2], 9: self.host.window_rect[:2]}[hwnd]))
        self.capture = self.enterContext(patch.object(entry_module, '_private_background_frame'))
        self.entry = entry_module.AdventureEntry(capture_timeout=.01, capture_desktop='MacroFlowAdventure-test')

    def test_slow_child_and_wrapper_complete_in_sequence_and_preserve_late_wrapper_frame(self):
        import numpy as np

        releases = {3: threading.Event(), 9: threading.Event()}
        captured = []

        def capture(desktop, hwnd, width, height):
            captured.append(hwnd)
            releases[hwnd].wait(1)
            return None if hwnd == 3 else self.pixels

        self.capture.side_effect = capture
        try:
            self.assertIsNone(self.entry._capture_surface(self.surface))
            releases[3].set()
            self.entry._paint_thread.join(1)
            self.assertIsNone(self.entry._capture_surface(self.surface))
            self.assertEqual(captured, [3, 9])
            releases[9].set()
            self.entry._paint_thread.join(1)
            frame = self.entry._capture_surface(self.surface)
            self.assertIsNotNone(frame)
            np.testing.assert_array_equal(frame[0], self.pixels[20:420, 10:650])
            self.assertEqual(frame[1:], ((10, 20), 3, self.surface.window_rect))
            self.assertEqual(captured, [3, 9])
        finally:
            for release in releases.values():
                release.set()
            self.entry._paint_thread.join(1)

    def test_completed_child_frame_from_old_geometry_is_discarded(self):
        import numpy as np
        from dataclasses import replace

        release = threading.Event()
        captures = []
        stale = self.pixels[:400, :640].copy()
        fresh = np.flip(stale, axis=0).copy()

        def capture(*target):
            captures.append(target)
            if len(captures) == 1:
                release.wait(1)
                return stale
            return fresh

        self.capture.side_effect = capture
        try:
            self.assertIsNone(self.entry._capture_surface(self.surface))
        finally:
            release.set()
            self.entry._paint_thread.join(1)
        self.surface = replace(self.surface, window_rect=(30, 40, 640, 400))
        frame = self.entry._capture_surface(self.surface)
        self.assertIsNotNone(frame)
        np.testing.assert_array_equal(frame[0], fresh)
        self.assertEqual(frame[1:], ((30, 40), 3, self.surface.window_rect))
        self.assertEqual(len(captures), 2)


class PrivatePopupCleanupTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.progress = Mock()
        self.recovery = Mock(
            desktop=SimpleNamespace(name='MacroFlowAdventure-test'), platform_supported=True,
            directory=Path('E:/game'), lobby=Mock(pid=7), client=Mock(pid=8))
        self.enterContext(patch.object(actions, 'AdventureRecovery', return_value=self.recovery))
        self.enterContext(patch.object(actions, 'game_processes', return_value=[
            Mock(pid=7, **{'name.return_value': 'AirLobbyPreloader.exe'})]))
        self.enterContext(patch.object(actions, 'scaling_warning_paths', return_value=[]))
        self.enterContext(patch.object(actions, '_bound_warning_owners', return_value={}))
        warning = self.enterContext(patch.object(actions, 'ScalingWarningCloser')).return_value
        warning.pending = None
        warning.close_unqueued = False
        warning.step.return_value = False
        self.enterContext(patch.object(actions, 'NewsPopupCloser')).return_value.step.return_value = False
        self.enterContext(patch.object(actions, 'game_launch_interrupted', return_value=False))
        self.enterContext(patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock))
        self.entry_factory = self.enterContext(patch.object(actions, 'AdventureEntry'))
        self.entry = self.entry_factory.return_value
        self.entry.last_window_sizes = [(1024, 650)]
        self.entry.status = '等待后台内容帧（ApolloRuntimeContentWindow，1024×650）'
        self.entry._capture.return_value = None
        self.entry._match.return_value = None

    def wait(self, seconds):
        self.clock += seconds
        return True

    def run_cleanup(self):
        return actions.run_background_game_action(
            'lobby_popup_cleanup', stopped=lambda: False, wait=self.wait,
            progress=self.progress, workflow_context=True, wait_timeout_seconds=900)

    def test_missing_private_lobby_frames_stop_the_step_at_existing_deadline(self):
        with self.assertRaisesRegex(NoFocusError, '私有桌面大厅持续未返回有效内容帧'):
            self.run_cleanup()
        self.assertEqual(self.clock, actions._POPUP_CLEANUP_REPLAY_SECONDS)
        self.assertEqual(self.entry.capture_desktop, self.recovery.desktop.name)
        self.entry_factory.assert_called_once_with(template_reference_width=1024, capture_timeout=2)
        self.entry._click.assert_not_called()
        self.recovery.close.assert_called_once_with()
        self.recovery.launch.assert_not_called()
        self.recovery.restart.assert_not_called()

    def test_ordinary_lobby_timeout_keeps_existing_recovery_behavior(self):
        self.recovery.desktop = None
        with self.assertRaises(actions.GameRuntimeFailure):
            self.run_cleanup()
        self.assertEqual(self.clock, actions._POPUP_CLEANUP_REPLAY_SECONDS)

    def test_one_readable_frame_preserves_the_activity_confirmation_requirement(self):
        self.entry._capture.side_effect = lambda *_: 'frame' if self.clock == 0 else None
        with self.assertRaises(actions.GameRuntimeFailure):
            self.run_cleanup()
        self.entry._click.assert_not_called()

    def test_late_readable_frame_and_closed_activity_complete_successfully(self):
        def capture(*_):
            if self.clock < 3:
                return None
            return 'clear' if self.entry._click.called else 'activity'

        self.entry._capture.side_effect = capture
        self.entry._match.side_effect = lambda name, frame: (
            {'center_x': 10, 'center_y': 20}
            if (name, frame) == ('精彩活动叉叉', 'activity') else None)
        self.assertTrue(self.run_cleanup())
        self.entry._click.assert_called_once()
        self.progress.assert_any_call('已确认精彩活动关闭，后台清理完成')

    def test_missing_surface_does_not_claim_a_render_failure(self):
        self.entry.last_window_sizes = []
        with self.assertRaises(actions.GameRuntimeFailure):
            self.run_cleanup()
