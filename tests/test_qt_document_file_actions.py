"""File menu callbacks with no windows or external processes started."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication, QPushButton

from macroflow.core import storage
from macroflow.services.session import ScriptSession, WorkflowSession
from macroflow.ui.qt import document_files
from macroflow.ui.qt.pages import scripts, workflows


class DocumentFileActionTests(unittest.TestCase):
    def test_workflow_folder_uses_the_current_file_or_default_location(self):
        session = WorkflowSession.new()
        page = SimpleNamespace(session=session, banner=Mock())
        with patch("os.startfile") as startfile:
            workflows.WorkflowsPage.open_folder(page)
            startfile.assert_called_once_with(str(storage.WORKFLOWS_DIR))
            startfile.reset_mock()

            session.path = Path("D:/工作流 测试/任务.json")
            workflows.WorkflowsPage.open_folder(page)
            startfile.assert_called_once_with(str(Path("D:/工作流 测试")))

    def test_workflow_folder_reports_shell_launch_failure(self):
        page = SimpleNamespace(session=None, banner=Mock())
        with patch("os.startfile", side_effect=OSError("access denied")):
            workflows.WorkflowsPage.open_folder(page)
        message, tone, _duration = page.banner.show_message.call_args.args
        self.assertIn("access denied", message)
        self.assertEqual(tone, "error")

    def assert_notepad_opens_original_file(self, open_in_notepad, page, session, filename, reopen_hint):
        with (TemporaryDirectory(prefix="文档 测试 ") as folder,
              patch.object(QProcess, "startDetached", return_value=(True, 123)) as start,
              patch.object(document_files, 'os', SimpleNamespace(
                  environ={**document_files.os.environ, 'SystemRoot': 'D:/Windows'}))):
            session.path = Path(folder) / filename
            session.path.touch()
            open_in_notepad(page)
            start.assert_called_once_with(
                str(Path("D:/Windows/System32/notepad.exe")), [str(session.path)],
            )
            message, tone, _duration = page.banner.show_message.call_args.args
            self.assertIn(reopen_hint, message)
            self.assertEqual(tone, "info")

    def test_notepad_opens_the_original_saved_script_as_text(self):
        session = ScriptSession.new()
        page = SimpleNamespace(_session=lambda: session, banner=Mock())
        for filename, hint in (("脚本 文件.json", "重新打开"), ("脚本 文件.py", "下次运行会读取最新内容"),
                               ("脚本 文件.txt", "下次运行会读取最新内容")):
            with self.subTest(filename=filename):
                self.assert_notepad_opens_original_file(
                    scripts.ScriptsPage.open_in_notepad, page, session, filename, hint,
                )

    def test_notepad_opens_the_original_saved_workflow(self):
        session = WorkflowSession.new()
        page = SimpleNamespace(session=session, banner=Mock())
        self.assert_notepad_opens_original_file(
            workflows.WorkflowsPage.open_in_notepad, page, session, "工作流 文件.json", "文件 → 打开",
        )

    def test_notepad_requires_an_open_saved_document(self):
        for page_type, session in (
            (scripts.ScriptsPage, ScriptSession.new()),
            (workflows.WorkflowsPage, WorkflowSession.new()),
        ):
            with self.subTest(page=page_type.__name__):
                with TemporaryDirectory() as folder, patch.object(QProcess, "startDetached") as start:
                    page = SimpleNamespace(session=None, _session=lambda: page.session,
                                           banner=Mock(), save=Mock(return_value=False))
                    page_type.open_in_notepad(page)
                    self.assertIn("先打开", page.banner.show_message.call_args.args[0])
                    self.assertEqual(page.banner.show_message.call_args.args[1], "warning")
                    start.assert_not_called()

                    page.session = session
                    page.banner.reset_mock()
                    page_type.open_in_notepad(page)
                    if page_type is scripts.ScriptsPage:
                        page.save.assert_called_once_with()
                        page.banner.show_message.assert_not_called()
                    else:
                        self.assertIn("保存", page.banner.show_message.call_args.args[0])
                        self.assertEqual(page.banner.show_message.call_args.args[1], "warning")
                    start.assert_not_called()

                    session.path = Path(folder) / "saved.json"
                    session.path.touch()
                    session.checkpoint()
                    page.banner.reset_mock()
                    page_type.open_in_notepad(page)
                    self.assertIn("保存", page.banner.show_message.call_args.args[0])
                    self.assertEqual(page.banner.show_message.call_args.args[1], "warning")
                    start.assert_not_called()

    def test_script_notepad_starts_only_after_save_creates_the_original_path(self):
        session = ScriptSession.new('entry')
        with TemporaryDirectory() as folder:
            target = Path(folder) / 'entry.py'

            def save():
                session.save(target)
                return True

            page = SimpleNamespace(_session=lambda: session, banner=Mock(), save=Mock(side_effect=save))

            def open_saved(_executable, arguments):
                self.assertTrue(target.is_file())
                self.assertFalse(session.dirty)
                self.assertEqual(arguments, [str(target)])
                return True, 123

            with patch.object(QProcess, 'startDetached', side_effect=open_saved) as start:
                scripts.ScriptsPage.open_in_notepad(page)
            page.save.assert_called_once_with()
            start.assert_called_once()
            self.assertEqual(session.path, target)
            self.assertEqual(page.banner.show_message.call_args.args[1], 'info')

    def test_notepad_reports_file_and_launch_errors(self):
        for page_type, session, caption in (
            (scripts.ScriptsPage, ScriptSession.new(), "脚本"),
            (workflows.WorkflowsPage, WorkflowSession.new(), "工作流"),
        ):
            with self.subTest(page=page_type.__name__):
                page = SimpleNamespace(session=session, _session=lambda: session, banner=Mock())
                with (TemporaryDirectory() as folder,
                      patch.object(QProcess, "startDetached", return_value=(False, 0)) as start):
                    session.path = Path(folder) / "missing.json"
                    page_type.open_in_notepad(page)
                    start.assert_not_called()
                    message, tone, _duration = page.banner.show_message.call_args.args
                    self.assertIn(f"{caption}文件不存在", message)
                    self.assertEqual(tone, "error")

                    session.path.touch()
                    page.banner.reset_mock()
                    with patch.object(Path, "stat", side_effect=PermissionError("access denied")):
                        page_type.open_in_notepad(page)
                    start.assert_not_called()
                    message, tone, _duration = page.banner.show_message.call_args.args
                    self.assertIn("access denied", message)
                    self.assertEqual(tone, "error")

                    page.banner.reset_mock()
                    page_type.open_in_notepad(page)
                    start.assert_called_once()
                    message, tone, _duration = page.banner.show_message.call_args.args
                    self.assertIn("无法启动记事本", message)
                    self.assertEqual(tone, "error")

    def test_workflow_file_menu_places_notepad_after_open_folder(self):
        from macroflow.ui.qt.app import MainWindow

        app = QApplication.instance()
        if app is not None and not isinstance(app, QApplication):
            self.skipTest("requires a QtWidgets application, not a QtCore application")
        if app is None:
            app = QApplication([__file__, '-platform', 'offscreen'])
        context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), workflow_session=WorkflowSession.new())
        for embedded in (False, True):
            with self.subTest(embedded=embedded):
                page = workflows.WorkflowsPage(context, embedded=embedded)
                page.banner = Mock()
                if embedded:
                    parent = QPushButton()
                    shell = SimpleNamespace(
                        task_editors={"workflow": page}, task_combo=Mock(), task_file_button=parent,
                        script_globals_check=Mock(), script_type_combo=Mock(), _refresh_task_picker=Mock(),
                    )
                    with patch.object(page, "setVisible"):
                        MainWindow._show_task(shell, "workflow")
                    menu = parent.menu()
                else:
                    menu = next(button.menu() for button in page.findChildren(QPushButton)
                                if button.text() == "文件")
                actions = menu.actions()
                labels = [action.text() for action in actions]
                after_folder = labels.index("打开所在目录") + 1
                self.assertEqual(labels[after_folder:after_folder + 2], ["用记事本编辑", "保存"])
                with patch.object(QProcess, "startDetached") as start:
                    actions[after_folder].trigger()
                start.assert_not_called()
                self.assertIn("保存", page.banner.show_message.call_args.args[0])
