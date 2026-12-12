"""Stable input sizing, full-text help and ownership of nested wheel events."""
from html import escape

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QPropertyAnimation, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen, QValidator
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QAbstractScrollArea,
    QCheckBox, QComboBox, QDoubleSpinBox, QPlainTextEdit, QScrollArea, QSpinBox,
    QStyle, QStyleOptionButton, QStyleOptionComboBox, QStyleOptionViewItem, QStyledItemDelegate, QTextEdit, QToolTip, QWidget,
)


# Ink Obsidian Dark primary ice-jade accent constants (mirrored from theme.PALETTE).
CHECK_ACCENT = '#6AD4E8'
CHECK_HOVER = '#8CE0F0'
CHECK_PRESSED = '#4EBCD2'


def page_checkbox_colors(checked, enabled, hovered, pressed):
    if not enabled:
        return (QColor(255, 255, 255, 41), QColor(0, 0, 0, 0)) if checked else (
            QColor(0, 0, 0, 0), QColor(255, 255, 255, 41))
    if checked:
        color = QColor(CHECK_PRESSED if pressed else CHECK_HOVER if hovered else CHECK_ACCENT)
        return color, color
    fill = QColor(255, 255, 255, 18) if pressed else QColor(255, 255, 255, 11) if hovered else QColor(0, 0, 0, 26)
    return fill, QColor(255, 255, 255, 40 if pressed else 141)


