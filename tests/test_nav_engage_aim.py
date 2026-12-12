"""Offline contracts for route combat leases, selected hit points and timed aim."""
from contextlib import nullcontext
from types import SimpleNamespace
from threading import Event
import sys
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_aim, memory_plugin, ssjj_challenge_actions
from macroflow.services.actions import action_defaults
from tools import ssjj_challenge_battle as battle


class Lease:
    def __init__(self, session):
        self.held = False
        self.events = []
        self.fire_release_reason = None

    def hold_fire(self, **kwargs):
        new = not self.held
        self.held = True
        self.events.append('down' if new else 'renew')
        return new

    def release_fire(self, *args):
        if self.held:
            self.events.append('up')
        self.held = False

    release = release_fire
    close = release_fire


class RouteCombatLeaseTests(unittest.TestCase):
    def test_selected_point_and_continuous_fire_survive_switch_and_missing_point(self):
        for part in ('head', 'body', 'feet'):
            for station in (False, True):
                with self.subTest(part=part, station=station):
                    first = SimpleNamespace(identity=1, boss=False, feet=(50, 0, 0), center=(50, 0, 30))
                    boss = SimpleNamespace(identity=2, boss=True, feet=(20, 30, 0), center=(20, 30, 30))
                    # Feet still establish range; a missing hit point cannot release a held attack.
                    invisible = SimpleNamespace(identity=2, boss=True, feet=(0, 0, 65), center=None)
                    now = [0.]
                    session = Mock(playback_player=None, deadline=1., pve=SimpleNamespace(SnapshotChanged=ValueError))
                    lease = Lease(session)
                    frames = iter(([first], [boss], [invisible], []))
                    trace = []

                    def frame(selected, **kwargs):
                        self.assertEqual(selected, part)
                        mobs = next(frames)
                        trace.append((len(trace), list(lease.events)))
                        actor = SimpleNamespace(position=(0, 0, 0))
                        return len(trace), (0, 0, 65), (0, 0), (1, 1), mobs, actor if station else actor.position

                    def checkpoint():
                        return len(trace) == 4

                    session.aim_frame.side_effect = frame
                    options = dict(station=(0, 0, 0)) if station else dict(engage_distance=100)
                    with (patch.object(battle, '_AimInputs', return_value=lease),
                          patch.object(battle, 'aim_error', return_value=(0, 0)),
                          patch.object(battle, 'monotonic', side_effect=lambda: now[0]),
                          patch.object(battle, 'sleep', side_effect=lambda _: now.__setitem__(0, now[0]+.01)),
                          patch.object(battle, 'desktop_key_down', return_value=False)):
                        battle._aim(session, target_point=part, aim_distance=100, checkpoint=checkpoint, **options)
                    self.assertEqual(lease.events[0], 'down')
                    self.assertNotIn('up', trace[3][1])
                    self.assertEqual(lease.events[-1], 'up')
                    self.assertEqual(lease.events.count('down'), 1)

    def test_range_exit_or_actor_death_releases_established_fire(self):
        for death in (False, True):
            with self.subTest(death=death):
                session = Mock(playback_player=None, deadline=2.,
                               pve=SimpleNamespace(SnapshotChanged=ValueError))
                lease = Lease(session)
                near = SimpleNamespace(identity=1, boss=True, feet=(50, 0, 0), center=(50, 0, 20))
                far = SimpleNamespace(identity=1, boss=True, feet=(150, 0, 0), center=(150, 0, 20))
                now = [0.]
                def frame(enemy, tick):
                    return tick, (0, 0, 65), (0, 0), (1, 1), [enemy], (0, 0, 0)
                session.aim_frame.side_effect = [frame(near, 1),
                    battle.RouteActorDead('dead') if death else frame(far, 2)]
                with (patch.object(battle, '_AimInputs', return_value=lease),
                      patch.object(battle, 'aim_error', return_value=(0, 0)),
                      patch.object(battle, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(battle, 'sleep', side_effect=lambda _: now.__setitem__(0, now[0]+.01)),
                      patch.object(battle, 'desktop_key_down', return_value=False)):
                    if death:
                        with self.assertRaises(battle.RouteActorDead):
                            battle._aim(session, engage_distance=100, aim_distance=8000)
                    else:
                        battle._aim(session, engage_distance=100, aim_distance=8000)
                self.assertEqual(lease.events, ['down', 'up'])

    def test_handoff_never_rearms_fire_while_waiting_for_pending_turn(self):
        now = [0.]
        session = Mock(playback_player=None, deadline=2., native_single_owner=True,
                       pve=SimpleNamespace(SnapshotChanged=ValueError))
        lease = Lease(session)
        enemy = SimpleNamespace(identity=1, boss=False, feet=(50, 0, 0), center=(50, 0, 20))
        session.aim_frame.side_effect = [
            (tick, (0, 0, 65), (yaw, 0), (1, 1), [enemy], (0, 0, 0))
            for tick, yaw in ((1, 0), (2, 45), (3, 90))]
        checks = [0]
        def checkpoint():
            checks[0] += 1
            return checks[0] >= 3
        with (patch.object(battle, '_AimInputs', return_value=lease),
              patch.object(battle, '_check_aim_control'),
              patch.object(battle, 'aim_error', side_effect=lambda pos, angles, point: (45, 0) if angles[0] == 45 else (0, 0)),
              patch.object(battle, 'monotonic', side_effect=lambda: now[0]),
              patch.object(battle, 'sleep', side_effect=lambda _: now.__setitem__(0, now[0]+.01))):
            result = battle._aim(session, engage_distance=100, aim_distance=100, checkpoint=checkpoint)
        self.assertTrue(result['navigation_handoff'])
        self.assertEqual(lease.events, ['down', 'renew', 'up'])
        self.assertEqual(session.process_input.turn.call_count, 1)

    def test_unbound_runtime_scope_requests_current_map_not_map_47(self):
        player = Mock(_created_challenge_battle=None)
        with patch.object(battle, 'ChallengeBattle') as cls:
            with ssjj_challenge_actions.challenge_battle_scope(player, infer_map=True):
                pass
        self.assertIsNone(cls.call_args.kwargs['map_id'])

    def test_inferred_map_uses_same_reader_after_process_check(self):
        reader = Mock(pid=7)
        reader.map_id.return_value = 62
        process = Mock(pid=7)
        plugin = SimpleNamespace(__name__='nav_scope_fixture', SSJJReader=Mock(return_value=reader),
                                 GameUnavailable=ValueError, SnapshotChanged=LookupError)
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch):
                process.is_running.return_value = not mismatch
                reader.reset_mock()
                with (patch.object(battle, 'import_plugin', return_value=plugin),
                      patch.object(battle, 'import_module', return_value=Mock()),
                      patch.object(battle, '_BattleSession') as session):
                    session.return_value.reader = reader
                    if mismatch:
                        with self.assertRaisesRegex(battle.ChallengeStopped, '进程.*不匹配'):
                            with battle.ChallengeBattle(map_id=None, expected_process=process, dry_run=True):
                                pass
                        reader.map_id.assert_not_called()
                        session.assert_not_called()
                    else:
                        with battle.ChallengeBattle(map_id=None, expected_process=process, dry_run=True) as opened:
                            self.assertEqual(opened.map_id, 62)
                        self.assertEqual(session.call_args.kwargs['map_id'], 62)
                        self.assertIs(session.call_args.args[0], reader)
                        reader.map_id.assert_called_once()
                reader.close.assert_called_once()


