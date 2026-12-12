"""Approved module/log consoles: mock assembly and real QtCore model boundaries."""
from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QItemSelectionModel, QMargins, QModelIndex, QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QBoxLayout

from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.ui.qt.models import ModuleFilterProxy, ModuleTableModel
from macroflow.ui.qt.pages import modules, logs


def bind(owner, page, *names):
    for name in names:
        setattr(page, name, getattr(owner, name).__get__(page))


class ScrollSignals(QObject):
    rangeChanged = Signal(int, int)
    valueChanged = Signal(int)


class ModuleConsoleTests(unittest.TestCase):
    def make_page(self):
        objects = {'a': new_action_module(name='甲'), 'b': new_action_module(name='乙'),
                   'r': new_recognition_module(name='识别')}
        model = ModuleTableModel(objects)
        proxies = [ModuleFilterProxy(), ModuleFilterProxy()]
        views = []
        for proxy, kind in zip(proxies, ('recognition', 'action')):
            proxy.setSourceModel(model)
            proxy.set_kind(kind)
            selection = QItemSelectionModel(proxy)
            view = Mock()
            view.model.return_value = proxy
            view.selectionModel.return_value = selection
            view.currentIndex.side_effect = selection.currentIndex
            view.setCurrentIndex.side_effect = lambda index, s=selection: s.setCurrentIndex(
                index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            view.rowAt.return_value = 0
            view.visualRect.return_value.top.return_value = -3
            view.verticalScrollBar.return_value.value.return_value = 7
            view.horizontalScrollBar.return_value.value.return_value = 41
            views.append(view)
        page = SimpleNamespace(model=model, recognition_proxy=proxies[0], action_proxy=proxies[1],
            recognition_view=views[0], action_view=views[1],
            context=SimpleNamespace(module_objects=objects), _sync_bulk_controls=Mock(),
            _invalidate_column_sizes=Mock(), _sync_selection=Mock())
        return page, views

    def test_reload_restores_both_proxy_selections_by_key_not_row_and_no_disk_read(self):
        page, views = self.make_page()
        for view in views:
            view.setCurrentIndex(view.model().index(0, 0))
        page.model.set_checked_keys({'a'})
        page.model.set_test_result('a', True, 'old probe')
        page.context.module_objects = dict(reversed(list(page.context.module_objects.items())))
        modules.ModulesPage._reload(page)
        for view, key in zip(views, ('r', 'a')):
            index = view.currentIndex()
            self.assertTrue(index.isValid())
            self.assertEqual(page.model.key_at(view.model().mapToSource(index).row()), key)
            view.horizontalScrollBar().setValue.assert_called_with(41)
            view.scrollTo.assert_called_once()
        self.assertEqual(page.model.checked_keys(), {'a'})
        self.assertEqual(page.model.index(1, 6).data(), '未测试')
        self.assertFalse(hasattr(page.context, 'load_modules'))

    def test_deleted_or_newly_filtered_key_does_not_select_the_next_module(self):
        for hide in (False, True):
            page, views = self.make_page()
            view = views[1]
            view.setCurrentIndex(page.action_proxy.index(0, 0))
            if hide:
                page.context.module_objects['a'] = new_recognition_module(name='changed kind')
            else:
                page.context.module_objects.pop('a')
            modules.ModulesPage._reload(page)
            self.assertFalse(view.currentIndex().isValid())
            self.assertEqual(view.selectionModel().selectedRows(), [])

    def test_checked_count_and_row_detail_are_independent(self):
        page, views = self.make_page()
        page.tabs = Mock()
        page.tabs.currentIndex.return_value = 1
        page.bulk_controls = Mock()
        page.select_all_checkbox = Mock()
        page.enable_selected_button = Mock()
        page.disable_selected_button = Mock()
        page.checked_count = Mock()
        bind(modules.ModulesPage, page, '_visible_action_keys')
        page.model.set_checked_keys({'b'})
        views[1].setCurrentIndex(page.action_proxy.index(0, 0))
        modules.ModulesPage._sync_bulk_controls(page)
        page.checked_count.setText.assert_called_with('已勾选 1 项')
        self.assertEqual(page.model.checked_keys(), {'b'})
        page.action_proxy.set_text('甲')
        modules.ModulesPage._sync_bulk_controls(page)
        self.assertEqual(page.model.checked_keys(), set())
        page.checked_count.setText.assert_called_with('已勾选 0 项')

    def test_module_reflow_uses_viewport_minus_margins_and_keeps_all_data_columns(self):
        page = Mock()
        page.body_layout.contentsMargins.return_value = QMargins(12, 12, 12, 12)
        page.scroll.viewport.return_value.width.return_value = 530
        page.width.return_value = 552
        page.search_edit.minimumSizeHint.return_value.width.return_value = 170
        page.search_edit.minimumWidth.return_value = 0
        page.filters.sizeHint.return_value.width.return_value = 200
        page.filters.minimumWidth.return_value = 0
        page.filter_row.spacing.return_value = 8
        page.detail_buttons = (Mock(), Mock())
        orders = []
        for view in (page.recognition_view, page.action_view):
            order = list(range(9))
            orders.append(order)
            view.horizontalHeader().visualIndex.side_effect = order.index
            view.horizontalHeader().moveSection.side_effect = lambda old, new, columns=order: columns.insert(
                new, columns.pop(old))
        modules.ModulesPage._reflow_console(page)
        page.header._reflow.assert_called_with(506)
        page.filter_row.setDirection.assert_called_with(QBoxLayout.LeftToRight)
        self.assertEqual(orders, [[8, 0, 1, 2, 5, 6, 3, 4, 7]] * 2)
        page.filters.minimumWidth.return_value = 350
        modules.ModulesPage._reflow_console(page)
        page.filter_row.setDirection.assert_called_with(QBoxLayout.TopToBottom)
        for client, content, viewport in ((600, 552, 530), (820, 756, 734), (1280, 1104, 1082)):
            with self.subTest(client=client):
                margin = 24 if content >= 1000 else 12 if content < 640 else 16
                page.width.return_value = content
                page.scroll.viewport.return_value.width.return_value = viewport
                page.body_layout.contentsMargins.return_value = QMargins(margin, 0, margin, 0)
                page.body.width.return_value = 2000
                modules.ModulesPage._reflow_console(page)
                page.header._reflow.assert_called_with(viewport - margin * 2)
                page.body_layout.insertWidget.assert_called_with(5 if content < 640 else 3, page.test_commands)
                for button in page.detail_buttons:
                    button.setVisible.assert_called_with(content >= 1000)
        self.assertEqual(orders, [[8, 0, 1, 2, 3, 4, 5, 6, 7]] * 2)
        for view in (page.recognition_view, page.action_view):
            view.setColumnHidden.assert_not_called()
        page._build_console.assert_not_called()

    def test_module_assembly_preserves_entry_callbacks(self):
        page = Mock()
        page.context.settings = {}
        names = ('QWidget', 'QVBoxLayout', 'QBoxLayout', 'QHBoxLayout', 'QTabBar', 'QLineEdit',
                 'QComboBox', 'QStackedWidget', 'QMenu', 'QLabel', '_SelectAllCheckBox',
                 'PageHeader', 'ResponsiveRow', 'FlowLayout', 'scroll_page', 'NoticeReporter',
                 'standard_button', 'primary_button', 'ghost_button', 'muted')
        patches = {name: Mock(side_effect=lambda *a, **k: Mock()) for name in names}
        patches['QBoxLayout'].LeftToRight = QBoxLayout.LeftToRight
        menu = Mock()
        patches['QMenu'] = Mock(return_value=menu)
        with patch.multiple(modules, **patches):
            modules.ModulesPage._build_console(page)
        page.header.add_action.assert_any_call(page.refresh_button)
        page.header.add_action.assert_any_call(page.create_button)
        page.scroll.viewport().installEventFilter.assert_called_once_with(page)
        page.model.modelReset.connect.assert_called_once_with(page._sync_selection)
        patches['scroll_page'].assert_called_once_with(page.body)
        page.body.setMinimumWidth.assert_called_once_with(0)
        page.tables.setMinimumWidth.assert_called_once_with(0)
        for label, callback in (('复制', page._duplicate), ('启用 / 停用', page._toggle),
                                ('加入脚本', page._batch_add), ('查看引用', page._show_references),
                                ('从脚本移除', page._batch_remove), ('撤销移除', page._undo_remove),
                                ('模板区域', page._template_regions), ('图像采用情况', page._image_inventory),
                                ('删除', page._delete)):
            menu.addAction.assert_any_call(label, callback)
        for label, callback in (('编辑', page._edit), ('测试识别', page._test), ('删除模块', page._delete)):
            patches['standard_button'].assert_any_call(label, callback)

    def test_module_constructor_publishes_one_model_and_two_native_proxies(self):
        page = Mock()
        with patch.object(modules, 'super', return_value=Mock(), create=True), patch.object(
                modules, 'ModuleTableModel') as model, patch.object(modules, 'ModuleFilterProxy',
                side_effect=lambda *_: Mock()) as proxy:
            modules.ModulesPage.__init__(page, page.context)
        model.assert_called_once_with(page.context.module_objects, page)
        self.assertEqual(proxy.call_count, 2)
        page.recognition_proxy.setSourceModel.assert_called_once_with(page.model)
        page.action_proxy.setSourceModel.assert_called_once_with(page.model)
        page._build_console.assert_called_once()

    def test_bulk_save_uses_checked_keys_once_and_failure_keeps_draft_and_registry(self):
        page, _views = self.make_page()
        bind(modules.ModulesPage, page, '_visible_action_keys', '_reload')
        page.banner = Mock()
        page.context.editor_draft = {'name': 'unsaved buffer'}
        previous = page.context.module_objects
        page.model.set_checked_keys({'b'})
        page.context.save_modules = Mock(side_effect=OSError('disk full'))
        modules.ModulesPage._set_selected_enabled(page, False)
        self.assertIs(page.context.module_objects, previous)
        self.assertEqual(page.context.editor_draft, {'name': 'unsaved buffer'})
        self.assertTrue(previous['b']['enabled'])
        self.assertIn('disk full', page.banner.show_message.call_args.args[0])
        page.context.save_modules = Mock(side_effect=page._reload)
        modules.ModulesPage._set_selected_enabled(page, False)
        page.context.save_modules.assert_called_once()
        self.assertFalse(page.context.module_objects['b']['enabled'])
        self.assertTrue(page.context.module_objects['a']['enabled'])
        self.assertEqual(page.context.editor_draft, {'name': 'unsaved buffer'})

    def test_no_condition_is_not_a_pass_and_late_probe_does_not_overwrite_replaced_module(self):
        page = Mock()
        obj = new_recognition_module(name='无条件识别')
        page.context.module_objects = {'key': obj}
        page.context.playback.running = False
        page.context.recording.running = False
        page._current_key.return_value = 'key'
        with patch.object(modules.module_schema, 'resolve_recognition', return_value=None):
            modules.ModulesPage._test(page)
        page.model.set_test_result.assert_not_called()
        with patch.object(modules.module_schema, 'resolve_recognition', return_value={'recognize': 'text'}), patch.object(
                modules, 'start_recognition_test', return_value=True) as start:
            modules.ModulesPage._test(page)
        finished = start.call_args.args[2]
        page.context.module_objects['key'] = dict(obj)
        finished((True, 'old capture'), None)
        page._show_test_result.assert_not_called()

    def test_data_columns_default_time_sort_and_checkbox_column_only_hidden_for_recognition(self):
        page = Mock()
        page.action_proxy = object()
        for proxy, recognition in ((page.action_proxy, False), (object(), True)):
            view = Mock()
            view.fontMetrics.return_value.height.return_value = 14
            with patch.object(modules, 'QTableView', return_value=view) as factory, patch.object(modules, 'ElidedTextDelegate'):
                factory.SelectRows = 1
                factory.SingleSelection = 1
                modules.ModulesPage._build_module_view(page, proxy, '模块')
            view.horizontalHeader().setSortIndicator.assert_called_once_with(modules.MODULE_TIME_COLUMN, Qt.DescendingOrder)
            if recognition:
                view.setColumnHidden.assert_called_once_with(ModuleTableModel.CHECK_COLUMN, True)
            else:
                view.setColumnHidden.assert_not_called()
            self.assertEqual(len(ModuleTableModel.HEADERS), 9)


class LogConsoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owned_app = QCoreApplication.instance() is None
        cls.app = QCoreApplication([]) if cls.owned_app else QCoreApplication.instance()

    @classmethod
    def tearDownClass(cls):
        if cls.owned_app:
            import shiboken6
            shiboken6.delete(cls.app)
        cls.app = None

    def make_page(self):
        model = logs._LogModel()
        proxy = logs.QSortFilterProxyModel()
        proxy.setSourceModel(model)
        proxy.setFilterRole(logs._SEARCH_ROLE)
        selection = QItemSelectionModel(proxy)
        table = Mock()
        table.selectionModel.return_value = selection
        table.rowAt.return_value = 0
        table.visualRect.return_value.top.return_value = -2
        table.verticalScrollBar.return_value.value.return_value = 3
        table.verticalScrollBar.return_value.maximum.return_value = 100
        table.horizontalScrollBar.return_value.value.return_value = 19
        page = SimpleNamespace(model=model, proxy=proxy, table=table, _history={s: deque(maxlen=1000)
            for s in ('event', 'trace', 'workflow', 'script')}, _pending=[], _sequence=0,
            _flush_timer=Mock(), _limit=100, autoscroll=Mock(), count=Mock(), export_action=Mock(),
            reading_state=Mock(), return_bottom_button=Mock(), empty_state=Mock(),
            _following_tail=False, _unread_count=0, _updating_logs=False)
        page.autoscroll.isChecked.return_value = True
        bind(logs.LogsPage, page, '_receive', '_sync_count', '_sync_reading_state',
             '_scroll_position_changed', '_scroll_range_changed', '_return_to_bottom', '_flush_pending')
        return page

    def test_four_sources_batch_keeps_real_selection_anchor_and_horizontal_position(self):
        page = self.make_page()
        for source in page._history:
            page._receive(source, 'old ' + source)
        logs.LogsPage._flush_pending(page)
        page.table.selectionModel().select(page.proxy.index(1, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        selected = page.proxy.index(1, 2).data()
        for source in page._history:
            page._receive(source, 'new ' + source)
        logs.LogsPage._flush_pending(page)
        self.assertEqual(page.model.rowCount(), 8)
        self.assertEqual(page.table.selectionModel().selectedRows(2)[0].data(), selected)
        page.table.scrollToBottom.assert_not_called()
        page.table.horizontalScrollBar().setValue.assert_called_with(19)
        self.assertEqual(page._unread_count, 8)
        self.assertIn('历史阅读', page.reading_state.setText.call_args.args[0])

    def test_return_bottom_does_not_change_saved_autoscroll_preference(self):
        page = self.make_page()
        page._unread_count = 4
        page.autoscroll.isChecked.return_value = False
        logs.LogsPage._return_to_bottom(page)
        page.table.scrollToBottom.assert_called_once()
        page.autoscroll.setChecked.assert_not_called()
        self.assertEqual(page._unread_count, 0)
        self.assertTrue(page._following_tail)

    def test_disabled_autoscroll_initial_state_comes_from_real_scroll_position(self):
        page = self.make_page()
        page._following_tail = True
        page.autoscroll.isChecked.return_value = False
        logs.LogsPage._resume_scroll(page, False)
        self.assertFalse(page._following_tail)
        self.assertIn('历史阅读', page.reading_state.setText.call_args.args[0])
        page.table.scrollToBottom.assert_not_called()

    def test_search_and_unrelated_preference_refresh_do_not_jump_history(self):
        page = self.make_page()
        page._flush_pending = Mock()
        page.limit_actions = {100: Mock()}
        page.cleanup_actions = {1: Mock()}
        page.context = SimpleNamespace(settings={})
        page._resume_scroll = Mock()
        logs.LogsPage._search_changed(page, 'not found')
        page.table.scrollToBottom.assert_not_called()
        page._resume_scroll.assert_not_called()
        with patch.object(logs, 'log_preferences', return_value={'limit': 100, 'cleanup_days': 1, 'autoscroll': True}):
            logs.LogsPage._sync_preferences(page)
        page._resume_scroll.assert_not_called()

    def test_filter_then_clear_reconciles_tail_before_the_next_live_batch(self):
        page = self.make_page()
        page.context = SimpleNamespace(set_log_preferences=Mock())
        for number in range(40):
            page._receive('event', ('matching ' if number < 10 else 'other ') + str(number))
        page._flush_pending()
        bar = page.table.verticalScrollBar()
        bar.value.return_value = bar.maximum.return_value = 35
        page._scroll_position_changed(35)

        # Model changes simulate native range clamping; no native view is created.
        def sync_range(*_):
            bar.maximum.return_value = max(0, page.proxy.rowCount() - 5)
            if bar.value() > bar.maximum():
                bar.value.return_value = bar.maximum()
                page._scroll_position_changed(bar.value())

        page.proxy.rowsRemoved.connect(sync_range)
        page.proxy.rowsInserted.connect(sync_range)
        logs.LogsPage._search_changed(page, 'matching')
        self.assertEqual((bar.value(), bar.maximum()), (5, 5))
        self.assertTrue(page._following_tail)
        logs.LogsPage._search_changed(page, '')
        self.assertEqual((bar.value(), bar.maximum()), (5, 35))
        self.assertFalse(page._following_tail)
        self.assertIn('历史阅读', page.reading_state.setText.call_args.args[0])
        page.return_bottom_button.setEnabled.assert_called_with(True)
        page.table.rowAt.return_value = 5
        page._receive('event', 'arrived while reading history')
        page._flush_pending()
        self.assertEqual((bar.value(), bar.maximum()), (5, 36))
        page.table.scrollToBottom.assert_not_called()
        self.assertFalse(page._following_tail)
        self.assertEqual(page._unread_count, 1)
        self.assertTrue(page.autoscroll.isChecked())
        page.autoscroll.setChecked.assert_not_called()
        page.context.set_log_preferences.assert_not_called()

    def test_deferred_filter_clear_and_empty_results_reconcile_before_next_batch(self):
        for sync_layout in (False, True):
            with self.subTest(sync_layout=sync_layout):
                self._assert_deferred_filter_transition(sync_layout)

    def _assert_deferred_filter_transition(self, sync_layout):
        page = self.make_page()
        for number in range(40):
            page._receive('event', ('matching ' if number < 10 else 'other ') + str(number))
        page._flush_pending()
        bar = page.table.verticalScrollBar()
        bar.value.return_value = bar.maximum.return_value = 35
        page._scroll_position_changed(35)
        signals = ScrollSignals()
        signals.rangeChanged.connect(lambda minimum, maximum: page._scroll_range_changed(minimum, maximum))
        signals.valueChanged.connect(lambda value: page._scroll_position_changed(value))

        def layout():
            maximum = max(0, page.proxy.rowCount() - 5)
            if maximum != bar.maximum():
                bar.maximum.return_value = maximum
                signals.rangeChanged.emit(0, maximum)
            if bar.value() > bar.maximum():
                bar.value.return_value = bar.maximum()
                signals.valueChanged.emit(bar.value())

        page.table.doItemsLayout.side_effect = layout if sync_layout else None
        page.proxy.rowsInserted.connect(lambda *_: QTimer.singleShot(0, layout))
        page.proxy.rowsRemoved.connect(lambda *_: QTimer.singleShot(0, layout))
        logs.LogsPage._search_changed(page, 'matching')
        self.app.processEvents()
        self.assertEqual((bar.value(), bar.maximum()), (5, 5))
        logs.LogsPage._search_changed(page, '')
        self.app.processEvents()
        self.assertEqual((bar.value(), bar.maximum()), (5, 35))
        self.assertFalse(page._following_tail)
        page.table.rowAt.return_value = 5
        page._receive('event', 'next batch while reading')
        page._flush_pending()
        self.app.processEvents()
        page.table.scrollToBottom.assert_not_called()
        self.assertEqual((bar.value(), bar.maximum()), (5, 36))
        logs.LogsPage._search_changed(page, 'no matches')
        self.app.processEvents()
        self.assertEqual((bar.value(), bar.maximum()), (0, 0))
        self.assertTrue(page._following_tail)
        logs.LogsPage._search_changed(page, '')
        self.app.processEvents()
        self.assertEqual((bar.value(), bar.maximum()), (0, 36))
        self.assertFalse(page._following_tail)
        self.assertTrue(page.autoscroll.isChecked())
        page.autoscroll.setChecked.assert_not_called()

    def test_range_only_growth_shrink_empty_and_return_bottom_keep_preference(self):
        page = self.make_page()
        bar = page.table.verticalScrollBar()
        signals = ScrollSignals()
        signals.rangeChanged.connect(lambda minimum, maximum: page._scroll_range_changed(minimum, maximum))
        signals.valueChanged.connect(lambda value: page._scroll_position_changed(value))
        bar.value.return_value = bar.maximum.return_value = 5
        page._scroll_position_changed(5)
        # A viewport/range change can emit no valueChanged at all.
        bar.maximum.return_value = 35
        signals.rangeChanged.emit(0, 35)
        self.assertFalse(page._following_tail)
        page.return_bottom_button.setEnabled.assert_called_with(True)
        bar.maximum.return_value = 5
        signals.rangeChanged.emit(0, 5)
        self.assertTrue(page._following_tail)
        bar.value.return_value = bar.maximum.return_value = 0
        signals.rangeChanged.emit(0, 0)
        self.assertTrue(page._following_tail)
        page.autoscroll.isChecked.return_value = False
        logs.LogsPage._resume_scroll(page, False)
        self.assertIn('自动滚动已关闭', page.reading_state.setText.call_args.args[0])
        bar.maximum.return_value = 35
        signals.rangeChanged.emit(0, 35)
        self.assertFalse(page._following_tail)
        def go_bottom():
            bar.value.return_value = bar.maximum()
            signals.valueChanged.emit(bar.value())
        page.table.scrollToBottom.side_effect = go_bottom
        page._return_to_bottom()
        self.assertTrue(page._following_tail)
        self.assertEqual(bar.value(), 35)
        self.assertFalse(page.autoscroll.isChecked())
        page.autoscroll.setChecked.assert_not_called()
        page.table.scrollToBottom.reset_mock()
        def grow_without_follow():
            bar.maximum.return_value = 36
            signals.rangeChanged.emit(0, 36)
        page.table.doItemsLayout.side_effect = grow_without_follow
        page._receive('event', 'preference remains disabled')
        page._flush_pending()
        self.assertEqual((bar.value(), bar.maximum()), (35, 36))
        self.assertFalse(page._following_tail)
        page.table.scrollToBottom.assert_not_called()

    def test_following_batch_layout_handles_range_signal_without_losing_tail(self):
        page = self.make_page()
        for number in range(40):
            page._receive('event', str(number))
        page._flush_pending()
        bar = page.table.verticalScrollBar()
        bar.value.return_value = bar.maximum.return_value = 35
        page._scroll_position_changed(35)
        signals = ScrollSignals()
        signals.rangeChanged.connect(lambda minimum, maximum: page._scroll_range_changed(minimum, maximum))
        signals.valueChanged.connect(lambda value: page._scroll_position_changed(value))
        def layout():
            maximum = page.proxy.rowCount() - 5
            if maximum != bar.maximum():
                bar.maximum.return_value = maximum
                signals.rangeChanged.emit(0, maximum)
        def go_bottom():
            bar.value.return_value = bar.maximum()
            signals.valueChanged.emit(bar.value())
        page.table.doItemsLayout.reset_mock()
        page.table.doItemsLayout.side_effect = layout
        page.table.scrollToBottom.side_effect = go_bottom
        page.proxy.rowsInserted.connect(lambda *_: QTimer.singleShot(0, layout))
        for number in range(4):
            page._receive('event', 'batch ' + str(number))
        page.table.doItemsLayout.assert_not_called()
        page._flush_pending()
        self.app.processEvents()
        page.table.doItemsLayout.assert_called_once()
        page.table.scrollToBottom.assert_called_once()
        self.assertEqual((bar.value(), bar.maximum()), (39, 39))
        self.assertTrue(page._following_tail)
        self.assertEqual(page._unread_count, 0)

    def test_confirmed_clear_retains_shared_store_and_export_includes_hidden_rows(self):
        page = self.make_page()
        for source in page._history:
            page._receive(source, source + '\nfull detail')
        page._flush_pending = logs.LogsPage._flush_pending.__get__(page)
        page.notice = Mock()
        page.context = Mock(log_lines=['shared original'])
        page.window = Mock()
        page._resume_scroll = Mock()
        page._flush_pending()
        page.proxy.setFilterFixedString('none')
        self.assertEqual(page.proxy.rowCount(), 0)
        with patch.object(logs.QFileDialog, 'getSaveFileName', return_value=('fixture.txt', '')), patch.object(logs.Path, 'write_text') as write:
            logs.LogsPage._export(page)
        exported = write.call_args.args[0]
        for source in page._history:
            self.assertIn(source + '\nfull detail', exported)
        with patch.object(logs, 'confirmation_dialog') as confirm:
            confirm.return_value.exec.return_value = False
            logs.LogsPage._clear(page)
            self.assertEqual(page.model.rowCount(), 4)
            confirm.return_value.exec.return_value = True
            logs.LogsPage._clear(page)
        self.assertEqual(page.model.rowCount(), 0)
        self.assertEqual(page.context.log_lines, ['shared original'])
        page.context.log_store.assert_not_called()
        self.assertEqual(page._unread_count, 0)

    def test_viewport_resize_routes_reflow_without_reconstruction(self):
        for module, owner in ((modules, modules.ModulesPage), (logs, logs.LogsPage)):
            page = Mock()
            with patch.object(module, 'super', return_value=Mock(), create=True):
                owner.eventFilter(page, page.scroll.viewport(), QEvent(QEvent.Resize))
            page._reflow_console.assert_called_once_with()
            page._build_console.assert_not_called()

    def test_log_assembly_reuses_batch_sources_search_without_duplicate_map(self):
        page = Mock()
        page.context.settings = {}
        page._limit = 100
        names = ('QWidget', 'QVBoxLayout', 'QHBoxLayout', 'QBoxLayout', 'PageHeader', 'ResponsiveRow',
                 'PageCheckBox', 'SearchField', 'QMenu', 'QButtonGroup', 'QPushButton', '_LogModel',
                 '_LogFilterProxy', 'SelectionTableView', 'LogItemDelegate', 'QShortcut',
                 'QKeySequence', 'scroll_page',
                 'muted', 'NoticeReporter', 'standard_button', 'migrated_button')
        patches = {name: Mock(side_effect=lambda *a, **k: Mock()) for name in names}
        patches['QBoxLayout'].LeftToRight = QBoxLayout.LeftToRight
        with patch.multiple(logs, **patches):
            logs.LogsPage._build_console(page)
        page.table.setProperty.assert_called_once_with('studio_smooth_scroll', False)
        page.table.setVerticalScrollMode.assert_called_once_with(patches['SelectionTableView'].ScrollMode.ScrollPerItem)
        page.context.logAppended.connect.assert_called_once_with(page._on_event)
        page.context.traceAppended.connect.assert_called_once_with(page._on_trace)
        page.context.globalAppended.connect.assert_called_once_with(page._on_global)
        page.search.textChanged.connect.assert_called_once_with(page._search_changed)
        page.autoscroll.toggled.connect.assert_any_call(page._resume_scroll)
        page.table.verticalScrollBar().rangeChanged.connect.assert_called_once_with(page._scroll_range_changed)
        page.body_layout.addWidget.assert_any_call(page.table, 1)
        page.minimap.setVisible.assert_not_called()
        page.scroll.viewport().installEventFilter.assert_called_once_with(page)
        patches['scroll_page'].assert_called_once_with(page.body)
        page.body.setMinimumWidth.assert_called_once_with(0)
        page.table.setMinimumWidth.assert_called_once_with(0)

    def test_log_constructor_keeps_existing_single_shot_60ms_batch_timer(self):
        page = Mock()
        page.context.settings = {}
        with patch.object(logs, 'super', return_value=Mock(), create=True), patch.object(logs, 'QTimer') as timer:
            logs.LogsPage.__init__(page, page.context)
        timer.assert_called_once_with(page)
        page._flush_timer.setSingleShot.assert_called_once_with(True)
        page._flush_timer.setInterval.assert_called_once_with(60)
        page._flush_timer.timeout.connect.assert_called_once_with(page._flush_pending)
        page._build_console.assert_called_once()

    def test_log_reflow_covers_three_client_sizes_independent_of_content_width(self):
        page = Mock()
        page.body_layout.contentsMargins.return_value = QMargins(12, 0, 12, 0)
        page.body_layout.setContentsMargins.side_effect = lambda left, top, right, bottom: setattr(
            page.body_layout.contentsMargins, 'return_value', QMargins(left, top, right, bottom))
        page.search.minimumSizeHint.return_value.width.return_value = 170
        page.search.minimumWidth.return_value = 120
        page.autoscroll.sizeHint.return_value.width.return_value = 110
        page.autoscroll.minimumWidth.return_value = 0
        page.filter_row.spacing.return_value = 8
        # Shell clients 600/820/1280 leave these content viewport widths.
        for client, content, viewport in ((600, 552, 530), (820, 756, 734), (1280, 1104, 1082)):
            with self.subTest(client=client):
                page.width.return_value = content
                page.body.width.return_value = 2000  # Never feed the content minimum back into breakpoints.
                page.scroll.viewport.return_value.width.return_value = viewport
                logs.LogsPage._reflow_console(page)
                margin = 24 if content >= 1000 else 12 if content < 640 else 16
                page.header._reflow.assert_called_with(viewport - margin * 2)
                page.table.setMinimumHeight.assert_called_with(100 if client == 600 else 140)
                page.minimap.setVisible.assert_not_called()
        page.width.return_value = 552
        page.scroll.viewport.return_value.width.return_value = 420
        logs.LogsPage._reflow_console(page)
        page.table.setMinimumHeight.assert_called_with(100)
        page.search.minimumWidth.return_value = 340
        logs.LogsPage._reflow_console(page)
        page.filter_row.setDirection.assert_called_with(QBoxLayout.TopToBottom)

    def test_retention_removes_only_expired_rows_and_keeps_surviving_proxy_selection(self):
        page = self.make_page()
        page._limit = 3
        for source in page._history:
            for number in range(3):
                page._receive(source, f'{source} {number}')
        page._flush_pending()
        page.table.rowAt.return_value = 4
        page.table.selectionModel().select(page.proxy.index(5, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        selected = page.proxy.index(5, 2).data()
        reset = Mock()
        page.model.modelReset.connect(reset)
        for source in page._history:
            page._receive(source, f'{source} newest')
        page._flush_pending()
        self.assertEqual(page.model.rowCount(), 12)
        self.assertEqual(page.table.selectionModel().selectedRows(2)[0].data(), selected)
        for source in page._history:
            self.assertEqual(sum(entry.source == source for entry in page.model.entries), 3)
        reset.assert_not_called()

    def test_transient_batch_scroll_signal_does_not_cancel_follow_and_timers_are_bounded(self):
        page = self.make_page()
        page._following_tail = True
        page.table.verticalScrollBar().value.return_value = 100
        page.model.rowsInserted.connect(lambda *_: page._scroll_position_changed(0))
        page._flush_timer.isActive.return_value = False
        page._flush_timer.start.side_effect = lambda: setattr(page._flush_timer.isActive, 'return_value', True)
        for source in page._history:
            page._receive(source, 'batch ' + source)
        page._flush_timer.start.assert_called_once()
        page._flush_pending()
        page.table.scrollToBottom.assert_called_once()
        self.assertTrue(page._following_tail)
        self.assertEqual(page._unread_count, 0)
        self.assertIn('实时跟随', page.reading_state.setText.call_args.args[0])

    def test_full_text_filter_and_focus_latest_error_use_real_model(self):
        page = self.make_page()
        page.search = Mock()
        page.search.clear.side_effect = lambda: page.proxy.setFilterFixedString('')
        page.table.selectRow.side_effect = lambda row: page.table.selectionModel().select(
            page.proxy.index(row, 0), QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        bind(logs.LogsPage, page, '_focus')
        page._receive('event', '[09:00:00] 错误：first')
        page._receive('script', '[09:00:01] 正常')
        page._receive('trace', '[09:00:02] 错误：latest\nwhole text')
        page._flush_pending()
        for needle, expected in (('脚本全局', 1), ('错误', 2), ('whole text', 1)):
            logs.LogsPage._search_changed(page, needle)
            self.assertEqual(page.proxy.rowCount(), expected)
        self.assertTrue(logs.LogsPage.focus_latest_error(page))
        self.assertEqual(page.table.selectionModel().selectedRows(2)[0].data(), '错误：latest\nwhole text')
        page.table.scrollToBottom.assert_not_called()


if __name__ == '__main__':
    unittest.main()
