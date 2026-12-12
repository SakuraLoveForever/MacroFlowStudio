"""One fresh native sample commits at most one fire renewal while turning."""
from unittest import TestCase
from tests import test_industrial_continuous_fire as fire


class AimHoldTimingTests(TestCase):
    def test_partial_feedback_renews_native_hold_once_per_fresh_frame(self):
        fixture = fire.IndustrialContinuousFireTests()
        calls = []

        def observe(tick, channel, *_):
            if tick > 1:
                calls.append(channel.combat.call_count)

        edges, turns, _, result, channel = fixture.replay([
            ([fire.enemy(1)], (0., 0.)),
            ([fire.enemy(1)], (10., 0.)),
            ([fire.enemy(1)], (5., 0.)),
            ([fire.enemy(1)], (0., 0.)),
            ([], (0., 0.)),
        ], on_frame=observe)
        self.assertEqual(edges, [(1, True), (5, False)])
        self.assertEqual(result['left_press_intervals'], 1)
        self.assertEqual([tick for tick, _ in turns], [2])
        self.assertEqual(calls[:4], [1, 2, 3, 4])
        self.assertEqual(channel.combat.call_count, 4)

    def test_target_switch_preserves_hold_while_turning_to_next_live_enemy(self):
        fixture = fire.IndustrialContinuousFireTests()
        first, dead_first = fire.enemy(1), fire.enemy(1, dead=True)
        second = fire.enemy(2, (0., 200., 0.))
        edges, turns, _, result, _ = fixture.replay([
            ([first], (0., 0.)), ([dead_first, second], (0., 0.)),
            ([dead_first, second], (30., 0.)), ([dead_first, second], (90., 0.)),
            ([], (90., 0.)),
        ])
        self.assertEqual(edges, [(1, True), (5, False)])
        self.assertEqual(result['left_press_intervals'], 1)
        self.assertEqual([tick for tick, _ in turns], [2])

    def test_pending_feedback_does_not_pay_twice_for_the_same_fire_rpc(self):
        fixture = fire.IndustrialContinuousFireTests()
        rpc_durations = []
        guards = []

        def observe(tick, channel, policy, session, now):
            if tick != 1:
                return
            original = channel.combat.side_effect

            def combat_input(**kwargs):
                now[0] += .03
                rpc_durations.append(.03)
                return original(**kwargs)

            channel.combat.side_effect = combat_input
            session.input_guard.side_effect = lambda: guards.append(now[0])

        edges, _, _, result, channel = fixture.replay([
            ([fire.enemy(1)], (0., 0.)),
            ([fire.enemy(1)], (10., 0.)),
            ([fire.enemy(1)], (5., 0.)),
            ([fire.enemy(1)], (0., 0.)),
            ([], (0., 0.)),
        ], on_frame=observe)
        self.assertEqual(edges, [(1, True), (5, False)])
        self.assertEqual(result['left_press_intervals'], 1)
        self.assertEqual(len(rpc_durations), 4)
        self.assertAlmostEqual(sum(rpc_durations), .12)
        self.assertGreaterEqual(len(guards), 4)

    def test_expired_native_hold_cannot_be_renewed_from_an_old_sample(self):
        from unittest.mock import Mock, patch
        from types import SimpleNamespace
        from tools import ssjj_challenge_battle as challenge
        now = [0.]
        channel = Mock()
        channel.combat.return_value = True
        session = SimpleNamespace(native_single_owner=True, process_input=channel,
            native_combat=None, playback_player=None, input_guard=Mock(), deadline=2.)
        with patch.object(challenge, 'monotonic', side_effect=lambda: now[0]):
            inputs = challenge._AimInputs(session)
            self.assertTrue(inputs.hold_fire(fresh_until=.18))
            now[0] = .2
            self.assertFalse(inputs.hold_fire(fresh_until=.18))
            self.assertFalse(inputs.held)
            channel.combat.assert_called_once_with(fire=True, skill=False, lease_ms=180)
            channel.release_combat.assert_called_once_with()
            inputs.close()

    def test_200ms_handoff_releases_and_does_not_turn_from_that_old_sample(self):
        fixture = fire.IndustrialContinuousFireTests()

        def delayed_frame(tick, channel, policy, session, now):
            if tick == 2:
                now[0] += .2
                with session.native_aim_inputs.lock:
                    session.native_aim_inputs._expire_locked()

        edges, turns, _, result, _ = fixture.replay([
            ([fire.enemy(1)], (0., 0.)),
            ([fire.enemy(2, (0., 200., 0.))], (0., 0.)),
            ([], (0., 0.)),
        ], on_frame=delayed_frame)
        self.assertEqual(edges, [(1, True), (2, False)])
        self.assertEqual(turns, [])
        self.assertEqual(result['left_press_intervals'], 1)
