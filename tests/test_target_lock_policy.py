"""Boss-first, death-confirmed locks through the actual aim controllers."""
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import memory_plugin, motion_geometry as geometry, ssjj_aim
from macroflow.execution.mojin_combat import MojinCombat
from macroflow.execution import ssjj_challenge_stations as stations
from tools import ssjj_mojin_attack as mojin
from tools import ssjj_mojin_actions as mojin_actions


ORIGIN = (0., 0., 0.)
SCOPE = (109000, 1, 2, 3, 4)


def enemy(identity, x=100., y=0., *, boss=False, dead=False, feet=True):
    return SimpleNamespace(identity=identity, boss=boss, dead=dead,
                           feet=(x, y, 0.) if feet else None, center=(x, y, 10.))


class TargetLockPolicyTests(unittest.TestCase):
    def lock(self):
        self.assertTrue(hasattr(geometry, 'TargetLock'), 'A target lock must outlive a turn')
        return geometry.TargetLock()

    def test_stateless_selection_prioritizes_boss_over_nearer_minor(self):
        minor, boss = enemy(1, 2), enemy(2, 100, boss=True)
        self.assertIs(geometry.select_target((minor, boss), ORIGIN), boss)

    def test_stateless_selection_does_not_fall_back_to_minor_when_boss_lacks_point(self):
        minor, boss = enemy(1), enemy(2, boss=True, feet=False)
        boss.center = None
        self.assertIsNone(geometry.select_target((minor, boss), ORIGIN))

    def test_initial_minor_selection_skips_enemy_without_any_point(self):
        lock = self.lock()
        invalid = enemy(1, feet=False)
        invalid.center = None
        self.assertIsNone(lock.select((invalid,), ORIGIN))
        self.assertIsNone(lock.identity)
        valid = enemy(2)
        self.assertIs(lock.select((invalid, valid), ORIGIN), valid)

    def test_other_known_boss_survives_missing_frames_after_current_boss_dies(self):
        lock = self.lock()
        a, b, minor = enemy(1, boss=True), enemy(2, 200, boss=True), enemy(3, 10)
        self.assertIs(lock.select((a, b, minor), ORIGIN), a)
        self.assertIsNone(lock.select((enemy(1, boss=True, dead=True), minor), ORIGIN))
        self.assertTrue(lock.has_known_bosses)
        self.assertIsNone(lock.identity)
        self.assertIsNone(lock.select((minor,), ORIGIN))
        b.feet = (300., 0., 0.)
        self.assertIs(lock.select((minor, b), ORIGIN), b)
        self.assertIs(lock.select((enemy(2, boss=True, dead=True), minor), ORIGIN), minor)
        self.assertFalse(lock.has_known_bosses)
        lock.clear()
        self.assertFalse(lock.has_known_bosses)

    def test_same_class_lock_survives_distance_reordering_and_missing_frame(self):
        lock = self.lock()
        a, b = enemy(1, 10), enemy(2, 20)
        self.assertIs(lock.select((b, a), ORIGIN), a)
        a.feet = (30., 0., 0.)
        self.assertIs(lock.select((b, a), ORIGIN), a)
        self.assertIsNone(lock.select((b,), ORIGIN))
        self.assertEqual(lock.identity, 1)
        self.assertIs(lock.select((b, a), ORIGIN), a)

    def test_boss_preempts_minor_but_not_another_living_boss(self):
        lock = self.lock()
        minor, a, b = enemy(1), enemy(2, 200, boss=True), enemy(3, 300, boss=True)
        self.assertIs(lock.select((minor,), ORIGIN), minor)
        self.assertIs(lock.select((minor, a, b), ORIGIN), a)
        b.feet = (10., 0., 0.)
        self.assertIs(lock.select((minor, a, b), ORIGIN), a)
        self.assertIsNone(lock.select((minor, b), ORIGIN))
        self.assertTrue(lock.boss)
        a.dead = True
        self.assertIs(lock.select((minor, a, b), ORIGIN), b)
        b.dead = True
        self.assertIs(lock.select((minor, a, b), ORIGIN), minor)

    def test_candidate_loss_does_not_release_lock_or_select_other_minor(self):
        lock = self.lock()
        a, b = enemy(1), enemy(2, 200)
        lock.select((a, b), ORIGIN)
        self.assertIsNone(lock.select((a, b), ORIGIN, candidates=(b,)))
        self.assertEqual(lock.identity, 1)
        self.assertIs(lock.select((a, b), ORIGIN), a)

    def test_known_boss_without_aim_point_blocks_minor_fire(self):
        lock = self.lock()
        minor, boss = enemy(1), enemy(2, boss=True, feet=False)
        lock.select((minor,), ORIGIN)
        self.assertIsNone(lock.select((minor, boss), ORIGIN, candidates=(minor,)))
        self.assertEqual((lock.identity, lock.boss), (2, True))

    def test_actor_distance_feet_then_center_and_identity_tie(self):
        lock = self.lock()
        a, b = enemy(2, 100), enemy(1, -100)
        self.assertIs(lock.select((a, b), ORIGIN), b)
        lock.clear()
        self.assertIs(lock.select((a, b), (90., 0., 0.)), a)
        lock.clear()
        a.feet = None
        self.assertIs(lock.select((a, b), (90., 0., 0.)), a)
        lock.clear()
        self.assertIsNone(lock.identity)
        self.assertFalse(lock.boss)

    def test_death_evidence_only_needs_to_appear_once_before_removal(self):
        lock = self.lock()
        minor, a, b = enemy(1), enemy(2, 200, boss=True), enemy(3, 300, boss=True)
        lock.select((minor, a, b), ORIGIN)
        self.assertIsNone(lock.select((enemy(2, boss=True, dead=True),), ORIGIN))
        self.assertIs(lock.select((minor, b), ORIGIN), b)
        self.assertIsNone(lock.select((enemy(3, boss=True, dead=True),), ORIGIN))
        self.assertIs(lock.select((minor,), ORIGIN), minor)


