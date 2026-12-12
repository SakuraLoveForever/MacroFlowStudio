"""Gate approaches retain event history and keep combat alive before activation."""
from itertools import count
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_challenge_progress as progress
from macroflow.execution import zeustool_native_runner as runner


class NativeGateWaitingTests(TestCase):
    def driver(self, mobs):
        driver = runner.NativeBattleDriver(Mock(), {})
        driver._progress_errors = (type('GameUnavailable', (RuntimeError,), {}),)
        room = (100001, 1, 2, 3, 4)
        driver.session = SimpleNamespace(map_id=100001, map_room=room, reader=Mock(),
            active=Mock(), pve=SimpleNamespace(SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {}),
                read_enemy_counts=Mock(return_value=SimpleNamespace(map_id=100001, mobs=mobs, bosses=0))),
            player=Mock(return_value=SimpleNamespace(position=(0, 0, 0), on_ground=True)))
        driver.session.aim_frame = Mock(side_effect=lambda *a, **kw: (1, (0, 0, 0), (0, 0), (1, 1),
            [SimpleNamespace(boss=False, feet=(10, 0, 0), dead=False) for _ in range(mobs)],
            (0, 0, 0)))
        driver.progress = progress.ChallengeProgress(driver.session.reader, 100001, room)
        driver._check = Mock(return_value=False)
        driver.runtime = SimpleNamespace(index=2, enemy_distance=18000, _drain=Mock(), finished=Mock())
        return driver

    def test_sequential_door_approach_arms_before_shared_walking(self):
        from macroflow.execution.ssjj_navigation_planner import GraphPath

        driver = self.driver(0)
        path = GraphPath([(0, 0, 0), (0, 1000, 0)])
        path.gate_segments, path.door_at_end = (), True
        events = []
        driver._arm_gate = Mock(side_effect=lambda point: events.append(('arm', point.position)))
        driver._walk_navigation_span = Mock(side_effect=lambda *args, **kwargs: events.append(('walk',)))
        driver._walk_navigation_points(path, {}, 300, 8000, 'feet', 'astar')
        self.assertEqual(events, [('arm', (0, 1000, 0)), ('walk',)])

    def test_approach_active_survives_a_newer_wave_message_at_gate_arrival(self):
        driver = self.driver(0)
        current = [None]
        point, following = runner.NativePoint((0, 0, 0), 6), runner.NativePoint((0, 1000, 0))

        def aim(session, **options):
            self.assertEqual(options['fixed_target'], (0, 1000, 35))
            current[0] = progress.ChallengeMessage(200, 303, 48, 1)
            self.assertTrue(options['checkpoint']())

        with (patch.object(progress, 'read_challenge_message', side_effect=lambda reader: (100001, current[0])),
              patch.object(runner, 'monotonic', side_effect=count(0, 20)),
              patch('tools.ssjj_challenge_battle._aim', side_effect=aim) as shoot,
              patch.object(driver.progress, 'begin_door', wraps=driver.progress.begin_door) as begin):
            driver._arm_gate(point)
            current[0] = progress.ChallengeMessage(200, 301, 47, 1)
            driver.progress.sample(driver.session.map_room)
            current[0] = progress.ChallengeMessage(200, 302, 5, 1)
            driver.progress.sample(driver.session.map_room)
            driver.gate(point, following, driver.runtime)
        begin.assert_called_once()
        shoot.assert_called_once()

    def test_unactivated_gate_clears_mobs_then_hands_off_to_fixed_door_aim(self):
        driver = self.driver(12)
        current = [None]
        stages = []

        def aim(session, **options):
            if 'fixed_target' not in options:
                stages.append('clear_mobs')
                self.assertEqual(options['engage_distance'], 18000)
                driver.session.aim_frame.return_value = (2, (0, 0, 0), (0, 0), (1, 1), [], (0, 0, 0))
                driver.session.aim_frame.side_effect = None
                current[0] = progress.ChallengeMessage(200, 301, 47, 1)
                self.assertTrue(options['checkpoint'](), 'normal combat must yield after nearby enemies are gone')
            else:
                stages.append('attack_door')
                current[0] = progress.ChallengeMessage(200, 302, 48, 1)
                self.assertTrue(options['checkpoint']())

        with (patch.object(progress, 'read_challenge_message', side_effect=lambda reader: (100001, current[0])),
              patch.object(runner, 'monotonic', side_effect=count(0, 20)),
              patch('tools.ssjj_challenge_battle._aim', side_effect=aim)):
            driver.gate(runner.NativePoint((0, 0, 0), 6), runner.NativePoint((0, 1000, 0)), driver.runtime)
        self.assertEqual(stages, ['clear_mobs', 'attack_door'])
        logs = '\n'.join(call.args[0] for call in driver.player._log_event.call_args_list)
        self.assertIn('phase=clear_mobs', logs)
        self.assertIn('phase=attack_door', logs)
        self.assertIn('mobs=12', logs)
        self.assertIn('wave=1', logs)