def draw_check_indicator(painter, rect, state, fill, outline, *, enabled=True):
    """Project-owned rounded contour and geometric tick; no external icon resource."""
    box = QRectF(rect)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(outline)
    painter.setBrush(fill)
    painter.drawRoundedRect(box, 4.5, 4.5)
    if state != Qt.Unchecked:
        if not enabled:
            painter.setOpacity(0.8)
        painter.setBrush(Qt.NoBrush)
        # Simple centerlines measured in the original 3500-unit indicator space.
        scale = box.width() / 3500
        painter.setPen(QPen(QColor('black'), (157.54 if state == Qt.PartiallyChecked else 170.67) * scale,
                            Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        glyph = QPainterPath()
        if state == Qt.PartiallyChecked:
            glyph.moveTo(box.left() + 748.77 * scale, box.top() + 1728.77 * scale)
            glyph.lineTo(box.left() + 2639.23 * scale, box.top() + 1728.77 * scale)
        else:
            glyph.moveTo(box.left() + 785.33 * scale, box.top() + 1768 * scale)
            glyph.lineTo(box.left() + 1382.67 * scale, box.top() + 2365.33 * scale)
            glyph.lineTo(box.left() + 2662.67 * scale, box.top() + 1085.33 * scale)
        painter.drawPath(glyph)
    painter.restore()


class PageCheckBox(QCheckBox):
    """Only the migrated page options use the 18px rounded checkbox design."""

    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.setObjectName('PageOption')

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        style = self.style()
        style.drawControl(QStyle.CE_CheckBox, option, painter, self)
        rect = style.subElementRect(QStyle.SE_CheckBoxIndicator, option, self)
        enabled = bool(option.state & QStyle.State_Enabled)
        fill, outline = page_checkbox_colors(self.checkState() != Qt.Unchecked, enabled,
            bool(option.state & QStyle.State_MouseOver), bool(option.state & QStyle.State_Sunken))
        draw_check_indicator(painter, rect, self.checkState(), fill, outline, enabled=enabled)


def full_text_tip(text):
    return '<qt>' + escape(text).replace('\n', '<br>') + '</qt>'


COMBO_CLOSED_TEXT_ROLE = Qt.UserRole + 32


def _combo_closed_text(combo):
    short = combo.currentData(COMBO_CLOSED_TEXT_ROLE)
    return short if isinstance(short, str) else combo.currentText() or combo.placeholderText()


def _combo_field_width(combo, option):
    rect = combo.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, combo)
    available = rect.width() - 4
    if not option.currentIcon.isNull():
        available -= option.iconSize.width() + 6
    return max(0, available)


class ElidedTextDelegate(QStyledItemDelegate):
    """Reveal text only when the cell cannot display it."""

    def helpEvent(self, event, view, option, index):
        text = str(index.data(Qt.DisplayRole) or '')
        hint = str(index.data(Qt.ToolTipRole) or '').strip()
        if hint and hint != text.strip():
            return super().helpEvent(event, view, option, index)
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        rect = view.style().subElementRect(QStyle.SE_ItemViewItemText, item, view)
        if item.fontMetrics.horizontalAdvance(text) > rect.width():
            QToolTip.showText(event.globalPos(), full_text_tip(text), view)
            return True
        QToolTip.hideText()
        return False


class _HoverTextScroll:
    """Pause at both ends while revealing a clipped line at reading speed."""

    def __init__(self):
        self.content = None
        self.maximum = 0
        self.reset()

    def reset(self):
        self.offset = 0
        self.direction = 1
        self.pause = 16

    def fit(self, text, width, available):
        content = (text, width, available)
        if content != self.content:
            self.content = content
            self.maximum = max(0, width - available)
            self.reset()

    def advance(self):
        if self.pause:
            self.pause -= 1
        elif self.maximum:
            self.offset += self.direction
            if self.offset in (0, self.maximum):
                self.direction *= -1
                self.pause = 24


class ElidedComboDelegate(ElidedTextDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.scroll = _HoverTextScroll()
        self.hovered = False
        self.timer = QTimer(self)
        self.timer.setInterval(35)
        self.timer.timeout.connect(self._advance)
        if isinstance(parent, QComboBox):
            parent.installEventFilter(self)
            parent.currentTextChanged.connect(self._reset)
            QApplication.instance().aboutToQuit.connect(self.timer.stop)

    def _advance(self):
        self.scroll.advance()
        self.parent().update()

    def _reset(self, *_args):
        self.timer.stop()
        self.scroll.reset()
        self.parent().update()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Enter:
            self.hovered = True
            obj.update()
        elif event.type() in (QEvent.Leave, QEvent.Hide, QEvent.Close):
            self.hovered = False
            self._reset()
        elif event.type() in (QEvent.Resize, QEvent.FontChange, QEvent.EnabledChange):
            self._reset()
        return False

    def paint(self, painter, option, index):
        if isinstance(option.widget, QComboBox):
            combo = option.widget
            label = QStyleOptionComboBox()
            combo.initStyleOption(label)
            style = combo.style()
            text = _combo_closed_text(combo)
            available = _combo_field_width(combo, label)
            width = combo.fontMetrics().horizontalAdvance(text)
            self.scroll.fit(text, width, available)
            if self.hovered and self.scroll.maximum and combo.isEnabled():
                if not self.timer.isActive():
                    self.timer.start()
            else:
                self.timer.stop()
                self.scroll.reset()
            label.currentText = text if width <= available else ''
            # The field rectangle already excludes the combo's styled padding.
            # Painting a styled list item here would subtract that padding again.
            style.drawControl(QStyle.CE_ComboBoxLabel, label, painter, combo)
            if width > available:
                rect = style.subControlRect(
                    QStyle.CC_ComboBox, label, QStyle.SC_ComboBoxEditField, combo).adjusted(2, 0, -2, 0)
                if not label.currentIcon.isNull():
                    rect.setLeft(rect.left() + label.iconSize.width() + 6)
                painter.save()
                painter.setClipRect(rect, Qt.IntersectClip)
                text_rect = rect.adjusted(-self.scroll.offset, 0, width - rect.width(), 0)
                style.drawItemText(painter, text_rect, Qt.AlignLeft | Qt.AlignVCenter,
                                   label.palette, combo.isEnabled(), text, QPalette.ButtonText)
                painter.restore()
            return
        super().paint(painter, option, index)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.textElideMode = Qt.ElideNone


def numeric_width(field, values):
    """Reserve space for the formatted range at the field's current font size."""
    characters = max(map(len, values))
    minimum = 64 if characters <= 3 else 80 if characters <= 6 else 88 if characters == 7 else 104
    metrics = field.fontMetrics()
    return max(minimum, max(map(metrics.horizontalAdvance, values)) + 26)


def integer_input_text(text, negative_sign=''):
    digits = text.removeprefix(negative_sign)
    return not digits or digits.isdecimal()


class _SpinBoxIntegerValidator(QValidator):
    """Restrict editable characters while Qt validates the range and units."""

    def validate(self, text, position):
        spin = self.parent()
        number = text.removeprefix(spin.prefix()).removesuffix(spin.suffix())
        negative_sign = spin.locale().negativeSign() if spin.minimum() < 0 else ''
        if not integer_input_text(number, negative_sign):
            return QValidator.Invalid, text, position
        return spin.validate(text, position)

    def fixup(self, text):
        return self.parent().fixup(text)


def restrict_integer_input(spin):
    editor = spin.lineEdit()
    if not isinstance(editor.validator(), _SpinBoxIntegerValidator):
        editor.setValidator(_SpinBoxIntegerValidator(spin))


def fit_numeric_input(field):
    """Size the editor once, honoring the bounds assigned by its owner."""
    values = tuple(field.prefix() + field.textFromValue(value) + field.suffix()
                   for value in (field.minimum(), field.maximum()))
    width = max(field.minimumWidth(), min(field.maximumWidth(), numeric_width(field, values)))
    field.setFixedWidth(width)
    field.lineEdit().setMinimumWidth(max(20, width - 20))


def compact_input(control):
    """Fit numeric ranges and non-editable choices. Text input belongs to its layout."""
    if isinstance(control, (QSpinBox, QDoubleSpinBox)):
        if (control.property('_layout_managed') is not True and
                control.property('_fixed_content_width') is not True):
            fit_numeric_input(control)
        return
    if not isinstance(control, QComboBox) or control.isEditable() is True:
        return
    if control.property('_layout_managed') is True:
        return

    def resize_to_text(*_args):
        if control.property('_layout_managed') is True or control.property('_fixed_content_width') is True:
            return
        option = QStyleOptionComboBox()
        control.initStyleOption(option)
        metrics = control.fontMetrics()
        text = control.currentText() or control.placeholderText()
        content = metrics.horizontalAdvance(text) + 4
        if not option.currentIcon.isNull():
            content += option.iconSize.width() + 6
        size = control.style().sizeFromContents(
            QStyle.CT_ComboBox, option, QSize(content, metrics.height()), control)
        control.setFixedWidth(max(56, min(280, size.width())))

    resize_to_text()
    if control.property('_contentWidthConnected') is not True:
        control.setProperty('_contentWidthConnected', True)
        control.currentTextChanged.connect(resize_to_text)


def compact_combo(combo):
    combo.setMaxVisibleItems(7)
    combo.setMinimumContentsLength(0)
    if combo.property('_layout_managed') is True:
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    elif combo.isEditable() is True:
        combo.setSizeAdjustPolicy(QComboBox.AdjustToContentsOnFirstShow)
    else:
        combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
    compact_input(combo)
    if not isinstance(combo.itemDelegate(), ElidedComboDelegate):
        combo.setItemDelegate(ElidedComboDelegate(combo))
    combo.setLabelDrawingMode(QComboBox.LabelDrawingMode.UseDelegate)
    combo.view().setTextElideMode(Qt.ElideNone)
    if combo.property('_popup_width_managed') is True:
        return
    _fit_combo_popup(combo)
    if combo.property('_popupWidthConnected') is not True:
        combo.setProperty('_popupWidthConnected', True)
        model = combo.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset, model.dataChanged):
            signal.connect(lambda *_args: _fit_combo_popup(combo))


def _fit_combo_popup(combo):
    """Give the popup its own width so long options remain readable."""
    if combo.count() <= 0:
        return
    metrics = combo.fontMetrics()
    widest = max(metrics.horizontalAdvance(combo.itemText(index))
                 for index in range(combo.count()))
    view = combo.view()
    # The widget can still have its placeholder geometry while a dialog is laid out.
    # Qt already sizes the popup to at least the actual field width when it opens.
    width = max(widest + 32, view.sizeHintForColumn(0) + 16)
    screen = combo.screen()
    if screen is None:
        screen = QApplication.primaryScreen()
    if screen is not None:
        width = min(width, screen.availableGeometry().width() - 32)
    view.setMinimumWidth(width)
    view.setTextElideMode(Qt.ElideNone)
    completer = combo.completer()
    if completer is not None:
        popup = completer.popup()
        if popup is not None:
            popup.setMinimumWidth(width)
            popup.setTextElideMode(Qt.ElideNone)


def show_combo_tip(combo, event):
    text = combo.currentText() or combo.placeholderText()
    hint = combo.toolTip().strip()
    if hint and hint != text.strip():
        QToolTip.showText(event.globalPos(), full_text_tip(hint), combo)
        return
    if not combo.isEditable() and text:
        option = QStyleOptionComboBox()
        combo.initStyleOption(option)
        if (_combo_closed_text(combo) != text
                or combo.fontMetrics().horizontalAdvance(text) > _combo_field_width(combo, option)):
            QToolTip.showText(event.globalPos(), full_text_tip(text), combo)
            return
    QToolTip.hideText()


def isolate_nested_wheel(widget, event):
    """Ease wheel scrolling and pass nested views' edge input to their parent."""
    if not isinstance(widget, QWidget):
        return False
    area = widget.parentWidget()
    if not isinstance(area, (QAbstractItemView, QScrollArea, QPlainTextEdit, QTextEdit)):
        return False
    if widget is not area.viewport():
        return False
    ancestor = area.parentWidget()
    while ancestor is not None and not isinstance(ancestor, QAbstractScrollArea):
        ancestor = ancestor.parentWidget()
    nested = ancestor is not None
    delta = event.pixelDelta() if not event.pixelDelta().isNull() else event.angleDelta()
    horizontal = abs(delta.x()) > abs(delta.y()) or bool(event.modifiers() & Qt.ShiftModifier)
    direction = delta.x() if horizontal and delta.x() else delta.y()
    if not direction:
        return False
    target = area
    while target is not None:
        bar = target.horizontalScrollBar() if horizontal else target.verticalScrollBar()
        animation = getattr(bar, '_wheel_animation', None)
        if (animation is not None and animation.state() == QAbstractAnimation.Running
                and (animation.endValue() - bar.value()) * direction > 0):
            animation.stop()
        if ((direction > 0 and bar.value() > bar.minimum())
                or (direction < 0 and bar.value() < bar.maximum())):
            if not smooth_wheel(target, event):
                if not nested:
                    return False
                QApplication.sendEvent(bar, event)
            event.accept()
            return True
        target = target.parentWidget()
        while target is not None and not isinstance(target, QAbstractScrollArea):
            target = target.parentWidget()
    return False


def smooth_wheel(area, event):
    """Ease discrete mouse notches on the existing native scroll bars."""
    app = QApplication.instance()
    delta = event.pixelDelta() if not event.pixelDelta().isNull() else event.angleDelta()
    horizontal = abs(delta.x()) > abs(delta.y()) or bool(event.modifiers() & Qt.ShiftModifier)
    amount = delta.x() if horizontal and delta.x() else delta.y()
    bar = area.horizontalScrollBar() if horizontal else area.verticalScrollBar()
    animation = getattr(bar, '_wheel_animation', None)
    if (not event.pixelDelta().isNull() or not amount or amount % 120
            or event.modifiers() != Qt.NoModifier
            or app is None or app.property('ui_reduce_motion')
            or area.property('studio_smooth_scroll') is False
            or not isinstance(area, (QAbstractItemView, QScrollArea))):
        if animation is not None:
            animation.stop()
        return False
    if animation is None:
        animation = bar._wheel_animation = QPropertyAnimation(bar, b'value', bar)
        animation.setDuration(160)
        animation.setEasingCurve(QEasingCurve.OutCubic)
        bar.sliderPressed.connect(animation.stop)
        bar.actionTriggered.connect(animation.stop)
        bar.rangeChanged.connect(animation.stop)
    distance = -amount / 120 * min(bar.singleStep() * QApplication.wheelScrollLines(), bar.pageStep())
    current = bar.value()
    base = current
    if animation.state() == QAbstractAnimation.Running and (animation.endValue() - current) * distance > 0:
        base = animation.endValue()
    animation.stop()
    target = max(bar.minimum(), min(bar.maximum(), round(base + distance)))
    if target == current:
        return False
    animation.setStartValue(current)
    animation.setEndValue(target)
    animation.start()
    return True
