"""Dispatch planning is pure and never touches game processes or input."""
import unittest

from macroflow.execution.rift_dispatch import choose_team, dispatch_count, finish_at, next_dispatch


def task(key, *, elite=False, **changes):
    row = dict(id=key, name=f'关卡 {key}', diffId=key, lv=1, maxContinueCount=100, costCoinType=5,
               costCoinAmount=100, actionPoint=10, cardId=5054 if elite else 0,
               cardNum=1, challengeNumType=key, challengeMaxNum=100,
               conditionGroup=1, time=30 if elite else 40)
    return dict(row, **changes)


def gun(key, **changes):
    return dict(dict(id=str(key + 100000), tid=key, lv=10, xlv=4, group=1, elementType=1), **changes)


class DispatchPlanningTests(unittest.TestCase):
    def test_normal_full100_and_elite_min_keys_resources_and_remaining(self):
        user = dict(silver=100000, normalActionPoint=10000, challengeNumRecord={})
        self.assertEqual(dispatch_count(task(1), user, {}), 100)
        self.assertEqual(dispatch_count(task(1), dict(user, normalActionPoint=999), {}), 0)
        self.assertEqual(dispatch_count(task(1), dict(user, challengeNumRecord={'1': 1}), {}), 0)
        self.assertEqual(dispatch_count(task(2, elite=True), user, {5054: 350}), 100)
        self.assertEqual(dispatch_count(task(2, elite=True), user, {5054: 8}), 8)
        self.assertEqual(dispatch_count(task(2, elite=True), dict(user, silver=250), {5054: 8}), 2)
        self.assertEqual(dispatch_count(task(2, elite=True), dict(user, challengeNumRecord={'2': 97}), {5054: 8}), 3)

    def test_one_member_can_satisfy_multiple_conditions_and_instance_ids_are_preserved(self):
        conditions = [{'lv': 8, 'amount': 1}, {'group': 1, 'amount': 1}]
        party = choose_team([gun(5001), gun(5002, lv=1)], conditions, 2)
        self.assertEqual(party, ['105001'])

    def test_team_cap_busy_members_and_unfulfillable_conditions(self):
        guns = [gun(5001), gun(5002), gun(5003)]
        self.assertIsNone(choose_team(guns[:1], [{'amount': 2, 'xlv': 4}], 2))
        self.assertIsNone(choose_team([gun(5001), gun(5001, id='905001')],
                                      [{'amount': 2, 'xlv': 4}], 2))
        self.assertIsNone(choose_team(guns, [{'amount': 3, 'xlv': 4}], 2))
        self.assertEqual(choose_team(guns, [{'amount': 2, 'xlv': 4}], 2), ['105001', '105002'])

    def test_descending_tasks_skip_locked_busy_unmatched_and_preserve_unique_team_members(self):
        catalog = {'tasks': [task(1), task(2), task(3), task(4, lv=2)],
                   'conditions': {'10': {'id': 10, 'group': 1,
                                              'gunSpiritConditions': [{'amount': 1, 'lv': 8}]}}}
        user = dict(completed={1, 2, 3, 4}, silver=100000, normalActionPoint=10000, challengeNumRecord={})
        upgrades = dict(teamNum=3, slotNum=2, unlockTaskLv=1, accRate=0)
        running = {3: {'gunSpiritIds': ['5001'], 'startTime': 1, 'count': 100}}
        plan = next_dispatch(catalog, user, upgrades, running, {1: 10, 2: 10, 3: 10, 4: 10},
                             [gun(5001), gun(5002)], {})
        self.assertEqual((plan['task']['id'], plan['count'], plan['members']), (2, 100, ['105002']))
        upgrades['teamNum'] = 1
        self.assertIsNone(next_dispatch(catalog, user, upgrades, running, {2: 10}, [gun(5002)], {}))

    def test_finish_uses_seconds_truncation_before_monthly_reduction(self):
        self.assertEqual(finish_at({'startTime': 1000, 'count': 3}, task(1),
                                   {'accRate': 13}, .7), 1000 + int(1000 * 40 * 60 * 3 / 1013) * .7)


if __name__ == '__main__':
    unittest.main()
