"""Call-local planning reuse contracts; pure data, no game/GUI/thread or tmp fixtures."""
import copy
import unittest
from unittest.mock import patch

from macroflow.execution import rift_dispatch
from tests.test_rift_dispatch import gun, task


class DispatchPlanningReuseTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        events = self.events

        class Condition(dict):
            def __getitem__(self, key):
                if key == 'group':
                    events.append(('group', dict.__getitem__(self, 'id')))
                return super().__getitem__(key)

        class Conditions(dict):
            def get(self, key, default=None):
                events.append(('lookup', key))
                return super().get(key, default)

        rules = {
            10: [{'lv': 25, 'amount': 2}, {'elementType': 1, 'amount': 3},
                 {'group': 5, 'amount': 1}, {'xlv': 5, 'amount': 2}],
            11: [{'lv': 25, 'amount': 2}, {'elementType': 2, 'amount': 3}],
            12: [{'lv': 25, 'amount': 2}, {'group': 5, 'amount': 1}, {'xlv': 5, 'amount': 2}],
            13: [{'xlv': 5, 'amount': 2}],
        }
        self.catalog = {'tasks': [task(key) for key in (1, 2, 3)], 'conditions': Conditions({
            str(key): Condition(id=key, group=1, gunSpiritConditions=value) for key, value in rules.items()})}
        self.user = dict(completed={1, 2, 3}, silver=100000, normalActionPoint=10000, challengeNumRecord={})
        self.upgrade = dict(teamNum=3, slotNum=4, unlockTaskLv=3, accRate=1000)
        self.running, self.stock = {}, {}
        self.selected = {1: 10, 2: 10, 3: 10}
        # Every 31008-shaped predicate has enough individuals, but five members
        # are needed jointly. Original choose_team must really return None.
        self.guns = [gun(5001, lv=25, xlv=3, group=1, elementType=3),
                     gun(5002, lv=25, xlv=3, group=2, elementType=1),
                     gun(5010, lv=0, xlv=5, group=2, elementType=1),
                     gun(5029, lv=0, xlv=5, group=1, elementType=1),
                     gun(5011, lv=0, xlv=6, group=5, elementType=2)]

    def plan(self):
        inputs = (self.catalog, self.user, self.upgrade, self.running, self.selected, self.guns, self.stock)
        before = copy.deepcopy(inputs)
        original_cost, original_choose = rift_dispatch.dispatch_count, rift_dispatch.choose_team

        def cost(row, *args):
            self.events.append(('cost', row['id']))
            return original_cost(row, *args)

        def choose(*args):
            self.events.append(('choose',))
            return original_choose(*args)

        try:
            with patch.object(rift_dispatch, 'dispatch_count', side_effect=cost), patch.object(
                    rift_dispatch, 'choose_team', side_effect=choose) as team:
                result = rift_dispatch.next_dispatch(*inputs)
                return result, team.call_count
        finally:
            self.assertEqual(inputs, before, 'next_dispatch must not mutate caller-owned inputs')

    def one_task(self, condition=10):
        self.catalog['tasks'] = [task(3)]
        self.selected = {3: condition}

    def duplicate_guns(self):
        self.guns = [gun(5007, id='2', lv=25, xlv=5), gun(5015, id='1007', lv=25, xlv=6),
                     gun(5007, id='10', lv=25, xlv=5)]

    def test_repeated_real_none_is_solved_once_but_cost_lookup_group_still_run_per_task(self):
        result, calls = self.plan()
        self.assertIsNone(result)
        self.assertEqual(calls, 1)  # Actual before source solves this same failure three times.
        self.assertEqual(self.events, [
            ('cost', 3), ('lookup', '10'), ('group', 10), ('choose',),
            ('cost', 2), ('lookup', '10'), ('group', 10),
            ('cost', 1), ('lookup', '10'), ('group', 10)])

    def test_thirteen_failed_tasks_then_fallback_keep_fourteen_cost_lookup_group_checks(self):
        self.catalog['tasks'] = [task(key) for key in range(1, 15)]
        self.user['completed'] = set(range(1, 15))
        self.selected = {key: 10 for key in range(2, 15)}
        self.selected[1] = 12
        result, calls = self.plan()
        self.assertEqual(result['task']['id'], 1)
        self.assertEqual([event for event in self.events if event[0] == 'cost'],
                         [('cost', key) for key in range(14, 0, -1)])
        self.assertEqual([event for event in self.events if event[0] == 'lookup'],
                         [('lookup', '10')] * 13 + [('lookup', '12')])
        self.assertEqual([event for event in self.events if event[0] == 'group'],
                         [('group', 10)] * 13 + [('group', 12)])
        self.assertEqual(calls, 2)  # Before: thirteen genuine failures plus the successful fallback.

    def test_different_condition_ids_are_solved_independently(self):
        self.selected[1] = 11
        result, calls = self.plan()
        self.assertIsNone(result)
        self.assertEqual(calls, 2)
        self.assertEqual([event for event in self.events if event[0] == 'lookup'],
                         [('lookup', '10'), ('lookup', '10'), ('lookup', '11')])

    def test_first_feasible_highest_task_and_schema_are_preserved(self):
        self.selected = {key: 12 for key in (1, 2, 3)}
        for item in self.guns:
            item['lv'] = 25
        result, calls = self.plan()
        self.assertEqual(calls, 1)
        self.assertIs(result['task'], self.catalog['tasks'][-1])
        self.assertEqual(set(result), {'task', 'count', 'members', 'member_templates'})
        self.assertIs(type(result['count']), int)
        self.assertEqual(result['count'], 100)
        self.assertIs(type(result['members']), list)
        self.assertIs(type(result['member_templates']), list)
        self.assertTrue(all(type(key) is str for key in result['members'] + result['member_templates']))

    def test_duplicate_template_uses_lexical_instance_order_and_one_copy(self):
        self.one_task(13)
        self.duplicate_guns()
        result, calls = self.plan()
        self.assertEqual(calls, 1)
        self.assertEqual(result['members'], ['10', '1007'])
        self.assertEqual(result['member_templates'], ['5007', '5015'])

    def test_running_template_excludes_every_duplicate_instance(self):
        self.one_task(13)
        self.duplicate_guns()
        self.running = {1: {'gunSpiritIds': ['5007']}}
        result, calls = self.plan()
        self.assertIsNone(result)
        self.assertEqual(calls, 1)

    def test_card_cost_filter_runs_before_group_and_team(self):
        self.catalog['tasks'] = [task(2), task(3, elite=True)]
        self.selected = {2: 13, 3: 13}
        self.stock = {5054: 0}
        self.duplicate_guns()
        result, calls = self.plan()
        self.assertEqual(result['task']['id'], 2)
        self.assertEqual(calls, 1)
        self.assertEqual(self.events, [('cost', 3), ('lookup', '13'),
                                      ('cost', 2), ('lookup', '13'), ('group', 13), ('choose',)])

    def test_cached_failure_does_not_mask_later_invalid_cost(self):
        self.catalog['tasks'][1]['costCoinAmount'] = True
        with self.assertRaises(ValueError):
            self.plan()
        self.assertEqual(self.events, [('cost', 3), ('lookup', '10'), ('group', 10), ('choose',), ('cost', 2)])

    def test_cached_failure_still_checks_later_condition_group(self):
        self.catalog['tasks'][1]['conditionGroup'] = 99
        result, calls = self.plan()
        self.assertIsNone(result)
        self.assertEqual(calls, 1)
        self.assertEqual([event for event in self.events if event[0] == 'group'], [('group', 10)] * 3)

    def test_locked_busy_and_incomplete_tasks_skip_before_cost(self):
        self.catalog['tasks'] = [task(1), task(2), task(3, lv=4)]
        self.running = {2: {'gunSpiritIds': ['9999']}}
        self.user['completed'] = {2, 3}
        result, calls = self.plan()
        self.assertIsNone(result)
        self.assertEqual(calls, 0)
        self.assertEqual(self.events, [])

    def test_second_call_sees_new_inventory(self):
        self.one_task()
        self.assertIsNone(self.plan()[0])
        self.guns.append(gun(5015, lv=25, xlv=6, group=5, elementType=1))
        self.assertIsNotNone(self.plan()[0])

    def test_second_call_sees_new_slot_count(self):
        self.one_task()
        self.guns.append(gun(5007, lv=25, xlv=5, group=1, elementType=3))
        for item in self.guns:
            item['lv'] = 25
        self.upgrade['slotNum'] = 3
        self.assertIsNone(self.plan()[0])
        self.upgrade['slotNum'] = 4
        self.assertIsNotNone(self.plan()[0])

    def test_second_call_sees_new_selected_condition(self):
        self.one_task()
        self.assertIsNone(self.plan()[0])
        self.selected[3] = 12
        self.assertIsNotNone(self.plan()[0])

    def test_second_call_sees_new_card_stock(self):
        self.one_task(13)
        self.catalog['tasks'][0]['cardId'] = 5054
        self.duplicate_guns()
        self.stock = {5054: 0}
        self.assertIsNone(self.plan()[0])
        self.stock[5054] = 100
        self.assertIsNotNone(self.plan()[0])

    def test_insufficient_normal_resource_still_checks_lookup_without_solving(self):
        self.user['normalActionPoint'] = 999
        result, calls = self.plan()
        self.assertIsNone(result)
        self.assertEqual(calls, 0)
        self.assertEqual(self.events, [('cost', 3), ('lookup', '10'), ('cost', 2), ('lookup', '10'),
                                      ('cost', 1), ('lookup', '10')])


if __name__ == '__main__':
    unittest.main()
