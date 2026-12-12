"""Controls and live status for the adventure workshop."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QButtonGroup, QDialog, QHBoxLayout, QSizePolicy, QVBoxLayout

from macroflow.execution.core_upgrade import CORE_TYPES, PROTECTED_FRAGMENTS

from .theme import PALETTE
from .widgets import Card, ghost_button, muted, primary_button
from .widgets.plugin_dialog import fit_plugin_dialog, set_plugin_action


class WorkshopWindow(QDialog):
    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle('改造工坊')
        layout = QVBoxLayout(self)

        power = Card('超能强化')
        self.power_status = muted('')
        self.power_status.setTextFormat(Qt.PlainText)
        power.add_header_action(self.power_status)
        power.add(muted('满足强化条件后自动运行'))
        layout.addWidget(power)

        core = Card('生命核心')
        self.core_types = QButtonGroup(self)
        self.core_types.setExclusive(True)
        choices = QHBoxLayout()
        for core_type, label in CORE_TYPES.items():
            button = ghost_button(label)
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setStyleSheet(f'QPushButton:checked {{background: {PALETTE.accent_soft}; '
                                 f'border-color: {PALETTE.accent_deep}; color: {PALETTE.accent};}}')
            self.core_types.addButton(button, core_type)
            choices.addWidget(button, 1)
        self.core_types.button(service.snapshot()['core_type']).setChecked(True)
        self.core_types.idClicked.connect(self._render)
        core.add(choices)
        protection_title = muted('保留碎片')
        protection_title.setStyleSheet(f'color: {PALETTE.accent}; font-weight: 600;')
        core.add(protection_title)
        protection = muted(' · '.join(PROTECTED_FRAGMENTS.values()))
        protection.setWordWrap(True)
        core.add(protection)
        self.core_status = muted('')
        self.core_status.setTextFormat(Qt.PlainText)
        self.core_status.setWordWrap(True)
        core.add(self.core_status)
        layout.addWidget(core, 1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        actions.addWidget(ghost_button('关闭面板', self.close))
        self.core_action = primary_button('开始升级', self._toggle_core)
        self.core_action.setMinimumWidth(118)
        actions.addWidget(self.core_action)
        layout.addLayout(actions)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._render)
        self._render()
        fit_plugin_dialog(self, width=540, height=360)

    def _toggle_core(self):
        # Keep the command tied to what the button said when it was pressed.
        # A run can finish before the next refresh while "停止升级" is visible.
        if self._stop_action:
            self.service.stop_core()
        else:
            try:
                self.service.start_core(self.core_types.checkedId())
            except (OSError, RuntimeError, ValueError) as exc:
                self.core_status.setText(str(exc))
                return
        self._render()

    def _render(self):
        state = self.service.snapshot()
        status, active = self.service.power_snapshot()
        self.power_status.setText(f'● {status}')
        color = f'color: {PALETTE.success if active else PALETTE.text_2};'
        if self.power_status.styleSheet() != color:
            self.power_status.setStyleSheet(color)
        if state['busy']:
            self.core_types.button(state['core_type']).setChecked(True)
        for button in self.core_types.buttons():
            button.setEnabled(not state['busy'] and not state['closed'])
        selected = self.core_types.checkedId()
        status = state['status'] if selected == state['core_type'] else ''
        self.core_status.setText(status or f'待开始 · 当前选择：{CORE_TYPES[selected]}')
        self._stop_action = state['busy']
        action = '停止中…' if state['stopping'] else '停止升级' if state['busy'] else '开始升级'
        set_plugin_action(self.core_action, action, stopping=state['busy'])
        self.core_action.setEnabled(not state['stopping'] and not state['closed'])

    def showEvent(self, event):
        super().showEvent(event)
        self._render()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)


def open_workshop_window(context, parent=None):
    window = context.workshop_window
    if window is None:
        window = context.workshop_window = WorkshopWindow(context.workshop_service, parent)
    window.show()
    window.raise_()
    window.activateWindow()
    return window
