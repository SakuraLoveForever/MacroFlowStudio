"""Offline workbench extraction from static game tables only."""
import unittest

from tools.extract_homeland_workbench import extract_catalog


class HomelandCatalogTests(unittest.TestCase):
    def tables(self):
        return {
            'homeland_formula': {'113': {'id': 113, 'dec': '等级1解锁', 'coolDownId': 113,
                'packId': 131395, 'inputItems': [{'type': 0, 'tid': 5, 'amount': 300000}]}},
            'game_cool_down_info': {'113': {'id': 113, 'group': 113, 'cooldown': 3600000}},
            'shop_pack': {'131395': {'id': 131395, 'packName': '穿梭机制造礼包 * 2',
                'items': [{'type': 3, 'tid': 7, 'num': 2}]}},
            'shop_item': {'7': {'id': 7, 'name': '穿梭机'}},
            'rpg_money': {'5': {'id': 5, 'name': '金币'}},
        }

    def test_recipe_includes_server_cooldown_group_cost_and_output(self):
        recipe = extract_catalog(self.tables())[0]
        self.assertEqual(recipe['id'], 113)
        self.assertEqual(recipe['name'], '穿梭机制造礼包 * 2')
        self.assertEqual(recipe['duration_ms'], 3600000)
        self.assertEqual(recipe['cooldown_group'], 113)
        self.assertEqual(recipe['materials'], [{'type': 0, 'tid': 5, 'amount': 300000, 'name': '金币'}])
        self.assertEqual(recipe['rewards'], [{'type': 3, 'tid': 7, 'num': 2, 'name': '穿梭机'}])

    def test_missing_duration_or_name_fails_instead_of_inventing_a_recipe(self):
        for table in ('game_cool_down_info', 'shop_pack', 'shop_item', 'rpg_money'):
            with self.subTest(table=table), self.assertRaises((KeyError, ValueError)):
                tables = self.tables()
                tables[table] = {}
                extract_catalog(tables)
