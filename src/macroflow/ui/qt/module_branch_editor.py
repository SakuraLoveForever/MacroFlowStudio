"""Simple clicks and full script actions share one branch representation."""
from __future__ import annotations

import copy

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QSizePolicy,
    QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from .action_editor import ActionListEditor, DeltaPointEdit, PointEdit
from .widgets.numeric import numeric_field


class ModuleBranchEditor(QWidget):
    contentChanged = Signal()

    def __init__(self, title, actions, modules, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox(self)
        self.mode.addItem('简单', 'simple')
        self.mode.addItem('复杂代码段', 'complex')
        self.simple = QWidget()
        form = QGridLayout(self.simple)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(16)
        form.setHorizontalSpacing(16)
        form.setColumnStretch(0, 1)
        form.setColumnStretch(1, 1)
        def field(label, widget, row, column):
            host = QWidget()
            stack = QVBoxLayout(host)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(8)
            caption = QLabel(label)
            caption.setObjectName('Muted')
            stack.addWidget(caption)
            stack.addWidget(widget)
            form.addWidget(host, row, column)
        self.click_mode = QComboBox()
        for label, value in [('不执行', 'none'), ('单击', 'single'), ('连续点击', 'repeat')]:
            self.click_mode.addItem(label, value)
        field('动作', self.click_mode, 0, 0)
        self.count = QSpinBox()
        self.count.setRange(1, 9999)
        self.count.setValue(2)
        self.interval = QSpinBox()
        self.interval.setRange(0, 86400000)
        self.interval.setValue(100)
        self.interval.setSuffix(' ms')
        timing = QHBoxLayout()
        timing.setSpacing(12)
        for label, spin in (('点击次数', self.count), ('点击间隔', self.interval)):
            host = QWidget()
            stack = QVBoxLayout(host)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(8)
            caption = QLabel(label)
            caption.setObjectName('Muted')
            stack.addWidget(caption)
            stack.addWidget(numeric_field(spin))
            timing.addWidget(host)
        form.addLayout(timing, 1, 0)
        self.position = QComboBox()
        self.position.addItem('识别区域中心', 'region')
        self.position.addItem('自定义屏幕坐标', 'custom')
        field('点击位置', self.position, 0, 1)
        self.point = PointEdit([])
        field('自定义坐标', self.point, 1, 1)
        self.offset_enabled = QCheckBox('偏移模式')
        self.offset = DeltaPointEdit(0, 0)
        offset_row = QHBoxLayout()
        offset_row.setSpacing(16)
        offset_row.addWidget(self.offset_enabled)
        offset_row.addWidget(self.offset, 1)
        form.addLayout(offset_row, 2, 0, 1, 2)
        hint = QLabel('次数和间隔仅在「连续点击」时可编辑。')
        hint.setObjectName('Muted')
        hint.setWordWrap(True)
        form.addWidget(hint, 3, 0, 1, 2)
        form.setRowStretch(4, 1)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.simple)
        layout.addWidget(self.pages, 1)
        self.complex = ActionListEditor(title, module_objects=modules,
                                       bound_actions=True, actions=copy.deepcopy(actions))
        # ActionListEditor is shared; release its compact bound-table cap only here.
        self.complex.view.setMaximumHeight(16777215)
        self.pages.addWidget(self.complex)
        self.complex.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._mode = 0 if self._load_simple(actions) else 1
        self.mode.setCurrentIndex(self._mode)
        self.pages.setCurrentIndex(self._mode)
        self.complex.view.verticalHeader().setDefaultSectionSize(28)
        self._fit_action_table()
        self.complex.model.modelReset.connect(self._fit_action_table)
        self.mode.currentIndexChanged.connect(self._change_mode)
        self.click_mode.currentIndexChanged.connect(self._sync)
        self.position.currentIndexChanged.connect(self._sync)
        self.offset_enabled.toggled.connect(self._sync)
        self.complex.model.modelReset.connect(self.contentChanged.emit)
        self._sync()

    def _fit_action_table(self):
        view = self.complex.view
        rows = max(1, min(6, self.complex.model.rowCount()))
        height = (view.horizontalHeader().sizeHint().height() + view.frameWidth() * 2
                  + rows * view.verticalHeader().defaultSectionSize())
        if view.minimumHeight() != height:
            view.setMinimumHeight(height)
            view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            if self._mode == 1:
                self.contentChanged.emit()

    def _load_simple(self, actions):
        if not actions:
            self.click_mode.setCurrentIndex(0)
            return True
        if len(actions) != 1:
            return False
        action = actions[0]
        kind = action.get('type')
        if kind not in ('match_click', 'click', 'repeat_click'):
            return False
        if kind == 'match_click' and action.get('target') != 'region':
            return False
        if action.get('button', 'left') != 'left' or action.get('delay_ms', 0) or action.get('after_delay_ms', 0):
            return False
        if action.get('hold_ms', 30) != 30 or action.get('pos_mode', 'fixed') != 'fixed':
            return False
        count = int(action.get('count', 1)) if kind != 'click' else 1
        self.click_mode.setCurrentIndex(2 if count > 1 else 1)
        self.count.setValue(count)
        self.interval.setValue(int(action.get('interval_ms', 100)))
        self.position.setCurrentIndex(0 if kind == 'match_click' else 1)
        self.point.set_value([action.get('x', 0), action.get('y', 0)])
        offset = [int(action.get('offset_x', 0)), int(action.get('offset_y', 0))]
        self.offset.set_value(offset)
        self.offset_enabled.setChecked(any(offset))
        return True

    def _change_mode(self, index):
        if index == self._mode:
            return
        if index == 1:
            try:
                self.complex.set_actions(self._simple_actions())
            except ValueError as exc:
                QMessageBox.warning(self, '点击参数无效', str(exc))
                self.mode.setCurrentIndex(self._mode)
                return
        elif not self._load_simple(self.complex.actions()):
            answer = QMessageBox.question(
                self, '替换复杂代码段', '当前代码段无法转换为一个简单点击。是否替换为单击？',
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if answer != QMessageBox.Yes:
                self.mode.setCurrentIndex(self._mode)
                return
            self.click_mode.setCurrentIndex(1)
        self._mode = index
        self.pages.setCurrentIndex(index)
        self._sync()
        self.contentChanged.emit()

    def _sync(self):
        enabled = self.click_mode.currentData() != 'none'
        repeat = self.click_mode.currentData() == 'repeat'
        custom = self.position.currentData() == 'custom'
        self.count.setEnabled(enabled and repeat)
        self.interval.setEnabled(enabled and repeat)
        self.position.setEnabled(enabled)
        self.point.setEnabled(enabled and custom)
        self.offset_enabled.setEnabled(enabled and not custom)
        self.offset.setEnabled(enabled and not custom and self.offset_enabled.isChecked())
        self.contentChanged.emit()

    def summary(self):
        if self._mode == 0:
            return {'none': '不执行', 'single': '单击', 'repeat': '连续点击'}[self.click_mode.currentData()]
        count = self.complex.model.rowCount()
        return f'代码段（{count} 项）'

    def set_recognition(self, recognition):
        visual = bool(recognition) and recognition.get('recognize') != 'process'
        self.position.model().item(0).setEnabled(visual)
        if not visual:
            self.position.setCurrentIndex(1)
        self._sync()

    def _simple_actions(self):
        mode = self.click_mode.currentData()
        if mode == 'none':
            return []
        count = self.count.value() if mode == 'repeat' else 1
        interval = self.interval.value() if mode == 'repeat' else 0
        action = {'type': 'match_click', 'target': 'region', 'button': 'left',
                  'count': count, 'interval_ms': interval, 'hold_ms': 30,
                  'offset_x': 0, 'offset_y': 0}
        if self.position.currentData() == 'custom':
            point = self.point.value()
            if len(point) != 2:
                raise ValueError('请选择自定义点击坐标')
            action.update(type='repeat_click' if mode == 'repeat' else 'click',
                          x=point[0], y=point[1])
            for field in ('target', 'offset_x', 'offset_y'):
                action.pop(field)
        elif self.offset_enabled.isChecked():
            offset = self.offset.value()
            if len(offset) != 2:
                raise ValueError('请填写横向和纵向偏移')
            action.update(offset_x=offset[0], offset_y=offset[1])
        return [action]

    def actions(self):
        return self._simple_actions() if self._mode == 0 else self.complex.actions()
