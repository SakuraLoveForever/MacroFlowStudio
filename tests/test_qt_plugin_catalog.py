"""Approved plugin catalog behavior, exercised offscreen without showing widgets."""
import os
import subprocess
import sys
import textwrap
import unittest


class PluginCatalogTests(unittest.TestCase):
    def test_catalog_selection_filter_refresh_and_existing_actions(self):
        code = textwrap.dedent('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QEvent, Qt
            from PySide6.QtGui import QKeyEvent
            from PySide6.QtWidgets import QApplication, QPushButton
            from macroflow.core.external_plugins import ExternalPlugin
            from macroflow.core.workflow_plugins import visible_background_plugins
            from macroflow.services import plugin_settings
            from macroflow.ui.qt.pages import plugins
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            script = ExternalPlugin(Path('plugins/example.py'), 'Example', 'Unique description marker')
            resident = ExternalPlugin(Path('plugins/resident'), 'Resident', 'Cache cleanup', resident={'service': 'test'})
            configurable = ExternalPlugin(Path('plugins/configurable'), 'Configurable', 'Settings example',
                settings={'fields': [{'key': 'enabled', 'type': 'bool', 'label': 'Enabled', 'default': True}]})
            discovered = [script, resident, configurable]
            service = {'installed': Mock(return_value=False), 'install': Mock(), 'uninstall': Mock(),
                       'clean_now': Mock(return_value=[]), 'diagnose': Mock(return_value=[]),
                       'display_mode': Mock(), 'restore_window': Mock(), 'close_client': Mock()}
            context = Mock(disconnect_enabled=False, settings={}, _resident_services_started=False)
            with patch.object(plugins.PluginsPage, '_plugins', side_effect=lambda: list(discovered)), \
                 patch.object(plugins.PluginsPage, '_refresh_status'), \
                 patch.object(plugins.resident_services, 'service', return_value=service), \
                 patch.object(plugins.resident_services, 'status_text', return_value='未安装'), \
                 patch.object(plugins.resident_services, 'ensure_all_started') as restore:
                page = plugins.PluginsPage(context)
                assert hasattr(page, 'plugin_list'), 'Approved catalog must expose a selectable plugin list'
                expected = set(visible_background_plugins()) | {
                    'adventure', 'participation_weekly', 'game_server', 'process_absence_restart', 'disconnect', 'battle_map',
                    'ssjj_rift', 'rift_dispatch', 'forever_land', 'adventure_sweep', 'collection_vouchers',
                    'role_outfit', 'workshop', 'rewards', 'homeland', *(str(p.path) for p in discovered)}
                assert set(page._catalog_rows) == expected
                assert page.category_combo.currentText() == '全部'
                assert page.category_combo.count() == 6
                restore.assert_called_once_with(discovered)
                chosen = []
                page.pluginSelected.connect(chosen.append)
                assert page.select_plugin(str(resident.path))
                assert page.details.currentWidget().title_label.accessibleName() == 'Resident'
                service['install'].assert_not_called()
                context.run_external_plugin.assert_not_called()
                page.choose_button.click()
                assert chosen == [str(resident.path)]
                service['install'].assert_not_called()
                install = next(button for button in page.action_stack.currentWidget().findChildren(QPushButton)
                               if button.text() == '安装')
                install.click()
                service['install'].assert_called_once_with(resident, context.settings)
                assert page.selected_plugin_key == str(resident.path)
                assert {button.text() for button in page.action_stack.currentWidget().findChildren(QPushButton)} == {
                    '安装', '立即清理', '画面模式', '恢复窗口', '结束微端', '诊断', '文件夹'}
                page.search_edit.setText('DESCRIPTION MARKER')
                assert page.selected_plugin_key == str(script.path)
                visible = [key for key, row in page._catalog_rows.items() if not row.item.isHidden()]
                assert visible == [str(script.path)]
                page.search_edit.setText('no matching plugin')
                assert page.selected_plugin_key is None and not page.choose_button.isEnabled()
                assert page.details.currentWidget() is page.empty_detail
                assert page.select_plugin('battle_map')
                with patch.object(page, '_open_resident_plugin') as open_tool:
                    page.action_stack.currentWidget().findChild(QPushButton).click()
                    open_tool.assert_called_once_with('battle_map')
                assert page.select_plugin(str(script.path))
                page._reload_external()
                assert page.selected_plugin_key == str(script.path)
                discovered.reverse()
                page._reload_external()
                assert page.selected_plugin_key == str(script.path)
                assert page.details.currentWidget().title_label.accessibleName() == 'Example'
                page.action_stack.currentWidget().findChild(QPushButton).click()
                context.run_external_plugin.assert_called_once_with(script.path, '插件 · Example')
                assert page.selected_plugin_key == str(script.path)
                assert page._catalog_rows[str(script.path)].item.text(2) == '运行中…'
                page._on_playback_event({'kind': 'finished', 'label': '插件 · Example', 'ok': True})
                assert page._catalog_rows[str(script.path)].item.text(2) == '完成'
                discovered.remove(script)
                page._reload_external()
                assert page.selected_plugin_key is None
                assert page.details.currentWidget() is page.empty_detail
                assert page.action_stack.currentWidget() is page.empty_actions
                assert not page.choose_button.isEnabled()
                assert str(script.path) not in page._catalog_rows
                assert not page.select_plugin('missing')
                assert page.select_plugin(str(configurable.path))
                with patch('macroflow.ui.qt.plugin_config_dialog.open_plugin_config') as config:
                    page._open_plugin_settings(configurable)
                    config.assert_called_once_with(page, configurable)
                    assert page.selected_plugin_key == str(configurable.path)
                assert page.select_plugin('process_absence_restart')
                trigger = page.action_stack.currentWidget().findChild(QPushButton)
                with TemporaryDirectory(dir='.tmp') as folder, patch.object(
                        plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder) / 'plugins.json'):
                    trigger.click()
                    assert page.catalog.isHidden()
                    panel = page.findChild(plugins.PluginSettingsPanel)
                    assert panel.kind == 'process_absence_restart'
                    assert page.header.subtitle_label.text() == '插件 / 工作流设置 / 进程缺失重启'
                    page._close_plugin_settings()
                    assert page.selected_plugin_key == 'process_absence_restart'
                    assert page.content.currentWidget() is page.catalog
                    assert page.focusWidget() is trigger
                    trigger.click()
                    editor_scroll = page.content.currentWidget()
                    editor_scroll.widget().minutes_spin.setValue(9)
                    assert not page.select_plugin('unknown-plugin')
                    assert page.content.currentWidget() is editor_scroll
                    assert editor_scroll.widget().minutes_spin.value() == 9
                    assert page.selected_plugin_key == 'process_absence_restart'
                    assert page.select_plugin('adventure')
                    assert page.content.currentWidget() is page.catalog
                    assert page.selected_plugin_key == 'adventure'
                    assert page.details.currentWidget() is page._catalog_rows['adventure']
                    assert page.header.title_label.text() == '插件'
                    assert page.back_button.isHidden()
                    assert not page.search_edit.isHidden()
                    assert not plugin_settings.PLUGIN_SETTINGS_PATH.exists()
                page._close_plugin_settings()
                assert page.content.count() == 1
                page.category_combo.setCurrentText('本地插件')
                assert page.selected_plugin_key in {str(p.path) for p in discovered}
                page.plugin_list.setCurrentItem(page._catalog_rows[str(configurable.path)].item)
                page.plugin_list.setFocus()
                app.sendEvent(page.plugin_list, QKeyEvent(QEvent.KeyPress, Qt.Key_Down, Qt.NoModifier))
                assert page.selected_plugin_key == str(resident.path)
                context.run_external_plugin.assert_called_once()
                restore.assert_called_once()
                for width, height in ((820, 480), (600, 312)):
                    assert page.select_plugin(str(resident.path))
                    page.resize(width, height)
                    page.ensurePolished()
                    for widget in [page, page.body, page.content, page.catalog, page.action_panel]:
                        widget.layout().setGeometry(widget.rect())
                    page._reflow_console()
                    page._resize_actions()
                    assert page.minimumSizeHint().width() <= 600, page.minimumSizeHint().toTuple()
                    assert not page.isVisible()
                page.deleteLater()
                app.sendPostedEvents(None, QEvent.DeferredDelete)
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                                encoding='utf-8', timeout=60,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
