"""Settings/management console contracts; no native widget construction."""
from contextlib import ExitStack
from unittest.mock import Mock, patch
import unittest

from PySide6.QtCore import QEvent, QMargins, QSize, Qt
from PySide6.QtWidgets import QBoxLayout, QListView
from macroflow.ui.qt.widgets import category_pages
from macroflow.ui.qt.pages import settings
from macroflow.ui.qt.pages.settings import SettingsPage
from macroflow.ui.qt import app, theme
from macroflow.ui.qt.app import MainWindow


def category_page():
    page = Mock(_compact=None, _current_row=-1, _content_scroll_positions={},
                _navigation_offset=96, _reflowing=False)
    page._capture_scroll_position = category_pages.CategoryPages._capture_scroll_position.__get__(page)
    page._restore_scroll_position = category_pages.CategoryPages._restore_scroll_position.__get__(page)
    page.scroll.viewport.return_value.width.return_value = 728
    page.body_layout.contentsMargins.return_value = QMargins()
    page.body_layout.spacing.return_value = 12
    page.body_layout.minimumSize.return_value = QSize(400, 740)
    page.scroll.viewport.return_value.height.return_value = 280
    page.navigation.count.return_value = 7
    page.navigation.frameWidth.return_value = 6
    page.navigation.height.return_value = 84
    page.navigation.fontMetrics.return_value.height.return_value = 20
    page.navigation.fontMetrics.return_value.horizontalAdvance.side_effect = lambda text: len(text) * 12
    page._items = [Mock() for _ in range(7)]
    for item, title in zip(page._items, ('录制与执行', '目标窗口', '快捷键', '目录与说明', '坐标记录', '新建默认值', '私有桌面')):
        item.text.return_value = title
        item.sizeHint.return_value = QSize(0, 36)
    page.navigation.item.side_effect = lambda index: page._items[index]
    page.stack.currentWidget.return_value.widget.return_value.sizeHint.return_value = QSize(400, 660)
    page.stack.currentWidget.return_value.widget.return_value.minimumSizeHint.return_value = QSize(200, 200)
    page.stack.currentWidget.return_value.widget.return_value.hasHeightForWidth.return_value = False
    return page


class CategoryConsoleTests(unittest.TestCase):
    def test_navigation_reflows_using_viewport_not_expanded_body(self):
        page = category_page()
        page.body.width.return_value = 1000
        for width, direction, flow in ((728, QBoxLayout.LeftToRight, QListView.TopToBottom),
                (528, QBoxLayout.TopToBottom, QListView.LeftToRight),
                (1104, QBoxLayout.LeftToRight, QListView.TopToBottom)):
            page.scroll.viewport.return_value.width.return_value = width
            category_pages.CategoryPages._reflow(page)
            page.body_layout.setDirection.assert_called_with(direction)
            page.navigation.setFlow.assert_called_with(flow)
        page.navigation.clear.assert_not_called()
        page.navigation.currentRowChanged.connect.assert_not_called()
        page.stack.setCurrentIndex.assert_not_called()

    def test_compact_navigation_keeps_all_seven_labels_and_content_reachable(self):
        page = category_page()
        page.scroll.viewport.return_value.width.return_value = 528
        category_pages.CategoryPages._reflow(page)
        page.navigation.setWrapping.assert_called_with(True)
        self.assertGreaterEqual(page.navigation.setFixedHeight.call_args.args[0], 64)
        page.stack.setMinimumHeight.assert_called_with(660)
        page.navigation.setHorizontalScrollBarPolicy.assert_called_with(Qt.ScrollBarAlwaysOff)
        page.navigation.item.assert_any_call(6)

    def test_font_growth_increases_navigation_rows_without_rebuilding_fields(self):
        page = category_page()
        page.scroll.viewport.return_value.width.return_value = 528
        category_pages.CategoryPages._reflow(page)
        normal = page.navigation.setFixedHeight.call_args.args[0]
        page.navigation.fontMetrics.return_value.horizontalAdvance.side_effect = lambda text: len(text) * 24
        page.navigation.fontMetrics.return_value.height.return_value = 36
        category_pages.CategoryPages._reflow(page)
        self.assertGreater(page.navigation.setFixedHeight.call_args.args[0], normal)
        for item in page._items:
            item.setSizeHint.assert_called_with(QSize(0, 52))
        page.stack.clear.assert_not_called()
        page.navigation.setCurrentRow.assert_not_called()

    def test_page_switch_changes_only_stack_not_settings_or_scroll_positions(self):
        page = category_page()
        category_pages.CategoryPages._show_page(page, 4)
        page.stack.setCurrentIndex.assert_called_once_with(4)
        page._reflow.assert_called_once_with(preserve_position=False)
        page.scroll.verticalScrollBar.return_value.setValue.assert_not_called()
        page.context.save_settings.assert_not_called()

    def test_resize_and_font_layout_request_only_reflow_existing_content(self):
        page = category_page()
        with patch.object(category_pages, 'super', return_value=Mock(), create=True):
            category_pages.CategoryPages.eventFilter(page, page.scroll.viewport(), QEvent(QEvent.Resize))
            category_pages.CategoryPages.eventFilter(page, page.body, QEvent(QEvent.LayoutRequest))
        self.assertEqual(page._reflow.call_count, 2)
        page._populate_categories.assert_not_called()


