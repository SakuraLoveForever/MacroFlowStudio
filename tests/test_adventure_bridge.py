import json
import shutil
import subprocess
import threading
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch
from types import SimpleNamespace

import psutil

from macroflow.execution import adventure_bridge
from macroflow.execution.adventure_bridge import (
    AGENT, AdventureBridge, GameRuntimeFailure, NativeReadReceiptTimeout, NativeSendUncertain,
    SendContextChanged, _BridgeInbox, _SendReceipt, attach_with_retry,
)
from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_protocol import WEEKLY_SELF_RANK_ID, encode_rpc
from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from macroflow.execution.ssjj_rift_plugin import RiftRoomPlugin
from tests.helpers.adventure_transport import mock_lobby_session, mock_packet_send


class AttachRetryTests(unittest.TestCase):
    """大厅刚起来时 Frida 会抛 TransportError：同一次挂接里要重试几次，不要等到下一轮。"""

    class FakeFrida:
        class TransportError(Exception):
            pass

        def __init__(self, failures):
            self.failures = failures
            self.calls = []

        def attach(self, pid):
            self.calls.append(pid)
            if len(self.calls) <= self.failures:
                raise AttachRetryTests.FakeFrida.TransportError("not ready")
            return "session"

    def test_transport_error_is_retried(self):
        frida = self.FakeFrida(failures=2)
        self.assertEqual(attach_with_retry(frida, 42, attempts=3, delay=0), "session")
        self.assertEqual(frida.calls, [42, 42, 42])

    def test_gives_up_after_the_last_attempt(self):
        frida = self.FakeFrida(failures=5)
        with self.assertRaises(AttachRetryTests.FakeFrida.TransportError):
            attach_with_retry(frida, 7, attempts=3, delay=0)
        self.assertEqual(len(frida.calls), 3)


def mock_agent_ready(script):
    script.load.side_effect = lambda: script.on.call_args.args[1](
        {'type': 'send', 'payload': {'kind': 'agent_ready'}}, None,
    )


class RiftIdentityRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.room = RoomSession(RoomPolicy({'chapters': [], 'difficulties': {}}))
        self.room.running = True
        self.bridge = AdventureBridge(self.room)
        self.bridge.session, self.bridge.script = object(), Mock()
        self.bridge.master_socket, self.bridge.rpg_socket = 'master', 'rpg'
        self.bridge.socket_tokens.update(master=3, rpg=4)
        self.bridge.rpg_authenticated = True
        self.stopped = threading.Event()
        self.wire = mock_packet_send(self.bridge)

    def observe(self, name, *values, socket='master'):
        self.bridge.observe(socket, 'in', {'functionName': name, 'parameters': values},
                            2000 if socket == 'master' else 2402)

    def profile(self, uid=17, scuffle_uid=17):
        self.observe('callbackGetClientRpgUserInfo', {
            'rpgBean': {'uid': uid, 'bonus': 200, 'lv': 5, 'challengeNumRecord': {}},
            'kingScuffleBean': {'uid': scuffle_uid, 'charId': 43},
        })

    def rank(self, *, rank=WEEKLY_SELF_RANK_ID, character=43, socket='master'):
        self.observe('callbackGetMyRankOverviewInfo', 1, rank, {
            'infoBean': {'operatorId': 9, 'loginId': 12, 'charId': character},
        }, socket=socket)

    def test_existing_team_uses_one_profile_bound_read_to_recover_global_character(self):
        self.profile()
        self.room.pending = ('createRpgTeam', 0)
        self.observe('callbackCreateRpgTeam', -2, None, socket='rpg')
        self.room.pending = ('changeRpgTeam', 0)
        self.observe('callbackChangeRpgTeam', 1, 16, 2, socket='rpg')
        self.assertEqual((self.room.phase, self.room.identity, self.room.report_shard), ('idle', 43, None))
        self.rank()  # No observation can complete a request before it is posted.
        self.assertIsNone(self.room.report_shard)
        self.assertTrue(self.bridge.recover_rift_identity(self.stopped))
        self.assertTrue(self.bridge.recover_rift_identity(self.stopped))
        self.wire.assert_called_once_with('master', list(encode_rpc('getReducedRankOverviewInfo',
                                                                    [WEEKLY_SELF_RANK_ID])), 3)
        self.rank(socket='rpg')
        self.rank(rank=WEEKLY_SELF_RANK_ID + 1)
        self.rank(character='43')
        self.assertIsNone(self.room.report_shard)
        self.rank()
        self.assertEqual(self.room.report_shard, (12, 9))

    def test_rank_reply_requires_same_uid_and_local_character(self):
        self.profile(scuffle_uid=18)
        self.assertFalse(self.bridge.recover_rift_identity(self.stopped))
        self.wire.assert_not_called()
        self.profile()
        self.assertTrue(self.bridge.recover_rift_identity(self.stopped))
        self.rank(character=44)
        self.profile(uid=18, scuffle_uid=18)
        self.rank()
        self.assertIsNone(self.room.report_shard)
        self.wire.assert_called_once()

    def test_same_socket_relogin_and_replaced_socket_cannot_reuse_stale_profile_or_rank(self):
        self.profile()
        self.assertTrue(self.bridge.recover_rift_identity(self.stopped))
        self.observe('callBackLoginSuccess', {'characterId': 43})
        self.profile()
        self.rank()
        self.assertFalse(self.bridge.recover_rift_identity(self.stopped))
        self.bridge.socket_tokens['master'] = 9
        self.rank()
        self.assertFalse(self.bridge.recover_rift_identity(self.stopped))
        self.assertIsNone(self.room.report_shard)
        self.profile()
        self.assertTrue(self.bridge.recover_rift_identity(self.stopped))
        self.rank()
        self.assertEqual(self.room.report_shard, (12, 9))

    def test_expired_rank_reply_does_not_bind_or_retry_on_the_same_socket(self):
        self.profile()
        with patch('macroflow.execution.adventure_bridge.time.monotonic', return_value=100):
            self.assertTrue(self.bridge.recover_rift_identity(self.stopped))
        with patch('macroflow.execution.adventure_bridge.time.monotonic', return_value=200):
            self.rank()
            self.assertFalse(self.bridge.recover_rift_identity(self.stopped))
        self.assertIsNone(self.room.report_shard)
        self.wire.assert_called_once()


