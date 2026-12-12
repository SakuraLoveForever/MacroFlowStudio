"""Edit properties explicitly declared in a Python source document."""
import copy

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from macroflow.services.actions import action_defaults, action_summary
from macroflow.core import storage
from macroflow.services.autoroute_defaults import new_navigation_action
from .action_editor import ActionDialog
from .widgets import NoticeBanner, ghost_button, muted, primary_button, standard_button


class ScriptPropertiesDialog(QDialog):
    def __init__(self, properties, apply, module_objects, parent=None, *, title='脚本属性',
                 hint='属性直接写回当前 Python 源码，应用并保存后生效。', save_label='应用并保存', save_context=None):
        super().__init__(parent)
        self.properties = properties
        self._apply = apply
        self._save_context = save_context
        self._pending_save = False
        self._waiting_other_save = False
        if save_context is not None:
            save_context.scriptSaveFinished.connect(self._save_finished)
        self.module_objects = module_objects
        self.fields = {}
        self.navigation = {}
        self.setWindowTitle(title)
        self.setMinimumSize(440, 300)
        self.resize(560, 420)
        self.setSizeGripEnabled(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        hint_label = muted(hint)
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        body = self.editor_body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setFormAlignment(Qt.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        for property_ in properties:
            if property_.editor == 'navigation':
                self.navigation[property_.name] = copy.deepcopy(property_.value)
                holder = QWidget()
                row = QHBoxLayout(holder)
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(6)
                summary = QLabel()
                summary.setWordWrap(True)
                summary.setTextFormat(Qt.PlainText)
                self.fields[property_.name] = summary
                row.addWidget(summary, 1)
                row.addWidget(standard_button(
                    '选择节点', lambda _checked=False, value=property_: self._choose_navigation(value)))
                self._refresh_navigation(property_.name)
                field = holder
            elif property_.choices is not None:
                field = QComboBox()
                field.setProperty('_layout_managed', True)
                field.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                for label, value in property_.choices.items():
                    field.addItem(label, value)
                field.setCurrentIndex(field.findData(property_.value))
                self.fields[property_.name] = field
            elif type(property_.value) is bool:
                field = QCheckBox('启用')
                field.setChecked(property_.value)
                self.fields[property_.name] = field
            else:
                field = QLineEdit(str(property_.value))
                self.fields[property_.name] = field
            field.setAccessibleName(property_.label)
            form.addRow(property_.label, field)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(ghost_button('取消', self.reject))
        self.save_button = primary_button(save_label, self._save)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

    def _refresh_navigation(self, name):
        action = self.navigation[name]
        self.fields[name].setText(action_summary(action)[1] if action else '尚未选择节点')

    def _choose_navigation(self, property_):
        saved = self.navigation[property_.name]
        action = ({**action_defaults('ssjj_mojin_navigate'), 'map_id': 100001, 'attack_at_goal': False, **saved}
                  if saved else new_navigation_action(storage.load_app_settings()))
        dialog = ActionDialog(self, action, module_objects=self.module_objects)
        try:
            if dialog.exec() == QDialog.Accepted:
                self.navigation[property_.name] = dialog.value()
                self._refresh_navigation(property_.name)
        finally:
            dialog.deleteLater()

    def values(self):
        values = {}
        for property_ in self.properties:
            field = self.fields[property_.name]
            if property_.editor == 'navigation':
                value = copy.deepcopy(self.navigation[property_.name])
            elif property_.choices is not None:
                value = field.currentData()
            elif type(property_.value) is bool:
                value = field.isChecked()
            elif type(property_.value) is str:
                value = field.text()
            else:
                try:
                    value = type(property_.value)(field.text())
                except ValueError as exc:
                    raise ValueError(f'{property_.label} 请填写有效数字。') from exc
            values[property_.name] = value
        return values

    def _save(self):
        try:
            was_running = self._save_context is not None and self._save_context.script_save_running
            result = self._apply(self.values())
            if result is None and self._save_context is not None:
                self._pending_save = self._pending_save or not was_running
                self._waiting_other_save = not self._pending_save
                if self._pending_save:
                    self.editor_body.setEnabled(False)
                    self.save_button.setEnabled(False)
                self.banner.show_message('正在保存，请等待实际完成。', 'info', 6000)
            elif result:
                self.accept()
            else:
                self.banner.show_message('保存失败，请检查脚本源码和文件状态。', 'error', 6000)
        except (OSError, SyntaxError, TypeError, ValueError) as exc:
            self.banner.show_message(str(exc), 'error', 6000)

    @Slot(bool, str, str)
    def _save_finished(self, success, text, tone):
        if not self._pending_save:
            if self._waiting_other_save:
                self._waiting_other_save = False
                self.banner.show_message('保存任务已结束，可重新应用。', 'info', 4000)
            return
        self._pending_save = False
        self.editor_body.setEnabled(True)
        self.save_button.setEnabled(True)
        if success:
            self.accept()
        else:
            self.banner.show_message(text, tone, 6000)
