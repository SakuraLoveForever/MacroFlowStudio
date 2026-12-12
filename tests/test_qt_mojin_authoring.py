"""The internal Mojin workflow entry and saved script references remain readable."""
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


class MojinAuthoringTests(unittest.TestCase):
    def test_route_entry_follows_the_canonical_script_through_session_changes(self):
        from macroflow.ui.qt.mojin_entry import MOJIN_SCRIPT_PATH
        from macroflow.ui.qt.pages.scripts import ScriptsPage

        page = SimpleNamespace(
            context=SimpleNamespace(script_editor_window=Mock()), window=Mock(),
            _source_window=None, _connected_source_windows=set(),
            _source_actions_changed=Mock(), _select_source_action=Mock(),
            _source_document=ScriptsPage._source_document, current_file=Mock(),
            mojin_route_button=Mock(), action_editor_scroll=Mock(),
            course_editor=Mock(), course_label=Mock(), source_info=Mock(), source_file=Mock(),
            python_editor=Mock(), save_action=Mock(), record_action_menu=Mock(), banner=Mock(),
            source_open_button=Mock(), source_properties_button=Mock(), document_state=Mock(),
            document_header=None,
        )
        page._session = lambda: page.context.script_session
        page._refresh_document_summary = ScriptsPage._refresh_document_summary.__get__(page)
        page.context.script_editor_window.return_value.python_editor.code.action_ranges = []
        for path in (MOJIN_SCRIPT_PATH, 'scripts/活动/摸金战场.py', None, MOJIN_SCRIPT_PATH):
            with self.subTest(path=path):
                session = (SimpleNamespace(path=Path(path), script=SimpleNamespace(name='摸金战场'),
                                           dirty=True, uses_source_editor=True,
                                           is_python_logic_source=True, is_text_source=False, source_buffer=object())
                           if path is not None else None)
                page.context.script_session = session
                ScriptsPage._sync_document_controls(page, session)
                selected = path == MOJIN_SCRIPT_PATH
                page.mojin_route_button.setVisible.assert_called_with(selected)
                page.source_open_button.setEnabled.assert_called_with(session is not None)
                page.source_properties_button.setEnabled.assert_called_with(session is not None)
                self.assertIn('逻辑源码 · 未保存' if session else '未选择脚本',
                              page.document_state.setText.call_args.args[0])
                page.action_editor_scroll.setVisible.assert_called_with(False)

    def test_route_entry_sits_in_document_overview_and_uses_the_existing_editor(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QPoint
            from PySide6.QtWidgets import QApplication, QPushButton, QSizePolicy
            from macroflow.core import storage
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.mojin_entry import MOJIN_SCRIPT_PATH
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            session = ScriptSession.load(storage.BASE_DIR / MOJIN_SCRIPT_PATH)
            context = Mock(settings={}, module_objects={}, library=[], script_session=session)
            with patch.object(ScriptsPage, '_edit_mojin_route') as edit:
                page = ScriptsPage(context)
                page.resize(660, 480)
                page.ensurePolished()
                page.layout().setGeometry(page.rect())
                button = page.mojin_route_button
                assert button.text() == '摸金路线编辑' and not button.isHidden()
                assert button.objectName() == 'Primary'
                assert button in [page.source_actions.itemAt(i).widget()
                                  for i in range(page.source_actions.count())]
                assert button.parentWidget() is page.source_info.body
                assert not page.source_info.isHidden()
                assert page.current_file.isHidden()
                assert page.repeat_spin.parentWidget() is not page.source_info.body
                assert all(action.text() != '摸金路线编辑'
                           for menu_button in page.editor.findChildren(QPushButton) if menu_button.menu()
                           for action in menu_button.menu().actions())
                button.click()
                edit.assert_called_once()
                context.script_session = ScriptSession.new('别的脚本' * 12)
                page._show_session(context.script_session)
                page.layout().setGeometry(page.rect())
                assert button.isHidden()
                assert page.document_state.text().startswith('原生脚本')
                assert page.action_editor_scroll.isHidden()
                assert not page.isVisible()
        ''')
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code],
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                                capture_output=True, text=True, encoding='utf-8', timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_workflow_menu_and_existing_script_use_reloadable_references(self):
        code = textwrap.dedent("""
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from types import SimpleNamespace
            from unittest.mock import Mock

            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication, QPushButton

            from macroflow.core import storage
            from macroflow.services.session import ScriptSession, WorkflowSession
            from macroflow.ui.qt.mojin_entry import MOJIN_LABEL, MOJIN_SCRIPT_PATH
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.pages.workflows import WorkflowsPage

            app = QApplication([])
            script = ScriptSession.new("脚本")
            script.add_action({"type": "delay", "ms": 123})
            script.add_action({"type": "python_script", "path": MOJIN_SCRIPT_PATH})
            workflow = WorkflowSession.new("工作流")
            context = Mock(settings={}, library=[], autoroute_catalog=(), module_objects={}, script_session=script,
                           workflow_session=workflow, log_lines=[],
                           playback=SimpleNamespace(running=False, paused=False),
                           recording=SimpleNamespace(running=False))
            script_page = ScriptsPage(context)
            workflow_page = WorkflowsPage(context, embedded=True)
            assert script_page.action_editor_scroll.isHidden()
            assert script_page.source_open_button.isEnabled()

            from macroflow.core.models import ensure_workflow_step_ids
            from macroflow.ui.qt.workflow_editor import new_script_step

            # 摸金战场现在是普通脚本：直接按脚本步骤插入，不再走「添加插件」菜单。
            workflow.steps.append(new_script_step(MOJIN_SCRIPT_PATH))
            ensure_workflow_step_ids(workflow.steps)
            workflow_page.model.set_steps(workflow.steps)

            assert [action["type"] for action in script.actions] == ["delay", "python_script"]
            assert workflow.steps[0]["kind"] == "script"
            assert script_page.editor.model.index(1, 2).data(Qt.DisplayRole) == MOJIN_LABEL
            assert workflow_page.model.index(0, 2).data(Qt.DisplayRole) == MOJIN_LABEL

            with TemporaryDirectory() as document_dir:
                root = Path(document_dir)
                script_path = script.save(root / "script.json")
                workflow_path = workflow.save(root / "workflow.json")
                action = ScriptSession.load(script_path).actions[1]
                step = WorkflowSession.load(workflow_path).steps[0]
                assert action["path"] == step["script"] == MOJIN_SCRIPT_PATH
                assert action["action_id"] and step["step_id"]
                assert storage.load_script(storage.resolve_path(step["script"])).actions[0]["type"] == "python_script"
        """)
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                                text=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