class AdventureBridgeTests(unittest.TestCase):
    def test_post_scope_covers_the_native_post_and_releases_before_the_receipt(self):
        bridge = AdventureBridge(self.receiver)
        script = bridge.script = Mock()
        bridge.master_socket = 'master'
        bridge.socket_tokens['master'] = 3
        active, released = threading.Event(), threading.Event()
        request_ids = []

        @contextmanager
        def scope():
            active.set()
            try:
                yield
            finally:
                active.clear()
                released.set()

        def post(message):
            self.assertTrue(active.is_set())
            request_ids.append(message['request_id'])

        def settle():
            if released.wait(.5) and request_ids:
                bridge._on_script_message({'type': 'send', 'payload': {
                    'kind': 'send_result', 'request_id': request_ids[0], 'outcome': 'sent',
                }}, None, source_script=script)

        script.post.side_effect = post
        waiter = threading.Thread(target=settle)
        waiter.start()
        try:
            with patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', .5):
                bridge.send('master', 'getClientRpgUserInfo', [], threading.Event(),
                            before_post=active.is_set, post_scope=scope())
        finally:
            waiter.join(.5)
        script.post.assert_called_once()
        self.assertTrue(released.is_set())

    def test_missing_native_receipt_times_out_and_fences_the_bridge(self):
        bridge = AdventureBridge(self.receiver)
        bridge.script = Mock()
        bridge.rpg_socket = 'rpg'
        bridge.socket_tokens['rpg'] = 3
        bridge.script.exports_sync.send_packet.side_effect = AssertionError('unbounded export')
        with patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', .01, create=True):
            with self.assertRaisesRegex(NativeSendUncertain, '请求结果未知') as failure:
                bridge.send('rpg', 'joinRpgRoom', ['1234567890123', ''], threading.Event())
        self.assertIs(type(failure.exception), NativeSendUncertain)
        bridge.script.post.assert_called_once()
        self.receiver.stop.assert_called_once()
        request_id = bridge.script.post.call_args.args[0]['request_id']
        bridge._on_script_message({'type': 'send', 'payload': {
            'kind': 'send_result', 'request_id': request_id, 'outcome': 'sent',
        }}, None, source_script=bridge.script)
        with self.assertRaises(SendContextChanged):
            bridge.send('rpg', 'getRpgRoomList', [], threading.Event())
        bridge.script.post.assert_called_once()

    def test_adventure_query_recovers_missing_receipt_without_resending_the_packet(self):
        bridge = AdventureBridge(self.receiver)
        script = bridge.script = Mock()
        bridge.master_socket = 'master'
        bridge.socket_tokens['master'] = 3
        requests = []

        def post(message):
            requests.append(message)
            if len(requests) == 2:
                for index, outcome in ((message['request_id'] + 1, 'unknown'), (message['request_id'], 'sent')):
                    bridge._on_script_message({'type': 'send', 'payload': {
                        'kind': 'send_result', 'request_id': index, 'outcome': outcome,
                    }}, None, source_script=script)

        script.post.side_effect = post
        with patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', .01):
            bridge.send('master', 'getClientRpgUserInfo', [], threading.Event())
        packet, lookup = requests
        self.assertEqual((packet['type'], packet['socket_token']), ('send_packet', 3))
        self.assertEqual(lookup, {'type': 'send_receipt', 'request_id': packet['request_id']})
        self.receiver.stop.assert_not_called()

    def test_adventure_query_with_two_missing_receipts_stops_with_rpc_detail(self):
        bridge = AdventureBridge(self.receiver)
        bridge.script = Mock()
        bridge.master_socket = 'master'
        bridge.socket_tokens['master'] = 3
        self.receiver.stop.side_effect = lambda: self.assertIn('getTeamInfo：未收到原生发送回执', bridge.error)
        with (patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', .01),
              patch('macroflow.execution.adventure_bridge.READ_RECEIPT_GRACE_SECONDS', .01, create=True)):
            with self.assertRaisesRegex(NativeReadReceiptTimeout, 'getTeamInfo.*未收到原生发送回执'):
                bridge.send('master', 'getTeamInfo', [], threading.Event())
        self.assertEqual(bridge.script.post.call_count, 2)
        self.assertEqual([call.args[0]['type'] for call in bridge.script.post.call_args_list],
                         ['send_packet', 'send_receipt'])
        self.receiver.stop.assert_called_once()
        with self.assertRaises(SendContextChanged):
            bridge.send('master', 'getClientRpgUserInfo', [], threading.Event())
        self.assertEqual(bridge.script.post.call_count, 2)

    def test_workflow_read_waits_for_the_original_receipt_or_stop(self):
        cases = (
            ('adventure', 'late'), ('adventure', 'missing'), ('adventure', 'stopped'),
            ('rift', 'late'), ('rift', 'missing'),
        )
        for mode, outcome in cases:
            with self.subTest(mode=mode, outcome=outcome):
                if mode == 'adventure':
                    plugin = AdventureRoomPlugin(SimpleNamespace())
                    plugin.thread = Mock(**{'is_alive.return_value': True})
                    plugin.start([1], room_only=True)
                    plugin.thread = None
                    plugin._activate(plugin.restart_requested, fresh=False)
                else:
                    plugin = RiftRoomPlugin(SimpleNamespace(), workflow_owned=True)
                    if outcome == 'missing':
                        plugin._activate(plugin.session, fresh=False)
                self.addCleanup(plugin.close)
                bridge = plugin.bridge
                script = bridge.script = Mock()
                bridge.master_socket = 'master'
                bridge.socket_tokens['master'] = 3
                receipt = _SendReceipt(script, 1)
                elapsed = 0.0
                lookup_at = None

                def post(message):
                    nonlocal lookup_at
                    if message['type'] == 'send_receipt':
                        lookup_at = elapsed

                def wait(seconds):
                    nonlocal elapsed
                    elapsed += seconds
                    if outcome == 'late' and lookup_at is not None and elapsed >= lookup_at + 12:
                        bridge._on_script_message({'type': 'send', 'payload': {
                            'kind': 'send_result', 'request_id': 1, 'outcome': 'sent',
                        }}, None, source_script=script)
                    if outcome == 'stopped' and lookup_at is not None and elapsed >= lookup_at + .1:
                        plugin.stop_event.set()
                    return receipt.ready.is_set()

                script.post.side_effect = post
                with (patch('macroflow.execution.adventure_bridge._SendReceipt', return_value=receipt),
                      patch('macroflow.execution.adventure_bridge.time.monotonic', side_effect=lambda: elapsed),
                      patch.object(receipt.ready, 'wait', side_effect=wait)):
                    if outcome == 'late':
                        bridge.send('master', 'getClientRpgUserInfo', [], plugin.activity_stop)
                        self.assertEqual(bridge.error, '')
                    else:
                        with self.assertRaisesRegex(NativeSendUncertain, 'getClientRpgUserInfo.*未收到原生发送回执'):
                            bridge.send('master', 'getClientRpgUserInfo', [], plugin.activity_stop)
                        if outcome == 'missing':
                            self.assertGreaterEqual(elapsed, lookup_at + 20)
                        else:
                            self.assertLess(elapsed, lookup_at + 1)

                packet, lookup = [call.args[0] for call in script.post.call_args_list]
                self.assertEqual(packet['type'], 'send_packet')
                self.assertEqual(lookup, {'type': 'send_receipt', 'request_id': packet['request_id']})

    def test_adventure_query_does_not_request_receipt_after_stop_or_socket_replacement(self):
        for change in ('stop', 'socket'):
            with self.subTest(change=change):
                bridge = AdventureBridge(Mock())
                bridge.script = Mock()
                bridge.rpg_socket = 'rpg'
                bridge.socket_tokens['rpg'] = 3
                stopped = threading.Event()

                def post(_message):
                    if change == 'stop':
                        stopped.set()
                    else:
                        bridge.socket_tokens['rpg'] = 4

                bridge.script.post.side_effect = post
                with patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', .01):
                    with self.assertRaisesRegex(RuntimeError, 'getRpgRoomList.*未收到原生发送回执'):
                        bridge.send('rpg', 'getRpgRoomList', [], stopped)
                bridge.script.post.assert_called_once()
                bridge.receiver.stop.assert_called_once()

    def test_adventure_query_does_not_retry_an_explicit_unknown_native_result(self):
        bridge = AdventureBridge(self.receiver)
        bridge.script = Mock()
        bridge.rpg_socket = 'rpg'
        bridge.socket_tokens['rpg'] = 3
        mock_packet_send(bridge, lambda _socket, packet, _token: len(packet) - 1)
        with self.assertRaisesRegex(RuntimeError, 'getRpgRoomList.*部分报文'):
            bridge.send('rpg', 'getRpgRoomList', [], threading.Event())
        bridge.script.post.assert_called_once()
        self.receiver.stop.assert_called_once()

    def test_failed_native_detach_stays_pending_until_original_pid_is_reused(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        script = session.create_script.return_value
        mock_agent_ready(script)
        session.detach.side_effect = [RuntimeError('native detach pending'), None]
        original = Mock()
        original.name.return_value = 'AirLobbyPreloader.exe'
        original.create_time.return_value = 100.0
        with patch('frida.attach', return_value=session), patch('psutil.Process', return_value=original) as lookup:
            bridge.connect(123)
            with self.assertRaisesRegex(RuntimeError, 'native detach pending'):
                bridge.close()
            with self.assertRaisesRegex(RuntimeError, '旧大厅会话分离尚未确认'):
                bridge.close()
            lookup.side_effect = psutil.AccessDenied(123)
            with self.assertRaisesRegex(RuntimeError, '旧大厅会话分离尚未确认'):
                bridge.close()
            lookup.side_effect = None
            replacement = Mock()
            replacement.create_time.return_value = 101.0
            lookup.return_value = replacement
            bridge.close()
            bridge.close()
        self.assertTrue(bridge.closed)
        session.detach.assert_called_once_with()
        script.exports_sync.dispose.assert_not_called()
        script.unload.assert_not_called()

    def test_slow_native_detach_keeps_one_retiring_session_without_blocking_close(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        mock_agent_ready(session.create_script.return_value)
        released = threading.Event()
        session.detach.side_effect = lambda: released.wait(.5)
        with patch('frida.attach', return_value=session), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            process.return_value.create_time.return_value = 100.0
            bridge.connect(123)
            try:
                with patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', .03):
                    with self.assertRaisesRegex(RuntimeError, '旧大厅会话分离尚未确认'):
                        bridge.close()
                    process.return_value.create_time.return_value = 101.0
                    with self.assertRaisesRegex(RuntimeError, '旧大厅会话分离尚未确认'):
                        bridge.close()
                    self.assertIs(bridge._retiring_session, session)
                    session.detach.assert_called_once_with()
            finally:
                released.set()
            bridge.close()

        self.assertIsNone(bridge._retiring_session)
        session.detach.assert_called_once_with()

    def test_exited_lobby_cancels_one_pending_detach_and_waits_for_its_return(self):
        from frida import OperationCancelledError

        bridge = AdventureBridge(self.receiver)
        session = Mock()
        mock_agent_ready(session.create_script.return_value)
        dispatched, release_legacy_call = threading.Event(), threading.Event()
        session._impl.detach.side_effect = lambda *_args: dispatched.set()
        session.detach.side_effect = lambda: release_legacy_call.wait(2)
        with patch('frida.attach', return_value=session), patch('psutil.Process') as lookup, \
                patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', .04):
            lookup.return_value.name.return_value = 'AirLobbyPreloader.exe'
            lookup.return_value.create_time.return_value = 100.0
            bridge.connect(123)
            try:
                with self.assertRaisesRegex(RuntimeError, '正在等待原生调用完成'):
                    bridge.close()
                self.assertTrue(dispatched.wait(1))
                complete, token = session._impl.detach.call_args.args
                self.assertFalse(token.is_cancelled())
                lookup.side_effect = psutil.AccessDenied(123)
                with self.assertRaisesRegex(RuntimeError, '正在等待原生调用完成'):
                    bridge.close()
                self.assertFalse(token.is_cancelled())
                lookup.side_effect = None
                lookup.return_value.create_time.return_value = 101.0
                with self.assertRaisesRegex(RuntimeError, '正在等待原生调用完成'):
                    bridge.close()
                self.assertTrue(token.is_cancelled())
                self.assertTrue(bridge.native_operation_pending)
                self.assertIs(bridge._retiring_session, session)
            finally:
                release_legacy_call.set()
                if session._impl.detach.call_args is not None:
                    session._impl.detach.call_args.args[0](None, OperationCancelledError('operation was cancelled'))
            bridge.close()
        self.assertFalse(bridge.native_operation_pending)
        self.assertIsNone(bridge._retiring_session)
        session._impl.detach.assert_called_once_with(complete, token)
        session.detach.assert_not_called()

    def test_already_exited_lobby_still_requires_the_native_detach_callback(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        mock_agent_ready(session.create_script.return_value)
        dispatched = threading.Event()
        session._impl.detach.side_effect = lambda *_args: dispatched.set()
        with patch('frida.attach', return_value=session), patch('psutil.Process') as lookup, \
                patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', .04):
            lookup.return_value.name.return_value = 'AirLobbyPreloader.exe'
            lookup.return_value.create_time.return_value = 100.0
            bridge.connect(123)
            lookup.side_effect = psutil.NoSuchProcess(123)
            with self.assertRaisesRegex(RuntimeError, '正在等待原生调用完成'):
                bridge.close()
            self.assertTrue(dispatched.wait(1))
            complete, token = session._impl.detach.call_args.args
            try:
                self.assertTrue(token.is_cancelled())
                self.assertTrue(bridge.native_operation_pending)
            finally:
                complete(None, None)
            bridge.close()
        self.assertFalse(bridge.native_operation_pending)
        self.assertIsNone(bridge._retiring_session)
        session._impl.detach.assert_called_once_with(complete, token)
        session.detach.assert_not_called()

    def test_failed_startup_detach_releases_only_after_original_process_exits(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        session.create_script.return_value.load.side_effect = RuntimeError('native startup failed')
        session.detach.side_effect = [RuntimeError('native detach pending'), None]
        original = Mock()
        original.name.return_value = 'AirLobbyPreloader.exe'
        original.create_time.return_value = 100.0
        with patch('frida.attach', return_value=session) as attach, \
                patch('psutil.Process', return_value=original) as lookup:
            with self.assertRaisesRegex(RuntimeError, 'native startup failed；旧大厅会话分离尚未确认'):
                bridge.connect(123)
            with self.assertRaisesRegex(RuntimeError, '旧大厅会话尚未退出'):
                bridge.connect(123)
            with self.assertRaisesRegex(RuntimeError, '旧大厅会话分离尚未确认'):
                bridge.close()
            lookup.side_effect = psutil.NoSuchProcess(123)
            bridge.close()
        attach.assert_called_once_with(123)
        session.detach.assert_called_once_with()

    def test_unknown_original_process_identity_cannot_confirm_failed_detach(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        mock_agent_ready(session.create_script.return_value)
        session.detach.side_effect = [RuntimeError('native detach pending'), None]
        original = Mock()
        original.name.return_value = 'AirLobbyPreloader.exe'
        original.create_time.side_effect = psutil.AccessDenied(123)
        with patch('frida.attach', return_value=session), patch('psutil.Process', return_value=original) as lookup:
            bridge.connect(123)
            with self.assertRaisesRegex(RuntimeError, 'native detach pending'):
                bridge.close()
            lookup.side_effect = psutil.NoSuchProcess(123)
            with self.assertRaisesRegex(RuntimeError, '旧大厅会话分离尚未确认'):
                bridge.close()
        session.detach.assert_called_once_with()

    def test_pid_reused_during_attach_does_not_certify_failed_detach(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        mock_agent_ready(session.create_script.return_value)
        session.detach.side_effect = RuntimeError('native detach pending')
        original = Mock()
        original.name.return_value = 'AirLobbyPreloader.exe'
        original.create_time.return_value = 100.0
        replacement = Mock()
        replacement.create_time.return_value = 101.0
        with patch('frida.attach', return_value=session), \
                patch('psutil.Process', side_effect=[original, replacement, replacement]):
            with self.assertRaisesRegex(RuntimeError, '大厅进程已变化；旧大厅会话分离尚未确认'):
                bridge.connect(123)
            with self.assertRaisesRegex(RuntimeError, '旧大厅会话分离尚未确认'):
                bridge.close()
        session.create_script.assert_not_called()
        session.detach.assert_called_once_with()

    def test_reconnect_refuses_to_attach_reused_original_lobby_pid(self):
        bridge = AdventureBridge(self.receiver)
        replacement = Mock()
        replacement.name.return_value = 'AirLobbyPreloader.exe'
        replacement.create_time.return_value = 101.0
        with patch('frida.attach') as attach, patch('psutil.Process', return_value=replacement):
            with self.assertRaisesRegex(GameRuntimeFailure, '原游戏大厅进程已变化'):
                bridge.connect(123, expected_identity=(123, 100.0))
        attach.assert_not_called()

    def test_sync_send_passes_the_selected_socket_token_and_handles_definite_rejection(self):
        bridge = AdventureBridge(self.receiver)
        bridge.script = Mock()
        bridge.rpg_socket = 'rpg'
        bridge.socket_tokens['rpg'] = 3
        writes = []

        def native_send(socket, packet, token=None):
            if token == 3:
                return 0  # The agent saw that the numeric handle now has a different token.
            writes.append(socket)
            return len(packet)

        mock_packet_send(bridge, native_send)
        with self.assertRaises(SendContextChanged):
            bridge.send('rpg', 'joinRpgRoom', ['1234567890123', ''], threading.Event())
        self.assertEqual(writes, [])
        self.receiver.stop.assert_not_called()

    def test_send_accepts_only_the_receipt_from_the_exact_request_and_script(self):
        bridge = AdventureBridge(self.receiver)
        script = bridge.script = Mock()
        bridge.rpg_socket = 'rpg'
        bridge.socket_tokens['rpg'] = 3

        def post(message):
            request_id = message['request_id']
            for source, index, outcome in ((script, request_id + 1, 'unknown'),
                                           (Mock(), request_id, 'unknown'),
                                           (script, request_id, 'sent')):
                bridge._on_script_message({'type': 'send', 'payload': {
                    'kind': 'send_result', 'request_id': index, 'outcome': outcome,
                }}, None, source_script=source)

        script.post.side_effect = post
        bridge.send('rpg', 'getRpgRoomList', [], threading.Event())
        script.post.assert_called_once()
        self.receiver.stop.assert_not_called()

    def test_native_message_callback_returns_before_slow_packet_decode(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        script = session.create_script.return_value
        mock_agent_ready(script)
        decoding = threading.Event()
        release = threading.Event()
        native_callback_returned = threading.Event()
        ack_processed = threading.Event()
        seen = []

        def feed(data):
            seen.append(data)
            if data == b'room-list':
                decoding.set()
                release.wait(5)
            else:
                ack_processed.set()
            return []

        bridge.streams[('rpg', 'in')] = Mock(feed=feed)
        payload = {'type': 'send', 'payload': {
            'kind': 'bytes', 'socket': 'rpg', 'direction': 'in', 'port': 2000,
        }}
        with patch('frida.attach', return_value=session), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            bridge.connect(123)
        callback = script.on.call_args.args[1]

        def dispatch():
            callback(payload, b'room-list')
            callback(payload, b'ack')
            native_callback_returned.set()

        dispatcher = threading.Thread(target=dispatch, daemon=True)
        dispatcher.start()
        try:
            self.assertTrue(decoding.wait(2))
            self.assertTrue(native_callback_returned.wait(1), '原生回调仍在等待报文解码')
            self.assertFalse(ack_processed.is_set())
            release.set()
            self.assertTrue(ack_processed.wait(2))
            self.assertEqual(seen, [b'room-list', b'ack'])
        finally:
            release.set()
            dispatcher.join(2)
            bridge.close()

    def test_room_update_burst_keeps_all_packets_in_arrival_order(self):
        decoding = threading.Event()
        release = threading.Event()
        completed = threading.Event()
        delivered = []
        fail = Mock()

        def deliver(_message, data):
            if data == b'room-list':
                decoding.set()
                release.wait(5)
            delivered.append(data)
            if data == b'account-refresh':
                completed.set()

        inbox = _BridgeInbox(deliver, fail)
        packets = [b'room-list', *(i.to_bytes(4, 'big') for i in range(1100)), b'account-refresh']
        try:
            inbox.submit({}, packets[0])
            self.assertTrue(decoding.wait(2))
            for packet in packets[1:]:
                inbox.submit({}, packet)
            self.assertFalse(inbox.failed.is_set(), 'small room pushes exhausted the inbox')
            release.set()
            self.assertTrue(completed.wait(2))
            self.assertEqual(delivered, packets)
            fail.assert_not_called()
        finally:
            release.set()
            inbox.close()

    def test_decoder_overload_invalidates_the_session_instead_of_sending(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        script = session.create_script.return_value
        mock_agent_ready(script)
        invalidated = threading.Event()
        self.receiver.invalidate.side_effect = lambda _reason: invalidated.set()
        with patch('frida.attach', return_value=session), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            bridge.connect(123)
        try:
            bridge.rpg_socket = 'rpg'
            payload = {'type': 'send', 'payload': {
                'kind': 'bytes', 'socket': 'rpg', 'direction': 'in', 'port': 2000,
            }}
            with patch.object(_BridgeInbox, 'MAX_BYTES', _BridgeInbox.MESSAGE_OVERHEAD + 1):
                script.on.call_args.args[1](payload, b'oversize')
            with self.assertRaises(SendContextChanged):
                bridge.send('rpg', 'getRpgRoomList', [], threading.Event())
            self.assertTrue(invalidated.wait(2))
            self.assertTrue(bridge.connection_lost)
            self.assertIn('后台通信解码积压过大（1 条消息', bridge.error)
            self.receiver.stop.assert_called_once()
            script.post.assert_not_called()
        finally:
            bridge.close()

    def test_close_does_not_wait_for_packet_decode_or_accept_its_result(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        script = session.create_script.return_value
        mock_agent_ready(script)
        decoding = threading.Event()
        release = threading.Event()
        closed = threading.Event()
        delivered = threading.Event()
        receive_message = bridge._message

        def record_delivery(*args, **kwargs):
            try:
                receive_message(*args, **kwargs)
            finally:
                delivered.set()

        def feed(_data):
            decoding.set()
            release.wait(5)
            return [{'functionName': 'callbackAddRpgRoom', 'parameters': []}]

        bridge.streams[('rpg', 'in')] = Mock(feed=feed)
        bridge._message = record_delivery
        with patch('frida.attach', return_value=session), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            bridge.connect(123)
        script.on.call_args.args[1]({'type': 'send', 'payload': {
            'kind': 'bytes', 'socket': 'rpg', 'direction': 'in', 'port': 2000,
        }}, b'packet')

        def close():
            bridge.close()
            closed.set()

        closer = threading.Thread(target=close, daemon=True)
        try:
            self.assertTrue(decoding.wait(2))
            closer.start()
            self.assertTrue(closed.wait(1), '关闭连接仍在等待报文解码')
        finally:
            release.set()
            if closer.ident is not None:
                closer.join(2)
        self.assertTrue(delivered.wait(2))
        self.receiver.receive.assert_not_called()

    def test_leave_team_does_not_wait_for_the_transport_rpc_reply(self):
        from macroflow.execution.adventure_protocol import FrameStream, encode_rpc

        receiver = Mock()
        bridge = AdventureBridge(receiver)
        bridge.script = Mock()
        bridge.rpg_socket = 'rpg'
        bridge._message({'payload': {'kind': 'bytes', 'socket': 'rpg', 'direction': 'out',
                                    'port': 2000, 'socket_token': 7}}, encode_rpc('getRpgRoomList', []))
        bridge.script.exports_sync.send_packet.side_effect = AssertionError('synchronous RPC')
        with patch('time.time', return_value=10):
            bridge.send('rpg', 'leaveRpgTeam', [], threading.Event())

        message, = bridge.script.post.call_args.args
        self.assertEqual((message['type'], message['socket']), ('send_packet', 'rpg'))
        self.assertIsNone(message['request_id'])
        self.assertEqual(message['socket_token'], 7)
        self.assertGreater(message['expires_at'], 10_000)
        self.assertEqual(FrameStream().feed(bytes(message['bytes']))[0]['functionName'], 'leaveRpgTeam')
        receiver.receive.assert_not_called()
        ack = {'functionName': 'callbackLeaveRpgTeam', 'parameters': []}
        bridge.observe('rpg', 'in', ack, 2000)
        receiver.receive.assert_called_once_with(ack)

    def test_leave_without_known_socket_identity_is_not_posted(self):
        bridge = AdventureBridge(Mock())
        bridge.script = Mock()
        bridge.rpg_socket = 'rpg'
        with self.assertRaises(SendContextChanged):
            bridge.send('rpg', 'leaveRpgTeam', [], threading.Event())
        bridge.script.post.assert_not_called()
        bridge.script.exports_sync.send_packet.assert_not_called()

    @unittest.skipUnless(shutil.which('node'), 'Node is needed to exercise the bridge agent')
    def test_native_send_agent_preserves_socket_incarnations_and_reports_outcomes(self):
        harness = r"""
const assert = require('node:assert'), vm = require('node:vm');
const agent = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const writes = [], messages = [], closed = [], hooks = new Map();
const handlers = new Map();
let family = 2, port = 53, sendMode = 'full';
const context = {
    rpc: {}, Date: {now: () => 1000}, ptr: value => value,
    send(message) {
        if (message.kind === 'agent_ready') {
            assert.equal(hooks.size, 3);
            assert.equal(typeof handlers.get('send_packet'), 'function');
        }
        messages.push(message);
    },
    Process: {getModuleByName: () => ({getExportByName: name => name})},
    Memory: {alloc: () => ({writeByteArray(bytes) { this.bytes = bytes; }, writeInt() {},
        readU16: () => family, add: offset => ({readU8: () => offset === 2 ? port >> 8 : port & 255})})},
    NativeFunction: function(name) {
        if (name === 'getpeername') return () => 0;
        if (name === 'closesocket') return socket => { closed.push(socket); return 0; };
        return (socket, buffer, length) => {
            assert.equal(name, 'send');
            writes.push([socket, buffer.bytes]);
            if (sendMode === 'error') throw new Error('native error');
            return sendMode === 'short' ? length - 1 : length;
        };
    },
    Interceptor: {attach: (name, hook) => { hooks.set(name, hook); return {detach() {}}; }, flush() {}},
    recv(type, handler) { handlers.set(type, handler); }
};
vm.createContext(context);
vm.runInContext(agent, context);
assert.deepEqual(messages.map(message => message.kind), ['agent_ready']);
assert.equal(context.rpc.exports.ready, undefined);
assert.equal(typeof context.rpc.exports.dispose, 'function');
function begin(hook, socket, bytes = [1], flags = 0) {
    const invocation = {};
    hooks.get(hook).onEnter.call(invocation, [socket, {readByteArray: () => bytes}, bytes.length,
        {toInt32: () => flags}]);
    return invocation;
}
function finish(hook, invocation) {
    hooks.get(hook).onLeave.call(invocation, {toInt32: () => 1});
}
function observe(hook, socket) {
    finish(hook, begin(hook, socket));
    return messages.at(-1);
}
function post(socket, expires_at, socket_token, request_id, bytes = [1]) {
    const handler = handlers.get('send_packet');
    assert.equal(typeof handler, 'function', 'agent must register the send_packet message');
    handlers.delete('send_packet');
    const before = messages.length;
    handler({type: 'send_packet', socket, expires_at, socket_token, request_id, bytes});
    const results = messages.slice(before).filter(message => message.kind === 'send_result');
    if (request_id == null) {
        assert.equal(results.length, 0, 'asynchronous leave has no transport result');
        return;
    }
    assert.equal(results.length, 1);
    assert.equal(results[0].request_id, request_id);
    return results[0].outcome;
}
function requestReceipt(request_id) {
    const handler = handlers.get('send_receipt');
    assert.equal(typeof handler, 'function');
    handlers.delete('send_receipt');
    const before = messages.length;
    handler({type: 'send_receipt', request_id});
    return messages.slice(before);
}
const oldMessage = observe('recv', 'rpg');
assert.equal(oldMessage.port, 53, 'IPv4 on a low port must be observed');
const original = oldMessage.socket_token;
assert.equal(post('rpg', 1000, original, 1), 'not_sent');
assert.equal(post('closed', 1001, original, 2), 'not_sent');
assert.equal(writes.length, 0);
post('rpg', 1001, original, null);
assert.equal(writes.length, 1);
const oldRecv = begin('recv', 'rpg', [2]);
const oldSend = begin('send', 'rpg', [3]);
hooks.get('closesocket').onEnter(['rpg']);
const replacement = observe('recv', 'rpg').socket_token;
const observedCount = messages.length;
finish('recv', oldRecv);
finish('send', oldSend);
assert.equal(messages.length, observedCount, 'old hooks cannot emit bytes for a reused handle');
assert.equal(post('rpg', 1002, original, 3), 'not_sent');
assert.equal(writes.length, 1, 'a reused handle on the same port cannot receive the old request');
assert.notEqual(original, replacement);
post('rpg', 1002, replacement);
assert.deepEqual(writes, [['rpg', [1]], ['rpg', [1]]]);
assert.equal(post('rpg', 1002, replacement, 4, [9]), 'sent');
assert.deepEqual(requestReceipt(3), [], 'an older request cannot receive the latest outcome');
const [cached] = requestReceipt(4);
assert.equal(cached.kind, 'send_result');
assert.equal(cached.request_id, 4);
assert.equal(cached.outcome, 'sent');
assert.deepEqual(writes, [['rpg', [1]], ['rpg', [1]], ['rpg', [9]]]);
assert.equal(post('rpg', 1002, replacement, 5, Array(1025).fill(0)), 'not_sent');
assert.equal(writes.length, 3);
sendMode = 'error';
assert.equal(post('rpg', 1002, replacement, 6), 'unknown');
assert.equal(writes.length, 4, 'native errors do not retry the send');
sendMode = 'short';
assert.equal(post('rpg', 1002, replacement, 7, [8, 9]), 'unknown');
assert.deepEqual(writes.at(-1), ['rpg', [8, 9]]);
assert.equal(writes.length, 5, 'partial native writes do not retry the send');
assert.deepEqual(closed, ['rpg'], 'a partial frame closes its corrupted stream');
assert.equal(requestReceipt(7)[0].outcome, 'unknown');
assert.equal(writes.length, 5);
family = 23;
port = 80;
assert.equal(observe('send', 'ipv6').port, 80, 'IPv6 on a low port must be observed');
const beforePeek = messages.length;
finish('recv', begin('recv', 'ipv6', [4], 2));
assert.equal(messages.length, beforePeek, 'MSG_PEEK must not advance the stream');
"""
        result = subprocess.run([shutil.which('node'), '-e', harness], input=json.dumps(AGENT),
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_old_connection_callbacks_do_not_invalidate_new_connection(self):
        receiver = Mock()
        bridge = AdventureBridge(receiver)
        old, new = Mock(), Mock()
        for session in (old, new):
            mock_agent_ready(session.create_script.return_value)
        with patch('frida.attach', side_effect=[old, new]), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            bridge.connect(123)
            detached = old.on.call_args.args[1]
            message = old.create_script.return_value.on.call_args.args[1]
            detached()
            bridge.connect(124)
        receiver.reset_mock()
        detached()
        message({'type': 'error', 'description': 'old session failed'}, None)
        self.assertIs(bridge.session, new)
        receiver.invalidate.assert_not_called()
        receiver.stop.assert_not_called()

    def test_detach_during_script_load_is_not_reported_as_connected(self):
        bridge = AdventureBridge(Mock())
        session = mock_lobby_session()
        script = session.create_script.return_value
        script.load.side_effect = lambda: session.on.call_args.args[1]()
        with patch('frida.attach', return_value=session), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            with self.assertRaisesRegex(GameRuntimeFailure, '挂接状态已变化'):
                bridge.connect(123)
        self.assertIsNone(bridge.session)

    def test_account_probe_requires_reply_and_probes_each_candidate_once(self):
        bridge = self.restoring_bridge()
        bridge.heartbeat_sockets.update({'candidate', 'chat'})
        bridge.chat_sockets.add('chat')
        self.assertTrue(bridge.probe_master(threading.Event()))
        socket, packet, _token = self.wire.call_args.args
        from macroflow.execution.adventure_protocol import FrameStream
        message = FrameStream().feed(bytes(packet))[0]
        self.assertEqual((socket, message['functionName']), ('candidate', 'getClientRpgUserInfo'))
        bridge.observe('candidate', 'out', message, 2000)
        self.assertIsNone(bridge.master_socket)
        self.assertFalse(bridge.probe_master(threading.Event()))
        bridge.observe('candidate', 'in', {'functionName': 'callbackGetClientRpgUserInfo',
                                         'parameters': [{}]}, 2000)
        self.assertEqual(bridge.master_socket, 'candidate')

    def test_account_probe_can_retry_reused_socket_after_close(self):
        bridge = self.restoring_bridge()
        bridge.heartbeat_sockets.add('candidate')
        self.assertTrue(bridge.probe_master(threading.Event()))
        bridge.socket_closed('candidate')
        bridge.heartbeat_sockets.add('candidate')
        self.assertTrue(bridge.probe_master(threading.Event()))

    def test_scuffle_callbacks_identify_and_use_account_connection(self):
        for name, params in (
                ('callbackStartKingScuffleAfk', [1, 123]),
                ('callbackSyncUserKingScuffle', [{'timeStartAfk': 123}]),
                ('callbackStopKingScuffleAfk', [1])):
            with self.subTest(name=name):
                bridge = AdventureBridge(self.receiver)
                bridge.observe('account', 'in', {'functionName': name, 'parameters': params}, 2000)
                self.assertEqual(bridge.master_socket, 'account')
                self.assertIsNone(bridge.rpg_socket)
                self.receiver.receive.assert_called_with({'functionName': name, 'parameters': params})

    def test_flash_engine_request_stops_auto_join_instead_of_claiming_unity(self):
        from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
        from tests.test_adventure_rooms import catalog

        session = RoomSession(RoomPolicy(catalog()))
        session.start([1])
        bridge = AdventureBridge(session)
        bridge.master_socket = 'master'
        bridge.observe('master', 'out', {'functionName': 'loginBattle',
                                       'parameters': ['account', 0]}, 2000)
        self.assertEqual(bridge.battle_engine, 0)
        self.assertFalse(session.running)
        self.assertIn('Flash', bridge.error)

    def test_unity_request_is_not_proof_of_battle_loading_completion(self):
        self.bridge.master_socket = 'master'
        self.bridge.observe('master', 'out', {'functionName': 'loginBattle',
                                            'parameters': ['account', 1]}, 2000)
        self.assertEqual(self.bridge.battle_engine, 1)
        self.receiver.stop.assert_not_called()

    def test_engine_selection_only_uses_outgoing_account_connection(self):
        self.bridge.master_socket = 'master'
        message = {'functionName': 'loginBattle', 'parameters': ['account', 0]}
        self.bridge.observe('master', 'in', message, 2000)
        self.bridge.observe('other', 'out', message, 2000)
        self.assertIsNone(self.bridge.battle_engine)
        self.receiver.stop.assert_not_called()

    def test_detach_clears_previous_engine_evidence(self):
        self.bridge.battle_engine = 1
        self.bridge._detached()
        self.assertIsNone(self.bridge.battle_engine)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = patch.object(adventure_bridge, 'os', SimpleNamespace(
            environ={**adventure_bridge.os.environ, 'LOCALAPPDATA': folder.name}))
        environment.start()
        self.addCleanup(environment.stop)
        self.receiver = Mock()
        self.bridge = AdventureBridge(self.receiver)

    def restoring_bridge(self):
        bridge = AdventureBridge(self.receiver, after_restart=True)
        bridge.script = Mock()
        self.wire = mock_packet_send(bridge)
        return bridge





    def test_null_leave_ack_decodes_and_preserves_the_existing_connection(self):
        import pyamf
        from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
        from tests.test_adventure_rooms import catalog

        for params in ({'parameters': None}, {}):
            with self.subTest(params=params):
                session = RoomSession(RoomPolicy(catalog()))
                session.start([1])
                session.phase, session.pending = 'leaving_team', ('leaveRpgTeam', 30)
                bridge = AdventureBridge(session)
                bridge.rpg_socket = 'rpg'
                body = pyamf.encode({'functionName': 'callbackLeaveRpgTeam', **params},
                                    encoding=pyamf.AMF3).getvalue()
                packet = (len(body) + 1).to_bytes(4, 'big') + b'\0' + body
                bridge._message({'type': 'send', 'payload': {
                    'kind': 'bytes', 'socket': 'rpg', 'direction': 'in', 'port': 2402}}, packet)
                self.assertEqual(bridge.error, '')
                self.assertEqual(bridge.rpg_socket, 'rpg')
                self.assertTrue(session.running)
                self.assertEqual(session.phase, 'idle')
                self.assertIsNone(session.pending)

    def test_state_handler_error_is_not_reported_as_broken_framing(self):
        self.bridge.rpg_socket = 'rpg'
        stream = Mock()
        stream.feed.return_value = [{'functionName': 'callbackUpdateRpgRoom', 'parameters': [{}]}]
        self.bridge.streams[('rpg', 'in')] = stream
        self.receiver.receive.side_effect = KeyError('PRIVATE_DATA')
        self.bridge._message({'type': 'send', 'payload': {
            'kind': 'bytes', 'socket': 'rpg', 'direction': 'in', 'port': 2402}}, b'packet')
        self.assertIn('消息处理失败', self.bridge.error)
        self.assertIn('callbackUpdateRpgRoom', self.bridge.error)
        self.assertIn('KeyError', self.bridge.error)
        self.assertNotIn('PRIVATE_DATA', self.bridge.error)
        self.assertEqual(self.bridge.rpg_socket, 'rpg')
        self.assertIs(self.bridge.streams[('rpg', 'in')], stream)
        self.receiver.stop.assert_called_once()

    def test_frame_decode_failure_identifies_stage_without_private_payload(self):
        self.bridge.rpg_socket = 'rpg'
        stream = Mock()
        stream.feed.side_effect = ValueError('PRIVATE_DATA')
        self.bridge.streams[('rpg', 'in')] = stream
        self.bridge._message({'type': 'send', 'payload': {
            'kind': 'bytes', 'socket': 'rpg', 'direction': 'in', 'port': 2402}}, b'packet')
        self.assertIn('报文解码失败', self.bridge.error)
        self.assertIn('ValueError', self.bridge.error)
        self.assertNotIn('PRIVATE_DATA', self.bridge.error)
        self.assertIsNone(self.bridge.rpg_socket)
        self.receiver.stop.assert_called_once()

    def test_room_push_identifies_existing_rpg_before_account_traffic(self):
        self.bridge.observe('one', 'in', {'functionName': 'callbackAddRpgRoom', 'parameters': []}, 2221)
        self.assertEqual(self.bridge.rpg_socket, 'one')
        self.assertIsNone(self.bridge.master_socket)

    def test_idle_account_messages_are_markers_but_shared_heartbeat_is_not(self):
        for name in ('applyChatWindowId', 'callbackApplyChatWindowId', 'callbackUpdateRpgTask',
                     'onPushMessageByBugleType', 'callbackGetRpgAdventureEvent',
                     'callbackGetRpgTeamInfo', 'onGetHallConfig', 'callbackLoginBattle'):
            with self.subTest(name=name):
                bridge = AdventureBridge(Mock())
                bridge.observe('chat', 'out', {'functionName': 'heartBeat', 'parameters': []}, 2792)
                self.assertIsNone(bridge.master_socket)
                bridge.observe('master', 'in', {'functionName': name, 'parameters': []}, 2000)
                self.assertEqual(bridge.master_socket, 'master')

    def test_room_push_on_known_master_does_not_reclassify_it(self):
        self.bridge.master_socket = 'master'
        self.bridge.observe('master', 'in', {'functionName': 'callbackAddRpgRoom', 'parameters': []}, 2000)
        self.assertIsNone(self.bridge.rpg_socket)

    def test_identifies_endpoint_without_hard_coded_rpg_port(self):
        self.bridge.observe('master', 'in', {'functionName': 'callbackGetGameChannelServerInfo',
            'parameters': [1, {'type': 'rpg', 'port': 2792}]}, 2000)
        self.bridge.observe('rpg', 'out', {'functionName': 'enterRpgServer', 'parameters': ['not-retained']}, 2792)
        self.assertEqual(self.bridge.rpg_socket, 'rpg')

    def test_existing_channel_is_identified_from_room_push_after_master_is_known(self):
        self.bridge.observe('master', 'out', {'functionName': 'getOnlineFriend', 'parameters': []}, 2000)
        message = {'functionName': 'callbackAddRpgRoom', 'parameters': [{}]}
        self.bridge.observe('master', 'in', message, 2000)
        self.assertIsNone(self.bridge.rpg_socket)
        self.bridge.observe('rpg', 'in', message, 2401)
        self.assertEqual(self.bridge.rpg_socket, 'rpg')
        self.receiver.receive.assert_called_once_with(message)

    def test_natural_login_first_packet_identifies_master_and_delivers_account_data(self):
        message = {'functionName': 'callBackLoginSuccess', 'parameters': [{}]}
        self.bridge.observe('new-master', 'in', message, 2000)
        self.assertEqual(self.bridge.master_socket, 'new-master')
        self.receiver.receive.assert_called_once_with(message)

    def test_rpg_reconnect_preserves_account_but_master_close_does_not(self):
        self.bridge.master_socket, self.bridge.rpg_socket = 'master', 'rpg'
        self.bridge.socket_closed('rpg')
        self.assertTrue(self.receiver.invalidate.call_args.kwargs['preserve_account'])
        self.bridge.socket_closed('master')
        self.assertFalse(self.receiver.invalidate.call_args.kwargs['preserve_account'])

    def test_separate_master_and_rpg_and_closed_socket_invalidates(self):
        self.bridge.observe('master', 'out', {'functionName': 'getOnlineFriend', 'parameters': []}, 2000)
        self.bridge.observe('rpg', 'in', {'functionName': 'callbackEnterRpgServerSuccess', 'parameters': [False]}, 2400)
        self.assertEqual(self.bridge.master_socket, 'master')
        self.assertEqual(self.bridge.rpg_socket, 'rpg')
        self.bridge.socket_closed('rpg')
        self.assertIsNone(self.bridge.rpg_socket)
        self.receiver.invalidate.assert_called()

    def test_stopped_or_unknown_connection_never_sends(self):
        self.bridge.script = Mock()
        stopped = threading.Event()
        stopped.set()
        with self.assertRaises(InterruptedError):
            self.bridge.send('rpg', 'getRpgRoomList', [], stopped)
        with self.assertRaises(RuntimeError):
            self.bridge.send('rpg', 'getRpgRoomList', [], threading.Event())
        self.bridge.script.post.assert_not_called()

    def idle_connections(self):
        self.bridge.script = Mock()
        self.wire = mock_packet_send(self.bridge)
        self.bridge.observe('master', 'in', {'functionName': 'onPushMessageByBugleType', 'parameters': []}, 2000)
        self.bridge.observe('chat', 'in', {'functionName': 'onSyncNewMessage', 'parameters': []}, 2792)
        for socket, port in [('rpg', 2401), ('master', 2000), ('chat', 2792)]:
            self.bridge.observe(socket, 'out', {'functionName': 'heartBeat', 'parameters': []}, port)

    def test_single_unknown_idle_game_connection_is_only_probed_with_room_read(self):
        from macroflow.execution.adventure_protocol import FrameStream
        self.idle_connections()
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        socket, packet, _token = self.wire.call_args.args
        self.assertEqual(socket, 'rpg')
        self.assertEqual(FrameStream().feed(bytes(packet))[0]['functionName'], 'getRpgRoomList')
        self.assertIsNone(self.bridge.rpg_socket)
        with self.assertRaises(RuntimeError):
            self.bridge.send('rpg', 'createRpgTeam', [16], threading.Event())
        self.assertFalse(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual(self.wire.call_count, 1)
        self.bridge.observe('rpg', 'in', {'functionName': 'callbackGetRpgRoomList', 'parameters': [[]]}, 2401)
        self.assertEqual(self.bridge.rpg_socket, 'rpg')

    def test_probe_tries_each_candidate_once_and_respects_stop(self):
        self.idle_connections()
        self.bridge.observe('another', 'out', {'functionName': 'heartBeat', 'parameters': []}, 2402)
        stopped = threading.Event()
        stopped.set()
        with self.assertRaises(InterruptedError):
            self.bridge.probe_rpg(stopped)
        self.wire.assert_not_called()
        # 多个候选逐个试，每次只发一包；全部试过之后不再重发。
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        self.assertFalse(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual(self.wire.call_count, 2)
        # 没有账号连接时也能继续试探剩下的候选。
        self.bridge.master_socket = None
        self.bridge.closed = False
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))

    def test_closed_probe_candidate_is_not_reused(self):
        self.idle_connections()
        self.bridge.socket_closed('rpg')
        self.assertFalse(self.bridge.probe_rpg(threading.Event()))
        self.wire.assert_not_called()

    def test_heartbeat_only_connection_is_a_probe_candidate_when_chat_is_unknown(self):
        self.idle_connections()
        self.bridge.chat_sockets.clear()
        self.bridge.heartbeat_sockets.discard('rpg')
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        self.assertNotEqual(self.wire.call_args.args[0], 'master')
        # The decoded RPG heartbeat is evidence even when the heartbeat set was cleared.
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual({c.args[0] for c in self.wire.call_args_list},
                         {'chat', 'rpg'})
        self.assertFalse(self.bridge.probe_rpg(threading.Event()))

    def test_stop_after_probe_selection_does_not_consume_unsent_probe(self):
        self.idle_connections()
        stopped = threading.Event()
        original = self.bridge._send_packet
        def stop_before_send(*args, **kwargs):
            stopped.set()
            original(*args, **kwargs)
        with patch.object(self.bridge, '_send_packet', side_effect=stop_before_send):
            with self.assertRaises(InterruptedError):
                self.bridge.probe_rpg(stopped)
        self.wire.assert_not_called()
        stopped.clear()
        self.assertTrue(self.bridge.probe_rpg(stopped))

    def test_connect_checks_agent_startup_before_treating_it_as_attached(self):
        session, script = mock_lobby_session(), Mock()
        session.create_script.return_value = script
        with patch('frida.attach', return_value=session), patch('psutil.Process') as process, \
                patch('macroflow.execution.adventure_bridge.AGENT_READY_SECONDS', .01):
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            with self.assertRaisesRegex(RuntimeError, '未收到大厅通信脚本就绪确认'):
                self.bridge.connect(123)
        script.exports_sync.ready.assert_not_called()
        session.detach.assert_called_once_with()

    def test_transport_timeout_does_not_bind_the_lobby(self):
        import frida

        timeout = frida.TransportError('timeout was reached')
        with patch('frida.attach', side_effect=timeout), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            with self.assertRaisesRegex(GameRuntimeFailure, '未能挂接游戏大厅') as caught:
                self.bridge.connect(123)
        self.assertIs(caught.exception.__cause__, timeout)
        self.assertIsNone(self.bridge.session)
        self.assertIsNone(self.bridge.script)

    def test_lobby_startup_native_calls_have_cancellable_deadlines(self):
        import frida

        def wait_for_cancellation(*_args):
            cancellation = frida.Cancellable.get_current()
            self.assertIsNotNone(cancellation, 'native operation lacks a cancellation scope')
            for _ in range(100):
                if cancellation.is_cancelled:
                    cancellation.raise_if_cancelled()
                threading.Event().wait(.01)
            self.fail('native deadline did not cancel the call')

        for operation, error in (('attach', '大厅挂接超时'), ('create', '大厅通信脚本创建超时'),
                                 ('load', '大厅通信脚本加载超时')):
            with self.subTest(operation=operation):
                bridge = AdventureBridge(self.receiver)
                session = mock_lobby_session()
                script = session.create_script.return_value
                if operation == 'create':
                    session.create_script.side_effect = wait_for_cancellation
                elif operation == 'load':
                    script.load.side_effect = wait_for_cancellation
                with (patch('frida.attach', side_effect=wait_for_cancellation if operation == 'attach' else None,
                            return_value=session),
                      patch('psutil.Process') as process,
                      patch('macroflow.execution.adventure_bridge.LOBBY_ATTACH_SECONDS', .04, create=True),
                      patch('macroflow.execution.adventure_bridge.AGENT_READY_SECONDS', .04)):
                    process.return_value.name.return_value = 'AirLobbyPreloader.exe'
                    with self.assertRaisesRegex(GameRuntimeFailure, error):
                        bridge.connect(123)
                self.assertIsNone(bridge.session)
                self.assertIsNone(bridge.script)
                if operation != 'attach':
                    session.detach.assert_called_once_with()

    def test_startup_timeout_stays_recoverable_while_the_original_session_retires(self):
        bridge = AdventureBridge(self.receiver)
        session = mock_lobby_session()
        session.create_script.return_value.load.side_effect = TimeoutError()
        released = threading.Event()
        session.detach.side_effect = lambda: released.wait(.5)
        with (patch('frida.attach', return_value=session) as attach,
              patch('psutil.Process') as process,
              patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', .03)):
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            process.return_value.create_time.return_value = 100.0
            try:
                with self.assertRaisesRegex(GameRuntimeFailure, '大厅通信脚本加载超时.*旧大厅会话分离尚未确认'):
                    bridge.connect(123)
                self.assertIsNone(bridge.session)
                self.assertIs(bridge._retiring_session, session)
                with self.assertRaisesRegex(RuntimeError, '旧大厅会话尚未退出'):
                    bridge.connect(123)
                attach.assert_called_once_with(123)
            finally:
                released.set()
                with patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', 1):
                    bridge.close()

    def test_script_error_keeps_the_actual_cause(self):
        self.bridge._message({'type': 'error', 'description': "SyntaxError: redeclaration of 'recv'"}, None)
        self.assertIn('SyntaxError', self.bridge.error)
        self.assertIn('recv', self.bridge.error)

    def test_failed_ready_check_reports_the_original_script_error(self):
        session, script = mock_lobby_session(), Mock()
        session.create_script.return_value = script
        script.load.side_effect = lambda: script.on.call_args.args[1](
            {'type': 'error', 'description': "SyntaxError: redeclaration of 'recv'"}, None)
        with patch('frida.attach', return_value=session), patch('psutil.Process') as process:
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            with self.assertRaisesRegex(RuntimeError, 'redeclaration'):
                self.bridge.connect(123)
        self.assertIsNone(self.bridge.session)


if __name__ == '__main__':
    unittest.main()