class ManagementConsoleTests(unittest.TestCase):
    def page(self):
        page = Mock()
        page.management_body_layout.contentsMargins.return_value = QMargins(16, 12, 16, 12)
        page.management_scroll.viewport.return_value.width.return_value = 728
        page.management_tabs.spacing.return_value = 8
        page.management_tool_buttons = {key: Mock() for key in ('delay', 'repository', 'rooms', 'recognition')}
        for button in page.management_tool_buttons.values():
            button.minimumWidth.return_value = 0
            button.minimumSizeHint.return_value.width.return_value = 110
            button.sizeHint.return_value.width.return_value = 120
        page._management_columns = None
        page._management_tool = None
        page._management_scroll_positions = {}
        page.management_scroll.viewport.return_value.height.return_value = 260
        page.management_body_layout.minimumSize.return_value = QSize(400, 300)
        page.management_panels = {key: Mock() for key in page.management_tool_buttons}
        return page

    def test_management_tabs_reflow_four_to_two_using_independent_viewport(self):
        page = self.page()
        page.management_body.width.return_value = 1200
        for width, columns in ((728, 4), (528, 2), (1104, 4)):
            page.management_scroll.viewport.return_value.width.return_value = width
            MainWindow._reflow_management_tools(page)
            self.assertEqual(page._management_columns, columns)
        self.assertEqual(page.management_tabs.addWidget.call_count, 12)
        page.context.start_workflow.assert_not_called()

    def test_management_large_fonts_allow_one_column_and_do_not_reconnect(self):
        page = self.page()
        for button in page.management_tool_buttons.values():
            button.sizeHint.return_value.width.return_value = 300
        page.management_scroll.viewport.return_value.width.return_value = 528
        MainWindow._reflow_management_tools(page)
        self.assertEqual(page._management_columns, 1)
        for button in page.management_tool_buttons.values():
            button.clicked.connect.assert_not_called()

    def test_local_tool_switch_restores_its_scroll_and_reselect_does_not_reset(self):
        page = self.page()
        page._management_tool = 'delay'
        page._management_scroll_positions = {'rooms': 65}
        page.management_scroll.verticalScrollBar.return_value.value.return_value = 120
        MainWindow._select_management_panel(page, 'rooms')
        self.assertEqual(page._management_scroll_positions['delay'], 120)
        page.management_scroll.verticalScrollBar().setValue.assert_called_once_with(65)
        page.management_scroll.verticalScrollBar().setValue.reset_mock()
        MainWindow._select_management_panel(page, 'rooms')
        page.management_scroll.verticalScrollBar().setValue.assert_not_called()

    def test_select_panel_only_changes_visible_tool_and_real_labels(self):
        page = self.page()
        MainWindow._select_management_panel(page, 'rooms')
        for key, panel in page.management_panels.items():
            panel.setVisible.assert_called_once_with(key == 'rooms')
            page.management_tool_buttons[key].setChecked.assert_called_once_with(key == 'rooms')
        page.management_header.set_title.assert_called_once_with('管理 · 房间设置')
        page.page_breadcrumb.setText.assert_called_once_with('房间设置')
        page._schedule_task.assert_not_called()
        page._configure_room_action.assert_not_called()


