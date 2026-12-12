from contextlib import nullcontext
from dataclasses import replace
from struct import pack
import sys
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.execution import memory_plugin, ssjj_aim
from macroflow.services import actions


def enemy(identity, boss, x, y=0.0, z=0.0):
    return SimpleNamespace(identity=identity, boss=boss, feet=(x, y, z), center=None)


class TargetSelectionTests(unittest.TestCase):
    def test_boss_wins_over_a_nearer_monster(self):
        camera = (0.0, 0.0, 0.0)
        boss = enemy(1, True, 50.0)
        monster = enemy(2, False, 2.0)
        self.assertIs(ssjj_aim.select_target([boss, monster], camera), boss)

    def test_nearest_monster_is_preferred(self):
        camera = (0.0, 0.0, 0.0)
        far = enemy(3, False, 80.0)
        near = enemy(4, False, 10.0)
        self.assertIs(ssjj_aim.select_target([far, near], camera), near)

    def test_nearest_boss_wins_among_bosses(self):
        camera = (0.0, 0.0, 0.0)
        first, second = enemy(5, True, 30.0), enemy(6, True, 12.0)
        self.assertIs(ssjj_aim.select_target([first, second], camera), second)

    def test_no_target_when_every_enemy_lacks_feet(self):
        camera = (0.0, 0.0, 0.0)
        broken = SimpleNamespace(identity=7, boss=False, feet=None, center=None)
        self.assertIsNone(ssjj_aim.select_target([broken], camera))
        self.assertIsNone(ssjj_aim.select_target([], camera))


class FireCycleTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.clock = lambda: self.now

    def test_hold_mode_fires_while_target_exists(self):
        cycle = ssjj_aim.FireCycle('hold', clock=self.clock)
        self.assertTrue(cycle.wants_fire(True))
        self.assertTrue(cycle.wants_fire(True))
        self.assertFalse(cycle.wants_fire(False))

    def test_tap_mode_clicks_then_waits_for_the_interval(self):
        cycle = ssjj_aim.FireCycle('tap', interval_ms=160, clock=self.clock)
        self.assertTrue(cycle.wants_fire(True))
        self.now = 0.05
        self.assertFalse(cycle.wants_fire(True))
        self.now = 0.20
        self.assertFalse(cycle.wants_fire(True))
        self.now = 0.22
        self.assertTrue(cycle.wants_fire(True))

    def test_burst_mode_holds_then_releases_for_the_interval(self):
        cycle = ssjj_aim.FireCycle('burst', hold_ms=120, interval_ms=160, clock=self.clock)
        self.assertTrue(cycle.wants_fire(True))
        self.now = 0.1
        self.assertTrue(cycle.wants_fire(True))
        self.now = 0.13
        self.assertFalse(cycle.wants_fire(True))
        self.now = 0.28
        self.assertFalse(cycle.wants_fire(True))
        self.now = 0.3
        self.assertTrue(cycle.wants_fire(True))

    def test_losing_the_target_resets_the_cycle(self):
        cycle = ssjj_aim.FireCycle('burst', clock=self.clock)
        self.assertTrue(cycle.wants_fire(True))
        self.now = 0.2
        self.assertFalse(cycle.wants_fire(False))
        self.assertTrue(cycle.wants_fire(True))


class NormalComboTests(unittest.TestCase):
    def test_each_step_holds_and_cooldown_restarts_after_completion(self):
        combo = ssjj_aim.NormalCombo((('2', 200), ('left', 200)), 20_000, started=0)
        self.assertIsNone(combo.tick(19.99, eligible=True))
        self.assertEqual(combo.tick(20., eligible=True), (0, '2'))
        self.assertEqual(combo.tick(20.19, eligible=True), (0, '2'))
        self.assertEqual(combo.tick(20.21, eligible=True), (1, 'left'))
        self.assertIsNone(combo.tick(20.42, eligible=True))
        self.assertIsNone(combo.tick(40.40, eligible=True))
        self.assertEqual(combo.tick(40.43, eligible=True), (0, '2'))

    def test_closing_the_input_route_releases_the_combo_key(self):
        inputs = object.__new__(ssjj_aim._AimInput)
        inputs.combo_vkey = None
        inputs.firing = False
        inputs.route = Mock()
        inputs.set_combo_key(ord('2'))
        inputs.set_combo_key(ord('2'))
        inputs.close()
        self.assertEqual(inputs.route.key.call_args_list, [call(ord('2'), True), call(ord('2'), False)])
        inputs.route.close.assert_called_once_with()

    def test_interruption_does_not_resume_mid_sequence(self):
        combo = ssjj_aim.NormalCombo((('2', 200), ('E', 200)), 20_000, started=0)
        self.assertIsNone(combo.tick(25., eligible=False))
        self.assertEqual(combo.tick(26., eligible=True), (0, '2'))
        self.assertIsNone(combo.tick(26.1, eligible=False))
        self.assertIsNone(combo.tick(30., eligible=True))
        self.assertEqual(combo.tick(46.2, eligible=True), (0, '2'))


