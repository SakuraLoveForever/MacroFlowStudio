"""Plugin and settings navigation checks without displaying any windows."""
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.qt.pages import plugins


class PluginTabsTests(unittest.TestCase):
    def test_plugin_catalog_categories_and_settings_shortcut(self):
        self.run_offscreen('''
            from types import SimpleNamespace
            from pathlib import Path
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QLabel, QListWidget, QPushButton, QScrollArea
            from macroflow.core.external_plugins import ExternalPlugin
            from macroflow.ui.qt.pages.settings import SettingsPage
            from macroflow.ui.qt.pages.plugins import PluginsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            context = Mock(settings={}, hotkey_bindings=[], library=[], bound_window=None, bound_title='',
                           disconnect_enabled=False, coordinate_recorder=SimpleNamespace(
                               active=False, path=None, last_position=None))
            settings = SettingsPage(context)
            plugin = ExternalPlugin(Path('plugins/example.py'), '示例插件', '')
            with patch.object(PluginsPage, '_plugins', side_effect=[[], [plugin]]), patch.object(PluginsPage, '_refresh_status'):
                plugins = PluginsPage(context)
                assert plugins.category_combo.currentText() == '全部'
                plugins.category_combo.setCurrentText('本地插件')
                assert plugins.select_plugin(str(plugin.path))
                assert plugins.details.currentWidget().title_label.accessibleName() == '示例插件'
            assert [plugins.category_combo.itemText(i) for i in range(plugins.category_combo.count())] == [
                '全部', '后台入口', '常驻与工具', '奖励与制作', '工作流设置', '本地插件']
            for page, labels in ((settings, ['录制与执行', '目标窗口', '快捷键', '目录与说明', '坐标记录', '私有桌面']),):
                nav, stack = page.categories.navigation, page.categories.stack
                assert isinstance(nav, QListWidget)
                assert [nav.item(i).text() for i in range(nav.count())] == labels
                assert all(isinstance(stack.widget(i), QScrollArea) for i in range(nav.count()))
                for width, height in ((820, 480), (600, 312)):
                    page.resize(width, height)
                    page.ensurePolished()
                    for widget in [page, *page.findChildren(QScrollArea), page.categories]:
                        if widget.layout():
                            widget.layout().setGeometry(widget.rect())
                    assert nav.geometry().right() < stack.geometry().left()
                    assert page.minimumSizeHint().width() <= 600
            assert [button.text() for button in plugins.header.findChildren(QPushButton)
                    if not button.isHidden()] == ['插件目录']
            assert settings.header.isAncestorOf(settings.font_scale_control)
            settings.open_private_desktop_settings()
            assert settings.categories.navigation.currentItem().text() == '私有桌面'
            assert settings.categories.stack.currentWidget().isAncestorOf(settings.private_desktop_button)
        ''')

    def test_sweep_row_is_in_resident_category_and_calls_its_existing_handler(self):
        page = SimpleNamespace(_open_resident_plugin=Mock())
        group, layout = Mock(), Mock()
        with (patch.object(plugins, '_plugin_group', return_value=(group, layout)),
              patch.object(plugins, '_PluginRow', side_effect=lambda *_: Mock()) as rows,
              patch.object(plugins, 'standard_button') as buttons):
            self.assertIs(plugins.PluginsPage._build_resident_group(page), group)

        index = next(index for index, args in enumerate(rows.call_args_list) if args.args[0] == '冒险火力扫荡')
        buttons.call_args_list[index].args[1](False)
        page._open_resident_plugin.assert_called_once_with('adventure_sweep')

    def test_outfit_row_opens_the_existing_batch_outfit_dialog(self):
        page = SimpleNamespace(context=object())
        def open_tool(kind):
            plugins.PluginsPage._open_resident_plugin(page, kind)
        page._open_resident_plugin = open_tool
        group, layout = Mock(), Mock()
        with (patch.object(plugins, '_plugin_group', return_value=(group, layout)),
              patch.object(plugins, '_PluginRow', side_effect=lambda *_: Mock()) as rows,
              patch.object(plugins, 'standard_button') as buttons,
              patch('macroflow.ui.qt.role_outfit_dialog.open_role_outfit_window') as open_outfit):
            plugins.PluginsPage._build_resident_group(page)
            for index, row in enumerate(rows.call_args_list):
                if row.args[0] == '角色一键换装':
                    buttons.call_args_list[index].args[1](False)
                    break

        open_outfit.assert_called_once_with(page.context, page)

    def test_outfit_row_displays_live_service_state(self):
        outfit = Mock()
        label = Mock()
        page = SimpleNamespace(context=SimpleNamespace(warehouse_service=SimpleNamespace(outfit=outfit)),
                               _role_outfit_label=label)
        outfit.snapshot.return_value = {'running': False, 'reason': '仓库与角色已同步'}
        plugins.PluginsPage._refresh_resident_plugins(page)
        label.setText.assert_called_once_with('仓库与角色已同步')

        outfit.snapshot.return_value = {'running': True, 'reason': '仓库与角色已同步'}
        plugins.PluginsPage._refresh_resident_plugins(page)
        label.setText.assert_called_with('正在换装')

    def test_plugin_settings_save_and_cancel_return_to_same_list(self):
        self.run_offscreen('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QPushButton
            from macroflow.core.workflow_plugins import PROCESS_ABSENCE_RESTART
            from macroflow.services import plugin_settings
            from macroflow.ui.qt.pages.plugins import PluginSettingsPanel, PluginsPage, _PluginRow
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            assert not hasattr(PluginsPage, '_import_plugin')
            def button(root, text):
                return next(b for b in root.findChildren(QPushButton) if b.text() == text)
            Path('.tmp').mkdir(exist_ok=True)
            with TemporaryDirectory(dir='.tmp') as folder, patch.object(
                    plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder) / 'plugins.json'), patch.object(
                    PluginsPage, '_plugins', return_value=[]), patch.object(PluginsPage, '_refresh_status'):
                page = PluginsPage(Mock(disconnect_enabled=True))
                page.category_combo.setCurrentText('工作流设置')
                page.select_plugin(PROCESS_ABSENCE_RESTART)
                list_page = page.catalog
                scrollbar = page.plugin_list.verticalScrollBar()
                scrollbar.setRange(0, 100)
                scrollbar.setValue(37)
                row = page.details.currentWidget()
                trigger = button(row.action_box, '设置')
                trigger.click()
                panel = page.findChild(PluginSettingsPanel)
                assert panel is not None and not panel.isWindow()
                assert page.catalog.isHidden()
                assert page.header.title_label.text() == '进程缺失重启'
                assert page.header.subtitle_label.text() == '插件 / 工作流设置 / 进程缺失重启'
                panel.process_edit.edit.setText('example.exe')
                panel.minutes_spin.setValue(5)
                button(panel, '预检参数').click()
                assert '预检通过' in panel.saved_hint.text()
                assert not plugin_settings.PLUGIN_SETTINGS_PATH.exists()
                button(panel, '保存参数').click()
                assert not panel.saved_hint.isHidden()
                assert plugin_settings.get_plugin_settings(PROCESS_ABSENCE_RESTART) == {
                    'process_name': 'example.exe', 'duration_ms': 300000}
                panel.minutes_spin.setValue(8)
                button(panel, '取消').click()
                assert not page.catalog.isHidden()
                assert page.selected_plugin_key == PROCESS_ABSENCE_RESTART
                assert page.content.currentWidget() is list_page
                assert scrollbar.value() == 37
                assert page.focusWidget() is trigger
                trigger.click()
                reopened = page.findChild(PluginSettingsPanel)
                assert reopened.minutes_spin.value() == 5
                button(page.header, '返回插件列表').click()
                assert page.header.title_label.text() == '插件'
                assert page.content.currentWidget() is list_page
            assert not page.isVisible()
        ''')

    def run_offscreen(self, code):
        result = subprocess.run(
            [sys.executable, '-c', textwrap.dedent(code)],
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
            capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
