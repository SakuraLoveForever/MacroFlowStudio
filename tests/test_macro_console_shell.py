"""Console shell contracts; Qt widgets are mocked at the presentation boundary."""
from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.qt.app import MainWindow, NAV_ITEMS
from macroflow.ui.qt.task_workbench import TaskWorkbench
from macroflow.ui.qt.workflow_run_state import WorkflowRunState
from macroflow.ui.qt.widgets.studio_panels import ScriptExecution


def workbench():
    page = SimpleNamespace(context=SimpleNamespace(workflow_session=None, log_lines=deque()),
        owner=SimpleNamespace(_can_change_task=lambda: True), _preset_session=None,
        preset_combo=Mock(), mode_combo=Mock(), first_combo=Mock(), cycle_combo=Mock(), repeats_spin=Mock(),
        timeout_spin=Mock(), save_button=Mock(), configuration_hint=Mock(),
        execution_phase=Mock(), execution_detail=Mock(), recent_logs=Mock(),
        _presentation=None, _logs_dirty=True, _logs_timer=Mock(), isVisible=Mock(return_value=True))
    page.mode_combo.currentData.return_value = 'both'
    page.first_combo.currentData.return_value = None
    page.cycle_combo.currentData.return_value = None
    page._logs_timer.isActive.return_value = False
    for name in ('set_execution_state', '_queue_recent_logs', '_flush_recent_logs', 'update_availability'):
        setattr(page, name, getattr(TaskWorkbench, name).__get__(page))
    return page


