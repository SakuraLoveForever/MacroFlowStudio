"""Fresh-pose correction and caller liveness without any game/desktop IO."""
from threading import Event, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

from macroflow.execution import zeustool_native_runner as native
from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution.player.control import PlaybackStopped
from tests import test_all_map_swift as swift
from tests.test_ssjj_route_precision import Movement
from tools import ssjj_challenge_battle as challenge
from macroflow.execution import ssjj_rift_input as process_input


class NativeMouseInterferenceTests(unittest.TestCase):
    def aim_fixture(self):
        fixture = swift.AllMapSwiftAimTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.session.native_single_owner = True
        channel = fixture.session.process_input = Mock(turn_cancelled=False)
        channel.turn.side_effect = fixture.record('turn')
        channel.release.side_effect = fixture.record('revoke')
        channel.cancel_turn.side_effect = fixture.record('revoke')
        channel.combat.side_effect = lambda **kw: fixture.record('fire')('left', kw['fire']) or True
        channel.release_combat.side_effect = lambda: fixture.record('fire')('left', False)
        return fixture

    def test_enemy_and_fixed_gate_recompute_full_error_during_continuous_interference(self):
        for fixed in (False, True):
            with self.subTest(fixed=fixed):
                fixture = self.aim_fixture()
                target = swift.enemy(feet=(0, 100, 0))
                # No pair of equal angles, with both worsening and improving errors.
                angles = [-10, -20, 10, -30, 20, -40, 30, 90]
                known = {tick: angles[(tick - 2) // 10] for tick in range(2, 82)}
                values = [swift.combat_frame(tick, target, angles=(yaw, 0)) for tick, yaw in known.items()]
                values.append(swift.combat_frame(82))
                source = iter(values)
                def frame(*args, **kwargs):
                    value = next(source, swift.combat_frame(83, angles=(90, 0)))
                    fixture.current_tick = value[0]
                    return value
                fixture.session.aim_frame = frame
                fixture.session.deadline = 1.5 if fixed else 10
                options = {'aim_distance': 8000, 'fixed_target': target.feet} if fixed else {'engage_distance': 300, 'aim_distance': 8000}
                with patch.object(challenge, 'Thread'):
                    fixture.current_tick = 1
                    challenge._aim(fixture.session, initial_frame=swift.combat_frame(1, target), **options)
                turns = [event for event in fixture.events if event[2] == 'turn']
                self.assertGreater(len(turns), 3)
                known[1] = 0
                for tick, _, _, dx, dy in turns:
                    self.assertEqual(dx, round(((90 - known[tick] + 180) % 360 - 180) / -.12))
                    self.assertEqual(dy, 0)
                self.assertTrue(any(event[2:] == ('fire', 'left', True) for event in fixture.events))
                fixture.session.process_input.cancel_turn.assert_not_called()

    def test_navigation_keeps_correcting_more_than_four_disturbed_turns(self):
        class Disturbed(Movement):
            single_frame_turns = continuous_turns = True
            def __init__(self):
                super().__init__()
                self._route_sensitivity = .2
                self._route_pitch_sensitivity = .2
                self.revokes = 0
            def cancel_turn(self):
                self.revokes += 1
                self.move()
            def wait(self, ms=0):
                super().wait(ms)
                if self.now < .8:
                    self.yaw -= 2
                if self.now > 5:
                    raise AssertionError('correction must converge once interference ends')
        movement = Disturbed()
        movement.run([(0, 0, 0), (300, 0, 0)], strict_path=True, full_turns=True,
                     continuous_walk=True, align_initial_pitch=False)
        self.assertGreater(movement.revokes, 4)
        self.assertLess(abs(movement.position[0] - 300), 25)

    def test_sleep_and_receipt_wait_report_heartbeat_only_on_caller(self):
        player = SimpleNamespace(on_heartbeat=Mock(), stop_event=Event())
        runtime = native.NativeAutorouteRuntime(SimpleNamespace(player=player), map_ids=(47,))
        runtime._paused_seconds = lambda: 0.
        class ReceiptEvent:
            def __init__(self):
                self.calls = 0
            def wait(self, seconds):
                self.calls += 1
                runtime._io_revision += 1
                return self.calls > 2
        runtime.worker = object()
        with patch.object(native, 'Event', ReceiptEvent):
            runtime.invoke('position')
        self.assertGreaterEqual(player.on_heartbeat.call_count, 2)
        player.on_heartbeat.reset_mock()
        runtime.invoke('sleep', 25)
        self.assertGreaterEqual(player.on_heartbeat.call_count, 1)

    def test_stop_during_caller_wait_propagates(self):
        player = SimpleNamespace(on_heartbeat=Mock(), stop_event=Event())
        player.stop_event.set()
        runtime = native.NativeAutorouteRuntime(SimpleNamespace(player=player), map_ids=(47,))
        runtime._paused_seconds = lambda: 0.
        with self.assertRaises(PlaybackStopped):
            runtime.invoke('sleep', 1)

    def test_fire_stays_held_when_the_next_live_enemy_replaces_the_first(self):
        fixture = self.aim_fixture()
        from macroflow.execution.mojin_combat import MojinCombat
        combat = fixture.session.native_combat = MojinCombat(log=Mock(), normal_actions=(('mouse:left', 200),))
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session, driver.channel = fixture.session, fixture.session.process_input
        fixture.session.native_send_action = driver.send_action
        first = swift.enemy(1, (100, 0, 0))
        second = swift.enemy(2, (0, 100, 0))
        dead_first = SimpleNamespace(identity=first.identity, boss=False, dead=True)
        fixture.samples([swift.combat_frame(tick, dead_first, second, angles=(90, 0))
                         for tick in range(2, 6)] + [swift.combat_frame(6)])
        with patch.object(challenge, 'Thread'):
            fixture.current_tick = 1
            challenge._aim(fixture.session, engage_distance=300, aim_distance=8000,
                           initial_frame=swift.combat_frame(1, first))
        releases = [tick for tick, _, kind, *args in fixture.events if kind == 'fire' and args == ['left', False]]
        self.assertTrue(releases)
        self.assertTrue(all(tick == 6 for tick in releases), fixture.events)
        self.assertFalse(combat.actions_active)

    def test_boost_confirms_every_key_and_final_primary_before_starting_cooldown(self):
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace()
        driver.channel = Mock()
        driver.runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        driver.configure_boost('3e', 200, 20)
        sent = []
        driver.channel.queue_key.side_effect = lambda key: sent.append(key) or len(sent)
        driver.channel.queued_key_status.return_value = 'queued'
        driver.tick_boost(0)
        driver.tick_boost(1)
        self.assertEqual(sent, [51])
        driver.channel.queued_key_status.return_value = 'expired'
        driver.tick_boost(1.1)
        self.assertEqual(sent, [51, 51])
        driver.channel.queued_key_status.return_value = 'applied'
        for moment in (1.2, 1.3, 1.401, 1.402, 1.5, 1.603):
            driver.tick_boost(moment)
        self.assertEqual(sent, [51, 51, 69, 49])
        self.assertEqual(driver.boost_cycles, 0)
        driver.channel.queued_key_status.side_effect = [OSError('delayed receipt'), 'queued', 'applied']
        for moment in (2, 2.1, 2.2):
            driver.tick_boost(moment)
        self.assertEqual(sent, [51, 51, 69, 49])
        self.assertEqual(driver.boost_cycles, 1)
        self.assertEqual(driver.boost._ready_at[0], 22.2)

    def test_pending_key_acceptance_retry_reuses_request_id_then_next_key_advances_it(self):
        channel = process_input._ProcessRoute(Mock(paused=False), Mock(), 47, Mock(), Mock(), Mock())
        channel.checkpoint = Mock()
        channel._exports = Mock()
        channel._exports.queue_user_key.side_effect = [OSError('lost acceptance'),
            {'accepted': True, 'id': 11}, {'accepted': True, 'id': 12}]
        with patch.object(process_input, 'frida_native_deadline', return_value=nullcontext()):
            with self.assertRaises(OSError):
                channel.queue_key(51)
            self.assertEqual(channel.queue_key(51), 11)
            self.assertEqual(channel.queue_key(69), 12)
        self.assertEqual([call.args for call in channel._exports.queue_user_key.call_args_list],
                         [('Three', 1), ('Three', 1), ('E', 2)])

    def test_cancel_turn_keeps_combat_and_queued_user_keys_untouched(self):
        channel = process_input._ProcessRoute(Mock(), Mock(), 47, Mock(), Mock(), Mock())
        channel._armed = channel.combat_enabled = True
        channel._turn_command = 4
        channel._exports = Mock()
        channel._exports.revoke_route_input.return_value = {'disarmed': True, 'last': {
            'id': 4, 'turnRequested': True, 'turnApplied': False, 'reason': 'disarmed'}}
        with patch.object(process_input, 'frida_native_deadline', return_value=nullcontext()):
            channel.cancel_turn()
        self.assertTrue(channel.turn_cancelled)
        channel._exports.release_combat_input.assert_not_called()
        channel._exports.release_user_keys.assert_not_called()

    def test_same_session_action_error_is_retried_after_interruptible_ticks(self):
        driver = Mock(in_flight=False)
        runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        receipt = {'ready': Event()}
        runtime.commands.put(('position', (), receipt))
        with patch.object(runtime, '_execute', side_effect=[RuntimeError('temporary'), (1, 2, 3)]) as execute:
            with patch.object(native, 'monotonic', return_value=0):
                runtime._drain()
                runtime._drain()
            self.assertFalse(receipt['ready'].is_set())
            self.assertEqual(execute.call_count, 1)
            with patch.object(native, 'monotonic', return_value=1):
                runtime._drain()
        self.assertTrue(receipt['ready'].is_set())
        self.assertEqual(receipt['value'], (1, 2, 3))
        self.assertNotIn('error', receipt)
        driver.session.input_guard.assert_called_once()
        driver.release.assert_called_once()

    def test_session_loss_during_action_error_is_preserved_for_outer_recovery(self):
        driver = Mock(in_flight=False)
        invalid = challenge.ChallengeStopped('room changed')
        driver.session.input_guard.side_effect = invalid
        runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        receipt = {'ready': Event()}
        runtime.commands.put(('position', (), receipt))
        with patch.object(runtime, '_execute', side_effect=OSError('read failed')):
            runtime._drain()
        self.assertIs(receipt['error'], invalid)
        self.assertTrue(receipt['ready'].is_set())
        self.assertTrue(runtime.commands.empty())

    def test_standalone_rebinds_after_error_but_finishes_normally_after_victory(self):
        player = Mock(stop_event=Event(), on_restart_workflow_request=Mock(return_value=True), _workflow_context=False)
        player.stop_event.wait = Mock(return_value=False)
        first, second = Mock(), Mock()
        first.run.side_effect = RuntimeError('binding failed')
        second.run.return_value = {'settled': True, 'victory': True}
        with (patch.object(native, 'load_native_program', return_value=({'map_ids': (47,)}, Mock())),
              patch.object(native, 'NativeAutorouteRuntime', side_effect=[first, second]) as runtimes):
            self.assertEqual(native.run_native_autoroute('unused', player), second.run.return_value)
        self.assertEqual(runtimes.call_count, 2)
        player.on_restart_workflow_request.assert_not_called()
        player.stop_event.wait.assert_called_once_with(1)
        self.assertTrue(any('binding failed' in call.args[0] for call in player._log_event.call_args_list))

    def test_room_creation_error_hands_off_once_and_user_stop_prevents_recovery(self):
        from macroflow.execution import ssjj_challenge_actions as room_actions, ssjj_input_hooks
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                player = Mock(stop_event=Event(), on_restart_workflow_request=Mock(return_value=True), _workflow_context=True)
                def fail(*args):
                    if stopped:
                        player.stop_event.set()
                    raise RuntimeError('unknown creation receipt')
                with (patch.object(native, 'load_native_program', return_value=({'map_ids': (47,)}, Mock())),
                      patch.object(ssjj_input_hooks, 'battle_pids', return_value=()),
                      patch.object(room_actions, 'run_challenge_action', side_effect=fail) as create,
                      patch.object(native, 'NativeAutorouteRuntime') as runtimes,
                      self.assertRaises(PlaybackStopped)):
                    native.run_native_autoroute('unused', player, room={'mode': 1})
                create.assert_called_once()
                runtimes.assert_not_called()
                self.assertEqual(player.on_restart_workflow_request.call_count, 0 if stopped else 1)

    def test_heartbeat_without_io_progress_does_not_hide_a_stuck_owner(self):
        player = SimpleNamespace(on_heartbeat=Mock(), stop_event=Event())
        runtime = native.NativeAutorouteRuntime(SimpleNamespace(player=player), map_ids=(47,))
        runtime.worker = object()
        for _ in range(20):
            runtime._check_error()
        self.assertEqual(player.on_heartbeat.call_count, 1)
        runtime._io_revision += 1
        runtime._check_error()
        self.assertEqual(player.on_heartbeat.call_count, 2)

    def test_long_aim_loop_advances_boost_receipts_and_turns_on_the_same_io_owner(self):
        from time import perf_counter
        started = perf_counter()
        fixture = self.aim_fixture()
        fixture.session.deadline = 22
        fixture.session.active = Mock()
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session, driver.channel = fixture.session, fixture.session.process_input
        runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        driver.runtime = runtime
        driver.checkpoint = Mock()
        driver.configure_boost('3e', 200, 20)
        calls = []
        owner = current_thread()
        def queue(key):
            self.assertIs(current_thread(), owner)
            calls.append((key, fixture.clock))
            return len(calls)
        driver.channel.queue_key.side_effect = queue
        driver.channel.queued_key_status.return_value = 'applied'
        ticks, published_yaw = 0, 0.
        def turn(dx, dy):
            nonlocal published_yaw
            fixture.record('turn')(dx, dy)
            published_yaw += dx * -.12
        fixture.session.process_input.turn.side_effect = turn
        def frame(*args, **kwargs):
            nonlocal ticks
            ticks += 1
            fixture.current_tick = ticks
            # One living target keeps moving; the next camera frame confirms
            # the entire previous collector command before another is issued.
            import math
            angle = math.radians(ticks * 10 % 360)
            target = swift.enemy(1, (100 * math.cos(angle), 100 * math.sin(angle), 0))
            return swift.combat_frame(ticks, target, angles=(published_yaw, 0))
        fixture.session.aim_frame = frame
        with (patch.object(challenge, 'Thread'),
              patch.object(native, 'monotonic', side_effect=lambda: fixture.clock)):
            challenge._aim(fixture.session, aim_distance=8000, checkpoint=runtime.io_checkpoint)
        self.assertEqual([key for key, _ in calls], [51, 69, 49, 51, 69, 49])
        self.assertEqual(driver.boost_cycles, 2)
        self.assertGreater(ticks, 1000)
        self.assertGreater(len([event for event in fixture.events if event[2] == 'turn']), 500)
        self.assertGreaterEqual(calls[3][1] - calls[2][1], 20)
        self.assertGreaterEqual(calls[1][1] - calls[0][1], .2)
        self.workload_metrics = {'simulated_seconds': 22, 'frames': ticks,
            'turns': len([event for event in fixture.events if event[2] == 'turn']),
            'boost_keys': [key for key, _ in calls], 'boost_cycles': driver.boost_cycles,
            'wall_seconds': perf_counter() - started, 'io_owners': 1}

    def test_native_retry_pose_requires_fresh_valid_telemetry_not_a_quiet_mouse(self):
        battle = object.__new__(challenge.ChallengeBattle)
        samples = iter([SimpleNamespace(client_time=1, on_ground=True, yaw=10),
                        SimpleNamespace(client_time=2, on_ground=True, yaw=-40)])
        session = SimpleNamespace(native_single_owner=True, deadline=10, input_guard=Mock(),
                                  player=lambda: next(samples))
        with patch.object(challenge, 'monotonic', return_value=0), patch.object(challenge, 'sleep'):
            self.assertEqual(battle._wait_for_stable_pose(session).yaw, -40)

    def test_native_aim_preserves_real_session_and_stop_exceptions(self):
        for failure in (PlaybackStopped(), challenge.ChallengeBattleSettled('settled'),
                        challenge.ChallengeStopped('room changed'), navigation.RouteActorDead('dead')):
            fixture = self.aim_fixture()
            fixture.session.input_guard.side_effect = failure
            with patch.object(challenge, 'Thread'), self.assertRaises(type(failure)) as caught:
                challenge._aim(fixture.session, aim_distance=8000, engage_distance=300)
            self.assertIs(caught.exception, failure)
            fixture.session.process_input.turn.assert_not_called()

    def test_close_pending_preserves_retirement_and_original_error_before_rebind(self):
        from macroflow.execution.adventure_background_guard import BattleGuardCleanupPending
        channel = process_input._ProcessRoute(Mock(), Mock(), 47, Mock(), Mock(), Mock())
        channel._detach.wait.return_value = False
        with self.assertRaises(BattleGuardCleanupPending) as caught:
            channel.close()
        pending = caught.exception
        self.assertIs(pending.retirement, channel._detach)
        original = RuntimeError('operation failed')
        driver = Mock()
        driver.open.side_effect = original
        driver.close.side_effect = pending
        runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        with self.assertRaises(BattleGuardCleanupPending) as runtime_error:
            runtime.run(lambda api: api.position())
        self.assertIs(runtime_error.exception, pending)
        self.assertIs(pending.__cause__, original)

    def test_pending_cleanup_fences_new_owner_and_user_stop_prevents_rebind(self):
        from macroflow.execution.adventure_background_guard import BattleGuardCleanupPending
        for stop in (False, True):
            with self.subTest(stop=stop):
                events = []
                player = Mock(stop_event=Event(), on_restart_workflow_request=None, _workflow_context=False)
                player.stop_event.wait = Mock(side_effect=lambda seconds: stop)
                error = BattleGuardCleanupPending('old hook still attached')
                error.retirement = Mock()
                def retire(**kwargs):
                    events.append('retire')
                    return len(events) >= 3
                error.retirement.wait.side_effect = retire
                first, second = Mock(), Mock()
                first.run.side_effect = error
                second.run.side_effect = lambda *args, **kwargs: events.append('new-owner') or {'victory': True}
                with (patch.object(native, 'load_native_program', return_value=({'map_ids': (47,)}, Mock())),
                      patch.object(native, 'NativeAutorouteRuntime', side_effect=[first, second]) as bind):
                    if stop:
                        with self.assertRaises(PlaybackStopped):
                            native.run_native_autoroute('unused', player)
                        self.assertEqual(bind.call_count, 1)
                    else:
                        self.assertEqual(native.run_native_autoroute('unused', player), {'victory': True})
                        self.assertEqual(events, ['retire', 'retire', 'retire', 'new-owner'])

    def test_action_cancel_failure_still_closes_the_bound_session(self):
        driver = native.NativeBattleDriver(Mock(), {})
        driver.boost, driver.combat, driver.battle = Mock(), Mock(), Mock()
        driver.battle.__exit__ = Mock()
        driver.boost.cancel_actions.side_effect = RuntimeError('key cleanup failed')
        with self.assertRaisesRegex(RuntimeError, 'key cleanup failed'):
            driver.close()
        driver.combat.cancel_actions.assert_called_once()
        driver.battle.__exit__.assert_called_once_with(None, None, None)

    def test_terminal_collector_or_mismatched_receipt_leaves_recovery_instead_of_waiting_1000_ticks(self):
        for receipt in (None, {'id': 99, 'state': 'applied'},
                        {'id': 1, 'state': 'fault', 'failure': 'AddKey fault'}):
            with self.subTest(receipt=receipt):
                channel = process_input._ProcessRoute(Mock(paused=False), Mock(), 47, Mock(), Mock(), Mock())
                channel.checkpoint = Mock()
                channel._exports = Mock()
                channel._exports.queue_user_key.return_value = {'accepted': True, 'id': 1}
                channel._exports.queued_key_status.return_value = receipt
                driver = native.NativeBattleDriver(Mock(), {})
                driver.session, driver.channel = SimpleNamespace(), channel
                driver.runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
                driver.configure_boost('3e', 200, 20)
                with patch.object(process_input, 'frida_native_deadline', return_value=nullcontext()):
                    driver.tick_boost(0)
                    with self.assertRaises(process_input.ProcessInputFailed):
                        for now in range(1, 1001):
                            driver.tick_boost(now)
                self.assertEqual(channel._exports.queued_key_status.call_count, 1)
                self.assertEqual(channel._exports.queue_user_key.call_count, 1)
                self.assertEqual(driver.boost_cycles, 0)

    def test_terminal_channel_error_never_enters_same_session_action_retry(self):
        driver = Mock(in_flight=False)
        runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        failure = process_input.ProcessInputFailed('collector fault')
        receipt = {'ready': Event()}
        runtime.commands.put(('position', (), receipt))
        with patch.object(runtime, '_execute', side_effect=failure):
            runtime._drain()
        self.assertIs(receipt['error'], failure)
        self.assertTrue(receipt['ready'].is_set())
        self.assertTrue(runtime.commands.empty())
        driver.session.input_guard.assert_not_called()

    def test_terminal_boost_error_closes_real_controller_before_standalone_rebind(self):
        events = []
        player = Mock(stop_event=Event(), on_restart_workflow_request=None, _workflow_context=False,
                      _pause_started_at=None, _total_pause_seconds=0., paused=False)
        player.stop_event.wait = Mock(return_value=False)
        channel = process_input._ProcessRoute(player, Mock(), 47, Mock(), Mock(), Mock())
        channel.checkpoint = Mock()
        channel._exports = Mock()
        channel._exports.queue_user_key.return_value = {'accepted': True, 'id': 1}
        channel._exports.queued_key_status.side_effect = [None, None, PlaybackStopped()]
        driver = native.NativeBattleDriver(player, {})
        driver.session, driver.channel = SimpleNamespace(), channel
        driver.open = Mock()
        driver.checkpoint = Mock()
        driver.observe = Mock(return_value=SimpleNamespace(settled=False))
        driver.close = Mock(side_effect=lambda: events.append('old-closed'))
        runtime = driver.runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        driver.configure_boost('3e', 200, 20)
        def program(api):
            while True:
                api.sleep(10)
        successful = Mock()
        successful.run.return_value = {'settled': True, 'victory': True}
        def bind(*args, **kwargs):
            if not events:
                return runtime
            self.assertFalse(runtime.worker.is_alive())
            events.append('new-bound')
            return successful
        with (patch.object(native, 'load_native_program', return_value=({'map_ids': (47,)}, program)),
              patch.object(native, 'NativeAutorouteRuntime', side_effect=bind),
              patch.object(process_input, 'frida_native_deadline', return_value=nullcontext())):
            self.assertEqual(native.run_native_autoroute('unused', player), successful.run.return_value)
        self.assertEqual(events, ['old-closed', 'new-bound'])
        self.assertIsInstance(runtime.error, process_input.ProcessInputFailed)
        self.assertEqual(channel._exports.queue_user_key.call_count, 1)
        self.assertEqual(channel._exports.queued_key_status.call_count, 1)
        self.assertEqual(driver.boost_cycles, 0)

    def test_in_flight_boost_receipt_waits_without_requeue_or_counting_completion(self):
        channel = process_input._ProcessRoute(Mock(paused=False), Mock(), 47, Mock(), Mock(), Mock())
        channel.checkpoint = Mock()
        channel._exports = Mock()
        channel._exports.queue_user_key.side_effect = [
            {'accepted': True, 'id': 1}, {'accepted': True, 'id': 2}, {'accepted': True, 'id': 3}]
        channel._exports.queued_key_status.return_value = {'id': 1, 'state': 'in-flight'}
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session, driver.channel = SimpleNamespace(), channel
        driver.runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        driver.configure_boost('3e', 200, 20)
        with patch.object(process_input, 'frida_native_deadline', return_value=nullcontext()):
            driver.tick_boost(0)
            for now in range(1, 1001):
                driver.tick_boost(now)
            self.assertEqual(driver.boost_pending, 1)
            self.assertEqual(driver.boost_cycles, 0)
            self.assertEqual(channel._exports.queue_user_key.call_count, 1)
            channel._exports.queued_key_status.return_value = {'id': 1, 'state': 'applied'}
            driver.tick_boost(1000.1)
            driver.tick_boost(1000.301)
            self.assertEqual(driver.boost_pending, 2)
            self.assertEqual([call.args[0] for call in channel._exports.queue_user_key.call_args_list], ['Three', 'E'])

    def test_cancelling_an_in_flight_boost_key_does_not_clear_its_pending_identity(self):
        channel = process_input._ProcessRoute(Mock(), Mock(), 47, Mock(), Mock(), Mock())
        channel._exports = Mock()
        channel._exports.cancel_queued_key.return_value = {'cancelled': False, 'state': 'in-flight'}
        driver = native.NativeBattleDriver(Mock(), {})
        driver.channel, driver.boost_pending = channel, 1
        with patch.object(process_input, 'frida_native_deadline', return_value=nullcontext()):
            driver.send_boost_action(51, False)
        self.assertEqual(driver.boost_pending, 1)
        channel._exports.cancel_queued_key.assert_called_once_with(1)
        channel._exports.queue_user_key.assert_not_called()

    def test_two_logical_e_keys_get_two_distinct_acknowledged_requests(self):
        channel = process_input._ProcessRoute(Mock(paused=False), Mock(), 47, Mock(), Mock(), Mock())
        channel.checkpoint = Mock()
        channel._exports = Mock()
        def accept(name, request):
            channel._exports.queued_key_status.return_value = {'id': request, 'state': 'applied'}
            return {'accepted': True, 'id': request}
        channel._exports.queue_user_key.side_effect = accept
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session, driver.channel = SimpleNamespace(), channel
        driver.runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        driver.configure_boost('ee', 200, 20)
        with patch.object(process_input, 'frida_native_deadline', return_value=nullcontext()):
            for millisecond in range(1001):
                driver.tick_boost(millisecond / 1000)
                if driver.boost_cycles:
                    break
        self.assertEqual([call.args for call in channel._exports.queue_user_key.call_args_list],
                         [('E', 1), ('E', 2), ('One', 3)])
        self.assertEqual(driver.boost_cycles, 1)

    def test_user_stop_while_key_in_flight_disposes_and_detaches_without_new_bind(self):
        player = Mock(stop_event=Event(), on_restart_workflow_request=None, _workflow_context=False,
                      _pause_started_at=None, _total_pause_seconds=0., paused=False)
        channel = process_input._ProcessRoute(player, Mock(), 47, Mock(), Mock(), Mock())
        channel.checkpoint = Mock()
        channel._exports = Mock()
        channel._exports.queue_user_key.return_value = {'accepted': True, 'id': 1}
        def in_flight():
            player.stop_event.set()
            return {'id': 1, 'state': 'in-flight'}
        channel._exports.queued_key_status.side_effect = in_flight
        channel._exports.cancel_queued_key.return_value = {'cancelled': False, 'state': 'in-flight'}
        channel._exports.dispose.return_value = {'disarmed': True, 'disposed': True}
        channel._detach.wait.return_value = True
        driver = native.NativeBattleDriver(player, {})
        driver.session, driver.channel = SimpleNamespace(), channel
        driver.open, driver.checkpoint = Mock(), Mock()
        driver.observe = Mock(return_value=SimpleNamespace(settled=False))
        driver.battle = SimpleNamespace(__exit__=lambda *args: channel.close())
        runtime = driver.runtime = native.NativeAutorouteRuntime(driver, map_ids=(47,))
        driver.configure_boost('3e', 200, 20)
        def program(api):
            while True:
                api.sleep(10)
        with (patch.object(native, 'load_native_program', return_value=({'map_ids': (47,)}, program)),
              patch.object(native, 'NativeAutorouteRuntime', return_value=runtime) as bind,
              patch.object(process_input, 'frida_native_deadline', return_value=nullcontext()),
              self.assertRaises(PlaybackStopped)):
            native.run_native_autoroute('unused', player)
        bind.assert_called_once()
        channel._exports.queue_user_key.assert_called_once()
        channel._exports.dispose.assert_called_once()
        channel._detach.wait.assert_called_once()
        self.assertTrue(channel._closed)


if __name__ == '__main__':
    unittest.main()