class TargetLockControllerTests(unittest.TestCase):
    def generic(self, sequences, *, owner=None, action=None):
        owner = owner or SimpleNamespace(paused=False, stop_event=Event(), _log_event=Mock())
        reader = Mock()
        reader.snapshot.return_value = SimpleNamespace(map_id=SCOPE[0], dead=False, on_ground=True, position=ORIGIN)
        plugin = SimpleNamespace(__name__='target_lock_test_plugin',
                                 SSJJReader=lambda: nullcontext(reader), GameUnavailable=OSError)
        pve = SimpleNamespace(read_enemies=Mock(), SnapshotChanged=ValueError)
        turns, points = [], []
        now = [0.]
        frame = [None]
        real_error = geometry.aim_error

        def read(*args, **kwargs):
            frame[0] = next(samples)
            now[0] += .4
            if isinstance(frame[0], BaseException):
                raise frame[0]
            return frame[0]

        def error(camera, angles, point):
            points.append(point)
            return real_error(camera, angles, point)

        inputs = Mock()
        inputs.turn.side_effect = lambda *args: turns.append(args)
        with (patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              patch.dict(sys.modules, {plugin.__name__ + '.ssjj_pve': pve}),
              patch.object(ssjj_aim, '_AimInput', return_value=inputs),
              patch.object(ssjj_aim, 'read_aim_frame', side_effect=read),
              patch.object(ssjj_aim, 'aim_error', side_effect=error),
              patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: None))):
            for sequence in sequences:
                samples = iter(sequence)
                ssjj_aim.run_aim_action(owner, {'seconds': 1} | (action or {}))
        return owner, points, turns

    def aim_frame(self, tick, *enemies, session=SCOPE, angles=(0., 0.), settled=False):
        # A complete wire frame lets the existing controller run before session is added to AimFrame.
        return SimpleNamespace(map_id=session[0], tick=tick, cursor_locked=True, camera=ORIGIN,
                               angles=angles, gains=(-1., -1.), enemies=enemies, dead=False,
                               on_ground=True, actor_position=ORIGIN, session=session, settled=settled)

    def test_generic_settlement_with_leftover_living_enemies_clears_room_lock(self):
        owner, points, _ = self.generic([[self.aim_frame(t, enemy(1, boss=True), settled=True)
                                         for t in (1, 2, 3)]])
        self.assertEqual(points, [])
        saved = vars(owner).get('_ssjj_target_lock')
        self.assertTrue(saved is None or saved[1].identity is None)

    def test_generic_confirmed_turn_does_not_release_target(self):
        a, b = enemy(1), enemy(2, 200, 30)
        a_far = enemy(1, 300)
        _, points, turns = self.generic([[self.aim_frame(1, a, b), self.aim_frame(2, a_far, b),
                                         self.aim_frame(3, a_far, b)]])
        self.assertEqual(points, [(100., 0., 0.), (300., 0., 0.), (300., 0., 0.)])
        self.assertEqual(turns, [])

    def test_generic_cross_call_reentry_keeps_same_living_target(self):
        a, b = enemy(1), enemy(2, 200, 30)
        _, points, _ = self.generic([
            [self.aim_frame(t, a, b) for t in (1, 2, 3)],
            [self.aim_frame(t, enemy(1, 300), b) for t in (4, 5, 6)],
        ])
        self.assertEqual(points[-3:], [(300., 0., 0.)] * 3)

    def test_generic_boss_preempts_old_minor_pending_without_old_ack_relocking(self):
        minor, boss = enemy(1, 100, 100), enemy(2, 200, 0, boss=True)
        _, points, turns = self.generic([[self.aim_frame(1, minor), self.aim_frame(2, minor, boss),
                                         self.aim_frame(3, minor, boss, angles=(45., 0.))]])
        self.assertEqual(points[-1], (200., 0., 0.))
        self.assertEqual(turns, [(-45, 0), (45, 0)])

    def test_generic_new_room_reentry_releases_previous_room_lock(self):
        _, points, _ = self.generic([
            [self.aim_frame(t, enemy(1), enemy(2, 200)) for t in (1, 2, 3)],
            [self.aim_frame(t, enemy(1, 300), enemy(2, 20), session=(*SCOPE[:-1], 99))
             for t in (4, 5, 6)],
        ])
        self.assertEqual(points[-3:], [(20., 0., 0.)] * 3)

    def test_generic_regressed_tick_preserves_same_room_living_boss(self):
        owner, points, _ = self.generic([[
            self.aim_frame(10, enemy(1, boss=True), enemy(2, 200, boss=True)),
            self.aim_frame(9, enemy(1, 300, boss=True), enemy(2, 20, boss=True)),
            self.aim_frame(11, enemy(1, 300, boss=True), enemy(2, 20, boss=True)),
        ]])
        self.assertEqual(points, [(100., 0., 0.), (300., 0., 0.)])
        self.assertEqual(owner._ssjj_target_lock[1].identity, 1)

    def test_generic_does_not_fire_minor_while_other_known_boss_is_temporarily_absent(self):
        minor = enemy(3, 10)
        owner, points, _ = self.generic([[
            self.aim_frame(1, enemy(1, boss=True), enemy(2, 200, boss=True), minor),
            self.aim_frame(2, enemy(1, boss=True, dead=True), minor),
            self.aim_frame(3, minor),
        ]])
        self.assertEqual(points, [(100., 0., 0.)])
        self.assertTrue(owner._ssjj_target_lock[1].has_known_bosses)

    def test_actor_death_does_not_release_living_boss_before_respawn(self):
        a, b = enemy(1, boss=True), enemy(2, 200, boss=True)
        dead_frame = self.aim_frame(2, b)
        dead_frame.dead = True
        _, points, _ = self.generic([[self.aim_frame(1, a, b), dead_frame,
                                     self.aim_frame(3, enemy(1, 300, boss=True), enemy(2, 20, boss=True))]])
        self.assertEqual(points, [(100., 0., 0.), (300., 0., 0.)])

    def test_player_stop_clears_persistent_generic_target(self):
        from macroflow.execution.player.control import PlaybackStopped

        owner, _, _ = self.generic([[self.aim_frame(t, enemy(1, boss=True)) for t in (1, 2, 3)]])
        owner.stop_event.set()
        with self.assertRaises(PlaybackStopped):
            self.generic([[self.aim_frame(4, enemy(1, boss=True))]], owner=owner)
        self.assertNotIn('_ssjj_target_lock', vars(owner))

    def test_generic_typed_stop_clears_lock_even_after_key_release_without_event(self):
        from macroflow.execution.player.control import PlaybackStopped

        owner = SimpleNamespace(paused=False, stop_event=Event(), _log_event=Mock())
        with self.assertRaises(PlaybackStopped):
            self.generic([[self.aim_frame(1, enemy(1, boss=True)), PlaybackStopped()]], owner=owner)
        self.assertFalse(owner.stop_event.is_set())
        saved = vars(owner).get('_ssjj_target_lock')
        self.assertTrue(saved is None or not saved[1].has_known_bosses)

    def test_generic_dead_only_duplicate_frame_releases_fire_immediately(self):
        from tests.test_ssjj_aim import AimPlaybackTests

        playback = AimPlaybackTests()
        first = playback.frame(0., tick=1)
        dead = replace(first, enemies=(enemy(1, dead=True),))
        _, inputs = playback.replay([(.004, first), (.004, dead)])
        self.assertEqual([item.args for item in inputs.set_fire.call_args_list], [(True,), (False,)])

    def test_generic_boss_preemption_releases_minor_fire_until_boss_is_aligned(self):
        from tests.test_ssjj_aim import AimPlaybackTests

        playback = AimPlaybackTests()
        first = playback.frame(0., tick=1)
        boss = enemy(2, 100., 100., boss=True)
        second = replace(first, tick=2, enemies=(*first.enemies, boss))
        third = replace(second, tick=3, angles=(45., 0.))
        _, inputs = playback.replay([(.004, first), (.004, second), (.004, third)])
        self.assertEqual([item.args for item in inputs.set_fire.call_args_list],
                         [(True,), (False,), (True,)])

    def test_generic_old_turn_ack_does_not_fire_after_camera_slides(self):
        from tests.test_ssjj_aim import AimPlaybackTests

        playback = AimPlaybackTests()
        first = playback.frame(0., tick=1, target_y=100.)
        second = replace(first, tick=2, camera=(100., 0., 0.), angles=(45., 0.),
                         actor_position=(100., 0., 0.))
        third = replace(second, tick=3, angles=(90., 0.))
        events, _ = playback.replay([(.004, first), (.004, second), (.004, third)])
        current, shot_ticks = None, []
        for event in events:
            if event[0] == 'read':
                current = event[1]
            elif event == ('fire', True):
                shot_ticks.append(current)
        self.assertEqual(shot_ticks, [3])

    def mojin(self, enemies_by_tick, *, reader=None, session=SCOPE, owner=None, independent=False,
              finish=True, angles_by_tick=None, fire_events=None, camera_by_tick=None, shot_ticks=None,
              ticks=None, read_error=None):
        reader = reader or SimpleNamespace()
        frames = [mojin.BattleFrame(session, True, True, i if ticks is None else ticks[i - 1], True,
                                   ORIGIN if camera_by_tick is None else camera_by_tick[i - 1],
                                   (0., 0.) if angles_by_tick is None else angles_by_tick[i - 1], (-1., -1.),
                                   enemies, ORIGIN, True)
                  for i, enemies in enumerate(enemies_by_tick, 1)]
        if finish:
            frames.append(replace(frames[-1], playing=False, settled=True))
        now, points = [0.], []
        real_error = mojin.aim_error

        def error(camera, angles, point):
            points.append(point)
            return real_error(camera, angles, point)

        stopped = Event()
        samples = iter(frames)
        sampled = [None]

        def read(*args, **kwargs):
            if sampled[0] is not None and read_error is not None:
                raise read_error
            sampled[0] = next(samples)
            return sampled[0]

        def wait(seconds):
            now[0] += seconds
            if not finish and sampled[0] is frames[-1]:
                stopped.set()

        def button(name, down):
            if fire_events is not None:
                fire_events.append((name, down))
            if shot_ticks is not None and down:
                shot_ticks.append(sampled[0].tick)

        owner = owner or SimpleNamespace(paused=False, running=True, stop_event=Event(),
                                        _held_keys=set(), _held_buttons=set(), _log_event=Mock())
        with (patch.object(mojin, 'read_frame', side_effect=read),
              patch.object(mojin, '_input_ready', return_value=True),
              patch.object(mojin, '_input_route', return_value=None),
              patch.object(mojin, 'desktop_key_down', return_value=False),
              patch.object(mojin_actions, 'desktop_key_down', return_value=False),
              patch.object(mojin_actions, 'input_dispatcher', return_value=None),
              patch.object(mojin, 'input_dispatcher', return_value=None),
              patch.object(mojin, '_player_checkpoint', return_value=False),
              patch.object(mojin, '_check_player_stop'),
              patch.object(mojin, 'send_button', side_effect=button),
              patch.object(mojin, 'send_move_relative'),
              patch.object(mojin, 'aim_error', side_effect=error),
              patch.object(mojin, 'monotonic', side_effect=lambda: now[0]),
              patch.object(mojin_actions, 'monotonic', side_effect=lambda: now[0]),
              patch.object(stopped, 'wait', side_effect=wait),
              patch.object(mojin, 'sleep', side_effect=lambda s: now.__setitem__(0, now[0] + s))):
            if independent:
                mojin_actions._aim_loop(owner, reader, Mock(), session, None, ValueError, stopped)
            else:
                self.assertTrue(mojin.run_attack(reader, Mock(), session, 60, ValueError,
                                                player=owner))
        return points

    def test_mojin_alive_target_survives_nearer_minor_and_missing_frame(self):
        a, b = enemy(1), enemy(2, 200, 30)
        points = self.mojin([(a, b), (enemy(1, 300), b), (b,), (enemy(1, 300), b)])
        self.assertEqual(points, [(100., 0., 0.), (300., 0., 0.), (300., 0., 0.)])

    def test_mojin_regressed_tick_preserves_same_room_living_boss(self):
        snapshots = [(enemy(1, boss=True), enemy(2, 200, boss=True)),
                     (enemy(1, 300, boss=True), enemy(2, 20, boss=True)),
                     (enemy(1, 300, boss=True), enemy(2, 20, boss=True))]
        for independent in (False, True):
            with self.subTest(independent=independent):
                self.assertEqual(self.mojin(snapshots, ticks=(10, 9, 11), independent=independent),
                                 [(100., 0., 0.), (300., 0., 0.)])

    def test_mojin_typed_stop_clears_lock_even_after_key_release_without_event(self):
        from macroflow.execution.player.control import PlaybackStopped

        for independent in (False, True):
            with self.subTest(independent=independent):
                owner = SimpleNamespace(paused=False, running=True, stop_event=Event(),
                                        _held_keys=set(), _held_buttons=set(), _log_event=Mock())
                with self.assertRaises(PlaybackStopped):
                    self.mojin([(enemy(1, boss=True),)], owner=owner, independent=independent,
                               read_error=PlaybackStopped())
                self.assertFalse(owner.stop_event.is_set())
                self.assertFalse(owner._ssjj_target_lock[1].has_known_bosses)

    def test_mojin_boss_preempts_minor_and_survives_nearer_boss(self):
        minor, a, b = enemy(1), enemy(2, 200, boss=True), enemy(3, 300, 30, boss=True)
        points = self.mojin([(minor,), (minor, a, b), (minor, a, enemy(3, 10, 30, boss=True)),
                             (minor, enemy(2, dead=True, boss=True), b)])
        self.assertEqual(points[:3], [(100., 0., 0.), (200., 0., 0.), (200., 0., 0.)])
        self.assertEqual(points[-1], (300., 30., 0.))

    def test_mojin_old_minor_turn_ack_does_not_overwrite_boss_preemption(self):
        minor, boss = enemy(1, 100, 100), enemy(2, 200, boss=True)
        for independent in (False, True):
            with self.subTest(independent=independent):
                points = self.mojin([(minor,), (minor, boss), (minor, boss), (minor, boss)],
                                    independent=independent,
                                    angles_by_tick=((0., 0.), (0., 0.), (45., 0.), (0., 0.)))
                self.assertEqual(points[-1], (200., 0., 0.))
                self.assertNotIn((100., 100., 0.), points[1:])

    def test_mojin_boss_preemption_releases_minor_fire_until_boss_is_aligned(self):
        minor, boss = enemy(1), enemy(2, 100, 100, boss=True)
        for independent in (False, True):
            with self.subTest(independent=independent):
                events = []
                self.mojin([(minor,), (minor, boss), (minor, boss)], independent=independent,
                           angles_by_tick=((0., 0.), (0., 0.), (45., 0.)), fire_events=events)
                self.assertEqual(events, [('left', True), ('left', False), ('left', True), ('left', False)])

    def test_mojin_old_turn_ack_does_not_fire_after_camera_slides(self):
        target = enemy(1, 100, 100)
        for independent in (False, True):
            with self.subTest(independent=independent):
                shot_ticks = []
                self.mojin([(target,), (target,), (target,)], independent=independent,
                           angles_by_tick=((0., 0.), (45., 0.), (90., 0.)),
                           camera_by_tick=(ORIGIN, (100., 0., 0.), (100., 0., 0.)), shot_ticks=shot_ticks)
                self.assertEqual(shot_ticks, [3])

    def test_independent_manual_reentry_and_station_handoff_keep_same_boss(self):
        owner = SimpleNamespace(paused=False, running=True, stop_event=Event(),
                                _held_keys=set(), _held_buttons=set(), _log_event=Mock())
        a, b = enemy(1, 100, boss=True), enemy(2, 200, boss=True)
        self.mojin([(a, b)], owner=owner, independent=True, finish=False)
        a, b = enemy(1, 300, boss=True), enemy(2, 20, boss=True)
        points = self.mojin([(a, b)], owner=owner, independent=True, finish=False)
        self.assertEqual(points, [(300., 0., 0.)])
        points = self.mojin([(a, b)], owner=owner)
        self.assertEqual(points, [(300., 0., 0.)])

    def test_generic_to_mojin_handoff_uses_same_room_lock(self):
        owner, _, _ = self.generic([[self.aim_frame(t, enemy(1, boss=True), enemy(2, 200, boss=True))
                                    for t in (1, 2, 3)]])
        points = self.mojin([(enemy(1, 300, boss=True), enemy(2, 20, boss=True))], owner=owner)
        self.assertEqual(points, [(300., 0., 0.)])

    def test_live_boss_outside_candidates_stops_minor_output_in_all_controllers(self):
        minor, boss = enemy(1), enemy(2, boss=True, feet=False)
        boss.center = None
        _, points, _ = self.generic([[self.aim_frame(1, minor), self.aim_frame(2, minor, boss),
                                     self.aim_frame(3, minor, boss)]])
        self.assertEqual(points, [(100., 0., 0.)])
        for independent in (False, True):
            with self.subTest(independent=independent):
                points = self.mojin([(minor,), (minor, boss), (minor, boss)], independent=independent)
                self.assertEqual(points, [(100., 0., 0.)])

    def test_settlement_clears_boss_identity_before_next_call(self):
        owner = SimpleNamespace(paused=False, running=True, stop_event=Event(),
                                _held_keys=set(), _held_buttons=set(), _log_event=Mock())
        self.mojin([(enemy(1, boss=True),)], owner=owner)
        points = self.mojin([(enemy(2),)], owner=owner)
        self.assertEqual(points, [(100., 0., 0.)])

    def test_generic_real_frame_stops_on_room_gameover_with_enemies_still_loaded(self):
        from tests.test_aim_sky_regression import ClientMath, MemoryFrame

        memory = MemoryFrame('generic', ClientMath())
        memory.reader.read.side_effect = lambda field, size: (
            b'\x01' if field[1] == 'IsGameOver' else memory.read(field, size))
        frame = ssjj_aim.read_aim_frame(memory.reader, memory.pve)
        self.assertTrue(frame.settled)
        self.assertEqual(frame.enemies, ())
        self.assertEqual(frame.session, (memory.map_id, 1, 4, 40, 5))

    def test_route_combat_and_station_share_the_same_boss_lock(self):
        from tests.test_ssjj_mojin_actions import actor

        owner, reader = actor(), Mock()
        a, b = enemy(1, 100, boss=True), enemy(2, 200, boss=True)
        a_far, b_near = enemy(1, 300, boss=True), enemy(2, 20, boss=True)
        goal = (400., 0., 0.)

        def frame(tick, *enemies, position=ORIGIN):
            return mojin.BattleFrame(SCOPE, True, True, tick, True, ORIGIN, (0., 0.),
                                    (-1., -1.), enemies, position, True)

        frames = [frame(20, b), frame(30, a_far, b_near), frame(40),
                  *[frame(tick, position=goal) for tick in (50, 60, 70)]]
        selected = []
        real_actions = mojin._run_combat_actions

        def actions(combat, target, *args):
            selected.append(None if target is None else target.identity)
            return real_actions(combat, target, *args)

        with (patch.object(mojin, 'read_frame', side_effect=frames),
              patch.object(mojin, '_input_route', return_value=None),
              patch.object(mojin, '_input_ready', return_value=True),
              patch.object(mojin, '_player_checkpoint', return_value=False),
              patch.object(mojin, 'input_dispatcher', return_value=None),
              patch.object(mojin, 'desktop_key_down', return_value=False),
              patch.object(mojin, '_run_combat_actions', side_effect=actions),
              patch.object(mojin, 'send_button'), patch.object(mojin, 'send_key'),
              patch.object(mojin, 'send_move_relative'), patch.object(mojin, 'sleep')):
            reached = mojin._reach_platform(reader, Mock(), frame(10, a, b), goal, Mock(),
                                            ValueError, owner, float('inf'), battle_route=True,
                                            combat=MojinCombat(log=Mock(), travel_distance=500))
        self.assertEqual(reached, goal)
        self.assertEqual(selected, [1, None, 1])
        self.assertEqual(self.mojin([(a_far, b_near)], owner=owner), [(300., 0., 0.)])


