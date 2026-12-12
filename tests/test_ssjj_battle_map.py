import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil

from macroflow.execution.ssjj_battle_map import BattleMapState, _read_battle
from macroflow.execution.ssjj_battle_replay import load_battle_replay, save_battle_replay


MODULE = 'macroflow.execution.ssjj_battle_map'
IDENTITY = (700, 32.5, 47, 10, 20, 30, 40)
TARGET = (100, 200, 300)
NEW_TARGET = (130, 220, 330)


def sample(tick, point=(10, 20, 30), *, map_id=47, dead=False):
    return SimpleNamespace(map_id=map_id, client_time=tick, position=point, yaw=12.5, dead=dead)


class BattleMapStateTests(unittest.TestCase):
    def setUp(self):
        self.state = BattleMapState()
        self.clock = self.enterContext(patch(f'{MODULE}.time.monotonic', return_value=20.0))
        self.process = Mock(pid=IDENTITY[0])
        self.process.create_time.return_value = IDENTITY[1]
        self.process.is_running.return_value = True
        self.processes = self.enterContext(patch(f'{MODULE}.named_processes', return_value=[self.process]))
        self.probe_process = self.enterContext(patch(f'{MODULE}.psutil.Process',
                                                     side_effect=psutil.NoSuchProcess(IDENTITY[0])))
        self.reader = Mock(pid=self.process.pid)
        self.plugin = Mock(__name__='memory_fixture', SSJJReader=Mock(return_value=self.reader))
        self.enterContext(patch(f'{MODULE}.import_plugin', return_value=self.plugin))
        self.enterContext(patch(f'{MODULE}.import_module', return_value=Mock(__package__='memory_fixture')))
        self.read_battle = self.enterContext(patch(f'{MODULE}._read_battle'))

    def poll(self, tick, *, point=(10, 20, 30), identity=IDENTITY, dead=False):
        self.read_battle.return_value = (identity[2:], sample(tick, point, map_id=identity[2], dead=dead))
        self.assertTrue(self.state.poll())
        return self.state.snapshot()

    def prepare(self, route, clock=103):
        route.observe(sample(clock), plan=((10, 20, 30), TARGET), target=TARGET)
        view = self.state.snapshot()
        return view['battle_id'], view['route_token']

    def enable_archive(self):
        directory = Path('.tmp/battle-replay-tests')
        directory.mkdir(parents=True, exist_ok=True)
        path = Path(self.enterContext(TemporaryDirectory(dir=directory))) / 'logs' / 'last_battle_replay.json'
        self.state = BattleMapState(replay_path=path)
        return path

    def test_current_position_only_exposes_fresh_pose_from_the_requested_battle_map(self):
        self.assertIsNone(self.state.current_position(47))
        live = self.poll(100)
        self.assertEqual(self.state.current_position(47), (live['battle_id'], (10, 20, 30)))
        self.assertIsNone(self.state.current_position(62))
        self.clock.return_value += 2
        self.assertIsNone(self.state.current_position(47))
        self.assertTrue(self.state.snapshot()['stale'])
        live = self.poll(200, point=(40, 50, 60))
        self.assertEqual(self.state.current_position(47), (live['battle_id'], (40, 50, 60)))
        self.read_battle.return_value = (None, None)
        self.state.poll()
        self.assertIsNone(self.state.current_position(47))

    def test_verified_inactive_round_archives_only_own_replay_once_and_reopens(self):
        path = self.enable_archive()
        with patch.object(self.state, '_read_teammates', return_value=(('测试队友', (7, 8, 9)),)):
            first = self.poll(100)
            self.poll(101, dead=True)
            self.clock.return_value += .25
            last = self.poll(102, point=(15, 25, 35))
        self.assertEqual(last['teammates'], (('测试队友', (7, 8, 9)),))
        self.assertTrue(last['replay'][-1][3])
        self.assertFalse(path.exists())

        def check_unlocked(destination, view):
            self.assertTrue(self.state._lock.acquire(blocking=False))
            self.state._lock.release()
            save_battle_replay(destination, view)

        self.read_battle.return_value = (None, None)
        with patch(f'{MODULE}.save_battle_replay', side_effect=check_unlocked) as write:
            self.assertTrue(self.state.poll())
            self.assertTrue(self.state.poll())
            write.assert_called_once()
        expected = dict(map_id=47, battle_id=first['battle_id'], replay=last['replay'])
        self.assertEqual(load_battle_replay(path), expected)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')).keys(),
                         {'version', 'map_id', 'battle_id', 'replay'})
        reopened = BattleMapState(replay_path=path)
        self.assertNotIn('replay', reopened.snapshot())
        self.assertEqual(reopened.replay_snapshot(), expected)

    def test_valid_monitor_replacement_archives_previous_round_and_prefers_live(self):
        path = self.enable_archive()
        first = self.poll(100)
        self.clock.return_value += .25
        second = self.poll(10, identity=(*IDENTITY[:-1], 55), point=(22, 32, 42))
        self.assertNotEqual(second['battle_id'], first['battle_id'])
        self.assertEqual(load_battle_replay(path)['battle_id'], first['battle_id'])
        self.assertEqual(self.state.replay_snapshot()['battle_id'], second['battle_id'])
        self.processes.return_value = []
        self.assertFalse(self.state.poll())
        self.assertEqual(load_battle_replay(path)['battle_id'], second['battle_id'])

    def test_confirmed_mojin_replay_survives_a_later_round_on_another_map(self):
        path = self.enable_archive()
        mojin_path = path.with_name('last_mojin_replay.json')
        mojin_identity = (*IDENTITY[:2], 109000, *IDENTITY[3:])
        mojin = self.poll(100, identity=mojin_identity)
        self.assertFalse(mojin_path.exists())

        self.read_battle.return_value = (None, None)
        self.assertTrue(self.state.poll())
        self.assertEqual(load_battle_replay(mojin_path), load_battle_replay(path))
        self.assertEqual(load_battle_replay(mojin_path).get('battle_id'), mojin['battle_id'])
        archived = mojin_path.read_bytes()

        other = self.poll(101)
        self.read_battle.return_value = (None, None)
        self.assertTrue(self.state.poll())
        self.assertEqual(load_battle_replay(path)['battle_id'], other['battle_id'])
        self.assertEqual(mojin_path.read_bytes(), archived)

    def test_stale_and_ambiguous_polls_preserve_saved_archive(self):
        path = self.enable_archive()
        self.poll(100)
        self.read_battle.return_value = (None, None)
        self.state.poll()
        previous = path.read_bytes()
        self.poll(101)
        self.clock.return_value += 3
        self.read_battle.side_effect = RuntimeError('采样中断')
        self.state.poll()
        self.assertFalse(self.state.snapshot()['active'])
        self.assertEqual(path.read_bytes(), previous)

        self.read_battle.side_effect = None
        self.poll(102)
        self.processes.return_value = [self.process, Mock(pid=800)]
        self.assertFalse(self.state.poll())
        self.assertEqual(path.read_bytes(), previous)

    def test_confirmed_absence_after_stale_end_archives_frozen_trace_once(self):
        path = self.enable_archive()
        before_stale = self.poll(100)
        self.clock.return_value += 3
        self.read_battle.side_effect = RuntimeError('采样中断')
        self.assertTrue(self.state.poll())
        self.assertFalse(self.state.snapshot()['active'])
        self.assertFalse(path.exists())

        self.processes.return_value = []
        with patch(f'{MODULE}.save_battle_replay', wraps=save_battle_replay) as write:
            self.assertFalse(self.state.poll())
            self.assertFalse(self.state.poll())
            write.assert_called_once()
        self.assertEqual(load_battle_replay(path)['battle_id'], before_stale['battle_id'])
        self.assertEqual(load_battle_replay(path)['replay'], before_stale['replay'])

    def test_same_room_recovery_after_stale_end_does_not_archive(self):
        path = self.enable_archive()
        self.poll(100)
        self.clock.return_value += 3
        self.read_battle.side_effect = RuntimeError('采样中断')
        self.assertTrue(self.state.poll())
        self.assertFalse(self.state.snapshot()['active'])
        self.read_battle.side_effect = None
        recovered = self.poll(101)
        self.assertTrue(recovered['active'])
        self.assertFalse(path.exists())

    def test_empty_enumeration_requires_positive_process_absence_to_save(self):
        path = self.enable_archive()
        self.poll(98)
        self.read_battle.return_value = (None, None)
        self.state.poll()
        previous = path.read_bytes()
        frozen = self.poll(100)
        self.processes.return_value = []
        for result in (psutil.AccessDenied(IDENTITY[0]), OSError('暂时无法确认')):
            with self.subTest(error=type(result).__name__):
                self.probe_process.side_effect = result
                self.assertFalse(self.state.poll())
                self.assertEqual(path.read_bytes(), previous)

        self.probe_process.side_effect = None
        self.probe_process.return_value = self.process
        self.assertFalse(self.state.poll())
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(self.state.replay_snapshot()['replay'], frozen['replay'])

        self.probe_process.side_effect = psutil.NoSuchProcess(IDENTITY[0])
        with patch(f'{MODULE}.save_battle_replay', wraps=save_battle_replay) as write:
            self.assertFalse(self.state.poll())
            self.assertFalse(self.state.poll())
            write.assert_called_once()
        self.assertEqual(load_battle_replay(path)['battle_id'], frozen['battle_id'])
        self.probe_process.assert_called_with(IDENTITY[0])

    def test_inactive_unrelated_process_cannot_confirm_the_tracked_round(self):
        path = self.enable_archive()
        frozen = self.poll(100)
        other = Mock(pid=800)
        other.create_time.return_value = 50.
        other.is_running.return_value = True
        self.processes.return_value = [other]
        self.plugin.SSJJReader.return_value = Mock(pid=other.pid)
        self.read_battle.return_value = (None, None)
        self.probe_process.side_effect = psutil.AccessDenied(IDENTITY[0])
        self.assertTrue(self.state.poll())
        self.assertFalse(self.state.snapshot()['active'])
        self.assertFalse(path.exists())
        self.probe_process.assert_called_once_with(IDENTITY[0])

        # A later independent identity check can confirm that the old PID was reused.
        self.probe_process.side_effect = None
        self.probe_process.return_value.create_time.return_value = 51.
        self.assertTrue(self.state.poll())
        self.assertEqual(load_battle_replay(path)['battle_id'], frozen['battle_id'])

    def test_visible_pid_reuse_confirms_the_old_round_without_an_extra_probe(self):
        path = self.enable_archive()
        previous = self.poll(100)
        self.probe_process.side_effect = psutil.AccessDenied(IDENTITY[0])
        self.process.create_time.return_value = 50.
        current = self.poll(101)
        self.assertNotEqual(previous['battle_id'], current['battle_id'])
        self.assertEqual(load_battle_replay(path)['battle_id'], previous['battle_id'])
        self.probe_process.assert_not_called()

    def test_process_confirmation_runs_unlocked_and_cannot_end_a_new_round(self):
        path = self.enable_archive()
        previous = self.poll(100)
        new_identity = (*IDENTITY[:-1], 55)

        def superseded_probe(pid):
            self.assertTrue(self.state._lock.acquire(blocking=False))
            self.state._lock.release()
            self.processes.return_value = [self.process]
            self.poll(101, identity=new_identity, point=(22, 32, 42))
            raise psutil.NoSuchProcess(pid)

        self.processes.return_value = []
        self.probe_process.side_effect = superseded_probe
        self.assertFalse(self.state.poll())
        current = self.state.snapshot()
        self.assertTrue(current['active'])
        self.assertNotEqual(previous['battle_id'], current['battle_id'])
        self.assertEqual(load_battle_replay(path)['battle_id'], previous['battle_id'])

    def test_archive_write_failure_keeps_live_replay_and_old_file(self):
        path = self.enable_archive()
        self.poll(100)
        self.read_battle.return_value = (None, None)
        self.state.poll()
        previous = path.read_bytes()
        current = self.poll(101)
        self.read_battle.return_value = (None, None)
        with patch('macroflow.core.storage.os.replace', side_effect=OSError('只读目录')):
            with self.assertLogs(MODULE, level='WARNING'):
                self.assertTrue(self.state.poll())
        self.assertFalse(self.state.snapshot()['active'])
        self.assertEqual(self.state.replay_snapshot()['replay'], current['replay'])
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_same_round_reuses_reader_and_replay_freezes_on_exit(self):
        first = self.poll(100)
        self.clock.return_value += .25
        second = self.poll(130, point=(20, 30, 40))
        self.assertEqual(second['battle_id'], first['battle_id'])
        self.assertEqual(second['position'], (20, 30, 40))
        self.assertEqual(len(second['replay']), 2)
        self.plugin.SSJJReader.assert_called_once()

        self.processes.return_value = []
        self.assertFalse(self.state.poll())
        ended = self.state.snapshot()
        self.assertFalse(ended['active'])
        self.assertEqual(ended['replay'], second['replay'])
        self.reader.close.assert_called_once()

    def test_optional_teammate_error_and_room_transition_do_not_contaminate_own_pose(self):
        teammates = (('队友 A', (11., 21., 31.)), ('队友 B', None))
        with patch(f'{MODULE}.read_teammates', return_value=teammates) as read_team:
            first = self.poll(100)
            self.assertEqual(first['teammates'], teammates)
            self.clock.return_value += .25
            read_team.side_effect = RuntimeError('变化的 HUD')
            fresh = self.poll(101, point=(22, 32, 42))
            self.assertEqual(fresh['position'], (22, 32, 42))
            self.assertFalse(fresh['stale'])
            self.assertEqual(fresh['teammates'], ())
            read_team.side_effect = None
            self.read_battle.side_effect = [(IDENTITY[2:], sample(102)),
                                            ((*IDENTITY[2:-1], 55), sample(103))]
            self.assertTrue(self.state.poll())
            self.assertEqual(self.state.snapshot()['teammates'], ())
            self.read_battle.side_effect = None
            self.assertEqual(self.poll(104)['teammates'], teammates)
        self.clock.return_value += 2
        self.assertEqual(self.state.snapshot()['teammates'], ())

    def test_death_keeps_same_round_teammate_names_without_old_positions(self):
        teammates = (('队友 A', (11., 21., 31.)), ('队友 B', None))
        with patch.object(self.state, '_read_teammates', return_value=teammates):
            first = self.poll(100)
            self.clock.return_value += 5
            dead = self.poll(101, dead=True)
            self.assertEqual(dead['battle_id'], first['battle_id'])
            self.assertTrue(dead['dead'])
            self.assertEqual(dead['teammate_names'], ('队友 A', '队友 B'))
            self.assertEqual(dead['teammates'], ())
            revived = self.poll(102)
            self.assertFalse(revived['dead'])
            self.assertEqual(revived['teammates'], teammates)
        self.read_battle.return_value = (None, None)
        self.state.poll()
        self.assertEqual(self.state.snapshot()['teammate_names'], ())
        self.assertFalse(self.state.snapshot()['dead'])
        self.poll(103, identity=(*IDENTITY[:-1], 55))
        self.assertEqual(self.state.snapshot()['teammate_names'], ())

    def test_failed_poll_clears_team_even_when_route_preserves_own_pose(self):
        teammates = (('队友 A', (11., 21., 31.)),)
        with patch(f'{MODULE}.read_teammates', return_value=teammates):
            first = self.poll(100)
        self.assertEqual(first['teammates'], teammates)
        with self.state.route(47, sample(101), identity=IDENTITY):
            self.read_battle.side_effect = RuntimeError('当前场景正在过渡')
            self.assertTrue(self.state.poll())
            state = self.state.snapshot()
            self.assertTrue(state['active'])
            self.assertFalse(state['stale'])
            self.assertEqual(state['teammates'], ())

    def test_monitored_tick_rollback_starts_new_round_even_for_same_identity(self):
        first = self.poll(1500)
        self.clock.return_value += .25
        reset = self.poll(10, point=(22, 32, 42))
        self.assertNotEqual(reset['battle_id'], first['battle_id'])
        self.assertEqual(reset['replay'], ((0., (22, 32, 42), 12.5, False),))

    def test_room_and_process_identity_changes_never_mix_replays(self):
        first = self.poll(100)
        new_room = (*IDENTITY[:-1], 55)
        second = self.poll(130, identity=new_room)
        self.assertNotEqual(second['battle_id'], first['battle_id'])
        self.assertEqual(len(second['replay']), 1)
        self.process.create_time.return_value = 50.
        third = self.poll(170, identity=new_room)
        self.assertNotEqual(third['battle_id'], second['battle_id'])
        self.assertEqual(self.plugin.SSJJReader.call_count, 2)

    def test_explicit_round_end_with_running_pid_closes_live_round(self):
        first = self.poll(100)
        self.read_battle.return_value = (None, None)
        self.assertTrue(self.state.poll())
        self.assertFalse(self.state.snapshot()['active'])
        self.assertEqual(self.state.snapshot()['replay'], first['replay'])
        self.assertNotEqual(self.poll(101)['battle_id'], first['battle_id'])

    def test_dead_frames_break_history_and_disable_clicks(self):
        self.poll(100)
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            binding = self.prepare(route)
            self.assertTrue(self.state.request_target(*binding, NEW_TARGET))
            self.poll(104, dead=True)
            self.assertIsNone(route.take_target())
            stale = self.state.snapshot()
            self.assertTrue(stale['stale'])
            self.assertIsNone(stale['route_token'])
            self.assertFalse(self.state.request_target(*binding, NEW_TARGET))
            self.clock.return_value += .25
            recovery = self.poll(105, point=(21, 31, 41))
            self.assertTrue(recovery['replay'][-1][3])

    def test_route_token_scope_valid_owner_and_latest_pending_request(self):
        first = self.poll(100)
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            binding = self.prepare(route)
            self.assertEqual(binding[0], first['battle_id'])
            self.assertIsNotNone(binding[1])
            self.assertFalse(self.state.request_target('another round', binding[1], NEW_TARGET))
            self.assertFalse(self.state.request_target(*binding, (1, 2, float('nan'))))
            self.assertFalse(self.state.request_target(*binding, (True, 2, 3)))
            self.assertTrue(self.state.request_target(*binding, NEW_TARGET))
            self.assertTrue(self.state.request_target(*binding, (150, 160, 170)))
            with self.state.route(47, sample(104), identity=IDENTITY) as contender:
                self.assertIsNone(contender.take_target())
                self.assertEqual(route.take_target(), (150, 160, 170))
            self.assertIsNone(route.take_target())
            route.report('无法到达')
            self.prepare(route, clock=105)
            self.assertEqual(self.state.snapshot()['route_status'], '无法到达')
        self.assertIsNone(self.state.snapshot()['route_token'])
        self.assertEqual(self.state.snapshot()['plan'], ())
        self.assertFalse(self.state.request_target(*binding, NEW_TARGET))

    def test_stale_click_cannot_be_consumed_after_frame_recovery(self):
        self.poll(100)
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            binding = self.prepare(route)
            self.assertTrue(self.state.request_target(*binding, NEW_TARGET))
            self.clock.return_value += 3
            self.assertIsNone(self.state.snapshot()['route_token'])
            recovered = self.poll(104)
            self.assertFalse(route.pending())
            self.assertFalse(self.state.request_target(*binding, NEW_TARGET))
            self.assertNotEqual(recovered['route_token'], binding[1])
            self.assertTrue(self.state.request_target(recovered['battle_id'], recovered['route_token'], NEW_TARGET))

    def test_temporary_read_failure_breaks_attempt_but_keeps_replay(self):
        first = self.poll(100)
        self.read_battle.side_effect = RuntimeError('当前场景正在过渡')
        self.assertTrue(self.state.poll())
        self.assertTrue(self.state.snapshot()['stale'])
        self.clock.return_value += .25
        self.read_battle.side_effect = None
        recovered = self.poll(104)
        self.assertEqual(recovered['battle_id'], first['battle_id'])
        self.assertTrue(recovered['replay'][-1][3])

    def test_torn_monitor_read_does_not_discard_click_from_verified_route(self):
        self.poll(100)
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            binding = self.prepare(route)
            self.assertTrue(self.state.request_target(*binding, NEW_TARGET))
            self.read_battle.side_effect = RuntimeError('当前场景正在过渡')
            self.assertTrue(self.state.poll())
            self.assertEqual(route.take_target(), NEW_TARGET)
            self.assertTrue(self.state.request_target(*binding, NEW_TARGET))
            self.clock.return_value += 3
            self.assertTrue(self.state.poll())
            self.assertIsNone(route.take_target())
            self.assertFalse(self.state.snapshot()['active'])

    def test_old_poll_cannot_end_new_owner_opened_mid_read(self):
        first = self.poll(100)

        def superseded_read(reader, pve):
            with self.state.route(47, sample(101), identity=IDENTITY) as route:
                self.prepare(route)
            return None, None

        self.read_battle.side_effect = superseded_read
        self.assertTrue(self.state.poll())
        self.assertTrue(self.state.snapshot()['active'])
        self.assertEqual(self.state.snapshot()['battle_id'], first['battle_id'])

    def test_multiple_processes_revoke_old_owner(self):
        first = self.poll(100)
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            binding = self.prepare(route)
            self.assertTrue(self.state.request_target(*binding, NEW_TARGET))
            self.processes.return_value = [self.process, Mock(pid=800)]
            self.assertFalse(self.state.poll())
            self.assertIsNone(route.take_target())
            self.assertFalse(self.state.snapshot()['active'])
            self.processes.return_value = [self.process]
            recovered = self.poll(104)
            self.assertNotEqual(recovered['battle_id'], first['battle_id'])
            route.observe(sample(105), plan=(TARGET, NEW_TARGET), target=NEW_TARGET)
            self.assertIsNone(self.state.snapshot()['route_token'])

    def test_polled_sample_read_before_route_progress_is_not_a_clock_reset(self):
        first = self.poll(100)
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            self.prepare(route, clock=110)
            delayed = self.poll(105, point=(1000, 2000, 3000))
            self.assertEqual(delayed['battle_id'], first['battle_id'])
            self.assertEqual(delayed['position'], (10, 20, 30))

    def test_route_with_older_initial_pose_arms_after_a_current_owner_observation(self):
        before = self.poll(104, point=(22, 32, 42))
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            for tick in (101, 103):
                binding = self.prepare(route, clock=tick)
                self.assertIsNone(binding[1])
                self.assertFalse(self.state.request_target(*binding, NEW_TARGET))
                self.assertEqual(self.state.snapshot()['replay'], before['replay'])
            self.poll(106, point=(24, 34, 44))
            route.observe(sample(105, point=(23, 33, 43)))
            armed = self.state.snapshot()
            self.assertEqual(armed['battle_id'], before['battle_id'])
            self.assertEqual(armed['position'], (24, 34, 44))
            self.assertIsNotNone(armed['route_token'])
            self.assertTrue(self.state.request_target(armed['battle_id'], armed['route_token'], NEW_TARGET))
            self.assertEqual(route.take_target(), NEW_TARGET)

    def test_different_map_plan_and_identity_cannot_override_live_battle(self):
        first = self.poll(100)
        with self.state.route(47, sample(101), identity=(*IDENTITY[:2], 50, *IDENTITY[3:])) as route:
            route.observe(sample(102), plan=(TARGET,), target=TARGET)
            self.assertIsNone(route.take_target())
        view = self.state.snapshot()
        self.assertEqual(view['battle_id'], first['battle_id'])
        self.assertIsNone(view['route_token'])

    def test_delayed_previous_room_route_cannot_replace_monitored_round(self):
        self.poll(100)
        next_room = (*IDENTITY[:-1], 55)
        current = self.poll(104, identity=next_room, point=(22, 32, 42))
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            self.prepare(route, clock=105)
            self.assertIsNone(route.take_target())
            view = self.state.snapshot()
            self.assertEqual(view['battle_id'], current['battle_id'])
            self.assertEqual(view['position'], current['position'])
            self.assertEqual(view['replay'], current['replay'])

    def test_next_room_route_waits_for_monitor_and_fresh_pose_then_uses_saved_plan(self):
        current = self.poll(100)
        next_room = (*IDENTITY[:-1], 55)
        with self.state.route(47, sample(101), identity=next_room) as route:
            self.prepare(route, clock=103)
            self.assertEqual(self.state.snapshot()['battle_id'], current['battle_id'])
            self.assertIsNone(self.state.snapshot()['route_token'])
            next_battle = self.poll(104, identity=next_room)
            self.assertIsNone(next_battle['route_token'])
            route.observe(sample(105))
            armed = self.state.snapshot()
            self.assertEqual(armed['battle_id'], next_battle['battle_id'])
            self.assertEqual(armed['plan'], ((10, 20, 30), TARGET))
            self.assertIsNotNone(armed['route_token'])
            self.assertTrue(self.state.request_target(armed['battle_id'], armed['route_token'], NEW_TARGET))
            self.assertEqual(route.take_target(), NEW_TARGET)
        route.observe(sample(106))
        self.assertIsNone(self.state.snapshot()['route_token'])

    def test_waiting_contender_and_revoked_owner_cannot_attach_after_transition(self):
        first = self.poll(100)
        next_room = (*IDENTITY[:-1], 55)
        with self.state.route(47, sample(101), identity=next_room) as contender:
            with self.state.route(47, sample(102), identity=IDENTITY) as active:
                battle_id, token = self.prepare(active)
                self.assertEqual(battle_id, first['battle_id'])
                self.assertIsNotNone(token)
                latest = self.poll(104, identity=next_room, point=(22, 32, 42))
                for route in (contender, active):
                    self.prepare(route, clock=105)
                    self.assertIsNone(route.take_target())
                view = self.state.snapshot()
                self.assertEqual(view['battle_id'], latest['battle_id'])
                self.assertEqual(view['position'], latest['position'])
                self.assertIsNone(view['route_token'])

    def test_previous_route_plan_sample_does_not_overwrite_newer_monitor_pose(self):
        view = self.poll(100)
        with self.state.route(47, sample(101), identity=IDENTITY) as route:
            self.poll(104, point=(22, 32, 42))
            binding = self.prepare(route)
            self.assertEqual(binding[0], view['battle_id'])
            self.assertIsNotNone(binding[1])
            self.assertEqual(self.state.snapshot()['position'], (22, 32, 42))


