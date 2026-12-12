import os
import subprocess
import sys
import textwrap
import unittest


class NavigationCategoryEditorTests(unittest.TestCase):
    def run_qt(self, body):
        setup = """
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from macroflow.services.actions import action_defaults
from macroflow.ui.qt import mojin_position_editor as module
app = QApplication([])
real_map_groups = module.navigation_map_groups
real_map_choices = module.navigation_maps_for_category
maps = ((47, '丧尸围城'), (109000, '摸金战场'), (100001, '工业区01'),
        (42, '双塔惊魂'), (921, '沙漠2025（用于验证长名称完整显示的地图条目）'), (100002, '工业区02'))
categories = ((None, '全部地图'), ('competitive', '竞技'), ('adventure', '冒险'),
              ('challenge', '挑战'), ('activity', '活动'), ('empty', '空类'))
groups = {'competitive': ((2, '爆破战'), (4, '特殊战'), (17, '幽灵变异')),
          'adventure': ((1, '工业区'),), 'challenge': ((1001, '丧尸围城'), (17, '幽灵变异')),
          'activity': ((68, '摸金战场2026'),), 'empty': ()}
children = {('competitive', 4): ((41, '特殊刀战'), (44, '手雷战'))}
choices = {('competitive', None): (maps[3], maps[4]), ('competitive', 2): (maps[4],),
           ('competitive', 4): (maps[3], maps[4]), ('competitive', 41): (maps[3],),
           ('competitive', 44): (maps[4],), ('competitive', 17): (maps[3],),
           ('adventure', None): (maps[2], maps[5]), ('adventure', 1): (maps[2], maps[5]),
           ('challenge', None): (maps[0], maps[3]), ('challenge', 1001): (maps[0],),
           ('challenge', 17): (maps[3],), ('activity', None): (maps[1],),
           ('activity', 68): (maps[1],), ('empty', None): ()}
def map_groups(category, parent_id=None):
    return groups[category] if parent_id is None else children.get((category, parent_id), ())
def choose(field, value):
    index = field.findData(value)
    assert index >= 0, (field.accessibleName(), value)
    field.setCurrentIndex(index)
def map_ids():
    return tuple(editor.map_field.itemData(i) for i in range(editor.map_field.count()))
action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47,
          'target': [10, 20, 30], 'node_target': 1,
          'engage_distance': 1200, 'aim_distance': 1800}
with (patch.object(module, 'NAVIGATION_MAPS', maps),
      patch.object(module, 'navigation_map_categories', return_value=categories),
      patch.object(module, 'navigation_map_groups', side_effect=map_groups),
      patch.object(module, 'navigation_maps_for_category', side_effect=lambda category, group_id=None: choices[category, group_id]),
      patch.object(module.MojinPositionEditor, '_load_map') as load):
    editor = module.MojinPositionEditor(action)
    editor._source_graph = ({1: (10, 20, 30)}, [])
    load.reset_mock()
"""
        code = textwrap.dedent(setup) + textwrap.indent(textwrap.dedent(body), '    ')
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-B', '-c', code],
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
            capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_browsing_every_level_preserves_saved_map_points_undo_and_pending_lookup(self):
        self.run_qt('''
            before = editor.value()
            editor._pending_lookup = editor._revision = 13
            editor._undo_points = ([[4, 5, 6]], ['7', '8', '9'])
            undo = editor._undo_points
            choose(editor.map_category_field, 'competitive')
            choose(editor.map_group_field, 4)
            for child in (41, 44, None):
                choose(editor.map_subgroup_field, child)
                expected = choices['competitive', child or 4]
                assert map_ids() == tuple(mid for mid, _ in expected)
                assert editor.value() == before
                assert editor.map_field.currentIndex() == -1
                assert editor.map_field.placeholderText() == editor.map_field.toolTip() == '丧尸围城（47）'
                assert editor._pending_lookup == editor._revision == 13
                assert editor._undo_points == undo
            for category in ('adventure', 'empty', 'challenge', None):
                choose(editor.map_category_field, category)
                expected = maps if category is None else choices[category, None]
                assert map_ids() == tuple(mid for mid, _ in expected)
                assert editor.value() == before
                assert editor._pending_lookup == editor._revision == 13
                assert editor._undo_points == undo
            assert editor.map_field.currentData() == 47
            load.assert_not_called()
            assert not editor.isVisible()
        ''')

    def test_category_resets_descendants_and_leaf_group_hides_submode_without_gap(self):
        self.run_qt('''
            choose(editor.map_category_field, 'competitive')
            choose(editor.map_group_field, 4)
            choose(editor.map_subgroup_field, 44)
            assert not editor.map_subgroup_field.parentWidget().isHidden()
            assert [field.width() for field in (editor.map_category_field, editor.map_group_field,
                    editor.map_subgroup_field, editor.map_field)] == [62, 84, 84, 110]
            choose(editor.map_category_field, 'adventure')
            assert editor.map_group_field.currentData() is None
            assert editor.map_subgroup_field.currentData() is None
            assert editor.map_subgroup_field.parentWidget().isHidden()
            choose(editor.map_group_field, 1)
            editor.resize(836, 380)
            editor.layout().activate()
            editor._controls.activate()
            for container in editor._map_selector_columns:
                container.layout().activate()
            positions = [field.mapTo(editor, field.rect().topLeft())
                         for field in (editor.map_category_field, editor.map_group_field, editor.map_field)]
            assert [field.width() for field in (editor.map_category_field, editor.map_group_field, editor.map_field)] == [72, 112, 164]
            assert len({point.y() for point in positions}) == 1
            assert positions[1].x() - positions[0].x() == 80, positions
            assert positions[2].x() - positions[1].x() == 120, positions
            assert map_ids() == (100001, 100002)
            choose(editor.map_category_field, 'empty')
            assert editor.map_group_field.count() == 1 and not editor.map_group_field.isEnabled()
            assert map_ids() == () and editor.value()['map_id'] == 47
            load.assert_not_called()
        ''')

    def test_explicit_map_choice_alone_clears_map_route_and_keeps_distances(self):
        self.run_qt('''
            choose(editor.map_category_field, 'challenge')
            choose(editor.map_group_field, 1001)
            editor._map_changed(editor.map_field.currentIndex())
            load.assert_not_called()
            choose(editor.map_group_field, 17)
            choose(editor.map_field, 42)
            value = editor.value()
            assert value['map_id'] == 42
            assert value['target'] == [] and value['node_target'] is None
            assert value['engage_distance'] == 1200 and value['aim_distance'] == 1800
            load.assert_called_once()
            choose(editor.map_category_field, None)
            assert editor.map_field.currentData() == 42
            assert editor.value() == value
        ''')

    def test_unknown_terminal_does_not_change_map_filters_or_selection(self):
        self.run_qt('''
            before = editor.value()
            choose(editor.map_category_field, 'competitive')
            choose(editor.map_group_field, 4)
            choose(editor.map_subgroup_field, 44)
            editor._pick_terminal(999999)
            assert editor.value() == before and map_ids() == (921,)
            assert editor.map_subgroup_field.currentData() == 44
            load.assert_not_called()
        ''')

    def test_actual_game_catalog_drives_chapters_modes_and_real_submodes(self):
        self.run_qt('''
            with (patch.object(module, 'navigation_map_groups', side_effect=real_map_groups),
                  patch.object(module, 'navigation_maps_for_category', side_effect=real_map_choices)):
                choose(editor.map_category_field, 'adventure')
                choose(editor.map_group_field, 1)
                assert 100001 in map_ids()
                assert editor.map_subgroup_field.parentWidget().isHidden()
                choose(editor.map_category_field, 'competitive')
                choose(editor.map_group_field, 4)
                assert tuple(editor.map_subgroup_field.itemData(i) for i in range(1, editor.map_subgroup_field.count())) == (41, 42, 43, 44, 45, 46)
                choose(editor.map_subgroup_field, 44)
                assert 921 in map_ids()
                choose(editor.map_group_field, 5)
                assert tuple(editor.map_subgroup_field.itemData(i) for i in range(1, editor.map_subgroup_field.count())) == (51, 52, 53)
                choose(editor.map_subgroup_field, 51)
                assert 49 in map_ids()
                choose(editor.map_category_field, 'challenge')
                choose(editor.map_group_field, 17)
                assert set(map_ids()) == {42, 46}
                assert editor.map_subgroup_field.parentWidget().isHidden()
                assert editor.value()['map_id'] == 47
            load.assert_not_called()
        ''')

    def test_default_filter_text_fits_without_shortening_the_popup_items(self):
        self.run_qt('''
            from PySide6.QtWidgets import QStyleOptionComboBox
            from macroflow.ui.qt.controls import _combo_closed_text, _combo_field_width
            from macroflow.ui.qt.theme import apply_theme

            apply_theme(app)
            def check(field, short, full):
                field.ensurePolished()
                option = QStyleOptionComboBox()
                field.initStyleOption(option)
                assert _combo_closed_text(field) == short and field.itemText(0) == full
                assert field.toolTip() == full
                assert field.fontMetrics().horizontalAdvance(short) <= _combo_field_width(field, option)
            check(editor.map_category_field, '全部', '全部地图')
            choose(editor.map_category_field, 'challenge')
            check(editor.map_group_field, '不限', '全部模式 / 章节')
            choose(editor.map_category_field, 'competitive')
            choose(editor.map_group_field, 4)
            check(editor.map_subgroup_field, '不限', '全部子模式')
            assert not editor.isVisible()
        ''')

    def test_large_map_popup_is_measured_once_per_refresh(self):
        self.run_qt('''
            from macroflow.ui.qt import controls

            catalogue = maps + tuple((200000 + index, f'地图 {index}') for index in range(321))
            observed = []
            fit_popup = controls._fit_combo_popup

            def fit(field):
                if field.accessibleName() == '地图':
                    observed.append(field.count())
                fit_popup(field)

            with (patch.object(module, 'NAVIGATION_MAPS', catalogue),
                  patch.object(module, '_fit_combo_popup', side_effect=fit),
                  patch.object(controls, '_fit_combo_popup', side_effect=fit)):
                large = module.MojinPositionEditor(action)
                large._source_graph = editor._source_graph
                assert observed == [327], observed
                assert large.value() == editor.value()
                choose(large.map_category_field, 'competitive')
                choose(large.map_category_field, None)
                assert observed == [327, 2, 327], observed
                assert large.map_field.currentData() == 47
                assert not large.isVisible()
        ''')

    def test_long_names_have_complete_item_and_field_tooltips_and_wide_popup(self):
        self.run_qt('''
            choose(editor.map_category_field, 'competitive')
            choose(editor.map_group_field, 4)
            choose(editor.map_subgroup_field, 44)
            choose(editor.map_field, 921)
            field = editor.map_field
            label = maps[4][1] + '（921）'
            assert field.toolTip() == label
            assert field.itemData(0, Qt.ToolTipRole) == label
            assert field.view().minimumWidth() >= field.fontMetrics().horizontalAdvance(label) + 32
            assert field.view().textElideMode() == Qt.ElideNone
            assert field.width() == 110
            assert editor.map_subgroup_field.toolTip() == '手雷战'
            assert editor.map_subgroup_field.itemData(editor.map_subgroup_field.currentIndex(), Qt.ToolTipRole) == '手雷战'
        ''')