class ConsoleShellTests(unittest.TestCase):
    def test_initialize_uses_background_refresh_and_never_announces_early_success(self):
        context = SimpleNamespace(library_refresh_running=False, library_refresh_cancelling=False, script_save_running=False, script_save_committing=False, reject_script_reference_commit=lambda:False, reject_pending_script_save=lambda:False,
            bound_window={'hwnd': 1}, bound_title='bound', start_library_refresh=Mock(), cancel_library_refresh=Mock())
        page = SimpleNamespace(context=context, refresh_window=Mock(), owner=SimpleNamespace(banner=Mock()),
                               initialize_button=Mock(), window_label=Mock())
        TaskWorkbench.initialize(page)
        context.start_library_refresh.assert_called_once()
        page.owner.banner.show_message.assert_not_called()
        context.library_refresh_running = True
        context.bound_window = None
        TaskWorkbench.refresh_window(page)
        page.initialize_button.setText.assert_called_with('取消刷新')
        page.initialize_button.setEnabled.assert_called_with(True)
        TaskWorkbench.initialize(page)
        context.cancel_library_refresh.assert_called_once()
        context.library_refresh_cancelling = True
        TaskWorkbench.refresh_window(page)
        page.initialize_button.setEnabled.assert_called_with(False)

    def test_responsive_density_keeps_navigation_and_execution_bar(self):
        window = SimpleNamespace(navigation=Mock(), page_breadcrumb=Mock(), command_button=Mock(),
            settings_button=Mock(), run_progress=Mock(), shelf=Mock(), dock=Mock(),
            nav_buttons={key: Mock() for key in ('home', 'workflows', 'scripts', 'modules', 'plugins', 'management', 'logs')})
        for width, rail, head, foot in [(1280, 176, 48, 52), (820, 176, 48, 52), (600, 52, 44, 52)]:
            MainWindow._update_navigation_density(window, width)
            window.navigation.setFixedWidth.assert_called_with(rail)
            window.shelf.setMinimumHeight.assert_called_with(head)
            window.dock.setMinimumHeight.assert_called_with(foot)
        self.assertEqual([key for key, _ in NAV_ITEMS if key != 'settings'],
                         ['home', 'workflows', 'scripts', 'modules', 'plugins', 'management', 'logs'])

    def test_empty_configuration_disables_save_with_reason(self):
        page = workbench()
        TaskWorkbench.update_availability(page, True)
        page.save_button.setEnabled.assert_called_with(False)
        self.assertIn('选择', page.configuration_hint.setText.call_args.args[0])
        page.first_combo.currentData.return_value = 'first.py'
        TaskWorkbench.update_availability(page, True)
        page.save_button.setEnabled.assert_called_with(True)
        TaskWorkbench.update_availability(page, False)
        page.save_button.setEnabled.assert_called_with(False)

    def test_native_preset_fields_remain_read_only(self):
        page = workbench()
        page._preset_session = page.context.workflow_session = object()
        page.owner.workflows_page = SimpleNamespace(can_run=True)
        TaskWorkbench.update_availability(page, True)
        for control in (page.mode_combo, page.first_combo, page.cycle_combo, page.repeats_spin, page.timeout_spin):
            control.setEnabled.assert_called_with(False)
        page.save_button.setEnabled.assert_called_with(True)
        self.assertIn('多任务', page.configuration_hint.setText.call_args.args[0])

    def test_execution_state_updates_only_when_changed_and_keeps_error_detail(self):
        page = workbench()
        TaskWorkbench.set_execution_state(page, 'failed', '执行失败', '第 3 步 · 原始错误')
        TaskWorkbench.set_execution_state(page, 'failed', '执行失败', '第 3 步 · 原始错误')
        page.execution_detail.setText.assert_called_once_with('第 3 步 · 原始错误')
        page.execution_phase.setText.assert_called_once_with('执行失败')

    def test_event_log_summary_coalesces_and_does_not_refresh_hidden_page(self):
        page = workbench()
        page.isVisible.return_value = False
        page.context.log_lines.extend(['旧事件', '<真实错误>', '最后事件'])
        TaskWorkbench._queue_recent_logs(page, '最后事件')
        page._logs_timer.start.assert_not_called()
        page.recent_logs.setText.assert_not_called()
        page.isVisible.return_value = True
        TaskWorkbench._queue_recent_logs(page, '')
        page._logs_timer.start.assert_called_once_with(80)
        TaskWorkbench._flush_recent_logs(page)
        page.recent_logs.setText.assert_called_once_with('旧事件\n<真实错误>\n最后事件')
        self.assertFalse(page._logs_dirty)

    def test_log_summary_limits_existing_store_to_last_four_events(self):
        page = workbench()
        page.context.log_lines.extend(str(i) for i in range(100))
        TaskWorkbench._flush_recent_logs(page)
        page.recent_logs.setText.assert_called_once_with('96\n97\n98\n99')
        self.assertEqual(len(page.context.log_lines), 100)

    def test_configuration_mode_disables_irrelevant_fields(self):
        page = workbench()
        for mode, first, cycle in [('first', True, False), ('cycle', False, True), ('both', True, True)]:
            page.mode_combo.currentData.return_value = mode
            TaskWorkbench.update_availability(page, True)
            page.first_combo.setEnabled.assert_called_with(first)
            page.cycle_combo.setEnabled.assert_called_with(cycle)
            page.repeats_spin.setEnabled.assert_called_with(cycle)


