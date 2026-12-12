"""Shared editor layout policies, exercised without creating Qt windows."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QStyle, QStyledItemDelegate
from PySide6.QtWidgets import QCalendarWidget, QComboBox, QFormLayout, QLabel, QSpinBox, QLineEdit

from macroflow.ui.qt.controls import (
    COMBO_CLOSED_TEXT_ROLE, ElidedComboDelegate, compact_combo, compact_input, show_combo_tip, _fit_combo_popup,
    _HoverTextScroll,
)
from macroflow.ui.qt.widgets.dialog import _align_field, _align_forms


class DialogFormAlignmentTests(unittest.TestCase):
    def delegate(self):
        return SimpleNamespace(scroll=_HoverTextScroll(), hovered=False, timer=Mock())

    def setUp(self):
        options = patch('macroflow.ui.qt.controls.QStyleOptionComboBox', side_effect=SimpleNamespace)
        options.start()
        self.addCleanup(options.stop)

    def control(self, kind):
        control = Mock(spec=kind)
        control.parentWidget.return_value = None
        control.findChildren.return_value = []
        props = {}
        control.setProperty.side_effect = props.__setitem__
        control.property.side_effect = props.get
        control.fontMetrics.return_value.horizontalAdvance.side_effect = lambda s: len(s) * 10
        if kind == QComboBox:
            control.count.return_value = 0
            control.currentText.return_value = '自动'
            control.itemIcon.return_value.isNull.return_value = True
            control.itemDelegate.return_value = Mock(spec=ElidedComboDelegate)
            control.fontMetrics.return_value.height.return_value = 16
            def init_option(option):
                option.currentIcon = control.itemIcon()
                option.palette = Mock()
            control.initStyleOption.side_effect = init_option
            control.style.return_value.sizeFromContents.side_effect = (
                lambda kind, opt, size, widget: QSize(size.width() + 44, size.height() + 10))
        return control

    def test_module_names_fit_both_dropdown_and_search_results(self):
        combo = self.control(QComboBox)
        names = ['结算关闭', '正在加载资源后确认并继续游戏']
        combo.count.return_value = len(names)
        combo.itemText.side_effect = names.__getitem__
        combo.width.return_value = 84
        combo.view.return_value.sizeHintForColumn.return_value = 200
        combo.screen.return_value.availableGeometry.return_value.width.return_value = 1920
        _fit_combo_popup(combo)
        expected = max(84, max(map(len, names)) * 10 + 32, 216)
        for view in (combo.view(), combo.completer().popup()):
            view.setMinimumWidth.assert_called_once_with(expected)
            view.setTextElideMode.assert_called_once_with(Qt.ElideNone)

    def test_popup_width_refreshes_when_options_change_after_polish(self):
        combo = self.control(QComboBox)
        compact_combo(combo)
        combo.model.return_value.rowsInserted.connect.assert_called_once()
        callback = combo.model.return_value.rowsInserted.connect.call_args.args[0]
        with patch('macroflow.ui.qt.controls._fit_combo_popup') as fit:
            callback(None, 0, 1)
        fit.assert_called_once_with(combo)

    def test_layout_managed_input_keeps_width_during_polish_and_edits(self):
        edit = self.control(QLineEdit)
        edit.text.return_value = '12'
        edit.isClearButtonEnabled.return_value = False
        edit.setProperty('_layout_managed', True)
        compact_input(edit)
        edit.setFixedWidth.assert_not_called()
        edit.textChanged.connect.assert_not_called()

        # A standalone line edit also leaves geometry to its owner.
        edit.setProperty('_layout_managed', False)
        compact_input(edit)
        edit.setFixedWidth.assert_not_called()
        edit.textChanged.connect.assert_not_called()

    def test_form_combo_keeps_content_width_after_global_polish(self):
        combo = self.control(QComboBox)
        combo.minimumWidth.return_value = 0
        combo.maximumWidth.return_value = 280
        combo.itemDelegate.return_value = Mock(spec=ElidedComboDelegate)
        _align_field(combo)
        compact_combo(combo)
        combo.setFixedWidth.assert_called_with(68)
        combo.currentTextChanged.connect.assert_called_once()
        changed = combo.currentTextChanged.connect.call_args.args[0]
        combo.currentText.return_value = '绝对坐标'
        changed('绝对坐标')
        combo.setFixedWidth.assert_called_with(88)
        combo.currentText.return_value = '自动'
        changed('自动')
        combo.setFixedWidth.assert_called_with(68)

    def test_unit_selector_reserves_native_arrow_and_text_space(self):
        combo = self.control(QComboBox)
        combo.minimumWidth.return_value = combo.maximumWidth.return_value = 72
        combo.currentText.return_value = 'min'
        _align_field(combo)
        combo.setFixedWidth.assert_called_once_with(78)
        combo.setMaximumWidth.assert_not_called()

    def test_short_closed_labels_remain_complete_with_different_style_insets(self):
        for inset in (44, 72):
            for text in ('自动', '切换', '无（普通脚本）'):
                with self.subTest(inset=inset, text=text):
                    combo = self.control(QComboBox)
                    combo.currentText.return_value = text
                    style = combo.style.return_value
                    style.sizeFromContents.side_effect = lambda kind, opt, size, widget: QSize(size.width() + inset, 32)
                    compact_input(combo)
                    width = combo.setFixedWidth.call_args.args[0]
                    style.subControlRect.return_value = QRect(0, 0, width - inset, 32)
                    combo.fontMetrics.return_value.elidedText.side_effect = (
                        lambda value, mode, available: value if len(value) * 10 <= available else '…')
                    painter = Mock()
                    ElidedComboDelegate.paint(self.delegate(), painter, SimpleNamespace(widget=combo), Mock())
                    args = style.drawControl.call_args.args
                    self.assertEqual(args[0], QStyle.CE_ComboBoxLabel)
                    self.assertEqual(args[1].currentText, text)
                    self.assertIs(args[2], painter)

    def test_long_closed_label_is_clipped_without_changing_its_text(self):
        combo = self.control(QComboBox)
        combo.currentText.return_value = '长名称' * 30
        compact_input(combo)
        combo.setFixedWidth.assert_called_with(280)
        combo.style.return_value.subControlRect.return_value = QRect(0, 0, 236, 32)
        painter = Mock()
        ElidedComboDelegate.paint(self.delegate(), painter, SimpleNamespace(widget=combo), Mock())
        combo.fontMetrics.return_value.elidedText.assert_not_called()
        self.assertEqual(combo.style.return_value.drawControl.call_args.args[1].currentText, '')
        self.assertEqual(combo.style.return_value.drawItemText.call_args.args[-2], combo.currentText())
        painter.setClipRect.assert_called_once_with(QRect(2, 0, 232, 32), Qt.IntersectClip)
        combo.setCurrentText.assert_not_called()

    def test_combo_hover_keeps_notes_or_clipped_text_only(self):
        combo = self.control(QComboBox)
        combo.isEditable.return_value = False
        combo.style.return_value.subControlRect.return_value = QRect(0, 0, 90, 30)
        combo.toolTip.return_value = '自动'
        with patch("macroflow.ui.qt.controls.QToolTip") as tooltip:
            show_combo_tip(combo, Mock())
            tooltip.showText.assert_not_called()
            tooltip.hideText.assert_called_once_with()

            combo.toolTip.return_value = '下次启动生效'
            show_combo_tip(combo, Mock())
            self.assertEqual(tooltip.showText.call_args.args[1], '<qt>下次启动生效</qt>')

            combo.currentText.return_value = '这段很长的选项文本实际放不下'
            combo.toolTip.return_value = ''
            show_combo_tip(combo, Mock())
            self.assertEqual(tooltip.showText.call_args.args[1], '<qt>这段很长的选项文本实际放不下</qt>')

    def test_closed_label_can_be_shortened_without_changing_the_hover_or_popup_text(self):
        combo = self.control(QComboBox)
        combo.currentText.return_value = combo.toolTip.return_value = '全部模式 / 章节'
        combo.currentData.side_effect = lambda role: '不限' if role == COMBO_CLOSED_TEXT_ROLE else None
        combo.isEditable.return_value = False
        combo.style.return_value.subControlRect.return_value = QRect(0, 0, 60, 30)
        combo.fontMetrics.return_value.elidedText.side_effect = lambda text, *_args: text
        ElidedComboDelegate.paint(self.delegate(), Mock(), SimpleNamespace(widget=combo), Mock())
        self.assertEqual(combo.style.return_value.drawControl.call_args.args[1].currentText, '不限')
        with patch('macroflow.ui.qt.controls.QToolTip') as tooltip:
            show_combo_tip(combo, Mock())
        self.assertEqual(tooltip.showText.call_args.args[1], '<qt>全部模式 / 章节</qt>')
        combo.setCurrentText.assert_not_called()

    def test_popup_items_keep_the_native_item_delegate(self):
        # The closed combo path must not replace popup selection or rendering.
        with patch.object(QStyledItemDelegate, 'paint') as paint:
            delegate = ElidedComboDelegate()
            painter, option, index = Mock(), SimpleNamespace(widget=None), Mock()
            delegate.paint(painter, option, index)
            paint.assert_called_once_with(painter, option, index)

    def test_numeric_fields_fit_range_without_subscribing_to_value_edits(self):
        spin = self.control(QSpinBox)
        spin.minimumWidth.return_value = 0
        spin.maximumWidth.return_value = 16777215
        spin.minimum.return_value = -99999
        spin.maximum.return_value = 999999
        spin.prefix.return_value = spin.suffix.return_value = ''
        spin.textFromValue.side_effect = str
        spin.text.return_value = '2'
        _align_field(spin)
        spin.setFixedWidth.assert_called_once()
        self.assertGreaterEqual(spin.setFixedWidth.call_args.args[0], 80)
        spin.lineEdit.return_value.textChanged.connect.assert_not_called()
        spin.setValue.assert_not_called()

    def test_editable_combo_does_not_resize_when_the_user_types(self):
        combo = self.control(QComboBox)
        combo.isEditable.return_value = True
        compact_input(combo)
        combo.setFixedWidth.assert_not_called()
        combo.currentTextChanged.connect.assert_not_called()

    def test_embedded_spin_editor_keeps_its_parent_geometry(self):
        edit = self.control(QLineEdit)
        edit.parentWidget.return_value = self.control(QSpinBox)
        compact_input(edit)
        edit.setFixedWidth.assert_not_called()

    def test_loading_workflow_resolution_resizes_even_with_signals_blocked(self):
        from macroflow.ui.qt.pages.workflows import WorkflowsPage

        combo = self.control(QComboBox)
        combo.count.return_value = 2
        combo.findText.return_value = 1
        combo.blockSignals.return_value = False
        compact_input(combo)
        combo.setCurrentIndex.side_effect = lambda _: setattr(combo.currentText, 'return_value', '高清分辨率')
        WorkflowsPage._sync_resolution_combo(SimpleNamespace(), combo, {'name': '高清分辨率'})
        combo.setFixedWidth.assert_called_with(98)
        combo.currentTextChanged.connect.assert_called_once()

    def test_calendar_year_editor_is_exempt_from_form_sizing(self):
        year = self.control(QSpinBox)
        year.parentWidget.return_value = Mock(spec=QCalendarWidget)
        _align_field(year)
        year.setFixedWidth.assert_not_called()

    def test_sections_stack_labels_without_forcing_equal_widths(self):
        labels = [self.control(QLabel) for _ in range(3)]
        for label, text in zip(labels, ('位置', '很长的条件说明文字需要自动换行', '')):
            label.text.return_value = text
            label.fontMetrics.return_value.horizontalAdvance.side_effect = lambda s: len(s) * 16
        forms = [Mock(spec=QFormLayout) for _ in labels]
        for form, label in zip(forms, labels):
            form.rowCount.return_value = 1
            form.itemAt.side_effect = lambda row, role, label=label: (
                SimpleNamespace(widget=lambda: label) if role == QFormLayout.LabelRole else None)
        dialog = Mock()
        dialog.findChildren.side_effect = [forms, []]
        _align_forms(dialog)
        for label in labels:
            label.setFixedWidth.assert_not_called()
            label.setMinimumWidth.assert_called_once_with(0)
            label.setMaximumWidth.assert_called_once_with(16777215)
            label.setWordWrap.assert_called_once_with(True)
            label.setAlignment.assert_called_once_with(Qt.AlignLeft | Qt.AlignVCenter)
        labels[2].hide.assert_called_once_with()
        for form in forms:
            form.setRowWrapPolicy.assert_called_once_with(QFormLayout.WrapAllRows)


if __name__ == '__main__':
    unittest.main()
