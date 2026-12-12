"""Python workflow file actions without displaying widgets or starting playback."""
import ast
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import QApplication

from macroflow import workflow_code
from macroflow.core.models import Workflow
from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.pages import workflows


class PythonWorkflowPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance()
        if cls.app is not None and not isinstance(cls.app, QApplication):
            raise unittest.SkipTest("requires a QtWidgets application")
        if cls.app is None:
            cls.app = QApplication([__file__, '-platform', 'offscreen'])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), workflow_session=WorkflowSession.new(),
                            python_workflow_building=False)
        self.context.new_workflow.side_effect = WorkflowSession.new
        self.context.open_workflow.side_effect = WorkflowSession.load
        self.context.playback.running = self.context.recording.running = False
        self.context.start_workflow.return_value = True
        self.page = workflows.WorkflowsPage(self.context, embedded=True)
        self.addCleanup(self.page.deleteLater)

    def action(self, label):
        return next(action for action in self.page.file_menu.actions() if action.text() == label)

    def test_new_creates_and_selects_an_editable_empty_workflow(self):
        target = self.folder / "新任务"
        def open_workflow(path):
            session = WorkflowSession.load(path)
            self.context.workflow_session = session
            self.page._sync_from_context()
            return session

        self.context.open_workflow.side_effect = open_workflow
        with patch.object(workflows.QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            self.page.file_menu.actions()[0].trigger()

        source = target.with_suffix(".json")
        self.assertEqual(self.page.session.path, source)
        self.assertFalse(self.page.session.is_python_source)
        self.assertEqual(json.loads(source.read_text(encoding="utf-8"))["steps"], [])
        self.assertEqual(self.page.steps_proxy.rowCount(), 0)
        self.assertEqual(self.page.globals_proxy.rowCount(), 0)
        self.assertTrue(self.page.settings_button.isEnabled())
        self.assertTrue(self.action("保存").isEnabled())

    def test_new_refuses_to_overwrite_after_adding_the_extension(self):
        source = self.folder / "existing.json"
        original = b'{"name": "Keep my workflow", "steps": []}\n'
        source.write_bytes(original)
        previous = self.page.session
        with patch.object(workflows.QFileDialog, "getSaveFileName", return_value=(str(source.with_suffix("")), "")):
            self.assertFalse(self.page._new())

        self.assertIs(self.page.session, previous)
        self.assertEqual(source.read_bytes(), original)

    def test_open_source_is_lazy_and_can_run_with_no_visual_steps(self):
        source = self.folder / "existing.PY"
        original = b"raise RuntimeError('only when explicitly run')\n\ndef build_workflow():\n    pass\n"
        source.write_bytes(original)
        self.assertTrue(self.page.open_path(source))
        self.assertIn("运行", self.page.source_hint.text())
        self.assertFalse(self.page.sections.isHidden())
        self.assertFalse(self.page.settings_button.isHidden())
        self.assertFalse(self.page.settings_button.isEnabled())
        self.assertFalse(self.action("保存").isEnabled())
        self.assertFalse(self.page._save())
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(self.page.steps_proxy.rowCount(), 0)
        self.assertTrue(self.page.can_run)
        self.assertTrue(self.page._run_all())
        self.context.start_workflow.assert_called_once()

        self.context.python_workflow_building = True
        self.page._sync_run_controls()
        self.assertFalse(self.page.can_run)
        self.assertTrue(self.page.can_stop)
        self.assertFalse(self.page._can_edit())

        self.context.python_workflow_building = False
        self.page._sync_run_controls()
        self.assertTrue(self.page.can_run)
        self.assertFalse(self.page.can_stop)

        self.context.workflow_session = self.page.session
        self.page.session.workflow = Workflow.from_dict({
            "name": "已生成",
            "steps": [{"kind": "global_module"}, {"script": "first.py"}, {"script": "second.py"}],
        })
        self.page._sync_from_context()
        self.assertEqual(self.page.section_pivot.tabText(0), "步骤 (2)")
        self.assertEqual(self.page.section_pivot.tabText(1), "全局模块 (1)")
        self.assertEqual(self.page._displayed_source()[0].name, "已生成")
        self.assertNotIn("运行后", self.page.source_hint.text())
        self.page._run_state.source_index = 2
        self.page._follow_running_row()
        self.assertTrue(self.page.view.selectionModel().isRowSelected(1))

    def test_static_python_source_restores_both_sections_without_executing(self):
        script = self.folder / "stage.py"
        script.touch()
        source = self.folder / "workflow.py"
        source.write_text(
            "from macroflow.workflow_code import script as task, watch_process, workflow\n"
            "def build_workflow():\n"
            "    return workflow(task('stage.py', repeats=3), watch_process('background.exe'), name='预演')\n",
            encoding="utf-8",
        )
        with patch.object(workflow_code, "_build", side_effect=AssertionError("source evaluated")):
            self.assertTrue(self.page.open_path(source))
        self.assertEqual(self.page.session.steps, [])
        self.context.start_workflow.assert_not_called()
        self.assertEqual(self.page.section_pivot.tabText(0), "步骤 (1)")
        self.assertEqual(self.page.section_pivot.tabText(1), "全局模块 (1)")
        self.assertEqual(self.page.steps_proxy.index(0, 2).data(), "stage")
        self.assertEqual(self.page.steps_proxy.index(0, 3).data(), "3 次")
        self.assertEqual(self.page._displayed_source()[0].name, "预演")
        self.assertIn("只读", self.page.source_hint.text())
        self.assertFalse(self.page.settings_button.isEnabled())
        self.assertFalse(self.page.steps_proxy.index(0, self.page.model.ENABLED_COLUMN).flags()
                         & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertFalse(self.page.steps_toolbar.itemAt(0).widget().isEnabled())
        with patch.object(self.page, "_edit") as edit:
            self.page._step_double_clicked(self.page.steps_proxy.index(0, 2))
            edit.assert_not_called()

    def test_missing_python_references_keep_both_sections_and_source_access(self):
        source = self.folder / "workflow.py"
        source.write_text(
            "from macroflow.workflow_code import global_module, script, workflow\n"
            "def build_workflow():\n"
            "    return workflow(script('missing.py'), global_module('缺失的模块'))\n",
            encoding="utf-8",
        )
        self.assertTrue(self.page.open_path(source))
        self.assertEqual(self.page.steps_proxy.index(0, 2).data(), "missing")
        self.assertEqual(self.page.globals_proxy.index(0, 2).data(), "缺失的模块")
        self.assertIn("缺失", self.page.source_hint.text())
        self.assertTrue(self.action("用记事本编辑").isEnabled())

    def test_library_refresh_updates_python_preview_only_when_idle(self):
        source = self.folder / "workflow.py"
        builder = ("from macroflow.workflow_code import plugin, workflow\n"
                   "def build_workflow():\n"
                   "    return workflow(plugin('example', repeats={}))\n")
        source.write_text(builder.format(2), encoding="utf-8")
        self.assertTrue(self.page.open_path(source))
        self.assertEqual(self.page.steps_proxy.index(0, 3).data(), "2 次")
        source.write_text(builder.format(4), encoding="utf-8")
        refresh = self.context.libraryChanged.connect.call_args_list[-1].args[0]
        self.context.playback.running = True
        refresh()
        self.assertEqual(self.page.steps_proxy.index(0, 3).data(), "2 次")
        self.context.playback.running = False
        refresh()
        self.assertEqual(self.page.session.steps, [])
        self.assertEqual(self.page.steps_proxy.index(0, 3).data(), "4 次")

    def test_malformed_python_literals_keep_the_source_accessible(self):
        statements = (
            "workflow(action('delay', step_options=[1]))",
            "workflow(plugin('example'), version=1e999)",
            "workflow(script(['not-a-path']))",
            "workflow(plugin('example'), start_resolution=['not-a-style'])",
            "workflow(plugin('example'), end_resolution={'name': ['not-a-name']})",
        )
        builder = ("from macroflow.workflow_code import action, plugin, script, workflow\n"
                   "def build_workflow():\n"
                   "    return {}\n")
        original = self.folder / "original.py"
        original.write_text(builder.format("workflow(plugin('example'))"), encoding="utf-8")
        refresh = self.context.libraryChanged.connect.call_args_list[-1].args[0]
        for index, statement in enumerate(statements):
            with self.subTest(statement=statement):
                source = self.folder / f"bad_{index}.py"
                source.write_text(builder.format(statement), encoding="utf-8")
                with patch.object(workflow_code, "_build", side_effect=AssertionError("source evaluated")):
                    self.assertTrue(self.page.open_path(source))
                    self.assertFalse(self.page.sections.isHidden())
                    self.assertEqual(self.page.steps_proxy.rowCount(), 0)
                    self.assertEqual(self.page.globals_proxy.rowCount(), 0)
                    self.assertIn("检查", self.page.source_hint.text())
                    self.assertTrue(self.action("用记事本编辑").isEnabled())
                    self.assertEqual(self.page.session.path, source)

                    original.write_text(builder.format("workflow(plugin('example'))"), encoding="utf-8")
                    self.assertTrue(self.page.open_path(original))
                    self.assertEqual(self.page.steps_proxy.rowCount(), 1)
                    original.write_bytes(source.read_bytes())
                    refresh()
                    self.assertEqual(self.page.steps_proxy.rowCount(), 0)
                    self.assertIn("检查", self.page.source_hint.text())

    def test_inline_action_with_invalid_delay_preserves_source_preview_row(self):
        expressions = (
            "workflow(action('delay', delay_ms=1e999))",
            "{'steps': [{'action': {'type': 'delay', 'delay_ms': 1e999}}]}",
        )
        for number, expression in enumerate(expressions):
            with self.subTest(expression=expression):
                source = self.folder / f"delay_{number}.py"
                source.write_text("from macroflow.workflow_code import action, workflow\n"
                                  f"def build_workflow():\n    return {expression}\n", encoding="utf-8")
                self.assertTrue(self.page.open_path(source))
                self.assertEqual(self.page.steps_proxy.rowCount(), 1)
                name = self.page.model.index(0, 2)
                self.assertIn("配置有误", self.page.model.data(name, Qt.DisplayRole))
                self.assertIsNone(self.page.model.data(name, Qt.ToolTipRole))
                self.assertTrue(self.action("用记事本编辑").isEnabled())

    def test_dynamic_rows_with_invalid_counts_keep_the_table_readable(self):
        source = self.folder / "dynamic.py"
        source.write_text("def build_workflow():\n    pass\n", encoding="utf-8")
        self.assertTrue(self.page.open_path(source))
        self.context.workflow_session = self.page.session
        self.page.session.workflow = Workflow.from_dict({
            "steps": [{"kind": "plugin", "plugin": "example", "repeats": float("inf"),
                       "repeat_interval_ms": {"invalid": 100}}],
        })
        self.page._sync_from_context()
        self.assertEqual(self.page.steps_proxy.rowCount(), 1)
        self.assertEqual(self.page.steps_proxy.index(0, 2).data(), "example")
        for column in (3, 4):
            self.assertEqual(self.page.model.data(self.page.model.index(0, column)), "配置有误")

    def test_open_dialog_supports_both_formats_and_restores_json_authoring(self):
        source = self.folder / "source.py"
        source.write_text("def build_workflow():\n    pass\n", encoding="utf-8")
        self.assertTrue(self.page.open_path(source))
        with patch.object(QProcess, "startDetached", return_value=(True, 123)) as start:
            self.action("用记事本编辑").trigger()
        self.assertEqual(start.call_args.args[1], [str(source)])
        self.assertIn("下次运行", self.context.report_notice.call_args.args[0])

        document = self.folder / "visual.json"
        document.write_text('{"steps": []}', encoding="utf-8")
        with patch.object(workflows.QFileDialog, "getOpenFileName", return_value=(str(document), "")) as pick:
            self.assertTrue(self.page._open_dialog())
        self.assertIn("*.py", pick.call_args.args[3])
        self.assertIn("*.json", pick.call_args.args[3])
        self.assertEqual(self.page.session.path, document)
        self.assertTrue(self.page.source_hint.isHidden())
        self.assertFalse(self.page.sections.isHidden())
        self.assertFalse(self.page.settings_button.isHidden())
        self.assertTrue(self.page.settings_button.isEnabled())
        self.assertTrue(self.action("保存").isEnabled())
        self.assertFalse(self.page.can_run)

    def test_source_save_as_copies_the_current_file_bytes(self):
        original = self.folder / "original.py"
        original.write_text("def build_workflow():\n    pass\n", encoding="utf-8")
        self.assertTrue(self.page.open_path(original))
        current = b"# edited externally\r\ndef build_workflow():\r\n    pass\r\n"
        original.write_bytes(current)
        duplicate = self.folder / "copy.py"
        with patch.object(workflows.QFileDialog, "getSaveFileName", return_value=(str(duplicate), "")):
            self.page._save_as()

        self.assertEqual(self.page.session.path, duplicate)
        self.assertEqual(duplicate.read_bytes(), current)
        self.assertEqual(original.read_bytes(), current)

    def test_legacy_save_as_can_convert_and_copy_a_python_workflow_with_references(self):
        script = self.folder / 'step.py'
        script.write_text('def main(ctx): pass\n', encoding='utf-8')
        document = self.folder / 'visual.json'
        document.write_text(json.dumps({'steps': [{'script': str(script), 'step_id': 'stable-step'}]}),
                            encoding='utf-8')
        original = document.read_bytes()
        self.assertTrue(self.page.open_path(document))
        source = self.folder / 'converted.py'
        with patch.object(workflows.QFileDialog, 'getSaveFileName', return_value=(str(source), '')):
            self.page._save_as()
        self.assertTrue(source.is_file())
        self.assertEqual(self.page.session.path, source)
        self.assertEqual(document.read_bytes(), original)

        target = self.folder / 'subfolder' / 'copy.py'
        target.parent.mkdir()
        with patch.object(workflows.QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
            self.page._save_as()
        self.assertEqual(self.page.session.path, target)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertTrue(workflow_code.workflow_metadata_path(target).is_file())
        with patch.object(workflow_code, 'prepare_python_source'):
            result = workflow_code._build(target)
        self.assertIsInstance(result, Workflow)
        self.assertEqual(result.steps[0]['script'], str(script))
        self.assertEqual(result.steps[0]['step_id'], 'stable-step')
