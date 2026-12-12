"""Chapter selection behavior without starting Qt or constructing any widget."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt
from macroflow.ui.qt.workflow_editor import AdventureRoomFields


class Item:
    def __init__(self, parent, labels):
        self.labels, self.children, self.values = labels, [], {}
        self.state = Qt.Unchecked
        self._parent = parent if isinstance(parent, Item) else None
        parent.children.append(self)
    def setData(self, column, role, value): self.values[column, role] = value
    def data(self, column, role): return self.values.get((column, role))
    def flags(self): return Qt.ItemIsEnabled
    def setFlags(self, _): pass
    def setCheckState(self, _, value): self.state = value
    def checkState(self, _): return self.state
    def childCount(self): return len(self.children)
    def child(self, index): return self.children[index]
    def parent(self): return self._parent
    def setExpanded(self, value): self.expanded = value
    def setText(self, column, value): self.labels[column] = value
    def text(self, column): return self.labels[column]


class Tree:
    def __init__(self):
        self.children = []
        self.itemChanged = Mock()
    def topLevelItemCount(self): return len(self.children)
    def topLevelItem(self, index): return self.children[index]
    def blockSignals(self, _): return False


class AdventureTreeSelectionTests(unittest.TestCase):
    def fields(self, difficulty_ids=None):
        tree = Tree()
        fields = SimpleNamespace(chapter_list=tree,
                                 chapter_sort_combo=SimpleNamespace(currentData=lambda: 'desc'))
        for name in ('chapter_ids', 'difficulty_ids', '_chapter_item_changed', '_check_all',
                     'update_level_quotas'):
            if hasattr(AdventureRoomFields, name):
                setattr(fields, name, getattr(AdventureRoomFields, name).__get__(fields))
        catalog = {'chapters': [{'id': 2, 'name': '古堡'}, {'id': 1, 'name': '工业区'}],
                   'difficulties': {
                       '12': dict(id=12, chapter_id=1, level_id=2, name='工业区02',
                                  difficulty_type=1, difficulty_name='普通', challenge_type=0),
                       '11': dict(id=11, chapter_id=1, level_id=1, name='工业区01',
                                  difficulty_type=6, difficulty_name='专家', challenge_type=11),
                       '13': dict(id=13, chapter_id=1, level_id=1, name='工业区01',
                                  difficulty_type=1, difficulty_name='普通', challenge_type=0),
                       '21': dict(id=21, chapter_id=2, level_id=1, name='古堡01',
                                  difficulty_type=2, difficulty_name='困难', challenge_type=21),
                   }}
        with patch('macroflow.execution.adventure_rooms.load_catalog', return_value=catalog), \
                patch('macroflow.ui.qt.workflow_editor.QTreeWidgetItem', Item, create=True):
            AdventureRoomFields._fill_chapters(fields, [1], difficulty_ids)
        return fields

    def test_chapters_start_collapsed_with_every_selected_chapter_child_checked(self):
        fields = self.fields()
        self.assertEqual(fields.chapter_ids(), [1])
        self.assertEqual(set(fields.difficulty_ids()), {11, 12, 13})
        chapter = next(item for item in fields.chapter_list.children if item.data(0, Qt.UserRole) == 1)
        self.assertEqual([chapter.child(i).text(0) for i in range(chapter.childCount())],
                         ['工业区01', '工业区02'])
        self.assertTrue(all(not item.expanded for item in fields.chapter_list.children))

    def test_saved_difficulty_selection_checks_its_entire_stage(self):
        fields = self.fields([13])
        chapter = next(item for item in fields.chapter_list.children if item.data(0, Qt.UserRole) == 1)
        self.assertEqual(chapter.checkState(0), Qt.PartiallyChecked)
        self.assertEqual(chapter.child(0).checkState(0), Qt.Checked)
        self.assertEqual(chapter.child(1).checkState(0), Qt.Unchecked)
        self.assertEqual(set(fields.difficulty_ids()), {11, 13})

    def test_unchecking_one_child_gives_chapter_a_partial_selection(self):
        fields = self.fields()
        chapter = next(item for item in fields.chapter_list.children if item.data(0, Qt.UserRole) == 1)
        chapter.child(0).setCheckState(0, Qt.Unchecked)
        fields._chapter_item_changed(chapter.child(0), 0)
        self.assertEqual(chapter.checkState(0), Qt.PartiallyChecked)
        self.assertEqual(fields.difficulty_ids(), [12])
        chapter.setCheckState(0, Qt.Checked)
        fields._chapter_item_changed(chapter, 0)
        self.assertEqual(set(fields.difficulty_ids()), {11, 12, 13})

    def test_remaining_quota_keeps_unknown_distinct_from_unlimited(self):
        fields = self.fields()
        fields.update_level_quotas([
            {'difficulty_id': 11, 'remaining': 4, 'maximum': 10, 'unlimited': False},
            {'difficulty_id': 12, 'remaining': None, 'maximum': None, 'unlimited': True},
            {'difficulty_id': 13, 'remaining': None, 'maximum': None, 'unlimited': True}])
        first, second = sorted(fields.chapter_list.children, key=lambda item: item.data(0, Qt.UserRole))
        self.assertEqual(first.child(0).text(1), '4 / 10')
        self.assertEqual(first.child(1).text(1), '不限次数')
        self.assertEqual(second.child(0).text(1), '待同步')

    def test_select_all_checks_every_leaf_without_expanding_chapters(self):
        fields = self.fields()
        fields._check_all(True)
        self.assertEqual(set(fields.difficulty_ids()), {11, 12, 13, 21})
        self.assertTrue(all(not item.expanded for item in fields.chapter_list.children))
        fields.chapter_list.itemChanged.emit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