class ShellIntegrationTests(unittest.TestCase):
    def setUp(self):
        state = WorkflowRunState()
        workflow = Mock(can_run=True, can_stop=False, run_paused=False, can_pause=False, run_state=state)
        workflow._can_edit.return_value = True
        home = Mock(can_run=False)
        self.window = SimpleNamespace(context=SimpleNamespace(playback=SimpleNamespace(running=False, paused=False),
            recording=SimpleNamespace(running=False), script_session=object(),
            library_refresh_running=False, library_refresh_cancelling=False, script_save_running=False, script_save_committing=False, reject_script_reference_commit=lambda:False, reject_pending_script_save=lambda:False),
            workflows_page=workflow, scripts_page=Mock(), task_kind='workflow', _execution_kind='workflow',
            _script_execution=ScriptExecution(), phase_label=Mock(), dock_status=Mock(),
            run_progress=Mock(), run_strip=Mock(), task_run_button=Mock(), task_pause_button=Mock(),
            dock_stop_button=Mock(), task_combo=Mock(), script_type_combo=Mock(), script_chapter_combo=Mock(),
            task_file_button=Mock(), refresh_tasks_button=Mock(), script_globals_check=Mock(),
            script_save_button=Mock(), recording_button=Mock(), debug_button=Mock(),
            _scheduled_session=None, pages={'home': home, 'workflows': object(), 'scripts': object(), 'logs': object(), 'management': object()},
            _current_route='home', stack=Mock(), nav_buttons={key: Mock() for key in
                ('home', 'workflows', 'scripts', 'modules', 'plugins', 'management', 'logs')},
            navigation=Mock(), management_button=Mock(), management_hub=Mock(),
            back_button=Mock(), page_breadcrumb=Mock(), _show_task=Mock(), setWindowTitle=Mock(),
            _update_navigation_density=Mock(), width=lambda: 820, banner=Mock(), _last_status='',
            task_workbench=home)
        self.window.dock_status.text.return_value = ''
        self.window.dock_status.setText.side_effect = lambda value: setattr(self.window.dock_status.text, 'return_value', value)
        for name in ('_can_change_task', 'current_key', '_update_controls', 'select_page', 'run_current',
                     'open_management_tool'):
            setattr(self.window, name, getattr(MainWindow, name).__get__(self.window))
        self.state = state
        self.home = home

    def test_library_refresh_can_cancel_even_when_execution_disables_task_changes(self):
        self.window.context.library_refresh_running = True
        self.window.context.playback.running = True
        self.window._update_controls()
        self.window.refresh_tasks_button.setEnabled.assert_called_with(True)
        self.assertIn('取消', self.window.refresh_tasks_button.setToolTip.call_args.args[0])
        self.window.context.library_refresh_cancelling = True
        self.window._update_controls()
        self.window.refresh_tasks_button.setEnabled.assert_called_with(False)
        self.assertIn('取消中', self.window.refresh_tasks_button.setToolTip.call_args.args[0])

    def test_refresh_toggle_routes_start_and_cancel_without_changing_selection(self):
        self.window.context.start_library_refresh = Mock()
        self.window.context.cancel_library_refresh = Mock()
        MainWindow._toggle_library_refresh(self.window)
        self.window.context.start_library_refresh.assert_called_once()
        self.window.context.library_refresh_running = True
        MainWindow._toggle_library_refresh(self.window)
        self.window.context.cancel_library_refresh.assert_called_once()
        self.window.task_combo.setCurrentIndex.assert_not_called()

    def test_unknown_total_hides_progress_and_workbench_retains_error_and_position(self):
        self.state.phase, self.state.position, self.state.detail = 'failed', '第 3 步', '真实失败详情'
        self.window._update_controls()
        self.window.run_strip.setVisible.assert_called_with(False)
        self.home.set_execution_state.assert_called_with('failed', '执行失败', '第 3 步 · 真实失败详情')
        self.state.total, self.state.row = 10, 3
        self.window._update_controls()
        self.window.run_strip.setVisible.assert_called_with(True)
        self.window.run_progress.setValue.assert_called_with(30)
        self.window.dock_status.setText.assert_called_once_with('执行失败 · 第 3 步')

    def test_stopping_disables_restart_and_preserves_home_configuration(self):
        self.state.phase = 'stopping'
        self.window.workflows_page.can_stop = True
        self.window.workflows_page._can_edit.return_value = False
        self.home.can_run = True
        self.window._update_controls()
        self.window.task_run_button.setEnabled.assert_called_with(False)
        self.window.task_pause_button.setEnabled.assert_called_with(False)
        self.window.dock_stop_button.setEnabled.assert_called_with(False)
        self.home.update_availability.assert_called_with(False)
        self.window.run_current()
        self.home.run_task.assert_not_called()

    def test_navigation_keeps_single_page_instances_and_shares_business_callbacks(self):
        pages = dict(self.window.pages)
        self.window.select_page('logs')
        self.window.nav_buttons['logs'].setChecked.assert_called_with(True)
        self.window.stack.setCurrentWidget.assert_called_with(pages['logs'])
        self.window.run_current()
        self.window.workflows_page._run_all.assert_called_once_with()
        self.window.select_page('home')
        self.window.run_current()
        self.home.run_task.assert_called_once_with()
        self.assertEqual(self.window.pages, pages)

    def test_management_opens_full_page_hub_and_routes_sub_tools(self):
        self.window.select_page('management')
        self.window.stack.setCurrentWidget.assert_called_with(self.window.pages['management'])
        self.assertEqual(self.window.current_key(), 'management')
        self.window.open_management_tool('library')
        self.window.stack.setCurrentWidget.assert_called_with(self.window.pages['scripts'])
        self.window.nav_buttons['management'].setChecked.assert_called_with(True)
        self.window.management_button.setVisible.assert_called_with(True)

    def test_script_run_never_inherits_old_workflow_percentage(self):
        self.state.phase, self.state.total, self.state.row = 'completed', 20, 20
        self.window._execution_kind = 'script'
        self.window._script_execution.apply({'kind': 'started', 'text': '当前脚本'})
        self.window._update_controls()
        self.window.run_strip.setVisible.assert_called_with(False)
        self.home.set_execution_state.assert_called_with('running', '运行中', '当前脚本')

    def test_delayed_start_is_presented_on_home_not_as_idle_without_task(self):
        self.window._scheduled_session = SimpleNamespace(workflow=SimpleNamespace(name='日常任务'))
        self.window._update_controls()
        self.home.set_execution_state.assert_called_with('idle', '等待启动', '等待启动 · 日常任务')

    def test_navigation_hub_does_not_check_other_navigation_buttons(self):
        window = self.window
        window.select_page('management')
        window.nav_buttons['management'].setChecked.assert_called_with(True)
        window.nav_buttons['home'].setChecked.assert_called_with(False)


