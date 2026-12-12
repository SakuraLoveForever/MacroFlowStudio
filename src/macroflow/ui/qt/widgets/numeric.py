"""Numeric editors keep their editable text numeric and their units outside."""
from math import ceil

from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QIntValidator, QValidator
from PySide6.QtWidgets import (QDoubleSpinBox, QSpinBox, QAbstractSpinBox, QCheckBox,
                              QDialog, QFormLayout, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                              QSizePolicy,
                              QWidget)

from ..controls import fit_numeric_input, integer_input_text, numeric_width
from ..theme import CONTROL_HEIGHT, SPACE


class _CompactIntegerValidator(QIntValidator):
    def validate(self, text, position):
        if not integer_input_text(text, '-' if self.bottom() < 0 else ''):
            return QValidator.Invalid, text, position
        return super().validate(text, position)


class CompactNumberField(QFrame):
    """Validated numeric text that commits through the native bounded editor."""

    def __init__(self, spin: QSpinBox):
        super().__init__()
        self.spin = spin
        self.setObjectName("CompactNumberField")
        spin.setParent(self)
        spin.setVisible(False)
        spin.setSingleStep(1)
        spin.setButtonSymbols(QAbstractSpinBox.UpDownArrows)
        self.editor = QLineEdit(self)
        self.editor.setObjectName("CompactNumberEditor")
        self.editor.setProperty('_layout_managed', True)
        self.editor.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setFixedSize(numeric_width(self.editor, (str(spin.minimum()), str(spin.maximum()))), CONTROL_HEIGHT)
        self.editor.setText(str(spin.value()))
        self.editor.setValidator(self._validator(spin.minimum(), spin.maximum(), self.editor))
        self.editor.editingFinished.connect(self.commit)
        spin.valueChanged.connect(self._sync_editor)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.editor)
        self.setFocusProxy(self.editor)

    @staticmethod
    def _validator(minimum, maximum, parent=None):
        validator = _CompactIntegerValidator(minimum, maximum, parent)
        locale = QLocale.c()
        locale.setNumberOptions(locale.numberOptions() | QLocale.RejectGroupSeparator)
        validator.setLocale(locale)
        return validator

    def commit(self):
        """Commit pending text before saving, even when Qt has not emitted editingFinished."""
        text = self.editor.text().strip()
        if text:
            self.spin.setValue(int(text))
        self._sync_editor(self.spin.value())

    def _sync_editor(self, value):
        text = str(int(value))
        if self.editor.text() != text:
            self.editor.setText(text)


def percentage_spin(ratio):
    field = QSpinBox()
    field.setRange(10, 100)
    field.setSuffix(" %")
    field.setValue(round(float(ratio) * 100))
    return field


def percentage_value(field):
    return field.value() / 100


def seconds_from_minutes(minutes):
    return ceil(round(float(minutes) * 60, 9))


def numeric_field(field, unit: str = ""):
    """Bounded numeric text, right aligned, with separate units outside the input."""
    if not isinstance(field, (QSpinBox, QDoubleSpinBox)):
        return field
    if field.property('_macroflow_numeric'):
        return field.parentWidget()
    field.setProperty('_macroflow_numeric', True)
    prefix = field.prefix().strip()
    suffix = unit.strip() or field.suffix().strip()
    suffix = {'毫秒': 'ms', '秒': 's', '分钟': 'min', '小时': 'h'}.get(suffix, suffix)
    field.setPrefix('')
    field.setSuffix('')
    field.setSpecialValueText('')
    field.setSingleStep(1)
    field.setButtonSymbols(QAbstractSpinBox.UpDownArrows)
    field.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    fit_numeric_input(field)
    field.setProperty('_fixed_content_width', True)
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(SPACE)
    row.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    if prefix:
        row.addWidget(QLabel(prefix))
    row.addWidget(field, 0, Qt.AlignVCenter)
    if suffix:
        unit_label = QLabel(suffix)
        unit_label.setObjectName("Muted")
        row.addWidget(unit_label)
    # Follow the polished native height; freezing pixels before polish clips
    # themed inputs. A fixed size policy still prevents vertical stretching, and
    # stops a caller's stretch factor from inflating the spin box itself.
    holder.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return holder


