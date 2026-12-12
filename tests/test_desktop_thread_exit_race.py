"""Desktop discovery must tolerate a thread ending after the process snapshot."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pywintypes
import win32api

from macroflow.execution.adventure_desktop import BackgroundDesktop


class DesktopThreadExitRaceTests(unittest.TestCase):
    def test_exited_snapshot_thread_does_not_abort_normal_desktop_discovery(self):
        self.check_discovery('Default', False)

    def test_exited_snapshot_thread_does_not_abort_private_desktop_discovery(self):
        self.check_discovery('MacroFlowAdventure-existing', True)

    def check_discovery(self, name, private):
        alive, exited = SimpleNamespace(id=11), SimpleNamespace(id=22)
        process = Mock(pid=777)
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids',
                               side_effect=[(alive.id, exited.id), (alive.id,)]))
        handle = Mock()
        with patch('win32service.GetThreadDesktop', side_effect=[
                handle, pywintypes.error(0, 'GetThreadDesktop', 'No error')]), \
                patch('win32service.GetUserObjectInformation', return_value=name), \
                patch.object(BackgroundDesktop, '__init__', return_value=None) as open_desktop:
            result = BackgroundDesktop.open_for_process(process)
        if private:
            self.assertIsInstance(result, BackgroundDesktop)
            open_desktop.assert_called_once_with(name=name)
        else:
            self.assertIsNone(result)
            open_desktop.assert_not_called()
        handle.Detach.assert_called_once()
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_error_zero_on_a_live_thread_is_unconfirmed_without_opening_a_desktop(self):
        process = Mock(pid=777)
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(11,)))
        with patch('win32service.GetThreadDesktop', side_effect=pywintypes.error(0, '', '')), \
                patch('win32service.OpenDesktop') as open_desktop, \
                patch('win32service.CreateDesktop') as create_desktop:
            self.assertIsNone(BackgroundDesktop.open_for_process(process))
        open_desktop.assert_not_called()
        create_desktop.assert_not_called()
        process.terminate.assert_not_called()
        process.kill.assert_not_called()

    def test_live_empty_handle_threads_do_not_hide_a_confirmed_desktop(self):
        for name in ('Default', 'MacroFlowAdventure-existing'):
            with self.subTest(name=name):
                process = Mock(pid=777)
                self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(11, 22, 33)))
                with patch('win32service.GetThreadDesktop', side_effect=[
                        pywintypes.error(0, '', ''), Mock(), pywintypes.error(0, '', '')]), \
                        patch('win32service.GetUserObjectInformation', return_value=name), \
                        patch.object(BackgroundDesktop, '__init__', return_value=None) as open_desktop:
                    result = BackgroundDesktop.open_for_process(process)
                self.assertEqual(result is not None, name.startswith('MacroFlowAdventure-'))

    def test_clear_stale_native_error_before_each_thread_query(self):
        process = Mock(pid=777)
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(11,)))
        with patch('win32api.SetLastError') as clear, \
                patch('win32service.GetThreadDesktop', return_value=Mock()), \
                patch('win32service.GetUserObjectInformation', return_value='Default'):
            self.assertIsNone(BackgroundDesktop.open_for_process(process))
        clear.assert_called_once_with(0)

    def test_real_windows_exited_thread_is_ignored(self):
        # Exercise the real native failure, without creating a desktop/window.
        tids = []
        thread = threading.Thread(target=lambda: tids.append(win32api.GetCurrentThreadId()))
        thread.start()
        thread.join()
        alive = SimpleNamespace(id=win32api.GetCurrentThreadId())
        process = Mock(pid=win32api.GetCurrentProcessId())
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids',
                               side_effect=[(alive.id, tids[0]), (alive.id,)]))
        self.assertIsNone(BackgroundDesktop.open_for_process(process))