class TimedAimTests(unittest.TestCase):
    def run_timed(self, *, pause=False, late=False, stop=False):
        now = [0.]
        player = Mock(paused=pause, stop_event=Event())
        reader = Mock()
        reader.snapshot.return_value.map_id = 62
        plugin = SimpleNamespace(__name__='nav_aim_fixture', SSJJReader=lambda: nullcontext(reader))
        pve = SimpleNamespace(read_enemies=Mock(), SnapshotChanged=ValueError)
        inputs = Mock()
        reads = []

        def resume():
            now[0] += 5
            player.paused = False

        def frame(*args, **kwargs):
            now[0] += 1.2 if late else .2
            reads.append(now[0])
            if stop:
                player.stop_event.set()
            return ssjj_aim.AimFrame(62, len(reads), True, (0, 0, 0), (0, 0), (1, 1),
                (SimpleNamespace(identity=1, boss=False, feet=(50, 0, 0), center=(50, 0, 10)),), False, True)

        player.wait_while_paused.side_effect = resume
        with (patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              patch.dict(sys.modules, {'nav_aim_fixture.ssjj_pve': pve}),
              patch.object(ssjj_aim, '_AimInput', return_value=inputs),
              patch.object(ssjj_aim, 'read_aim_frame', side_effect=frame),
              patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now[0], sleep=lambda t: now.__setitem__(0, now[0]+t)))):
            if stop:
                from macroflow.execution.player.control import PlaybackStopped
                with self.assertRaises(PlaybackStopped):
                    ssjj_aim.run_aim_action(player, action_defaults('ssjj_aim') | {'seconds': 1})
            else:
                ssjj_aim.run_aim_action(player, action_defaults('ssjj_aim') | {'seconds': 1})
        inputs.close.assert_called_once()
        return reads, inputs

    def test_pause_does_not_consume_timed_attack(self):
        reads, inputs = self.run_timed(pause=True)
        self.assertGreaterEqual(len(reads), 4)
        self.assertTrue(any(c.args == (True,) for c in inputs.set_fire.call_args_list))

    def test_late_sample_and_stop_cannot_send_input(self):
        for values in ({'late': True}, {'stop': True}):
            with self.subTest(values=values):
                reads, inputs = self.run_timed(**values)
                self.assertEqual(len(reads), 1)
                self.assertNotIn(((True,), {}), inputs.set_fire.call_args_list)
                inputs.turn.assert_not_called()
                inputs.press_key.assert_not_called()
