"""Terminal recording and window binding tests without native input hooks."""
import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import Mock, patch

from macroflow.cli_desktop import add_desktop_commands
from macroflow.core import storage
from macroflow.input import wininput
from macroflow.input.input_guard import VK_F8, VK_F12


@contextmanager
def acquired(_root):
    yield True


class DesktopCliTests(unittest.TestCase):
    def setUp(self):
        self.parser = argparse.ArgumentParser()
        add_desktop_commands(self.parser.add_subparsers(required=True), acquired)
        self.window = wininput.WindowInfo(42, '测试窗口', 'Example', 'C:/Tools/Example.exe',
                                          (-100, 50, 640, 480), (620, 450))
        self.screen = {'left': -1920, 'top': 0, 'width': 1920, 'height': 1080}
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.output = Path(self.folder) / 'nested' / '录制.json'
        self.settings = {}
        self.load_settings = self.enterContext(patch.object(storage, 'load_app_settings', return_value=self.settings))
        self.update_settings = self.enterContext(patch.object(storage, 'patch_app_settings'))
        self.enum_windows = self.enterContext(patch.object(wininput, 'enum_windows', return_value=[self.window]))
        self.monitor = self.enterContext(patch.object(wininput, 'get_monitor_rect_for_window', return_value=self.screen))
        self.foreground = self.enterContext(patch.object(wininput, 'get_foreground_window_info', return_value=self.window))
        self.activate = self.enterContext(patch.object(wininput, 'activate_window'))
        self.dpi = self.enterContext(patch('macroflow.core.display_dpi.enable_per_monitor_dpi_awareness'))

    def execute(self, *argv):
        args = self.parser.parse_args(argv)
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = args.handler(args)
        return result, stdout.getvalue(), stderr.getvalue()

    def recording(self, *events):
        service = Mock(running=True)
        service.recorder.limit_reached = False
        service.stop.return_value = {'actions': [{'type': 'key_press', 'vk': 65, 'hold_ms': 40}],
                                     'unsupported_buttons': [], 'limit_reached': False}

        def start(**_kwargs):
            for key, injected in events:
                service.recorder.on_key(key, True, injected, 0)

        service.start.side_effect = start
        self.enterContext(patch('macroflow.services.recording.RecordingService', return_value=service))
        return service

    def test_window_list_and_bind_unbind_use_persistable_signature(self):
        result, text, _ = self.execute('window', 'list')
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(text)[0]['window_rect'], [-100, 50, 640, 480])
        result, text, _ = self.execute('window', 'bind', '0x2a')
        signature = {'hwnd': 42, 'title': '测试窗口', 'class_name': 'Example', 'process_path': 'C:/Tools/Example.exe'}
        self.assertEqual((result, json.loads(text)), (0, signature))
        self.update_settings.assert_called_once_with({'bound_window': signature})
        self.assertEqual(self.execute('window', 'unbind')[0], 0)
        self.update_settings.assert_called_with({'bound_window': None})
        self.activate.assert_not_called()

    def test_missing_and_ambiguous_windows_do_not_update_binding(self):
        self.assertNotEqual(self.execute('window', 'bind', '19')[0], 0)
        self.enum_windows.return_value.append(wininput.WindowInfo(71, '测试窗口', 'Example', 'c:/tools/example.EXE'))
        self.assertNotEqual(self.execute('window', 'bind', '42')[0], 0)
        self.update_settings.assert_not_called()

    def test_f8_saves_native_script_with_screen_and_action_ids(self):
        service = self.recording((VK_F8, False))
        result, text, _ = self.execute('record', 'start', str(self.output), '--seconds', '5',
                                       '--mode', 'relative', '--window', '42')
        self.assertEqual((result, json.loads(text)['reason']), (0, 'f8'))
        saved = storage.load_script(self.output)
        self.assertEqual(saved.settings['recorded_screen'], self.screen)
        self.assertEqual(saved.settings['record_mode'], 'relative')
        self.assertEqual(saved.actions[0]['vk'], 65)
        self.assertTrue(saved.actions[0]['action_id'])
        self.assertEqual(service.start.call_args.kwargs['target_hwnd'], 42)
        self.assertTrue({VK_F8, VK_F12} <= service.start.call_args.kwargs['filter_vks'])
        service.stop.assert_called_once_with()
        self.foreground.assert_not_called()
        self.activate.assert_not_called()

    def test_f8_saves_a_single_python_recording(self):
        self.recording((VK_F8, False))
        self.output = self.output.with_suffix(".py")
        result, _, stderr = self.execute('record', 'start', str(self.output), '--seconds', '5',
                                         '--mode', 'relative', '--window', '42')
        self.assertEqual(result, 0, stderr)
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])
        saved = storage.load_script(self.output, strict=True)
        self.assertEqual(saved.settings, {'record_mode': 'relative', 'recorded_screen': self.screen})
        self.assertEqual(saved.actions[0]['vk'], 65)
        self.assertTrue(saved.actions[0]['action_id'])

    def test_injected_stop_key_is_ignored_and_elapsed_time_saves(self):
        service = self.recording((VK_F12, True))
        self.settings['bound_window'] = {'title': self.window.title, 'class_name': self.window.class_name}
        result, text, _ = self.execute('record', 'start', str(self.output), '--seconds', '0.001')
        self.assertEqual((result, json.loads(text)['reason']), (0, 'elapsed'))
        self.assertEqual(service.start.call_args.kwargs['target_hwnd'], 42)
        self.foreground.assert_not_called()

    def test_f12_and_ctrl_c_cancel_and_release_capture(self):
        for mode in ('f12', 'ctrl-c'):
            with self.subTest(mode=mode):
                service = self.recording(*([(VK_F12, False)] if mode == 'f12' else []))
                if mode == 'ctrl-c':
                    service.start.side_effect = KeyboardInterrupt
                result, text, _ = self.execute('record', 'start', str(self.output), '--seconds', '1')
                self.assertEqual((result, text), (130, ''))
                self.assertFalse(self.output.exists())
                service.stop.assert_called_once_with()

    def test_ctrl_c_during_stop_is_deferred_and_does_not_save(self):
        service = self.recording((VK_F8, False))
        previous = signal.getsignal(signal.SIGINT)
        result = service.stop.return_value

        def stop():
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)
            return result

        service.stop.side_effect = stop
        self.assertEqual(self.execute('record', 'start', str(self.output), '--seconds', '1')[0], 130)
        self.assertFalse(self.output.exists())
        self.assertIs(signal.getsignal(signal.SIGINT), previous)

    def test_lock_prevents_recording_and_window_updates(self):
        @contextmanager
        def busy(_root):
            yield False

        service = self.recording((VK_F8, False))
        self.parser = argparse.ArgumentParser()
        add_desktop_commands(self.parser.add_subparsers(required=True), busy)
        for argv in (('record', 'start', str(self.output), '--seconds', '1'),
                     ('window', 'bind', '42'), ('window', 'unbind')):
            self.assertEqual(self.execute(*argv)[0], 1)
        service.start.assert_not_called()
        self.update_settings.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_no_file_when_empty_and_existing_output_is_not_replaced(self):
        service = self.recording((VK_F8, False))
        service.stop.return_value['actions'] = []
        result, _, _ = self.execute('record', 'start', str(self.output), '--seconds', '1')
        self.assertEqual(result, 1)
        self.assertFalse(self.output.exists())
        service.stop.assert_called_once_with()
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.output.write_text('keep', encoding='utf-8')
        result, _, _ = self.execute('record', 'start', str(self.output), '--seconds', '1')
        self.assertNotEqual(result, 0)
        self.assertEqual(self.output.read_text(encoding='utf-8'), 'keep')
        service.start.assert_called_once()

    def test_file_created_during_recording_is_not_replaced(self):
        service = self.recording((VK_F8, False))
        self.output.parent.mkdir(parents=True)
        stop = service.stop.return_value

        def race():
            self.output.write_text('other writer', encoding='utf-8')
            return stop

        service.stop.side_effect = race
        result, _, _ = self.execute('record', 'start', str(self.output), '--seconds', '1')
        self.assertNotEqual(result, 0)
        self.assertEqual(self.output.read_text(encoding='utf-8'), 'other writer')
