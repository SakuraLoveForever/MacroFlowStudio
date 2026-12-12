import unittest

from macroflow.execution import ssjj_rift_catalog as catalog
from macroflow.execution.ssjj_rift_catalog import CHALLENGE_LIMIT, CHAPTER_ID, STAGES, select_stages


class RiftCatalogTests(unittest.TestCase):
    def test_dragon_stage_order_and_chapter_settings(self):
        dragon = catalog.CHAPTER_STAGES[12110]
        self.assertEqual([stage.map_id for stage in dragon], [121106, 121101, 121107, 121105, 121104, 121103])
        self.assertEqual([stage.challenge_limit for stage in dragon], [5] * 6)
        self.assertEqual(len(catalog.rift_run_selection({})[0]), 12)
        choices = {'chapters': {'12600': {'enabled': False, 'difficulty_ids': [1260061], 'stay_minutes': 5},
                                          '12110': {'enabled': True, 'difficulty_ids': [1211031, 1211061],
                                          'stay_minutes': 17}}}
        self.assertEqual(catalog.rift_run_selection(choices), ([1211061, 1211031], {12600: 5, 12110: 17}))
        choices['chapters']['12110']['enabled'] = False
        with self.assertRaisesRegex(ValueError, '启用'):
            catalog.rift_run_selection(choices)

    def test_invalid_and_absent_chapter_waits_default_independently(self):
        preferences = {'chapters': {'12600': {'stay_minutes': True}}, 'stay_minutes': 18}
        self.assertEqual(catalog.rift_chapter_minutes(preferences), {12600: 15, 12110: 15})

    def test_base_stages_use_game_order_and_exact_prerequisites(self):
        self.assertEqual(CHAPTER_ID, 12600)
        self.assertEqual(CHALLENGE_LIMIT, 10)
        self.assertEqual([(stage.map_id, stage.difficulty_id, stage.name, stage.prerequisite_ids)
                          for stage in catalog.CHAPTER_STAGES[CHAPTER_ID]], [
            (126001, 1260011, '能源核心', ()),
            (126002, 1260021, '通讯室', (1260011,)),
            (126003, 1260031, '货仓', (1260021,)),
            (126004, 1260041, '中控室', (1260031,)),
            (126005, 1260051, '机库', (1260041,)),
            (126006, 1260061, '舰长室', (1260041,)),
        ])
        self.assertEqual([stage.quota_id for stage in STAGES], [stage.map_id for stage in STAGES])

    def test_select_deduplicates_base_ids_in_priority_order(self):
        self.assertEqual(select_stages(), STAGES)
        self.assertEqual(select_stages([1260061, 1260031, 1260061]), (STAGES[2], STAGES[5]))

    def test_select_rejects_empty_unknown_and_non_base_ids(self):
        for selected in ([], [0], [126002], [1260021, 1260121], [True], [1260021.0], ['1260021'], 1260021):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                select_stages(selected)


if __name__ == '__main__':
    unittest.main()
