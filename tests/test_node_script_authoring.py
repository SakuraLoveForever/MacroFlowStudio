from contextlib import nullcontext
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import sys
import io
import json
import unittest
from unittest.mock import Mock, call, patch

from macroflow import script_code
from macroflow.core import storage
from macroflow.execution import memory_plugin, ssjj_aim, ssjj_numbered_route as routes
from macroflow.execution.ssjj_challenge_progress import (
    ChallengeMessage, DOOR_ACTIVE, DOOR_BREAK, DOOR_INACTIVE,
)
from macroflow.services.actions import validate_action
from macroflow.services import source_actions


PLAN = '''from macroflow.script_code import sequence, 寻路到, 原地自瞄, 红门攻击, Boss战

def build_script():
    return sequence(
        寻路到(2, 途中接战=True),
        原地自瞄(无目标秒数=2),
        红门攻击(3, 抬高=80, 超时秒数=30),
        寻路到(4),
        Boss战(加成=[['3', 200], ['E', 200]], 加成冷却秒数=20, 超时秒数=300),
        map_id=47, route_slot=1,
    )
'''


class NodePlanTests(unittest.TestCase):
    def test_source_slot_uses_source_order_not_underlying_node_ids(self):
        graph = ({19: (1, 2, 3), 2: (4, 5, 6)}, [])
        with TemporaryDirectory() as folder, patch.object(storage, 'BASE_DIR', Path(folder)), \
                patch('macroflow.execution.ssjj_navigation_planner.load_navigation_graph', return_value=graph):
            route = routes.numbered_route_slot(47, 1)
        self.assertEqual(route.point(1), (1, 2, 3))
        self.assertEqual(route.point(2), (4, 5, 6))

    def test_complete_plan_parses_and_roundtrips_without_executing_source(self):
        points = ((0, 0, 0), (100, 0, 0), (200, 0, 0), (300, 0, 0))
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'authored.py'
            path.write_text(PLAN, encoding='utf8')
            with patch.object(routes, 'load_route_slot', return_value=points):
                script = storage.load_script(path, strict=True)
            move, clear, door, end, boss = script.actions
            self.assertEqual(door['fixed_target'], [200, 0, 80])
            self.assertEqual(door['required_origin'], [100, 0, 0])
            self.assertEqual(door['completion'], 'red_door')
            self.assertEqual(boss['completion'], 'boss')
            self.assertEqual(boss['required_origin'], [300, 0, 0])
            self.assertEqual(boss['boss_combo'], [['3', 200], ['E', 200]])
            for action in script.actions:
                self.assertEqual(validate_action(action), [])
            for suffix in ('.json', '.py'):
                output = Path(folder) / ('saved' + suffix)
                storage.save_script(script, output)
                self.assertEqual(storage.load_script(output, strict=True).actions, script.actions)

    def test_door_requires_a_reached_stand(self):
        factory = getattr(script_code, '红门攻击', None)
        self.assertIsNotNone(factory)
        with self.assertRaisesRegex(ValueError, '站位'):
            script_code.sequence(factory((100, 0, 80)), map_id=47)

    def test_saved_source_override_and_empty_override_are_not_replaced(self):
        with TemporaryDirectory() as folder, patch.object(storage, 'BASE_DIR', Path(folder)), \
                patch('macroflow.execution.ssjj_navigation_planner.load_navigation_graph') as graph:
            from macroflow.execution.ssjj_navigation_slots import save_route_slot
            save_route_slot(47, 1, [(7, 8, 9)])
            self.assertEqual(routes.numbered_route_slot(47, 1).point(1), (7, 8, 9))
            saved = Path(folder) / 'scripts/python/ssjj_navigation_slots/47-1-network.json'
            saved.write_text('{"nodes": [], "edges": []}', encoding='utf8')
            with self.assertRaisesRegex(ValueError, '编号点'):
                routes.numbered_route_slot(47, 1)
            graph.assert_not_called()

    def test_missing_custom_slots_and_invalid_numbers_are_errors(self):
        with TemporaryDirectory() as folder, patch.object(storage, 'BASE_DIR', Path(folder)):
            for slot in (2,):
                with self.assertRaisesRegex(ValueError, '编号点'):
                    routes.numbered_route_slot(47, slot)
            for map_id, slot in ((True, 1), (0, 1), (47, 0), (47, 3), (47, 4)):
                with self.assertRaises(ValueError):
                    routes.numbered_route_slot(map_id, slot)
        route = routes.NumberedRoute(47, {1: (0, 0, 0)}, frozenset(), {})
        with self.assertRaisesRegex(ValueError, '编号'):
            route.point(2)

    def test_named_door_target_is_not_the_walking_stand(self):
        route = routes.NumberedRoute(47, {1: (0, 0, 0)}, frozenset(), {'门': (100, 0, 80)})
        with patch.object(routes, 'load_numbered_route', return_value=route):
            move, door = script_code.sequence(script_code.寻路到(1), script_code.红门攻击('门'), route='门.json')
        self.assertEqual(door['required_origin'], [0, 0, 0])
        self.assertEqual(door['fixed_target'], [100, 0, 80])
        self.assertEqual(door['map_id'], 47)

    def test_local_edits_keep_compact_factories_and_unit_aliases(self):
        points = ((0, 0, 0), (100, 0, 0), (200, 0, 0), (300, 0, 0))
        with patch.object(routes, 'load_route_slot', return_value=points):
            script, spans = source_actions.parse_source(PLAN, Path('editable.py'))
            edited = dict(script.actions[-1], boss_combo_cooldown_ms=1000, timeout_seconds=90)
            text, _ = source_actions.replace_action(PLAN, Path('editable.py'), spans[-1], edited)
            self.assertIn('Boss战(加成=', text)
            self.assertIn('加成冷却秒数=1.0', text)
            self.assertIn('超时秒数=90', text)
            self.assertIn('红门攻击(3, 抬高=80', text)
            restored, _ = source_actions.parse_source(text, Path('editable.py'))
            self.assertEqual(restored.actions[-1]['boss_combo_cooldown_ms'], 1000)

    def test_boss_factory_and_source_edit_reject_disabling_settlement_condition(self):
        with self.assertRaisesRegex(ValueError, 'Boss.*结算'):
            script_code.Boss战(hold_until_settle=False)
        self.assertTrue(script_code.Boss战(hold_until_settle=True)['hold_until_settle'])
        points = ((0, 0, 0), (100, 0, 0), (200, 0, 0), (300, 0, 0))
        with patch.object(routes, 'load_route_slot', return_value=points):
            script, spans = source_actions.parse_source(PLAN, Path('editable.py'))
            edited = dict(script.actions[-1], hold_until_settle=False)
            self.assertTrue(validate_action(edited))
            with self.assertRaisesRegex(ValueError, 'Boss.*结算'):
                source_actions.replace_action(PLAN, Path('editable.py'), spans[-1], edited)

    def test_documented_template_parses_with_real_industrial_graph(self):
        text = Path('docs/node-script-authoring.md').read_text(encoding='utf8')
        source = text.split('```python\n', 1)[1].split('```', 1)[0]
        with TemporaryDirectory() as folder:
            file = Path(folder) / 'documented.py'
            file.write_text(source, encoding='utf8')
            script = storage.load_script(file, strict=True)
        self.assertEqual(len(script.actions), 5)
        for action in script.actions:
            self.assertEqual(validate_action(action), [])

    def test_read_only_node_tool_uses_the_same_ordinals_and_exposes_source_ids(self):
        from tools.list_route_nodes import main
        output = io.StringIO()
        with patch('tools.list_route_nodes.route_slot_points', return_value=(((1, 2, 3), (4, 5, 6)), (99, 7))), \
                redirect_stdout(output):
            main(['47'])
        rows = json.loads(output.getvalue())['points']
        self.assertEqual(rows, [{'number': 1, 'position': [1, 2, 3], 'source_id': 99},
                                {'number': 2, 'position': [4, 5, 6], 'source_id': 7}])

    def test_read_only_tool_lists_ready_map_names_before_node_selection(self):
        from tools.list_route_nodes import main
        output = io.StringIO()
        with redirect_stdout(output):
            main(['--maps'])
        rows = json.loads(output.getvalue())
        self.assertIn({'map_id': 100001, 'name': '工业区01'}, rows)

    def test_invalid_task_configuration_is_rejected(self):
        base = {'type': 'ssjj_aim', 'completion': 'boss', 'map_id': 47, 'required_origin': [0, 0, 0],
                'timeout_seconds': 120}
        self.assertEqual(validate_action(base), [])
        for invalid in ({'completion': 'unknown'}, {'timeout_seconds': 0}, {'timeout_seconds': True},
                        {'timeout_seconds': float('nan')}, {'seconds': 2}, {'required_origin': None},
                        {'fixed_target': [1, 2, 3]}, {'boss_combo': [['CTRL', 100]]},
                        {'boss_combo': [['3', 1]]}, {'boss_combo_cooldown_ms': True},
                        {'normal_combo': [['3', 100]]}):
            with self.subTest(invalid=invalid):
                self.assertTrue(validate_action(base | invalid))