class AssemblyAndStateTests(unittest.TestCase):
    def test_category_constructor_and_add_page_keep_one_navigation_connection(self):
        page = Mock()
        page._show_page = Mock()
        with ExitStack() as stack:
            controls = {name: stack.enter_context(patch.object(category_pages, name))
                for name in ('QWidget', 'QBoxLayout', 'QHBoxLayout', 'QListWidget', 'QListWidgetItem',
                             'QStackedWidget', 'scroll_page')}
            controls['QBoxLayout'].LeftToRight = QBoxLayout.LeftToRight
            controls['QListWidget'].return_value.fontMetrics.return_value.height.return_value = 20
            stack.enter_context(patch.object(category_pages, 'super', return_value=Mock(), create=True))
            category_pages.CategoryPages.__init__(page, '设置分类')
            child = Mock()
            category_pages.CategoryPages.add_page(page, '坐标记录', child, hint='记录坐标')
        page.navigation.currentRowChanged.connect.assert_called_once_with(page._show_page)
        page.stack.addWidget.assert_called_once_with(child)
        page.navigation.addItem.assert_called_once_with(controls['QListWidgetItem'].return_value)
        page.scroll.viewport().installEventFilter.assert_called_once_with(page)
        page.body.installEventFilter.assert_called_once_with(page)
        controls['scroll_page'].assert_called_once_with(page.body)

    def test_category_compact_switch_restores_each_saved_scroll_without_rebinding(self):
        page = category_page()
        page._compact = True
        page._current_row = 0
        page._content_scroll_positions = {4: 49}
        page.scroll.verticalScrollBar.return_value.value.return_value = 73
        category_pages.CategoryPages._show_page(page, 4)
        self.assertEqual(page._content_scroll_positions, {0: -23, 4: 49})
        page._reflow.assert_called_once_with(preserve_position=False)
        category_pages.CategoryPages._restore_scroll_position(page)
        page.scroll.verticalScrollBar().setValue.assert_called_once_with(145)
        page.stack.setCurrentIndex.assert_called_once_with(4)
        page.context.save_settings.assert_not_called()
        page.navigation.currentRowChanged.connect.assert_not_called()

    def test_resize_between_sidebar_and_wrapped_navigation_preserves_content_anchor(self):
        page = category_page()
        page._compact = False
        page._current_row = 0
        page.navigation.height.return_value = 84
        current = page.stack.currentWidget.return_value
        current.verticalScrollBar.return_value.value.return_value = 180
        page.scroll.viewport.return_value.width.return_value = 528
        category_pages.CategoryPages._reflow(page)
        page.scroll.verticalScrollBar().setValue.assert_called_with(276)
        page.scroll.verticalScrollBar.return_value.value.return_value = 276
        page.scroll.viewport.return_value.width.return_value = 728
        category_pages.CategoryPages._reflow(page)
        current.verticalScrollBar().setValue.assert_called_with(180)
        page.stack.setMinimumHeight.assert_called_with(0)
        current.setVerticalScrollBarPolicy.assert_called_with(Qt.ScrollBarAsNeeded)

    def test_compact_content_uses_real_height_for_width_and_accounts_for_navigation_frame(self):
        page = category_page()
        page.scroll.viewport.return_value.width.return_value = 528
        child = page.stack.currentWidget.return_value.widget.return_value
        child.hasHeightForWidth.return_value = True
        child.heightForWidth.return_value = 940
        category_pages.CategoryPages._reflow(page)
        child.heightForWidth.assert_called_once_with(528)
        page.stack.setMinimumHeight.assert_called_with(940)
        grid = page.navigation.setGridSize.call_args.args[0]
        self.assertEqual(grid.width(), (528 - 12) // 4)
        page.stack.currentWidget().setVerticalScrollBarPolicy.assert_called_with(Qt.ScrollBarAlwaysOff)

    def test_settings_population_preserves_all_categories_and_original_card_builders(self):
        page = Mock()
        page.categories.navigation.count.return_value = 7
        SettingsPage._populate_categories(page)
        self.assertEqual([call.args[0] for call in page._add_category.call_args_list],
            ['录制与显示', '执行行为', '目标窗口', '快捷键', '目录与说明', '坐标记录', '新建默认值', '私有桌面'])
        self.assertEqual(page._private_desktop_index, 7)
        page.categories.navigation.setCurrentRow.assert_called_once_with(0)
        page._build_recording_card.assert_called_once_with()
        page._build_execution_card.assert_called_once_with()
        page._build_new_defaults_card.assert_called_once_with()
        SettingsPage.open_private_desktop_settings(page)
        page.categories.navigation.setCurrentRow.assert_called_with(7)
        page.context.save_settings.assert_not_called()

    def test_recording_card_preserves_checks_actions_and_reduced_motion_connection(self):
        page = Mock()
        page.context.settings = {'ui_reduce_motion': True, 'close_action': 'tray'}
        with ExitStack() as stack:
            controls = {name: stack.enter_context(patch.object(settings, name)) for name in
                ('Card', '_setting_row', 'standard_button', 'FlowLayout', 'QHBoxLayout', 'QWidget', 'QLabel',
                 'ToggleSwitch', 'QComboBox', 'QApplication')}
            controls['QComboBox'].return_value.findData.return_value = 1
            SettingsPage._build_recording_card(page)
        keys = [call.args[0] for call in page._check.call_args_list]
        self.assertEqual(keys, ['sound_enabled', 'mini_window_enabled', 'execution_mini_enabled',
            'execution_mini_edge_hide', 'main_window_always_on_top', 'execution_main_window_topmost'])
        self.assertEqual(controls['standard_button'].call_args_list[0].args, ('测试声音', page._test_sound))
        self.assertEqual(controls['standard_button'].call_args_list[1].args, ('测试飞书', page._test_feishu))
        motion = controls['ToggleSwitch'].return_value
        motion.setChecked.assert_called_once_with(True)
        motion.toggled.connect.assert_called_once_with(page._set_reduce_motion)
        self.assertLess(motion.mock_calls.index(unittest.mock.call.setChecked(True)),
                        motion.mock_calls.index(unittest.mock.call.toggled.connect(page._set_reduce_motion)))
        controls['QApplication'].instance().setProperty.assert_called_once_with('ui_reduce_motion', True)
        self.assertEqual(controls['_setting_row'].call_count, 9)
        page.context.save_settings.assert_not_called()

    def test_reduced_motion_persists_real_preference_and_updates_application_property(self):
        page = Mock()
        with patch.object(settings, 'QApplication') as application:
            SettingsPage._set_reduce_motion(page, True)
        page._set.assert_called_once_with('ui_reduce_motion', True)
        application.instance().setProperty.assert_called_once_with('ui_reduce_motion', True)

    def test_font_control_uses_content_minimum_width_and_preserves_step_callbacks(self):
        page = Mock()
        page.context.settings = {}
        with ExitStack() as stack:
            controls = {name: stack.enter_context(patch.object(settings, name)) for name in
                ('QWidget', 'QHBoxLayout', 'QLabel', 'icon_button')}
            controls['QLabel'].return_value.fontMetrics.return_value.horizontalAdvance.return_value = 45
            SettingsPage._build_font_scale_control(page)
        page._font_scale_value.setMinimumWidth.assert_called_once_with(53)
        self.assertEqual([entry.args[0] for entry in
            page._font_scale_value.fontMetrics().horizontalAdvance.call_args_list],
            [f'{value}%' for value in settings.FONT_SCALES])
        page._font_scale_value.setFixedWidth.assert_not_called()
        callbacks = controls['icon_button'].call_args_list
        callbacks[0].args[2]()
        page._adjust_font_scale.assert_called_with(-settings.FONT_SCALES.step)
        callbacks[1].args[2]()
        page._adjust_font_scale.assert_called_with(settings.FONT_SCALES.step)

    def test_font_adjust_success_and_save_error_keep_existing_settings_semantics(self):
        page = Mock()
        page.context.settings = {settings.FONT_SCALE_KEY: 100}
        def save(values, updates):
            values.update(updates)
        with (patch.object(settings.storage, 'update_app_settings', side_effect=save) as persist,
              patch.object(settings, 'QApplication') as application,
              patch.object(settings, 'apply_font_scale') as apply):
            SettingsPage._adjust_font_scale(page, settings.FONT_SCALES.step)
            persist.assert_called_once_with(page.context.settings, {settings.FONT_SCALE_KEY: 105})
            apply.assert_called_once_with(application.instance(), 105)
            page._refresh_font_scale_control.assert_called_once_with(105)
            persist.side_effect = OSError('disk failed')
            apply.reset_mock()
            page._refresh_font_scale_control.reset_mock()
            SettingsPage._adjust_font_scale(page, -settings.FONT_SCALES.step)
        self.assertEqual(page.context.settings[settings.FONT_SCALE_KEY], 105)
        apply.assert_not_called()
        page._refresh_font_scale_control.assert_not_called()
        page.notice.show_message.assert_called_once_with('无法保存文字大小。', 'error')

    def test_font_change_uses_real_theme_font_path_without_reinstalling_styles(self):
        page = Mock()
        page.context.settings = {settings.FONT_SCALE_KEY: 100}
        application = Mock()
        widget = object()
        application.allWidgets.return_value = [widget]
        with (patch.object(settings.storage, 'update_app_settings'),
              patch.object(settings, 'QApplication') as factory,
              patch.object(theme, 'app_font', return_value='scaled-font'),
              patch.object(theme, 'apply_role_font') as apply_widget):
            factory.instance.return_value = application
            SettingsPage._adjust_font_scale(page, settings.FONT_SCALES.step)
        application.setProperty.assert_called_once_with(settings.FONT_SCALE_KEY, 105)
        application.setFont.assert_called_once_with('scaled-font')
        apply_widget.assert_called_once_with(widget)
        application.setStyleSheet.assert_not_called()
        application.setStyle.assert_not_called()
        page._refresh_font_scale_control.assert_called_once_with(105)

    def test_font_bounds_disable_native_controls_and_reject_out_of_range_steps(self):
        page = Mock()
        for percent, decrease, increase in ((settings.FONT_SCALES[0], False, True),
                (100, True, True), (settings.FONT_SCALES[-1], True, False)):
            SettingsPage._refresh_font_scale_control(page, percent)
            page._font_scale_value.setText.assert_called_with(f'{percent}%')
            page._decrease_font.setEnabled.assert_called_with(decrease)
            page._increase_font.setEnabled.assert_called_with(increase)
        with patch.object(settings.storage, 'update_app_settings') as persist:
            page.context.settings = {settings.FONT_SCALE_KEY: settings.FONT_SCALES[-1]}
            SettingsPage._adjust_font_scale(page, settings.FONT_SCALES.step)
            page.context.settings = {settings.FONT_SCALE_KEY: settings.FONT_SCALES[0]}
            SettingsPage._adjust_font_scale(page, -settings.FONT_SCALES.step)
        persist.assert_not_called()
        page.context.save_settings.assert_not_called()

    def test_management_constructor_reuses_original_actions_and_real_delay_range(self):
        page = Mock()
        with ExitStack() as stack:
            controls = {name: stack.enter_context(patch.object(app, name)) for name in
                ('QWidget', 'QVBoxLayout', 'QGridLayout', 'QHBoxLayout', 'QLabel', 'PageHeader',
                 'QPushButton', 'migrated_button', 'QSpinBox', 'FlowLayout')}
            # Distinct buttons retain their own connection, rather than a single
            # shared MagicMock accepting every callback under the same identity.
            controls['QPushButton'].side_effect = lambda *args: Mock()
            controls['migrated_button'].side_effect = lambda *args, **kwargs: Mock()
            result = MainWindow._build_management_tools(page)
        self.assertIs(result, page.management_scroll)
        self.assertEqual(list(page.management_tool_buttons), ['delay', 'repository', 'rooms', 'recognition'])
        for key, button in page.management_tool_buttons.items():
            callback = button.clicked.connect.call_args.args[0]
            callback(False)
            page._select_management_panel.assert_called_with(key)
            button.setCheckable.assert_called_once_with(True)
        page.delay_seconds.setRange.assert_called_once_with(1, 86400)
        page.delay_seconds.setValue.assert_called_once_with(30)
        page.schedule_button.clicked.connect.assert_called_once_with(page._schedule_task)
        page.cancel_schedule_button.clicked.connect.assert_called_once_with(page._cancel_delayed_task)
        page.room_config_button.clicked.connect.assert_called_once_with(page._configure_room_action)
        page.add_room_button.clicked.connect.assert_called_once_with(page._add_room_action)
        page.import_script_button.clicked.connect.assert_called_once_with(page.scripts_page.import_bundle)
        page.management_scroll.viewport().installEventFilter.assert_called_once_with(page)
        page._reflow_management_tools.assert_called_once_with()
        page._schedule_task.assert_not_called()
        page.scripts_page.import_bundle.assert_not_called()

    def test_management_viewport_resize_reflows_without_running_or_reconstructing(self):
        page = Mock()
        page.task_toolbar = Mock()
        page.scripts_scroll = Mock()
        with patch.object(app, 'super', return_value=Mock(), create=True):
            MainWindow.eventFilter(page, page.management_scroll.viewport(), QEvent(QEvent.Resize))
        page._reflow_management_tools.assert_called_once_with()
        page._build_management_tools.assert_not_called()
        page._schedule_task.assert_not_called()

    def test_delay_business_uses_real_session_snapshot_and_rejects_stale_or_busy(self):
        from macroflow.services.session import WorkflowSession
        page = Mock()
        page._scheduled_session = None
        page._can_change_task.return_value = True
        page.delay_seconds.value.return_value = 30
        session = WorkflowSession.new('original')
        session.add_step({'kind': 'script', 'action': {'type': 'delay', 'seconds': 1}})
        page.context.workflow_session = session
        MainWindow._schedule_task(page)
        self.assertIs(page._scheduled_session, session)
        self.assertEqual(page._scheduled_snapshot, session.snapshot())
        page._delay_timer.start.assert_called_once_with(30000)
        session.workflow.name = 'changed'
        MainWindow._run_delayed_task(page)
        page.workflows_page._run_all.assert_not_called()
        self.assertIn('任务已变化', page.delay_status.setText.call_args.args[0])
        MainWindow._schedule_task(page)
        page._can_change_task.return_value = False
        MainWindow._run_delayed_task(page)
        page.workflows_page._run_all.assert_not_called()
        self.assertIn('执行器正忙', page.delay_status.setText.call_args.args[0])
        page._can_change_task.return_value = True
        MainWindow._schedule_task(page)
        MainWindow._run_delayed_task(page)
        page._show_task.assert_called_once_with('workflow')
        page.workflows_page._run_all.assert_called_once_with()
        self.assertIsNone(page._scheduled_session)
        self.assertIsNone(page._scheduled_snapshot)

    def test_delay_cancel_stops_real_timer_handle_and_never_runs_workflow(self):
        page = Mock()
        MainWindow._cancel_delayed_task(page)
        page._delay_timer.stop.assert_called_once_with()
        self.assertIsNone(page._scheduled_session)
        self.assertIsNone(page._scheduled_snapshot)
        page.workflows_page._run_all.assert_not_called()


class _ScrollBar:
    def __init__(self, value=0, maximum=10000):
        self.position = value
        self.maximum = maximum
    def value(self):
        return self.position
    def setValue(self, value):
        self.position = min(self.maximum, max(0, value))


class CategoryScrollHistoryTests(unittest.TestCase):
    def page(self, compact):
        page = category_page()
        page._compact = compact
        page._current_row = 0
        page.navigation.height.return_value = 84
        page.scroll.viewport.return_value.width.return_value = 528 if compact else 728
        outer = _ScrollBar()
        page.scroll.verticalScrollBar.return_value = outer
        base = page.stack.currentWidget.return_value
        children, bars = [Mock(), Mock()], [_ScrollBar(), _ScrollBar()]
        for child, bar in zip(children, bars):
            child.widget.return_value = base.widget.return_value
            child.verticalScrollBar.return_value = bar
        current = [0]
        page.stack.currentWidget.side_effect = lambda: children[current[0]]
        page.stack.setCurrentIndex.side_effect = lambda index: current.__setitem__(0, index)
        page._reflow = category_pages.CategoryPages._reflow.__get__(page)
        return page, outer, bars

    def test_compact_history_of_noncurrent_category_survives_wide_transition(self):
        page, outer, bars = self.page(True)
        outer.setValue(220)
        category_pages.CategoryPages._show_page(page, 1)
        outer.setValue(300)
        page.scroll.viewport.return_value.width.return_value = 728
        page._reflow()
        self.assertEqual(bars[1].value(), 204)
        category_pages.CategoryPages._show_page(page, 0)
        self.assertEqual(bars[0].value(), 124)

    def test_wide_history_of_noncurrent_category_survives_compact_transition(self):
        page, outer, bars = self.page(False)
        bars[0].setValue(180)
        category_pages.CategoryPages._show_page(page, 1)
        bars[1].setValue(240)
        page.scroll.viewport.return_value.width.return_value = 528
        page._reflow()
        self.assertEqual(outer.value(), 336)
        category_pages.CategoryPages._show_page(page, 0)
        self.assertEqual(outer.value(), 276)


    def test_font_height_changes_keep_each_category_in_form_coordinates(self):
        page, outer, bars = self.page(True)
        page.navigation.setFixedHeight.side_effect = lambda height: setattr(page.navigation.height, 'return_value', height)
        outer.setValue(220)
        page.navigation.fontMetrics.return_value.height.return_value = 36
        page.navigation.fontMetrics.return_value.horizontalAdvance.side_effect = lambda text: len(text) * 24
        page._reflow()
        grown_offset = page.navigation.height() + 12
        self.assertGreater(grown_offset, 96)
        self.assertEqual(outer.value() - grown_offset, 124)
        category_pages.CategoryPages._show_page(page, 1)
        self.assertEqual(outer.value(), 0)
        outer.setValue(grown_offset + 170)
        page.scroll.viewport.return_value.width.return_value = 728
        # This font still fits the ordinary sidebar, not a forced content width.
        page._reflow()
        self.assertFalse(page._compact)
        self.assertEqual(bars[1].value(), 170)
        category_pages.CategoryPages._show_page(page, 0)
        self.assertEqual(bars[0].value(), 124)
        page.navigation.fontMetrics.return_value.height.return_value = 20
        page.navigation.fontMetrics.return_value.horizontalAdvance.side_effect = lambda text: len(text) * 12
        page.scroll.viewport.return_value.width.return_value = 528
        page._reflow()
        self.assertEqual(outer.value(), 220)
        category_pages.CategoryPages._show_page(page, 1)
        self.assertEqual(outer.value(), 266)
        self.assertEqual(page._content_scroll_positions[0], 124)

    def test_first_visit_and_workspace_top_remain_at_top_after_mode_changes(self):
        page, outer, bars = self.page(True)
        outer.setValue(220)
        category_pages.CategoryPages._show_page(page, 1)
        self.assertEqual(outer.value(), 0)
        page.scroll.viewport.return_value.width.return_value = 728
        page._reflow()
        self.assertEqual(bars[1].value(), 0)
        page.scroll.viewport.return_value.width.return_value = 528
        page._reflow()
        self.assertEqual(outer.value(), 0)
        page.navigation.height.return_value = 168
        page._reflow()
        self.assertEqual(outer.value(), 0)

    def test_native_clipping_becomes_the_next_real_anchor_instead_of_a_phantom_position(self):
        page, outer, bars = self.page(False)
        bars[0].setValue(180)
        outer.maximum = 200
        page.scroll.viewport.return_value.width.return_value = 528
        page._reflow()
        self.assertEqual(outer.value(), 200)
        bars[0].maximum = 90
        page.scroll.viewport.return_value.width.return_value = 728
        page._reflow()
        self.assertEqual(bars[0].value(), 90)
        page.scroll.viewport.return_value.width.return_value = 528
        page._reflow()
        self.assertEqual(outer.value(), 186)
        self.assertEqual(page._content_scroll_positions[0], 90)

    def test_partial_navigation_position_is_relative_to_the_current_navigation_height(self):
        page, outer, bars = self.page(True)
        outer.setValue(50)
        category_pages.CategoryPages._show_page(page, 1)
        page.navigation.height.return_value = 168
        category_pages.CategoryPages._show_page(page, 0)
        self.assertEqual(outer.value(), 134)
        self.assertEqual(page._content_scroll_positions[0], -46)

    def test_synchronous_viewport_resize_does_not_capture_intermediate_layout_position(self):
        page, outer, bars = self.page(False)
        bars[0].setValue(180)
        page.scroll.viewport.return_value.width.return_value = 528
        resized = []
        def resize_body(*_):
            outer.setValue(0)  # Native range/layout clamps before restoration.
            if not resized:
                resized.append(True)
                page.scroll.viewport.return_value.width.return_value = 512
            page._reflow()
        page.body.resize.side_effect = resize_body
        page._reflow()
        self.assertEqual(outer.value(), 276)
        self.assertEqual(page._content_scroll_positions[0], 180)
        self.assertFalse(page._reflowing)
        self.assertEqual(page.body.resize.call_count, 2)


if __name__ == '__main__':
    unittest.main()