class WorkbenchBusinessTests(unittest.TestCase):
    def test_composed_workflow_retains_first_cycle_repeat_timeout_and_never_runs_on_prepare(self):
        from macroflow.services.session import WorkflowSession
        page = workbench()
        page.context.new_workflow = lambda name: WorkflowSession.new(name)
        page.context.workflow_session = None
        page._prepared_session = None
        page.owner.workflows_page = Mock()
        page.owner._show_task = Mock()
        page.can_run = True
        page.first_combo.currentData.return_value = 'first.py'
        page.cycle_combo.currentData.return_value = 'cycle.py'
        page.repeats_spin.value.return_value = 3
        page.timeout_spin.value.return_value = 25
        self.assertTrue(TaskWorkbench.prepare_workflow(page, '预设'))
        self.assertEqual([(step['script'], step['repeats'], step['timeout_seconds'])
                          for step in page._prepared_session.steps], [('first.py', 1, 25), ('cycle.py', 3, 25)])
        page.owner.workflows_page._run_all.assert_not_called()

    def test_cancelled_prepare_does_not_replace_session(self):
        page = workbench()
        page.can_run = True
        page.owner.workflows_page = Mock()
        page.owner.workflows_page.confirm_discard.return_value = False
        page.context.workflow_session = original = object()
        self.assertFalse(TaskWorkbench.prepare_workflow(page))
        self.assertIs(page.context.workflow_session, original)

    def test_empty_configuration_does_not_prompt_for_preset_name(self):
        page = workbench()
        page.can_run = False
        with patch('macroflow.ui.qt.task_workbench.QInputDialog.getText') as prompt:
            TaskWorkbench.save_preset(page)
        prompt.assert_not_called()

    def test_workbench_reflows_existing_cards_instead_of_rebuilding_fields(self):
        from PySide6.QtWidgets import QBoxLayout
        page = SimpleNamespace(_layout_density=None, column=Mock(), cards=Mock(), feedback=Mock())
        for width, direction, margin in [(820, QBoxLayout.LeftToRight, 16),
                                          (600, QBoxLayout.TopToBottom, 12),
                                          (1280, QBoxLayout.LeftToRight, 24)]:
            TaskWorkbench._reflow(page, width)
            page.cards.setDirection.assert_called_with(direction)
            page.column.setContentsMargins.assert_called_with(margin, margin, margin, margin)
        page.cards.reset_mock()
        TaskWorkbench._reflow(page, 1300)
        page.cards.setDirection.assert_not_called()

    def test_log_summary_bounds_visible_text_not_the_original_event(self):
        page = workbench()
        page.context.log_lines.append('x' * 2000)
        TaskWorkbench._flush_recent_logs(page)
        self.assertLessEqual(len(page.recent_logs.setText.call_args.args[0]), 241)
        self.assertEqual(len(page.context.log_lines[0]), 2000)