class GenericRpmLockLifetimeTests(unittest.TestCase):
    def failed_sample(self, failure):
        import ctypes
        from ssjj_memory_plugin.ssjj_state import SSJJReader, GameUnavailable

        fixture = TargetLockControllerTests()
        owner = SimpleNamespace(paused=False, stop_event=Event(), _log_event=Mock())
        reader = object.__new__(SSJJReader)
        reader.handle = 123  # The mock kernel owns this value; no OS handle is opened.
        reader.kernel = Mock()

        def rpm(handle, address, buffer, size, received):
            if failure == 'rpm_false':
                return False
            ctypes.memmove(buffer, b'abcd', size)
            ctypes.cast(received, ctypes.POINTER(ctypes.c_size_t))[0] = size - 1
            return True

        reader.kernel.ReadProcessMemory.side_effect = rpm
        reader.snapshot = Mock(return_value=SimpleNamespace(map_id=SCOPE[0], dead=False, on_ground=True))
        plugin = SimpleNamespace(__name__='generic_rpm_lock_test_plugin',
                                 SSJJReader=lambda: reader, GameUnavailable=GameUnavailable)
        pve = SimpleNamespace(read_enemies=Mock(), SnapshotChanged=ValueError)
        route = Mock()
        route.combat.return_value = True
        inputs = object.__new__(ssjj_aim._AimInput)
        inputs.reader, inputs.route = reader, route
        inputs.firing, inputs.renew_fire_at, inputs.combo_vkey = False, 0., None
        now, reads, original = [0.], [0], []

        def frame(*args, **kwargs):
            now[0] += .4
            reads[0] += 1
            if reads[0] == 1:
                return fixture.aim_frame(1, enemy(1, boss=True), enemy(2, 200, boss=True))
            original.append(owner._ssjj_target_lock[1])
            if failure == 'plugin':
                raise memory_plugin.MemoryPluginUnavailable('plugin temporarily unavailable')
            reader.read(0x10000, 4)  # Exercise the actual false/short ReadProcessMemory boundary.

        with (patch.object(memory_plugin, 'import_plugin', return_value=plugin),
              patch.dict(sys.modules, {plugin.__name__ + '.ssjj_pve': pve}),
              patch.object(ssjj_aim, '_AimInput', return_value=inputs),
              patch.object(ssjj_aim, 'read_aim_frame', side_effect=frame),
              patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now[0], sleep=lambda _: None))):
            self.assertIsNone(ssjj_aim.run_aim_action(owner, {'seconds': 1}))
        route.release_combat.assert_called_once()
        route.close.assert_called_once()
        reader.kernel.CloseHandle.assert_called_once_with(123)
        self.assertFalse(inputs.firing)
        if failure != 'plugin':
            reader.kernel.ReadProcessMemory.assert_called_once()
        return fixture, owner, original[0]

    def test_actual_rpm_false_and_short_reads_keep_same_scope_boss_on_reentry(self):
        for failure in ('rpm_false', 'short_read'):
            with self.subTest(failure=failure):
                fixture, owner, original = self.failed_sample(failure)
                _, points, _ = fixture.generic([[
                    fixture.aim_frame(tick, enemy(1, 300, boss=True), enemy(2, 20, boss=True))
                    for tick in (3, 4, 5)]], owner=owner)
                self.assertEqual(points, [(300., 0., 0.)] * 3)
                self.assertIs(owner._ssjj_target_lock[1], original)
                self.assertTrue(original.has_known_bosses)
                _, points, _ = fixture.generic([[
                    fixture.aim_frame(6, enemy(1, boss=True, dead=True), enemy(3, 10)),
                    fixture.aim_frame(7, enemy(3, 10)), fixture.aim_frame(8, enemy(3, 10)),
                ]], owner=owner)
                self.assertEqual(points, [])
                self.assertTrue(original.has_known_bosses)

    def test_plugin_unavailability_also_preserves_same_scope_boss(self):
        fixture, owner, original = self.failed_sample('plugin')
        _, points, _ = fixture.generic([[
            fixture.aim_frame(tick, enemy(1, 300, boss=True), enemy(2, 20, boss=True))
            for tick in (3, 4, 5)]], owner=owner)
        self.assertEqual(points, [(300., 0., 0.)] * 3)
        self.assertIs(owner._ssjj_target_lock[1], original)

    def test_explicit_settlement_after_rpm_failure_still_clears_known_bosses(self):
        fixture, owner, original = self.failed_sample('rpm_false')
        fixture.generic([[fixture.aim_frame(3, enemy(1, boss=True), settled=True)]], owner=owner)
        self.assertNotIn('_ssjj_target_lock', vars(owner))
        self.assertFalse(original.has_known_bosses)

    def test_typed_stop_after_rpm_failure_still_clears_known_bosses(self):
        from macroflow.execution.player.control import PlaybackStopped

        fixture, owner, original = self.failed_sample('short_read')
        with self.assertRaises(PlaybackStopped):
            fixture.generic([[PlaybackStopped()]], owner=owner)
        self.assertNotIn('_ssjj_target_lock', vars(owner))
        self.assertFalse(original.has_known_bosses)

    def test_new_room_after_rpm_failure_retires_old_boss_memory(self):
        fixture, owner, original = self.failed_sample('rpm_false')
        scope = (*SCOPE[:-1], 99)
        _, points, _ = fixture.generic([[
            fixture.aim_frame(tick, enemy(1, 300, boss=True), enemy(2, 20, boss=True), session=scope)
            for tick in (3, 4, 5)]], owner=owner)
        self.assertEqual(points, [(20., 0., 0.)] * 3)
        self.assertEqual(owner._ssjj_target_lock[0], scope)
        self.assertFalse(original.has_known_bosses)