def numeric_line_field(edit: QLineEdit, unit: str = "") -> QWidget:
    """Wrap a pure-numeric QLineEdit with an external unit label outside the box."""
    edit.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    edit.setTextMargins(0, 0, 0, 0)
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(SPACE)
    row.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    row.addWidget(edit, 1)
    if unit:
        unit_label = QLabel(unit)
        unit_label.setObjectName("Muted")
        row.addWidget(unit_label)
    return holder


def bare_control(control, label=''):
    """Keep an optional inline caption beside a field that fills its form column."""
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    row.setAlignment(Qt.AlignVCenter)
    if label:
        row.addWidget(QLabel(label))
    control.setStyleSheet('')
    row.addWidget(control, 1)
    return holder


class FormLayout(QFormLayout):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setHorizontalSpacing(SPACE)
        self.setVerticalSpacing(4)

    def addRow(self, *args):
        if args and isinstance(args[-1], (QSpinBox, QDoubleSpinBox)):
            args = (*args[:-1], numeric_field(args[-1]))
        return super().addRow(*args)

    def insertRow(self, row, *args):
        if args and isinstance(args[-1], (QSpinBox, QDoubleSpinBox)):
            args = (*args[:-1], numeric_field(args[-1]))
        return super().insertRow(row, *args)


class IntegerSpinBox(QAbstractSpinBox):
    """Python integers with native spin controls, without QSpinBox's 32-bit limit."""
    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setFixedWidth(numeric_width(self, ('-9999999999',)))
        self.setValue(0)

    def setValue(self, value):
        self.lineEdit().setText(str(int(value)))

    def value(self):
        return int(self.lineEdit().text())

    def validate(self, text, position):
        if text in ('', '-'):
            state = QValidator.Intermediate
        else:
            state = QValidator.Acceptable if integer_input_text(text, '-') else QValidator.Invalid
        return state, text, position

    def stepBy(self, steps):
        text = self.lineEdit().text()
        self.setValue((int(text) if text not in ('', '-') else 0) + steps)

    def stepUp(self):
        self.stepBy(1)

    def stepDown(self):
        self.stepBy(-1)

    def stepEnabled(self):
        return QAbstractSpinBox.StepUpEnabled | QAbstractSpinBox.StepDownEnabled


class OptionalIntegerField(QWidget):
    def __init__(self, value=None):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.enabled = QCheckBox('比较')
        self.spin = IntegerSpinBox()
        self.spin.setValue(int(value) if value not in (None, '') else 0)
        self.enabled.setChecked(value not in (None, ''))
        self.spin.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self.spin.setEnabled)
        row.addWidget(self.enabled)
        row.addWidget(self.spin)

    def value(self):
        return self.spin.value() if self.enabled.isChecked() else None


def ask_integer(parent, title, label, value=0, minimum=-2147483647,
                maximum=2147483647, step=1):
    """Use the native bounded integer dialog with readable text and Chinese actions."""
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(label)
    dialog.setInputMode(QInputDialog.IntInput)
    dialog.setIntRange(minimum, maximum)
    dialog.setIntStep(step)
    dialog.setIntValue(value)
    dialog.setOkButtonText("确定")
    dialog.setCancelButtonText("取消")
    field = dialog.findChild(QSpinBox)
    field.setProperty('_layout_managed', True)
    field.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    fit_numeric_input(field)
    dialog.layout().setContentsMargins(20, 20, 20, 20)
    dialog.layout().setSpacing(16)
    dialog.setMinimumSize(340, 210)
    accepted = dialog.exec() == QDialog.Accepted
    return dialog.intValue(), accepted
