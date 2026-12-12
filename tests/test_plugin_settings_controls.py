"""Plugin controls tested without visible windows or real input events."""
import os
import subprocess
import sys
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent

from macroflow.ui.qt import theme
from macroflow.ui.qt.pages import plugins
from macroflow.ui.qt.widgets import numeric


class PluginStepperTests(unittest.TestCase):
    def test_king_scuffle_uses_settings_cards_and_preserves_the_controls(self):
        program = textwrap.dedent('''
            import tempfile
            from pathlib import Path
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QPoint
            from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget
            from macroflow.services import plugin_settings
            from macroflow.ui.qt.pages.plugins import PluginSettingsPanel
            from macroflow.ui.qt.theme import apply_theme, apply_font_scale
            from macroflow.ui.qt.widgets import Card
            from macroflow.ui.qt.widgets.numeric import CompactNumberField

            def layout_contents(widget):
                layout = widget.layout()
                if layout is not None:
                    layout.activate()
                    layout.setGeometry(widget.contentsRect())
                for child in widget.children():
                    if isinstance(child, QWidget) and not child.isHidden():
                        layout_contents(child)

            app = QApplication([])
            apply_theme(app)
            page = QWidget()
            page.background_status = Mock(return_value='就绪')
            page.run_background_game = Mock()
            page.stop_background_game = Mock()
            with tempfile.TemporaryDirectory() as folder, patch.object(
                    plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder) / 'plugins.json'):
                kind = 'king_scuffle_afk'
                plugin_settings.save_plugin_settings(kind, {'wait_timeout_seconds': 40})
                dialog = PluginSettingsPanel(page, kind)
                assert dialog.parentWidget() is page and not dialog.isWindow()
                assert dialog.title == '王者乱斗托管'
                cards = {card.title_label.text(): card for card in dialog.findChildren(Card)}
                assert list(cards) == ['运行前', '检测策略']
                fields = {field.spin: field for field in dialog.findChildren(CompactNumberField)}
                entry = fields[dialog.entry_wait_spin]
                timeout = fields[dialog.wait_timeout]
                assert cards['运行前'].isAncestorOf(entry)
                assert cards['检测策略'].isAncestorOf(timeout)
                assert cards['检测策略'].isAncestorOf(dialog.block_until_success)
                assert not entry.editor.isEnabled() and timeout.editor.isEnabled()
                assert '40 秒' in dialog.wait_hint.text()
                assert dialog.entry_wait_check.text() == '进入插件时等待'
                assert sum(label.text() == '秒' for label in dialog.findChildren(QLabel)) == 2
                assert all(not spin.prefix() and not spin.suffix() for spin in fields)
                run = next(button for button in dialog.findChildren(QPushButton)
                           if button.text() == '立即运行')
                stop = next(button for button in dialog.findChildren(QPushButton)
                            if button.text() == '停止')
                assert stop.objectName() == 'Danger' and stop.isHidden()
                for scale in (90, 100, 110):
                    apply_font_scale(app, scale)
                    dialog.resize(576, dialog.sizeHint().height())
                    layout_contents(dialog)
                    assert entry.mapTo(dialog, QPoint()).x() == timeout.mapTo(dialog, QPoint()).x()
                    assert entry.width() == timeout.width()
                    assert run.geometry().bottom() < dialog.height()
                dialog.entry_wait_check.setChecked(True)
                assert entry.editor.isEnabled()
                assert '等待 3 秒后检测' in dialog.wait_hint.text()
                entry.editor.setText('8')
                timeout.editor.setText('53')
                dialog.block_until_success.setChecked(True)
                assert not timeout.editor.isEnabled()
                assert '持续等待执行成功' in dialog.wait_hint.text()
                dialog._start()
                page.run_background_game.assert_called_once_with(kind)
                assert plugin_settings.get_plugin_settings(kind) == {
                    'wait_timeout_seconds': 53, 'block_until_success': True,
                    'entry_wait_enabled': True, 'entry_wait_seconds': 8}
                dialog._stop()
                page.stop_background_game.assert_called_once_with(kind)
                page.background_status.return_value = (
                    '运行中 · 正在后台识别账号连接，已进入冒险大厅时无需重复进入，F12 停止')
                dialog._refresh()
                layout_contents(dialog)
                assert not dialog.saved_hint.isHidden()
                assert dialog.saved_hint.geometry().bottom() < stop.geometry().top()
                assert stop.geometry().bottom() < dialog.height()
                assert run.isHidden() and not stop.isHidden()
                assert dialog.status_label.text().startswith('运行中')
                assert dialog.status_label.toolTip() == page.background_status.return_value
                page.background_status.return_value = '已停止'
                dialog._refresh()
                assert not run.isHidden() and stop.isHidden()
                assert not dialog.isVisible()
        ''')
        result = subprocess.run([sys.executable, '-c', program], capture_output=True,
                                text=True, timeout=30,
                                env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                     'PYTHONPATH': os.pathsep.join(sys.path),
                                     'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_blocking_checkbox_disables_visible_editor_and_preserves_saved_timeout(self):
        program = textwrap.dedent('''
            import tempfile
            from pathlib import Path
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.services import plugin_settings
            from macroflow.ui.qt.pages.plugins import PluginSettingsPanel
            from macroflow.ui.qt.widgets.numeric import CompactNumberField

            app = QApplication([])
            page = QWidget()
            page.background_status = lambda kind: '就绪'
            with tempfile.TemporaryDirectory() as folder, patch.object(
                    plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder) / 'plugins.json'):
                plugin_settings.save_plugin_settings('lobby_popup_cleanup', {
                    'wait_timeout_seconds': 37, 'block_until_success': True})
                dialog = PluginSettingsPanel(page, 'lobby_popup_cleanup')
                field = next(field for field in dialog.findChildren(CompactNumberField)
                             if field.spin is dialog.wait_timeout)
                assert dialog.block_until_success.isChecked()
                assert not field.editor.isEnabled()
                assert not dialog.wait_timeout.isEnabled()
                assert dialog.config() == {
                    'wait_timeout_seconds': 37, 'block_until_success': True,
                    'entry_wait_enabled': False, 'entry_wait_seconds': 3}
                dialog.block_until_success.setChecked(False)
                assert field.editor.isEnabled()
                field.editor.setText('45')
                assert dialog._save()
                dialog.block_until_success.setChecked(True)
                assert not field.editor.isEnabled()
                assert dialog._save()
                reopened = PluginSettingsPanel(page, 'lobby_popup_cleanup')
                assert reopened.block_until_success.isChecked()
                assert reopened.wait_timeout.value() == 45
                reopened_field = next(field for field in reopened.findChildren(CompactNumberField)
                                      if field.spin is reopened.wait_timeout)
                assert not reopened_field.editor.isEnabled()
                assert not dialog.isVisible() and not reopened.isVisible()
        ''')
        result = subprocess.run([sys.executable, '-c', program], capture_output=True,
                                text=True, timeout=30,
                                env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                     'PYTHONPATH': os.pathsep.join(sys.path),
                                     'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_global_polish_preserves_plugin_stepper_geometry_and_buttons(self):
        spin = Mock(spec=theme.QSpinBox)
        spin.parentWidget.return_value = None
        spin.fontMetrics.return_value.horizontalAdvance.return_value = 8
        spin.property.side_effect = lambda name: name == '_plugin_stepper'
        with patch.object(theme, 'restrict_integer_input') as restrict:
            theme._ComboWheelGuard.eventFilter(None, spin, QEvent(QEvent.Polish))
        restrict.assert_called_once_with(spin)
        spin.setButtonSymbols.assert_not_called()
        spin.setAlignment.assert_not_called()
        spin.setFixedWidth.assert_not_called()

    def test_editor_commit_uses_the_native_bounds_and_normalizes_display(self):
        for text, expected in ((' 42 ', 42), ('999', 100), ('-99', 0), ('', 20)):
            with self.subTest(text=text):
                state = {'value': 20}

                def set_value(value):
                    state['value'] = min(100, max(0, value))

                field = SimpleNamespace(
                    spin=SimpleNamespace(value=lambda: state['value'], setValue=set_value),
                    editor=Mock(),
                )
                field.editor.text.return_value = text
                field._sync_editor = lambda value: numeric.CompactNumberField._sync_editor(field, value)
                numeric.CompactNumberField.commit(field)
                self.assertEqual(state['value'], expected)
                field.editor.setText.assert_called_once_with(str(expected))

    def test_value_sync_does_not_reset_the_cursor_when_text_is_unchanged(self):
        field = SimpleNamespace(editor=Mock())
        field.editor.text.return_value = '42'
        numeric.CompactNumberField._sync_editor(field, 42)
        field.editor.setText.assert_not_called()
        numeric.CompactNumberField._sync_editor(field, 43)
        field.editor.setText.assert_called_once_with('43')

    def test_validator_rejects_group_separators_accepted_by_the_default_locale(self):
        validator = numeric.CompactNumberField._validator(0, 10000)
        self.assertEqual(validator.validate('1000', 4)[0], numeric.QValidator.Acceptable)
        self.assertEqual(validator.validate('1,000', 5)[0], numeric.QValidator.Invalid)

    def test_invalid_editor_text_fails_instead_of_silently_reusing_the_old_value(self):
        for text in ('1,000', 'invalid', '-'):
            with self.subTest(text=text):
                field = SimpleNamespace(editor=Mock(), spin=Mock(), _sync_editor=Mock())
                field.editor.text.return_value = text
                with self.assertRaises(ValueError):
                    numeric.CompactNumberField.commit(field)
                field.spin.setValue.assert_not_called()

    def test_plugin_config_commits_the_editor_before_reading_the_native_spin_value(self):
        values = {'timeout': 30}
        timeout_field = SimpleNamespace(commit=lambda: values.update(timeout=99))
        dialog = SimpleNamespace(
            kind='king_scuffle_afk',
            block_until_success=SimpleNamespace(isChecked=lambda: False),
            entry_wait_check=SimpleNamespace(isChecked=lambda: False),
            entry_wait_spin=SimpleNamespace(value=lambda: 3),
            wait_timeout=SimpleNamespace(value=lambda: values['timeout']),
            findChildren=Mock(return_value=[timeout_field]),
        )
        self.assertEqual(plugins.PluginSettingsPanel.config(dialog), {
            'wait_timeout_seconds': 99, 'block_until_success': False,
            'entry_wait_enabled': False, 'entry_wait_seconds': 3})
        dialog.findChildren.assert_called_once_with(numeric.CompactNumberField)

    def test_server_config_has_no_login_wait_control(self):
        dialog = SimpleNamespace(
            kind='game_server', findChildren=Mock(return_value=[]),
            server_combo=SimpleNamespace(currentData=lambda: 12),
        )
        self.assertEqual(plugins.PluginSettingsPanel.config(dialog), {
            'server_id': 12,
        })

    def test_integer_spin_keeps_width_and_retains_long_values(self):
        field = Mock()
        numeric.IntegerSpinBox.setValue(field, 10**100)
        field.lineEdit().setText.assert_called_once_with(str(10**100))
        field.setFixedWidth.assert_not_called()
        field.setMaximumWidth.assert_not_called()