class AimPlaybackTests(unittest.TestCase):
    def frame(self, yaw, *, pitch=0.0, tick=1, target_y=0.0, target_id=1, has_target=True,
              dead=False, cursor_locked=True, dead_ids=()):
        return ssjj_aim.AimFrame(
            47, tick, cursor_locked, (0.0, 0.0, 0.0), (yaw, pitch), (-1.0, -1.0),
            ((enemy(target_id, False, 100.0, target_y),) if has_target else ())
            + tuple(SimpleNamespace(identity=identity, boss=False, dead=True, feet=None, center=None)
                    for identity in dead_ids), dead, True,
            actor_position=(0.0, 0.0, 0.0),
        )

    def replay(self, samples, *, seconds=0, fire_mode='hold', pause_after_first_turn=False,
               action_overrides=None, expected_clear=False, turn_results=None, through_player=False):
        from macroflow.execution.player.control import PlaybackStopped

        now = 10.0
        events = []
        reader = Mock()
        reader.snapshot.return_value.map_id = 47
        reader.snapshot.return_value.position = (0.0, 0.0, 0.0)
        reader.snapshot.return_value.on_ground = True
        reader.snapshot.return_value.dead = False
        plugin = SimpleNamespace(
            __name__='ssjj_memory_plugin_for_test',
            SSJJReader=lambda: nullcontext(reader),
            GameUnavailable=type('GameUnavailable', (RuntimeError,), {}),
        )
        pve = SimpleNamespace(read_enemies=Mock(), SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {}))
        player = Mock(paused=False, stop_event=Event(), running=False, _private_execution=False)
        player._route_background_battle_input.return_value = False
        inputs = Mock()
        pending = iter(enumerate(samples, start=1))
        turn_outcomes = iter(turn_results) if turn_results is not None else None

        def read(*_, **__):
            nonlocal now
            try:
                index, (cost, frame) = next(pending)
            except StopIteration:
                player.stop_event.set()
                raise PlaybackStopped()
            now += cost
            events.append(('read', index))
            return frame

        def turn(horizontal, vertical):
            nonlocal now
            events.append(('turn', round(now - 10.0, 3), horizontal, vertical))
            now += .007
            if pause_after_first_turn and not player.wait_while_paused.called:
                player.paused = True
            return next(turn_outcomes) if turn_outcomes is not None else None

        def resume():
            events.append(('resume',))
            player.paused = False

        def sleep(duration):
            nonlocal now
            events.append(('sleep', duration))
            now += duration

        player.wait_while_paused.side_effect = resume
        inputs.turn.side_effect = turn
        inputs.set_fire.side_effect = lambda want: events.append(('fire', want)) if want else None
        action = (actions.action_defaults('ssjj_aim') | {'seconds': seconds, 'fire_mode': fire_mode}
                  | (action_overrides or {}))

        def execute():
            if through_player:
                from macroflow.execution.player.core import CoreMixin
                return CoreMixin._execute_action(player, action, None)
            return ssjj_aim.run_aim_action(player, action)

        with (patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              patch.dict(sys.modules, {f'{plugin.__name__}.ssjj_pve': pve}),
              patch.object(ssjj_aim, '_AimInput', return_value=inputs),
              patch.object(ssjj_aim, 'battle_settled', return_value=False),
              patch.object(ssjj_aim, 'read_aim_frame', side_effect=read),
              patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now, sleep=sleep))):
            if seconds:
                self.assertIsNone(execute())
                self.assertIn('自瞄已达到设定时长', player._log_event.call_args.args[0])
            elif expected_clear:
                self.assertIsNone(execute())
                self.assertIn('没有可瞄准的怪物或 BOSS', player._log_event.call_args.args[0])
            else:
                with self.assertRaises(PlaybackStopped):
                    execute()
        inputs.close.assert_called_once_with()
        return events, inputs

    def test_normal_combo_releases_keyboard_on_switch_to_boss(self):
        boss = replace(self.frame(0.0, tick=8), enemies=(enemy(9, True, 100.),))
        samples = [(.10, self.frame(0.0, tick=tick)) for tick in range(1, 8)] + [(.02, boss)]
        _, inputs = self.replay(samples, action_overrides={
            'normal_combo': [['2', 200], ['left', 200]], 'combo_cooldown_ms': 500,
        })
        self.assertIn(call.set_combo_key(ord('2')), inputs.mock_calls)
        last_hold = max(i for i, c in enumerate(inputs.mock_calls) if c == call.set_combo_key(ord('2')))
        self.assertIn(call.set_combo_key(None), inputs.mock_calls[last_hold + 1:])

    def test_fixed_attack_ignores_enemy_selection_and_fires_only_when_aligned(self):
        samples = [
            (.004, self.frame(-20.0, tick=1, has_target=False)),
            (.004, self.frame(-5.0, tick=2, target_y=-60.0)),
            (.004, self.frame(0.0, tick=3, has_target=False)),
            (.004, self.frame(8.0, tick=4, has_target=False)),
        ]
        events, inputs = self.replay(samples, action_overrides={
            'fixed_target': [100.0, 0.0, 0.0], 'map_id': 47, 'seconds': 3,
        })
        self.assertEqual([event for event in events if event[0] == 'fire'], [('fire', True)])
        self.assertIn(call.set_fire(False), inputs.mock_calls)
        self.assertTrue(any(event[0] == 'turn' for event in events))
        fire = events.index(('fire', True))
        self.assertGreater(fire, events.index(('read', 3)))
        self.assertLess(fire, events.index(('read', 4)))
        self.assertLess(inputs.mock_calls.index(call.set_fire(True)),
                        len(inputs.mock_calls) - 1 - inputs.mock_calls[::-1].index(call.set_fire(False)))
        inputs.press_key.assert_not_called()

    def test_origin_bound_aim_stops_when_initial_position_is_wrong(self):
        with self.assertRaisesRegex(RuntimeError, '站位'):
            self.replay([], action_overrides={'required_origin': [500., 0., 0.], 'map_id': 47})

    def test_origin_bound_aim_stops_when_displaced(self):
        moved = replace(self.frame(0.0, tick=2), actor_position=(0., 0., 70.))
        with self.assertRaisesRegex(RuntimeError, '站位'):
            self.replay([(.004, self.frame(0.0)), (.004, moved)], action_overrides={
                'required_origin': [0., 0., 0.], 'map_id': 47,
            })

    def test_fixed_attack_does_not_fire_on_a_frame_returned_after_timeout(self):
        events, _ = self.replay([
            (.004, self.frame(-20.0, tick=1, has_target=False)),
            (3.10, self.frame(0.0, tick=2, has_target=False)),
        ], seconds=3, action_overrides={'fixed_target': [100.0, 0.0, 0.0], 'map_id': 47})
        self.assertNotIn(('fire', True), events)

    def test_fixed_attack_keeps_nonintegral_millisecond_timeout(self):
        events, _ = self.replay([
            (.004, self.frame(0.0, tick=1, has_target=False)),
            (1.18, self.frame(0.0, tick=2, has_target=False)),
        ], seconds=3, action_overrides={'seconds': 0, 'fixed_duration_ms': 1200,
                                       'fixed_target': [100., 0., 0.], 'map_id': 47})
        self.assertEqual([e for e in events if e[0] == 'fire'], [('fire', True)])

    def test_fixed_attack_checks_map_before_processing_a_frame(self):
        with self.assertRaisesRegex(RuntimeError, '地图 83'):
            self.replay([], action_overrides={'fixed_target': [100.0, 0.0, 0.0],
                                               'map_id': 83, 'seconds': 3})

    def test_clear_delay_respects_source_delay_and_resets_while_frames_are_stale(self):
        samples = [
            (.004, self.frame(0.0, tick=1)),
            (.004, self.frame(0.0, tick=2, has_target=False)),
            (1.60, self.frame(0.0, tick=2, has_target=False)),  # stale, not a clear observation
            (.004, self.frame(0.0, tick=3, has_target=False)),
            *[(.07, self.frame(0.0, tick=tick, has_target=False)) for tick in range(4, 23)],
            (.09, self.frame(0.0, tick=23, has_target=False)),
        ]
        events, _ = self.replay(samples, expected_clear=True,
                                action_overrides={'hold_until_settle': False, 'clear_ms': 2000})
        self.assertEqual([evt for evt in events if evt[0] == 'read'],
                         [('read', i) for i in range(1, len(samples) + 1)])
        self.assertIn(('fire', True), events)

    def test_turn_waits_for_both_axes_then_fresh_target_alignment_before_firing(self):
        samples = [
            (.004, self.frame(-40.0, pitch=-15.0)),
            (.004, self.frame(-20.0, pitch=-15.0, tick=2, target_y=50.0)),
            (.004, self.frame(0.0, pitch=-15.0, tick=3, target_y=80.0)),
            (.004, self.frame(0.0, tick=4, target_y=100.0)),
            (.004, self.frame(0.0, tick=5, target_y=100.0)),
            (.004, self.frame(45.0, tick=6, target_y=100.0)),
        ]
        for mode in ('hold', 'tap', 'burst'):
            with self.subTest(mode=mode):
                events, _ = self.replay(samples, fire_mode=mode)
                self.assertEqual(events, [
                    ('read', 1), ('turn', .004, -40, -15), ('read', 2), ('read', 3), ('read', 4),
                    ('turn', .023, -45, 0), ('read', 5), ('read', 6), ('fire', True),
                ])

    def test_nearer_enemy_does_not_interrupt_the_first_fire_on_the_locked_enemy(self):
        reached = self.frame(0.0, tick=2, target_y=100.0)
        reached = replace(reached, enemies=(*reached.enemies, enemy(2, False, 10.0, -20.0)))
        events, _ = self.replay([(.004, self.frame(-40.0)), (.004, reached),
                                 (.004, replace(reached, tick=3, angles=(45.0, 0.0)))])
        self.assertEqual(events, [
            ('read', 1), ('turn', .004, -40, 0), ('read', 2), ('turn', .015, -45, 0),
            ('read', 3), ('fire', True),
        ])

    def test_pause_clears_turn_confirmation_before_resume(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.004, self.frame(0.0, tick=2, target_y=100.0)),
            (.004, self.frame(45.0, tick=3, target_y=160.0)),
            (.004, self.frame(58.0, tick=4, target_y=160.0)),
        ], pause_after_first_turn=True)
        self.assertEqual(events, [
            ('read', 1), ('turn', .004, -40, 0), ('resume',),
            ('read', 2), ('turn', .015, -45, 0), ('read', 3), ('turn', .026, -13, 0),
            ('read', 4), ('fire', True),
        ])

    def test_regressed_tick_discards_pending_input_until_next_fresh_frame(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0, tick=100)),
            (.004, self.frame(0.0, tick=1)),
            (.004, self.frame(0.0, tick=101, target_y=100.0)),
            (.004, self.frame(45.0, tick=102, target_y=120.0)),
            (.004, self.frame(50.2, tick=103, target_y=120.0)),
        ])
        self.assertEqual(events, [
            ('read', 1), ('turn', .004, -40, 0),
            ('read', 2), ('sleep', .03),
            ('read', 3), ('turn', .049, -45, 0),
            ('read', 4), ('turn', .060, -5, 0), ('read', 5), ('fire', True),
        ])

    def test_old_target_confirmation_does_not_fire_after_a_target_switch(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.004, self.frame(0.0, tick=2, target_id=2, target_y=100.0, dead_ids=(1,))),
            (.004, self.frame(45.0, tick=3, target_id=2, target_y=200.0)),
            (.004, self.frame(63.4, tick=4, target_id=2, target_y=200.0)),
        ])
        self.assertEqual(events, [
            ('read', 1), ('turn', .004, -40, 0),
            ('read', 2), ('turn', .015, -45, 0),
            ('read', 3), ('turn', .026, -18, 0), ('read', 4), ('fire', True),
        ])

    def test_hold_keeps_firing_across_target_switches_until_targets_are_gone(self):
        samples = [
            (.004, self.frame(-40.0)),
            (.004, self.frame(0.0, tick=2)),
            (.080, self.frame(0.0, tick=3, target_id=2, target_y=100.0, dead_ids=(1,))),
            (.080, self.frame(15.0, tick=4, target_id=2, target_y=100.0)),
            (.040, self.frame(45.0, tick=5, target_id=2, target_y=100.0)),
            (.004, self.frame(45.0, tick=6, has_target=False, dead_ids=(2,))),
            (.004, self.frame(45.0, tick=7, target_id=3)),
            (.004, self.frame(0.0, tick=8, target_id=3)),
        ]
        for mode in ('hold', 'tap', 'burst'):
            with self.subTest(mode=mode):
                events, inputs = self.replay(samples, fire_mode=mode)
                firing_frames = []
                for kind, value, *_ in events:
                    if kind == 'read':
                        frame_number = value
                    elif kind == 'fire':
                        firing_frames.append(frame_number)
                if mode == 'hold':
                    self.assertEqual(firing_frames, [2, 3, 4, 5, 8])
                    self.assertEqual(inputs.set_fire.call_args_list,
                                     [call(True), call(True), call(True), call(True), call(False), call(True)])
                else:
                    self.assertEqual(firing_frames, [2, 5, 8])
                    self.assertEqual(inputs.set_fire.call_args_list,
                                     [call(True), call(False), call(True), call(False), call(True)])

    def test_empty_duplicate_tick_releases_fire_without_renewing_from_duplicate_target(self):
        samples = [
            (.004, self.frame(0.0, tick=1)),
            (.004, self.frame(0.0, tick=1, has_target=False)),
            (.004, self.frame(0.0, tick=1)),
        ]
        for mode in ('hold', 'tap', 'burst'):
            with self.subTest(mode=mode):
                events, inputs = self.replay(samples, fire_mode=mode)
                self.assertEqual(events, [
                    ('read', 1), ('fire', True),
                    ('read', 2), ('sleep', .03),
                    ('read', 3), ('sleep', .03),
                ])
                self.assertEqual(inputs.set_fire.call_args_list, [call(True), call(False)])

    def test_stale_confirmation_does_not_fire_or_renew(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.004, self.frame(0.0)),
            (.004, self.frame(0.0, tick=2)),
            (.004, self.frame(0.0, tick=2)),
        ])
        self.assertEqual(events, [
            ('read', 1), ('turn', .004, -40, 0),
            ('read', 2), ('sleep', .03),
            ('read', 3), ('fire', True),
            ('read', 4), ('sleep', .03),
        ])

    def test_unchanged_view_only_retries_after_the_turn_command_expires(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.145, self.frame(-40.0, tick=2)),
            (.006, self.frame(-40.0, tick=3)),
        ])
        self.assertEqual(events, [
            ('read', 1), ('turn', .004, -40.0, 0.0), ('read', 2),
            ('read', 3), ('turn', .162, -40.0, 0.0),
        ])

    def test_action_waits_for_a_moving_camera_after_the_command_lease(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.16, self.frame(-30.0, tick=2)),
            (.04, self.frame(-20.0, tick=3)),
            (.04, self.frame(-10.0, tick=4)),
            (.04, self.frame(0.0, tick=5)),
        ])
        self.assertEqual([event for event in events if event[0] == 'turn'],
                         [('turn', .004, -40, 0)])
        self.assertEqual([event for event in events if event[0] == 'fire'], [('fire', True)])

    def test_action_corrects_partial_feedback_only_after_both_axes_respond(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0, pitch=-15.0)),
            (.16, self.frame(-40.0, pitch=-5.0, tick=2)),
            (.08, self.frame(-40.0, pitch=-5.0, tick=3)),
            (.04, self.frame(-20.0, pitch=-5.0, tick=4)),
            (.07, self.frame(-20.0, pitch=-5.0, tick=5)),
            (.04, self.frame(0.0, tick=6)),
        ])
        self.assertEqual([event for event in events if event[0] == 'turn'],
                         [('turn', .004, -40, -15), ('turn', .361, -20, -5)])
        self.assertEqual([event for event in events if event[0] == 'fire'], [('fire', True)])

    def test_action_retries_an_explicitly_rejected_turn_on_the_next_frame(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.004, self.frame(-40.0, tick=2)),
            (.004, self.frame(0.0, tick=3)),
        ], turn_results=[False, None])
        self.assertEqual([event for event in events if event[0] == 'turn'],
                         [('turn', .004, -40, 0), ('turn', .015, -40, 0)])
        self.assertEqual([event for event in events if event[0] == 'fire'], [('fire', True)])

    def test_input_turn_reports_an_explicit_backend_rejection(self):
        inputs = object.__new__(ssjj_aim._AimInput)
        inputs.route = Mock()
        inputs.route.turn.return_value = False
        self.assertIs(inputs.turn(40, 5), False)

    def test_observed_motion_that_returns_to_start_waits_for_the_response_deadline(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.05, self.frame(-30.0, tick=2)),
            (.15, self.frame(-40.0, tick=3)),
            (.05, self.frame(-40.0, tick=4)),
            (.76, self.frame(-40.0, tick=5)),
            (.004, self.frame(0.0, tick=6)),
        ])
        self.assertEqual([event for event in events if event[0] == 'turn'],
                         [('turn', .004, -40, 0), ('turn', 1.021, -40, 0)])

    def test_motion_on_an_unrequested_axis_does_not_delay_an_unapplied_turn(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.16, self.frame(-40.0, pitch=1.0, tick=2)),
            (.004, self.frame(0.0, tick=3)),
        ])
        self.assertEqual([event for event in events if event[0] == 'turn'],
                         [('turn', .004, -40, 0), ('turn', .171, -40, 1)])

    def test_player_action_corrects_partial_response_then_holds_until_targets_clear(self):
        events, inputs = self.replay([
            (.004, self.frame(-40.0)),
            (.05, self.frame(-20.0, tick=2)),
            (.05, self.frame(-20.0, tick=3)),
            (.06, self.frame(-20.0, tick=4)),
            (.01, self.frame(0.0, tick=5)),
            (.01, self.frame(0.0, tick=6, target_y=100.0)),
            (.01, self.frame(20.0, tick=7, target_y=100.0)),
            (.01, self.frame(20.0, tick=7, has_target=False)),
        ], through_player=True)
        self.assertEqual([event for event in events if event[0] == 'turn'],
                         [('turn', .004, -40, 0), ('turn', .171, -20, 0), ('turn', .198, -45, 0)])
        self.assertEqual(inputs.set_fire.call_args_list, [call(True), call(True), call(True), call(False)])

    def test_fixed_action_waits_for_a_moving_camera_after_the_command_lease(self):
        events, _ = self.replay([
            (.004, self.frame(-40.0)),
            (.16, self.frame(-30.0, tick=2)),
            (.04, self.frame(-20.0, tick=3)),
            (.04, self.frame(-10.0, tick=4)),
            (.04, self.frame(0.0, tick=5)),
            (1., self.frame(0.0, tick=6)),
        ], seconds=1, action_overrides={'fixed_target': [100., 0., 0.], 'map_id': 47})
        self.assertEqual([event for event in events if event[0] == 'turn'],
                         [('turn', .004, -40, 0)])
        self.assertEqual([event for event in events if event[0] == 'fire'], [('fire', True)])

    def test_dead_unlocked_and_empty_frames_keep_idle_polling(self):
        events, _ = self.replay([
            (.004, self.frame(0.0, dead=True)),
            (.004, self.frame(0.0, cursor_locked=False)),
            (.004, self.frame(0.0, has_target=False)),
            (.004, self.frame(0.0, tick=2)),
        ])
        self.assertEqual(events, [
            ('read', 1), ('sleep', .03), ('read', 2), ('sleep', .03),
            ('read', 3), ('sleep', .03), ('read', 4), ('fire', True),
        ])

    def test_station_timer_waits_through_empty_frames_but_stops_on_its_limit(self):
        samples = [(.36, self.frame(0.0, tick=i, has_target=False)) for i in range(1, 4)]
        events, _ = self.replay(samples, seconds=1, action_overrides={
            'map_id': 47, 'required_origin': [0., 0., 0.], 'hold_until_settle': True,
        })
        self.assertEqual([event for event in events if event[0] == 'read'],
                         [('read', 1), ('read', 2), ('read', 3)])
        self.assertNotIn(('fire', True), events)

    def test_station_timer_does_not_treat_wrong_map_as_completion(self):
        wrong = replace(self.frame(0.0, tick=2, has_target=False), map_id=83)
        with self.assertRaisesRegex(RuntimeError, '站位攻击未完成.*地图已变化'):
            self.replay([(.1, self.frame(0.0)), (1.2, wrong)], seconds=1, action_overrides={
                'map_id': 47, 'required_origin': [0., 0., 0.], 'hold_until_settle': True,
            })

    def test_active_target_still_respects_action_duration(self):
        events, _ = self.replay([(.5, self.frame(0.0)), (.5, self.frame(0.0, tick=2))], seconds=1)
        self.assertEqual(events, [('read', 1), ('fire', True), ('read', 2)])


