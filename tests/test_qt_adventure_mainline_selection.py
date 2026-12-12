"""Chapter and stage control tests with stand-in tables and no Qt windows."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt

from macroflow.services.adventure_mainline_selection import MainlineSelection
from macroflow.ui.qt.adventure_mainline_selection import MainlineSelectionFields


class Item:
    def __init__(self, label):
        self.label = label
        self.check_state = Qt.Unchecked
        self.value = None
        self.row_index = -1
        self.column_index = -1

    def flags(self):
        return Qt.ItemIsEnabled | Qt.ItemIsEditable

    def setFlags(self, flags):
        self.item_flags = flags

    def setData(self, role, value):
        self.value = value

    def data(self, role):
        return self.value

    def setCheckState(self, state):
        self.check_state = state

    def checkState(self):
        return self.check_state

    def setText(self, label):
        self.label = label

    def row(self):
        return self.row_index

    def column(self):
        return self.column_index


class Table:
    def __init__(self):
        self.items = {}
        self.headers = [Item(''), Item('')]
        self.current_row = 0

    def item(self, row, column):
        return self.items.get((row, column))

    def setItem(self, row, column, item):
        item.row_index = row
        item.column_index = column
        self.items[row, column] = item

    def currentRow(self):
        return self.current_row

    def clearContents(self):
        self.items.clear()

    def setRowCount(self, count):
        self.rows = count

    def horizontalHeaderItem(self, column):
        return self.headers[column]


class MainlineSelectionFieldsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch(
            'macroflow.ui.qt.adventure_mainline_selection.QTableWidgetItem', Item))
        self.enterContext(patch(
            'macroflow.ui.qt.adventure_mainline_selection.QSignalBlocker', lambda _: nullcontext()))
        self.selection = MainlineSelection(selected_level_ids=[1, 12])
        self.fields = SimpleNamespace(
            _selection=self.selection, _chapters=Table(), _stages=Table(), _summary=Mock(),
            _chapter_rows={chapter.id: row for row, chapter in enumerate(self.selection.chapters)},
        )
        for name in ('_show_chapter', '_update_chapter', '_update_summary', 'selected_level_ids'):
            setattr(self.fields, name, getattr(MainlineSelectionFields, name).__get__(self.fields))
        for row, chapter in enumerate(self.selection.chapters):
            self.fields._chapters.setItem(row, 0, Item(chapter.name))
            self.fields._chapters.setItem(row, 1, Item(''))
            self.fields._update_chapter(row)
        self.fields._show_chapter(0)

    def test_chapter_grid_restores_state_and_switches_without_clearing_other_chapters(self):
        first_chapter = self.selection.chapters[0]
        self.assertEqual(self.fields._chapters.item(0, 0).checkState(), Qt.PartiallyChecked)
        self.assertEqual(self.fields._chapters.item(0, 1).label, '1/11')
        self.assertEqual(self.fields._stages.headers[0].label, first_chapter.name + '关卡')
        self.assertEqual(self.fields._stages.item(0, 0).label, first_chapter.stages[0].name)
        self.assertEqual(self.fields._stages.item(0, 1).label, first_chapter.stages[6].name)
        self.assertEqual(self.fields._stages.item(0, 0).checkState(), Qt.Checked)
        self.assertIsNone(self.fields._stages.item(5, 1))

        self.fields._chapters.current_row = 1
        self.fields._show_chapter(1)

        self.assertEqual(self.fields._stages.item(0, 0).label, self.selection.chapters[1].stages[0].name)
        self.assertEqual(self.fields._stages.item(0, 0).checkState(), Qt.Checked)
        self.assertEqual(self.fields.selected_level_ids(), (1, 12))

    def test_checking_partial_chapter_selects_all_and_one_stage_restores_partial_state(self):
        chapter = self.fields._chapters.item(0, 0)
        chapter.setCheckState(Qt.Checked)
        MainlineSelectionFields._chapter_changed(self.fields, chapter)
        self.assertEqual(self.fields.selected_level_ids(), tuple(range(1, 13)))
        self.assertEqual(self.fields._chapters.item(0, 1).label, '11/11')
        self.assertTrue(all(item.checkState() == Qt.Checked for item in self.fields._stages.items.values()))
        self.fields._summary.setText.assert_called_with('已选 2 章 · 12 关')

        first_stage = self.fields._stages.item(0, 0)
        first_stage.setCheckState(Qt.Unchecked)
        MainlineSelectionFields._stage_changed(self.fields, first_stage)
        self.assertEqual(chapter.checkState(), Qt.PartiallyChecked)
        self.assertEqual(self.fields._chapters.item(0, 1).label, '10/11')
        self.assertEqual(self.fields.selected_level_ids(), tuple(range(2, 13)))
        self.fields._summary.setText.assert_called_with('已选 2 章 · 11 关')

        chapter.setCheckState(Qt.Unchecked)
        MainlineSelectionFields._chapter_changed(self.fields, chapter)
        self.assertEqual(self.fields.selected_level_ids(), (12,))
        self.assertEqual(self.fields._chapters.item(0, 1).label, '0/11')
        self.fields._summary.setText.assert_called_with('已选 1 章 · 1 关')

    def test_chapter_count_cells_do_not_change_selection(self):
        MainlineSelectionFields._chapter_changed(self.fields, self.fields._chapters.item(0, 1))

        self.assertEqual(self.fields.selected_level_ids(), (1, 12))
