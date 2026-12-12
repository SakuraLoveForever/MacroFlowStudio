"""Backend-only checks for the editable route TXT and its F8 dispatch."""
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_coordinate_recording as coordinates
from macroflow.ui.qt.context import AppContext, VK_F8


def sample(position=(1, 2, 3), *, map_id=47, dead=False, on_ground=True):
    return SimpleNamespace(position=position, map_id=map_id, dead=dead, on_ground=on_ground)


class CoordinateRecordingTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory())) / '坐标记录'
        self.recorder = coordinates.CoordinateRecorder(self.directory)

    def test_each_valid_press_publishes_a_copyable_list_in_the_same_txt(self):
        self.recorder.toggle()
        self.assertFalse(self.directory.exists())
        raw_points = [(6090.90625, 5549.2890625, 970), (1.000000000000001, -2.7, -1.2)]
        points = [(6091, 5549, 970), (1, -3, -1)]
        with patch.object(coordinates, 'read_foreground_position', side_effect=map(sample, raw_points)):
            first = None
            for index in range(len(points)):
                self.assertTrue(self.recorder.capture())
                first = first or self.recorder.path
                self.assertEqual(self.recorder.path, first)
                self.assertEqual(list(self.directory.iterdir()), [first])
                self.assertRegex(first.name, r'^47_\d{8}_\d{6}.*\.txt$')
                document = first.read_text(encoding='utf-8')
                self.assertEqual(document, 'WAYPOINTS = [\n' + ''.join(
                    f'    {point},\n' for point in points[:index + 1]) + ']\n')
                self.assertEqual(ast.literal_eval(ast.parse(document).body[0].value), points[:index + 1])
                self.assertEqual(self.recorder.count, index + 1)
                self.assertEqual(self.recorder.last_position, points[index])

    def test_new_session_never_replaces_same_second_file(self):
        with (patch.object(coordinates, 'datetime') as now,
              patch.object(coordinates, 'read_foreground_position', side_effect=[sample(), sample((4, 5, 6))])):
            now.now.return_value.strftime.return_value = '20261114_193012'
            self.recorder.toggle()
            self.recorder.capture()
            previous = self.recorder.path
            self.recorder.toggle()
            self.recorder.toggle()
            self.recorder.capture()
        self.assertNotEqual(self.recorder.path, previous)
        self.assertIn('(1, 2, 3),', previous.read_text(encoding='utf-8'))
        self.assertIn('(4, 5, 6),', self.recorder.path.read_text(encoding='utf-8'))

    def test_invalid_snapshot_map_change_and_write_failure_preserve_last_file(self):
        self.recorder.toggle()
        invalid = [sample(dead=True), sample(on_ground=False), sample(map_id=0),
                   sample((1, 2)), sample(5), sample((1, float('nan'), 3)), sample(map_id=48)]
        with patch.object(coordinates, 'read_foreground_position', side_effect=[sample(), *invalid, sample()]):
            self.recorder.capture()
            previous = self.recorder.path.read_bytes()
            for state in invalid:
                with self.subTest(state=state), self.assertRaises(coordinates.CoordinateRecordingError):
                    self.recorder.capture()
            with (patch.object(coordinates.os, 'replace', side_effect=PermissionError('in use')),
                  self.assertRaises(PermissionError)):
                self.recorder.capture()
        self.assertEqual(self.recorder.path.read_bytes(), previous)
        self.assertEqual(self.recorder.count, 1)
        self.assertEqual(list(self.directory.iterdir()), [self.recorder.path])

    def test_off_session_and_nonbattle_foreground_never_write(self):
        with patch.object(coordinates, 'read_foreground_position', return_value=None) as read:
            self.assertFalse(self.recorder.capture())
            read.assert_not_called()
            self.recorder.toggle()
            self.assertFalse(self.recorder.capture())
            read.assert_called_once_with()
        self.assertFalse(self.directory.exists())

    def test_open_output_creates_directory_without_creating_a_txt(self):
        with patch.object(coordinates.os, 'startfile') as open_directory:
            self.recorder.open_directory()
        open_directory.assert_called_once_with(str(self.directory))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_missing_optional_reader_is_an_error_only_on_battle_foreground(self):
        with (patch.object(coordinates, '_foreground_battle_pid', side_effect=[None, 10]),
              patch.object(coordinates, 'import_plugin', side_effect=RuntimeError('missing')) as load):
            self.assertIsNone(coordinates.read_foreground_position())
            load.assert_not_called()
            with self.assertRaisesRegex(coordinates.CoordinateRecordingError, 'missing'):
                coordinates.read_foreground_position()

    def test_read_validates_battle_foreground_before_and_after_sampling(self):
        reader = Mock(pid=10)
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        reader.snapshot_stable.return_value = sample()
        with (patch.object(coordinates, '_foreground_battle_pid', side_effect=[10, 10, None]),
              patch.object(coordinates, 'import_plugin', return_value=SimpleNamespace(SSJJReader=lambda: reader))):
            with self.assertRaisesRegex(coordinates.CoordinateRecordingError, '前台'):
                coordinates.read_foreground_position()
        reader.snapshot_stable.assert_called_once()
        reader.__exit__.assert_called_once()

    def test_foreground_identifies_visible_battle_root_or_child(self):
        with (patch('win32gui.GetForegroundWindow', return_value=100),
              patch('win32gui.IsWindowVisible', side_effect=lambda hwnd: hwnd != 400),
              patch('win32gui.IsIconic', return_value=False),
              patch('win32process.GetWindowThreadProcessId', side_effect=lambda hwnd: (1, hwnd // 10)),
              patch('win32gui.EnumChildWindows') as enumerate_children,
              patch.object(coordinates, 'get_process_image_path') as process_path):
            process_path.return_value = 'C:/game/SSJJ_BattleClient_Unity.exe'
            self.assertEqual(coordinates._foreground_battle_pid(), 10)
            enumerate_children.assert_not_called()

            process_path.side_effect = lambda pid: ('C:/game/SSJJ_BattleClient_Unity.exe'
                                                      if pid in (30, 40) else 'C:/other.exe')
            self.assertIsNone(coordinates._foreground_battle_pid())

            def visit_children(root, visit, _):
                self.assertEqual(root, 100)
                for child in (200, 300, 400):
                    self.assertTrue(visit(child, None))

            enumerate_children.side_effect = visit_children
            self.assertEqual(coordinates._foreground_battle_pid(), 30)


class CoordinateHotkeyTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(
            playback=SimpleNamespace(running=False), hotkey_playback=SimpleNamespace(running=False),
            recording=SimpleNamespace(running=False), focus_guard=SimpleNamespace(active=False),
            hotkey_map={}, _hotkey_pressed=set(), coordinate_recorder=Mock(active=True),
            coordinateRecordingChanged=Mock(), statusChanged=Mock(), _append_log=Mock(),
            _plugins_busy=Mock(return_value=False), _flash_relogin_blocked=Mock(return_value=False),
            toggle_recording=Mock(), toggle_pause=Mock(),
        )
        self.context._capture_coordinate_hotkey = lambda: AppContext._capture_coordinate_hotkey(self.context)

    def press(self):
        AppContext._on_hotkey_pressed(self.context, VK_F8)

    def test_repeated_key_down_does_not_sample_again_until_release(self):
        self.context.coordinate_recorder.capture.return_value = True
        self.press()
        self.press()
        self.context.coordinate_recorder.capture.assert_called_once_with()
        self.context._hotkey_pressed.discard(VK_F8)
        self.press()
        self.assertEqual(self.context.coordinate_recorder.capture.call_count, 2)
        self.context.toggle_recording.assert_not_called()

    def test_inactive_nonbattle_and_busy_use_existing_f8(self):
        self.context.coordinate_recorder.active = False
        self.press()
        self.context.coordinate_recorder.capture.assert_not_called()
        self.context.coordinate_recorder.active = True
        self.context.coordinate_recorder.capture.return_value = False
        self.context._hotkey_pressed.clear()
        self.press()
        self.assertEqual(self.context.toggle_recording.call_count, 2)
        self.context.recording.running = True
        self.context._plugins_busy.return_value = True
        self.context._hotkey_pressed.clear()
        self.press()
        self.assertEqual(self.context.toggle_recording.call_count, 3)
        self.context.playback.running = True
        self.context._hotkey_pressed.clear()
        self.press()
        self.context.toggle_pause.assert_called_once_with()
        self.context.coordinate_recorder.capture.assert_called_once_with()

    def test_failed_sample_does_not_start_action_recording(self):
        self.context.coordinate_recorder.capture.side_effect = coordinates.CoordinateRecordingError('请先落地')
        self.press()
        self.context.toggle_recording.assert_not_called()
        self.context.statusChanged.emit.assert_called_once()
        self.context._append_log.assert_called_once()
