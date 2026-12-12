"""Workflow sections keep displayed rows separate and mutate the right source rows."""
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QItemSelection, QItemSelectionModel, Qt

from macroflow.services.session import WorkflowSession
from macroflow.ui.qt import models
from macroflow.ui.qt.pages.workflows import WorkflowsPage
from macroflow.ui.qt.workflow_run_state import WorkflowRunState


class WorkflowSectionTests(unittest.TestCase):
    def setUp(self):
        self.session = WorkflowSession.new('分区')
        for kind, name in [('global_module', 'G1'), ('script', 'A'),
                           ('global_module', 'G2'), ('script', 'B'), ('script', 'C')]:
            self.session.add_step({'kind': kind, 'script': name, 'config': {'name': name}})
        self.source = models.WorkflowTableModel(self.session)

    def proxy(self, globals_only):
        cls = getattr(models, 'WorkflowSectionProxy', None)
        self.assertIsNotNone(cls, 'missing separate workflow sections')
        proxy = cls(globals_only)
        proxy.setSourceModel(self.source)
        return proxy

    def test_sections_have_independent_numbering_and_source_mapping(self):
        steps, guards = self.proxy(False), self.proxy(True)
        self.assertEqual(steps.rowCount(), 3)
        self.assertEqual(guards.rowCount(), 2)
        self.assertEqual([steps.index(i, 0).data() for i in range(3)], ['1', '2', '3'])
        self.assertEqual([steps.mapToSource(steps.index(i, 0)).row() for i in range(3)], [1, 3, 4])
        self.assertEqual([guards.mapToSource(guards.index(i, 0)).row() for i in range(2)], [0, 2])

    def test_drag_reorders_only_the_active_section_and_is_undoable(self):
        proxy = self.proxy(False)
        page = SimpleNamespace(session=self.session, _active_view=Mock(),
                               _refresh_model=Mock(), _select_rows=Mock(),
                               _run_state=WorkflowRunState(),
                               _visible_rows=lambda: WorkflowsPage._visible_rows(page))
        page._active_view.model.return_value = proxy
        WorkflowsPage._drop_rows(page, [2], 0)
        self.assertEqual([step['script'] for step in self.session.steps], ['G1', 'C', 'G2', 'A', 'B'])
        page._select_rows.assert_called_once_with([1])
        self.assertTrue(self.session.undo())
        self.assertEqual([step['script'] for step in self.session.steps], ['G1', 'A', 'G2', 'B', 'C'])

    def test_move_maps_selected_rows_through_the_step_section(self):
        proxy = self.proxy(False)
        page = SimpleNamespace(session=self.session, _active_view=Mock(),
                               _refresh_model=Mock(), _select_rows=Mock(), _run_state=WorkflowRunState())
        page._active_view.model.return_value = proxy
        page._selected_rows = lambda: [3]   # steps 下标 3 = B，前面夹着一个全局模块行
        page._visible_rows = lambda: WorkflowsPage._visible_rows(page)
        page._drop_rows = lambda rows, boundary, visible: WorkflowsPage._drop_rows(
            page, rows, boundary, visible)
        WorkflowsPage._move(page, -1)
        self.assertEqual([step['script'] for step in self.session.steps], ['G1', 'B', 'G2', 'A', 'C'])
        page._select_rows.assert_called_once_with([1])

    def test_global_area_move_moves_a_module_instead_of_a_step(self):
        # 全局模块区的上移/下移必须只在模块段内交换，不能把一个脚本步骤一起挪走。
        globals_view = Mock()
        globals_view.model.return_value = self.proxy(True)
        page = SimpleNamespace(session=self.session, _active_view=globals_view,
                               _refresh_model=Mock(), _select_rows=Mock(), _run_state=WorkflowRunState())
        page._visible_rows = lambda: WorkflowsPage._visible_rows(page)
        page._drop_rows = lambda rows, boundary, visible: WorkflowsPage._drop_rows(
            page, rows, boundary, visible)
        page._selected_rows = lambda: [2]        # steps 下标 2 = G2
        WorkflowsPage._move(page, -1)
        self.assertEqual([step['script'] for step in self.session.steps], ['G2', 'A', 'G1', 'B', 'C'])
        page._select_rows.assert_called_once_with([0])

    def test_global_drag_does_not_reorder_execution_steps(self):
        proxy = self.proxy(True)
        page = SimpleNamespace(session=self.session, _active_view=Mock(),
                               _refresh_model=Mock(), _select_rows=Mock(),
                               _run_state=WorkflowRunState(),
                               _visible_rows=lambda: WorkflowsPage._visible_rows(page))
        page._active_view.model.return_value = proxy
        WorkflowsPage._drop_rows(page, [1], 0)
        self.assertEqual([step['script'] for step in self.session.steps], ['G2', 'A', 'G1', 'B', 'C'])

    def test_selected_rows_are_mapped_before_edit_or_delete(self):
        proxy = self.proxy(False)
        view = Mock()
        view.model.return_value = proxy
        view.selectionModel.return_value.selectedRows.return_value = [proxy.index(1, 0)]
        page = SimpleNamespace(_active_view=view)
        self.assertEqual(WorkflowsPage._selected_rows(page), [3])

    def global_selection_page(self):
        proxy = self.proxy(True)
        selection = QItemSelectionModel(proxy)
        view = Mock()
        view.selectionModel.return_value = selection
        view.selectAll.side_effect = lambda: selection.select(
            QItemSelection(proxy.index(0, 0), proxy.index(proxy.rowCount() - 1, proxy.columnCount() - 1)),
            QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        view.clearSelection.side_effect = selection.clearSelection
        page = SimpleNamespace(global_view=view, globals_proxy=proxy, global_select_button=Mock(),
                               session=self.session, _can_edit=lambda: True)
        selection.selectionChanged.connect(lambda *_: WorkflowsPage._sync_global_selection(page))
        proxy.modelReset.connect(lambda: WorkflowsPage._sync_global_selection(page))
        return page, selection

    def test_global_select_all_toggles_actual_rows_without_editing_the_workflow(self):
        page, selection = self.global_selection_page()
        steps = self.proxy(False)
        ordinary_selection = QItemSelectionModel(steps)
        ordinary_selection.select(steps.index(1, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        self.session.mark_saved()
        selection.select(page.globals_proxy.index(0, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
        WorkflowsPage._toggle_global_selection(page)
        self.assertEqual([page.globals_proxy.mapToSource(index).row() for index in selection.selectedRows()], [0, 2])
        page.global_select_button.setText.assert_called_with('取消全选')
        self.assertFalse(self.session.dirty)
        WorkflowsPage._toggle_global_selection(page)
        self.assertEqual(selection.selectedRows(), [])
        page.global_select_button.setText.assert_called_with('全选')
        self.assertEqual([steps.mapToSource(index).row() for index in ordinary_selection.selectedRows()], [3])
        self.assertFalse(self.session.dirty)

    def test_global_select_button_tracks_manual_selection_and_empty_model_reset(self):
        page, selection = self.global_selection_page()
        WorkflowsPage._sync_global_selection(page)
        page.global_select_button.setEnabled.assert_called_with(True)
        page.global_view.selectAll()
        page.global_select_button.setText.assert_called_with('取消全选')
        selection.select(page.globals_proxy.index(0, 0), QItemSelectionModel.Deselect | QItemSelectionModel.Rows)
        page.global_select_button.setText.assert_called_with('全选')
        self.source.set_steps([])
        page.global_select_button.setText.assert_called_with('全选')
        page.global_select_button.setEnabled.assert_called_with(False)

    def test_global_bulk_toggle_uses_only_the_all_selected_global_rows(self):
        page, selection = self.global_selection_page()
        page.global_view.model.return_value = page.globals_proxy
        page.view = Mock()
        page.session = self.session
        page._active_view = page.view
        page._selected_rows = MethodType(WorkflowsPage._selected_rows, page)
        page._refresh_model = Mock()
        page._select_rows = Mock()
        page._update_header = Mock()
        page._can_edit = lambda: True
        page.banner = SimpleNamespace(show_message=Mock())
        WorkflowsPage._toggle_global_selection(page)
        WorkflowsPage._global_action(page, lambda: WorkflowsPage._toggle_steps(page))
        self.assertEqual([step.get('enabled', True) for step in self.session.steps], [False, True, False, True, True])
        self.assertIs(page._active_view, page.view)
        with patch('macroflow.ui.qt.pages.workflows.confirm_delete', return_value=True):
            WorkflowsPage._global_action(page, lambda: WorkflowsPage._delete(page))
        self.assertEqual([step['script'] for step in self.session.steps], ['A', 'B', 'C'])

    def test_run_control_refresh_preserves_empty_and_read_only_global_selection_state(self):
        page = Mock(
            session=self.session, _run_state=WorkflowRunState(), embedded=True,
            context=SimpleNamespace(playback=SimpleNamespace(running=False),
                                    recording=SimpleNamespace(running=False),
                                    python_workflow_building=False, script_save_committing=False, script_save_running=False),
            can_run=False, can_pause=False, can_stop=False, run_paused=False,
            _cleanup_blocked=False,
        )
        page._can_edit = MethodType(WorkflowsPage._can_edit, page)
        page._sync_global_selection = MethodType(WorkflowsPage._sync_global_selection, page)
        page.global_view.selectionModel.return_value.selectedRows.return_value = []
        page.steps_proxy.rowCount.return_value = 1
        page.steps_toolbar.count.return_value = 0
        page.globals_toolbar.count.return_value = 1
        page.globals_toolbar.itemAt.return_value.widget.return_value = page.global_select_button
        for count, busy, python_source, expected in (
                (0, False, False, False), (2, False, False, True),
                (2, True, False, False), (2, False, True, False)):
            with self.subTest(count=count, busy=busy, python_source=python_source):
                page.session = SimpleNamespace(is_python_source=python_source)
                page.globals_proxy.rowCount.return_value = count
                page.context.playback.running = busy
                page._sync_global_selection()
                WorkflowsPage._sync_run_controls(page)
                page.global_select_button.setEnabled.assert_called_with(expected)
                page._sync_global_selection()
                page.global_select_button.setEnabled.assert_called_with(expected)

    def test_step_context_menu_keeps_the_selected_range_and_targets_the_clicked_row(self):
        proxy = self.proxy(False)
        for clicked_row, expected_rows, target in (
            (1, [1, 3], 3),  # Click inside the selection.
            (2, [4], 4),     # Click another row.
            (-1, [1, 3], 1), # Click empty space.
        ):
            with self.subTest(clicked_row=clicked_row):
                selection = QItemSelectionModel(proxy)
                selection.select(QItemSelection(proxy.index(0, 0), proxy.index(1, 0)),
                                 QItemSelectionModel.Select | QItemSelectionModel.Rows)
                view = Mock()
                view.indexAt.return_value = proxy.index(clicked_row, 2)
                view.model.return_value = proxy
                view.selectionModel.return_value = selection
                # Match QTableView.setCurrentIndex with ExtendedSelection and no modifiers.
                view.setCurrentIndex.side_effect = lambda index: selection.setCurrentIndex(
                    index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
                page = SimpleNamespace(
                    session=self.session, view=view, _active_view=view, steps_proxy=proxy,
                    _run_state=WorkflowRunState(), _prepare_run=lambda: True, _can_edit=lambda: True,
                    _move_to_row=Mock(), _run_single_step=Mock(),
                    context=SimpleNamespace(start_workflow=Mock()),
                    _segment_repeats=3,
                    _run_options=dict(test_mode=False, include_global_modules=True, include_script_globals=False),
                )
                for name in ('_selected_rows', '_selected_row', '_run_segment', '_run_from'):
                    setattr(page, name, MethodType(getattr(WorkflowsPage, name), page))
                with patch('macroflow.ui.qt.pages.workflows.QMenu') as menu:
                    WorkflowsPage._step_context_menu(page, object())
                actions = dict(call.args for call in menu.return_value.addMenu.return_value.addAction.call_args_list)
                actions['循环选中']()
                page.context.start_workflow.assert_called_once_with(
                    start_index=expected_rows[0], segment=(expected_rows[0], expected_rows[-1]),
                    segment_repeats=3, test_mode=False,
                    include_global_modules=True, include_script_globals=False,
                )
                self.assertEqual(page._selected_rows(), expected_rows)
                page.context.start_workflow.reset_mock()
                actions['从此行开始']()
                page.context.start_workflow.assert_called_once_with(
                    start_index=target, run_start_row=True, test_mode=False,
                    include_global_modules=True, include_script_globals=False,
                )
                actions['仅此步骤']()
                page._run_single_step.assert_called_once_with(target, self.session.workflow.steps[target])

    def test_python_step_menu_starts_the_clicked_step_by_source_identity(self):
        self.session.add_step({'kind': 'plugin', 'plugin': 'lobby_adventure_open'})
        proxy = self.proxy(False)
        for visible_row, source_row in ((1, 3), (3, 5)):
            with self.subTest(source_row=source_row):
                index = proxy.index(visible_row, 2)
                view = Mock()
                view.indexAt.return_value = index
                view.selectionModel.return_value = QItemSelectionModel(proxy)
                page = SimpleNamespace(
                    session=SimpleNamespace(is_python_source=True), view=view, model=self.source,
                    steps_proxy=proxy, _prepare_run=lambda: True, _can_edit=lambda: True,
                    context=SimpleNamespace(start_workflow=Mock(), settings={'partial_script_globals': False}),
                )
                page._run_from = MethodType(WorkflowsPage._run_from, page)
                with patch('macroflow.ui.qt.pages.workflows.QMenu') as menu:
                    WorkflowsPage._step_context_menu(page, object())
                [(label, callback)] = [call.args for call in menu.return_value.addMenu.return_value.addAction.call_args_list]
                self.assertEqual(label, '从此行开始')
                callback()
                page.context.start_workflow.assert_called_once_with(
                    start_index=source_row, start_step_id=self.source.step_at(source_row)['step_id'], run_start_row=True,
                    include_script_globals=False,
                )

    def test_workflow_rows_have_no_content_tooltip(self):
        self.session.add_step({'kind': 'plugin', 'plugin': 'lobby_adventure_open'})
        for proxy, expected in ((self.proxy(False), '后台打开冒险模式'), (self.proxy(True), 'G2')):
            with self.subTest(expected=expected):
                row = proxy.rowCount() - 1
                self.assertEqual(proxy.index(row, 2).data(Qt.DisplayRole), expected)
                for column in range(self.source.RUN_COLUMN):
                    self.assertIsNone(proxy.index(row, column).data(Qt.ToolTipRole))
                tooltip = proxy.index(row, self.source.RUN_COLUMN).data(Qt.ToolTipRole)
                self.assertEqual(tooltip, None if proxy.globals_only else "执行此行一次")

    def test_global_commands_restore_step_scope_even_when_a_command_fails(self):
        page = SimpleNamespace(view=object(), global_view=object(), _active_view=None)
        def fail():
            self.assertIs(page._active_view, page.global_view)
            raise ValueError('cancelled')
        with self.assertRaises(ValueError):
            WorkflowsPage._global_action(page, fail)
        self.assertIs(page._active_view, page.view)

    def test_execution_progress_and_restart_use_step_section_numbers(self):
        from unittest.mock import patch
        from macroflow.services.playback import PlaybackService
        from macroflow.services import workflow as service
        events = []
        playback = PlaybackService(on_event=events.append)
        calls = []
        def run(_playback, step, *_args):
            calls.append(step['script'])
            if len(calls) == 1:
                playback._restart_impl({'restart_workflow_target_row': 2})
        with patch.object(service, '_run_script_step', side_effect=run), \
                patch.object(service, '_ForegroundMinimizer'), patch.object(service, '_wait_active'):
            service.run_workflow(playback, self.session.workflow, test_mode=True, include_global_modules=False)
        self.assertEqual(calls, ['A', 'B', 'C'])
        progress = [event['text'] for event in events if event['kind'] == 'progress']
        self.assertTrue(progress[0].startswith('工作流 1/3'), progress)
        self.assertTrue(progress[1].startswith('工作流 2/3'), progress)


class DuplicateWorkflowTests(unittest.TestCase):
    def test_duplicating_clears_the_source_session_dirty_flag(self):
        from unittest.mock import patch as patch

        session = WorkflowSession.new('原件')
        session.checkpoint()
        session.workflow.name = '改过的名字'
        self.assertTrue(session.dirty)

        page = SimpleNamespace(
            session=session,
            context=SimpleNamespace(open_workflow=Mock(), refresh_library=Mock()),
            banner=SimpleNamespace(show_message=Mock()),
        )
        copied = Path('副本.json')
        with patch('macroflow.ui.qt.pages.workflows.save_workflow_copy',
                   return_value=copied), patch(
                'macroflow.ui.qt.pages.workflows.QInputDialog.getText',
                return_value=('副本', True)):
            WorkflowsPage._duplicate_workflow(page)
        self.assertFalse(session.dirty)
        page.context.open_workflow.assert_called_once_with(copied)