class EarlyExitEnemyMemoryTests(unittest.TestCase):
    def snapshots(self, mode):
        if mode == 'boss_appears':
            return (enemy(3),), (enemy(9, 9000, boss=True),), (enemy(3),), []
        return ((enemy(1, boss=True), enemy(2, 200, boss=True)),
                (enemy(1, boss=True, dead=True),), (enemy(2, 200, boss=True),), [(200., 0., 0.)])

    def test_origin_timer_observes_boss_and_death_before_completed_action_returns(self):
        fixture = TargetLockControllerTests()
        for mode in ('boss_appears', 'boss_dies'):
            with self.subTest(mode=mode):
                before, final, reentry, expected = self.snapshots(mode)
                owner, _, _ = fixture.generic([[
                    fixture.aim_frame(1, *before), fixture.aim_frame(2, *before), fixture.aim_frame(3, *final),
                ]], action={'map_id': SCOPE[0], 'required_origin': list(ORIGIN)})
                _, points, _ = fixture.generic([[
                    fixture.aim_frame(tick, *reentry) for tick in (4, 5, 6)]], owner=owner)
                self.assertEqual(points, expected * 3)

    def test_mojin_hazard_exit_observes_boss_and_death_before_same_scope_reentry(self):
        from tests.test_ssjj_mojin_actions import actor
        from tools.ssjj_mojin_dodge import Hazard

        fixture = TargetLockControllerTests()
        for independent in (False, True):
            for mode in ('boss_appears', 'boss_dies'):
                with self.subTest(independent=independent, mode=mode):
                    before, final, reentry, expected = self.snapshots(mode)
                    owner, now, stopped = actor(), [0.], Event()
                    frames = [mojin.BattleFrame(SCOPE, True, True, tick, True, ORIGIN, (0., 0.),
                                               (-1., -1.), enemies, ORIGIN, True,
                                               hazards=(() if tick == 1 else (Hazard(39, ORIGIN, 1000),)))
                              for tick, enemies in ((1, before), (2, final))]

                    def evade(*args, **kwargs):
                        stopped.set()
                        raise mojin._StopInput()

                    with (patch.object(mojin, 'read_frame', side_effect=frames),
                          patch.object(mojin, '_input_route', return_value=None),
                          patch.object(mojin, '_input_ready', return_value=True),
                          patch.object(mojin, '_player_checkpoint', return_value=False),
                          patch.object(mojin, '_check_player_stop'),
                          patch.object(mojin, 'input_dispatcher', return_value=None),
                          patch.object(mojin_actions, 'input_dispatcher', return_value=None),
                          patch.object(mojin, 'desktop_key_down', return_value=False),
                          patch.object(mojin_actions, 'desktop_key_down', return_value=False),
                          patch.object(mojin, '_try_evade', side_effect=evade),
                          patch.object(mojin, 'send_button'), patch.object(mojin, 'send_move_relative'),
                          patch.object(mojin, 'monotonic', side_effect=lambda: now[0]),
                          patch.object(mojin_actions, 'monotonic', side_effect=lambda: now[0]),
                          patch.object(mojin, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)),
                          patch.object(stopped, 'wait', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
                        if independent:
                            mojin_actions._aim_loop(owner, Mock(), Mock(), SCOPE, None, ValueError, stopped)
                        else:
                            self.assertIsNone(mojin.run_attack(Mock(), Mock(), SCOPE, 60, ValueError, player=owner))
                    self.assertEqual(fixture.mojin([reentry], owner=owner, independent=independent), expected)

    def test_mojin_route_arrival_observes_boss_and_death_before_station_handoff(self):
        from tests.test_ssjj_mojin_actions import actor

        fixture = TargetLockControllerTests()
        goal = (400., 0., 0.)
        for mode in ('boss_appears', 'boss_dies'):
            with self.subTest(mode=mode):
                before, final, reentry, expected = self.snapshots(mode)
                owner = actor()
                if mode == 'boss_dies':
                    fixture.generic([[fixture.aim_frame(tick, *before) for tick in (1, 2, 3)]], owner=owner)
                initial = mojin.BattleFrame(SCOPE, True, True, 0, True, ORIGIN, (0., 0.), (-1., -1.), (), ORIGIN, True)
                arrived = replace(initial, tick=10, position=goal, enemies=final)
                with (patch.object(mojin, 'read_frame', return_value=arrived),
                      patch.object(mojin, '_input_route', return_value=None),
                      patch.object(mojin, '_input_ready', return_value=True),
                      patch.object(mojin, '_player_checkpoint', return_value=False),
                      patch.object(mojin, 'input_dispatcher', return_value=None),
                      patch.object(mojin, 'desktop_key_down', return_value=False),
                      patch.object(mojin, 'send_button'), patch.object(mojin, 'send_key'),
                      patch.object(mojin, 'send_move_relative')):
                    self.assertEqual(mojin._reach_platform(Mock(), Mock(), initial, goal, Mock(),
                                                          ValueError, owner, float('inf'), battle_route=True), goal)
                self.assertEqual(fixture.mojin([reentry], owner=owner), expected)

    def test_station_turn_drain_observes_boss_before_next_enemy_task(self):
        from tests.test_aim_sky_regression import DelayedCollector
        from tests.test_ssjj_mojin_actions import actor
        from tools import ssjj_challenge_battle as challenge

        client = DelayedCollector(consume_after=0)
        client.position = client.actor = ORIGIN
        owner, now = actor(), [0.]
        state = SimpleNamespace(position=ORIGIN, on_ground=True)
        minor, boss = client.enemy(35, 0, 1), enemy(9, 0, 9000, boss=True)
        session = SimpleNamespace(map_room=SCOPE, process_input=client.route, input_guard=Mock(),
                                  playback_player=owner, reader=SimpleNamespace(), native_single_owner=True, deadline=1.)
        mojin._battle_target_lock(session.reader, SCOPE, owner).select((minor,), ORIGIN)

        def frame(*args, **kwargs):
            client.advance()
            result = (client.tick, ORIGIN, client.rendered, (-.06, -.06), (boss,))
            return (*result, state) if kwargs.get('include_actor_state') else result

        session.aim_frame = frame
        with (patch.object(stations, 'monotonic', side_effect=lambda: now[0]),
              patch.object(stations, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(ssjj_aim.time, 'monotonic', side_effect=lambda: now[0])):
            with stations.StationAim(session) as aim:
                aim.tick(SimpleNamespace(camera=ORIGIN, angles=(0., 0.), gains=(-.06, -.06), fresh_until=.1),
                         minor.feet, track_target=True)
        self.assertEqual(client.applied, [1])
        self.assertEqual(len(client.commands), 1)
        self.assertEqual(TargetLockControllerTests().mojin([(enemy(1),)], owner=owner), [])

    def test_course_fixed_fire_observes_boss_without_replacing_its_fixed_target(self):
        from macroflow.execution import ssjj_challenge_course as course
        from tests.test_ssjj_mojin_actions import actor

        owner, now, sequence = actor(), [0.], [0]
        state = SimpleNamespace(position=ORIGIN, on_ground=True)
        boss = enemy(9, 0, 9000, boss=True)
        channel, held = Mock(), Mock(held=False)
        held.hold_fire.side_effect = lambda **kwargs: setattr(held, 'held', True)
        session = SimpleNamespace(map_room=SCOPE, playback_player=owner, reader=SimpleNamespace(),
                                  process_input=channel, input_guard=Mock(), player=lambda: state)

        def frame(*args, **kwargs):
            sequence[0] += 1
            result = (sequence[0], ORIGIN, (0., 0.), (-.06, -.06), (boss,))
            return (*result, state) if kwargs.get('include_actor_state') else result

        session.aim_frame = frame
        runner = object.__new__(course.CourseRunner)
        runner.session, runner._check = session, Mock()
        runner._wait = lambda ms: now.__setitem__(0, now[0] + ms / 1000)
        with (patch.object(course, 'monotonic', side_effect=lambda: now[0]),
              patch.object(course, '_AimInputs', return_value=held),
              patch.object(ssjj_aim, 'time', SimpleNamespace(monotonic=lambda: now[0]))):
            runner._fire((100., 0., 0.), 30, ORIGIN)
        self.assertTrue(held.hold_fire.called)
        channel.turn.assert_not_called()
        self.assertEqual(TargetLockControllerTests().mojin([(enemy(1),)], owner=owner), [])

    def test_station_fixed_red_door_frame_remembers_boss_for_next_enemy_task(self):
        from tests.test_aim_sky_regression import DelayedCollector
        from tests.test_ssjj_mojin_actions import actor
        from tools import ssjj_challenge_battle as challenge

        owner, client, now = actor(), DelayedCollector(), [0.]
        state = SimpleNamespace(position=ORIGIN, on_ground=True)
        session = SimpleNamespace(map_room=SCOPE, playback_player=owner, reader=SimpleNamespace(),
                                  process_input=client.route, native_single_owner=True, input_guard=Mock(),
                                  player=lambda: state, deadline=1.)
        session.aim_frame = Mock(return_value=(1, ORIGIN, (0., 0.), (-.06, -.06),
                                               (enemy(9, 0, 9000, boss=True),), state))
        progress = SimpleNamespace(begin_door=lambda: 0, sample=Mock(side_effect=[
            SimpleNamespace(sequence=1, door_state='active'), SimpleNamespace(sequence=2, door_state='broken')]))
        course = SimpleNamespace(session=session, room=SCOPE, plan={'map_id': SCOPE[0]}, _check=Mock(),
                                 _wait=lambda ms: now.__setitem__(0, now[0] + ms / 1000))
        with (patch.object(stations, 'ChallengeProgress', return_value=progress),
              patch.object(stations, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0])):
            stations.StationRunner(course).red_door({'target': (100., 0., 0.), 'timeout_seconds': 1.}, ORIGIN)
        self.assertEqual(client.commands, [])
        self.assertTrue(client.route.combat.called)
        self.assertEqual(TargetLockControllerTests().mojin([(enemy(1),)], owner=owner), [])

    def test_mojin_evade_verification_frame_remembers_boss_in_both_controllers(self):
        from tests.test_ssjj_mojin_actions import actor
        from tools.ssjj_mojin_dodge import Hazard

        for independent in (False, True):
            with self.subTest(independent=independent):
                owner, now, current, shots = actor(), [0.], [None], []
                minor, boss, warning = enemy(1), enemy(9, 9000, boss=True), (Hazard(39, ORIGIN, 1000),)
                frames = iter([mojin.BattleFrame(SCOPE, tick != 5, True, tick, True, ORIGIN, (0., 0.),
                                               (-1., -1.), enemies, ORIGIN, True, hazards=hazards)
                               for tick, enemies, hazards in ((1, (minor,), ()), (2, (minor,), warning),
                                                               (3, (boss,), warning), (4, (minor,), ()), (5, (), ()))])

                def read(*args, **kwargs):
                    current[0] = next(frames)
                    return current[0]

                def button(name, down):
                    if down:
                        shots.append(current[0].tick)

                stopped = Event()
                with (patch.object(mojin, 'read_frame', side_effect=read),
                      patch.object(mojin, '_input_route', return_value=None),
                      patch.object(mojin, '_input_ready', return_value=True),
                      patch.object(mojin, '_player_checkpoint', return_value=False),
                      patch.object(mojin, '_check_player_stop'),
                      patch.object(mojin, 'input_dispatcher', return_value=None),
                      patch.object(mojin_actions, 'input_dispatcher', return_value=None),
                      patch.object(mojin, 'desktop_key_down', return_value=False),
                      patch.object(mojin_actions, 'desktop_key_down', return_value=False),
                      patch.object(mojin, 'still_on_escape', return_value=True),
                      patch.object(mojin, 'pulse') as pulse,
                      patch.object(mojin, 'send_button', side_effect=button),
                      patch.object(mojin, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(mojin_actions, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(mojin, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)),
                      patch.object(stopped, 'wait', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))):
                    if independent:
                        mojin_actions._aim_loop(owner, Mock(), Mock(), SCOPE, Mock(), ValueError, stopped)
                    else:
                        mojin.run_attack(Mock(), Mock(), SCOPE, 60, ValueError, Mock(), player=owner)
                pulse.assert_called_once()
                self.assertEqual(shots, [1])

    def test_mojin_attack_startup_frame_remembers_boss_before_main_loop(self):
        from tests.test_ssjj_mojin_actions import actor

        owner, reader = actor(), Mock(pid=123)
        plugin = SimpleNamespace(__name__='mojin_startup_memory_test', SSJJReader=lambda: nullcontext(reader),
                                 SnapshotChanged=ValueError, GameUnavailable=OSError)
        pve = SimpleNamespace(read_enemy_feet=Mock())
        frame = mojin.BattleFrame(SCOPE, True, True, 1, True, ORIGIN, (0., 0.), (-1., -1.),
                                 (enemy(9, 9000, boss=True),), ORIGIN, True)
        with (patch.object(mojin, 'import_plugin', return_value=plugin),
              patch.dict(sys.modules, {plugin.__name__ + '.ssjj_pve': pve}),
              patch.object(mojin, 'input_dispatcher', return_value=None),
              patch.object(mojin, '_check_player_stop'), patch.object(mojin, '_player_checkpoint'),
              patch.object(mojin, '_bind_workspace'), patch.object(mojin, '_input_ready', return_value=True),
              patch.object(mojin, 'verify_input_files'), patch.object(mojin, 'read_frame', return_value=frame),
              patch.object(mojin.DodgePlanner, 'open', return_value=Mock()),
              patch.object(mojin, 'run_attack', return_value=None)):
            self.assertFalse(mojin._run_session(attack=True, seconds=1, log=Mock(), player=owner, expected_pid=123))
        self.assertEqual(TargetLockControllerTests().mojin([(enemy(1),)], owner=owner), [])


class StationTargetLockTests(unittest.TestCase):
    def stale_death_replay(self, task, kind, *, fresh_death=False):
        from tools import ssjj_challenge_battle as challenge

        now, shots, sampled = [0.], [], [None]
        actor = SimpleNamespace(position=ORIGIN, on_ground=True)
        minor, boss, dead = enemy(3, 10), enemy(1, boss=True), enemy(1, boss=True, dead=True)
        for target in (minor, boss, dead):
            target.center = target.feet
        sequence = ([(9, (boss, minor), 0.)] if task == 'boss' else []) + [
            (10, (boss, minor), 0.),
            (10 if kind == 'duplicate' else 11, (dead, minor), .12 if kind == 'expired' else 0.),
            (12, (minor,), 0.),
        ]
        if fresh_death:
            sequence.append((13, (dead, minor), 0.))
        frames = iter(sequence)

        def read(*args, **kwargs):
            tick, enemies, cost = next(frames)
            now[0] += cost
            sampled[0] = tick
            return tick, ORIGIN, (0., 0.), (-1., -1.), enemies, actor

        held = Mock(held=False)

        def hold(**kwargs):
            if now[0] < kwargs['fresh_until']:
                shots.append((sampled[0], runner.target_lock.identity))
                held.held = True
            return True

        held.hold_fire.side_effect = hold
        held.release.side_effect = lambda *args: setattr(held, 'held', False)
        session = SimpleNamespace(reader=SimpleNamespace(), playback_player=None, map_room=SCOPE,
                                  deadline=0., player=lambda: actor, aim_frame=read, input_guard=Mock(),
                                  pve=SimpleNamespace(read_enemy_counts=lambda reader:
                                      SimpleNamespace(map_id=SCOPE[0], mobs=1, bosses=0)))
        course = SimpleNamespace(session=session, room=SCOPE, plan={'map_id': SCOPE[0]}, _check=Mock(),
                                 _wait=lambda ms: now.__setitem__(0, now[0] + ms / 1000))
        duration = (.17 if kind == 'expired' else .06) + (.02 if fresh_death else 0.)
        with (patch.object(stations, 'ChallengeProgress', return_value=SimpleNamespace(
                  sample=lambda room: SimpleNamespace(wave=3, wave_sequence=1))),
              patch.object(stations, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(stations, '_AimInputs', return_value=held),
              patch.object(stations, '_private_input', return_value=None)):
            runner = stations.StationRunner(course)
            with self.assertRaises(TimeoutError):
                getattr(runner, task)({'wave': 3, 'timeout_seconds': duration, 'use_weapon_skill': False}, ORIGIN)
        return runner, shots

    def test_clear_and_boss_ignore_duplicate_or_expired_death_for_target_lock(self):
        for task in ('clear', 'boss'):
            for kind in ('duplicate', 'expired'):
                with self.subTest(task=task, kind=kind):
                    runner, shots = self.stale_death_replay(task, kind)
                    self.assertEqual(shots, [(10, 1)])
                    self.assertEqual(runner.target_lock.identity, 1)
                    self.assertTrue(runner.target_lock.has_known_bosses)

    def test_clear_and_boss_switch_only_after_subsequent_fresh_death(self):
        for task in ('clear', 'boss'):
            for kind in ('duplicate', 'expired'):
                with self.subTest(task=task, kind=kind):
                    runner, shots = self.stale_death_replay(task, kind, fresh_death=True)
                    self.assertEqual(shots, [(10, 1), (13, 3)])
                    self.assertEqual(runner.target_lock.identity, 3)
                    self.assertFalse(runner.target_lock.has_known_bosses)

    def station_collector_replay(self, *, consume_after=0, timeout=.5):
        from tests.test_aim_sky_regression import DelayedCollector
        from tools import ssjj_challenge_battle as challenge

        client = DelayedCollector(consume_after=consume_after)
        client.position = client.actor = ORIGIN
        minor, boss = client.enemy(35, 0, 1), client.enemy(-35, 0, 2)
        boss.boss = True
        minor.center, boss.center = minor.feet, boss.feet
        now, shots = [0.], []
        actor = SimpleNamespace(position=ORIGIN, on_ground=True)
        session = SimpleNamespace(reader=SimpleNamespace(), playback_player=None, map_room=SCOPE,
                                  deadline=0., native_single_owner=True, process_input=client.route,
                                  input_guard=Mock(), player=lambda: actor, pve=SimpleNamespace(
                                      read_enemy_counts=lambda reader: SimpleNamespace(
                                          map_id=SCOPE[0], mobs=1, bosses=1)))

        def frame(*args, **kwargs):
            client.advance()
            enemies = (minor,) if client.tick == 1 else (minor, boss)
            return client.tick, ORIGIN, client.rendered, (-.06, -.06), enemies, actor

        def combat(**kwargs):
            if kwargs.get('fire'):
                shots.append((client.tick, client.ray_error(boss.feet)))
            return True

        session.aim_frame = frame
        client.route.combat.side_effect = combat
        course = SimpleNamespace(session=session, room=SCOPE, plan={'map_id': SCOPE[0]}, _check=Mock(),
                                 _wait=lambda ms: now.__setitem__(0, now[0] + ms / 1000))
        with (patch.object(stations, 'ChallengeProgress', return_value=SimpleNamespace(
                  sample=lambda room: SimpleNamespace(wave=3, wave_sequence=1))),
              patch.object(stations, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(ssjj_aim.time, 'monotonic', side_effect=lambda: now[0])):
            runner = stations.StationRunner(course)
            with self.assertRaisesRegex(TimeoutError, '清怪'):
                runner.clear({'wave': 3, 'timeout_seconds': timeout}, ORIGIN)
        return client, shots

    def test_station_boss_preemption_keeps_consumed_turn_fence_before_any_feedback(self):
        client, shots = self.station_collector_replay(timeout=.04)
        self.assertEqual(len(client.commands), 1)
        self.assertEqual(client.applied, [])
        self.assertEqual(client.revocations, [(2, True)])
        self.assertEqual(shots, [])

    def test_station_boss_preemption_respects_consumed_and_unconsumed_cancellation_receipts(self):
        for consume_after in (0, 3):
            with self.subTest(consume_after=consume_after):
                client, shots = self.station_collector_replay(consume_after=consume_after)
                self.assertEqual(len(client.commands), 2)
                self.assertEqual(client.applied, [1, 2] if consume_after == 0 else [2])
                self.assertTrue(shots)
                self.assertTrue(all(error < .75 for tick, error in shots))

    def test_numbered_run_actor_death_or_unlocked_cursor_keeps_same_battle_boss(self):
        from tests.test_ssjj_challenge_course import NumberedStationTests
        from tools.ssjj_challenge_battle import _ChallengeActorDead, _CursorUnlocked

        for error in (_ChallengeActorDead('temporary actor death'), _CursorUnlocked('menu')):
            with self.subTest(error=type(error).__name__):
                fixture = NumberedStationTests()
                runner = fixture.executor([])
                runner.target_lock.select((enemy(1, boss=True),), ORIGIN)
                runner.boss = Mock(side_effect=error)
                with fixture.controls(), self.assertRaises(type(error)):
                    runner.run([{'number': 1, 'position': fixture.actor.position,
                                 'tasks': [{'type': 'boss'}]}])
                self.assertEqual(runner.target_lock.identity, 1)
                self.assertTrue(runner.target_lock.has_known_bosses)

    def test_numbered_run_same_scope_read_failure_keeps_known_boss(self):
        from tests.test_ssjj_challenge_course import NumberedStationTests
        from tools.ssjj_challenge_battle import ChallengeStopped

        fixture = NumberedStationTests()
        runner = fixture.executor([])
        runner.target_lock.select((enemy(1, boss=True),), ORIGIN)
        runner.boss = Mock(side_effect=ChallengeStopped('memory retry exhausted'))
        with (fixture.controls(), patch.object(stations, 'desktop_key_down', create=True, return_value=False),
              self.assertRaises(ChallengeStopped)):
            runner.run([{'number': 1, 'position': fixture.actor.position, 'tasks': [{'type': 'boss'}]}])
        self.assertEqual(runner.target_lock.identity, 1)
        self.assertTrue(runner.target_lock.has_known_bosses)

    def test_numbered_run_typed_stop_clears_lock_with_released_key(self):
        from tests.test_ssjj_challenge_course import NumberedStationTests
        from macroflow.execution.player.control import PlaybackStopped

        fixture = NumberedStationTests()
        runner = fixture.executor([])
        runner.target_lock.select((enemy(1, boss=True),), ORIGIN)
        runner.boss = Mock(side_effect=PlaybackStopped())
        with (fixture.controls(), patch.object(stations, 'desktop_key_down', return_value=False),
              self.assertRaises(PlaybackStopped)):
            runner.run([{'number': 1, 'position': fixture.actor.position, 'tasks': [{'type': 'boss'}]}])
        self.assertFalse(runner.target_lock.has_known_bosses)

    def test_station_normal_exit_waits_for_consumed_turn_before_next_context(self):
        from tests.test_aim_sky_regression import DelayedCollector
        from tools import ssjj_challenge_battle as challenge

        client = DelayedCollector(consume_after=0)
        client.position = client.actor = ORIGIN
        now = [0.]
        session = SimpleNamespace(map_room=SCOPE, process_input=client.route, input_guard=Mock(),
                                  playback_player=None, reader=SimpleNamespace(), native_single_owner=True, deadline=1.)

        def frame(*args, **kwargs):
            client.advance()
            return client.tick, ORIGIN, client.rendered, (-.06, -.06), (), SimpleNamespace(position=ORIGIN)

        session.aim_frame = Mock(side_effect=frame)
        with (patch.object(stations, 'monotonic', side_effect=lambda: now[0]),
              patch.object(stations, 'sleep', create=True,
                           side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(ssjj_aim.time, 'monotonic', side_effect=lambda: now[0])):
            with stations.StationAim(session) as aim:
                aim.tick(SimpleNamespace(camera=ORIGIN, angles=(0., 0.), gains=(-.06, -.06),
                                         fresh_until=.1), client.enemy(35, 0, 1).feet, track_target=True)
            self.assertEqual(client.applied, [1])
            self.assertEqual(len(client.commands), 1)
            self.assertTrue(session.aim_frame.called)
            with stations.StationAim(session) as next_aim:
                self.assertIsNone(next_aim.pending)

    def test_station_normal_exit_cancels_only_exact_unconsumed_turn_without_reading_fake_feedback(self):
        from tests.test_aim_sky_regression import DelayedCollector
        from tools import ssjj_challenge_battle as challenge

        client = DelayedCollector(consume_after=3)
        session = SimpleNamespace(map_room=SCOPE, process_input=client.route, input_guard=Mock(),
                                  playback_player=None, native_single_owner=True, deadline=1., aim_frame=Mock())
        with (patch.object(stations, 'monotonic', return_value=0.),
              patch.object(challenge, 'monotonic', return_value=0.),
              patch.object(ssjj_aim.time, 'monotonic', return_value=0.)):
            with stations.StationAim(session) as aim:
                aim.tick(SimpleNamespace(camera=client.position, angles=(0., 0.), gains=(-.06, -.06),
                                         fresh_until=.1), client.enemy(35, 0, 1).feet, track_target=True)
        session.aim_frame.assert_not_called()
        self.assertEqual(client.revocations, [(0, False)])
        self.assertEqual(client.applied, [])
        self.assertNotIn('_station_aim_state', vars(session))

    def test_station_normal_exit_times_out_without_feedback_and_does_not_enter_next_task(self):
        from tests.test_aim_sky_regression import DelayedCollector
        from tools import ssjj_challenge_battle as challenge

        client = DelayedCollector(consume_after=0)
        now = [0.]
        session = SimpleNamespace(map_room=SCOPE, process_input=client.route, input_guard=Mock(),
                                  playback_player=None, reader=SimpleNamespace(), native_single_owner=True, deadline=.1,
                                  aim_frame=Mock(return_value=(1, ORIGIN, (0., 0.), (-.06, -.06), (),
                                                               SimpleNamespace(position=ORIGIN))))
        next_task = Mock()
        with (patch.object(stations, 'monotonic', side_effect=lambda: now[0]),
              patch.object(stations, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(ssjj_aim.time, 'monotonic', side_effect=lambda: now[0])):
            with self.assertRaisesRegex(RuntimeError, '未确认.*转向'):
                with stations.StationAim(session) as aim:
                    aim.tick(SimpleNamespace(camera=client.position, angles=(0., 0.), gains=(-.06, -.06),
                                             fresh_until=.1), client.enemy(35, 0, 1).feet, track_target=True)
                next_task()
        next_task.assert_not_called()
        self.assertLessEqual(session.aim_frame.call_count, 6)
        self.assertEqual(len(client.commands), 1)
        self.assertIn('_station_aim_state', vars(session))

    def test_station_changed_target_waits_for_both_consumed_turn_axes(self):
        from tests.test_aim_sky_regression import DelayedCollector

        client = DelayedCollector(consume_after=0)
        session = SimpleNamespace(map_room=SCOPE, process_input=client.route, input_guard=Mock())
        with (patch.object(stations, '_AimInputs', return_value=Mock(held=False)),
              patch.object(stations, 'monotonic', return_value=0.),
              patch.object(ssjj_aim.time, 'monotonic', return_value=0.)):
            aim = stations.StationAim(session)
            frame = SimpleNamespace(camera=client.position, angles=(0., 0.), gains=(-.06, -.06), fresh_until=.1)
            aim.tick(frame, client.enemy(35, 20, 1).feet, track_target=True)
            frame.angles = (35., 0.)
            aim.tick(frame, client.enemy(-35, -20, 2).feet, track_target=True)
            self.assertEqual(len(client.commands), 1)
            frame.angles = (35., 20.)
            aim.tick(frame, client.enemy(-35, -20, 2).feet, track_target=True)
        self.assertEqual(len(client.commands), 2)
        self.assertEqual(client.revocations, [(0, True)])

    def test_challenge_scope_exception_closes_actual_transport_before_reentry(self):
        from tools import ssjj_challenge_battle as challenge

        session = SimpleNamespace(reader=Mock(), process_input=Mock())
        battle = object.__new__(challenge.ChallengeBattle)
        battle._session = session
        error = ValueError('station task failed')
        with patch.object(challenge.ChallengeBattle, '__enter__', return_value=battle):
            with self.assertRaises(ValueError) as raised:
                with battle:
                    raise error
        self.assertIs(raised.exception, error)
        session.process_input.close.assert_called_once()
        session.reader.close.assert_called_once()
        self.assertIsNone(battle._session)

    def test_station_exception_exit_preserves_consumed_pending_and_original_error(self):
        from tests.test_aim_sky_regression import DelayedCollector

        client = DelayedCollector(consume_after=0)
        session = SimpleNamespace(map_room=SCOPE, process_input=client.route, input_guard=Mock())
        held = Mock(held=False)
        error = ValueError('original task failure')
        with (patch.object(stations, '_AimInputs', return_value=held),
              patch.object(stations, 'monotonic', return_value=0.)):
            try:
                with stations.StationAim(session) as aim:
                    aim.tick(SimpleNamespace(camera=client.position, angles=(0., 0.), gains=(-.06, -.06),
                                             fresh_until=.1), client.enemy(35, 0, 1).feet, track_target=True)
                    held.close.side_effect = RuntimeError('cleanup failure')
                    raise error
            except Exception as actual:
                self.assertIs(actual, error)
            resumed = stations.StationAim(session)
            self.assertIsNotNone(resumed.pending)
            resumed.tick(SimpleNamespace(camera=client.position, angles=(0., 0.), gains=(-.06, -.06),
                                         fresh_until=.1), client.enemy(-35, 0, 2).feet, track_target=True)
        self.assertEqual(len(client.commands), 1)

    def test_station_aim_already_checks_fresh_ray_after_camera_slides(self):
        held = Mock(held=False)
        held.hold_fire.side_effect = lambda **kwargs: setattr(held, 'held', True)
        held.release.side_effect = lambda: setattr(held, 'held', False)
        session, channel = SimpleNamespace(map_room=SCOPE, input_guard=Mock()), Mock()
        first = SimpleNamespace(camera=ORIGIN, angles=(0., 0.), gains=(-1., -1.), fresh_until=1.)
        second = SimpleNamespace(camera=(100., 0., 0.), angles=(45., 0.), gains=(-1., -1.), fresh_until=1.)
        third = SimpleNamespace(camera=(100., 0., 0.), angles=(90., 0.), gains=(-1., -1.), fresh_until=1.)
        with (patch.object(stations, '_AimInputs', return_value=held),
              patch.object(stations, '_private_input', return_value=channel),
              patch.object(stations, 'monotonic', return_value=0.)):
            aim = stations.StationAim(session)
            aim.tick(first, (100., 100., 0.), track_target=True)
            aim.tick(second, (100., 100., 0.), track_target=True)
            held.hold_fire.assert_not_called()
            aim.tick(third, (100., 100., 0.), track_target=True)
        held.hold_fire.assert_called_once()
        self.assertEqual(channel.turn.call_count, 2)

    def test_numbered_run_settlement_releases_its_shared_target(self):
        from tests.test_ssjj_challenge_course import NumberedStationTests
        from tools.ssjj_challenge_battle import ChallengeBattleSettled

        fixture = NumberedStationTests()
        runner = fixture.executor([])
        runner.target_lock.select((enemy(1, boss=True),), ORIGIN)
        runner.boss = Mock(side_effect=ChallengeBattleSettled('confirmed'))
        with fixture.controls(), self.assertRaises(ChallengeBattleSettled):
            runner.run([{'number': 1, 'position': fixture.actor.position,
                         'tasks': [{'type': 'boss'}]}])
        self.assertIsNone(runner.target_lock.identity)

    def execute_clear(self, snapshots, *, counts, timeout=.06, task='clear'):
        now = [0.]
        actor = SimpleNamespace(position=ORIGIN, on_ground=True)
        session = SimpleNamespace(reader=SimpleNamespace(), playback_player=None, map_room=SCOPE,
                                  player=lambda: actor, deadline=0., pve=SimpleNamespace(
                                      read_enemy_counts=lambda reader: SimpleNamespace(
                                          map_id=SCOPE[0], mobs=counts[0], bosses=counts[1])))
        session.aim_frame = Mock(side_effect=[(tick, ORIGIN, (0., 0.), (-1., -1.), enemies, actor)
                                              for tick, enemies in enumerate(snapshots, 1)])
        course = SimpleNamespace(session=session, room=SCOPE, plan={'map_id': SCOPE[0]}, _check=Mock(),
                                 _wait=lambda ms: now.__setitem__(0, now[0] + ms / 1000))
        sequence = [0]

        def sample(room):
            sequence[0] += 1
            return SimpleNamespace(wave=3, wave_sequence=sequence[0])

        progress = SimpleNamespace(sample=sample)
        aim = Mock()
        aim.__enter__ = Mock(return_value=aim)
        aim.__exit__ = Mock(return_value=False)
        with (patch.object(stations, 'ChallengeProgress', return_value=progress),
              patch.object(stations, 'StationAim', return_value=aim),
              patch.object(stations, 'monotonic', side_effect=lambda: now[0])):
            runner = stations.StationRunner(course)
            with self.assertRaisesRegex(TimeoutError, '清怪' if task == 'clear' else 'Boss'):
                getattr(runner, task)({'wave': 3, 'no_mobs_seconds': 0., 'timeout_seconds': timeout}, ORIGIN)
        return aim

    def test_numbered_clear_prioritizes_boss_and_keeps_it_when_another_gets_nearer(self):
        minor, a, b = enemy(1), enemy(2, 200, boss=True), enemy(3, 300, boss=True)
        aim = self.execute_clear([(minor, a, b), (minor, enemy(2, 400, boss=True), b),
                                  (minor, b)], counts=(1, 2))
        self.assertEqual([item.args[1] for item in aim.tick.call_args_list],
                         [(200., 0., 18.), (400., 0., 18.)])

    def test_numbered_clear_does_not_finish_while_living_boss_remains(self):
        boss = enemy(2, boss=True)
        aim = self.execute_clear([(boss,)] * 4, counts=(0, 1), timeout=.08)
        self.assertEqual(aim.tick.call_count, 4)

    def test_numbered_clear_waits_for_other_known_boss_missing_after_current_boss_dies(self):
        a, b = enemy(1, boss=True), enemy(2, 200, boss=True)
        aim = self.execute_clear([(a, b), (enemy(1, boss=True, dead=True),), (enemy(3, 10),)],
                                 counts=(0, 0))
        self.assertEqual([item.args[1] for item in aim.tick.call_args_list], [(100., 0., 18.)])

    def test_numbered_boss_keeps_current_identity_after_turn_and_missing_sample(self):
        a, b = enemy(1, boss=True), enemy(2, 200, boss=True)
        a_far, b_near = enemy(1, 300, boss=True), enemy(2, 20, boss=True)
        aim = self.execute_clear([(a, b), (a_far, b_near), (b_near,), (a_far, b_near),
                                  (a_far, b_near)], counts=(0, 2), timeout=.08, task='boss')
        self.assertEqual([item.args[1] for item in aim.tick.call_args_list], [(300., 0., 18.)] * 3)
