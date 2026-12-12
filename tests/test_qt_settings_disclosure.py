"""Settings groups use tabs with reachable configuration controls."""
import unittest

from PySide6.QtWidgets import QApplication, QPushButton

from macroflow.core import storage
from macroflow.execution.ssjj_coordinate_recording import CoordinateRecorder
from macroflow.ui.qt.pages.settings import SettingsPage


class _Context:
    def __init__(self, bindings):
        self.settings = {"hotkey_scripts": bindings}
        self.hotkey_bindings = bindings
        self.library = []
        self.bound_window = None
        self.bound_title = ""
        self.coordinate_recorder = CoordinateRecorder(storage.SCRIPTS_DIR / '坐标记录')

        class _Signal:
            def connect(self, *_args):
                return None

        self.hotkeysChanged = self.scriptChanged = self.libraryChanged = _Signal()
        self.bindingChanged = _Signal()
        self.coordinateRecordingChanged = _Signal()

    def toggle_coordinate_recording(self):
        self.coordinate_recorder.toggle()

    def save_settings(self):
        return None


class SettingsDisclosureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_hotkey_list_is_visible_in_its_tab(self):
        page = SettingsPage(_Context([
            {"key": "J", "script": "A.json", "enabled": False},
            {"key": "K", "script": "B.json", "enabled": True},
        ]))
        self.assertEqual(page.hotkey_table.item(0, 0).text(), 'J')
        self.assertEqual(page.hotkey_table.item(0, 1).text(), 'A')
        self.assertEqual(page.hotkey_table.item(0, 2).text(), '禁用')
        self.assertEqual(page.hotkey_table.item(1, 1).text(), 'B')
        self.assertEqual(page.hotkey_table.item(1, 2).text(), '启用')
        page.categories.navigation.setCurrentRow(3)
        self.assertTrue(page.hotkey_table.isVisibleTo(page))

    def test_resolution_style_dialog_is_reachable_from_window_settings(self):
        page = SettingsPage(_Context([]))
        page.categories.navigation.setCurrentRow(2)
        button = next(button for button in page.categories.stack.currentWidget().findChildren(QPushButton)
                      if button.text() == '设置分辨率样式')
        self.assertTrue(button.isVisibleTo(page))

    def test_empty_hotkeys_keep_the_table_available(self):
        page = SettingsPage(_Context([]))
        self.assertEqual(page.hotkey_table.rowCount(), 0)
        page.categories.navigation.setCurrentRow(3)
        self.assertTrue(page.hotkey_table.isVisibleTo(page))


if __name__ == "__main__":
    unittest.main()
