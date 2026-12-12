"""Shared settings presentation for plugin windows."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

from .dialog import fit_dialog, prepare_dialog


def plugin_scroll(*, spacing=10):
    body = QWidget()
    layout = QVBoxLayout(body)
    layout.setContentsMargins(0, 5, 0, 0)
    layout.setSpacing(spacing)
    scroll = QScrollArea()
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidgetResizable(True)
    scroll.setWidget(body)
    return scroll, layout


def plugin_page(tabs, title, *, spacing=10):
    scroll, layout = plugin_scroll(spacing=spacing)
    tabs.addTab(scroll, title)
    return layout


def set_plugin_action(button, text, *, stopping):
    button.setText(text)
    button.setAccessibleName(text)
    role = 'Danger' if stopping else 'Primary'
    if button.objectName() != role:
        button.setObjectName(role)
        button.style().unpolish(button)
        button.style().polish(button)


def fit_plugin_dialog(dialog, *, width, height=None, focus=True):
    prepare_dialog(dialog)
    dialog.layout().setSpacing(12)
    fit_dialog(dialog, width=width, height=height, focus=focus)
