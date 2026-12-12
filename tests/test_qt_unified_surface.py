"""Exercise the shared script shell without creating Qt widgets."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.services.library import LibraryItem, SCRIPT_TYPE_LABELS
from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.widgets.studio_panels import ScriptExecution
from macroflow.ui.qt.workflow_run_state import WorkflowRunState


def session(kind, path=None, name='未命名'):
    field = 'workflow' if kind == 'workflow' else 'script'
    return SimpleNamespace(path=path, **{field: SimpleNamespace(name=name, settings={}, actions=[])})


class UnifiedSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.first = Path('scripts/one/daily.py')
        self.second = Path('scripts/two/daily.py')
        self.workflow_path = Path('workflows/daily.json')
        context = SimpleNamespace(
            settings={},
            library=[LibraryItem('script', self.first, 'daily', 'level'),
                     LibraryItem('script', self.second, 'daily', 'level'),
                     LibraryItem('workflow', self.workflow_path, 'daily')],
            script_session=session('script', self.first), workflow_session=session('workflow'),
            playback=SimpleNamespace(running=False, paused=False), recording=SimpleNamespace(running=False),
        )
        scripts = Mock()
        workflows = Mock(can_run=True, can_stop=False, can_pause=False, run_paused=False,
                         run_state=WorkflowRunState())
        workflows._can_edit.return_value = True
        window = SimpleNamespace(context=context, task_kind='script', task_editors={'script': scripts,
                                 'workflow': workflows}, scripts_page=scripts, workflows_page=workflows,
                                 task_combo=Mock(), task_file_button=Mock(), task_run_button=Mock(),
                                 task_pause_button=Mock(), task_stop_button=Mock(), refresh_tasks_button=Mock(),
                                 script_type_combo=Mock(),
                                 script_globals_check=Mock(), pages={}, stack=Mock(), nav_buttons={
                                     'scripts': Mock(), 'workflows': Mock(), 'modules': Mock()},
                                 banner=Mock(), phase_label=Mock(), setWindowTitle=Mock(),
                                 _update_navigation_density=Mock(), width=lambda: 820,
                                 _last_status='就绪', _execution_kind='', _script_execution=ScriptExecution(),
                                 dock_status=Mock(), dock_stop_button=Mock())
        categories = ['', *SCRIPT_TYPE_LABELS]
        window.script_type_combo.findData.side_effect = categories.index
        window.script_type_combo.currentData.return_value = ''
        window.script_type_combo.setCurrentIndex.side_effect = (
            lambda index: setattr(window.script_type_combo.currentData, 'return_value', categories[index]))
        workspace = object()
        window.pages.update(scripts=workspace, workflows=workspace, modules=object())
        window.stack.currentWidget.return_value = workspace
        window.stack.setCurrentWidget.side_effect = lambda page: setattr(window.stack.currentWidget, 'return_value', page)
        for name in ('_refresh_task_picker', '_refresh_script_choices', '_refresh_workflow_choices',
                     '_script_filter_changed', '_show_task', '_task_session', 'select_page', 'current_key',
                     '_select_task', '_change_task', '_can_change_task', '_update_controls',
                     'run_current', 'open_script_path', 'open_script_reference'):
            setattr(window, name, getattr(MainWindow, name).__get__(window))
        self.window = window
        self.context = context
        self.scripts = scripts
        self.workflows = workflows

    def test_category_filter_tracks_a_saved_move_but_respects_an_explicit_filter(self):
        window = self.window
        window._refresh_task_picker()
        self.context.script_session.path = moved = Path('scripts/挑战/daily.json')
        self.context.library = [LibraryItem('script', moved, 'daily', 'challenge')]
        window._refresh_task_picker()
        self.assertEqual(window.script_type_combo.currentData(), 'challenge')
        self.assertEqual(window.task_choices, [('script', moved)])

        window.script_type_combo.currentData.return_value = ''
        window._script_filter_changed(0)
        self.context.script_session.path = renamed = moved.with_name('new.json')
        self.context.library = [LibraryItem('script', renamed, 'new', 'challenge')]
        window._refresh_task_picker()
        self.assertEqual(window.script_type_combo.currentData(), '')
        self.assertEqual(window.task_choices, [('script', renamed)])

    def test_picker_lists_same_named_files_as_distinct_choices_and_keeps_open_draft(self):
        window = self.window
        window._refresh_task_picker()
        self.assertEqual(window.task_choices, [
            ('script', self.first), ('script', self.second)])
        self.assertEqual(window.task_combo.addItems.call_args.args[0], [
            f'daily · {self.first.parent}', f'daily · {self.second.parent}'])
        window.task_combo.setCurrentIndex.assert_called_once_with(0)
        window.task_combo.setToolTip.assert_called_once_with(str(self.first))

    def test_external_open_script_survives_library_refresh(self):
        external = Path('external/python_entry.py')
        self.context.script_session = session('script', external)
        self.window._refresh_task_picker()
        self.assertIn(('script', external), self.window.task_choices)
        self.window.task_combo.setCurrentIndex.assert_called_once_with(2)

    def test_renamed_document_can_match_another_file_in_the_same_folder(self):
        first = Path('scripts/first.json')
        second = Path('scripts/second.json')
        self.context.library = [LibraryItem('script', first, 'first', 'level'),
                                LibraryItem('script', second, 'second', 'level')]
        self.context.script_session = session('script', first, name='second')

        self.window._refresh_task_picker()

        self.assertEqual(self.window.task_choices, [('script', first), ('script', second)])
        self.assertEqual(self.window.task_combo.addItems.call_args.args[0], [
            f'second · {first.parent} · {first.name}', f'second · {second.parent} · {second.name}',
        ])
        self.window.task_combo.setCurrentIndex.assert_called_once_with(0)

    def test_workflow_tab_shows_its_own_picker_and_file_menu_without_replacing_sessions(self):
        window = self.window
        previous = self.context.script_session, self.context.workflow_session
        window.select_page('workflows')
        self.assertEqual(window.current_key(), 'workflows')
        self.assertEqual(window.task_choices, [('workflow', self.workflow_path), ('workflow', None)])
        window.nav_buttons['workflows'].setSelected.assert_called_once_with(True)
        self.scripts.setVisible.assert_called_with(False)
        self.workflows.setVisible.assert_called_with(True)
        window.task_file_button.setMenu.assert_called_with(self.workflows.file_menu)
        window.script_globals_check.setVisible.assert_called_with(False)
        window.script_type_combo.setVisible.assert_called_with(False)
        window.task_combo.setCurrentIndex.assert_called_with(1)
        window.select_page('scripts')
        self.assertEqual(window.current_key(), 'scripts')
        window.script_globals_check.setVisible.assert_called_with(True)
        window.script_type_combo.setVisible.assert_called_with(True)
        self.assertEqual((self.context.script_session, self.context.workflow_session), previous)

    def test_python_workflow_picker_labels_source_without_opening_it(self):
        source = self.workflow_path.with_suffix('.py')
        self.context.library.append(LibraryItem('workflow', source, 'daily'))
        self.window._refresh_workflow_choices()

        self.assertIn(('workflow', source), self.window.task_choices)
        self.assertIn('daily · Python 工作流', self.window.task_combo.addItems.call_args.args[0])
        self.workflows.open_path.assert_not_called()

    def test_filter_only_repopulates_and_open_follows_document_type(self):
        self.context.library = [
            LibraryItem('script', self.first, 'daily', 'event'),
            LibraryItem('script', self.second, 'daily', 'mainline'),
        ]
        window = self.window
        window._refresh_task_picker()
        self.assertEqual(window.script_type_combo.currentData(), 'event')
        window.script_type_combo.currentData.return_value = 'mainline'
        window._script_filter_changed(1)
        self.assertEqual(window.task_choices, [('script', self.second)])
        window.task_combo.setCurrentIndex.assert_called_with(-1)
        self.scripts.open_path.assert_not_called()
        self.assertEqual(self.context.script_session.path, self.first)

        self.context.script_session = session('script', self.second)
        window._refresh_task_picker()
        self.assertEqual(window.script_type_combo.currentData(), 'mainline')
        window.task_combo.setCurrentIndex.assert_called_with(0)

    def test_cancelled_switch_keeps_filtered_placeholder_and_open_document(self):
        self.context.library = [
            LibraryItem('script', self.first, 'daily', 'event'),
            LibraryItem('script', self.second, 'daily', 'mainline'),
        ]
        window = self.window
        window._refresh_task_picker()
        window.script_type_combo.currentData.return_value = 'mainline'
        window._script_filter_changed(1)
        window.task_combo.setCurrentIndex.reset_mock()
        self.scripts.open_path.return_value = False
        self.scripts.banner.isHidden.return_value = True

        window._select_task(0)

        self.scripts.open_path.assert_called_once_with(self.second)
        self.assertEqual(self.context.script_session.path, self.first)
        self.assertEqual(window.script_type_combo.currentData(), 'mainline')
        window.task_combo.setCurrentIndex.assert_called_once_with(-1)

    def test_hidden_script_open_error_is_visible_in_shared_banner(self):
        window = self.window
        window.select_page('workflows')
        self.scripts.open_path.return_value = False
        self.scripts.banner.isHidden.return_value = False
        self.scripts.banner.text.return_value = '打开失败'
        self.assertFalse(window.open_script_path(str(self.second)))
        window.banner.show_message.assert_called_once_with('打开失败', 'error')
        self.assertEqual(window.current_key(), 'workflows')

    def test_reselecting_open_draft_does_not_replace_either_document(self):
        window = self.window
        window.select_page('workflows')
        window._select_task(1)
        self.assertEqual(window.current_key(), 'workflows')
        self.workflows.open_path.assert_not_called()
        self.scripts.open_path.assert_not_called()

    def test_unrelated_session_refresh_does_not_switch_active_pane(self):
        self.context.workflow_session = session('workflow', self.workflow_path)
        self.window._refresh_task_picker()
        self.assertEqual(self.window.task_kind, 'script')
        self.workflows.setVisible.assert_not_called()

    def test_recovery_blocks_file_selection_even_without_a_running_worker(self):
        window = self.window
        window._refresh_task_picker()
        self.workflows._can_edit.return_value = False
        self.workflows.can_stop = True
        window._select_task(1)
        self.workflows.open_path.assert_not_called()
        window.task_combo.setCurrentIndex.assert_called_with(0)
        window.task_combo.setEnabled.assert_called_with(False)
        window.task_file_button.setEnabled.assert_called_with(False)
        window.task_stop_button.setEnabled.assert_called_with(True)
        self.assertFalse(window.open_script_path(str(self.second)))
        self.scripts.open_path.assert_not_called()

    def test_shared_run_uses_current_editor_callbacks_even_on_another_navigation_page(self):
        window = self.window
        window.select_page('modules')
        window.run_current()
        self.scripts.run_all.assert_called_once_with()
        self.workflows._run_all.assert_not_called()
        window.select_page('workflows')
        window.select_page('modules')
        window.run_current()
        self.workflows._run_all.assert_called_once_with()

    def test_failed_reference_does_not_select_action_from_another_document(self):
        self.scripts.open_path.return_value = False
        self.window.open_script_reference(str(self.second), 'action-id')
        self.scripts.select_action_id.assert_not_called()

    def test_opening_script_reference_from_workflow_selects_script_tab_and_action(self):
        window = self.window
        window.select_page('workflows')
        self.scripts.open_path.return_value = True
        self.window.open_script_reference(str(self.second), 'action-id')
        self.scripts.open_path.assert_called_once_with(str(self.second))
        self.scripts.select_action_id.assert_called_once_with('action-id')
        self.assertEqual(window.current_key(), 'scripts')


class MonitorRemovalTests(unittest.TestCase):
    def test_monitor_entry_points_and_panel_are_removed(self):
        from macroflow.ui.qt.widgets import studio_panels

        for name in ('_open_run_monitor', '_show_monitor_logs'):
            self.assertFalse(hasattr(MainWindow, name))
        self.assertFalse(hasattr(studio_panels, 'RunMonitor'))

    def test_command_palette_keeps_task_and_log_commands_without_monitor(self):
        window = SimpleNamespace(task_run_button=Mock(), task_pause_button=Mock(),
                                 width=lambda: 820, mapToGlobal=lambda point: point)
        dialog = Mock()
        dialog.width.return_value = 400
        with patch('macroflow.ui.qt.app.CommandPalette', return_value=dialog) as palette:
            MainWindow._open_command_palette(window)
        commands = {command.key for command in palette.call_args.args[0]}
        self.assertNotIn('monitor', commands)
        self.assertTrue({'logs', 'error', 'run', 'pause'}.issubset(commands))
        dialog.open.assert_called_once_with()

    def test_script_execution_still_tracks_status_without_monitor(self):
        state = ScriptExecution()
        state.apply({'kind': 'started', 'text': '脚本'})
        state.apply({'kind': 'action_started', 'index': 3, 'total': 12})
        self.assertIn('第 4 / 12 个动作', state.detail)
        state.apply({'kind': 'paused', 'paused': True})
        self.assertEqual(state.phase, 'paused')
        state.apply({'kind': 'paused', 'paused': False})
        state.apply({'kind': 'action_started', 'index': 0, 'total': 2, 'depth': 1})
        self.assertIn('子脚本', state.detail)
        state.apply({'kind': 'finished', 'ok': False, 'detail': '失败详情'})
        self.assertEqual((state.phase, state.detail), ('failed', '失败详情'))


if __name__ == '__main__':
    unittest.main()
