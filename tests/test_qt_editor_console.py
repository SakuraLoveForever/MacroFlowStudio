"""Approved editor console contracts without constructing any GUI objects."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QItemSelectionModel, QMargins, QModelIndex, Qt
from PySide6.QtWidgets import QBoxLayout

from macroflow.services.session import ScriptSession, WorkflowSession
from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt import app as shell
from macroflow.ui.qt.pages import scripts, workflows
from macroflow.ui.qt.models import ActionTableModel, ActionFilterProxy, WorkflowTableModel, WorkflowSectionProxy


class EditorConsoleTests(unittest.TestCase):
    def test_document_refresh_reuses_source_window_and_connects_buffer_feedback_once(self):
        session = ScriptSession.new('native')
        window = Mock(session=session)
        window.python_editor.code.action_ranges = []
        page = Mock(context=SimpleNamespace(script_session=session, script_editor_window=Mock(return_value=window)),
            _source_window=None, _connected_source_windows=set(), document_header=None)
        page._session = lambda: session
        page._source_document = scripts.ScriptsPage._source_document
        page._refresh_document_summary = scripts.ScriptsPage._refresh_document_summary.__get__(page)
        owner = object()
        page.window.return_value = owner
        with patch.object(scripts, 'challenge_course_source', return_value=None):
            scripts.ScriptsPage._sync_document_controls(page, session)
            scripts.ScriptsPage._sync_document_controls(page, session)
        self.assertIs(page._source_window, window)
        window.python_editor.code.textChanged.connect.assert_called_once()
        window.python_editor.actionsChanged.connect.assert_called_once()
        page.action_editor_scroll.setVisible.assert_called_with(False)
        self.assertIs(page.context.script_session, session)
        scripts.ScriptsPage._open_source_window(page)
        window.show.assert_called_once()

    def test_script_conflicting_options_follow_real_editability_without_hiding_source(self):
        session = ScriptSession.new('native')
        page = Mock()
        page._session.return_value = session
        scripts.ScriptsPage.set_editable(page, False)
        for control in (page.repeat_spin, page.activate_target_check, page._action_footer,
                        page.mojin_route_button, page.course_editor, page.source_properties_button):
            control.setEnabled.assert_called_with(False)
        page.source_open_button.setEnabled.assert_not_called()
        scripts.ScriptsPage.set_editable(page, True)
        page._action_footer.setEnabled.assert_called_with(True)

    def test_script_workspace_routes_original_controls_and_wraps_only_once(self):
        page = Mock(task_kind='script')
        page.scripts_page = Mock()
        page.workflows_page = Mock()
        with patch.multiple(shell, QWidget=Mock(), QVBoxLayout=Mock(), QGridLayout=Mock(),
                QComboBox=Mock(), QCheckBox=Mock(), migrated_button=Mock(side_effect=lambda *a, **k: Mock()),
                PageHeader=Mock(), script_type_combo=Mock()):
            result = MainWindow._build_scripts_workspace(page)
        self.assertIs(result, page._scroll.return_value)
        page._scroll.assert_called_once()
        page.script_save_button.clicked.connect.assert_called_once_with(page.scripts_page.save)
        page.recording_button.clicked.connect.assert_called_once_with(page.toggle_recording)
        page.debug_button.clicked.connect.assert_called_once_with(page.scripts_page.run_single)
        page.scripts_page.execution_options.addWidget.assert_called_once_with(page.script_globals_check)
        self.assertEqual(page.scripts_page.execution_shortcuts.addWidget.call_args_list,
            [unittest.mock.call(page.recording_button), unittest.mock.call(page.debug_button)])
        self.assertIs(page.scripts_page.document_header, page.script_document_header)
        page.scripts_scroll.viewport.return_value.installEventFilter.assert_called_once_with(page)

    def test_picker_reflows_the_same_three_widgets_using_available_width(self):
        page = SimpleNamespace(task_toolbar=Mock(), task_picker_row=Mock(), _picker_stacked=None,
            script_type_combo=Mock(), script_chapter_combo=Mock(), task_combo=Mock(),
            scripts_scroll=Mock(), scripts_content_layout=Mock(), task_toolbar_layout=Mock(), scripts_page=Mock())
        for layout in (page.scripts_content_layout, page.task_toolbar_layout, page.task_picker_row):
            layout.contentsMargins.return_value = QMargins(0, 0, 0, 0)
        for widget in (page.script_type_combo, page.script_chapter_combo, page.task_combo):
            widget.minimumSizeHint.return_value.width.return_value = 180
            widget.minimumWidth.return_value = 0
        page.task_picker_row.spacing.return_value = 8
        page.task_toolbar.width.return_value = 552
        page.scripts_scroll.viewport.return_value.width.return_value = 510
        MainWindow._reflow_task_toolbar(page)
        page.task_picker_row.addWidget.assert_any_call(page.task_combo, 1, 0, 1, 2)
        page.scripts_scroll.viewport.return_value.width.return_value = 900
        MainWindow._reflow_task_toolbar(page)
        page.task_picker_row.addWidget.assert_any_call(page.task_combo, 0, 2, 1, 1)

    def test_script_summary_tracks_shared_buffer_dirty_without_rebinding(self):
        session = ScriptSession.new('草稿')
        page = SimpleNamespace(context=SimpleNamespace(script_session=session),
            current_file=Mock(), document_state=Mock(), source_file=Mock(), document_header=None)
        page._session = lambda: session
        scripts.ScriptsPage._refresh_document_summary(page)
        self.assertIn('原生脚本', page.document_state.setText.call_args.args[0])
        self.assertIn('未保存', page.document_state.setText.call_args.args[0])
        session.source_buffer.text += '\n# shared edit\n'
        scripts.ScriptsPage._refresh_document_summary(page)
        self.assertIn('未保存', page.document_state.setText.call_args.args[0])
        self.assertIs(page.context.script_session, session)

    def test_text_source_summary_does_not_claim_native_action_document(self):
        session = ScriptSession.new('legacy')
        session.path = Path('legacy.txt')
        page = Mock(document_header=None)
        page._session.return_value = session
        scripts.ScriptsPage._refresh_document_summary(page)
        self.assertIn('文本源码', page.document_state.setText.call_args.args[0])

    def test_script_columns_use_content_hints_and_reuse_controls(self):
        page = SimpleNamespace(document_columns=Mock(), source_info=Mock(), execution_panel=Mock())
        page.source_info.minimumSizeHint.return_value.width.return_value = 420
        page.execution_panel.sizeHint.return_value.width.return_value = 280
        page.document_columns.spacing.return_value = 16
        page.document_columns.direction.return_value = QBoxLayout.TopToBottom
        page.document_columns.setDirection.side_effect = lambda value: setattr(
            page.document_columns.direction, 'return_value', value)
        scripts.ScriptsPage._reflow_document_columns(page, 1000)
        page.document_columns.setDirection.assert_called_with(QBoxLayout.LeftToRight)
        scripts.ScriptsPage._reflow_document_columns(page, 520)
        page.document_columns.setDirection.assert_called_with(QBoxLayout.TopToBottom)
        page.execution_panel.sizeHint.return_value.width.return_value = 700
        scripts.ScriptsPage._reflow_document_columns(page, 1000)
        page.document_columns.setDirection.assert_called_with(QBoxLayout.TopToBottom)

    def test_queue_document_heading_exposes_save_but_no_second_run_button(self):
        page = Mock(file_menu=Mock())
        with patch.multiple(workflows, QWidget=Mock(), QVBoxLayout=Mock(),
                PageHeader=Mock(), Card=Mock(), FlowLayout=Mock(), QMenu=Mock(),
                QLabel=Mock(), migrated_button=Mock(side_effect=lambda *a, **k: Mock())):
            workflows.WorkflowsPage._build_queue_heading(page)
        page.queue_save_button.clicked.connect.assert_called_once_with(page._save)
        self.assertNotIn('queue_run_button', vars(page))
        page.queue_header.add_action.assert_any_call(page.queue_save_button)

    def test_source_summary_includes_read_only_and_native_dirty_in_heading(self):
        session = WorkflowSession.new('示例')
        page = SimpleNamespace(session=session, model=Mock(), section_pivot=Mock(),
            dirty_label=Mock(), embedded=True, queue_header=Mock(), queue_document_state=Mock(),
            _update_table_heights=Mock(), runPresentationChanged=Mock())
        workflows.WorkflowsPage._update_header(page)
        page.queue_header.set_title.assert_called_with('示例')
        self.assertIn('未保存', page.queue_document_state.setText.call_args.args[0])
        session.path = Path('native.PY')
        page.model.steps.return_value = []
        workflows.WorkflowsPage._update_header(page)
        self.assertIn('只读', page.queue_document_state.setText.call_args.args[0])

    def test_narrow_queue_keeps_all_columns_and_moves_low_frequency_actions_to_menu(self):
        page = SimpleNamespace(view=Mock(), queue_scroll=Mock(), settings_button=Mock(),
            queue_clear_button=Mock(), queue_settings_action=Mock(), queue_clear_action=Mock(),
            queue_document_state=Mock(), queue_edit_button=Mock(), _reflow_queue_fields=Mock())
        page.queue_scroll.viewport.return_value.width.return_value = 510
        page.settings_button.sizeHint.return_value.width.return_value = 140
        page.queue_clear_button.sizeHint.return_value.width.return_value = 140
        page.queue_document_state.sizeHint.return_value.width.return_value = 160
        page.queue_edit_button.sizeHint.return_value.width.return_value = 110
        page.view.horizontalHeader.return_value.length.return_value = 900
        workflows.WorkflowsPage._reflow_queue(page)
        page.settings_button.setVisible.assert_called_with(False)
        page.queue_clear_action.setVisible.assert_called_with(True)
        moved = [call.args for call in page.view.horizontalHeader.return_value.moveSection.call_args_list]
        self.assertTrue(moved)
        page.view.setColumnHidden.assert_not_called()
        page.view.scrollTo.assert_not_called()

    def test_add_form_reflows_same_fields_and_does_not_repeat_equal_layout(self):
        page = SimpleNamespace(queue_add_card=Mock(), queue_fields=Mock(),
            queue_field_items=[(Mock(), Mock()) for _ in range(5)], _queue_field_columns=5,
            queue_scroll=Mock())
        page.queue_add_card.body.width.return_value = 1000
        page.queue_scroll.viewport.return_value.width.return_value = 510
        page.queue_scroll.widget.return_value.layout.return_value.contentsMargins.return_value = QMargins()
        page.queue_add_card.contentsMargins.return_value = QMargins()
        page.queue_add_card.body_layout.contentsMargins.return_value = QMargins(8, 0, 8, 0)
        page.queue_fields.contentsMargins.return_value = QMargins()
        page.queue_fields.horizontalSpacing.return_value = 8
        for label, field in page.queue_field_items:
            label.sizeHint.return_value.width.return_value = 100
            field.minimumSizeHint.return_value.width.return_value = 180
            field.minimumWidth.return_value = 0
        workflows.WorkflowsPage._reflow_queue_fields(page)
        self.assertEqual(page._queue_field_columns, 2)
        self.assertEqual(page.queue_fields.addWidget.call_count, 10)
        workflows.WorkflowsPage._reflow_queue_fields(page)
        self.assertEqual(page.queue_fields.addWidget.call_count, 10)


class EditorReviewRegressionTests(unittest.TestCase):
    def test_dirty_state_updates_before_existing_editor_refresh_error_propagates(self):
        session = ScriptSession.new('review')
        session.path = Path('review.json')
        page = Mock(document_header=None)
        page._session.return_value = session
        page._source_document.return_value = False
        scripts.ScriptsPage._refresh_document_summary(page)
        session.checkpoint()
        page.python_editor.bind.side_effect = ValueError('source bind original error')
        with self.assertRaisesRegex(ValueError, 'source bind original error'):
            scripts.ScriptsPage._refresh_editor(page)
        self.assertIn('未保存', page.document_state.setText.call_args.args[0])

    def test_viewport_resize_runs_reflow_once_without_creating_controls(self):
        for module, owner, is_workflow in ((shell, MainWindow, False), (workflows, workflows.WorkflowsPage, True)):
            page = Mock(embedded=is_workflow)
            viewport = page.queue_scroll.viewport.return_value if is_workflow else page.scripts_scroll.viewport.return_value
            event = QEvent(QEvent.Resize)
            with patch.object(module, 'super', return_value=Mock(), create=True):
                owner.eventFilter(page, viewport, event)
            reflow = page._reflow_queue if is_workflow else page._reflow_task_toolbar
            reflow.assert_called_once_with()
            page._build_queue_add_form.assert_not_called()
            page._build_scripts_workspace.assert_not_called()

    def test_dirty_refresh_covers_dialog_action_and_batch_mutations(self):
        for operation in ('pick', 'trigger_dialog', 'clear_trigger', 'actions', 'batch'):
            with self.subTest(operation=operation):
                session = ScriptSession.new('review')
                session.path = Path('review.json')
                session.script.actions = [{'type': 'delay', 'ms': 1, 'action_id': 'A'}]
                if operation == 'clear_trigger':
                    session.script.settings['trigger'] = {'module_key': 'old'}
                page = Mock(_loading=False, _activation_signature=None, document_header=None, python_editor=None)
                page._session.return_value = session
                page.context.settings = {}
                page.context.module_objects = {}
                page._source_document = scripts.ScriptsPage._source_document
                page._refresh_editor = scripts.ScriptsPage._refresh_editor.__get__(page)
                page._selected_source_rows.return_value = [0]
                page.trigger_combo.currentData.return_value = ''
                scripts.ScriptsPage._refresh_document_summary(page)
                self.assertIn('已保存', page.document_state.setText.call_args.args[0])
                if operation == 'pick':
                    dialog = Mock(selected={'process_name': 'review.exe'})
                    dialog.exec.return_value = scripts.QDialog.Accepted
                    with patch.object(scripts, 'WindowPickerDialog', return_value=dialog), patch.object(
                            scripts, 'activation_signature', return_value={'process_name': 'review.exe'}):
                        scripts.ScriptsPage.pick_activation_window(page)
                elif operation == 'trigger_dialog':
                    dialog = Mock(result_trigger={'module_key': 'condition'})
                    dialog.exec.return_value = 1
                    with patch.object(scripts, 'TriggerConditionDialog', return_value=dialog):
                        scripts.ScriptsPage.edit_trigger(page)
                elif operation == 'clear_trigger':
                    scripts.ScriptsPage._apply_trigger(page, 0)
                elif operation == 'actions':
                    scripts.ScriptsPage._actions_changed(page, [{'type': 'delay', 'ms': 2}])
                else:
                    with patch.object(scripts, 'ask_integer', return_value=(42, True)):
                        scripts.ScriptsPage.batch_delay(page)
                self.assertTrue(session.dirty)
                self.assertIn('未保存', page.document_state.setText.call_args.args[0])
                page._sync_document_controls.assert_not_called()

    def test_saved_document_settings_handlers_update_dirty_without_header_refresh(self):
        for method, arguments in (
                ('_apply_mojin_respawn', (True,)), ('_apply_activation_toggle', (True,)),
                ('_apply_activation_interval', ()), ('_apply_category', (0,)),
                ('_apply_trigger', (0,)), ('clear_activation_window', ())):
            with self.subTest(method=method):
                session = ScriptSession.new('review')
                session.path = Path('review.json')
                page = Mock(_loading=False, _activation_signature=None, document_header=Mock())
                page._session.return_value = session
                page.context.settings = {}
                page.context.module_objects = {'trigger': {'name': 'trigger'}}
                page.category_combo.currentData.return_value = 'event'
                page.trigger_combo.currentData.return_value = 'trigger'
                page.activation_interval.value.return_value = 1500
                scripts.ScriptsPage._refresh_document_summary(page)
                self.assertIn('已保存', page.document_state.setText.call_args.args[0])
                page.document_header.reset_mock()
                getattr(scripts.ScriptsPage, method)(page, *arguments)
                self.assertTrue(session.dirty)
                self.assertIn('未保存', page.document_state.setText.call_args.args[0])
                page.document_header.set_title.assert_not_called()
                page._sync_document_controls.assert_not_called()

    def test_constraint_expanded_picker_reflows_from_viewport_and_explicit_minimum(self):
        page = SimpleNamespace(task_toolbar=Mock(), task_picker_row=Mock(), _picker_stacked=False,
            script_type_combo=Mock(), script_chapter_combo=Mock(), task_combo=Mock(),
            scripts_scroll=Mock(), scripts_content_layout=Mock(), task_toolbar_layout=Mock(), scripts_page=Mock())
        for layout in (page.scripts_content_layout, page.task_toolbar_layout, page.task_picker_row):
            layout.contentsMargins.return_value = QMargins(6, 0, 6, 0)
        for control in (page.script_type_combo, page.script_chapter_combo, page.task_combo):
            control.minimumWidth.return_value = 180
            control.minimumSizeHint.return_value.width.return_value = 100
        page.task_picker_row.spacing.return_value = 6
        page.task_toolbar.width.return_value = 552
        for width, expected in ((510, True), (820, False), (510, True)):
            page.scripts_scroll.viewport.return_value.width.return_value = width
            MainWindow._reflow_task_toolbar(page)
            self.assertEqual(page._picker_stacked, expected)
        page.task_combo.minimumSizeHint.return_value.width.return_value = 600
        page.scripts_scroll.viewport.return_value.width.return_value = 820
        MainWindow._reflow_task_toolbar(page)
        self.assertTrue(page._picker_stacked)

    def test_constraint_expanded_add_grid_uses_viewport_margins_and_explicit_minimum(self):
        page = SimpleNamespace(queue_add_card=Mock(), queue_fields=Mock(), queue_scroll=Mock(),
            queue_field_items=[(Mock(), Mock()) for _ in range(5)], _queue_field_columns=5)
        page.queue_add_card.body.width.return_value = 548
        page.queue_scroll.widget.return_value.layout.return_value.contentsMargins.return_value = QMargins()
        page.queue_add_card.contentsMargins.return_value = QMargins()
        page.queue_add_card.body_layout.contentsMargins.return_value = QMargins(8, 0, 8, 0)
        page.queue_fields.contentsMargins.return_value = QMargins()
        page.queue_fields.horizontalSpacing.return_value = 8
        for label, field in page.queue_field_items:
            label.sizeHint.return_value.width.return_value = 60
            field.minimumSizeHint.return_value.width.return_value = 100
            field.minimumWidth.return_value = 100
        for width, columns in ((510, 4), (1000, 5), (510, 4)):
            page.queue_scroll.viewport.return_value.width.return_value = width
            workflows.WorkflowsPage._reflow_queue_fields(page)
            self.assertEqual(page._queue_field_columns, columns)
        for label, field in page.queue_field_items:
            field.minimumWidth.return_value = 180
        workflows.WorkflowsPage._reflow_queue_fields(page)
        self.assertEqual(page._queue_field_columns, 2)
        workflows.WorkflowsPage._reflow_queue_fields(page)
        self.assertEqual(page.queue_fields.addWidget.call_count, 40)


def workflow_controls(session):
    model = WorkflowTableModel(session)
    steps = WorkflowSectionProxy(False)
    guards = WorkflowSectionProxy(True)
    steps.setSourceModel(model)
    guards.setSourceModel(model)
    page = Mock(session=session, model=model, steps_proxy=steps, globals_proxy=guards,
        embedded=True, _run_state=workflows.WorkflowRunState(),
        context=SimpleNamespace(playback=SimpleNamespace(running=False),
            recording=SimpleNamespace(running=False), python_workflow_building=False, script_save_committing=False, script_save_running=False,
            settings={}, start_workflow=Mock(return_value=True), save_workflow=Mock()),
        _cleanup_blocked=False, _cleanup_retry_at=0, can_run=False, can_pause=False,
        can_stop=False, run_paused=False)
    page.steps_toolbar.count.return_value = page.globals_toolbar.count.return_value = 0
    page.global_view.selectionModel.return_value.selectedRows.return_value = []
    page._run_timer.isActive.return_value = False
    page._selected_row.return_value = None
    page.queue_kind.currentData.return_value = 'script'
    page.queue_chapter.count.return_value = page.queue_stage.count.return_value = 0
    page.queue_choice.count.return_value = 0
    for name in ('_can_edit', '_sync_queue_controls', '_sync_global_selection', '_prepare_run', '_save'):
        setattr(page, name, getattr(workflows.WorkflowsPage, name).__get__(page))
    return page


class EditorExecutionTests(unittest.TestCase):
    def test_checkbox_only_updates_dirty_status_without_header_or_table_reset(self):
        session = WorkflowSession.new('native')
        session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 1}})
        page = Mock(session=session, embedded=True)
        workflows.WorkflowsPage._on_step_enabled_changed(page, 0)
        page._update_header.assert_not_called()
        page.queue_document_state.setText.assert_called_once_with('原生队列 · 未保存')

    def test_all_python_workflows_are_read_only_but_empty_preview_can_run(self):
        for path in ('native.py', 'logic.PY'):
            with self.subTest(path=path):
                session = WorkflowSession.new('source')
                session.path = Path(path)
                page = workflow_controls(session)
                workflows.WorkflowsPage._sync_run_controls(page)
                self.assertTrue(page.can_run)
                page.queue_save_button.setEnabled.assert_called_with(False)
                page.queue_add_button.setEnabled.assert_called_with(False)
                page.settings_button.setEnabled.assert_called_with(False)
                self.assertTrue(workflows.WorkflowsPage._run_all(page))
                page.context.start_workflow.assert_called_once_with(include_script_globals=True)
                page.context.save_workflow.assert_not_called()

    def test_empty_native_disables_run_and_stopping_disables_all_conflicting_edits(self):
        session = WorkflowSession.new('native')
        page = workflow_controls(session)
        workflows.WorkflowsPage._sync_run_controls(page)
        self.assertFalse(page.can_run)
        session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 1}})
        page.model.set_session(session)
        workflows.WorkflowsPage._sync_run_controls(page)
        self.assertTrue(page.can_run)
        page._run_state.phase = 'stopping'
        page.context.playback.running = True
        workflows.WorkflowsPage._sync_run_controls(page)
        self.assertFalse(page.can_run)
        self.assertFalse(page.can_stop)
        page.queue_save_button.setEnabled.assert_called_with(False)
        page.queue_edit_button.setEnabled.assert_called_with(False)
        page.queue_import_button.setEnabled.assert_called_with(False)

    def test_native_failed_presave_keeps_original_error_and_draft_and_never_starts(self):
        session = WorkflowSession.new('draft')
        session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 1}})
        page = workflow_controls(session)
        page.context.save_workflow.side_effect = OSError('disk write: 原文保留')
        self.assertFalse(workflows.WorkflowsPage._run_all(page))
        page.context.start_workflow.assert_not_called()
        page.banner.show_message.assert_called_once_with('保存失败：disk write: 原文保留', 'error', 6000)
        self.assertTrue(session.dirty)


class WorkflowIdentityTests(unittest.TestCase):
    def test_refresh_preserves_selected_step_ids_and_scroll_anchors_after_reorder(self):
        session = WorkflowSession.new('identity')
        for name in ('A', 'B', 'C'):
            session.add_step({'kind': 'script', 'script': name})
        model = WorkflowTableModel(session)
        proxy = WorkflowSectionProxy(False)
        proxy.setSourceModel(model)
        selection = QItemSelectionModel(proxy)
        selection.setCurrentIndex(proxy.index(1, 0), QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        view = Mock()
        view.model.return_value = proxy
        view.selectionModel.return_value = selection
        view.rowAt.return_value = 1
        view.rowViewportPosition.return_value = -7
        view.verticalScrollBar.return_value.value.return_value = 10
        view.horizontalScrollBar.return_value.value.return_value = 22
        page = SimpleNamespace(model=model, _table_positions={}, _restoring_selection=False)
        workflows.WorkflowsPage._remember_table_state(page, view)
        selected_id = session.steps[1]['step_id']
        session.workflow.steps[:] = [session.steps[2], session.steps[0], session.steps[1]]
        model.set_session(session)
        workflows.WorkflowsPage._restore_table_state(page, view)
        rows = selection.selectedRows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(model.step_at(proxy.mapToSource(rows[0]).row())['step_id'], selected_id)
        self.assertEqual(selection.currentIndex().row(), 2)
        view.horizontalScrollBar.return_value.setValue.assert_called_with(22)
        view.scrollTo.assert_called_once()

    def test_deleted_identity_does_not_select_unrelated_row(self):
        session = WorkflowSession.new('identity')
        session.add_step({'kind': 'script', 'script': 'A'})
        model = WorkflowTableModel(session)
        proxy = WorkflowSectionProxy(False)
        proxy.setSourceModel(model)
        selection = QItemSelectionModel(proxy)
        selection.setCurrentIndex(proxy.index(0, 0), QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        view = Mock()
        view.model.return_value = proxy
        view.selectionModel.return_value = selection
        view.rowAt.return_value = 0
        view.rowViewportPosition.return_value = 0
        view.verticalScrollBar.return_value.value.return_value = 0
        page = SimpleNamespace(model=model, _table_positions={}, _restoring_selection=False)
        workflows.WorkflowsPage._remember_table_state(page, view)
        session.workflow.steps.clear()
        session.add_step({'kind': 'script', 'script': 'different'})
        model.set_session(session)
        workflows.WorkflowsPage._restore_table_state(page, view)
        self.assertEqual(selection.selectedRows(), [])
        self.assertFalse(selection.currentIndex().isValid())


class ScriptIdentityTests(unittest.TestCase):
    def test_action_refresh_preserves_real_action_identity_and_skips_equal_reset(self):
        actions = [{'type': 'delay', 'ms': 10, 'action_id': name} for name in ('A', 'B')]
        model = ActionTableModel(actions=actions)
        proxy = ActionFilterProxy()
        proxy.setSourceModel(model)
        selection = QItemSelectionModel(proxy)
        selection.setCurrentIndex(proxy.index(1, 0), QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        view = Mock()
        view.selectionModel.return_value = selection
        view.rowAt.return_value = 1
        view.rowViewportPosition.return_value = 0
        view.verticalScrollBar.return_value.value.return_value = 0
        editor = Mock(model=model, view=view)
        editor.set_actions.side_effect = model.set_actions
        page = SimpleNamespace(editor=editor, proxy=proxy)
        scripts.ScriptsPage._set_editor_actions(page, actions)
        editor.set_actions.assert_not_called()
        scripts.ScriptsPage._set_editor_actions(page, list(reversed(actions)))
        self.assertEqual(selection.currentIndex().row(), 0)
        self.assertEqual(selection.selectedRows()[0].row(), 0)
