"""An always-open titled card: the header is text, never a control."""
from PySide6.QtWidgets import QWidget

from .common import Card


class Disclosure(Card):
    def __init__(self, title: str, content: QWidget, parent=None):
        super().__init__(title, parent=parent)
        self._title = title
        self.content = content
        self.add(content)

    def set_summary(self, summary: str) -> None:
        self.title_label.setText(f"{self._title}　{summary}" if summary else self._title)
