"""Native Qt layout contracts; no QApplication, QWidget or window is created."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PySide6.QtWidgets import QFormLayout, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from macroflow.ui.qt.widgets.common import Card


class CardContentTests(unittest.TestCase):
    def test_rows_and_forms_are_added_as_layouts_with_native_qt_overloads(self):
        for layout_type in (QHBoxLayout, QVBoxLayout, QFormLayout, QGridLayout):
            with self.subTest(layout=layout_type.__name__):
                body = QVBoxLayout()
                row = layout_type()
                card = SimpleNamespace(body_layout=body)
                self.assertIs(Card.add(card, row, 2), row)
                self.assertEqual(body.count(), 1)
                self.assertIs(body.itemAt(0).layout(), row)
                self.assertEqual(body.stretch(0), 2)

    def test_widget_path_keeps_add_widget_and_return_value(self):
        body = Mock(spec=QVBoxLayout)
        widget = Mock(spec=QWidget)
        self.assertIs(Card.add(SimpleNamespace(body_layout=body), widget, 1), widget)
        body.addWidget.assert_called_once_with(widget, 1)
        body.addLayout.assert_not_called()