class AimInputTests(unittest.TestCase):
    def test_background_fire_renews_its_lease_and_releases_once(self):
        route = Mock()
        route.combat.return_value = True
        player = Mock()
        reader = Mock(pid=42)
        now = 10.0
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch.object(ssjj_aim, 'player_no_focus', return_value=True),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input', return_value=route),
              patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now))):
            inputs = ssjj_aim._AimInput(player, reader, 47)
            inputs.set_fire(True)
            now += .02
            inputs.set_fire(True)
            route.combat.assert_called_once_with(fire=True, skill=False, lease_ms=150)
            now += .06
            inputs.set_fire(True)
            self.assertEqual(route.combat.call_count, 2)
            inputs.set_fire(False)
            inputs.set_fire(False)
            route.release_combat.assert_called_once_with()


class AimFrameTests(unittest.TestCase):
    def test_raw_input_does_not_double_the_relative_mouse_gain(self):
        reader = Mock(_aim_mouse_config_slot=200)
        reader.static.side_effect = lambda obj: 100 if obj is reader.contexts else 300
        reader.fields.side_effect = lambda obj: {'_sharedInstance': 0, 'MyPlayerEntity': 0}
        reader.ptr.side_effect = {100: 1, 200: 2, 300: 3, '<battleRoom>k__BackingField': 4, 'Data': 5}.__getitem__
        reader.map_id.return_value = 47
        reader.snapshot.return_value = SimpleNamespace(map_id=47, dead=False, client_time=7, on_ground=True)
        reader.field.side_effect = lambda _obj, name: name
        pve = Mock()
        pve.context_entities.return_value = ([99], Mock())
        pve.component_map.side_effect = lambda r, entity: (
            {'GameStateComponent': 40, 'GameOverComponent': 41, 'RoomDataComponent': 42}
            if entity == 99 else {'FovComponent': 4})
        pve.read_enemies.return_value = (47, [enemy(1, False, 100)])
        for raw in (0, 1):
            for reversal in (0, 1):
                with self.subTest(raw=raw, reversal=reversal):
                    values = {
                        'IsGameOver': b'\x00',
                        'CursorState': pack('<i', 0), 'position': pack('<3f', 1, 2, 3),
                        'Yaw': pack('<f', -60), 'Pitch': pack('<f', -10), 'Fov': pack('<i', 45),
                        'MouseSensitivity': pack('<i', 50), 'RawInput': pack('<i', raw),
                        'MouseReversal': pack('<i', reversal),
                    }
                    reader.read.side_effect = lambda field, _size: values[field]
                    with patch.object(ssjj_aim, '_component', return_value=(5, Mock())):
                        frame = ssjj_aim.read_aim_frame(reader, pve)
                    self.assertAlmostEqual(frame.gains[0], -.03)
                    self.assertAlmostEqual(frame.gains[1], .03 if reversal else -.03)


