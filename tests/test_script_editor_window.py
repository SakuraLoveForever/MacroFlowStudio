"""Source window behavior with real sessions and fake widgets; no GUI startup."""
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QMessageBox

from macroflow.services.session import ScriptSession
from macroflow.services.session import WorkflowSession
from macroflow.services.library import LibraryItem
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.core import storage
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.script_editor_window import ScriptEditorWindow
from macroflow.ui.qt.script_picker import script_choices
from macroflow.ui.qt.pages.workflows import WorkflowsPage


def synchronous_request(context):
    """Existing filesystem contracts isolate the immediate request completion."""
    context.reject_script_reference_commit = lambda: False
    context.reject_pending_script_save = lambda: False
    def request(path=None, *, document=None, completed, failed, receiver=None):
        try:
            saved = context.save_script(path, document=document)
        except Exception as exc:
            failed(exc)
            return False
        completed(saved)
        return True
    return request


class ScriptEditorWindowTests(unittest.TestCase):
    def setUp(self):
        parent = Path('.tmp/script-editor-window-20261126')
        parent.mkdir(parents=True, exist_ok=True)
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=parent))).resolve()
        self.path = self.folder / 'route.py'
        self.path.write_text('ROOM_PASSWORD = "132"\n\ndef main(ctx):\n    pass\n', encoding='utf8')
        self.session = ScriptSession.load(self.path)

    def test_open_reuses_active_session_and_never_launches_another_process(self):
        workflow = object()
        window = Mock(session=self.session)
        window.isMinimized.return_value = False
        context = SimpleNamespace(script_session=self.session, workflow_session=workflow,
                                  _script_editor_windows=[], _append_log=Mock())
        context._find_script_editor = lambda reference: AppContext._find_script_editor(context, reference)

        def create(session, parent):
            self.assertIs(session, self.session)
            context._script_editor_windows.append(window)
            return window

        context.script_editor_window = Mock(side_effect=create)
        with patch('subprocess.Popen', side_effect=AssertionError('must stay in process')):
            AppContext.open_script_in_new_window(context, self.path)
            AppContext.open_script_in_new_window(context, self.path)
        context.script_editor_window.assert_called_once_with(self.session, None)
        self.assertEqual(window.show.call_count, 2)
        self.assertIs(context.workflow_session, workflow)
        self.assertIs(context.script_session, self.session)

    def test_single_script_open_adopts_the_existing_editor_session(self):
        window = SimpleNamespace(session=self.session)
        context = SimpleNamespace(_script_editor_windows=[window], _discard_pending_recording=Mock(),
                                  _set_loaded_script_category=Mock(), settings={},
                                  save_settings=Mock(), scriptChanged=Mock())
        with patch('macroflow.ui.qt.context.ScriptSession.load', side_effect=AssertionError('duplicate buffer')):
            self.assertIs(AppContext.open_script(context, self.path), self.session)
        self.assertIs(context.script_session.source_buffer, window.session.source_buffer)

    def test_detached_editor_saves_its_buffer_without_replacing_workflow_or_script(self):
        active, workflow = object(), object()
        context = SimpleNamespace(script_session=active, workflow_session=workflow,
                                  refresh_library=Mock(), scriptChanged=Mock(), recording=SimpleNamespace(running=False),
                                  settings={'last_script_path': 'main.py', 'editor_draft': {'main': True}},
                                  save_settings=Mock(), library=[LibraryItem('script', self.path, 'route')])
        context.save_script = AppContext.save_script.__get__(context)
        context.request_save_script = synchronous_request(context)
        context._library_refresh = LibraryRefresh(Mock())
        context.libraryRefreshChanged = Mock()
        self.session.source_buffer.text = self.session.source_buffer.text.replace('132', '999')
        editor = SimpleNamespace(context=context, session=self.session, refresh=Mock(), banner=Mock())
        with patch('macroflow.ui.qt.script_editor_window.storage.archive_overwritten_script'):
            self.assertTrue(ScriptEditorWindow.save(editor))
        self.assertIn('999', self.path.read_text(encoding='utf8'))
        self.assertFalse(self.session.dirty)
        self.assertIs(context.script_session, active)
        self.assertIs(context.workflow_session, workflow)
        self.assertEqual(context.settings, {'last_script_path': 'main.py', 'editor_draft': {'main': True}})
        context.refresh_library.assert_not_called()

    def test_detached_json_conversion_remaps_workflow_and_reopens_the_same_editor(self):
        source = self.folder / '中文 路线.json'
        target = source.with_suffix('.py')
        workflow_path = self.folder / 'workflow.json'
        with patch.multiple(storage, BASE_DIR=self.folder, SCRIPTS_DIR=self.folder / 'scripts',
                            WORKFLOWS_DIR=self.folder / 'workflows', IMAGES_DIR=self.folder / 'images',
                            TEMPLATE_REGIONS_PATH=self.folder / 'modules.json',
                            OVERWRITTEN_BACKUPS_DIR=self.folder / 'backups'):
            session = ScriptSession.new('中文 路线')
            session.add_action({'type': 'delay', 'ms': 10})
            session.save(source)
            workflow = WorkflowSession.new('工作流')
            workflow.add_step({'kind': 'script', 'script': str(source)})
            workflow.save(workflow_path)
            active = ScriptSession.new('主脚本')
            context = SimpleNamespace(script_session=active, workflow_session=workflow,
                                      recording=SimpleNamespace(running=False), settings={},
                                      library=[LibraryItem('script', source, source.stem),
                                               LibraryItem('workflow', workflow_path, '工作流')],
                                      module_objects={}, hotkey_bindings=[], modulesChanged=Mock(),
                                      workflowChanged=Mock(), scriptChanged=Mock(),
                                      save_settings=Mock(), refresh_library=Mock(), _append_log=Mock())
            for name in ('save_script', '_finish_script_move', '_remap_moved_script', '_find_script_editor'):
                setattr(context, name, getattr(AppContext, name).__get__(context))
            context.request_save_script = synchronous_request(context)
            context._library_refresh = LibraryRefresh(Mock())
            context._library_needs_scan = False
            context._library_workflow_updates = {}
            context.libraryRefreshChanged = Mock()
            editor = Mock(session=session, context=context)
            editor.isMinimized.return_value = False
            context._script_editor_windows = [editor]
            context.script_editor_window = Mock(side_effect=AssertionError('must reuse the existing editor'))
            buffer = session.source_buffer
            self.assertIn('wait(10,', buffer.text)
            buffer.text = buffer.text.replace('wait(10,', 'wait(42,')
            with patch('macroflow.ui.qt.script_editor_window.QFileDialog.getSaveFileName',
                       return_value=(str(target), '')):
                self.assertTrue(ScriptEditorWindow.save(editor))
            reference = workflow.steps[0]['script']
            self.assertEqual(storage.resolve_path(reference), target)
            self.assertEqual(storage.load_workflow(workflow_path).steps[0]['script'], reference)
            self.assertEqual(storage.load_script(storage.resolve_path(reference)).actions[0]['ms'], 42)
            self.assertIs(context.workflow_session, workflow)
            self.assertIs(context.script_session, active)
            # Further saves of this detached action plan stay at the referenced path.
            context.library = [LibraryItem('script', target, target.stem)]
            context.refresh_library.reset_mock()
            buffer.text = buffer.text.replace('wait(42,', 'wait(43,')
            self.assertTrue(ScriptEditorWindow.save(editor))
            self.assertEqual(session.path, target)
            self.assertEqual(storage.load_script(target).actions[0]['ms'], 43)
            context.refresh_library.assert_not_called()
            AppContext.open_script_in_new_window(context, reference)
            editor.show.assert_called_once()
            self.assertIs(context._find_script_editor(reference), editor)
            self.assertIs(editor.session, session)
            self.assertIs(editor.session.source_buffer, buffer)

    def test_cancel_save_and_discard_have_distinct_close_results(self):
        self.session.source_buffer.text += '\n# draft\n'
        buffer = self.session.source_buffer
        editor = SimpleNamespace(session=self.session, save=Mock(return_value=False), refresh=Mock(),
                                 context=SimpleNamespace(scriptChanged=Mock(), reject_script_reference_commit=lambda:False, reject_pending_script_save=lambda:False), banner=Mock())
        with patch('macroflow.ui.qt.script_editor_window.QMessageBox.question', return_value=QMessageBox.Cancel):
            self.assertFalse(ScriptEditorWindow.confirm_close(editor))
        self.assertIs(self.session.source_buffer, buffer)
        with patch('macroflow.ui.qt.script_editor_window.QMessageBox.question', return_value=QMessageBox.Save):
            self.assertFalse(ScriptEditorWindow.confirm_close(editor))
        editor.save.assert_called_once()
        with patch('macroflow.ui.qt.script_editor_window.QMessageBox.question', return_value=QMessageBox.Discard):
            self.assertTrue(ScriptEditorWindow.confirm_close(editor))
        self.assertNotIn('# draft', self.session.source_buffer.text)
        self.assertFalse(self.session.dirty)

    def test_main_close_stops_at_cancelled_editor(self):
        first, cancel, later = Mock(), Mock(), Mock()
        first.close.return_value = True
        cancel.close.return_value = False
        self.assertFalse(AppContext.close_script_editors(SimpleNamespace(
            _script_editor_windows=[first, cancel, later])))
        later.close.assert_not_called()

    def test_lua_archive_is_never_a_runnable_script_choice(self):
        lua = SimpleNamespace(kind='script', path=self.path.with_suffix('.lua'), name='原件', category='mainline')
        python = SimpleNamespace(kind='script', path=self.path, name='工业1', category='mainline')
        self.assertEqual(script_choices([lua, python], 'mainline'), [(self.path, '工业1')])

    def test_context_menu_groups_open_commands_for_the_clicked_reference(self):
        view = Mock()
        view.indexAt.return_value.isValid.return_value = True
        view.selectionModel.return_value.isSelected.return_value = True
        proxy = Mock()
        proxy.mapToSource.return_value.row.return_value = 1
        context = SimpleNamespace(open_script_in_new_window=Mock(), edit_script_properties=Mock())
        owner = object()
        page = SimpleNamespace(
            session=SimpleNamespace(is_python_source=False, workflow=SimpleNamespace(steps=[
                {'kind': 'script', 'script': 'wrong.py'}, {'kind': 'script', 'script': str(self.path)}])),
            view=view, steps_proxy=proxy, context=context, banner=Mock(), window=lambda: owner,
            _can_edit=lambda: True, _selected_rows=lambda: [0, 1], _run_from=Mock(),
            _run_segment=Mock(), _move_to_row=Mock(), _run_single_step=Mock(),
        )
        page.session.steps = page.session.workflow.steps
        with patch('macroflow.ui.qt.pages.workflows.QMenu') as menu, \
                patch('macroflow.ui.qt.pages.workflows.open_file_in_notepad') as notepad:
            groups = {label: Mock() for label in ('打开', '运行', '编辑')}
            menu.return_value.addMenu.side_effect = groups.__getitem__
            WorkflowsPage._step_context_menu(page, object())
            self.assertEqual([call.args[0] for call in menu.return_value.addMenu.call_args_list],
                             ['打开', '运行', '编辑'])
            menu.return_value.addAction.assert_not_called()
            opened = dict(call.args for call in groups['打开'].addAction.call_args_list)
            self.assertEqual(list(opened), ['记事本', '新窗口'])
            opened['记事本']()
            opened['新窗口']()
            edited = dict(call.args for call in groups['编辑'].addAction.call_args_list)
            edited['脚本属性']()
        self.assertEqual(notepad.call_args.args, (self.path, page.banner))
        context.open_script_in_new_window.assert_called_once_with(str(self.path), owner)
        context.edit_script_properties.assert_called_once_with(str(self.path), owner)
        view.setCurrentIndex.assert_not_called()

    def test_action_insertion_reconciles_the_same_source_buffer(self):
        session = ScriptSession.new('动作')
        session.add_action({'type': 'delay', 'ms': 10})
        buffer = session.source_buffer
        editor = SimpleNamespace(session=session, python_editor=Mock(),
                                 context=SimpleNamespace(scriptChanged=Mock()))
        ScriptEditorWindow._actions_changed(editor, [*session.actions, {'type': 'delay', 'ms': 42}])
        self.assertIs(session.source_buffer, buffer)
        self.assertEqual([span.action['ms'] for span in session.source_actions()], [10, 42])
        editor.python_editor.refresh_source.assert_called_once()

    def test_invalid_source_save_keeps_the_original_file(self):
        before = self.path.read_bytes()
        self.session.source_buffer.text = 'def broken(:\n'
        context = SimpleNamespace(script_session=None, recording=SimpleNamespace(running=False),
                                  settings={}, library=[], save_settings=Mock(), refresh_library=Mock())
        context.save_script = AppContext.save_script.__get__(context)
        context.request_save_script = synchronous_request(context)
        context._library_refresh = LibraryRefresh(Mock())
        context.libraryRefreshChanged = Mock()
        editor = SimpleNamespace(context=context, session=self.session, refresh=Mock(), banner=Mock())
        with patch('macroflow.ui.qt.script_editor_window.storage.archive_overwritten_script'):
            self.assertFalse(ScriptEditorWindow.save(editor))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.session.dirty)

    def test_window_size_stretch_zoom_and_close_guard_are_wired(self):
        root = Path('src/macroflow/ui/qt')
        window = (root / 'script_editor_window.py').read_text(encoding='utf8')
        editor = (root / 'python_source_editor.py').read_text(encoding='utf8')
        app = (root / 'app.py').read_text(encoding='utf8')
        ast.parse(window)
        self.assertIn('self.resize(1100, 740)', window)
        self.assertIn('self.setMinimumSize(720, 480)', window)
        self.assertIn('Qt.WindowMinMaxButtonsHint', window)
        self.assertIn('layout.addWidget(self.python_editor, 1)', window)
        self.assertIn('self.zoomIn(event.angleDelta().y() // 120)', editor)
        self.assertIn('self.body_layout.addWidget(self.code, 1)', editor)
        self.assertLess(app.index('if not self.context.close_script_editors():'), app.index('        self._shutdown()\n'))


if __name__ == '__main__':
    unittest.main()
