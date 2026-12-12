"""Verify Studio dialog decisions and notification feedback without showing the app."""

import os
import subprocess
import sys
import textwrap
import unittest


_WRAP_PROBE = '''
from PySide6.QtCore import Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QApplication, QLabel, QTextEdit, QWidget


def place(widget):
    QApplication.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
    if widget.layout() is not None:
        widget.layout().setGeometry(widget.rect())
    for child in widget.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
        if not child.isHidden():
            place(child)


def verify_wrapped(parent, text):
    editor = next(child for child in parent.findChildren(QTextEdit) if child.toPlainText() == text)
    width = editor.viewport().width()
    document = editor.document()
    assert width > 0
    # Hidden QTextEdit defers document layout until paint. Lay it out at its real viewport width.
    document.setTextWidth(width)
    height = document.size().height()
    widths = []
    block = document.begin()
    while block.isValid():
        layout = block.layout()
        widths.extend(layout.lineAt(index).naturalTextWidth() for index in range(layout.lineCount()))
        block = block.next()
    widest = max(widths)
    assert widest <= width + 1, (widest, width)
    assert height > editor.fontMetrics().height()
    editor.selectAll()
    editor.copy()
    assert QApplication.clipboard().text() == text
    return editor, height
'''


class StudioDialogFeedbackTests(unittest.TestCase):
    def run_qt(self, code):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
        result = subprocess.run(
            [sys.executable, "-c", _WRAP_PROBE + textwrap.dedent(code)], env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_workflow_delete_requires_explicit_confirmation_and_rechecks_run_state(self):
        self.run_qt('''
            from unittest.mock import Mock, patch

            from PySide6.QtCore import QEvent, Qt
            from PySide6.QtGui import QKeyEvent
            from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox, QPushButton

            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            session = WorkflowSession.new("示例")
            for kind, name in [("script", "A"), ("global_module", "G"), ("script", "B")]:
                session.add_step({"kind": kind, "script": name, "config": {"name": name}})
            session.mark_saved()
            context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), log_lines=[],
                           workflow_session=session, python_workflow_building=False,
                           playback=Mock(running=False, paused=False), recording=Mock(running=False))
            page = WorkflowsPage(context, embedded=True)
            selected = [0, 2]
            page._select_rows(selected)
            original = session.snapshot()

            def attempt(mode):
                def interact(dialog):
                    assert dialog.windowTitle() == "删除步骤"
                    texts = [label.text() for label in dialog.findChildren(QLabel)] + [
                        editor.toPlainText() for editor in dialog.findChildren(QTextEdit)
                    ]
                    assert "删除选中的 2 行？" in texts
                    buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
                    assert set(buttons) == {"删除", "取消"}
                    assert buttons["取消"].isDefault()
                    assert buttons["删除"].objectName() == "Danger"
                    if mode == "close":
                        dialog.close()
                    elif mode == "run":
                        context.recording.running = True
                        buttons["删除"].click()
                    elif mode == "delete":
                        buttons["删除"].click()
                    else:
                        QApplication.sendEvent(dialog, QKeyEvent(QEvent.KeyPress, mode, Qt.NoModifier))
                    return dialog.result()

                with patch.object(QDialog, "exec", interact), patch.object(
                        QMessageBox, "question", side_effect=AssertionError("generic confirmation used")):
                    page._delete()

            for dismissed in (Qt.Key_Return, Qt.Key_Escape, "close", "run"):
                attempt(dismissed)
                assert session.snapshot() == original, dismissed
                assert not session.dirty
            context.recording.running = False
            attempt("delete")
            assert [step["script"] for step in session.steps] == ["G"]
            assert session.undo()
            assert session.snapshot() == original
        ''')

    def test_notice_shows_semantic_label_and_keeps_plain_copyable_message(self):
        self.run_qt('''
            from PySide6.QtCore import Qt, QTimer
            from PySide6.QtTest import QTest
            from PySide6.QtWidgets import QVBoxLayout

            from macroflow.ui.qt.theme import PALETTE, apply_theme
            from macroflow.ui.qt.widgets.common import NoticeBanner

            app = QApplication([])
            apply_theme(app)
            parent = QWidget()
            column = QVBoxLayout(parent)
            banner = NoticeBanner()
            column.addWidget(banner)
            parent.resize(600, 312)
            assert banner.isHidden()
            message = "保存失败。检查目录 <reports> 的权限。" * 8
            for tone, label, line in (
                ("error", "错误", PALETTE.danger), ("success", "已完成", PALETTE.success),
                ("warning", "警告", PALETTE.warning), ("info", "提示", PALETTE.accent),
            ):
                banner.show_message(message, tone, 1000)
                assert not banner.isHidden()
                assert banner.text() == message
                assert label in [child.text() for child in banner.findChildren(QLabel)]
                assert f"border-left:3px solid {line}" in banner.styleSheet()
                place(parent)
                place(parent)
                verify_wrapped(banner, message)
                assert banner.findChild(QTimer).isActive()
            path = chr(92).join(("C:", "archive" * 65, "工作流.json"))
            for scale in (90, 100, 105, 110):
                apply_theme(app, scale)
                banner.show_message(path, "error", 1000)
                place(parent)
                place(parent)
                detail, height = verify_wrapped(banner, path)
                assert parent.minimumSizeHint().width() <= 600
                assert height <= detail.height(), (height, detail.height())
                assert banner.text() == path
            QTest.qWait(1150)
            assert banner.isHidden()
        ''')

    def test_long_confirmation_wraps_and_lets_return_and_escape_cancel(self):
        self.run_qt('''
            from unittest.mock import patch
            from PySide6.QtCore import QTimer
            from PySide6.QtTest import QTest
            from PySide6.QtWidgets import QDialog, QPushButton
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.dialog import confirm_delete

            app = QApplication([])
            parent = QWidget()
            execute = QDialog.exec
            text = "确定删除模块「" + "连续路径" + chr(92).join(("C:", "archive" * 65, "报告.json")) + "」？"
            for scale in (90, 100, 105, 110):
                apply_theme(app, scale)
                for key in (Qt.Key_Return, Qt.Key_Escape):
                    def dismiss(dialog):
                        errors = []
                        dialog.setAttribute(Qt.WA_DontShowOnScreen)
                        def check():
                            try:
                                message, height = verify_wrapped(dialog, text)
                                assert height > message.viewport().height()
                                assert message.verticalScrollBar().maximum() > 0
                                assert message.focusPolicy() == Qt.ClickFocus
                                cancel = next(button for button in dialog.findChildren(QPushButton)
                                              if button.text() == "取消")
                                assert cancel.isDefault()
                                assert dialog.rect().contains(cancel.geometry())
                                dismissed = []
                                dialog.rejected.connect(lambda: dismissed.append(True))
                                QTest.keyClick(message, key)
                                assert dismissed == [True], key
                            except Exception as error:
                                errors.append(error)
                                dialog.reject()

                        QTimer.singleShot(0, check)
                        result = execute(dialog)
                        if errors:
                            raise errors[0]
                        return result

                    with patch.object(QDialog, "exec", dismiss):
                        assert not confirm_delete(parent, "删除模块", text)
        ''')

    def test_explicit_short_dialog_height_keeps_footer_outside_scrolling_form(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QScrollArea, QVBoxLayout
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.dialog import fit_dialog

            app = QApplication([])
            for scale in (90, 100, 105, 110):
                apply_theme(app, scale)
                dialog = QDialog()
                dialog.setWindowTitle("工作流设置")
                layout = QVBoxLayout(dialog)
                form = QFormLayout()
                fields = [QLineEdit() for _ in range(10)]
                for index, field in enumerate(fields):
                    form.addRow(f"设置项 {index + 1}", field)
                layout.addLayout(form)
                buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
                layout.addWidget(buttons)
                fit_dialog(dialog, width=408, height=230)
                scroll = dialog.findChild(QScrollArea, "DialogBody")
                assert scroll is not None, scale
                assert all(scroll.isAncestorOf(field) for field in fields)
                assert not scroll.isAncestorOf(buttons)
                layout.setGeometry(dialog.rect())
                assert scroll.geometry().bottom() < buttons.geometry().top()
                assert dialog.rect().contains(buttons.geometry())
                assert dialog.height() == 230
        ''')