class SharedDocumentContracts(unittest.TestCase):
    def setUp(self):
        ShellIntegrationTests.setUp(self)
        from pathlib import Path
        from macroflow.services.library import LibraryItem
        from macroflow.services.session import ScriptSession, WorkflowSession
        window = self.window
        self.first, self.second = Path('scripts/one/daily.py'), Path('scripts/two/daily.py')
        window.context.library = [LibraryItem('script', self.first, 'daily', 'level'),
                                  LibraryItem('script', self.second, 'daily', 'level')]
        window.context.settings = {}
        window.context.script_session = ScriptSession.new('daily')
        window.context.script_session.path = self.first
        window.context.workflow_session = WorkflowSession.new('workflow')
        window.context.workflow_session.path = Path('workflows/sample.json')
        window.task_kind = 'script'
        window.task_editors = {'script': window.scripts_page, 'workflow': window.workflows_page}
        window.task_heading = Mock()
        window.script_chapter_combo.currentData.return_value = ''
        window.script_type_combo.currentData.return_value = 'level'
        window.script_type_combo.findData.return_value = 1
        window._sync_script_chapter = Mock()
        window._schedule_task_toolbar_reflow = Mock()
        window._update_controls = Mock()
        for name in ('_show_task', '_refresh_task_picker', '_refresh_script_choices', '_refresh_workflow_choices',
                     '_task_session', '_change_task', '_select_task', 'open_script_path', 'open_script_reference'):
            setattr(window, name, getattr(MainWindow, name).__get__(window))

    def test_real_shared_picker_and_page_switch_keep_sessions_and_file_menus(self):
        window = self.window
        original = window.context.script_session, window.context.workflow_session
        window._refresh_task_picker()
        self.assertEqual(window.task_choices, [('script', self.first), ('script', self.second)])
        self.assertEqual(window.task_combo.addItems.call_args.args[0],
                         [r'daily · scripts\one', r'daily · scripts\two'])
        window.select_page('workflows')
        self.assertEqual(window.task_kind, 'workflow')
        window.task_file_button.setMenu.assert_called_with(window.workflows_page.file_menu)
        window.script_chapter_combo.setVisible.assert_called_with(False)
        window.select_page('scripts')
        window.task_file_button.setMenu.assert_called_with(window.scripts_page.file_menu)
        window.script_chapter_combo.setVisible.assert_called_with(True)
        self.assertEqual((window.context.script_session, window.context.workflow_session), original)

    def test_real_cancelled_script_open_keeps_document_and_no_action_selection(self):
        window = self.window
        original = window.context.script_session
        window.scripts_page.open_path.return_value = False
        window.scripts_page.banner.isHidden.return_value = True
        window.open_script_reference(str(self.second), 'action-fixture')
        window.scripts_page.select_action_id.assert_not_called()
        self.assertIs(window.context.script_session, original)

    def test_all_thirteen_management_routes_remain_reachable_without_executing(self):
        from macroflow.ui.qt.app import MANAGEMENT_ITEMS
        window = self.window
        window.pages.update(accounts=object(), modules=object(), plugins=object(), settings=object(), delay=object())
        window.management_panels = {key: Mock() for key in ('rooms', 'delay', 'recognition', 'repository')}
        window.management_tool_buttons = {key: Mock() for key in window.management_panels}
        window.management_header = Mock()
        window._management_tool = None
        window._management_scroll_positions = {}
        window.management_scroll = Mock()
        window.management_scroll.viewport.return_value.width.return_value = 700
        window.management_scroll.viewport.return_value.height.return_value = 300
        window.management_body = Mock()
        window.management_body_layout = Mock()
        window.management_body_layout.minimumSize.return_value.height.return_value = 100
        window._select_management_panel = MainWindow._select_management_panel.__get__(window)
        window.settings_page = Mock()
        window.settings_page.categories.navigation.count.return_value = 0
        window.recording_button = Mock()
        window.plugins_page = Mock()
        for key, _ in MANAGEMENT_ITEMS:
            window.open_management_tool(key)
        self.assertEqual(len(MANAGEMENT_ITEMS), 14)
        window.plugins_page.select_plugin.assert_called_once_with('adventure')
        window.scripts_page.run_all.assert_not_called()
        window.workflows_page._run_all.assert_not_called()