class BattleSettledTests(unittest.TestCase):
    def reader(self, over):
        class Reader:
            contexts = object()
            def static(self, _obj):
                return 0
            def fields(self, _obj):
                return {'_sharedInstance': 0}
            def ptr(self, _slot):
                return 1
            def field(self, obj, name):
                return name
            def read(self, name, _size):
                return b'\x01' if over and name == 'IsGameOver' else b'\x00'
        return Reader()

    def pve(self, has_result=True):
        result = object()
        return SimpleNamespace(
            context_entities=lambda reader, shared, _name: ([result], lambda: None),
            component_map=lambda reader, _entity: ({'GameOverComponent': result} if has_result else {}),
        )

    def test_settle_flag_is_detected(self):
        self.assertTrue(ssjj_aim.battle_settled(self.reader(True), self.pve()))

    def test_missing_component_or_live_battle_is_not_settled(self):
        self.assertFalse(ssjj_aim.battle_settled(self.reader(True), self.pve(has_result=False)))
        self.assertFalse(ssjj_aim.battle_settled(self.reader(False), self.pve()))


class AimReadErrorTests(unittest.TestCase):
    def replay_unavailable_frame(self, *, recover):
        class GameUnavailable(RuntimeError):
            pass

        now = 10.0
        error = GameUnavailable('无效的游戏内存范围')
        reader = Mock()
        reader.snapshot.return_value.map_id = 47
        plugin = SimpleNamespace(
            __name__='ssjj_memory_plugin_for_test',
            SSJJReader=lambda: nullcontext(reader),
            GameUnavailable=GameUnavailable,
        )
        pve = SimpleNamespace(read_enemies=Mock())
        player = Mock(paused=False, stop_event=Event())
        inputs = Mock()
        frame = ssjj_aim.AimFrame(47, 1, True, (0, 0, 0), (0, 0), (-1, -1),
                                 (enemy(1, False, 100.0),), False, True)
        next_frame = replace(frame, tick=2, enemies=())
        reads = 0

        def read(*_):
            nonlocal reads
            reads += 1
            if reads == 1:
                return frame
            if recover and reads == 3:
                return next_frame
            raise error

        def sleep(duration):
            nonlocal now
            now += duration
            self.assertLess(now, 12.0, 'Unusable frames must not keep the action running indefinitely')

        action = actions.action_defaults('ssjj_aim')
        with (patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              patch.dict(sys.modules, {f'{plugin.__name__}.ssjj_pve': pve}),
              patch.object(ssjj_aim, '_AimInput', return_value=inputs),
              patch.object(ssjj_aim, 'read_aim_frame', side_effect=read),
              patch.object(ssjj_aim, 'battle_settled', return_value=True) as settled,
              patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now, sleep=sleep))):
            if recover:
                self.assertIsNone(ssjj_aim.run_aim_action(player, action))
                settled.assert_called_once_with(reader, pve)
                self.assertEqual(reads, 3)
                self.assertIn('对局已结算', player._log_event.call_args.args[0])
            else:
                with self.assertRaisesRegex(RuntimeError, '未确认对局结束.*无效的游戏内存范围') as raised:
                    ssjj_aim.run_aim_action(player, action)
                self.assertIs(raised.exception.__cause__, error)
                settled.assert_not_called()
                self.assertGreater(reads, 2)
        self.assertEqual(inputs.set_fire.call_args_list[:2], [call(True), call(False)])
        inputs.close.assert_called_once_with()

    def test_unavailable_frame_releases_input_and_waits_for_confirmed_settlement(self):
        self.replay_unavailable_frame(recover=True)

    def test_persistent_unavailable_frames_report_failure_instead_of_completion(self):
        self.replay_unavailable_frame(recover=False)

    def test_frame_read_uses_the_exception_type_from_its_own_module(self):
        class GameUnavailable(RuntimeError):
            pass

        reader = Mock()
        reader.snapshot.return_value.map_id = 47
        plugin = SimpleNamespace(
            __name__='ssjj_memory_plugin_for_test',
            SSJJReader=lambda: nullcontext(reader),
            GameUnavailable=GameUnavailable,
        )
        pve = SimpleNamespace(read_enemies=Mock())
        action = actions.action_defaults('ssjj_aim')
        for error, message in (
            (memory_plugin.MemoryPluginUnavailable('load failure'), '内存读取插件不可用'),
            (GameUnavailable('battle exited'), '对局已结束或游戏不可读'),
        ):
            with self.subTest(error=type(error).__name__):
                player = Mock(paused=False)
                player.stop_event.is_set.return_value = False
                inputs = Mock()
                with (patch.object(memory_plugin, 'import_plugin', return_value=plugin),
                      patch.dict(sys.modules, {f'{plugin.__name__}.ssjj_pve': pve}),
                      patch.object(ssjj_aim, '_AimInput', return_value=inputs),
                      patch.object(ssjj_aim, 'read_aim_frame', side_effect=error)):
                    self.assertIsNone(ssjj_aim.run_aim_action(player, action))
                self.assertIn(message, player._log_event.call_args.args[0])
                self.assertIn(str(error), player._log_event.call_args.args[0])
                inputs.close.assert_called_once_with()


