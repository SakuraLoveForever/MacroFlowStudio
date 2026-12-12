"""Page commands tested with fake controls; no Qt windows are constructed."""
import unittest
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.ui.qt.pages.workflows import WorkflowsPage
from macroflow.ui.qt.pages.modules import ModulesPage, ModuleReferencesDialog
from macroflow.ui.qt.pages.modules import ScriptPickDialog
from macroflow.ui.qt.pages.scripts import ScriptsPage
from macroflow.ui.qt.workflow_run_state import WorkflowRunState
from macroflow.services.session import WorkflowSession


class PageInteractionsTests(unittest.TestCase):
    def test_open_script_browse_offers_python_and_json_and_honors_cancel(self):
        from macroflow.ui.qt.script_picker import OpenScriptDialog

        dialog = SimpleNamespace(selected_path=None)
        accepted = Mock()
        with patch('macroflow.ui.qt.script_picker.QFileDialog.getOpenFileName',
                   side_effect=[('', ''), ('example.py', '')]) as select, patch(
                   'macroflow.ui.qt.script_picker.super', create=True, return_value=accepted):
            OpenScriptDialog._browse(dialog)
            accepted.accept.assert_not_called()
            OpenScriptDialog._browse(dialog)
        self.assertIn('*.py', select.call_args.args[3])
        self.assertIn('*.json', select.call_args.args[3])
        self.assertEqual(dialog.selected_path, 'example.py')
        accepted.accept.assert_called_once_with()

    def test_workflow_double_click_leaves_enablement_to_the_checkbox(self):
        context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                  recording=SimpleNamespace(running=False),
                                  python_workflow_building=False, script_save_running=False)
        page = SimpleNamespace(_toggle_steps=Mock(), _edit=Mock(), _run_state=WorkflowRunState(),
                               _cleanup_blocked=False, context=context,
                               session=WorkflowSession.new())
        page._can_edit = lambda: WorkflowsPage._can_edit(page)
        checkbox = Mock(column=lambda: 5)
        name = Mock(column=lambda: 2)
        WorkflowsPage._step_double_clicked(page, checkbox)
        page._toggle_steps.assert_not_called()
        page._edit.assert_not_called()
        WorkflowsPage._step_double_clicked(page, name)
        page._edit.assert_called_once_with()

        page.session.path = Path('workflow.py')
        WorkflowsPage._step_double_clicked(page, checkbox)
        WorkflowsPage._step_double_clicked(page, name)
        page._toggle_steps.assert_not_called()
        page._edit.assert_called_once_with()
        page.session.path = None

        context.script_save_running = True
        WorkflowsPage._step_double_clicked(page, name)
        page._edit.assert_called_once_with()
        context.script_save_running = False

        context.recording.running = True
        WorkflowsPage._step_double_clicked(page, name)
        context.recording.running = False
        page._run_state.phase = 'running'
        WorkflowsPage._step_double_clicked(page, checkbox)
        WorkflowsPage._step_double_clicked(page, name)
        page._toggle_steps.assert_not_called()
        page._edit.assert_called_once_with()

    def test_module_status_double_click_toggles_instead_of_editing(self):
        view = Mock()
        page = SimpleNamespace(_toggle=Mock(), _edit=Mock(), _view_for=Mock(return_value=view))
        ModulesPage._row_double_clicked(page, Mock(column=lambda: 5))
        page._toggle.assert_called_once_with(view)
        page._edit.assert_not_called()
        ModulesPage._row_double_clicked(page, Mock(column=lambda: 0), view)
        page._edit.assert_called_once_with(view)

    def test_module_reference_displays_script_name_without_path_tooltip(self):
        table = Mock()
        dialog = SimpleNamespace(references=[{'path': 'C:/private/scripts/file.json', 'index': 0,
                                              'action': {'type': 'comment', 'text': 'x'}}],
                                 table=table, layout=Mock())
        with patch('macroflow.ui.qt.pages.modules.storage.load_script',
                   return_value=SimpleNamespace(name='巡回任务')):
            ModuleReferencesDialog._fill(dialog)
        script_item = table.setItem.call_args_list[0].args[2]
        self.assertEqual(script_item.text(), '巡回任务')
        self.assertEqual(script_item.toolTip(), '')

    def test_module_batch_picker_displays_loaded_name_and_keeps_internal_path(self):
        path = Path('C:/private/scripts/file.json')
        dialog = SimpleNamespace(_paths=[path], _usage={path: 2}, _checked={path},
                                 _categories={}, _title='移除', list=Mock(), count_label=Mock(),
                                 category_combo=Mock(currentData=Mock(return_value='all')))
        with patch('macroflow.ui.qt.pages.modules.storage.load_script',
                   return_value=SimpleNamespace(name='巡回任务')):
            ScriptPickDialog._fill(dialog)
        item = dialog.list.addItem.call_args.args[0]
        self.assertEqual(item.text(), '巡回任务（2 行）')
        self.assertEqual(item.toolTip(), '')
        from PySide6.QtCore import Qt
        self.assertEqual(item.data(Qt.UserRole), str(path))

    def test_script_path_label_and_global_drag_control_are_removed(self):
        self.assertNotIn('path_label', inspect.getsource(ScriptsPage))
        source = inspect.getsource(WorkflowsPage._build_globals)
        self.assertNotIn('ReorderTableView()', source)
        from macroflow.ui.qt.pages import workflows
        from macroflow.ui.qt.widgets.table import SelectionTableView

        self.assertIs(workflows.SelectionTableView, SelectionTableView)
        table = Mock(spec_set=SelectionTableView)
        page = SimpleNamespace(_style_editor_table=Mock(), _global_action=Mock(),
                               _step_double_clicked=Mock(), _toggle_global_selection=Mock(),
                               _edit=Mock(), _toggle_steps=Mock(), _delete=Mock())
        with (patch.object(workflows, 'QWidget') as widget,
              patch.object(workflows, 'QVBoxLayout'), patch.object(workflows, 'FlowLayout'),
              patch.object(workflows, '_workflow_button'),
              patch.object(workflows, 'SelectionTableView', return_value=table) as constructor):
            result = WorkflowsPage._build_globals(page)
        self.assertIs(result, widget.return_value)
        constructor.assert_called_once_with()
        self.assertIs(page.global_view, table)
        table.setDragEnabled.assert_called_once_with(False)
        table.setAcceptDrops.assert_called_once_with(False)
        table.doubleClicked.connect.assert_called_once()