class ReviewRegressionTests(unittest.TestCase):
    def test_run_button_does_not_claim_the_distinct_workflow_hotkey_on_home_or_script(self):
        from contextlib import ExitStack
        from macroflow.ui.qt.context import AppContext
        for route, task_kind in [('scripts', 'script'), ('home', 'workflow')]:
            with self.subTest(route=route):
                fixture = ShellIntegrationTests()
                fixture.setUp()
                window = fixture.window
                window._current_route, window.task_kind = route, task_kind
                window.toggle_pause, window._confirm_stop = Mock(), Mock()
                with ExitStack() as patches:
                    controls = {name: patches.enter_context(patch('macroflow.ui.qt.app.' + name))
                                for name in ('QFrame', 'QHBoxLayout', 'QVBoxLayout', 'QLabel', 'LivePulseDot',
                                             'DockNoticeLabel', 'QProgressBar', 'migrated_button', 'tabler_icon')}
                    controls['migrated_button'].side_effect = lambda *args, **kwargs: Mock()
                    MainWindow._build_dock(window)
                    controls['migrated_button'].assert_any_call('运行', primary=True)
                    window.task_run_button.clicked.connect.assert_called_once_with(window.run_current)
                window.run_current()
                if route == 'home':
                    fixture.home.run_task.assert_called_once_with()
                    window.scripts_page.run_all.assert_not_called()
                else:
                    window.scripts_page.run_all.assert_called_once_with()
                    fixture.home.run_task.assert_not_called()
                context = SimpleNamespace(_save_current_workflow_for_run=Mock(),
                                          start_workflow=Mock(return_value=True), settings={})
                AppContext._hotkey_run_workflow(context)
                context._save_current_workflow_for_run.assert_called_once_with()
                context.start_workflow.assert_called_once_with(test_mode=False, include_global_modules=True,
                                                               include_script_globals=True)

    def test_native_empty_valid_and_python_presets_use_real_workflow_availability(self):
        from pathlib import Path
        from macroflow.services.session import WorkflowSession
        from macroflow.ui.qt.models import WorkflowSectionProxy, WorkflowTableModel
        from macroflow.ui.qt.pages.workflows import WorkflowsPage
        for kind, expected in [('empty', False), ('native', True), ('python', True), ('global-only', False)]:
            with self.subTest(kind=kind):
                session = WorkflowSession.new(kind)
                if kind == 'native':
                    session.add_step({'kind': 'script', 'script': 'task.py', 'repeats': 1})
                elif kind == 'python':
                    session.path = Path('workflow_source.py')
                elif kind == 'global-only':
                    session.add_step({'kind': 'global_module', 'module_key': 'guard'})
                model = WorkflowTableModel(session)
                proxy = WorkflowSectionProxy(False)
                proxy.setSourceModel(model)
                editor = SimpleNamespace(session=session, model=model, steps_proxy=proxy,
                    context=SimpleNamespace(playback=SimpleNamespace(running=False),
                                            recording=SimpleNamespace(running=False), python_workflow_building=False, script_save_committing=False, script_save_running=False),
                    _run_state=WorkflowRunState(), _cleanup_blocked=False, _run_timer=Mock(),
                    can_run=False, can_pause=False, can_stop=False, run_paused=False, embedded=True,
                    file_menu=Mock(), settings_button=Mock(), steps_toolbar=Mock(), globals_toolbar=Mock(),
                    _sync_global_selection=Mock(), view=Mock(), _sync_queue_controls=Mock(),
                    runAvailabilityChanged=Mock(), _run_all=Mock())
                editor.steps_toolbar.count.return_value = editor.globals_toolbar.count.return_value = 0
                editor._can_edit = WorkflowsPage._can_edit.__get__(editor)
                WorkflowsPage._sync_run_controls(editor)
                self.assertEqual(editor.can_run, expected)
                page = workbench()
                page._preset_session = page.context.workflow_session = session
                page.owner.workflows_page = editor
                self.assertEqual(TaskWorkbench.can_run.fget(page), expected)
                TaskWorkbench.update_availability(page, True)
                page.save_button.setEnabled.assert_called_with(expected)
                if not expected:
                    self.assertIn('没有可执行', page.configuration_hint.setText.call_args.args[0])
                    with patch('macroflow.ui.qt.task_workbench.QInputDialog.getText') as prompt:
                        # Direct callbacks must obey the same contract as disabled controls.
                        page.can_run = TaskWorkbench.can_run.fget(page)
                        self.assertFalse(TaskWorkbench.run_task(page))
                        TaskWorkbench.save_preset(page)
                    prompt.assert_not_called()
                    editor._run_all.assert_not_called()


