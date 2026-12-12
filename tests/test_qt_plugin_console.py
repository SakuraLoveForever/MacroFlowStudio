"""Plugin console contracts without constructing native widgets."""
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from PySide6.QtCore import QEvent, QMargins, Qt
from PySide6.QtWidgets import QBoxLayout

from macroflow.ui.qt.pages import plugins
from macroflow.core.external_plugins import ExternalPlugin


def bind(page, *names):
    for name in names:
        setattr(page, name, getattr(plugins.PluginsPage, name).__get__(page))


def row(key, title='Plugin', category='本地插件'):
    result = Mock(key=key, category=category, description='Description')
    result.title_label.accessibleName.return_value = title
    result.item.data.return_value = key
    result.item.isHidden.return_value = False
    result.item.setHidden.side_effect = lambda hidden: setattr(result.item.isHidden, 'return_value', hidden)
    result.action_box.findChildren.return_value = []
    return result


class PluginConsoleTests(unittest.TestCase):
    def make_page(self):
        page = Mock(selected_plugin_key='local', _catalog_rows={'local': row('local')})
        page._search_expanded = None
        page._search_query = ''
        page.search_edit.text.return_value = ''
        page.category_combo.currentText.return_value = '全部'
        page.width.return_value = 820
        page._category_headers = {'本地插件': Mock(), '后台入口': Mock()}
        return page

    def test_reflow_uses_independent_viewport_and_wraps_filters(self):
        page = self.make_page()
        page.body_layout.contentsMargins.return_value = QMargins(12, 0, 12, 0)
        page.scroll.viewport.return_value.width.return_value = 530
        page.body.width.return_value = 900
        page.search_edit.minimumSizeHint.return_value.width.return_value = 300
        page.search_edit.minimumWidth.return_value = 120
        page.category_combo.sizeHint.return_value.width.return_value = 230
        page.category_combo.minimumWidth.return_value = 0
        page.filter_row.spacing.return_value = 8
        page.listing.minimumWidth.return_value = 0
        page.listing.minimumSizeHint.return_value.width.return_value = 280
        page.detail_column.minimumWidth.return_value = 0
        page.detail_column.minimumSizeHint.return_value.width.return_value = 250
        page.panels.spacing.return_value = 12
        plugins.PluginsPage._reflow_console(page)
        page.filter_row.setDirection.assert_called_with(QBoxLayout.TopToBottom)
        page.panels.setDirection.assert_called_with(QBoxLayout.TopToBottom)
        page._resize_actions.assert_called_once()

    def test_refresh_missing_selected_plugin_leaves_explicit_empty_state(self):
        page = self.make_page()
        page._external_keys = {'local'}
        page._catalog_rows['builtin'] = row('builtin', category='后台入口')
        page._plugins.return_value = []
        page._capture_catalog_anchor.return_value = ('local', -3, 18, None)
        bind(page, '_filter_plugins', '_selection_changed')
        plugins.PluginsPage._reload_external(page)
        self.assertIsNone(page.selected_plugin_key)
        page.details.setCurrentWidget.assert_called_with(page.empty_detail)
        page.action_stack.setCurrentWidget.assert_called_with(page.empty_actions)
        page.choose_button.setEnabled.assert_called_with(False)
        page.empty_detail.setText.assert_called_with('请选择插件')

    def test_filter_no_match_empties_details_and_selection_only_emits_signal(self):
        page = self.make_page()
        bind(page, '_selection_changed')
        page.search_edit.text.return_value = 'no match'
        plugins.PluginsPage._filter_plugins(page)
        self.assertIsNone(page.selected_plugin_key)
        page.choose_button.setEnabled.assert_called_with(False)
        page.empty_detail.setText.assert_called_with('没有匹配的插件')
        plugins.PluginsPage._choose_plugin(page)
        page.pluginSelected.emit.assert_not_called()
        page.selected_plugin_key = 'local'
        plugins.PluginsPage._choose_plugin(page)
        page.pluginSelected.emit.assert_called_once_with('local')
        page.context.run_external_plugin.assert_not_called()

    def test_catalog_anchor_uses_key_and_pixel_offset(self):
        page = self.make_page()
        page.plugin_list.itemAt.return_value = page._catalog_rows['local'].item
        page.plugin_list.visualItemRect.return_value.top.return_value = -6
        page.plugin_list.horizontalScrollBar.return_value.value.return_value = 19
        anchor = plugins.PluginsPage._capture_catalog_anchor(page)
        self.assertEqual(anchor, ('local', -6, 19, None))
        page.plugin_list.verticalScrollBar.return_value.value.return_value = 40
        plugins.PluginsPage._restore_catalog_anchor(page, anchor)
        page.plugin_list.scrollToItem.assert_called_once()
        page.plugin_list.verticalScrollBar().setValue.assert_called_with(46)
        page.plugin_list.horizontalScrollBar().setValue.assert_called_with(19)

    def test_group_heading_anchor_and_filter_follow_existing_categories(self):
        page = self.make_page()
        heading = page._category_headers['本地插件']
        heading.isHidden.return_value = False
        page.plugin_list.itemAt.return_value = heading
        heading.data.return_value = None
        page.plugin_list.visualItemRect.return_value.top.return_value = -4
        page.plugin_list.horizontalScrollBar.return_value.value.return_value = 9
        anchor = plugins.PluginsPage._capture_catalog_anchor(page)
        self.assertEqual(anchor, (None, -4, 9, '本地插件'))
        page.plugin_list.verticalScrollBar.return_value.value.return_value = 20
        plugins.PluginsPage._restore_catalog_anchor(page, anchor)
        page.plugin_list.scrollToItem.assert_called_with(heading, plugins.QAbstractItemView.PositionAtTop)
        page.plugin_list.verticalScrollBar().setValue.assert_called_with(24)
        plugins.PluginsPage._filter_plugins(page)
        heading.setHidden.assert_called_with(False)
        page._category_headers['后台入口'].setHidden.assert_called_with(True)

    def test_new_category_heading_is_nonselectable_and_rows_stay_in_one_group(self):
        page = self.make_page()
        page._category_headers = {}
        page._catalog_rows = {}
        entry = row('a')
        entry.title_label.toolTip.return_value = ''
        entry.detail.accessibleName.return_value = '就绪'
        with patch.object(plugins, 'QTreeWidgetItem') as factory:
            plugins.PluginsPage._add_catalog_row(page, entry, '后台入口', 'Description')
            header = page._category_headers['后台入口']
            header.setFlags.assert_called_once_with(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            header.setFirstColumnSpanned.assert_called_once_with(True)
            header.setExpanded.assert_called_once_with(False)
            page.plugin_list.addTopLevelItem.assert_called_once_with(header)
            header.addChild.assert_called_once_with(entry.item)

    def test_viewport_resize_reflows_without_rebuilding_or_refreshing_services(self):
        page = self.make_page()
        with patch.object(plugins, 'super', return_value=Mock(), create=True):
            plugins.PluginsPage.eventFilter(page, page.scroll.viewport(), QEvent(QEvent.Resize))
        page._reflow_console.assert_called_once_with()
        page._build_console.assert_not_called()
        page._reload_external.assert_not_called()

    def test_reflow_round_trip_keeps_existing_widgets_and_only_moves_on_mode_change(self):
        page = self.make_page()
        page._compact_layout = None
        page.body_layout.contentsMargins.return_value = QMargins(16, 12, 16, 12)
        for control, width in ((page.search_edit, 150), (page.category_combo, 120),
                               (page.listing, 280), (page.detail_column, 250)):
            control.minimumWidth.return_value = 0
            control.minimumSizeHint.return_value.width.return_value = width
            control.sizeHint.return_value.width.return_value = width
        page.filter_row.spacing.return_value = 12
        page.panels.spacing.return_value = 12
        for width, direction in ((728, QBoxLayout.LeftToRight), (528, QBoxLayout.TopToBottom),
                                 (1080, QBoxLayout.LeftToRight), (1080, QBoxLayout.LeftToRight)):
            page.scroll.viewport.return_value.width.return_value = width
            plugins.PluginsPage._reflow_console(page)
            page.panels.setDirection.assert_called_with(direction)
        self.assertEqual(page.detail_layout.removeWidget.call_count, 3)
        self.assertEqual(page.detail_layout.insertWidget.call_count, 3)
        page._build_console.assert_not_called()
        page.plugin_list.currentItemChanged.connect.assert_not_called()

    def test_catalog_build_connects_original_controls_and_pixel_anchor_mode(self):
        page = self.make_page()
        names = ('QWidget', 'QVBoxLayout', 'QHBoxLayout', 'QBoxLayout', 'QFrame',
                 'PageHeader', 'QLineEdit', 'QComboBox', '_PluginTree', '_PluginCategoryDelegate', 'QStackedWidget',
                 'muted', '_CompactPluginLabel', 'NoticeReporter', 'primary_button',
                 'ghost_button', 'scroll_page')
        patches = {name: Mock(side_effect=lambda *a, **k: Mock()) for name in names}
        patches['QBoxLayout'].LeftToRight = QBoxLayout.LeftToRight
        patches['_PluginTree'].return_value.fontMetrics.return_value.horizontalAdvance.return_value = 24
        # Use one configured tree while all remaining construction stays mocked.
        tree = patches['_PluginTree'].return_value
        patches['_PluginTree'].side_effect = None
        with patch.multiple(plugins, **patches):
            plugins.PluginsPage._build_console(page)
        tree.setVerticalScrollMode.assert_called_once_with(plugins.QAbstractItemView.ScrollPerPixel)
        tree.currentItemChanged.connect.assert_called_once_with(page._selection_changed)
        page.search_edit.textChanged.connect.assert_called_once_with(page._filter_plugins)
        page.category_combo.currentTextChanged.connect.assert_called_once_with(page._category_changed)
        page.scroll.viewport().installEventFilter.assert_called_once_with(page)
        page._populate_categories.assert_called_once()
        page.header.add_action.assert_any_call(page.refresh_button)

    def test_embedded_settings_returns_scroll_focus_without_filter_or_selection_reset(self):
        page = self.make_page()
        trigger = Mock()
        page._catalog_rows['local'].category = '后台入口'
        page.plugin_list.verticalScrollBar.return_value.value.return_value = 37
        page.scroll.verticalScrollBar.return_value.value.return_value = 55
        editor_scroll = Mock()
        with patch.object(plugins, 'PluginSettingsPanel') as panel, patch.object(
                plugins, 'scroll_page', return_value=editor_scroll):
            panel.return_value.title = 'Local'
            plugins.PluginsPage._open_background(page, 'local', trigger)
        page.scroll.verticalScrollBar().setValue.assert_called_with(0)
        page.content.currentWidget.return_value = editor_scroll
        plugins.PluginsPage._close_plugin_settings(page)
        self.assertEqual(page.selected_plugin_key, 'local')
        trigger.setFocus.assert_called_once_with(Qt.OtherFocusReason)
        page.plugin_list.verticalScrollBar().setValue.assert_called_with(37)
        page.scroll.verticalScrollBar().setValue.assert_called_with(55)
        page.search_edit.clear.assert_not_called()
        page.category_combo.setCurrentIndex.assert_not_called()
        editor_scroll.deleteLater.assert_called_once()
        page.refresh_button.hide.assert_called_once()
        page.refresh_button.show.assert_called_once()

    def test_explicit_select_preserves_clear_and_reveal_without_running(self):
        page = self.make_page()
        self.assertFalse(plugins.PluginsPage.select_plugin(page, 'missing'))
        page._close_plugin_settings.assert_not_called()
        self.assertTrue(plugins.PluginsPage.select_plugin(page, 'local'))
        page.search_edit.clear.assert_called_once()
        page.category_combo.setCurrentIndex.assert_called_once_with(0)
        page.plugin_list.scrollToItem.assert_called_once_with(page._catalog_rows['local'].item)
        page.context.run_external_plugin.assert_not_called()

    def test_tab_chain_includes_selected_context_actions_before_choose(self):
        page = self.make_page()
        entry = page._catalog_rows['local']
        buttons = [Mock(), Mock()]
        entry.action_box.findChildren.return_value = buttons
        with patch.object(plugins.QWidget, 'setTabOrder') as tab:
            plugins.PluginsPage._sync_tab_order(page, entry)
        self.assertEqual(tab.call_args_list[0].args, (page.plugin_list, buttons[0]))
        self.assertEqual(tab.call_args_list[-1].args, (buttons[-1], page.choose_button))

    def test_real_reload_rebuilds_local_rows_preserves_key_anchor_and_restores_services_once(self):
        page = self.make_page()
        page.context._resident_services_started = False
        page._external_keys = set()
        page._external_status = {}
        page._catalog_rows = {'builtin': row('builtin', category='后台入口')}
        page.selected_plugin_key = None
        local = ExternalPlugin(Path('plugins/example.py'), 'Example', 'Unique description')
        resident = ExternalPlugin(Path('plugins/resident'), 'Resident', 'Cache', resident={'service': 'test'})
        discovered = [local, resident]
        page._plugins.side_effect = lambda: list(discovered)
        page._capture_catalog_anchor.return_value = (str(local.path), -3, 18, None)
        bind(page, '_add_catalog_row', '_filter_plugins', '_selection_changed')

        def make_row(title, detail, key):
            entry = row(key, title)
            entry.title_label.toolTip.return_value = ''
            entry.detail.accessibleName.return_value = detail
            action = Mock()
            action.text.return_value = '运行'
            entry.action_box.findChildren.return_value = [action]
            return entry

        def make_item(*_):
            item = Mock()
            item.data.return_value = None
            item.setData.side_effect = lambda c, r, key: setattr(item.data, 'return_value', key)
            item.isHidden.return_value = False
            item.setHidden.side_effect = lambda hidden: setattr(item.isHidden, 'return_value', hidden)
            return item

        service = {'installed': Mock(return_value=False), 'install': Mock(), 'uninstall': Mock(),
                   'clean_now': Mock(), 'diagnose': Mock(), 'restore_window': Mock(),
                   'close_client': Mock(), 'display_mode': Mock()}
        with patch.object(plugins, '_PluginRow', side_effect=make_row), patch.object(
                plugins, 'QTreeWidgetItem', side_effect=make_item), patch.object(
                plugins, 'primary_button') as primary, patch.object(
                plugins, 'standard_button') as standard, patch.object(
                plugins, 'danger_button'), patch.object(plugins, 'ghost_button'), patch.object(
                plugins.resident_services, 'service', return_value=service), patch.object(
                plugins.resident_services, 'status_text', return_value='未安装'), patch.object(
                plugins.resident_services, 'ensure_all_started') as restore:
            plugins.PluginsPage._reload_external(page)
            restore.assert_called_once_with(discovered)
            page.selected_plugin_key = str(local.path)
            first_item = page._catalog_rows[str(local.path)].item
            old_button = Mock()
            old_button.text.return_value = '运行'
            page._catalog_rows[str(local.path)].action_box.findChildren.return_value = [old_button]
            page.focusWidget.return_value = old_button
            discovered.reverse()
            plugins.PluginsPage._reload_external(page)
            self.assertEqual(page.selected_plugin_key, str(local.path))
            self.assertIsNot(page._catalog_rows[str(local.path)].item, first_item)
            page.details.setCurrentWidget.assert_called_with(page._catalog_rows[str(local.path)])
            page._restore_catalog_anchor.assert_called_with((str(local.path), -3, 18, None))
            restore.assert_called_once()
            service['install'].assert_not_called()
            service['uninstall'].assert_not_called()
            page.context.run_external_plugin.assert_not_called()
            self.assertIn('安装', [call.args[0] for call in primary.call_args_list])
            self.assertIn('运行', [call.args[0] for call in standard.call_args_list])
            self.assertIn('恢复窗口', [call.args[0] for call in standard.call_args_list])
            new_button = page._catalog_rows[str(local.path)].action_box.findChildren()[0]
            self.assertIsNot(new_button, old_button)
            new_button.setFocus.assert_called_once_with(Qt.OtherFocusReason)
            page.focusWidget.return_value = new_button
            discovered.remove(local)
            plugins.PluginsPage._reload_external(page)
            self.assertIsNone(page.selected_plugin_key)
            page.action_stack.setCurrentWidget.assert_called_with(page.empty_actions)
            page.plugin_list.setFocus.assert_called_with(Qt.OtherFocusReason)

    def test_local_category_explicitly_selects_matching_row_after_real_discovery(self):
        page = self.make_page()
        plugins.PluginsPage._category_changed(page, '本地插件')
        page._reload_external.assert_called_once()
        page._filter_plugins.assert_called_once()

    def test_constructor_preserves_existing_timer_and_playback_signal(self):
        page = Mock()
        with patch.object(plugins, 'super', return_value=Mock(), create=True), patch.object(
                plugins, 'QTimer') as timer:
            plugins.PluginsPage.__init__(page, page.context)
        timer.assert_called_once_with(page)
        page._status_timer.setInterval.assert_called_once_with(1000)
        page._status_timer.timeout.connect.assert_called_once_with(page._refresh_status)
        page.context.playbackEvent.connect.assert_called_once_with(page._on_playback_event)
        page._build_console.assert_called_once()
        page._reload_external.assert_called_once()


if __name__ == '__main__':
    unittest.main()
