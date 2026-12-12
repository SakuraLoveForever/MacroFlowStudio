import json
import shutil
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_background_guard import AGENT, AdventureBackgroundGuard


class AdventureBackgroundGuardTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'isolated native API simulation requires Node')
    def test_guard_blocks_cursor_and_owned_activation_but_preserves_foreign_windows(self):
        harness = r"""
const vm = require('node:vm'), assert = require('node:assert');
const source = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
function check(aliased, missing = null) {
const hooks = {}, calls = [], reverted = [], messages = [], rpc = {};
const api = {GetWindowThreadProcessId(hwnd, owner) {owner.writeU32(hwnd === 1 ? 17 : 18); return 9;}};
const names = ['SetCursorPos', 'SetPhysicalCursorPos', 'ClipCursor', 'SetForegroundWindow',
    'BringWindowToTop', 'SetActiveWindow', 'SwitchToThisWindow', 'ShowWindow', 'ShowWindowAsync', 'SetWindowPos'];
for (const name of names) api[name] = (...args) => {calls.push([name, ...args]); return 1;};
const nil = {isNull() {return true;}};
const context = {rpc, send: message => messages.push(message), ptr: () => nil,
    Process: {id: 17, arch: 'x64', getModuleByName: () => ({findExportByName: name =>
        name === missing ? null : aliased && name === 'SetPhysicalCursorPos' ? 'SetCursorPos' : name})},
    NativeFunction: function(name) {return typeof name === 'function' ? name : api[name];},
    NativeCallback: function(fn) {return fn;},
    Memory: {alloc() {let value = 0; return {writeU32(v) {value = v;}, readU32() {return value;}};}},
    Interceptor: {replaceFast(name, callback) {
        if (hooks[name]) throw new Error('already replaced this function');
        hooks[name] = callback; return api[name];},
        revert(name) {reverted.push(name);}, flush() {}}};
vm.runInNewContext(source, context);
assert.equal(messages.length, 1);
assert.equal(messages[0].kind, 'agent_init');
if (missing) {
    assert.equal(messages[0].state, 'error');
    assert.ok(messages[0].error.includes(missing));
    assert.deepEqual(reverted, Object.keys(hooks).reverse());
    return;
}
assert.equal(messages[0].state, 'ready');
assert.equal(hooks.SetCursorPos(20, 30), 1);
assert.equal(hooks[aliased ? 'SetCursorPos' : 'SetPhysicalCursorPos'](20, 30), 1);
assert.equal(hooks.ClipCursor({isNull() {return false;}}), 1);
assert.equal(calls.length, 0);
hooks.ClipCursor(nil);
assert.equal(calls.length, 1);
hooks.SetForegroundWindow(1); hooks.BringWindowToTop(1); hooks.SetActiveWindow(1);
hooks.SwitchToThisWindow(1, true);
assert.equal(calls.length, 1);
hooks.SetForegroundWindow(2);
assert.equal(calls.at(-1)[0], 'SetForegroundWindow');
assert.equal(calls.at(-1)[1], 2);
hooks.ShowWindow(1, 9);
assert.deepEqual(calls.at(-1), ['ShowWindow', 1, 7]);
hooks.ShowWindowAsync(2, 9);
assert.deepEqual(calls.at(-1), ['ShowWindowAsync', 2, 9]);
hooks.SetWindowPos(1, 0, 1, 2, 3, 4, 0x40);
assert.equal(calls.at(-1).at(-1) & 0x14, 0x14);
assert.equal(calls.at(-1).at(-1) & 0x40, 0);
rpc.exports.dispose();
assert.equal(reverted.length, names.length - Number(aliased));
assert.equal(new Set(reverted).size, reverted.length);
}
check(false);
check(true);
check(false, 'SetWindowPos');
"""
        result = subprocess.run([shutil.which('node'), '-e', harness], input=json.dumps(AGENT),
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_guard_attaches_without_mono_and_reuses_live_process_identity(self):
        guard = AdventureBackgroundGuard()
        process, session = Mock(pid=22), Mock()
        script = session.create_script.return_value
        script.exports_sync.ready.side_effect = AssertionError('unbounded RPC')
        script.load.side_effect = lambda: self.agent_status(script, 'ready')
        with patch('frida.attach', return_value=session) as attach, patch('psutil.Process', return_value=process):
            guard.protect(22)
            guard.protect(22)
        attach.assert_called_once_with(22)
        process.create_time.assert_called_once()
        guard.close()
        session.detach.assert_called_once()

    @staticmethod
    def agent_status(script, state):
        script.on.call_args.args[1]({'type': 'send', 'payload': {
            'kind': 'agent_init', 'state': state,
        }}, None)

    def test_stale_ready_marker_does_not_confirm_the_replacement_agent(self):
        guard = AdventureBackgroundGuard()
        first, replacement = Mock(), Mock()
        first_script = first.create_script.return_value
        first_script.load.side_effect = lambda: self.agent_status(first_script, 'ready')
        replacement.create_script.return_value.load.side_effect = lambda: self.agent_status(first_script, 'ready')
        with patch('frida.attach', side_effect=[first, replacement]), \
                patch('psutil.Process', side_effect=[Mock(pid=22), Mock(pid=23)]), \
                patch('macroflow.execution.adventure_background_guard.BATTLE_READY_SECONDS', .01):
            guard.protect(22)
            with self.assertRaisesRegex(TimeoutError, '就绪'):
                guard.protect(23)
        first.detach.assert_called_once()
        replacement.detach.assert_called_once()
        self.assertIsNone(guard.session)

    def test_pending_detach_prevents_new_hooks_until_the_exact_session_closes(self):
        guard = AdventureBackgroundGuard()
        old, replacement = Mock(), Mock()
        started, release = threading.Event(), threading.Event()

        def detach():
            started.set()
            if not release.wait(1):
                raise TimeoutError('native detach did not finish')

        old.detach.side_effect = detach
        for session in (old, replacement):
            script = session.create_script.return_value
            script.load.side_effect = lambda current=script: self.agent_status(current, 'ready')
        old_process = Mock(pid=22)
        with patch('frida.attach', side_effect=[old, replacement]) as attach, \
                patch('psutil.Process', side_effect=[old_process, Mock(pid=23)]):
            guard.protect(22)
            old.is_detached = True  # Frida can mark closing before teardown has finished.
            try:
                with patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', .02):
                    self.assertFalse(guard.close())
                    self.assertTrue(started.wait(1))
                    old_process.is_running.return_value = False
                    with self.assertRaisesRegex(RuntimeError, '分离尚未确认'):
                        guard.protect(23)
                attach.assert_called_once_with(22)
                old.detach.assert_called_once()
                self.assertIs(guard.session, old)
            finally:
                release.set()
            guard.protect(23)
        self.assertIs(guard.session, replacement)

    def test_failed_native_detach_keeps_ownership_until_original_process_exits(self):
        guard = AdventureBackgroundGuard()
        old_process = Mock(pid=22)
        old, replacement = Mock(), Mock()
        old.detach.side_effect = OSError('native detach failed')
        for session in (old, replacement):
            script = session.create_script.return_value
            script.load.side_effect = lambda current=script: self.agent_status(current, 'ready')
        with patch('frida.attach', side_effect=[old, replacement]) as attach, \
                patch('psutil.Process', side_effect=[old_process, Mock(pid=23)]):
            guard.protect(22)
            self.assertFalse(guard.close())
            with self.assertRaisesRegex(RuntimeError, '分离尚未确认'):
                guard.protect(23)
            attach.assert_called_once_with(22)
            old_process.is_running.return_value = False
            guard.protect(23)
        old.detach.assert_called_once()
        self.assertIs(guard.session, replacement)

    def test_loading_mono_does_not_unload_native_background_guard(self):
        from macroflow.execution.adventure_battle_exit import AdventureBattleExit

        observer = AdventureBattleExit()
        observer.background = Mock()
        session = Mock()
        script = session.create_script.return_value
        script.load.side_effect = lambda: self.agent_status(script, 'waiting')
        with patch.object(observer, 'find_battle', return_value=22), \
                patch('frida.attach', return_value=session), patch('psutil.Process', return_value=Mock(pid=22)):
            self.assertIsNone(observer.watch(1, threading.Event()))
        observer.background.close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
