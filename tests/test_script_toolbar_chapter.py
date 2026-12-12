"""脚本页工具条的主线章节筛选。"""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace


def item(name, category):
    return SimpleNamespace(kind="script", name=name, category=category, path=Path(f"{name}.py"))


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM"), "需要离屏 Qt")
class ToolbarChapterTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication, QComboBox

        self.app = QApplication.instance() or QApplication([])
        self.combo = QComboBox

    def build(self, script_type, library):
        from macroflow.ui.qt.app import MainWindow

        stub = SimpleNamespace(
            script_type_combo=self.combo(),
            script_chapter_combo=self.combo(),
            task_kind="script",
            context=SimpleNamespace(library=library),
        )
        stub.script_type_combo.addItem("全部", "")
        stub.script_type_combo.addItem("主线", "mainline")
        stub.script_type_combo.addItem("挑战", "challenge")
        stub.script_type_combo.setCurrentIndex(stub.script_type_combo.findData(script_type))
        MainWindow._sync_script_chapter(stub)
        return stub

    def test_mainline_shows_chapters_from_the_library(self):
        library = [item("工业1", "mainline"), item("城市1", "mainline"),
                   item("泰坦实验室", "challenge")]
        stub = self.build("mainline", library)
        self.assertTrue(stub.script_chapter_combo.isEnabled())
        labels = [stub.script_chapter_combo.itemText(index)
                  for index in range(stub.script_chapter_combo.count())]
        self.assertEqual(labels, ["全部章节", "工业", "城市"])

    def test_other_types_disable_the_chapter_combo_in_place(self):
        """不隐藏、不清空位置：只禁用并显示占位，控件位置保持不变。"""
        library = [item("工业1", "mainline"), item("泰坦实验室", "challenge")]
        stub = self.build("challenge", library)
        self.assertFalse(stub.script_chapter_combo.isEnabled())
        self.assertEqual([stub.script_chapter_combo.itemText(0)], ["—"])
        self.assertEqual(stub.script_chapter_combo.currentData(), "")

    def test_control_positions_stay_when_the_type_changes(self):
        """切类型时章节控件只是禁用，位置不能跳，否则脚本下拉和按钮都跟着挪。"""
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QHBoxLayout, QWidget
        from macroflow.ui.qt.app import MainWindow

        library = [item("工业1", "mainline"), item("泰坦实验室", "challenge")]
        stub = SimpleNamespace(
            script_type_combo=self.combo(), script_chapter_combo=self.combo(),
            task_combo=self.combo(), task_kind="script",
            context=SimpleNamespace(library=library),
        )
        stub.script_type_combo.addItem("全部", "")
        stub.script_type_combo.addItem("主线", "mainline")
        stub.script_type_combo.addItem("挑战", "challenge")
        stub.task_combo.addItems(["脚本 A", "脚本 B"])
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        for widget in (stub.script_type_combo, stub.script_chapter_combo, stub.task_combo):
            row.addWidget(widget)
        container.resize(700, 40)
        container.show()
        self.app.processEvents()

        def positions():
            self.app.processEvents()
            return [widget.mapTo(container, QPoint(0, 0)).x() for widget in
                    (stub.script_type_combo, stub.script_chapter_combo, stub.task_combo)]

        stub.script_type_combo.setCurrentIndex(stub.script_type_combo.findData("mainline"))
        MainWindow._sync_script_chapter(stub)
        mainline_positions = positions()
        stub.script_type_combo.setCurrentIndex(stub.script_type_combo.findData("challenge"))
        MainWindow._sync_script_chapter(stub)
        self.assertEqual(positions(), mainline_positions)
        self.assertFalse(stub.script_chapter_combo.isEnabled())
        self.assertEqual(stub.script_chapter_combo.currentData(), "")

    def test_chapter_selection_is_kept_when_rebuilding(self):
        library = [item("工业1", "mainline"), item("城市1", "mainline")]
        stub = self.build("mainline", library)
        stub.script_chapter_combo.setCurrentIndex(stub.script_chapter_combo.findData("城市"))
        from macroflow.ui.qt.app import MainWindow

        MainWindow._sync_script_chapter(stub)
        self.assertEqual(stub.script_chapter_combo.currentData(), "城市")


if __name__ == "__main__":
    unittest.main()