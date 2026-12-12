import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from macroflow.execution.adventure_battle_exit import (
    AGENT, AdventureBattleExit, BattleProcessPending, failed_battle_launch, initialized_battle_launch,
)


def mock_battle_init(script, state='ready', **details):
    script.load.side_effect = lambda: script.on.call_args.args[1](
        {'type': 'send', 'payload': {'kind': 'agent_init', 'state': state, **details}}, None,
    )


class AdventureBattleExitTests(unittest.TestCase):
    def test_loading_disconnect_requires_the_latest_room_login_and_eof_before_game_start(self):
        from macroflow.execution.adventure_battle_exit import battle_loading_tcp_eof

        boot = '04:01:05,369 INFO FpsDisplay - Run From Command Unity.exe --la current-launch\n'
        login = '04:01:07,692 INFO ConnectToServerUtility - Now Send LoginData To Server,RoomId 7\n'
        init = '04:01:07,710 INFO OnGameinitDataHandler - Receive Data,Loading.....\n'
        load = ('04:01:07,841 INFO event.stage - StartStageEnum.LoadStart\n'
                '04:01:08,110 INFO event.stage - StartStageEnum.LoadMap\n')
        eof = '04:01:10,450 ERROR TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0\n'
        started = '04:01:13,523 INFO event.stage - StartStageEnum.GameStart\n'
        recovered = '04:01:14,100 INFO SSJJNetworking.Network.TcpSocket - Connect Tcp Success! LocalAddress :127.0.0.1\n'
        failed = login + init + load + eof + started
        with TemporaryDirectory() as folder:
            exe = Path(folder) / 'Unity.exe'
            process = Mock(pid=17)
            process.exe.return_value = str(exe)
            process.cmdline.return_value = [str(exe), '--la', 'current-launch']
            process.is_running.return_value = True
            log = exe.parent / 'log' / 'debug.log'
            log.parent.mkdir()
            with patch('psutil.process_iter', return_value=[process]):
                for label, lines, expected in (
                    ('eof during load with local game start afterward', failed, ('04:01:07,692', '04:01:10,450')),
                    ('eof after game start', login + init + load + started + eof, None),
                    ('eof before initialization', login + eof, None),
                    ('initialization without local loading', login + init + eof, None),
                    ('still loading', login + init + load, None),
                    ('different room', failed.replace('RoomId 7', 'RoomId 8'), None),
                    ('fresh login to same room', failed + login + init, None),
                    ('fresh login to another room', failed + login.replace('RoomId 7', 'RoomId 8'), None),
                    ('relink without fresh load after prior GameStart', failed + login + init + eof, None),
                    ('successful tcp reconnect', failed + recovered, None),
                    ('different native launch', failed + boot.replace('current-launch', 'different-launch'), None),
                ):
                    with self.subTest(label=label):
                        log.write_text(boot + lines, 'utf-8')
                        self.assertEqual(battle_loading_tcp_eof(process, '7'), expected)

    def test_loading_disconnect_without_room_still_requires_exact_current_launch(self):
        from macroflow.execution.adventure_battle_exit import battle_loading_tcp_eof

        boot = '04:01:05,369 INFO FpsDisplay - Run From Command Unity.exe --la current-launch\n'
        login = '04:01:07,692 INFO ConnectToServerUtility - Now Send LoginData To Server,RoomId 7\n'
        init = '04:01:07,710 INFO OnGameinitDataHandler - Receive Data,Loading.....\n'
        load = '04:01:07,841 INFO event.stage - StartStageEnum.LoadStart\n'
        eof = '04:01:10,450 ERROR TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0\n'
        with TemporaryDirectory() as folder:
            exe = Path(folder) / 'Unity.exe'
            process = Mock(pid=17)
            process.exe.return_value = str(exe)
            process.cmdline.return_value = [str(exe), '--la', 'current-launch']
            process.is_running.return_value = True
            log = exe.parent / 'log' / 'debug.log'
            log.parent.mkdir()
            with patch('psutil.process_iter', return_value=[process]) as processes:
                log.write_text(boot + login + load + eof, 'utf-8')
                self.assertIsNone(battle_loading_tcp_eof(process))
                log.write_text(boot + login + init + load + eof, 'utf-8')
                self.assertEqual(battle_loading_tcp_eof(process), ('04:01:07,692', '04:01:10,450'))
                log.write_text(boot + login + init + load + eof
                               + boot.replace('current-launch', 'another-launch'), 'utf-8')
                self.assertIsNone(battle_loading_tcp_eof(process))
                log.write_text(boot + login + init + load + eof, 'utf-8')
                other = Mock(pid=18)
                other.name.return_value = exe.name
                other.exe.return_value = str(exe)
                processes.return_value = [process, other]
                self.assertIsNone(battle_loading_tcp_eof(process))

    def test_loading_disconnect_closure_stops_when_evidence_or_ownership_changes(self):
        import psutil
        from macroflow.execution.adventure_battle_exit import close_disconnected_loading_battle

        proof = ('04:01:07,692', '04:01:10,450')
        connected = SimpleNamespace(status=psutil.CONN_ESTABLISHED,
                                    raddr=SimpleNamespace(ip='203.0.113.1', port=1803))
        for outcome, readings, sockets, owned in (
            ('new login', [proof, None], [[]], True),
            ('remote TCP resumes', [proof, proof], [[], [connected]], True),
            ('TCP table becomes unreadable', [proof, proof], [[], psutil.AccessDenied(17)], True),
            ('old battle replaced', [proof], [[]], False),
        ):
            with self.subTest(outcome=outcome):
                process = Mock(pid=17)
                process.exe.return_value = 'Unity.exe'
                process.cmdline.return_value = []  # No initial-login log after the new-login sample.
                process.net_connections.side_effect = sockets
                stopped, checkpoint = Mock(), Mock()
                with patch('macroflow.execution.adventure_battle_exit.battle_loading_tcp_eof', side_effect=readings):
                    self.assertIsNone(close_disconnected_loading_battle(
                        process, '7', stopped, still_owned=lambda: owned, check_stop=Mock(), checkpoint=checkpoint))
                stopped.wait.assert_called_once_with(.5)
                checkpoint.assert_called_once_with()
                process.kill.assert_not_called()
                process.wait.assert_not_called()

    def test_loading_disconnect_closure_checks_f12_before_terminating(self):
        from macroflow.execution.adventure_battle_exit import close_disconnected_loading_battle

        process = Mock(pid=17)
        process.net_connections.return_value = []
        stopped = Mock()
        stop_check = Mock(side_effect=[None, None, InterruptedError('F12')])
        with (patch('macroflow.execution.adventure_battle_exit.battle_loading_tcp_eof',
                    return_value=('04:01:07,692', '04:01:10,450')),
              self.assertRaisesRegex(InterruptedError, 'F12')):
            close_disconnected_loading_battle(
                process, '7', stopped, still_owned=lambda: True, check_stop=stop_check)
        self.assertEqual(stopped.wait.call_args_list, [call(.5), call(.5)])
        process.kill.assert_not_called()

    def test_initialized_launch_requires_the_current_process_and_room_login(self):
        with TemporaryDirectory() as folder:
            exe = Path(folder) / 'Unity.exe'
            process = Mock(pid=17)
            process.exe.return_value = str(exe)
            process.cmdline.return_value = [str(exe), '--la', 'current-launch']
            process.is_running.return_value = True
            log = exe.parent / 'log' / 'debug.log'
            log.parent.mkdir()
            boot = '04:01:05,369 INFO FpsDisplay - Run From Command Unity.exe --la current-launch\n'
            login = '04:01:07,692 INFO ConnectToServerUtility - Now Send LoginData To Server,RoomId 7\n'
            ready = '04:01:07,710 INFO OnGameinitDataHandler - Receive Data,Loading.....\n'
            with patch('psutil.process_iter', return_value=[process]) as processes:
                log.write_text(boot + login, 'utf-8')
                self.assertFalse(initialized_battle_launch(process, '7'))
                log.write_text(boot + login + ready, 'utf-8')
                self.assertTrue(initialized_battle_launch(process, '7'))
                self.assertFalse(initialized_battle_launch(process, '8'))
                log.write_text(boot + login + ready + login.replace('RoomId 7', 'RoomId 8'), 'utf-8')
                self.assertFalse(initialized_battle_launch(process, '7'))
                log.write_text(boot + login + ready + boot.replace('current-launch', 'other-launch'), 'utf-8')
                self.assertFalse(initialized_battle_launch(process, '7'))
                log.write_text(boot + login + ready, 'utf-8')
                other = Mock(pid=18)
                other.name.return_value = exe.name
                other.exe.return_value = str(exe)
                processes.return_value = [process, other]
                self.assertFalse(initialized_battle_launch(process, '7'))

    def test_initial_login_eof_is_bound_to_exact_process_and_room(self):
        with TemporaryDirectory() as folder:
            exe = Path(folder) / 'Unity.exe'
            process = Mock(pid=17)
            process.exe.return_value = str(exe)
            process.cmdline.return_value = [str(exe), '--la', 'current-launch']
            process.is_running.return_value = True
            log = exe.parent / 'log' / 'debug.log'
            log.parent.mkdir()
            boot = '04:01:05,369 INFO FpsDisplay - Run From Command Unity.exe --la current-launch\n'
            login = '04:01:07,692 INFO ConnectToServerUtility - Connect Tcp,Now Send LoginData To Server,RoomId 7\n'
            eof = '04:01:07,765 ERROR TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0\n'
            with patch('psutil.process_iter', return_value=[process]) as processes:
                log.write_text(boot + login + eof, 'utf-8')
                self.assertTrue(failed_battle_launch(process, '7'))
                self.assertFalse(failed_battle_launch(process, '8'))
                processes.return_value = [process, Mock(pid=18, name='other')]
                processes.return_value[1].name.return_value = exe.name
                processes.return_value[1].exe.return_value = str(exe)
                self.assertFalse(failed_battle_launch(process, '7'))
                processes.return_value = [process]
                log.write_text(boot.replace('current-launch', 'other-launch') + login + eof, 'utf-8')
                self.assertFalse(failed_battle_launch(process, '7'))
                log.write_text(boot + login + eof.replace('04:01:07', '04:01:17'), 'utf-8')
                self.assertFalse(failed_battle_launch(process, '7'))
                game_init = '04:01:07,710 INFO OnGameinitDataHandler - Receive Data,Loading.....\n'
                log.write_text(boot + login + game_init + eof, 'utf-8')
                self.assertFalse(failed_battle_launch(process, '7'))
                log.write_text(boot + login + game_init + login.replace('07,692', '07,730') + eof, 'utf-8')
                self.assertFalse(failed_battle_launch(process, '7'))

    def test_watch_times_out_without_the_agents_ready_marker(self):
        observer = AdventureBattleExit()
        session = Mock()
        script = session.create_script.return_value
        script.exports_sync.ready.return_value = True
        with patch.object(observer, 'find_battle', return_value=22), \
                patch('psutil.Process', return_value=Mock(pid=22)), \
                patch('frida.attach', return_value=session), \
                patch('macroflow.execution.adventure_battle_exit.BATTLE_READY_SECONDS', .01, create=True):
            self.assertIsNone(observer.watch(1, threading.Event()))
        session.detach.assert_called_once()
        script.exports_sync.ready.assert_not_called()
        self.assertIsNone(observer.script)

    def test_live_observer_is_not_replaced_until_native_detach_confirms(self):
        observer = AdventureBattleExit()
        old_session, old_process = Mock(), Mock(pid=20)
        observer.session, observer.process = old_session, old_process
        cleanup = Mock()
        cleanup.wait.side_effect = [False, True]
        with patch.object(observer, 'find_battle', return_value=22), \
                patch('psutil.Process', return_value=Mock(pid=22)), \
                patch('frida.attach') as attach, \
                patch('macroflow.execution.adventure_battle_exit.BattleSessionDetach',
                      return_value=cleanup) as detach:
            with self.assertRaisesRegex(BattleProcessPending, '尚未分离'):
                observer.watch(1, threading.Event())
            attach.assert_not_called()
            self.assertTrue(observer.close())
        detach.assert_called_once_with(old_session, old_process)
        self.assertEqual(cleanup.wait.call_args_list, [call(), call()])

    def test_stuck_return_terminates_only_the_same_battle_after_graceful_close(self):
        for outcome in ('same', 'replacement', 'reused_pid', 'stopped'):
            with self.subTest(outcome=outcome):
                observer = AdventureBattleExit()
                process = Mock(pid=22)
                observer.process = process
                desktop, stopped = object(), threading.Event()
                with patch.object(observer, 'find_battle', return_value=22) as find, \
                        patch('macroflow.execution.adventure_recovery.close_windows') as close:
                    observer.recover_stuck_return(17, stopped, 30, desktop)
                    close.assert_called_once_with({22}, desktop)
                    observer.recover_stuck_return(17, stopped, 32.9, desktop)
                    process.terminate.assert_not_called()
                    if outcome == 'replacement':
                        find.return_value = 23
                    if outcome == 'reused_pid':
                        process.is_running.return_value = False
                    if outcome == 'stopped':
                        stopped.set()
                        with self.assertRaises(InterruptedError):
                            observer.recover_stuck_return(17, stopped, 33, desktop)
                    else:
                        observer.recover_stuck_return(17, stopped, 33, desktop)
                        observer.recover_stuck_return(17, stopped, 40, desktop)
                    self.assertEqual(process.terminate.call_count, int(outcome == 'same'))

    def test_late_detached_observer_message_cannot_mark_the_next_battle_as_manual_exit(self):
        observer = AdventureBattleExit()
        old, new = Mock(), Mock()
        mock_battle_init(old.create_script.return_value)
        mock_battle_init(new.create_script.return_value)
        with patch.object(observer, 'find_battle', side_effect=[2, 3]), \
                patch('psutil.Process', side_effect=[Mock(pid=2), Mock(pid=3)]), \
                patch('frida.attach', side_effect=[old, new]):
            observer.watch(1, threading.Event())
            old_receiver = old.create_script.return_value.on.call_args.args[1]
            observer.close()
            observer.watch(1, threading.Event())
            old_receiver({'payload': {'kind': 'manual_return'}}, None)
            self.assertFalse(observer.manual_return_observed)
            new.create_script.return_value.on.call_args.args[1](
                {'payload': {'kind': 'manual_return'}}, None)
            self.assertTrue(observer.manual_return_observed)
    def test_vip_roster_shares_peer_freshness_and_rejects_invalid_values(self):
        observer = AdventureBattleExit()
        observer.process = Mock()
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=100):
            observer._message({'payload': {'kind': 'peer_levels', 'levels': [100, 80],
                                          'vips': [7, 0], 'age_ms': 0}}, None)
            self.assertEqual(observer.vip_roster(), [7, 0])
            observer._message({'payload': {'kind': 'peer_levels', 'levels': [100],
                                          'vips': [True], 'age_ms': 0}}, None)
            self.assertIsNone(observer.vip_roster())
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=104):
            self.assertIsNone(observer.vip_roster())

    def test_manual_return_observation_is_distinct_from_automatic_invocation(self):
        observer = AdventureBattleExit()
        observer._message({'payload': {'kind': 'return_invoked'}}, None)
        self.assertFalse(observer.manual_return_observed)
        observer._message({'payload': {'kind': 'manual_return'}}, None)
        self.assertTrue(observer.manual_return_observed)
        observer.close()
        self.assertFalse(observer.manual_return_observed)

    @unittest.skipUnless(shutil.which('node'), 'Node is needed for the isolated Mono simulation')
    def test_agent_reads_generic_roster_excludes_self_and_rejects_wrong_object_type(self):
        harness = r"""
const vm = require('node:vm'), assert = require('node:assert');
const source = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
function run(players, transient = '') {
    function p(fields = {}) {
        return Object.assign({isNull() {return false;}, equals(other) {return this === other;}}, fields);
    }
    const nil = p({isNull() {return true;}});
    const text = value => p({readUtf8String() {return value;}});
    const box = value => p({readS32() {return value;}, readU8() {return Number(value);}});
    const klass = (name, namespace) => p({name, namespace});
    const menu = klass('MenuModel', 'Assets.Sources.Ui.Model.Common');
    const condition = klass('UiIEventCondition', 'Assets.Sources.Modules.Ui.UiEventCondition');
    const handler = klass('AllKillInfoDataHandler', 'Assets.Sources.Systems.PacketHandle.Handlers');
    const event = klass('BaseEventData', 'UnityEngine.EventSystems');
    const packet = klass('AllKillInfoData', 'NetData');
    const playerClass = klass('OneKillInfoData', 'NetData');
    const badClass = klass('UnexpectedPrivateObject', 'Unexpected');
    const listClass = klass('List`1', 'System.Collections.Generic');
    const self = p({klass: menu}), list = p({klass: listClass});
    const methods = new Map(), hooks = {}, receivers = {}, messages = [], invoked = [];
    let now = 10000;
    const codes = {OnPlayback: 1, BackLobbyClick: 1, Handle: 1,
        Get_allKillInfo_All: 0x15, Get_allKillInfo_Team2: 0x15, Get_uiMyPlayer_PlayerId: 8, Get_OneKillInfoData_VipLevel: 8, get_Count: 8,
        get_Item: 0x13, get_IdSpecified: 2, get_Id: 8, get_LvSpecified: 2, get_Lv: 8,
        get_BeKillNumSpecified: 2, get_BeKillNum: 8};
    const api = {
        mono_get_root_domain: () => p(), mono_thread_attach: () => p(), mono_thread_detach() {},
        mono_assembly_foreach: callback => callback(p(), nil), mono_assembly_get_image: value => value,
        mono_image_get_name: () => text('Assembly-CSharp.dll'),
        mono_class_from_name: (_, namespace, name) => ({MenuModel: menu, UiIEventCondition: condition,
            AllKillInfoDataHandler: handler}[name.readUtf8String()] || nil),
        mono_class_get_method_from_name: (_, name, count) => {
            name = name.readUtf8String();
            if (!methods.has(name)) methods.set(name, p({name, count, code: codes[name]}));
            return methods.get(name);
        },
        mono_method_signature: value => value, mono_signature_get_param_count: value => value.count,
        mono_signature_get_return_type: value => value, mono_type_get_type: value => value.code,
        mono_signature_get_params: value => value.name === 'BackLobbyClick' ? event : packet,
        mono_class_from_mono_type: value => value,
        mono_class_get_name: value => text(value.name), mono_class_get_namespace: value => text(value.namespace),
        mono_object_get_class: value => value.klass, mono_object_unbox: value => value,
        mono_method_get_flags: value => value.name.startsWith('Get_') ? 0x10 : 0,
        mono_compile_method: value => value,
        mono_runtime_invoke: (method, target, args) => {
            invoked.push(method.name);
            switch (method.name) {
                case 'Get_allKillInfo_All': return list;
                case 'Get_allKillInfo_Team2': return list;
                case 'Get_uiMyPlayer_PlayerId': return box(7);
                case 'get_Count': return box(players.length);
                case 'get_Item': {
                    const data = players[args.readPointer().readS32()];
                    return p({...data, klass: data.bad ? badClass : playerClass});
                }
                case 'get_IdSpecified': return box(true);
                case 'get_Id': return box(target.id);
                case 'get_BeKillNumSpecified': return box(target.deaths !== undefined);
                case 'get_BeKillNum': return box(target.deaths);
                case 'get_LvSpecified': return box(target.level !== null);
                case 'get_Lv': return box(target.level);
                case 'Get_OneKillInfoData_VipLevel': return box(args.readPointer().vip ?? 0);
                case 'BackLobbyClick': return nil;
                default: throw new Error('Unexpected invocation');
            }
        }
    };
    const rpc = {}, context = {rpc, ptr: () => nil, Date: {now: () => now},
        Process: {arch: 'x64', pointerSize: 8, findModuleByName: () => ({getExportByName: name => name})},
        NativeFunction: function(name) {return api[name];}, NativeCallback: function(callback) {return callback;},
        Memory: {allocUtf8String: text, alloc: () => {
            let value = nil;
            return p({writePointer(v) {value = v;}, readPointer() {return value;},
                writeS32(v) {value = v;}, readS32() {return value;}, add() {return p({writePointer() {}});}});
        }},
        Interceptor: {attach(entry, callbacks) {hooks[entry.name] = callbacks; return {detach() {}};}},
        recv(type, handler) {receivers[type] = handler;}, send: message => messages.push(message)};
    vm.runInNewContext('let NULL = 0;\n' + source, context);
    assert.equal(messages[0].kind, 'agent_init');
    assert.equal(messages[0].state, 'ready');
    hooks.Handle.onLeave();
    hooks.OnPlayback.onEnter([self]);
    if (transient === 'automatic') {
        function pause(paused, revision) {
            const receive = receivers.set_paused;
            assert.equal(typeof receive, 'function');
            delete receivers.set_paused;
            receive({paused, revision});
        }
        const beforePause = messages.length;
        pause(true, 2);
        pause(false, 1);
        now += 1100;
        hooks.Handle.onLeave();
        hooks.OnPlayback.onEnter([self]);
        assert.equal(messages.length, beforePause, 'an older resume cannot restart sampling');
        pause(false, 3);
        hooks.Handle.onLeave();
        hooks.OnPlayback.onEnter([self]);
        assert.equal(messages.length, beforePause + 1, 'the current resume restarts sampling');
        pause(true, 4);
        assert.equal(invoked.includes('BackLobbyClick'), false);
        const beforeReturn = messages.length;
        receivers.return_to_lobby();
        hooks.OnPlayback.onEnter([self]);
        hooks.OnPlayback.onEnter([self]);
        assert.equal(messages.length, beforeReturn + 1);
        assert.equal(messages.at(-1).kind, 'return_invoked');
    } else if (transient === 'manual') {
        hooks.BackLobbyClick.onEnter([self]);
        assert.equal(messages.at(-1).kind, 'manual_return');
        messages.pop();
    } else if (transient) {
        const before = messages.at(-1);
        now += 100;
        if (transient === 'peer') players.push({id: 8, level: 60});
        else players[0].bad = true;
        hooks.Handle.onLeave();
        now += 100;
        if (transient === 'peer') players.pop();
        else delete players[0].bad;
        hooks.Handle.onLeave();
        now += 1000;
        hooks.OnPlayback.onEnter([self]);
        assert.deepEqual(messages.at(-1).levels, before.levels);
        assert.ok(messages.at(-1).activity > before.activity, 'transient room activity must survive sampling');
    }
    assert.equal(invoked.filter(name => name === 'BackLobbyClick').length, transient === 'automatic' ? 1 : 0);
    return JSON.parse(JSON.stringify(messages.at(-1)));
}
assert.deepEqual(run([{id: 7, level: 999}, {id: 8, level: 60}, {id: 9, level: 12}]).levels, [60, 12]);
assert.deepEqual(run([{id: 7, level: 999, vip: 18}, {id: 8, level: 60, vip: 7}, {id: 9, level: 12, vip: 0}]).vips, [7, 0]);
assert.deepEqual(run([{id: 7, level: 999}]).levels, []);
assert.deepEqual(run([{id: 8, level: 60, deaths: 6}, {id: 7, level: 999}]).leader, {id: 8, deaths: 6});
assert.deepEqual(run([{id: 7, level: 999}, {id: 8, level: null}]).levels, [null]);
const bad = run([{id: 7, level: 999}, {id: 8, level: 12, bad: true}]);
assert.equal(bad.levels, null);
assert.equal(bad.reason, '完整战绩玩家类型不匹配');
assert.equal(JSON.stringify(bad).includes('UnexpectedPrivateObject'), false);
run([{id: 7, level: 999}], 'peer');
run([{id: 7, level: 999}], 'unknown');
run([{id: 7, level: 999}], 'manual');
run([{id: 7, level: 999}], 'automatic');
"""
        result = subprocess.run([shutil.which('node'), '-e', harness], input=json.dumps(AGENT),
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node is needed to execute the Frida agent in an isolated VM')
    def test_agent_reports_original_initialization_failure_in_its_startup_message(self):
        harness = r"""
const vm = require('node:vm'), assert = require('node:assert');
const source = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const rpc = {}, messages = [];
vm.runInNewContext('let NULL = 0;\n' + source, {rpc, send: msg => messages.push(msg), Process: {arch: 'x64', findModuleByName() {
    throw new Error('original Mono module initialization failure');
}}});
assert.equal(messages.length, 1);
assert.equal(messages[0].kind, 'agent_init');
assert.equal(messages[0].state, 'error');
assert.match(messages[0].error, /original Mono module initialization failure/);
"""
        result = subprocess.run([shutil.which('node'), '-e', harness], input=json.dumps(AGENT),
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_uses_only_battle_client_from_the_selected_lobby_installation(self):
        own = SimpleNamespace(pid=2, info={'pid': 2, 'name': 'SSJJ_BattleClient_Unity.exe',
                                    'exe': 'E:/Game/battle/1_64/SSJJ_BattleClient_Unity.exe'})
        foreign = SimpleNamespace(pid=3, info={'pid': 3, 'name': 'SSJJ_BattleClient_Unity.exe',
                                        'exe': 'E:/Other/battle/1_64/SSJJ_BattleClient_Unity.exe'})
        own.name = lambda: own.info['name']
        own.exe = lambda: own.info['exe']
        foreign.name = lambda: foreign.info['name']
        foreign.exe = lambda: foreign.info['exe']
        lobby = Mock(pid=1)
        lobby.parent.return_value = None
        own.parents = lambda: [lobby]
        lobby.exe.return_value = 'E:/Game/Lobby/AirLobbyPreloader.exe'
        with patch('psutil.Process', return_value=lobby), patch('psutil.process_iter', return_value=[foreign, own]):
            self.assertEqual(AdventureBattleExit.find_battle(1), 2)

    def test_stopped_request_does_not_attach_to_any_process(self):
        stopped = threading.Event()
        stopped.set()
        exit = AdventureBattleExit()
        with patch.object(exit, 'find_battle') as find, self.assertRaises(InterruptedError):
            exit.request(1, stopped)
        find.assert_not_called()

    def test_no_battle_process_is_not_reported_as_a_successful_native_exit(self):
        exit = AdventureBattleExit()
        with patch.object(exit, 'find_battle', return_value=None):
            self.assertIsNone(exit.request(1, threading.Event()))

    def test_process_identity_is_checked_before_reporting_termination(self):
        exit = AdventureBattleExit()
        exit.process = Mock()
        exit.process.is_running.return_value = True
        self.assertFalse(exit.poll())
        exit.process.is_running.return_value = False
        self.assertTrue(exit.poll())

    def test_ended_process_can_be_confirmed_despite_an_old_observer_error(self):
        exit = AdventureBattleExit()
        exit.process = Mock()
        exit.process.is_running.return_value = False
        exit.error = 'old observer error'
        self.assertTrue(exit.poll())

    def test_live_process_still_propagates_observer_errors(self):
        exit = AdventureBattleExit()
        exit.process = Mock()
        exit.process.is_running.return_value = True
        exit.error = 'observer failed while battle was running'
        with self.assertRaisesRegex(RuntimeError, 'observer failed'):
            exit.poll()

    def test_watch_does_not_erase_ended_process_before_controller_can_confirm_it(self):
        exit = AdventureBattleExit()
        process = Mock()
        process.is_running.return_value = False
        exit.process = process
        with patch.object(exit, 'find_battle', return_value=None):
            self.assertIsNone(exit.watch(1, threading.Event()))
        self.assertIs(exit.process, process)
        self.assertTrue(exit.poll())

    def test_watch_propagates_original_script_initialization_error(self):
        exit = AdventureBattleExit()
        script = Mock()
        def load():
            script.on.call_args.args[1]({'type': 'error', 'description': '找不到战斗端 Assembly-CSharp'}, None)
        script.load.side_effect = load
        with patch.object(exit, 'find_battle', return_value=2), patch('psutil.Process'), patch('frida.attach') as attach:
            attach.return_value.create_script.return_value = script
            with self.assertRaisesRegex(RuntimeError, '找不到战斗端 Assembly-CSharp'):
                exit.watch(1, threading.Event())
        script.post.assert_not_called()
        script.exports_sync.ready.assert_not_called()

    def test_uninitialized_battle_retries_without_requesting_return(self):
        exit = AdventureBattleExit()
        script = Mock()
        mock_battle_init(script, 'waiting')
        with patch.object(exit, 'find_battle', return_value=2), patch('psutil.Process'), patch('frida.attach') as attach:
            session = attach.return_value
            session.create_script.return_value = script
            self.assertIsNone(exit.request(1, threading.Event()))
            session.detach.assert_called_once()
        script.post.assert_not_called()
        self.assertIsNone(exit.script)

    def test_request_reuses_read_only_watch_connection(self):
        exit = AdventureBattleExit()
        process = Mock(pid=2)
        process.is_running.return_value = True
        with patch.object(exit, 'find_battle', return_value=2), patch('psutil.Process', return_value=process), patch('frida.attach') as attach:
            mock_battle_init(attach.return_value.create_script.return_value)
            self.assertEqual(exit.watch(1, threading.Event()), 2)
            script = attach.return_value.create_script.return_value
            script.post.assert_not_called()
            self.assertFalse(exit.return_requested)
            self.assertEqual(exit.request(1, threading.Event()), 2)
            self.assertTrue(exit.return_requested)
            self.assertEqual(attach.call_count, 1)
            script.post.assert_called_once_with({'type': 'return_to_lobby'})
            script.exports_sync.request_return.assert_not_called()

    def test_ready_only_request_posts_without_watching_again(self):
        observer = AdventureBattleExit()
        process = Mock(pid=2)
        process.is_running.return_value = True
        stopped = threading.Event()
        with (patch.object(observer, 'find_battle', return_value=2), patch('frida.attach') as attach):
            mock_battle_init(attach.return_value.create_script.return_value)
            self.assertEqual(observer.watch(1, stopped, expected_process=process), 2)
            with patch.object(observer, 'watch') as watch:
                self.assertEqual(observer.request(1, stopped, expected_process=process, ready_only=True), 2)
            watch.assert_not_called()
            attach.assert_called_once_with(2)
        observer.script.post.assert_called_once_with({'type': 'return_to_lobby'})
        self.assertTrue(observer.return_requested)

    def test_ready_only_request_cannot_replace_a_stale_observer_or_process(self):
        for stale in ('detached', 'destroyed', 'generation', 'reused_pid', 'ownership', 'ended'):
            with self.subTest(stale=stale):
                observer = AdventureBattleExit()
                process = Mock(pid=2)
                process.is_running.return_value = True
                stopped = threading.Event()
                with (patch.object(observer, 'find_battle', return_value=2) as find, patch('frida.attach') as attach):
                    mock_battle_init(attach.return_value.create_script.return_value)
                    self.assertEqual(observer.watch(1, stopped, expected_process=process), 2)
                    expected = process
                    if stale == 'detached':
                        observer.session.is_detached = True
                    elif stale == 'destroyed':
                        observer.script.is_destroyed = True
                    elif stale == 'generation':
                        observer._generation += 1
                    elif stale == 'reused_pid':
                        expected = Mock(pid=2)
                    elif stale == 'ownership':
                        find.return_value = 3
                    else:
                        process.is_running.return_value = False
                    with patch.object(observer, 'watch') as watch:
                        self.assertIsNone(observer.request(1, stopped, expected_process=expected, ready_only=True))
                    watch.assert_not_called()
                    attach.assert_called_once_with(2)
                observer.script.post.assert_not_called()
                self.assertFalse(observer.return_requested)

    def test_owned_return_refuses_replacement_before_post(self):
        observer = AdventureBattleExit()
        expected = Mock(pid=17)
        expected.is_running.return_value = True
        observer.process = Mock(pid=17)  # Reused numeric PID with a different identity.
        observer.script = Mock()
        with patch.object(observer, 'watch', return_value=17):
            with self.assertRaisesRegex(BattleProcessPending, '已确认的房间进程不同'):
                observer.request(1, threading.Event(), expected_process=expected)
        observer.script.post.assert_not_called()

    def test_owned_return_does_not_protect_a_replacement(self):
        observer = AdventureBattleExit()
        expected = Mock(pid=17)
        with (patch.object(observer, 'find_battle', return_value=18),
              patch.object(observer.background, 'protect') as protect):
            with self.assertRaisesRegex(BattleProcessPending, '已确认的房间进程不同'):
                observer.protect(1, threading.Event(), expected_process=expected)
        protect.assert_not_called()

    def test_ended_battle_does_not_wait_for_frida_detach(self):
        observer = AdventureBattleExit()
        for guard in (observer, observer.background):
            guard.process = Mock()
            guard.process.is_running.return_value = False
            guard.session = Mock()
        observer_session = observer.session
        background_session = observer.background.session
        observer.close()
        observer_session.detach.assert_not_called()
        background_session.detach.assert_not_called()

    def test_roster_requires_fresh_valid_snapshot_and_clears_on_cancel(self):
        exit = AdventureBattleExit()
        self.assertIsNone(exit.roster())
        exit.process = Mock()
        exit.process.is_running.return_value = True
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=10):
            exit._message({'payload': {'kind': 'peer_levels', 'levels': [20, None, 60]}}, None)
            self.assertEqual(exit.roster(), [20, None, 60])
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=14):
            self.assertIsNone(exit.roster())
        exit._message({'payload': {'kind': 'peer_levels', 'levels': []}}, None)
        self.assertEqual(exit.roster(), [])
        exit.cancel()
        self.assertIsNone(exit.roster())

    def test_roster_age_includes_time_since_full_update(self):
        exit = AdventureBattleExit()
        exit.process = Mock()
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=10):
            exit._message({'payload': {'kind': 'peer_levels', 'levels': [10], 'age_ms': 2900}}, None)
            self.assertEqual(exit.roster(), [10])
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=10.2):
            self.assertIsNone(exit.roster())

    def test_startup_failure_preserves_agent_initialization_cause(self):
        exit = AdventureBattleExit()
        script = Mock()
        mock_battle_init(script, 'error', error='返回大厅参数类型不匹配')
        with patch.object(exit, 'find_battle', return_value=2), patch('psutil.Process'), patch('frida.attach') as attach:
            attach.return_value.create_script.return_value = script
            with self.assertRaisesRegex(RuntimeError, '返回大厅参数类型不匹配'):
                exit.watch(1, threading.Event())
        script.exports_sync.request_return.assert_not_called()

    def test_unknown_roster_preserves_non_private_diagnostic_reason(self):
        exit = AdventureBattleExit()
        exit.process = Mock()
        exit._message({'payload': {'kind': 'peer_levels', 'levels': None,
                                  'reason': '完整战绩尚未更新'}}, None)
        self.assertIsNone(exit.roster())
        self.assertEqual(exit.roster_reason, '完整战绩尚未更新')
        exit._message({'payload': {'kind': 'peer_levels', 'levels': [60], 'reason': ''}}, None)
        self.assertEqual(exit.roster(), [60])
        self.assertEqual(exit.roster_reason, '')

    def test_roster_activity_is_saved_and_reset_when_connection_closes(self):
        exit = AdventureBattleExit()
        self.assertEqual(exit.roster_activity, 0)
        exit._message({'payload': {'kind': 'peer_levels', 'levels': [], 'activity': 2}}, None)
        self.assertEqual(exit.roster_activity, 2)
        exit.close()
        self.assertEqual(exit.roster_activity, 0)

    def test_failed_return_post_releases_monitor_connection(self):
        exit = AdventureBattleExit()
        exit.script = Mock()
        exit.script.post.side_effect = RuntimeError('return unavailable')
        exit.session = session = Mock()
        with patch.object(exit, 'watch', return_value=2):
            with self.assertRaisesRegex(RuntimeError, 'return unavailable'):
                exit.request(1, threading.Event())
        session.detach.assert_called_once()
        self.assertIsNone(exit.script)

    def test_battle_ending_during_return_post_is_available_for_cleanup(self):
        observer = AdventureBattleExit()
        observer.process = Mock()
        observer.process.is_running.return_value = False
        observer.script = Mock()
        observer.script.post.side_effect = RuntimeError('agent exited')
        with patch.object(observer, 'watch', return_value=2):
            self.assertIsNone(observer.request(1, threading.Event()))
        self.assertTrue(observer.poll())

    def test_cancel_is_async_and_does_not_kill_or_invoke(self):
        exit = AdventureBattleExit()
        exit.script = Mock()
        exit.cancel()
        exit.script.post.assert_called_once_with({'type': 'cancel'})
        exit.script.exports_sync.assert_not_called()

    def test_pause_and_f12_resume_post_only_actual_state_changes(self):
        observer = AdventureBattleExit()
        script = observer.script = Mock()
        observer._pause_ready_generation = observer._generation

        observer.set_paused(False)  # F12 may clear an observer that is already unpaused.
        observer.set_paused(True)
        observer.set_paused(True)
        observer.set_paused(False)

        self.assertEqual([post.args[0] for post in script.post.call_args_list], [
            {'type': 'set_paused', 'paused': True, 'revision': 1},
            {'type': 'set_paused', 'paused': False, 'revision': 2},
        ])
        script.exports_sync.set_paused.assert_not_called()

    def test_observer_attaching_applies_latest_pause_once_ready(self):
        observer = AdventureBattleExit()
        script = observer.script = Mock()
        observer.set_paused(True)
        observer.set_paused(False)
        observer.set_paused(True)
        script.exports_sync.set_paused.assert_not_called()
        script.post.assert_not_called()

        observer._sync_initial_pause(script, observer._generation)

        script.post.assert_called_once_with({'type': 'set_paused', 'paused': True, 'revision': 1})


if __name__ == '__main__':
    unittest.main()