class RoomEvidenceTests(unittest.TestCase):
    def test_actual_frame_reader_checks_room_and_exposes_settlement_identity(self):
        reader = Mock(contexts=1)
        reader.map_id.return_value = 47
        reader.snapshot.return_value = SimpleNamespace(map_id=47, client_time=8, dead=False,
                                                       on_ground=True, position=(1, 2, 3))
        reader.static.return_value = 10
        reader.fields.return_value = {'_sharedInstance': 20}
        reader.field.side_effect = lambda owner, name: { (100, '<battleRoom>k__BackingField'): 31,
                                                        (42, 'Data'): 32, (41, 'IsGameOver'): 33}[owner, name]
        reader.ptr.side_effect = lambda slot: {30: 100, 31: 200, 32: 300}[slot]
        reader.read.return_value = b'\x01'
        checked = Mock()
        pve = SimpleNamespace(context_entities=Mock(return_value=((1,), checked)),
                              component_map=Mock(return_value={'GameStateComponent': 40, 'GameOverComponent': 41,
                                                               'RoomDataComponent': 42}),
                              SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {}))
        frame = ssjj_aim.read_aim_frame(reader, pve)
        self.assertEqual(frame.session, (47, 100, 200, 40, 300))
        self.assertTrue(frame.settled)
        checked.assert_called_once_with()
        pve.context_entities.assert_called_once_with(reader, 100, 'battleRoom')

    def test_actual_settled_reader_rejects_replaced_room(self):
        reader = Mock(contexts=1)
        reader.map_id.return_value = 47
        reader.snapshot.return_value = SimpleNamespace(map_id=47, client_time=8, dead=False,
                                                       on_ground=True, position=(1, 2, 3))
        reader.static.return_value = 10
        reader.fields.return_value = {'_sharedInstance': 20}
        reader.field.side_effect = lambda owner, name: { (100, '<battleRoom>k__BackingField'): 31,
                                                        (42, 'Data'): 32, (41, 'IsGameOver'): 33}[owner, name]
        rooms = iter((200, 201))
        reader.ptr.side_effect = lambda slot: next(rooms) if slot == 31 else {30: 100, 32: 300}[slot]
        reader.read.return_value = b'\x01'
        changed = type('SnapshotChanged', (RuntimeError,), {})
        pve = SimpleNamespace(context_entities=Mock(return_value=((1,), Mock())),
                              component_map=Mock(return_value={'GameStateComponent': 40, 'GameOverComponent': 41,
                                                               'RoomDataComponent': 42}), SnapshotChanged=changed)
        with self.assertRaises(changed):
            ssjj_aim.read_aim_frame(reader, pve)


