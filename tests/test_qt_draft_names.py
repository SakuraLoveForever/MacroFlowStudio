"""Exercise document naming through the existing menus without showing windows."""
import os
import subprocess
import sys
import textwrap
import unittest


class DraftNameTests(unittest.TestCase):
    def test_edit_save_and_save_as_name_actions(self):
        code = textwrap.dedent('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from types import SimpleNamespace
            from unittest.mock import Mock, patch

            from PySide6.QtCore import QObject, Signal
            from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QSystemTrayIcon, QWidget

            from macroflow.core import storage
            from macroflow.services.library import LibraryItem
            from macroflow.services.session import ScriptSession, WorkflowSession
            from macroflow.ui.qt.app import MainWindow
            from macroflow.ui.qt.context import AppContext

            class Signals(QObject):
                script_changed = Signal()
                workflow_changed = Signal()
                library_changed = Signal()

            def trigger(window, title):
                next(action for action in window.task_file_button.menu().actions()
                     if action.text() == title).trigger()

            app = QApplication([])
            signals = Signals()
            with TemporaryDirectory() as folder:
                root = Path(folder)
                context = Mock(settings={'event_scripts_dir': str(root / 'scripts')}, library=[],
                               module_objects={}, script_session=None, workflow_session=WorkflowSession.new(),
                               log_lines=[], bound_title='未绑定', scriptChanged=signals.script_changed,
                               workflowChanged=signals.workflow_changed, libraryChanged=signals.library_changed,
                               playback=SimpleNamespace(running=False, paused=False),
                               recording=SimpleNamespace(running=False), hotkey_bindings=[])
                for method in ('new_script', 'new_workflow', 'save_script', 'save_workflow',
                               '_remap_moved_script', '_finish_script_move'):
                    setattr(context, method, getattr(AppContext, method).__get__(context))

                def refresh_library():
                    context.library = [LibraryItem(kind, s.path, s.path.stem) for kind, s in (
                        ('script', context.script_session), ('workflow', context.workflow_session),
                    ) if s is not None and s.path is not None]
                    context.libraryChanged.emit()

                context.refresh_library = refresh_library
                with (patch.object(QSystemTrayIcon, 'isSystemTrayAvailable', return_value=False),
                      patch('macroflow.ui.qt.app.PluginsPage', return_value=QWidget()),
                      patch('macroflow.ui.qt.app.SettingsPage', return_value=QWidget()),
                      patch('macroflow.ui.qt.app.LogsPage', return_value=QWidget()),
                      patch('macroflow.ui.qt.pages.scripts.NewScriptDialog', return_value=SimpleNamespace(
                          exec=lambda: QDialog.Accepted, script_type='event')),
                      patch.object(storage, 'WORKFLOWS_DIR', root / 'workflows'),
                      patch.object(storage, 'TEMPLATE_REGIONS_PATH', root / 'template_regions.json'),
                      patch.object(storage, 'ensure_dirs')):
                    window = MainWindow(context)
                    for tab, suffix, edit, session_type, new, save_as in (
                        ('scripts', '脚本', window.scripts_page, ScriptSession, '新建脚本', '另存为'),
                        ('workflows', '工作流', window.workflows_page, WorkflowSession, '新建工作流', '另存为'),
                    ):
                        window.select_page(tab)
                        trigger(window, new)
                        edit.name_edit.setText(f'{suffix}草稿名')
                        edit.name_edit.editingFinished.emit()
                        assert f'{suffix}草稿名' in window.task_combo.currentText(), window.task_combo.currentText()
                        assert window.task_choices[window.task_combo.currentIndex()][1] is None
                        undo, redo = (edit.undo, edit.redo) if tab == 'scripts' else (edit._undo, edit._redo)
                        undo()
                        assert f'未命名{suffix}' in window.task_combo.currentText()
                        redo()
                        assert f'{suffix}草稿名' in window.task_combo.currentText()

                        # A menu save can run before the field loses focus.
                        edit.name_edit.setText(f'{suffix}保存名')
                        trigger(window, '保存')
                        session = context.script_session if tab == 'scripts' else context.workflow_session
                        saved = session.path
                        assert saved is not None and saved.stem == f'{suffix}保存名', saved
                        document = session_type.load(saved).snapshot()
                        assert document['name'] == f'{suffix}保存名', document
                        if tab == 'scripts':
                            assert document['settings']['category'] == 'event', document

                        edit.name_edit.setText(f'{suffix}重命名')
                        edit.name_edit.editingFinished.emit()
                        assert f'{suffix}重命名' in window.task_combo.currentText(), window.task_combo.currentText()
                        assert window.task_choices[window.task_combo.currentIndex()][1] == saved
                        trigger(window, '保存')
                        renamed = session.path
                        assert renamed.stem == f'{suffix}重命名' and not saved.exists(), renamed

                        edit.name_edit.setText(f'{suffix}副本名')
                        target = renamed.with_name(f'{suffix}副本.json')
                        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
                            trigger(window, save_as)
                        assert renamed.is_file(), renamed
                        assert session_type.load(target).snapshot()['name'] == f'{suffix}副本名'
                        assert f'{suffix}副本名' in window.task_combo.currentText(), window.task_combo.currentText()
                        assert window.task_choices[window.task_combo.currentIndex()][1] == target
                    assert not window.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], env=env,
                                encoding='utf-8', capture_output=True, timeout=40)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
