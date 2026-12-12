"""Status/history rendering is verified without creating Qt applications."""
import unittest

from macroflow.ui.qt.homeland_status import history_rows, recipe_status_text, chest_status_text


class HomelandStatusTests(unittest.TestCase):
    def test_each_recipe_has_its_own_countdown_and_confirmed_claim_count(self):
        text = recipe_status_text({'slot': 2, 'recipe_id': 113, 'name': '穿梭机',
            'phase': 'making', 'next_action_in': 123, 'last_claimed_at': 1800000000,
            'cycles': 4, 'ready_at': 1800003600, 'status': ''})
        self.assertIn('制作中', text)
        self.assertIn('00:02:03', text)
        self.assertIn('累计 4 次', text)
        self.assertIn('成功', text)

    def test_failed_history_never_looks_like_a_successful_claim(self):
        rows = history_rows([{'kind': 'failed', 'at': 1800000000, 'recipe_id': 113,
                              'detail': '服务器拒绝，错误码 5'}], {113: {'name': '配方'}})
        self.assertEqual(rows[0][2:], ('停止', '服务器拒绝，错误码 5'))
        self.assertIn('#113 配方', rows[0][1])

    def test_chest_status_includes_last_success_next_claim_and_history_columns(self):
        text = chest_status_text({'phase': 'making', 'status': '探索中',
            'next_action_in': 60, 'last_claimed_at': None, 'cycles': 0,
            'ready_at': 1800003600})
        self.assertIn('00:01:00', text)
        self.assertIn('尚无成功领取', text)
        self.assertEqual(len(history_rows([{'kind': 'claimed', 'at': 1800000000}], chest=True)[0]), 3)
