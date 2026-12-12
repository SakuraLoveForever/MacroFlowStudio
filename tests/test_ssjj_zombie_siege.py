import unittest

from scripts.python.ssjj_zombie_siege_runner import (
    BattleSnapshot,
    Panel,
    Target,
    Upgrade,
    choose_upgrade,
    replay,
)




class ZombieSiegeReplayTests(unittest.TestCase):
    def test_nearest_valid_mob_takes_priority_and_switching_keeps_left_down(self):
        boss = Target('boss', 'boss', 3)
        far_mob = Target('far-mob', 'mob', 20)
        near_mob = Target('near-mob', 'mob', 11)
        invalid_mob = Target('invalid', 'mob', 1, eligible=False)
        broken_distance = Target('broken-distance', 'mob', float('nan'))
        events = []

        replay([
            BattleSnapshot(targets=(boss, far_mob, near_mob, invalid_mob, broken_distance)),
            BattleSnapshot(targets=(boss, far_mob)),
            BattleSnapshot(targets=(boss, invalid_mob)),
        ], events)

        self.assertEqual(events, [
            ('aim', 'near-mob'), ('left_down', None), ('aim', 'far-mob'),
            ('aim', 'boss'), ('left_up', None),
        ])

    def test_read_gap_and_noncombat_snapshots_release_held_left(self):
        fight = BattleSnapshot(targets=(Target('mob', 'mob', 5),))
        for interrupted in (None, BattleSnapshot(), *(
            BattleSnapshot(state=state, targets=fight.targets)
            for state in ('routing', 'unsafe', 'dead', 'panel')
        )):
            with self.subTest(interrupted=interrupted):
                events = []
                replay([fight, interrupted, fight], events)
                cycle = [('aim', 'mob'), ('left_down', None), ('left_up', None)]
                self.assertEqual(events, cycle * 2)

    def test_stop_or_settlement_releases_left_and_ignores_later_snapshots(self):
        fight = BattleSnapshot(targets=(Target('mob', 'mob', 5),))
        for state in ('stopped', 'settled'):
            with self.subTest(state=state):
                events = []
                replay([fight, BattleSnapshot(state=state), fight], events)
                self.assertEqual(events, [('aim', 'mob'), ('left_down', None), ('left_up', None)])

    def test_snapshot_source_exception_releases_left(self):
        def broken_stream():
            yield BattleSnapshot(targets=(Target('mob', 'mob', 5),))
            raise RuntimeError('sample lost')

        events = []
        with self.assertRaisesRegex(RuntimeError, 'sample lost'):
            replay(broken_stream(), events)
        self.assertEqual(events, [('aim', 'mob'), ('left_down', None), ('left_up', None)])

    def test_attack_must_be_maxed_before_health_can_be_upgraded(self):
        unfinished = Upgrade(at_max=False, affordable=True)
        cannot_afford = Upgrade(at_max=False, affordable=False)
        maxed = Upgrade(at_max=True, affordable=False)

        self.assertEqual(choose_upgrade(Panel(attack=unfinished, health=unfinished)), 'attack')
        self.assertIsNone(choose_upgrade(Panel(attack=cannot_afford, health=unfinished)))
        self.assertEqual(choose_upgrade(Panel(attack=maxed, health=unfinished)), 'health')
        self.assertIsNone(choose_upgrade(Panel(attack=maxed, health=cannot_afford)))
        self.assertIsNone(choose_upgrade(Panel(attack=maxed, health=maxed)))

    def test_panel_releases_left_before_upgrade_decision(self):
        fight = BattleSnapshot(targets=(Target('mob', 'mob', 5),))
        panel = Panel(attack=Upgrade(at_max=False, affordable=True),
                      health=Upgrade(at_max=False, affordable=True))
        events = []

        replay([fight, BattleSnapshot(state='panel', panel=panel)], events)

        self.assertEqual(events, [
            ('aim', 'mob'), ('left_down', None), ('left_up', None), ('upgrade', 'attack'),
        ])
