"""Tabbed chooser for actions that can be inserted into an editor."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QTabWidget, QVBoxLayout, QWidget,
)

from .theme import PALETTE
from .widgets import primary_button


@dataclass(frozen=True)
class ActionChoice:
    kind: str
    label: str
    icon: str
    script_path: str = ""


class _ActionButton(QPushButton):
    doubleClicked = Signal()

    def __init__(self, choice: ActionChoice) -> None:
        super().__init__(f"{choice.icon}  {choice.label.replace('&', '&&')}")
        self.choice = choice
        self.setObjectName("ActionChoice")
        self.setAccessibleName(choice.label)
        if choice.script_path:
            self.setToolTip(choice.script_path)
        self.setCursor(Qt.PointingHandCursor)
        self.setCheckable(True)
        self.setAutoDefault(False)
        self.setMinimumHeight(36)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            event.accept()
            self.doubleClicked.emit()
        else:
            super().mouseDoubleClickEvent(event)


class ActionPicker(QDialog):
    def __init__(self, categories: dict[str, list[ActionChoice]], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加动作")
        self.resize(704, 410)
        self.setStyleSheet(f"""
            QPushButton#ActionChoice {{
                text-align: left;
                padding-left: 9px;
                background: {PALETTE.surface_alt};
            }}
            QPushButton#ActionChoice:hover {{background: {PALETTE.surface_hover};}}
            QPushButton#ActionChoice:checked {{
                background: {PALETTE.accent_soft};
                border-color: {PALETTE.accent};
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(8)
        tabs = QTabWidget()
        tabs.tabBar().setAccessibleName("动作分类")
        layout.addWidget(tabs, 1)
        self._buttons = QButtonGroup(self)
        for category, choices in categories.items():
            body = QWidget()
            grid = QGridLayout(body)
            grid.setContentsMargins(8, 8, 8, 8)
            grid.setSpacing(6)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            for index, choice in enumerate(choices):
                button = _ActionButton(choice)
                button.doubleClicked.connect(lambda button=button: self._activate(button))
                self._buttons.addButton(button)
                grid.addWidget(button, index // 2, index % 2)
            grid.setRowStretch((len(choices) + 1) // 2, 1)
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(body)
            tabs.addTab(scroll, category)

        separator = QFrame()
        separator.setObjectName("DialogSeparator")
        separator.setFixedHeight(1)
        layout.addWidget(separator)
        footer = QHBoxLayout()
        self._status = QLabel()
        self._status.setObjectName("Muted")
        self._status.setTextFormat(Qt.PlainText)
        footer.addWidget(self._status, 1)
        self._confirm = primary_button("继续", self.accept)
        self._confirm.setDefault(True)
        footer.addWidget(self._confirm)
        layout.addLayout(footer)
        self._buttons.buttonClicked.connect(self._update_footer)
        tabs.currentChanged.connect(self._clear_selection)
        self._update_footer()

    def choice(self) -> ActionChoice | None:
        button = self._buttons.checkedButton()
        return button.choice if button is not None else None

    def _activate(self, button: _ActionButton) -> None:
        button.setChecked(True)
        self.accept()

    def _clear_selection(self) -> None:
        button = self._buttons.checkedButton()
        if button is not None:
            self._buttons.setExclusive(False)
            button.setChecked(False)
            self._buttons.setExclusive(True)
        self._update_footer()

    def _update_footer(self) -> None:
        choice = self.choice()
        self._status.setText(choice.label if choice else "请选择一个动作")
        label = ("插入动作" if choice.script_path else "设置动作") if choice else "继续"
        self._confirm.setText(label)
        self._confirm.setAccessibleName(label)
        self._confirm.setEnabled(choice is not None)