class NodeCombatTests(unittest.TestCase):
    def frame(self, tick, *, boss=False, empty=False, **fields):
        enemy = SimpleNamespace(identity=1, boss=boss, dead=False, feet=(100, 0, 0), center=None)
        return ssjj_aim.AimFrame(47, tick, True, (0, 0, 0), (0, 0), (-1, -1),
                                () if empty else (enemy,), False, True,
                                actor_position=(0, 0, 0), session=(47, 1, 2, 3, 4), **fields)

    def run_action(self, frames, *, mode, messages=(), timeout=2, after_read=None, after_message=None,
                   read_cost=.03, **options):
        now = 0.
        pending = iter(frames)
        previous = frames[-1]
        reader = Mock()
        reader.snapshot.return_value = SimpleNamespace(map_id=47, position=(0, 0, 0), dead=False, on_ground=True)
        plugin = SimpleNamespace(__name__='node_aim_memory', SSJJReader=lambda: nullcontext(reader),
                                 GameUnavailable=type('GameUnavailable', (RuntimeError,), {}))
        pve = SimpleNamespace(read_enemies=Mock(), SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {}))
        player = SimpleNamespace(paused=False, stop_event=Event(), _log_event=Mock(), wait_while_paused=Mock())
        inputs = Mock()
        self.inputs, self.player = inputs, player
        self.key_times = []
        inputs.set_combo_key.side_effect = lambda key: self.key_times.append((now, key))

        def read(*args, **kwargs):
            nonlocal now, previous
            now += read_cost
            previous = next(pending, previous)
            if after_read:
                after_read(player, previous)
            return previous

        def sleep(seconds):
            nonlocal now
            now += seconds

        message_iter = iter(messages)
        last_message = None

        def message(_reader):
            nonlocal last_message
            value = next(message_iter, None)
            if value is not None:
                last_message = ChallengeMessage(1, value[0], value[1], None)
                if after_message:
                    after_message(player, value[1])
            return 47, last_message

        action = {'type': 'ssjj_aim', 'completion': mode, 'timeout_seconds': timeout,
                  'map_id': 47, 'required_origin': [0, 0, 0], 'seconds': 0,
                  'use_weapon_skill': False, **options}
        with patch.object(memory_plugin, 'import_plugin', return_value=plugin), \
                patch.dict(sys.modules, {plugin.__name__ + '.ssjj_pve': pve}), \
                patch.object(ssjj_aim, 'read_aim_frame', side_effect=read), \
                patch.object(ssjj_aim, '_AimInput', return_value=inputs), \
                patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now, sleep=sleep)), \
                patch('macroflow.execution.ssjj_challenge_progress.read_challenge_message', side_effect=message):
            try:
                return ssjj_aim.run_aim_action(player, action)
            finally:
                inputs.close.assert_called_once_with()

    def test_door_break_requires_fresh_active_and_break_then_stops_fire(self):
        self.run_action([self.frame(i, empty=True) for i in range(1, 6)], mode='red_door',
                        fixed_target=[100, 0, 0], messages=[(1, DOOR_ACTIVE), (2, DOOR_ACTIVE), (3, DOOR_BREAK)])
        self.assertIn(call.set_fire(True), self.inputs.mock_calls)
        self.assertIn(call.set_fire(False), self.inputs.mock_calls)

    def test_initial_active_followed_immediately_by_break_is_sufficient_evidence(self):
        self.run_action([self.frame(i, empty=True) for i in range(1, 40)], mode='red_door', timeout=1,
                        fixed_target=[100, 0, 80], messages=[(1, DOOR_ACTIVE), (2, DOOR_BREAK)])

    def test_room_replaced_during_door_message_read_prevents_success_and_input(self):
        actual_room = {'id': (47, 1, 2, 3, 4)}
        replaced_at = {}

        def read(player, frame):
            self.assertEqual(frame.session, actual_room['id'])

        def message(player, kind):
            if kind == DOOR_BREAK:
                replaced_at['calls'] = len(self.inputs.mock_calls)
                actual_room['id'] = (47, 8, 9, 10, 11)

        frames = [self.frame(1, empty=True), self.frame(2, empty=True)]
        frames += [replace(self.frame(i, empty=True), session=(47, 8, 9, 10, 11)) for i in range(3, 40)]
        following = Mock()
        with self.assertRaisesRegex(RuntimeError, '对局|房间'):
            self.run_action(frames, mode='red_door', timeout=1, fixed_target=[100, 0, 80],
                            messages=[(1, DOOR_ACTIVE), (2, DOOR_ACTIVE), (3, DOOR_BREAK)],
                            after_read=read, after_message=message)
            following()
        following.assert_not_called()
        self.assertEqual(self.inputs.mock_calls[replaced_at['calls']:], [call.close()])

    def test_initial_door_confirmation_rechecks_room_actor_and_frame_freshness(self):
        original = self.frame(1, empty=True)
        for changed, error, message in (
            (replace(self.frame(2, empty=True), session=(47, 8, 9, 10, 11)), RuntimeError, '对局'),
            (replace(self.frame(2, empty=True), dead=True), RuntimeError, '死亡'),
            (replace(self.frame(2, empty=True), settled=True), RuntimeError, '结算'),
            (replace(self.frame(2, empty=True), actor_position=(200, 0, 0)), RuntimeError, '站位'),
            (replace(self.frame(2, empty=True), on_ground=False), RuntimeError, '站位'),
            (replace(self.frame(2, empty=True), cursor_locked=False), TimeoutError, '超时'),
            (self.frame(1, empty=True), TimeoutError, '超时'),
        ):
            with self.subTest(changed=changed):
                with self.assertRaisesRegex(error, message):
                    self.run_action([original, changed], mode='red_door', timeout=1,
                                    fixed_target=[100, 0, 80], messages=[(1, DOOR_ACTIVE), (2, DOOR_BREAK)])
                self.assertNotIn(call.set_fire(True), self.inputs.mock_calls)

    def test_pause_during_initial_door_message_defers_completion_until_resume(self):
        def pause(player, kind):
            if kind == DOOR_BREAK:
                player.paused = True
                player.wait_while_paused.side_effect = lambda: setattr(player, 'paused', False)

        self.run_action([self.frame(i, empty=True) for i in range(1, 8)], mode='red_door',
                        fixed_target=[100, 0, 80], messages=[(1, DOOR_ACTIVE), (2, DOOR_BREAK)],
                        after_message=pause)
        self.player.wait_while_paused.assert_called_once_with()
        self.assertNotIn(call.set_fire(True), self.inputs.mock_calls)

    def test_old_broken_door_never_authorizes_success(self):
        with self.assertRaises(TimeoutError):
            self.run_action([self.frame(i, empty=True) for i in range(1, 40)], mode='red_door',
                            fixed_target=[100, 0, 0], messages=[(1, DOOR_BREAK)], timeout=1)
        self.assertNotIn(call.set_fire(True), self.inputs.mock_calls)

    def test_boss_boost_is_immediate_and_not_sent_at_mobs(self):
        frames = [self.frame(1), self.frame(2, boss=True), self.frame(3, boss=True),
                  replace(self.frame(4, empty=True), settled=True, cursor_locked=False)]
        self.run_action(frames, mode='boss', boss_combo=[['3', 50]], boss_combo_cooldown_ms=500)
        starts = [time for time, key in self.key_times if key == ord('3')]
        self.assertEqual(len(starts), 1)
        self.assertLess(starts[0], .2)

    def test_settlement_without_boss_is_failure(self):
        with self.assertRaisesRegex(RuntimeError, 'Boss'):
            self.run_action([replace(self.frame(1, empty=True), settled=True)], mode='boss')

    def test_same_map_room_change_is_not_success(self):
        with self.assertRaisesRegex(RuntimeError, '对局'):
            self.run_action([self.frame(1, boss=True),
                             replace(self.frame(2, empty=True), session=(47, 8, 9, 10, 11), settled=True)],
                            mode='boss')

    def test_map_change_is_not_settlement_success_even_with_old_session(self):
        with self.assertRaisesRegex(RuntimeError, '地图'):
            self.run_action([self.frame(1, boss=True),
                             replace(self.frame(2, empty=True), map_id=83, settled=True)], mode='boss')

    def test_duplicate_frame_does_not_supply_boss_or_break_evidence(self):
        with self.assertRaises(TimeoutError):
            self.run_action([self.frame(1), self.frame(1, boss=True)], mode='boss', timeout=1,
                            boss_combo=[['3', 100]])
        self.assertFalse(any(key is not None for _, key in self.key_times))
        with self.assertRaises(TimeoutError):
            self.run_action([self.frame(1, empty=True)], mode='red_door', timeout=1,
                            fixed_target=[100, 0, 80], messages=[(1, DOOR_ACTIVE), (2, DOOR_ACTIVE), (3, DOOR_BREAK)])

    def test_slow_frames_do_not_fire_or_start_boss_boost(self):
        with self.assertRaises(TimeoutError):
            self.run_action([self.frame(i, boss=True) for i in range(1, 8)], mode='boss', timeout=1,
                            read_cost=.2, boss_combo=[['3', 100]])
        self.assertFalse(any(key is not None for _, key in self.key_times))
        self.assertNotIn(call.set_fire(True), self.inputs.mock_calls)

    def test_settled_duplicate_and_dead_boss_frames_fail(self):
        with self.assertRaises(TimeoutError):
            self.run_action([self.frame(1, boss=True), replace(self.frame(1, empty=True), settled=True)],
                            mode='boss', timeout=1)
        with self.assertRaisesRegex(RuntimeError, '死亡'):
            self.run_action([self.frame(1, boss=True), replace(self.frame(2), dead=True, settled=True)], mode='boss')

    def test_regressing_then_rising_old_boss_ticks_never_authorize_boost_or_settlement(self):
        frames = [self.frame(100), self.frame(1), self.frame(2, boss=True),
                  replace(self.frame(3, empty=True), settled=True)]
        with self.assertRaises(TimeoutError):
            self.run_action(frames, mode='boss', timeout=1, boss_combo=[['3', 50]])
        self.assertFalse(any(key is not None for _, key in self.key_times))

    def test_regressing_then_rising_old_door_ticks_never_authorize_break(self):
        frames = [self.frame(100, empty=True), self.frame(101, empty=True),
                  self.frame(1, empty=True), self.frame(2, empty=True)]
        with self.assertRaises(TimeoutError):
            self.run_action(frames, mode='red_door', timeout=1, fixed_target=[100, 0, 80],
                            messages=[(1, DOOR_ACTIVE), (2, DOOR_ACTIVE), (3, DOOR_ACTIVE), (4, DOOR_BREAK)])

    def test_boss_without_a_nonzero_aim_ray_is_observed_but_does_not_start_boost(self):
        frame = self.frame(1, boss=True)
        frame.enemies[0].center = (0, 0, 64)
        frame = replace(frame, camera=(0, 0, 64))
        self.run_action([frame, replace(self.frame(2, empty=True), settled=True)], mode='boss',
                        target_point='center', boss_combo=[['3', 50]])
        self.assertFalse(any(key is not None for _, key in self.key_times))
        self.assertNotIn(call.set_fire(True), self.inputs.mock_calls)

    def test_stop_after_read_prevents_input_and_next_action(self):
        from macroflow.execution.player.control import PlaybackStopped
        following = Mock()
        with self.assertRaises(PlaybackStopped):
            self.run_action([self.frame(1, boss=True)], mode='boss', boss_combo=[['3', 100]],
                            after_read=lambda player, frame: player.stop_event.set())
            following()
        following.assert_not_called()
        self.assertNotIn(call.set_fire(True), self.inputs.mock_calls)
        self.assertFalse(any(key is not None for _, key in self.key_times))

    def test_boss_combo_waits_for_cooldown_and_releases_when_boss_lost(self):
        frames = [self.frame(i, boss=True) for i in range(1, 15)] + [self.frame(15)]
        frames += [self.frame(i, boss=True) for i in range(16, 23)]
        frames += [replace(self.frame(23, empty=True), settled=True)]
        self.run_action(frames, mode='boss', boss_combo=[['3', 50]], boss_combo_cooldown_ms=500)
        starts = [time for time, key in self.key_times if key == ord('3')]
        self.assertGreaterEqual(len(starts), 2)
        self.assertTrue(all(b - a >= .55 for a, b in zip(starts, starts[1:])))
        self.assertIn(call.set_combo_key(None), self.inputs.mock_calls)

    def test_inactive_door_does_not_accept_break_without_reactivation(self):
        with self.assertRaises(TimeoutError):
            self.run_action([self.frame(i, empty=True) for i in range(1, 40)], mode='red_door', timeout=1,
                            fixed_target=[100, 0, 80],
                            messages=[(1, DOOR_ACTIVE), (2, DOOR_ACTIVE), (3, DOOR_INACTIVE), (4, DOOR_BREAK)])

    def test_pause_releases_boost_and_resumes_without_immediate_retrigger(self):
        paused_once = False

        def pause(player, frame):
            nonlocal paused_once
            if frame.tick == 2 and not paused_once:
                paused_once = True
                player.paused = True
                player.wait_while_paused.side_effect = lambda: setattr(player, 'paused', False)

        frames = [self.frame(i, boss=True) for i in range(1, 6)]
        frames += [replace(self.frame(6, empty=True), settled=True)]
        self.run_action(frames, mode='boss', boss_combo=[['3', 200]], after_read=pause)
        starts = [key for _, key in self.key_times if key == ord('3')]
        self.assertEqual(len(starts), 1)
        self.assertIn(call.set_combo_key(None), self.inputs.mock_calls)

    def test_red_door_timeout_prevents_the_next_navigation_action(self):
        following = Mock()
        with self.assertRaises(TimeoutError):
            self.run_action([self.frame(i, empty=True) for i in range(1, 40)], mode='red_door', timeout=1,
                            fixed_target=[100, 0, 80], messages=[(1, DOOR_ACTIVE)])
            following()
        following.assert_not_called()

    def test_stop_during_door_evidence_read_prevents_success(self):
        from macroflow.execution.player.control import PlaybackStopped
        with self.assertRaises(PlaybackStopped):
            self.run_action([self.frame(i, empty=True) for i in range(1, 8)], mode='red_door',
                            fixed_target=[100, 0, 80],
                            messages=[(1, DOOR_ACTIVE), (2, DOOR_ACTIVE), (3, DOOR_BREAK)],
                            after_message=lambda player, kind: player.stop_event.set() if kind == DOOR_BREAK else None)


if __name__ == '__main__':
    unittest.main()