class AimActionConfigTests(unittest.TestCase):
    def test_default_action_matches_the_approved_blueprint(self):
        action = actions.action_defaults('ssjj_aim')
        self.assertEqual(action['fire_mode'], 'hold')
        self.assertEqual(action['hold_ms'], 120)
        self.assertEqual(action['interval_ms'], 160)
        self.assertEqual((action['target_point'], action['seconds'], action['use_weapon_skill']),
                         ('feet', 0, False))
        self.assertTrue(action['hold_until_settle'])
        self.assertNotIn('ignore_obstacles', action)
        self.assertEqual(ssjj_aim.aim_config({'ignore_obstacles': False}), ssjj_aim.aim_config({}))
        self.assertEqual(actions.validate_action(action), [])

    def test_invalid_values_are_rejected(self):
        base = actions.action_defaults('ssjj_aim')
        for update in ({'fire_mode': 'spray'}, {'hold_ms': 5}, {'interval_ms': 6000},
                       {'hold_ms': 'abc'}, {'hold_until_settle': 'yes'},
                       {'clear_ms': True}, {'clear_ms': 0}, {'clear_ms': 10001}):
            with self.subTest(update=update):
                self.assertTrue(ssjj_aim.aim_action_error({**base, **update}))

    def test_combo_requires_game_keys_bounded_holds_and_no_fixed_target(self):
        valid = {'normal_combo': [['2', 200], ['left', 200]], 'combo_cooldown_ms': 20000}
        self.assertIsNone(ssjj_aim.aim_action_error(valid))
        for invalid in ({'normal_combo': [['CTRL', 200]]}, {'normal_combo': [['left', 0]]},
                        {'combo_cooldown_ms': True}, {'combo_cooldown_ms': 120001},
                        {'fixed_target': [1, 2, 3], 'map_id': 83, 'seconds': 3}):
            with self.subTest(invalid=invalid):
                self.assertIsNotNone(ssjj_aim.aim_action_error(valid | invalid))

    def test_millisecond_duration_is_exclusive_to_fixed_attack(self):
        exact = {'fixed_target': [1, 2, 3], 'map_id': 83, 'fixed_duration_ms': 5555}
        self.assertIsNone(ssjj_aim.aim_action_error(exact))
        for invalid in ({'fixed_duration_ms': True}, {'fixed_duration_ms': 49},
                        {'fixed_duration_ms': 60001}, {'seconds': 2}):
            with self.subTest(invalid=invalid):
                self.assertIsNotNone(ssjj_aim.aim_action_error(exact | invalid))
        self.assertIsNotNone(ssjj_aim.aim_action_error({'fixed_duration_ms': 1200}))

    def test_fixed_target_requires_known_map_duration_and_finite_coordinates(self):
        base = {'fixed_target': [1, 2, 3], 'map_id': 83, 'seconds': 3}
        self.assertIsNone(ssjj_aim.aim_action_error(base))
        for invalid in ({'fixed_target': [1, 2]}, {'fixed_target': [0, 0, float('inf')]},
                        {'fixed_target': [True, 1, 2]}, {'map_id': 0}, {'seconds': 0}):
            with self.subTest(invalid=invalid):
                self.assertIsNotNone(ssjj_aim.aim_action_error(base | invalid))

    def test_editor_exposes_timing_rows_only_for_the_applicable_modes(self):
        from macroflow.ui.qt.action_editor import ActionDialog

        for mode, duration, interval in (('hold', False, False), ('tap', False, True), ('burst', True, True)):
            with self.subTest(mode=mode):
                dialog = SimpleNamespace(widgets={'fire_mode': Mock(currentData=Mock(return_value=mode))},
                                         _aim_hold_row=Mock(), _aim_interval_row=Mock())
                ActionDialog._sync_aim_fields(dialog)
                dialog._aim_hold_row.setVisible.assert_called_once_with(duration)
                dialog._aim_interval_row.setVisible.assert_called_once_with(interval)

    def test_editor_saves_only_the_attack_cadence_and_keeps_the_total_limit(self):
        from macroflow.ui.qt.action_editor import ActionDialog

        for mode in ('hold', 'tap', 'burst'):
            with self.subTest(mode=mode):
                action = actions.action_defaults('ssjj_aim') | {'delay_ms': 2500}
                dialog = SimpleNamespace(
                    action=action, kind='ssjj_aim', findChildren=Mock(return_value=[]),
                    failure_check=None, failure_editor=None, delay_spin=None,
                    widgets={
                        'fire_mode': Mock(currentData=Mock(return_value=mode)),
                        'target_point': Mock(currentData=Mock(return_value='head')),
                        'seconds': Mock(value=Mock(return_value=12)),
                        'hold_ms': Mock(value=Mock(return_value=180)),
                        'interval_ms': Mock(value=Mock(return_value=1000)),
                        **{key: Mock(isChecked=Mock(return_value=True)) for key in (
                            'use_weapon_skill', 'hold_until_settle',
                        )},
                    },
                )
                saved = ActionDialog._collect(dialog)
                self.assertEqual((saved['fire_mode'], saved['hold_ms'], saved['interval_ms']), (mode, 180, 1000))
                self.assertEqual((saved['delay_ms'], saved['seconds']), (0, 12))

    def test_other_actions_still_save_their_extra_delay(self):
        from macroflow.ui.qt.action_editor import ActionDialog

        kind = 'ssjj_mojin_aim_stop'
        dialog = SimpleNamespace(action=actions.action_defaults(kind), kind=kind, widgets={},
                                 findChildren=Mock(return_value=[]), failure_check=None, failure_editor=None,
                                 delay_spin=Mock(value=Mock(return_value=2500)))
        self.assertEqual(ActionDialog._collect(dialog)['delay_ms'], 2500)

    def test_summaries_show_mode_and_timings(self):
        base = actions.action_defaults('ssjj_aim')
        self.assertIn('长按攻击', actions.action_summary(base)[1])
        tap = {**base, 'fire_mode': 'tap'}
        self.assertIn('点射', actions.action_summary(tap)[1])
        self.assertIn('间隔 160', actions.action_summary(tap)[1])
        burst = {**base, 'fire_mode': 'burst', 'hold_ms': 120}
        detail = actions.action_summary(burst)[1]
        self.assertIn('连射', detail)
        self.assertIn('按住 120', detail)




class AimEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        from PySide6.QtWidgets import QApplication
        arguments = [__file__]
        if 'QT_QPA_PLATFORM' not in os.environ:
            arguments += ['-platform', 'offscreen']
        cls.app = QApplication.instance() or QApplication(arguments)

    def dialog(self, action=None):
        from macroflow.ui.qt.action_editor import ActionDialog
        return ActionDialog(None, action or actions.action_defaults('ssjj_aim'))

    def test_mode_switch_shows_only_the_relevant_timing_fields(self):
        from PySide6.QtWidgets import QLabel

        dialog = self.dialog()
        self.addCleanup(dialog.deleteLater)
        self.assertIsNone(dialog.delay_spin)
        labels = {label.text() for label in dialog.findChildren(QLabel)}
        self.assertTrue({'每轮开火 (ms)', '攻击间隔 (ms)', '总时长 (s)'} <= labels)
        self.assertNotIn('额外延迟（ms）', labels)
        mode = dialog.widgets['fire_mode']
        self.assertTrue(dialog._aim_hold_row.isHidden())
        self.assertTrue(dialog._aim_interval_row.isHidden())
        mode.setCurrentIndex(mode.findData('tap'))
        self.assertTrue(dialog._aim_hold_row.isHidden())
        self.assertFalse(dialog._aim_interval_row.isHidden())
        mode.setCurrentIndex(mode.findData('burst'))
        self.assertFalse(dialog._aim_hold_row.isHidden())
        self.assertFalse(dialog._aim_interval_row.isHidden())
        mode.setCurrentIndex(mode.findData('hold'))
        self.assertTrue(dialog._aim_hold_row.isHidden())
        self.assertTrue(dialog._aim_interval_row.isHidden())

    def test_collect_returns_the_three_approved_values(self):
        dialog = self.dialog()
        self.addCleanup(dialog.deleteLater)
        mode = dialog.widgets['fire_mode']
        mode.setCurrentIndex(mode.findData('burst'))
        dialog.widgets['hold_ms'].setValue(180)
        dialog.widgets['interval_ms'].setValue(220)
        target = dialog.widgets['target_point']
        target.setCurrentIndex(target.findData('head'))
        dialog.widgets['seconds'].setValue(12)
        dialog.widgets['use_weapon_skill'].setChecked(True)
        dialog.widgets['hold_until_settle'].setChecked(False)
        result = dialog._collect()
        self.assertEqual((result['fire_mode'], result['hold_ms'], result['interval_ms']),
                         ('burst', 180, 220))
        self.assertEqual((result['target_point'], result['seconds'], result['use_weapon_skill']),
                         ('head', 12, True))
        self.assertFalse(result['hold_until_settle'])
        self.assertNotIn('ignore_obstacles', result)
        summary = actions.action_summary(result)[1]
        self.assertIn('头部', summary)
        self.assertIn('自动 E', summary)
        self.assertNotIn('持续到结算', summary)


if __name__ == '__main__':
    unittest.main()
