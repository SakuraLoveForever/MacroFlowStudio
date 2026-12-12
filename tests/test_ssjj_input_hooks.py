from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_input_hooks as hooks_backend
from macroflow.execution import ssjj_rift_input as input_backend


class HookSessionTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock(pid=2)
        self.process.is_running.return_value = True
        self.process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
        self.exports = Mock()
        self.exports.status.return_value = {'hooks': 6, 'calls': 1, 'failure': None}
        self.exports.arm.return_value = {'armed': True, 'target': 0x1234}
        self.exports.set_keys.return_value = {'keys': ['W']}
        self.exports.release_all.return_value = {'released': True}
        self.exports.dispose.return_value = {'disposed': True}
        self.script = Mock()
        self.script.exports_sync = self.exports
        self.session = Mock()
        self.session.create_script.return_value = self.script
        self.enterContext(patch('frida.attach', return_value=self.session))
        self.enterContext(patch.object(hooks_backend, 'frida_native_deadline', side_effect=lambda *_: nullcontext()))
        self.window = self.enterContext(patch.object(hooks_backend, 'unity_window', return_value=0x1234))

    def open(self):
        return hooks_backend.open_input_hooks(self.process, 0x1234)

    def test_open_installs_the_confirmed_hook_agent_and_arms_the_unity_window(self):
        session = self.open()
        self.addCleanup(session.close)
        source = self.session.create_script.call_args.args[0]
        for export in ('GetAsyncKeyState', 'GetKeyState', 'GetKeyboardState', 'GetForegroundWindow'):
            self.assertIn(export, source)
        self.exports.arm.assert_called_once_with(0x1234)

    def test_open_fails_closed_before_attach_when_the_battle_is_not_verified(self):
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '战斗归属'):
            hooks_backend.open_input_hooks(self.process, 0x1234, verify=lambda: False)
        self.session.create_script.assert_not_called()

    def test_open_rejects_a_changed_unity_window(self):
        self.window.return_value = 0x9999
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, 'Unity 窗口'):
            self.open()
        self.session.create_script.assert_not_called()

    def test_open_rejects_an_implementation_that_registers_other_hooks(self):
        self.exports.status.return_value = {'hooks': 5, 'calls': 1, 'failure': None}
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '钩子数量'):
            self.open()
        self.assertEqual(self.session.detach.call_count, 1)

    def test_open_reports_a_script_failure(self):
        self.exports.status.return_value = {'hooks': 6, 'calls': 0, 'failure': 'boom'}
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, 'boom'):
            self.open()

    def test_open_requires_the_game_to_poll_the_hooked_queries(self):
        self.exports.status.return_value = {'hooks': 6, 'calls': 0, 'failure': None}
        with patch.object(hooks_backend.time, 'monotonic', side_effect=[0.0, 3.0]), \
                patch.object(hooks_backend.time, 'sleep'):
            with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '输入查询'):
                self.open()
        self.exports.dispose.assert_called_once_with()

    def test_set_keys_validates_allowlist_and_lease_before_native_call(self):
        session = self.open()
        self.addCleanup(session.close)
        self.exports.set_keys.return_value = {'keys': ['W', 'Space']}
        session.set_keys(['W', 'Space'], lease_ms=500)
        self.exports.set_keys.assert_called_once_with(['W', 'Space'], 500)
        self.exports.set_keys.reset_mock()
        self.exports.set_keys.return_value = {'keys': ['W']}
        for names, lease in ((['X'], 500), (['W', 'W'], 500), (['W'], 5), (['W'], 6000), ('W', 500)):
            with self.subTest(names=names, lease=lease):
                with self.assertRaises(ValueError):
                    session.set_keys(names, lease_ms=lease)
        self.exports.set_keys.assert_not_called()

    def test_set_keys_reports_a_mismatched_receipt(self):
        session = self.open()
        self.addCleanup(session.close)
        self.exports.set_keys.return_value = {'keys': ['S']}
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '后台按键确认'):
            session.set_keys(['W'])

    def test_release_all_requires_its_ack(self):
        session = self.open()
        self.addCleanup(session.close)
        session.release_all()
        self.exports.release_all.assert_called_once_with()
        self.exports.release_all.return_value = {'released': False}
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '释放确认'):
            session.release_all()
        self.exports.release_all.return_value = {'released': True}
        session.close()

    def test_unavailable_process_blocks_status_before_native_calls(self):
        session = self.open()
        self.addCleanup(session.close)
        self.process.is_running.return_value = False
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '已退出'):
            session.status()
        self.exports.status.assert_called_once_with()

    def test_close_disposes_the_script_and_detaches_one_session(self):
        session = self.open()
        session.close()
        self.exports.release_all.assert_called_once_with()
        self.exports.dispose.assert_called_once_with()
        self.session.detach.assert_called_once_with()
        session.close()
        self.session.detach.assert_called_once_with()

    def test_close_fails_closed_when_the_dispose_ack_is_missing(self):
        self.exports.dispose.return_value = {'disposed': False}
        session = self.open()
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '停止确认'):
            session.close()
        self.session.detach.assert_called_once_with()

    def test_close_after_process_exit_skips_native_calls(self):
        session = self.open()
        self.process.is_running.return_value = False
        session.close()
        self.exports.dispose.assert_not_called()
        self.session.detach.assert_not_called()


class DesktopBattleTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock(pid=2)
        self.process.is_running.return_value = True
        self.process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
        self.enterContext(patch.object(hooks_backend.psutil, 'Process', return_value=self.process))
        self.pids = self.enterContext(patch.object(hooks_backend, 'battle_pids', return_value=[2]))
        self.window = self.enterContext(patch.object(hooks_backend, 'unity_window', return_value=0x1234))

    def test_binds_one_battle_and_its_unity_window(self):
        self.assertEqual(hooks_backend.desktop_battle(2), (self.process, 0x1234))

    def test_rejects_a_foreign_process(self):
        self.process.name.return_value = 'notepad.exe'
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, 'Unity 战斗端'):
            hooks_backend.desktop_battle(2)

    def test_rejects_an_ambiguous_battle_instance(self):
        self.pids.return_value = [2, 3]
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '唯一实例'):
            hooks_backend.desktop_battle(2)

    def test_rejects_a_missing_unity_window(self):
        self.window.return_value = None
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, 'Unity 窗口'):
            hooks_backend.desktop_battle(2)

    def test_rejects_an_exited_battle(self):
        self.process.is_running.return_value = False
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '已退出'):
            hooks_backend.desktop_battle(2)


class DesktopRouteTests(unittest.TestCase):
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
        self.exports.enable_combat.return_value = {'enabled': True}
        self.exports.set_combat_input.return_value = {'armed': True, 'frames': 1}
        self.exports.release_combat_input.return_value = {'released': True}
        self.exports.release_user_keys.return_value = {'released': True}
        self.exports.dispose.return_value = {'disarmed': True, 'disposed': True}
        self.session = Mock()
        self.session.create_script.return_value.exports_sync = self.exports
        self.attach = self.enterContext(patch('frida.attach', return_value=self.session))
        self.enterContext(patch.object(input_backend, 'frida_native_deadline', side_effect=lambda *_: nullcontext()))
        self.desktop = self.enterContext(patch.object(input_backend, 'desktop_battle', return_value=(self.game, 0x1234)))

    def open(self):
        return input_backend.open_desktop_input(self.player, self.reader, 121104)

    def test_open_binds_the_verified_desktop_battle_and_the_mono_channel(self):
        context = self.open()
        self.addCleanup(context.close)
        self.desktop.assert_called_once_with(2)
        self.attach.assert_called_once_with(2)

    def test_desktop_battle_failure_blocks_attach(self):
        self.desktop.side_effect = hooks_backend.InputHookUnavailable('战斗端不是唯一实例')
        with self.assertRaisesRegex(hooks_backend.InputHookUnavailable, '唯一实例'):
            self.open()
        self.attach.assert_not_called()

    def test_open_enables_combat_on_the_mono_channel(self):
        context = self.open()
        self.addCleanup(context.close)
        self.exports.enable_combat.assert_called_once_with()
        self.assertTrue(context.combat_enabled)
        context.combat(fire=True, skill=False, lease_ms=150)
        self.exports.set_combat_input.assert_called_once_with(True, False, 150)

    def test_combat_enable_failure_closes_the_channel(self):
        self.exports.enable_combat.return_value = {'enabled': False}
        with self.assertRaisesRegex(RuntimeError, '后台输入通道'):
            self.open()
        self.exports.dispose.assert_called_once_with()
        self.session.detach.assert_called_once_with()

    def test_move_drives_the_mono_channel(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(forward=True)
        self.exports.set_route_input.assert_called_once_with(['W'], 0, 0, 120)
        context.move()
        self.exports.release_route_keys.assert_called_once_with()

    def test_paused_move_releases_the_mono_channel(self):
        context = self.open()
        self.addCleanup(context.close)
        context.move(forward=True)
        self.exports.set_route_input.reset_mock()
        self.player.paused = True
        context.move(forward=True)
        self.exports.set_route_input.assert_not_called()

    def test_mono_attach_failure_propagates(self):
        self.enterContext(patch.object(input_backend, '_open_process_input', side_effect=RuntimeError('mono')))
        with self.assertRaisesRegex(RuntimeError, 'mono'):
            self.open()

    def test_close_disposes_the_mono_agent(self):
        context = self.open()
        context.close()
        self.exports.dispose.assert_called_once_with()
        self.session.detach.assert_called_once_with()


class HookAgentTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'hook agent simulation requires Node')
    def test_agent_virtualizes_only_scripted_keys_and_the_armed_window(self):
        harness = r"""
const assert = require('node:assert/strict'), vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
let now = 1000, detached = 0;
const attached = new Map(), replaced = [];
const pointer = value => ({ value, isNull: () => false });
const module = { getExportByName: name => ({ name }) };
const rpc = {};
const context = {
    Process: { findModuleByName: () => module },
    Interceptor: { attach(address, handlers) { attached.set(address.name, handlers); return { detach() { detached += 1; } }; } },
    rpc, ptr: pointer, Date: { now: () => now }, Set, Map,
};
vm.runInNewContext(source, context);
assert.deepEqual([...attached.keys()].sort(), ['GetActiveWindow', 'GetAsyncKeyState', 'GetFocus',
    'GetForegroundWindow', 'GetKeyState', 'GetKeyboardState']);

function query(name, args = []) {
    const handler = attached.get(name), state = {}, retval = { replaced: null, replace(value) { this.replaced = value; } };
    if (handler.onEnter) handler.onEnter.call(state, args);
    handler.onLeave.call(state, retval);
    return retval.replaced;
}

assert.equal(query('GetAsyncKeyState', [{ toInt32: () => 0x57 }]), null, 'unarmed key keeps the real state');
assert.equal(rpc.exports.arm(0x1234).armed, true);
rpc.exports.setKeys(['W'], 300);
assert.equal(query('GetAsyncKeyState', [{ toInt32: () => 0x57 }]), 0x8000);
assert.equal(query('GetAsyncKeyState', [{ toInt32: () => 0x41 }]), null);

const cell = { value: 0x01, readU8() { return this.value; }, writeU8(value) { this.value = value; } };
const buffer = { isNull: () => false, add: () => cell };
assert.equal(query('GetKeyboardState', [buffer]), null);
assert.equal(cell.value, 0x81, 'scripted key is OR-ed into the real keyboard state');

assert.equal(query('GetForegroundWindow', []).value, 0x1234);
assert.equal(query('GetActiveWindow', []).value, 0x1234);
assert.equal(query('GetFocus', []).value, 0x1234);

now += 301;
assert.equal(query('GetAsyncKeyState', [{ toInt32: () => 0x57 }]), null, 'lease expires on its own');
assert.equal(rpc.exports.status().keys.length, 0);

now = 2000;
rpc.exports.setKeys(['W'], 5000);
rpc.exports.releaseAll();
assert.equal(rpc.exports.status().keys.length, 0);

assert.throws(() => rpc.exports.setKeys(['X'], 300), /Unsupported background key/);
assert.throws(() => rpc.exports.setKeys(['W'], 5), /lease/);
assert.throws(() => rpc.exports.arm(0), /window handle/);

rpc.exports.disarm();
assert.equal(query('GetForegroundWindow', []), null, 'disarmed window is transparent');
assert.equal(rpc.exports.dispose().disposed, true);
assert.equal(detached, 6);
assert.equal(query('GetAsyncKeyState', [{ toInt32: () => 0x57 }]), null);
"""
        source = Path(hooks_backend.__file__).with_suffix('.js').read_text(encoding='utf-8')
        result = subprocess.run([shutil.which('node'), '-e', harness], input=source, encoding='utf-8',
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
