"""Native numeric/editor checks in an isolated offscreen process, without show()."""
import os
import subprocess
import sys
import textwrap
import unittest


class NumericControlsTests(unittest.TestCase):
    def test_integer_editors_filter_paste_and_keep_signed_values(self):
        code = textwrap.dedent('''
            from PySide6.QtCore import QLocale
            from PySide6.QtWidgets import QApplication, QSpinBox
            from macroflow.ui.qt.theme import install_combo_wheel_guard
            from macroflow.ui.qt.widgets.numeric import CompactNumberField, IntegerSpinBox

            app = QApplication([])
            guard = install_combo_wheel_guard(app)
            spin = QSpinBox()
            spin.setProperty('_layout_managed', True)
            spin.setLocale(QLocale.c())
            spin.setRange(-10000, 10000)
            spin.setValue(30)
            spin.ensurePolished()
            compact = CompactNumberField(spin)
            wide = IntegerSpinBox()
            wide.setValue(30)
            for editor in (spin.lineEdit(), compact.editor, wide.lineEdit()):
                original = editor.text()
                for text in ('+30', ' 30', '30 ', '3,000', '30ms'):
                    editor.selectAll()
                    app.clipboard().setText(text)
                    editor.paste()
                    assert editor.text() == original, (text, editor.text())
                editor.selectAll()
                app.clipboard().setText('-25')
                editor.paste()
                assert editor.text() == '-25'
            assert spin.value() == wide.value() == -25
            compact.commit()
            spin.selectAll()
            spin.lineEdit().insert('-')
            spin.interpretText()
            assert spin.value() == -25 and spin.lineEdit().text() == '-25'
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, encoding='utf-8', timeout=30,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_execution_repeat_stays_readable_at_a_fixed_width(self):
        code = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtCore import QSize
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.ui.qt.pages.settings import SettingsPage
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            context = SimpleNamespace(settings={'repeat': 1}, save_settings=Mock())
            caller = SimpleNamespace(context=context)
            caller._set = lambda key, value: SettingsPage._set(caller, key, value)
            caller._check = lambda *args: SettingsPage._check(caller, *args)
            card = SettingsPage._build_execution_card(caller)
            card.ensurePolished()
            card.resize(600, 200)
            spin = caller.repeat_spin
            widths = []
            for value in (1, 12, 999999):
                spin.lineEdit().setText(str(value))
                for widget in [card, *card.findChildren(QWidget)]:
                    if widget.layout():
                        widget.layout().setGeometry(widget.rect())
                    app.sendEvent(widget, QResizeEvent(widget.size(), QSize()))
                editor = spin.lineEdit()
                assert editor.text() == str(value)
                assert editor.width() >= editor.fontMetrics().horizontalAdvance(str(value)) + 4, (value, editor.geometry())
                widths.append(spin.width())
                assert context.settings['repeat'] == value
            assert len(set(widths)) == 1, widths
            assert spin.width() <= 168, spin.width()
            assert context.save_settings.call_count == 2
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, encoding='utf-8', timeout=30,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_bounded_numbers_keep_content_width_when_the_row_has_extra_space(self):
        code = textwrap.dedent('''
            from PySide6.QtWidgets import QApplication, QSpinBox, QWidget, QHBoxLayout
            from PySide6.QtGui import QValidator
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.numeric import numeric_field
            app = QApplication([])
            apply_theme(app)
            for wrapped in (False, True):
                parent = QWidget()
                row = QHBoxLayout(parent)
                spin = QSpinBox()
                spin.setRange(1, 999999)
                spin.setValue(2)
                row.addWidget(numeric_field(spin) if wrapped else spin)
                row.addStretch(1)
                parent.ensurePolished()
                parent.resize(800, 80)
                for widget in [parent, *parent.findChildren(QWidget)]:
                    if widget.layout():
                        widget.layout().setGeometry(widget.rect())
                assert spin.width() <= spin.sizeHint().width() + 8, (wrapped, spin.width(), spin.sizeHint().width())
                assert spin.width() <= spin.fontMetrics().horizontalAdvance('999999') + 42
                assert spin.validate('1000000', 7)[0] == QValidator.Invalid
                assert spin.validate('999999', 6)[0] == QValidator.Acceptable
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, encoding='utf-8', timeout=30,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_units_steps_wheel_and_compact_action_fields(self):
        code = textwrap.dedent('''
            from PySide6.QtWidgets import QApplication, QSpinBox, QDoubleSpinBox, QLabel, QWidget
            from PySide6.QtGui import QWheelEvent
            from PySide6.QtCore import QPoint, QPointF, Qt
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.numeric import numeric_field, FormLayout
            from macroflow.ui.qt.adventure_settings import AdventureRoomRules
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.condition_editor import _ConditionSlot
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.ui.qt.page_action_editor import PageActionEditor
            from macroflow.ui.qt.route_editor import RouteMarkDialog

            app = QApplication([])
            apply_theme(app)
            spin = QSpinBox()
            spin.setRange(0, 100)
            spin.setValue(7)
            spin.setSuffix(' 分钟')
            holder = numeric_field(spin)
            assert spin.text() == '7'
            assert [label.text() for label in holder.findChildren(QLabel)] == ['min']
            spin.ensurePolished()
            wheel = QWheelEvent(QPointF(4, 4), QPointF(4, 4), QPoint(), QPoint(0, 120),
                                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
            app.sendEvent(spin, wheel)
            assert spin.value() == 7
            spin.stepUp()
            assert spin.value() == 8
            spin.stepDown()
            assert spin.value() == 7

            fields = AdventureRoomRules({'stay_minutes': 7, 'min_peer_level': 60})
            assert fields.stay_minutes_spin.text() == '7'
            assert fields.peer_level_spin.text() == '60'
            assert fields.stay_minutes_spin.singleStep() == 1
            assert fields.stay_minutes_spin.alignment() & Qt.AlignRight
            assert fields.peer_level_spin.alignment() & Qt.AlignRight

            turn = ActionDialog(None, {'type': 'turn', 'dx': 1, 'dy': 2})
            x, y = turn.widgets['dx'], turn.widgets['dy']
            turn.ensurePolished()
            # Resolve hidden layouts and compare in dialog coordinates: wrapper
            # nesting may change, but the two inputs must share a row without overlap.
            turn.layout().activate()
            for widget in turn.findChildren(QWidget):
                if widget.layout() is not None:
                    widget.layout().activate()
            x_rect = x.rect().translated(x.mapTo(turn, QPoint()))
            y_rect = y.rect().translated(y.mapTo(turn, QPoint()))
            assert x_rect.width() > 0 and x_rect.height() > 0, x_rect
            assert y_rect.width() > 0 and y_rect.height() > 0, y_rect
            assert abs(x_rect.center().y() - y_rect.center().y()) <= 1, (x_rect, y_rect)
            assert x_rect.right() < y_rect.left(), (x_rect, y_rect)
            assert turn._collect()['dx'] == 1 and turn._collect()['dy'] == 2
            assert turn.minimumSizeHint().width() <= 620, turn.minimumSizeHint().toTuple()
            image = ActionDialog(None, {'type': 'image_match', 'expected_number': 42})
            optional = image.widgets['expected_number']
            assert optional.value() == 42
            assert image._collect()['expected_number'] == 42
            optional.enabled.setChecked(False)
            assert 'expected_number' not in image._collect()
            for field in image.findChildren(QSpinBox):
                assert field.suffix() == '' and field.prefix() == '', (field.prefix(), field.suffix())
                assert field.singleStep() == 1
            big = ActionDialog(None, {'type': 'image_match', 'expected_number': 3000000000})
            assert big._collect()['expected_number'] == 3000000000
            big.widgets['expected_number'].spin.stepUp()
            assert big._collect()['expected_number'] == 3000000001
            slot = _ConditionSlot(0, {'type': 'ocr', 'enabled': True})
            assert slot.threshold.isHidden() or slot.threshold.parentWidget().isHidden()
            dialogs = [ModuleEditorDialog(None, {'name': 'Test'}), PageActionEditor({}), RouteMarkDialog({})]
            for dialog in dialogs:
                for field in dialog.findChildren(QSpinBox) + dialog.findChildren(QDoubleSpinBox):
                    assert field.suffix() == '' and field.prefix() == '', (type(dialog).__name__, field.suffix())
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, encoding='utf-8', timeout=45,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
