"""Offline selection checks for classic adventure mainline sweeps."""
import unittest

from macroflow.services.adventure_mainline_selection import MainlineSelection


def stage(chapter_id, level_id, difficulty_id, kind=6):
    return {
        'chapter_id': chapter_id, 'level_id': level_id, 'id': difficulty_id,
        'name': f'关卡 {level_id}', 'difficulty_type': kind,
    }


def catalog():
    return {
        'chapters': [
            {'id': 3, 'name': '第一章', 'map_type': 1, 'level_ids': [12, 11, 31, 98, 97]},
            {'id': 2, 'name': '第二章', 'map_type': 1, 'level_ids': [31]},
            {'id': 1, 'name': '新纪主线', 'map_type': 27, 'level_ids': [41]},
            {'id': 4, 'name': '无专家关卡', 'map_type': 1, 'level_ids': [51]},
        ],
        'difficulties': {
            str(row['id']): row for row in (
                stage(3, 11, 116), stage(2, 31, 316), stage(3, 12, 126),
                stage(3, 98, 983, 3), stage(1, 41, 416), stage(4, 51, 513, 3),
            )
        },
    }


class MainlineSelectionTests(unittest.TestCase):
    def test_shipped_classic_catalog_has_eight_chapters_and_85_unique_stages(self):
        selection = MainlineSelection()
        self.assertEqual([chapter.id for chapter in selection.chapters], list(range(1, 9)))
        stages = [stage for chapter in selection.chapters for stage in chapter.stages]
        self.assertEqual(len(stages), 85)
        self.assertEqual(len({stage.id for stage in stages}), 85)
        self.assertEqual(len({stage.difficulty_id for stage in stages}), 85)

    def test_uses_catalog_order_and_excludes_foreign_missing_and_non_expert_entries(self):
        selection = MainlineSelection(catalog())
        self.assertEqual(
            [(chapter.id, chapter.name, [(stage.id, stage.name, stage.difficulty_id) for stage in chapter.stages])
             for chapter in selection.chapters],
            [(3, '第一章', [(12, '关卡 12', 126), (11, '关卡 11', 116)]),
             (2, '第二章', [(31, '关卡 31', 316)])],
        )

    def test_chapter_selection_updates_partial_state_and_other_chapters_stay_independent(self):
        selection = MainlineSelection(catalog())
        self.assertEqual(selection.chapter_count(3), (0, 2))
        self.assertEqual(selection.selected_level_ids(), ())
        selection.set_chapter(2, True)
        selection.set_chapter(3, True)
        self.assertEqual(selection.chapter_count(3), (2, 2))
        self.assertTrue(selection.is_stage_selected(3, 12))
        self.assertTrue(selection.is_stage_selected(3, 11))
        self.assertEqual(selection.selected_level_ids(), (12, 11, 31))

        selection.set_stage(3, 12, False)
        self.assertEqual(selection.chapter_count(3), (1, 2))
        self.assertFalse(selection.is_stage_selected(3, 12))
        self.assertEqual(selection.selected_level_ids(), (11, 31))
        selection.set_chapter(3, True)
        self.assertEqual(selection.selected_level_ids(), (12, 11, 31))

        selection.set_chapter(3, False)
        self.assertEqual(selection.chapter_count(3), (0, 2))
        self.assertEqual(selection.chapter_count(2), (1, 1))
        self.assertEqual(selection.selected_level_ids(), (31,))
        selection.set_stage(3, 12, True)
        self.assertEqual(selection.selected_level_ids(), (12, 31))

    def test_restores_valid_ids_once_in_catalog_order_and_ignores_foreign_selections(self):
        selection = MainlineSelection(catalog(), selected_level_ids=[31, 98, 41, 11, 31])
        selection.set_stage(3, 31, False)
        selection.set_stage(2, 12, True)
        self.assertFalse(selection.is_stage_selected(3, 31))
        self.assertEqual(selection.selected_level_ids(), (11, 31))