class BattleRoomReadTests(unittest.TestCase):
    def setUp(self):
        self.reader = Mock(contexts=1)
        self.reader.static.return_value = 1000
        self.reader.fields.return_value = {'_sharedInstance': 8}
        self.reader.map_id.return_value = 47
        self.reader.field.side_effect = lambda obj, name: (obj, name)
        self.reader.ptr.side_effect = {1008: 10, (10, '<battleRoom>k__BackingField'): 20,
                                       (32, 'Data'): 40}.__getitem__
        self.reader.u32.side_effect = {(30, 'State'): 4}.__getitem__
        self.flags = {(30, 'LoadingFinish'): b'\x01', (31, 'IsGameOver'): b'\x00',
                      (32, 'IsObserver'): b'\x00'}
        self.reader.read.side_effect = lambda address, size: self.flags[address]
        self.actor = sample(100)
        self.reader.snapshot.return_value = self.actor
        self.check_entities = Mock()
        self.pve = Mock()
        self.pve.context_entities.return_value = ([22, 23], self.check_entities)
        self.pve.component_map.side_effect = lambda reader, entity: (
            {'GameStateComponent': 30, 'GameOverComponent': 31} if entity == 22 else {'RoomDataComponent': 32})

    def test_publishes_local_pose_with_exact_bound_room_identity(self):
        self.assertEqual(_read_battle(self.reader, self.pve), (IDENTITY[2:], self.actor))
        self.pve.context_entities.assert_called_once_with(self.reader, 10, 'battleRoom')
        self.check_entities.assert_called_once()
        self.reader.snapshot.assert_called_once_with()

    def test_settlement_and_observer_return_no_pose(self):
        for flag in ((31, 'IsGameOver'), (32, 'IsObserver')):
            with self.subTest(flag=flag):
                self.flags[flag] = b'\x01'
                self.assertEqual(_read_battle(self.reader, self.pve), (None, None))
                self.flags[flag] = b'\x00'
        self.reader.snapshot.assert_not_called()

    def test_torn_room_state_and_unknown_flags_are_rejected(self):
        def during_snapshot():
            self.flags[(31, 'IsGameOver')] = b'\x01'
            return self.actor

        self.reader.snapshot.side_effect = during_snapshot
        with self.assertRaisesRegex(RuntimeError, '采样期间变化'):
            _read_battle(self.reader, self.pve)
        self.flags[(31, 'IsGameOver')] = b'\x02'
        with self.assertRaisesRegex(RuntimeError, '标志无效'):
            _read_battle(self.reader, self.pve)