class SecondReviewRegressionTests(unittest.TestCase):
    def test_composed_task_preserves_real_workflow_save_before_start(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from macroflow.services.session import WorkflowSession
        from macroflow.ui.qt.pages.workflows import WorkflowsPage
        with TemporaryDirectory() as folder:
            source = Path(folder) / 'task.py'
            source.write_text('def run(ctx): pass', encoding='utf-8')
            page = workbench()
            page.can_run, page._prepared_session = True, None
            page.first_combo.currentData.return_value = str(source)
            page.repeats_spin.value.return_value, page.timeout_spin.value.return_value = 1, 0
            calls = []
            def new_workflow(name):
                page.context.workflow_session = WorkflowSession.new(name)
                return page.context.workflow_session
            def save_workflow():
                calls.append('save')
                page.context.workflow_session.mark_saved()
                return Path(folder) / 'task.json'
            page.context.new_workflow = new_workflow
            page.context.save_workflow = Mock(side_effect=save_workflow)
            page.context.start_workflow = Mock(side_effect=lambda **options: calls.append('start') or True)
            page.context.settings = {}
            editor = SimpleNamespace(context=page.context, session=None, _can_edit=lambda: True,
                confirm_discard=Mock(return_value=True), banner=Mock(), _update_header=Mock(), _run_options={})
            editor._bind_session = lambda session, warn=False: setattr(editor, 'session', session)
            for name in ('_prepare_run', '_save', '_run_all'):
                setattr(editor, name, getattr(WorkflowsPage, name).__get__(editor))
            page.owner.workflows_page = editor
            page.owner._show_task = Mock()
            page.prepare_workflow = TaskWorkbench.prepare_workflow.__get__(page)
            self.assertTrue(TaskWorkbench.run_task(page))
            self.assertEqual(calls, ['save', 'start'])
            page.context.save_workflow.assert_called_once_with()
            page.context.start_workflow.assert_called_once_with(start_index=0)
            TaskWorkbench.update_availability(page, True)
            page.configuration_hint.setText.assert_called_with('配置已就绪。')

    def test_shell_to_real_workbench_detail_only_uses_idle_fallback_for_idle(self):
        cases = [('recording', '录制中', ''), ('completed', '已完成', ''),
                 ('idle', '就绪', '尚未启动任务'), ('failed', '执行失败', '<真实错误> 原文')]
        for phase, label, detail in cases:
            with self.subTest(phase=phase):
                fixture = ShellIntegrationTests()
                fixture.setUp()
                window, page = fixture.window, workbench()
                page.can_run = False
                window.pages['home'] = page
                window.task_workbench = page
                window.task_kind = window._execution_kind = 'script'
                if phase == 'recording':
                    window.context.recording.running = True
                elif phase in ('completed', 'failed'):
                    window._script_execution.apply({'kind': 'started', 'text': '真实任务'})
                    window._script_execution.apply({'kind': 'finished', 'ok': phase == 'completed',
                                                    'detail': '' if phase == 'completed' else detail})
                MainWindow._update_controls(window)
                page.execution_phase.setText.assert_called_with(label)
                page.execution_detail.setText.assert_called_with(detail)


if __name__ == '__main__':
    unittest.main()
