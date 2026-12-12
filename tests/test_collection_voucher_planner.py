"""Offline allocation tests: no client, game connection, Qt, or inventory writes."""
import unittest

from macroflow.core.collection_voucher_planner import load_catalog, next_action


def recipe(fid, target, source, amount, tier, order, *, root=100, chapter=1):
    return dict(favorite_id=fid, target_tid=target, input_tid=source, input_amount=amount,
                recipe_id=300000 + fid, tier_order=tier, order=order, root_tid=root,
                chapter_id=chapter, chapter_order=chapter, starts_at=0, ends_at=100)


SHARED = [recipe(1, 1, 100, 10, 1, 1), recipe(2, 2, 100, 10, 1, 2),
          recipe(3, 3, 1, 5, 2, 1), recipe(4, 4, 2, 5, 2, 2)]


class CollectionVoucherPlannerTests(unittest.TestCase):
    def test_historical_catalog_has_four_seven_item_northern_tiers(self):
        rows = load_catalog()
        self.assertEqual(len(rows), 576)
        north = [row for row in rows if row['chapter'] == '北域雪国']
        self.assertEqual(len(north), 28)
        self.assertEqual({row['root_tid'] for row in north}, {45129})
        for tier in range(1, 5):
            self.assertEqual(sum(row['tier_order'] == tier for row in north), 7)
        self.assertEqual([next(row['tier'] for row in north if row['tier_order'] == tier)
                          for tier in range(1, 5)],
                         ['北域雪国专家凭证', '北域雪国猎手凭证', '北域雪国战神凭证', '北域雪国传说凭证'])

    def test_shared_root_composes_one_then_activates_before_next_stage(self):
        action = next_action(SHARED, set(), {100: 1000}, now=1)
        self.assertEqual((action['kind'], action['recipe']['favorite_id'], action['count']),
                         ('compose', 1, 1))
        action = next_action(SHARED, set(), {1: 1, 100: 1000}, now=1)
        self.assertEqual((action['kind'], action['recipe']['favorite_id']), ('activate', 1))
        action = next_action(SHARED, {1}, {1: 99, 100: 1000}, now=1)
        self.assertEqual(action['recipe']['favorite_id'], 2)

    def test_screenshot_progress_finishes_missing_third_tier_before_fourth(self):
        rows = [row for row in load_catalog() if row['chapter'] == '北域雪国']
        active = {row['favorite_id'] for row in rows if row['tier_order'] < 3}
        third = [row for row in rows if row['tier_order'] == 3]
        active.update(row['favorite_id'] for row in third[:6])
        last = third[-1]
        action = next_action(rows, active, {45129: 100000}, now=1800000000)
        self.assertEqual((action['kind'], action['recipe']['favorite_id']),
                         ('compose', last['favorite_id']))
        action = next_action(rows, active, {last['target_tid']: 1}, now=1800000000)
        self.assertEqual((action['kind'], action['recipe']['favorite_id']),
                         ('activate', last['favorite_id']))
        active.add(last['favorite_id'])
        action = next_action(rows, active, {45129: 100000}, now=1800000000)
        self.assertEqual(action['recipe']['tier_order'], 4)

    def test_catalog_recipe_identity_and_material_roots_are_unambiguous(self):
        rows = load_catalog()
        for key in ('favorite_id', 'recipe_id', 'target_tid'):
            self.assertEqual(len({row[key] for row in rows}), len(rows), key)
        by_target = {row['target_tid']: row for row in rows}
        for row in rows:
            cursor, seen = row, set()
            while cursor['input_tid'] != cursor['target_tid'] and cursor['input_tid'] in by_target:
                self.assertNotIn(cursor['target_tid'], seen)
                seen.add(cursor['target_tid'])
                cursor = by_target[cursor['input_tid']]
            self.assertEqual(cursor['input_tid'], row['root_tid'])

    def test_shared_root_never_skips_unfinished_tier(self):
        self.assertIsNone(next_action(SHARED, {1}, {1: 10, 3: 1}, now=1))
        self.assertEqual(next_action(SHARED, {1, 2}, {3: 1}, now=1)['kind'], 'activate')

    def test_independent_level_chains_progress_top_down_separately(self):
        rows = [recipe(10, 10, 10, 1, 1, 1, root=10),
                recipe(11, 11, 10, 60, 2, 1, root=10),
                recipe(20, 20, 20, 1, 1, 2, root=20),
                recipe(21, 21, 20, 60, 2, 2, root=20)]
        action = next_action(rows, {10}, {10: 60, 20: 1}, now=1)
        self.assertEqual((action['kind'], action['recipe']['favorite_id']), ('compose', 11))
        action = next_action(rows, {10, 11}, {20: 1}, now=1)
        self.assertEqual((action['kind'], action['recipe']['favorite_id']), ('activate', 20))
        action = next_action(rows, {20}, {20: 60}, now=1)
        self.assertEqual(action['recipe']['favorite_id'], 21)

    def test_existing_voucher_is_activated_before_consuming_any_material(self):
        amounts = {1: 1, 100: 1000}
        active = set()
        self.assertEqual(next_action(SHARED, active, amounts, now=1)['kind'], 'activate')
        self.assertEqual(amounts, {1: 1, 100: 1000})
        self.assertEqual(active, set())

    def test_pending_operation_prevents_using_unconfirmed_inventory_or_activation(self):
        for pending in ({'kind': 'compose'}, {'kind': 'activate'}, {'kind': 'unknown'}):
            self.assertIsNone(next_action(SHARED, {1, 2}, {1: 5, 3: 1}, now=1,
                                          pending=pending))

    def test_only_required_activated_prerequisite_is_recrafted(self):
        action = next_action(SHARED, {1, 2}, {100: 40}, now=1)
        self.assertEqual((action['kind'], action['recipe']['favorite_id'], action['count']),
                         ('compose', 1, 4))
        action = next_action(SHARED, {1, 2}, {1: 5, 100: 10000}, now=1)
        self.assertEqual((action['recipe']['favorite_id'], action['count']), (3, 1))
        self.assertIsNone(next_action(SHARED, {1, 2, 3, 4}, {100: 10000}, now=1))

    def test_shortage_can_progress_other_material_group_but_not_skip_within_group(self):
        independent = recipe(5, 5, 200, 1, 1, 3, root=200)
        action = next_action(SHARED + [independent], set(), {1: 0, 200: 1}, now=1)
        self.assertEqual(action['recipe']['favorite_id'], 5)

    def test_expired_and_drop_only_recipes_do_not_compose(self):
        self.assertIsNone(next_action(SHARED, set(), {100: 100}, now=101))
        self.assertIsNone(next_action([recipe(1, 1, 1, 1, 1, 1)], set(), {}, now=1))

    def test_deferred_operation_blocks_its_group_only(self):
        independent = recipe(5, 5, 200, 1, 1, 3, root=200)
        action = next_action(SHARED + [independent], set(), {100: 10, 200: 1}, now=1,
                             deferred={('compose', SHARED[0]['recipe_id'])})
        self.assertEqual(action['recipe']['favorite_id'], 5)


if __name__ == '__main__':
    unittest.main()
