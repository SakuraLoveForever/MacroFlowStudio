"""Check themed numeric geometry in an offscreen process without opening windows."""
import os
import subprocess
import sys
import textwrap
import unittest


class NumericDialogReadabilityTests(unittest.TestCase):
    def run_background(self, code):
        result = subprocess.run([sys.executable, "-c", textwrap.dedent(code)],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_native_numeric_editors_keep_their_text_area(self):
        self.run_background('''
            from PySide6.QtCore import QSize
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QDialog, QWidget, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QVBoxLayout
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.numeric import numeric_field
            from macroflow.ui.qt.widgets.dialog import fit_dialog
            app = QApplication([])
            apply_theme(app)
            for kind in (QSpinBox, QDoubleSpinBox, QDateTimeEdit):
                for wrapper in ("plain", "numeric", "dialog", "numeric-dialog"):
                    dialog = QDialog()
                    layout = QVBoxLayout(dialog)
                    field = kind()
                    if kind in (QSpinBox, QDoubleSpinBox):
                        field.setRange(-999999, 999999)
                        field.setValue(1)
                    layout.addWidget(numeric_field(field) if wrapper.startswith("numeric") and kind != QDateTimeEdit else field)
                    if wrapper.endswith("dialog"):
                        fit_dialog(dialog, width=420, height=260)
                    dialog.ensurePolished()
                    dialog.resize(420, 260)
                    for widget in [dialog, *dialog.findChildren(QWidget)]:
                        if widget.layout():
                            widget.layout().setGeometry(widget.rect())
                        app.sendEvent(widget, QResizeEvent(widget.size(), QSize()))
                    editor = field.lineEdit()
                    width = field.width()
                    if kind != QDateTimeEdit:
                        assert field.minimumWidth() == field.maximumWidth() == width, (kind.__name__, wrapper, width)
                        assert 64 <= width <= 168, (kind.__name__, wrapper, width)
                        field.setValue(field.minimum())
                        assert field.width() == width
                    required = editor.fontMetrics().horizontalAdvance(editor.text())
                    assert editor.width() >= required, (kind.__name__, wrapper, editor.geometry(), editor.text())
                    assert editor.height() >= editor.fontMetrics().height()
                    assert not dialog.isVisible()
        ''')

    def test_integer_dialog_localizes_buttons_and_returns_value(self):
        self.run_background('''
            from unittest.mock import patch
            from PySide6.QtCore import QSize, Qt
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QSpinBox, QWidget
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.numeric import ask_integer
            app = QApplication([])
            apply_theme(app)
            def accept(dialog):
                assert dialog.okButtonText() == "确定"
                assert dialog.cancelButtonText() == "取消"
                assert dialog.intMinimum() == 1 and dialog.intMaximum() == 999999
                assert dialog.intStep() == 1
                assert dialog.intValue() == 1
                dialog.ensurePolished()
                dialog.resize(340, 210)
                field = dialog.findChild(QSpinBox)
                for widget in [dialog, *dialog.findChildren(QWidget)]:
                    if widget.layout():
                        widget.layout().setGeometry(widget.rect())
                    app.sendEvent(widget, QResizeEvent(widget.size(), QSize()))
                assert 64 <= field.width() <= 104
                width = field.width()
                field.setValue(field.maximum())
                assert field.width() == width
                assert field.lineEdit().width() >= field.fontMetrics().horizontalAdvance('999999')
                field.setValue(1)
                assert field.alignment() & Qt.AlignRight
                assert not dialog.isVisible()
                return QDialog.Accepted
            with patch.object(QInputDialog, "exec", accept):
                assert ask_integer(None, "重复执行该动作", "执行次数", 1, 1, 999999) == (1, True)
            with patch.object(QInputDialog, "exec", return_value=QDialog.Rejected):
                assert ask_integer(None, "测试", "数值", 7, 0, 100, 5) == (7, False)
        ''')

    def test_dialog_preserves_explicit_text_field_width_during_edits(self):
        self.run_background('''
            from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QVBoxLayout
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.dialog import fit_dialog
            app = QApplication([])
            apply_theme(app)
            dialog = QDialog()
            layout = QVBoxLayout(dialog)
            line = QLineEdit()
            line.setFixedWidth(176)
            combo = QComboBox()
            combo.setEditable(True)
            combo.setFixedWidth(144)
            layout.addWidget(line)
            layout.addWidget(combo)
            fit_dialog(dialog, width=420, height=220)
            line.setText('A very long input value ' * 20)
            combo.setEditText('Another long editable value ' * 20)
            layout.activate()
            assert line.width() == line.maximumWidth() == 176
            assert combo.width() == combo.maximumWidth() == 144
            assert not dialog.isVisible()
        ''')
