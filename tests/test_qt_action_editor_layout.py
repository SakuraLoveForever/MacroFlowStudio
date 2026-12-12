"""Editor contracts run in an isolated offscreen process, without opening windows."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch


class ActionEditorLayoutTests(unittest.TestCase):
    def test_grouping_search_roundtrip_and_client_picker(self):
        script = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import patch
            from PySide6.QtCore import Qt, QModelIndex
            from PySide6.QtWidgets import QApplication, QWidget, QComboBox, QFormLayout
            from macroflow.ui.qt.action_editor import ActionDialog, ModuleField, FIELDS
            app = QApplication([])
            objects = {
                'b': {'name': 'beta', 'category': 'switch', 'module_kind': 'recognition'},
                'a': {'name': 'Alpha', 'category': 'switch', 'module_kind': 'recognition'},
                'c': {'name': 'Alpha', 'category': 'recognition', 'module_kind': 'recognition'},
                'p': {'name': 'hidden', 'category': 'special', 'pure_action': True},
            }
            field = ModuleField('', objects)
            combo = field.combo
            assert combo.itemText(0) == '(未选择模块)'
            assert field.value() == ''
            assert [combo.itemText(i) for i in range(combo.count())] == [
                '(未选择模块)', '切换模块', 'Alpha', 'beta', '识别模块', 'Alpha']
            assert not combo.model().item(1).isEnabled()
            field.filter_model.setFilterFixedString('BETA')
            assert [field.filter_model.index(i, 0).data() for i in range(field.filter_model.rowCount())] == [
                '(未选择模块)', '切换模块', 'beta']
            combo.lineEdit().textEdited.emit('Alpha')
            completion = combo.completer().completionModel()
            # Duplicate names must retain the selected module's key.
            combo.completer().activated[QModelIndex].emit(completion.index(4, 0))
            assert field.value() == 'c', field.value()
            combo.setEditText('unmatched search')
            assert field.value() == ''
            combo.setCurrentIndex(0)
            assert field.value() == ''
            for kind in ('image_match', 'global_detect'):
                dialog = ActionDialog(None, {'type': kind}, module_objects=objects)
                assert set(dialog.widgets) == {f[0] for f in FIELDS[kind]}
                assert dialog._collect()['module_key'] == ''
                assert [dialog.pages.navigation.item(index).text()
                        for index in range(dialog.pages.navigation.count())] == (
                    ['识别', '成功后', '超时后', '高级'] if kind == 'image_match'
                    else ['识别', '成功后', '高级'])
                assert dialog.minimumWidth() < 900
                assert dialog.width() < 720, dialog.width()
                assert max(combo.sizeHint().width() for combo in dialog.findChildren(QComboBox)) < 360
                dialog.deleteLater()
                # Clearing or searching from a saved reference cannot retain its
                # old template as an implicit executable fallback.
                for clear in ('placeholder', 'search'):
                    referenced = ActionDialog(None, {
                        'type': kind, 'module_key': 'a', 'module_ref': True,
                        'template': 'old-template.png'}, module_objects=objects)
                    selector = referenced.widgets['module_key'].combo
                    assert referenced._collect()['module_key'] == 'a'
                    if clear == 'placeholder':
                        selector.setCurrentIndex(0)
                    else:
                        selector.setEditText('unmatched search')
                    try:
                        referenced._collect()
                    except ValueError as exc:
                        assert '选择有效模块' in str(exc)
                    else:
                        raise AssertionError('empty enabled reference must be rejected')
                    referenced.widgets['module_ref'].setChecked(False)
                    assert referenced._collect()['module_key'] == ''
                    referenced.deleteLater()
            host = QWidget()
            host.context = SimpleNamespace(bound_hwnd=77)
            for mode in ('fixed', 'current'):
                dialog = ActionDialog(host, {'type': 'click', 'pos_mode': mode, 'x': 1, 'y': 2})
                assert dialog.pick_position_button.isEnabled()
                with patch('macroflow.ui.qt.action_editor.pick_point', return_value=None), patch(
                    'macroflow.input.wininput.screen_to_client') as convert:
                    dialog._pick_click_position()
                    convert.assert_not_called()
                assert dialog._collect()['pos_mode'] == mode
                assert (dialog.widgets['x'].value(), dialog.widgets['y'].value()) == (1, 2)
                with patch('macroflow.ui.qt.action_editor.pick_point', return_value=[450, 350]), patch(
                    'macroflow.input.wininput.screen_to_client', return_value=(50, 60)) as convert:
                    dialog._pick_click_position()
                    convert.assert_called_once_with(77, 450, 350)
                result = dialog._collect()
                assert (result['x'], result['y'], result['pos_mode'], result['coordinate_space']) == (50, 60, 'fixed', 'client')
                dialog.deleteLater()
            host.context.bound_hwnd = None
            dialog = ActionDialog(host, {'type': 'click', 'x': 1, 'y': 2})
            with patch('macroflow.ui.qt.action_editor.pick_point', return_value=[450, 350]) as picker:
                dialog._pick_click_position()
                picker.assert_called_once()
            result = dialog._collect()
            assert (result['x'], result['y'], result['coordinate_space']) == (450, 350, 'screen')
        ''')
        proc = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', script],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                 'PYTHONPATH': os.pathsep.join(['.deps', 'src'])}, timeout=45)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class ClientCoordinateTests(unittest.TestCase):
    def test_client_focus_and_clamp_use_bound_window_over_relative_target(self):
        from macroflow.execution.player import MacroPlayer
        from macroflow.execution.player import window

        player = MacroPlayer()
        player._activate_target = True
        player._relative_target_hwnd = 88
        player._validate_execution_display = Mock()
        player._clip_execution_point = lambda x, y: (x, y)
        player._log_foreground_thief = Mock()
        player._log_event = Mock()
        with patch.object(window, 'is_window_process_foreground', return_value=False), patch.object(
                window, 'activate_window', return_value=True) as activate:
            player._ensure_foreground_for_input(77, bound_target=True)
            activate.assert_called_once_with(77)
        player._relative_target_hwnd = 88
        with patch.object(window, 'is_window_minimized', return_value=False), patch.object(
                window, 'get_window_rect', return_value=(400, 300, 800, 600)) as rect:
            self.assertEqual(player._clamp_click_point(450, 360, 77, bound_target=True), (450, 360))
            rect.assert_called_once_with(77)

    def test_native_coordinate_conversion_and_invalid_window(self):
        from macroflow.input import wininput

        def convert(_hwnd, point):
            point._obj.x += 400
            point._obj.y += 300
            return True

        def rect(_hwnd, target):
            target._obj.right = 800
            target._obj.bottom = 600
            return True

        with patch.object(wininput, 'is_window', return_value=True), patch.object(
                wininput.user32, 'ClientToScreen', side_effect=convert):
            self.assertEqual(wininput.client_to_screen(77, 50, 60), (450, 360))
        with patch.object(wininput, 'is_window', return_value=True), patch.object(
                wininput.user32, 'ScreenToClient', side_effect=convert), patch.object(
                wininput.user32, 'GetClientRect', side_effect=rect):
            self.assertEqual(wininput.screen_to_client(77, -350, -240), (50, 60))
            with self.assertRaises(ValueError):
                wininput.screen_to_client(77, 1000, 1000)
        with patch.object(wininput, 'is_window', return_value=False):
            with self.assertRaises(OSError):
                wininput.client_to_screen(77, 1, 2)

    def test_client_click_converts_at_playback_without_scaling(self):
        from macroflow.execution.player import MacroPlayer
        from macroflow.execution.player import core

        player = MacroPlayer()
        player._validate_execution_display = Mock()
        player._ensure_foreground_for_input = Mock()
        player._relative_target_hwnd = 88
        player._input_target_hwnd = Mock(return_value=88)
        player._scale_point = Mock(side_effect=AssertionError('client coordinates must not scale'))
        player._clamp_click_point = Mock(side_effect=lambda x, y, hwnd, **kw: (x, y))
        player._wait = Mock()
        player._park_mouse_after_click = Mock()
        action = {'type': 'click', 'x': 50, 'y': 60, 'coordinate_space': 'client', 'hold_ms': 0}
        with patch.object(core, 'client_to_screen', return_value=(450, 360)) as convert, patch.object(
                core, 'send_move_absolute') as move, patch.object(core, 'send_button'), patch.object(
                core, 'get_cursor_pos', return_value=(0, 0)), patch.object(
                core, 'is_window', return_value=True):
            player._execute_action(action, 77)
            convert.assert_called_once_with(77, 50, 60)
            move.assert_called_once_with(450, 360)
            player._clamp_click_point.assert_called_once_with(450, 360, 77, bound_target=True)
            player._ensure_foreground_for_input.assert_called_once_with(77, bound_target=True)
            player._input_target_hwnd.assert_not_called()
        with self.assertRaisesRegex(ValueError, '绑定目标窗口'):
            player._execute_action(action, None)
