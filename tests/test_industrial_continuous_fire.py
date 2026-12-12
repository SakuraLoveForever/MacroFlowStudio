"""Offline native-route fire leases; every input boundary is mocked."""
from contextlib import ExitStack
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.player.control import PlaybackStopped
from tools import ssjj_challenge_battle as challenge


ORIGIN = (0., 0., 0.)


def enemy(identity, point=(100., 0., 0.), *, dead=False, center=True, boss=False):
    return SimpleNamespace(identity=identity, feet=point, center=point if center else None,
                           dead=dead, boss=boss)


class IndustrialContinuousFireTests(unittest.TestCase):
    def replay(self, frames, *, route=True, on_frame=None, failure=None, clear_wait=.06):
        now, current, edges, turns, cancels = [0.], [0], [], [], []
        channel = Mock(turn_cancelled=False)
        physical = [False]

        def combat_input(*, fire, **kwargs):
            if fire != physical[0]:
                edges.append((current[0], fire))
                physical[0] = fire
            return fire

        def release():
            combat_input(fire=False)

        channel.combat.side_effect = combat_input
        channel.release_combat.side_effect = release
        channel.release.side_effect = release
        channel.turn.side_effect = lambda *args: turns.append((current[0], args)) or True
        channel.cancel_turn.side_effect = lambda: cancels.append(current[0])
        policy = SimpleNamespace(auto_fire=True, auto_attack=True, actions_blocked=False,
                                 clear_wait=clear_wait, report_target=Mock(), tick_actions=Mock(),
                                 cancel_actions=Mock())
        session = SimpleNamespace(native_single_owner=True, process_input=channel,
                                  native_combat=policy, input_guard=Mock(), playback_player=None,
                                  deadline=2., reader=SimpleNamespace(), map_room=(100001, 1, 2, 3, 4),
                                  pve=SimpleNamespace(SnapshotChanged=ValueError), native_send_action=Mock())

        def frame(*args, **kwargs):
            current[0] += 1
            if on_frame is not None:
                on_frame(current[0], channel, policy, session, now)
            item = frames[min(current[0] - 1, len(frames) - 1)]
            if isinstance(item, BaseException):
                raise item
            enemies, angles = item
            return current[0], ORIGIN, angles, (-1., -1.), enemies, ORIGIN

        session.aim_frame = Mock(side_effect=frame)
        with ExitStack() as stack:
            for name in ('pause_navigation', 'update_suspended_pose', 'send_button', 'send_key',
                         'send_move_relative'):
                stack.enter_context(patch.object(challenge, name))
            stack.enter_context(patch.object(challenge, 'desktop_key_down', return_value=False))
            stack.enter_context(patch.object(challenge, 'monotonic', side_effect=lambda: now[0]))
            stack.enter_context(patch.object(challenge, 'sleep',
                                            side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)))
            if failure is not None:
                with self.assertRaises(failure):
                    challenge._aim(session, 'body', engage_distance=300 if route else None, aim_distance=8000)
                result = None
            else:
                result = challenge._aim(session, 'body', engage_distance=300 if route else None, aim_distance=8000)
        self.assertNotIn('native_aim_inputs', vars(session))
        policy.cancel_actions.assert_called_once_with()
        return edges, turns, cancels, result, channel

    def test_held_route_fire_survives_target_switch_and_missing_body_point(self):
        a, dead_a = enemy(1), enemy(1, dead=True)
        b, missing_b, dead_b = enemy(2, (0., 200., 0.)), enemy(2, (0., 200., 0.), center=False), enemy(2, dead=True)
        edges, turns, _, result, _ = self.replay([
            ([a], (0., 0.)), ([dead_a, b], (0., 0.)),
            ([dead_a, missing_b], (90., 0.)), ([dead_a, dead_b], (90., 0.)),
        ], on_frame=lambda tick, channel, *_: setattr(channel, 'turn_cancelled', tick >= 3))
        self.assertEqual(edges, [(1, True), (4, False)])
        self.assertEqual(result['left_press_intervals'], 1)
        self.assertEqual([tick for tick, _ in turns], [2])

    def test_held_fire_renews_while_old_turn_cancellation_waits_for_receipt(self):
        a, dead_a = enemy(1), enemy(1, dead=True)
        b, dead_b = enemy(2, (0., 200., 0.)), enemy(2, dead=True)
        edges, turns, cancels, result, _ = self.replay([
            ([a], (0., 0.)), ([a], (10., 0.)), ([dead_a, b], (10., 0.)),
            ([dead_a, b], (5., 0.)), ([dead_a, b], (5., 0.)),
            ([dead_a, b], (5., 0.)), ([dead_a, b], (90., 0.)),
            ([dead_a, dead_b], (90., 0.)),
        ], on_frame=lambda tick, channel, *_: setattr(channel, 'turn_cancelled', tick >= 5))
        self.assertEqual(edges, [(1, True), (8, False)])
        self.assertEqual([tick for tick, _ in turns], [2, 6])
        self.assertEqual(cancels, [3])
        self.assertEqual(result['left_press_intervals'], 1)

    def test_restored_aim_point_does_not_bypass_requested_cancellation(self):
        a, missing = enemy(1), enemy(1, center=False)
        restored = enemy(1, (0., 200., 0.))
        edges, turns, cancels, _, _ = self.replay([
            ([a], (0., 0.)), ([a], (10., 0.)), ([missing], (10., 0.)),
            ([restored], (5., 0.)), ([restored], (5., 0.)), ([restored], (5., 0.)),
            ([restored], (90., 0.)), ([], (90., 0.)),
        ], on_frame=lambda tick, channel, *_: setattr(channel, 'turn_cancelled', tick >= 5))
        self.assertEqual(edges, [(1, True), (8, False)])
        self.assertEqual([tick for tick, _ in turns], [2, 6])
        self.assertEqual(cancels, [3])

    def test_consumed_old_turn_uses_complete_fresh_angle_confirmation(self):
        a, dead_a, b = enemy(1), enemy(1, dead=True), enemy(2, (0., 200., 0.))
        edges, turns, cancels, _, _ = self.replay([
            ([a], (0., 0.)), ([a], (10., 0.)), ([dead_a, b], (5., 0.)),
            ([dead_a, b], (0., 0.)), ([dead_a, b], (0., 0.)),
            ([dead_a, b], (90., 0.)), ([], (90., 0.)),
        ])
        self.assertEqual(edges, [(1, True), (7, False)])
        self.assertEqual([tick for tick, _ in turns], [2, 5])
        self.assertEqual(cancels, [3])

    def test_missing_consumed_turn_feedback_times_out_and_releases_fire(self):
        a, dead_a, b = enemy(1), enemy(1, dead=True), enemy(2, (0., 200., 0.))
        edges, turns, cancels, _, _ = self.replay([
            ([a], (0., 0.)), ([a], (10., 0.)), ([dead_a, b], (5., 0.)),
        ], failure=RuntimeError)
        self.assertEqual(edges[0], (1, True))
        self.assertFalse(edges[-1][1])
        self.assertLess(edges[-1][0], 30)
        self.assertEqual([tick for tick, _ in turns], [2])
        self.assertEqual(cancels, [3])



    def test_auto_fire_off_releases_even_without_an_aim_point(self):
        a = enemy(1)
        edges, _, _, _, _ = self.replay([([a], (0., 0.)), ([enemy(1, center=False)], (0., 0.)),
                                        ([], (0., 0.))],
                                       on_frame=lambda tick, channel, policy, *_: setattr(policy, 'auto_fire', tick < 2))
        self.assertEqual(edges, [(1, True), (2, False)])

    def test_dead_frame_releases_immediately_during_pending_turn(self):
        a = enemy(1)
        edges, _, _, _, _ = self.replay([([a], (0., 0.)), ([a], (10., 0.)),
                                        ([enemy(1, dead=True)], (10., 0.))],
                                       on_frame=lambda tick, channel, *_: setattr(channel, 'turn_cancelled', tick >= 4))
        self.assertEqual(edges, [(1, True), (3, False)])

    def test_out_of_aim_range_releases_without_extending_attack_scope(self):
        edges, _, _, _, _ = self.replay([([enemy(1)], (0., 0.)),
                                        ([enemy(1, (9000., 0., 0.))], (0., 0.))])
        self.assertEqual(edges, [(1, True), (2, False)])

    def test_post_engage_clear_wait_still_returns_with_far_enemies_alive(self):
        observed_times = []
        edges, _, _, result, channel = self.replay([([enemy(1)], (0., 0.)),
                                                    ([enemy(1, (2000., 0., 0.))], (0., 0.))],
            on_frame=lambda tick, channel, policy, session, now: observed_times.append(now[0]))
        self.assertEqual(edges, [(1, True), (2, False)])
        self.assertLess(edges[-1][0], 10)
        self.assertEqual(result['left_press_intervals'], 1)
        self.assertGreaterEqual(observed_times[-1] - observed_times[1], .06)


    def test_pause_releases_and_resumption_reacquires_only_while_aligned(self):
        owner = Mock(paused=True, stop_event=Event(), wait_while_paused=Mock(return_value=False))

        def pause(tick, channel, policy, session, now):
            session.playback_player = owner if tick == 2 else None

        edges, _, _, _, _ = self.replay([([enemy(1)], (0., 0.))] * 3 + [([], (0., 0.))], on_frame=pause)
        self.assertEqual(edges, [(1, True), (2, False), (3, True), (4, False)])

    def test_stop_and_actor_invalid_state_release_held_fire(self):
        for error in (PlaybackStopped(), challenge.RouteActorDead('dead'),
                      challenge.ChallengeStopped('invalid game state')):
            with self.subTest(error=type(error).__name__):
                edges, _, _, _, _ = self.replay([([enemy(1)], (0., 0.)), error], failure=type(error))
                self.assertEqual(edges, [(1, True), (2, False)])

    def test_stale_lease_releases_before_next_fresh_sample(self):
        def expire(tick, channel, policy, session, now):
            if tick == 2:
                now[0] += challenge.AIM_LEASE
                with session.native_aim_inputs.lock:
                    session.native_aim_inputs._expire_locked()

        edges, _, _, _, _ = self.replay([([enemy(1)], (0., 0.)), ([], (0., 0.))], on_frame=expire)
        self.assertEqual(edges, [(1, True), (2, False)])
