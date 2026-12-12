"""The generated plugin settings dialog renders grouped checkboxes and saves config.json."""
import os
import subprocess
import sys
import textwrap
import unittest


class PluginConfigDialogTests(unittest.TestCase):
    def run_qt(self, code):
        result = subprocess.run([sys.executable, '-c', textwrap.dedent(code)], capture_output=True,
                                text=True, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_grouped_checkboxes_round_trip_to_config_json(self):
        self.run_qt('''
            import json, tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QSpinBox, QLineEdit
            from macroflow.core.plugin_config import normalize_schema
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.plugin_config_dialog import PluginConfigDialog

            app = QApplication([])
            apply_theme(app)
            folder = Path(tempfile.mkdtemp())
            fields = normalize_schema({"title": "测试设置", "fields": [
                {"key": "hide", "label": "隐藏窗口", "type": "bool", "default": True, "group": "开关"},
                {"key": "keepalive", "label": "后台保活", "type": "bool", "default": False, "group": "开关"},
                {"key": "size", "label": "目标尺寸", "type": "size", "default": [1280, 720], "group": "参数"},
                {"key": "seconds", "label": "时长", "type": "int", "default": 0, "min": 0, "max": 60,
                 "unit": "秒", "group": "参数"},
                {"key": "folder", "label": "目录", "type": "text", "default": "", "group": "参数"},
            ]})
            plugin = SimpleNamespace(name='测试插件', path=folder, has_settings=True,
                                     settings={'title': '测试设置', 'fields': fields})
            dialog = PluginConfigDialog(plugin)
            assert dialog.windowTitle() == '测试设置'
            title = dialog.findChild(QLabel, 'DialogTitle')
            assert title is not None and title.text() == '测试设置'
            boxes = dialog.findChildren(QCheckBox)
            assert [box.text() for box in boxes] == ['隐藏窗口', '后台保活'], boxes
            assert [box.isChecked() for box in boxes] == [True, False]
            assert len(dialog.findChildren(QSpinBox)) == 1       # 分辨率改成下拉，只剩一个整数字段
            edits = [e for e in dialog.findChildren(QLineEdit) if not isinstance(e.parentWidget(), QSpinBox)]
            assert len(edits) == 1, [e.placeholderText() for e in edits]

            dialog.read_values({'hide': False, 'keepalive': True, 'size': [1920, 1080],
                                'seconds': 7, 'folder': 'C:/micro'})
            assert dialog.values() == {'hide': False, 'keepalive': True, 'size': [1920, 1080],
                                       'seconds': 7, 'folder': 'C:/micro'}, dialog.values()
            dialog.accept()
            data = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
            assert data == {'hide': False, 'keepalive': True, 'size': [1920, 1080],
                            'seconds': 7, 'folder': 'C:/micro'}, data

            reopened = PluginConfigDialog(plugin)
            assert reopened.values()['size'] == [1920, 1080]
            assert reopened.values()['hide'] is False
            reopened.reset_to_defaults()
            assert reopened.values()['hide'] is True and reopened.values()['seconds'] == 0
            reopened.reject()
            assert json.loads((folder / 'config.json').read_text(encoding='utf-8'))['hide'] is False

            empty = SimpleNamespace(name='空插件', path=folder, has_settings=False, settings=None)
            blank = PluginConfigDialog(empty)
            assert blank.windowTitle() == '空插件'
            assert blank.values() == {}
            assert not blank.findChildren(QCheckBox)
            dialog.deleteLater(); reopened.deleteLater(); blank.deleteLater()
        ''')

    def test_spin_bounds_come_from_the_schema(self):
        self.run_qt('''
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication, QSpinBox
            from macroflow.core.plugin_config import normalize_schema
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.plugin_config_dialog import PluginConfigDialog

            app = QApplication([])
            apply_theme(app)
            fields = normalize_schema({"fields": [
                {"key": "wait", "label": "等待", "type": "int", "default": 500,
                 "min": 200, "max": 9000, "step": 100, "unit": "毫秒"},
            ]})
            plugin = SimpleNamespace(name='范围插件', path=Path(tempfile.mkdtemp()), has_settings=True,
                                     settings={'title': '范围', 'fields': fields})
            dialog = PluginConfigDialog(plugin)
            spin = dialog.findChildren(QSpinBox)[0]
            assert (spin.minimum(), spin.maximum(), spin.value()) == (200, 9000, 500)
            assert spin.singleStep() == 100
            dialog.read_values({'wait': 100000})
            assert spin.value() == 9000
            dialog.deleteLater()
        ''')


    def test_folder_field_has_browse_and_open_and_size_has_capture(self):
        self.run_qt('''
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from unittest import mock
            from PySide6.QtWidgets import QApplication, QPushButton, QSpinBox
            from macroflow.core.plugin_config import normalize_schema
            from macroflow.execution.microclient_window_tools import WindowSnapshot
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.plugin_config_dialog import PluginConfigDialog

            app = QApplication([])
            apply_theme(app)
            fields = normalize_schema({"fields": [
                {"key": "dir", "label": "微端目录", "type": "folder", "default": ""},
                {"key": "size", "label": "目标客户区", "type": "size", "default": [1280, 720]},
            ]})
            plugin = SimpleNamespace(name='面板', path=Path(tempfile.mkdtemp()), has_settings=True,
                                     settings={'title': '面板', 'fields': fields})
            dialog = PluginConfigDialog(plugin)
            texts = [b.text() for b in dialog.findChildren(QPushButton)]
            assert '浏览…' in texts and '打开' in texts, texts
            assert '用当前窗口' in texts, texts

            fake = WindowSnapshot(1, '生死狙击', 'SSJJ_MainWnd', 'MicroClient.exe', True, False,
                                  (0, 0, 1300, 800), (1918, 1050))
            with mock.patch('macroflow.execution.microclient_window_tools.main_window', return_value=fake):
                dialog.capture_client_size(dialog.controls['size'])
            values = dialog.values()
            assert values['size'] == [1918, 1050], values
            assert '1918' in dialog.note_label.text(), dialog.note_label.text()

            dialog.controls['dir'].setText('E:/SSJJ-4399/MicroClient64')
            assert dialog.values()['dir'] == 'E:/SSJJ-4399/MicroClient64'
            with mock.patch('macroflow.ui.qt.plugin_config_dialog.QFileDialog.getExistingDirectory',
                            return_value='D:/picked/microclient'):
                dialog.pick_folder(dialog.controls['dir'])
            assert dialog.values()['dir'].endswith('microclient'), dialog.values()
            dialog.deleteLater()
        ''')


    def test_only_common_resolutions_are_presets(self):
        from macroflow.ui.qt.plugin_config_dialog import SIZE_PRESETS

        self.assertEqual(SIZE_PRESETS, ((1024, 768), (1280, 720), (1366, 768),
                                        (1600, 900), (1920, 1080), (2560, 1440)))
        self.run_qt('''
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication, QComboBox
            from macroflow.core.plugin_config import normalize_schema
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.plugin_config_dialog import PluginConfigDialog

            app = QApplication([])
            apply_theme(app)
            fields = normalize_schema({"fields": [
                {"key": "size", "label": "目标客户区", "type": "size"},
            ]})
            plugin = SimpleNamespace(name='p', path=Path(tempfile.mkdtemp()), has_settings=True,
                                     settings={'title': 'p', 'fields': fields})
            dialog = PluginConfigDialog(plugin)
            combo = dialog.findChildren(QComboBox)[0]
            assert combo.count() == 6, [combo.itemText(i) for i in range(combo.count())]
            assert combo.currentData() == (1920, 1080), combo.currentData()
            dialog.deleteLater()
        ''')


    def test_dependent_field_is_disabled_until_its_switch_is_on(self):
        self.run_qt('''
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox
            from macroflow.core.plugin_config import normalize_schema
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.plugin_config_dialog import PluginConfigDialog

            app = QApplication([])
            apply_theme(app)
            fields = normalize_schema({"fields": [
                {"key": "lock_size", "label": "锁定客户区分辨率", "type": "bool", "default": False},
                {"key": "target_size", "label": "目标客户区", "type": "size",
                 "default": [1920, 1080], "enabled_by": "lock_size"},
            ]})
            plugin = SimpleNamespace(name='p', path=Path(tempfile.mkdtemp()), has_settings=True,
                                     settings={'title': 'p', 'fields': fields})
            dialog = PluginConfigDialog(plugin)
            box = dialog.findChildren(QCheckBox)[0]
            combo = dialog.findChildren(QComboBox)[0]
            assert not box.isChecked()
            assert not combo.isEnabled(), '未勾选时目标分辨率应置灰'
            box.setChecked(True)
            assert combo.isEnabled()
            box.setChecked(False)
            assert not combo.isEnabled()
            dialog.deleteLater()
        ''')


    def test_hints_are_tooltips_not_extra_lines(self):
        self.run_qt('''
            import tempfile
            from pathlib import Path
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication, QCheckBox, QLabel
            from macroflow.core.plugin_config import normalize_schema
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.plugin_config_dialog import PluginConfigDialog

            app = QApplication([])
            apply_theme(app)
            hint = '默认关闭；打开后才动窗口'
            fields = normalize_schema({"fields": [
                {"key": "lock", "label": "锁定分辨率", "type": "bool", "default": False, "hint": hint},
            ]})
            plugin = SimpleNamespace(name='p', path=Path(tempfile.mkdtemp()), has_settings=True,
                                     settings={'title': 'p', 'fields': fields})
            dialog = PluginConfigDialog(plugin)
            box = dialog.findChildren(QCheckBox)[0]
            assert box.toolTip() == hint, box.toolTip()
            texts = [label.text() for label in dialog.findChildren(QLabel)]
            assert hint not in texts, texts          # 说明不再占单独一行
            dialog.deleteLater()
        ''')


if __name__ == '__main__':
    unittest.main()
