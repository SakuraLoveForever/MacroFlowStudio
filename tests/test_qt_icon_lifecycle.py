"""The native app icon only needs Qt Widgets after startup."""
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication, QStyle

from macroflow.ui.qt import theme


class IconLifecycleTests(unittest.TestCase):
    def test_core_only_application_has_empty_icon(self):
        with patch.object(QApplication, 'instance', return_value=None):
            self.assertTrue(theme.app_icon().isNull())

    def test_app_icon_uses_native_style_when_gui_is_available(self):
        app = MagicMock(spec=QApplication)
        with patch.object(QApplication, 'instance', return_value=app):
            self.assertIs(theme.app_icon(), app.style().standardIcon.return_value)
        app.style().standardIcon.assert_called_once_with(QStyle.SP_ComputerIcon)
