from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_rift_input as input_backend


class RiftProcessInputTests(unittest.TestCase):
    def setUp(self):
        self.game = Mock(pid=2)
        self.game.is_running.return_value = True
        self.reader = Mock(pid=2)
        self.reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=121104, position=(0.0, 0.0, 0.0), yaw=0.0, pitch=0.0,
            dead=False, on_ground=True, client_time=100,
        )
        self.player = Mock(paused=False, stop_event=Event())
        self.exports = Mock()
        self.exports.status.return_value = {'frames': 1, 'failure': None}
        self.exports.set_route_input.return_value = 11
        self.exports.release_route_keys.return_value = {'released': True}
        self.exports.revoke_route_input.return_value = {'disarmed': True}
        self.exports.dispose.return_value = {'disarmed': True, 'disposed': True}
        self.session = Mock()
        self.session.create_script.return_value.exports_sync = self.exports
        self.background = Mock(return_value=True)
        self.launch = self.enterContext(patch.object(input_backend, 'initialized_battle_launch', return_value=True))
        self.attach = self.enterContext(patch('frida.attach', return_value=self.session))
        self.enterContext(patch.object(input_backend, 'frida_native_deadline', side_effect=lambda *_: nullcontext()))

    def open(self):
        return input_backend.open_unity_route_input(
            self.player, self.reader, 121104, process=self.game, room='42', background_check=self.background)

    def test_context_binds_exact_process_and_cancels_route_before_dispose(self):
        context = self.open()
        self.addCleanup(context.close)
        self.launch.assert_called_once_with(self.game, '42')
        self.attach.assert_called_once_with(2)
        context.move(forward=True, dx=16)
        context.move()
        self.exports.set_route_input.assert_called_once_with(['W'], 16, 0, 120)
        self.exports.release_route_keys.assert_called_once_with()
        self.exports.revoke_route_input.assert_not_called()
        context.close()
        self.assertEqual([call[0] for call in self.exports.method_calls[-2:]], ['revoke_route_input', 'dispose'])
        self.session.detach.assert_called_once_with()

    def test_cancelled_turn_requires_an_exact_unapplied_revoke_receipt(self):
        for receipt in (
            {'id': 11, 'frames': 0, 'turnRequested': True, 'turnApplied': False, 'reason': 'disarmed'},
            {'id': 11, 'frames': 1, 'turnRequested': True, 'turnApplied': True, 'reason': 'disarmed'},
            {'id': 10, 'frames': 0, 'turnRequested': True, 'turnApplied': False, 'reason': 'disarmed'},
            None,
        ):
            with self.subTest(receipt=receipt):
                context = self.open()
                context.turn(225, 0)
                self.exports.revoke_route_input.return_value = {'disarmed': True, 'last': receipt}
                context.release()
                self.assertEqual(context.turn_cancelled, receipt is not None and receipt['id'] == 11
                                  and receipt['turnApplied'] is False)
                context.close()

    def test_scoped_checkpoint_interrupts_paused_desktop_startup_and_detaches(self):
        self.player.paused = True
        self.player.wait_while_paused.side_effect = AssertionError('entered global pause wait')
        scoped_check = Mock(side_effect=input_backend.PlaybackStopped())
        with (patch.object(input_backend, 'desktop_battle', return_value=(self.game, 42)),
              self.assertRaises(input_backend.PlaybackStopped)):
            input_backend.open_desktop_input(self.player, self.reader, 121104,
                                             checkpoint_check=scoped_check)
        scoped_check.assert_called_once_with()
        self.player.wait_while_paused.assert_not_called()
        self.session.create_script.assert_not_called()
        self.session.detach.assert_called_once_with()

    def test_default_checkpoint_keeps_existing_player_pause_behavior(self):
        context = self.open()
        self.addCleanup(context.close)
        self.player.wait_while_paused.assert_called()

    def test_existing_foreground_guard_or_wrong_room_blocks_attach(self):
        self.background.return_value = False
        with self.assertRaisesRegex(RuntimeError, '后台隔离'):
            self.open()
        self.background.return_value = True
        self.launch.return_value = False
        with self.assertRaisesRegex(RuntimeError, '房间'):
            self.open()
        self.attach.assert_not_called()

    def test_turn_without_keys_keeps_a_full_window_for_the_collector(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(dx=2658, lease_seconds=.005)
        context.move()
        self.exports.set_route_input.assert_called_once_with([], 2658, 0, 120)
        self.exports.release_route_keys.assert_not_called()
        self.exports.revoke_route_input.assert_not_called()
        context.release()
        self.exports.revoke_route_input.assert_called_once_with()

    def test_combined_turn_and_walk_retains_the_short_movement_window(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(forward=True, dx=56, lease_seconds=.005)
        self.exports.set_route_input.assert_called_once_with(['W'], 56, 0, 5)

    def test_stall_confirmation_requires_the_exact_pure_forward_receipt(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(forward=True)
        for location, receipt, expected in (
                ('route', {'id': 11, 'frames': 2, 'turnRequested': False}, True),
                ('last', {'id': 11, 'frames': 1, 'turnRequested': False}, True),
                ('last', {'id': 11, 'frames': 0, 'turnRequested': False}, False),
                ('last', {'id': 10, 'frames': 3, 'turnRequested': False}, False),
                ('route', {'id': 11, 'frames': 3, 'turnRequested': True}, False)):
            with self.subTest(location=location, receipt=receipt):
                self.exports.status.return_value = {'failure': None, location: receipt}
                self.assertIs(context.forward_received(), expected)
        context.release()
        self.exports.status.return_value = {'last': {'id': 11, 'frames': 2, 'turnRequested': False}}
        self.assertFalse(context.forward_received())

    def test_release_reports_a_missed_pulse_only_for_its_exact_zero_frame_receipt(self):
        context = self.open()
        self.addCleanup(context.close)
        for receipt, expected in (
                ({'id': 11, 'frames': 0, 'reason': 'expired'}, True),
                ({'id': 11, 'frames': 0, 'reason': 'released'}, True),
                ({'id': 11, 'frames': 1, 'reason': 'released'}, None),
                ({'id': 12, 'frames': 0, 'reason': 'released'}, None),
                ({'id': 11, 'frames': 0, 'reason': 'fault'}, None),
                ({'id': 11, 'frames': 0, 'reason': 'released', 'turnRequested': True}, None),
                (None, None)):
            with self.subTest(receipt=receipt):
                context.move(forward=True, lease_seconds=.02)
                self.exports.release_route_keys.return_value = {
                    'released': True, 'last': {'turnRequested': False, **receipt} if receipt else None}
                self.assertIs(context.move(), expected)

        context.move(forward=True, dx=56, lease_seconds=.02)
        self.exports.release_route_keys.return_value = {
            'released': True, 'last': {'id': 11, 'frames': 0, 'reason': 'released', 'turnRequested': False}}
        self.assertIsNone(context.move())

    @unittest.skipUnless(shutil.which('node'), 'collector interleaving simulation requires Node')
    def test_collector_counts_inflight_writes_and_bounds_recovery_to_one_frame(self):
        harness = r"""
const assert = require('node:assert/strict'), vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const offset = source.indexOf('let hook, instance');
assert.ok(offset >= 0);
const rpc = {}, nil = { isNull: () => true }, collector = {}, domain = {};
let axis = 0;
const self = { isNull: () => false, equals: other => self === other,
    add: () => ({ readFloat: () => axis, writeFloat: value => { axis = value; } }) };
let callback, completeFrame, receipt, queued = 0, releaseDuringEnqueue = true, time = 0;
const instanceValue = { writePointer() {}, readPointer: () => self };
vm.runInNewContext(source.slice(offset), {
    rpc, nil, collector, domain, instanceValue, maxRouteFrames: 3,
    Date: { now: () => time }, keys: { W: 119, S: 115 },
    entry: {}, vtable: {}, singleton: {}, readStatic() {},
    domainOfThread: () => ({ equals: other => other === domain }), objectClass: () => ({ equals: () => true }),
    addKey: {}, keyArgs: {}, keyValue: { writeS32() {} }, xOffset: 0, yOffset: 4, leftOffset: 0, attackOffset: null,
    exception: { writePointer() {}, readPointer: () => nil },
    invoke() { queued++; if (releaseDuringEnqueue) receipt = rpc.exports.releaseRouteKeys(); },
    Interceptor: { attach(_entry, hook) { callback = hook.onEnter; completeFrame = hook.onLeave; return {}; } },
});
callback.call({ threadId: 1 }, [self]);
const command = rpc.exports.setRouteInput(['W'], 0, 0, 20);
time = 16;
callback.call({ threadId: 1 }, [self]);
assert.equal(queued, 1);
assert.equal(receipt.last.id, command);
assert.equal(receipt.last.frames, 1);

releaseDuringEnqueue = false;
const pulse = rpc.exports.setRoutePulse('W');
time += 33;
callback.call({ threadId: 1 }, [self]);
assert.equal(rpc.exports.status().last.id, pulse);
assert.equal(rpc.exports.status().last.frames, 1);
assert.equal(queued, 2);
time += 16;
callback.call({ threadId: 1 }, [self]);
assert.equal(queued, 2);

const revoked = rpc.exports.setRoutePulse('S');
assert.equal(rpc.exports.revokeRouteInput().id, revoked);
time += 33;
callback.call({ threadId: 1 }, [self]);
assert.equal(queued, 2);

const expired = rpc.exports.setRoutePulse('S');
time += 60;
callback.call({ threadId: 1 }, [self]);
assert.equal(rpc.exports.status().last.id, expired);
assert.equal(rpc.exports.status().last.frames, 0);
assert.equal(queued, 2);

const turn = rpc.exports.setRouteInput(['W'], 18, 0, 120);
assert.equal(rpc.exports.setRouteInput(['W'], 0, 0, 120), turn, 'keep the pending turn');
const turnFrame = { threadId: 1 };
time += 16;
callback.call(turnFrame, [self]);
completeFrame.call(turnFrame);
assert.equal(axis, 18);
assert.equal(queued, 3);
const walk = rpc.exports.setRouteInput(['W'], 0, 0, 120);
assert.notEqual(walk, turn, 'renew as a pure walk after the turn was applied');
time += 16;
callback.call({ threadId: 1 }, [self]);
assert.equal(queued, 4, 'W reaches the next frame');
assert.equal(rpc.exports.status().route.turnRequested, false);
assert.equal(rpc.exports.status().route.frames, 1);
"""
        source = Path(input_backend.__file__).with_suffix('.js').read_text(encoding='utf-8')
        result = subprocess.run([shutil.which('node'), '-e', harness], input=source, encoding='utf-8',
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_precision_retry_arms_a_single_bounded_backward_frame(self):
        context = self.open()
        self.addCleanup(context.close)
        self.exports.set_route_pulse.return_value = 22
        self.assertEqual(context.pulse_once(backward=True), .06)
        self.exports.set_route_pulse.assert_called_once_with('S')
        self.exports.set_route_input.assert_not_called()
        self.assertTrue(context.backward)
        self.assertIsNone(context.move())
        self.assertFalse(context.forward or context.backward)
        self.exports.release_route_keys.assert_called_once_with()

    def test_precision_retry_is_revoked_if_the_player_pauses_while_it_is_pending(self):
        context = self.open()
        self.addCleanup(context.close)
        self.exports.set_route_pulse.return_value = 22

        self.assertEqual(context.pulse_once(backward=False), .06)
        self.player.paused = True
        context.checkpoint()
        self.exports.set_route_pulse.assert_called_once_with('W')
        self.exports.revoke_route_input.assert_called_once_with()
        self.player.wait_while_paused.reset_mock()
        self.assertEqual(context.pulse_once(backward=False), 0)
        self.exports.set_route_pulse.assert_called_once()
        self.player.wait_while_paused.assert_not_called()

    def test_precision_retry_does_not_arm_when_the_current_pose_is_airborne(self):
        context = self.open()
        self.addCleanup(context.close)
        self.reader.snapshot_stable.return_value.on_ground = False
        self.exports.set_route_pulse.return_value = 22
        self.assertEqual(context.pulse_once(backward=False), 0)
        self.exports.set_route_pulse.assert_not_called()

    def test_isolation_loss_revokes_existing_command_before_any_new_command(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(forward=True)
        self.background.return_value = False
        with self.assertRaisesRegex(RuntimeError, '后台隔离'):
            context.move(dx=16)
        self.exports.set_route_input.assert_called_once_with(['W'], 0, 0, 120)
        self.exports.revoke_route_input.assert_called_once_with()

    def test_isolation_is_rechecked_after_reading_movement_state(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(forward=True)
        self.background.side_effect = [True, False]
        with self.assertRaisesRegex(RuntimeError, '后台隔离'):
            context.move(dx=16)
        self.exports.set_route_input.assert_called_once_with(['W'], 0, 0, 120)
        self.exports.revoke_route_input.assert_called_once_with()

    def test_pause_during_snapshot_revokes_input_and_skips_the_new_pulse(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(forward=True)

        def pause_after_read():
            self.player.paused = True
            return self.reader.snapshot_stable.return_value

        self.reader.snapshot_stable.side_effect = pause_after_read
        context.move(dx=16)
        self.exports.set_route_input.assert_called_once_with(['W'], 0, 0, 120)
        self.exports.revoke_route_input.assert_called_once_with()

    def test_pid_replacement_after_attach_does_not_load_script(self):
        self.attach.side_effect = lambda _: self.replace_process()
        with self.assertRaisesRegex(RuntimeError, '战斗进程'):
            self.open()
        self.session.create_script.assert_not_called()
        self.session.detach.assert_called_once_with()

    def replace_process(self):
        self.game.is_running.return_value = False
        return self.session

    def test_failed_dispose_ack_still_detaches_and_fails_closed(self):
        context = self.open()
        self.exports.dispose.return_value = {'disposed': False}
        with self.assertRaisesRegex(RuntimeError, '停止确认'):
            context.close()
        self.session.detach.assert_called_once_with()

    def test_original_process_can_exit_during_terminal_dispose(self):
        context = self.open()

        def exit_while_disposing():
            self.game.is_running.return_value = False
            raise RuntimeError('session closed by the exiting process')

        self.exports.dispose.side_effect = exit_while_disposing
        context.close()
        self.exports.dispose.assert_called_once_with()
