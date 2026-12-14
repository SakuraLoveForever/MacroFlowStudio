import json
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call, patch

import psutil

from macroflow.execution import adventure_plugin
from macroflow.execution.adventure_battle_exit import AdventureBattleExit, BattleProcessPending
from macroflow.execution.adventure_bridge import AdventureBridge, GameRuntimeFailure, NativeReadReceiptTimeout, SendContextChanged
from macroflow.execution.adventure_plugin import (
    AdventureRoomPlugin, load_selection, refresh_interval, save_selection,
)
from macroflow.execution.adventure_protocol import FrameStream, WEEKLY_SELF_RANK_ID, encode_rpc
from macroflow.execution.adventure_recovery import minimize_game_windows
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.helpers.adventure_transport import mock_lobby_session, mock_packet_send
from tests.test_adventure_rooms import catalog, player, room


class RefreshIntervalTests(unittest.TestCase):
    """一关结束后要尽快拿到新房间列表，平时不要无谓刷协议。"""

    def test_just_returned_from_battle_polls_fast(self):
        session = SimpleNamespace(battle_returned_at=100.0, rooms_ready=True)
        self.assertEqual(refresh_interval(session, 105.0), 3)

    def test_long_after_battle_falls_back_to_slow_poll(self):
        session = SimpleNamespace(battle_returned_at=100.0, rooms_ready=True)
        self.assertEqual(refresh_interval(session, 200.0), 15)

    def test_missing_room_list_polls_fast(self):
        session = SimpleNamespace(battle_returned_at=None, rooms_ready=False)
        self.assertEqual(refresh_interval(session, 500.0), 3)

    def test_no_session_uses_slow_poll(self):
        self.assertEqual(refresh_interval(None, 1.0), 15)


class AdventurePluginTests(unittest.TestCase):
    def test_returned_room_settlement_is_forwarded_to_the_plugin_log(self):
        plugin = self.loading_plugin()
        plugin.on_message = Mock()
        plugin._notify('late_settlement', {'room_id': '1', 'message': '工业区 · 工业区01 · 本局结算：银币 +25'})
        plugin.on_message.assert_called_once_with('房间 1 补收战报，工业区 · 工业区01 · 本局结算：银币 +25')

    def test_retired_lobby_without_process_access_is_not_treated_as_exited(self):
        plugin = self.loading_plugin()
        plugin.closed.set()
        plugin.stop_event.set()
        plugin.recovery.lobby = Mock()
        plugin.recovery.lobby.is_running.side_effect = psutil.AccessDenied(pid=123)

        self.assertFalse(plugin.retired_lobby_exited())

    def test_exited_lobby_waits_for_host_native_operation_before_replacement(self):
        plugin = self.loading_plugin()
        plugin.closed.set()
        plugin.stop_event.set()
        plugin.recovery.lobby = Mock()
        plugin.recovery.lobby.is_running.return_value = False

        self.assertFalse(plugin.retired_lobby_exited())
        plugin.bridge.close()
        with plugin.bridge._lifecycle_lock:
            self.assertFalse(plugin.retired_lobby_exited())
        self.assertTrue(plugin.retired_lobby_exited())

    def test_restart_failure_carries_process_context_to_failure_stage(self):
        plugin = self.loading_plugin()
        messages = []
        plugin.on_message = messages.append
        plugin.recovery.process_summary = Mock(return_value='启动器 PID=11 存活；大厅 PID=13 已退出')
        plugin.recovery.restart = Mock(side_effect=RuntimeError('cannot restart'))
        with self.assertRaisesRegex(RuntimeError, 'cannot restart'):
            plugin._restart_game('频道超时')
        self.assertIn('启动器 PID=11 存活', plugin.failure_stage)
        self.assertIn('大厅 PID=13 已退出', plugin.failure_stage)
        self.assertTrue(any('大厅 PID=13 已退出' in text for text in messages))

    def test_native_manual_return_is_consumed_once_and_excludes_the_owned_room(self):
        plugin = self.loading_plugin()
        plugin.battle_exit.manual_return_observed = True
        plugin.tick(10)
        self.assertIn(plugin.session.room_key(room()), plugin.session.skipped_rooms)
        self.assertFalse(plugin.battle_exit.manual_return_observed)

    def test_natural_settlement_without_manual_native_return_does_not_exclude_the_room(self):
        plugin = self.loading_plugin()
        plugin.session.ended = True
        plugin.battle_exit.manual_return_observed = False
        plugin.tick(10)
        self.assertFalse(plugin.session.skipped_rooms)

    def postbattle_quota_plugin(self, *, account=None):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.recovery.root = Mock()
        plugin.recovery.page = 'adventure'
        plugin.bridge.master_socket = 'master'
        plugin.session.guild = ''
        plugin.session.rooms, plugin.session.rooms_ready = {'1': room()}, True
        plugin.session.clock = Mock(return_value=100)
        if account is not None:
            character, shard, uid = account
            plugin.session.identity, plugin.session.report_shard = character, shard
            plugin.session.raw_player = dict(player(), uid=uid)
            if character is not None and uid is not None:
                plugin.session._rift_identity_profile = uid, character
        plugin.session.battle_started = True
        plugin.session.receive({'functionName': 'callbackRpgUserChangeInGameServer', 'parameters': [False]})
        plugin.session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
        plugin.session.confirm_battle_process_end()
        plugin._restart_game = Mock()
        return plugin

    def test_postbattle_missing_quota_is_bounded_despite_live_sockets_and_rooms(self):
        plugin = self.postbattle_quota_plugin()
        plugin.tick(119)
        plugin._restart_game.assert_not_called()
        plugin.session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
        plugin.tick(120)
        plugin._restart_game.assert_called_once()
        self.assertIsNone(plugin.session.player)
        self.assertFalse(any('join' in call.args[1].lower() or 'create' in call.args[1].lower()
                             for call in plugin.bridge.send.call_args_list))

    def test_postbattle_fresh_quota_reply_cancels_the_watchdog(self):
        plugin = self.postbattle_quota_plugin()
        plugin.session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                'parameters': [{'rpgBean': player()}]})
        plugin.session.rooms.clear()  # A legitimate empty eligible pool has no deadline.
        plugin.tick(1000)
        plugin._restart_game.assert_not_called()
        self.assertTrue(plugin.session.running)

    def test_postbattle_unacknowledged_team_request_waits_and_late_ack_resumes_finding_rooms(self):
        for team, operation, callback in (
            (None, 'createMultipleRpgTeam', {'functionName': 'callbackCreateRpgTeam',
                                             'parameters': [1, {'rpgGameDifficultyId': 16, 'multipleId': 2}]}),
            ({'rpgGameDifficultyId': 19, 'multipleId': 2}, 'changeMultipleRpgTeam',
             {'functionName': 'callbackChangeRpgTeam', 'parameters': [1, 16, 2]}),
        ):
            with self.subTest(operation=operation):
                plugin = self.postbattle_quota_plugin()
                session = plugin.session
                session.team, session.team_known = team, team is not None
                session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                 'parameters': [{'rpgBean': player()}]})
                plugin.tick(100)
                self.assertEqual(session.pending, (operation, 120))
                plugin.bridge.send.reset_mock()

                plugin.tick(120)
                session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
                plugin.bridge.rpg_socket = None
                plugin.disconnected_since = 120
                plugin.tick(1000)
                self.assertTrue(plugin.snapshot()['running'])
                self.assertEqual(session.pending, (operation, 120))
                plugin.bridge.send.assert_not_called()
                plugin._restart_game.assert_not_called()

                plugin.bridge.rpg_socket = 'rpg'
                session.receive(callback)
                plugin.tick(1001)
                self.assertEqual(session.pending[0], 'joinRpgRoom')
                self.assertEqual([request.args[1] for request in plugin.bridge.send.call_args_list
                                  if request.args[1] not in ('getRpgRoomList', 'getClientRpgUserInfo', 'getTeamInfo')],
                                 ['joinRpgRoom'])
                plugin._restart_game.assert_not_called()

    def test_stop_cancels_postbattle_team_wait_even_if_acknowledgment_arrives(self):
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                         'parameters': [{'rpgBean': player()}]})
        plugin.tick(100)
        self.assertEqual(session.pending[0], 'createMultipleRpgTeam')
        plugin.tick(120)
        plugin.bridge.send.reset_mock()

        plugin.stop()
        session.receive({'functionName': 'callbackCreateRpgTeam',
                         'parameters': [1, {'rpgGameDifficultyId': 16, 'multipleId': 2}]})
        plugin.tick(121)

        self.assertFalse(plugin.snapshot()['running'])
        plugin.bridge.send.assert_not_called()
        plugin._restart_game.assert_not_called()

    def test_postbattle_query_keeps_waiting_for_fresh_quota_after_receipt_recovery(self):
        plugin = self.postbattle_quota_plugin()
        bridge = plugin.bridge
        del bridge.send  # Restore the real transport on this otherwise isolated plugin.
        script = bridge.script = Mock()
        bridge.socket_tokens['master'] = 3
        sent = []

        def post(message):
            if message['type'] == 'send_packet':
                rpc, = FrameStream().feed(bytes(message['bytes']))
                sent.append(rpc['functionName'])
                if rpc['functionName'] == 'getClientRpgUserInfo':
                    return  # The original transport receipt is lost.
            bridge._on_script_message({'type': 'send', 'payload': {
                'kind': 'send_result', 'request_id': message['request_id'], 'outcome': 'sent',
            }}, None, source_script=script)

        script.post.side_effect = post
        with patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', .01):
            plugin._refresh_postbattle_quota(100)

        self.assertEqual(sent, ['getClientRpgUserInfo', 'getTeamInfo'])
        self.assertTrue(plugin.session.running)
        self.assertIsNone(plugin.session.next_request(101))
        self.assertIsNotNone(plugin.session.quota_wait_started)
        plugin.session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                'parameters': [{'rpgBean': player()}]})
        self.assertIsNone(plugin.session.quota_wait_started)
        self.assertIsNotNone(plugin.session.next_request(101))
        plugin._restart_game.assert_not_called()

    def postbattle_missing_receipt_plugin(self, *, account=(7, (1, 2), 111)):
        plugin = self.postbattle_quota_plugin(account=account)
        old = plugin.bridge
        lobby = plugin.recovery.lobby = Mock(pid=13)
        lobby.is_running.return_value = True
        lobby.create_time.return_value = 42.0
        old.pid, old._process_identity = 13, (13, 42.0)
        old.socket_tokens['master'] = 3
        old.script = Mock()
        del old.send
        old.close = Mock()
        plugin.battle_exit.find_battle = Mock(return_value=None)
        self.enterContext(patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', 0))
        self.enterContext(patch('macroflow.execution.adventure_bridge.READ_RECEIPT_GRACE_SECONDS', 0))
        return plugin

    def test_postbattle_resync_uses_uid_recorded_before_return_cleared_the_profile(self):
        for fresh_uid in (111, 222):
            with self.subTest(fresh_uid=fresh_uid):
                plugin = self.postbattle_missing_receipt_plugin(account=(None, None, 111))
                session = plugin.session
                self.assertIsNone(session.raw_player)
                replacement = AdventureBridge(session)
                replacement.connect, replacement.send = Mock(), Mock()
                replacement.pid, replacement.session, replacement.script = 13, object(), Mock()
                replacement.master_socket, replacement.rpg_socket = 'new-master', 'new-rpg'
                replacement.rpg_authenticated = True
                # A reply delivered by the old bridge during the missing receipt
                # must not overwrite the pre-return account proof.
                plugin.bridge.script.post.side_effect = lambda _message: setattr(
                    session, 'raw_player', dict(player(), uid=222))
                with patch.object(plugin, '_make_bridge', return_value=replacement), \
                        patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=128):
                    self.assertTrue(plugin._refresh_postbattle_quota(100))
                session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                 'parameters': [{'rpgBean': dict(player(), uid=fresh_uid)}]})
                session.receive({'functionName': 'onGetTeamInfo', 'parameters': [None]})
                session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
                if fresh_uid == 111:
                    plugin.tick(129)
                    self.assertIsNone(plugin._postbattle_resync_until)
                    self.assertEqual(session.next_request(129), ('rpg', 'createMultipleRpgTeam', [16, 2]))
                else:
                    with self.assertRaisesRegex(RuntimeError, '账号已变化'):
                        plugin.tick(129)
                    self.assertIsNone(session.next_request(129))
                replacement.send.assert_not_called()

    def test_postbattle_without_old_account_proof_uses_existing_failure_path(self):
        plugin = self.postbattle_missing_receipt_plugin(account=None)
        old = plugin.bridge
        with patch.object(plugin, '_make_bridge') as factory, self.assertRaises(NativeReadReceiptTimeout):
            plugin._refresh_postbattle_quota(100)
        self.assertIs(plugin.bridge, old)
        old.close.assert_not_called()
        factory.assert_not_called()

    def test_postbattle_missing_read_receipt_reattaches_same_lobby_and_resyncs_before_join(self):
        plugin = self.postbattle_missing_receipt_plugin()
        session, old = plugin.session, plugin.bridge
        script = old.script
        session.identity = 7
        session.report_shard = (1, 2)
        session._rift_identity_profile = (111, 7)
        session.notify = Mock()
        session._returned_report = ('1', '', set(), '工业区 · 工业区01', (7, (1, 2)))
        session.settlement = '工业区 · 工业区01 · 本局结算：银币 +25'
        session.skipped_rooms.add((99, 2))
        replacement = AdventureBridge(session)
        replacement.connect = Mock()
        replacement.send = Mock()
        replacement.pid, replacement._process_identity = 13, (13, 42.0)
        replacement.session, replacement.script = object(), Mock()
        replacement.master_socket, replacement.rpg_socket = 'new-master', 'new-rpg'

        order = Mock()
        order.attach_mock(old.close, 'close')
        order.attach_mock(replacement.connect, 'connect')
        with patch.object(plugin, '_make_bridge', return_value=replacement), \
                patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=128):
            self.assertTrue(plugin._refresh_postbattle_quota(100))

        self.assertIs(plugin.bridge, replacement)
        self.assertIs(plugin.session, session)
        self.assertIs(old._uncertain_script, script)
        self.assertEqual([call.args[0]['type'] for call in script.post.call_args_list],
                         ['send_packet', 'send_receipt'])
        self.assertEqual(order.mock_calls, [call.close(detach_timeout=ANY),
                                            call.connect(13, expected_identity=(13, 42.0))])
        self.assertTrue(session.running)
        self.assertEqual(session.settlement, '工业区 · 工业区01 · 本局结算：银币 +25')
        self.assertEqual(session._returned_report[3], '工业区 · 工业区01')
        self.assertIn((99, 2), session.skipped_rooms)
        self.assertFalse(session.rooms_ready)
        self.assertIsNone(session.player)
        self.assertIsNone(session.guild)
        self.assertIsNone(session.identity)
        self.assertIsNone(session.report_shard)
        self.assertFalse(session.team_known)
        self.assertIsNone(session.next_request(129))
        session.receive({'functionName': 'callBackBattleEnd', 'parameters': [
            {'roomId': 1, 'userReportList': [
                {'characterId': 7, 'dId': 1, 'operatorId': 2, 'canGetAward': True,
                 'rpgUserReport': {'silver': 26}},
            ]},
        ]})
        session.notify.assert_called_once_with('late_settlement', {
            'room_id': '1', 'message': '工业区 · 工业区01 · 本局结算：银币 +26',
        })

        session.receive({'functionName': 'callbackAddRpgRoom', 'parameters': [room()]})
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
            'rpgBean': dict(player(), uid=111), 'kingScuffleBean': {'uid': 111, 'charId': 7},
        }]})
        session.receive({'functionName': 'onGetTeamInfo', 'parameters': [None]})
        replacement.rpg_authenticated = True
        plugin.tick(129)
        self.assertTrue(session.join_sync_pending)
        self.assertIsNone(session.next_request(129))
        self.assertTrue(all(call.args[1] in {'getClientRpgUserInfo', 'getTeamInfo', 'getRpgRoomList'}
                            for call in replacement.send.call_args_list))
        session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
        plugin.tick(130)
        self.assertFalse(session.join_sync_pending)
        self.assertEqual(session.report_shard, (1, 2))  # Native desktop keeps report matching after reattach.
        self.assertEqual(session.next_request(131), ('rpg', 'createMultipleRpgTeam', [16, 2]))
        session.receive({'functionName': 'callbackCreateRpgTeam', 'parameters': [-2, None]})
        self.assertEqual(session.next_request(132), ('rpg', 'changeMultipleRpgTeam', [16, 2]))
        self.assertIsNone(session.next_request(133))
        session.receive({'functionName': 'callbackChangeRpgTeam', 'parameters': [1, 16, 2]})
        self.assertEqual(session.next_request(134), ('rpg', 'joinRpgRoom', ['1', '']))
        plugin._restart_game.assert_not_called()

    def private_postbattle_resync_plugin(self):
        plugin = self.postbattle_missing_receipt_plugin()
        plugin.private_desktop = True
        replacement = AdventureBridge(plugin.session)
        replacement.connect = Mock()
        replacement.pid, replacement._process_identity = 13, (13, 42.0)
        replacement.session, replacement.script = object(), Mock()
        replacement.master_socket, replacement.rpg_socket = 'new-master', 'new-rpg'
        replacement.socket_tokens.update({'new-master': 3, 'new-rpg': 4})
        wire = mock_packet_send(replacement)
        clock = self.enterContext(patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=128))
        with patch.object(plugin, '_make_bridge', return_value=replacement):
            self.assertTrue(plugin._refresh_postbattle_quota(100))
        self.enterContext(patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', 5))
        replacement.observe('new-master', 'in', {'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
            'rpgBean': dict(player(), uid=111), 'kingScuffleBean': {'uid': 111, 'charId': 7},
        }]}, 2000)
        replacement.observe('new-master', 'in', {'functionName': 'onGetTeamInfo', 'parameters': [None]}, 2000)
        replacement.observe('new-rpg', 'in', {'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]}, 2402)
        return plugin, wire, clock

    def observe_postbattle_rank(self, plugin, *, shard=1):
        plugin.bridge.observe('new-master', 'in', {'functionName': 'callbackGetMyRankOverviewInfo', 'parameters': [
            1, WEEKLY_SELF_RANK_ID, {'infoBean': {'operatorId': 2, 'loginId': shard, 'charId': 7}},
        ]}, 2000)

    def test_private_postbattle_resync_waits_for_fresh_shard_before_completing(self):
        plugin, wire, clock = self.private_postbattle_resync_plugin()
        session = plugin.session
        self.observe_postbattle_rank(plugin)  # An unsolicited reply cannot restore the invalidated shard.
        self.assertIsNone(session.report_shard)

        clock.return_value = 129
        plugin.tick(129)
        self.assertEqual(plugin._postbattle_resync_until, 148)
        self.assertIn('等待确认当前角色的区服信息', session.status)
        wire.assert_called_once_with('new-master', list(encode_rpc('getReducedRankOverviewInfo',
                                                                  [WEEKLY_SELF_RANK_ID])), 3)

        clock.return_value = 131
        self.observe_postbattle_rank(plugin)
        self.assertEqual(session.report_shard, (1, 2))
        plugin.tick(131)
        self.assertIsNone(plugin._postbattle_resync_until)
        self.assertIn('继续挂机', session.status)
        wire.assert_called_once()

    def test_private_postbattle_resync_with_no_shard_reply_reaches_workflow_recovery(self):
        plugin, wire, clock = self.private_postbattle_resync_plugin()
        clock.return_value = 129
        plugin.tick(129)
        self.assertEqual(plugin._postbattle_resync_until, 148)

        clock.return_value = 147
        self.observe_postbattle_rank(plugin)  # The expired reply cannot confirm the current shard.
        self.assertIsNone(plugin.session.report_shard)
        plugin.tick(147)
        wire.assert_called_once()

        del plugin._restart_game  # Exercise the real workflow recovery without starting a client.
        plugin._release_game_resources = Mock()
        plugin.closed.wait = Mock(side_effect=lambda _timeout: plugin.closed.set())
        clock.return_value = 148
        plugin.run()
        self.assertIn('未能确认当前角色的区服信息', plugin.workflow_restart_reason)
        wire.assert_called_once()
        plugin.battle_exit.request.assert_not_called()

    def test_private_postbattle_resync_stops_when_fresh_shard_differs(self):
        plugin, wire, clock = self.private_postbattle_resync_plugin()
        clock.return_value = 129
        plugin.tick(129)
        self.assertEqual(plugin._postbattle_resync_until, 148)
        clock.return_value = 130
        self.observe_postbattle_rank(plugin, shard=2)
        with self.assertRaisesRegex(RuntimeError, '账号已变化') as error:
            plugin.tick(130)
        self.assertNotIsInstance(error.exception, GameRuntimeFailure)
        self.assertFalse(plugin.session.running)
        wire.assert_called_once()

    def test_private_postbattle_resync_freezes_during_pause_and_honors_stop(self):
        plugin, wire, clock = self.private_postbattle_resync_plugin()
        plugin.set_paused(True)
        clock.return_value = 168
        plugin.tick(168)
        wire.assert_not_called()

        plugin.set_paused(False)
        self.assertEqual(plugin._postbattle_resync_until, 188)
        plugin.stop()
        plugin.tick(188)
        self.assertFalse(plugin.session.running)
        wire.assert_not_called()
        plugin._restart_game.assert_not_called()
        plugin.battle_exit.request.assert_not_called()

    def test_postbattle_receipt_recovery_keeps_old_owner_on_detach_failure(self):
        plugin = self.postbattle_missing_receipt_plugin()
        old = plugin.bridge
        old.close.side_effect = RuntimeError('仍在分离')
        with patch.object(plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(GameRuntimeFailure, '仍在分离'):
            plugin._refresh_postbattle_quota(100)
        self.assertIs(plugin.bridge, old)
        factory.assert_not_called()

    def postbattle_pending_native_detach(self):
        plugin = self.postbattle_missing_receipt_plugin()
        old = plugin.bridge
        del old.close
        old.session = mock_lobby_session()
        dispatched = threading.Event()
        detach = old.session._impl.detach
        detach.side_effect = lambda *_: dispatched.set()

        def finish_detach():
            self.assertTrue(dispatched.wait(1))
            detach.call_args.args[0](None, None)
            retirement = old._retiring_detach
            if retirement is not None:
                self.assertTrue(retirement._finished.wait(1))

        self.addCleanup(lambda: dispatched.is_set() and finish_detach())
        self.enterContext(patch('psutil.Process', return_value=plugin.recovery.lobby))
        self.enterContext(patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', .01))
        clock = self.enterContext(patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=128))
        replacement = AdventureBridge(plugin.session)
        replacement.connect = Mock()
        factory = self.enterContext(patch.object(plugin, '_make_bridge', return_value=replacement))
        return plugin, old, replacement, factory, clock, detach, finish_detach

    def test_postbattle_pending_native_detach_reattaches_once_after_completion(self):
        plugin, old, replacement, factory, clock, detach, finish = self.postbattle_pending_native_detach()
        plugin.on_message = Mock()
        self.assertTrue(plugin._refresh_postbattle_quota(100))
        self.assertIs(plugin.bridge, old)
        factory.assert_not_called()
        clock.return_value = 129
        plugin.tick(129)
        factory.assert_not_called()

        finish()
        clock.return_value = 130
        plugin.tick(130)

        detach.assert_called_once()
        self.assertIs(plugin.bridge, replacement)
        replacement.connect.assert_called_once_with(13, expected_identity=(13, 42.0))
        self.assertTrue(plugin.session.join_sync_pending)
        self.assertIsNone(plugin.session.next_request(130))
        plugin._restart_game.assert_not_called()
        self.assertEqual(plugin.on_message.call_count, 2)
        self.assertIn('缺少本地发送回执', plugin.on_message.call_args_list[0].args[0])
        self.assertIn('旧大厅会话已分离，耗时 2.0 秒', plugin.on_message.call_args_list[1].args[0])

    def test_postbattle_pending_native_detach_is_bounded_and_keeps_old_owner(self):
        plugin, old, _, factory, clock, detach, _ = self.postbattle_pending_native_detach()
        self.assertTrue(plugin._refresh_postbattle_quota(100))
        old_limit = clock.return_value
        clock.return_value = old_limit + 20 - 1
        plugin.tick(old_limit + 20 - 1)
        factory.assert_not_called()
        clock.return_value = old_limit + 20
        with self.assertRaisesRegex(GameRuntimeFailure, '旧大厅.*分离.*超时'):
            plugin.tick(old_limit + 20)

        detach.assert_called_once()
        self.assertIs(plugin.bridge, old)
        self.assertTrue(old.native_operation_pending)
        factory.assert_not_called()

    def test_postbattle_pending_native_detach_does_not_reattach_after_stop(self):
        plugin, old, _, factory, clock, _, finish = self.postbattle_pending_native_detach()
        self.assertTrue(plugin._refresh_postbattle_quota(100))
        plugin.stop()
        finish()
        clock.return_value = 129
        plugin.tick(129)

        self.assertIs(plugin.bridge, old)
        self.assertFalse(plugin.session.running)
        factory.assert_not_called()
        plugin._restart_game.assert_not_called()

    def test_postbattle_pending_native_detach_keeps_pause_and_rechecks_lobby(self):
        plugin, old, _, factory, clock, _, finish = self.postbattle_pending_native_detach()
        self.assertTrue(plugin._refresh_postbattle_quota(100))
        plugin.set_paused(True)
        finish()
        clock.return_value = 168
        plugin.tick(168)
        factory.assert_not_called()

        plugin.set_paused(False)
        plugin.recovery.lobby.create_time.return_value = 43.0
        with self.assertRaisesRegex(GameRuntimeFailure, '原大厅.*变化'):
            plugin.tick(168)
        self.assertIs(plugin.bridge, old)
        factory.assert_not_called()

    def test_postbattle_detach_completion_defers_attachment_when_pause_wins(self):
        plugin, old, replacement, factory, clock, _, finish = self.postbattle_pending_native_detach()
        self.assertTrue(plugin._refresh_postbattle_quota(100))
        finish()

        def make_replacement(_session):
            plugin.set_paused(True)
            return replacement

        factory.side_effect = make_replacement
        clock.return_value = 129
        plugin.tick(129)
        self.assertIs(plugin.bridge, old)
        replacement.connect.assert_not_called()

        plugin.set_paused(False)
        factory.side_effect = None
        clock.return_value = 130
        plugin.tick(130)
        replacement.connect.assert_called_once_with(13, expected_identity=(13, 42.0))

    def test_postbattle_receipt_recovery_honors_stop_after_detach(self):
        plugin = self.postbattle_missing_receipt_plugin()
        old = plugin.bridge
        old.close.side_effect = lambda **_: plugin.stop_event.set()
        with patch.object(plugin, '_make_bridge') as factory:
            self.assertTrue(plugin._refresh_postbattle_quota(100))
        self.assertIs(plugin.bridge, old)
        self.assertFalse(plugin.session.running)
        factory.assert_not_called()

    def test_postbattle_receipt_recovery_rejects_changed_lobby_and_active_battle(self):
        for condition in ('lobby', 'battle', 'pending', 'private', 'rift', 'standalone'):
            with self.subTest(condition=condition):
                plugin = self.postbattle_missing_receipt_plugin()
                old = plugin.bridge
                if condition == 'lobby':
                    plugin.recovery.lobby.create_time.return_value = 43.0
                elif condition == 'battle':
                    plugin.battle_exit.find_battle.return_value = 14
                elif condition == 'pending':
                    old.script.post.side_effect = lambda _message: setattr(
                        plugin.session, 'pending', ('changeMultipleRpgTeam', 200))
                elif condition == 'private':
                    plugin._private_battle = Mock(attempt=object())
                    plugin._retire_private_battle = Mock(return_value=False)
                elif condition == 'rift':
                    plugin.current_lobby_only = True
                else:
                    plugin.room_only = False
                with self.assertRaises(NativeReadReceiptTimeout):
                    plugin._refresh_postbattle_quota(100)
                old.close.assert_not_called()

    def test_postbattle_resync_deadline_exits_without_another_reattach(self):
        plugin = self.postbattle_quota_plugin()
        plugin._postbattle_resync_until = 130
        plugin._postbattle_expected_account = (None, None, 111)
        plugin.session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                'parameters': [{'rpgBean': dict(player(), uid=111)}]})
        with patch.object(plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(GameRuntimeFailure, '原大厅重新挂接后未能同步'):
            plugin.tick(130)
        factory.assert_not_called()
        plugin.bridge.send.assert_not_called()

    def test_postbattle_resync_stops_on_changed_character_despite_fresh_room_and_account_data(self):
        for uid, char_id, shard in ((222, 99, None), (222, 7, None), (111, 7, (2, 2))):
            with self.subTest(uid=uid, char_id=char_id, shard=shard):
                plugin = self.postbattle_quota_plugin()
                session = plugin.session
                plugin._postbattle_resync_until = 130
                plugin._postbattle_expected_account = (7, (1, 2), 111)
                plugin.bridge.rpg_authenticated = True
                session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgBean': dict(player(), uid=uid), 'kingScuffleBean': {'uid': uid, 'charId': char_id},
                }]})
                session.report_shard = shard
                session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
                with patch.object(plugin.battle_exit, 'find_battle', return_value=None), \
                        self.assertRaisesRegex(RuntimeError, '账号已变化') as error:
                    plugin.tick(129)
                self.assertNotIsInstance(error.exception, GameRuntimeFailure)
                self.assertIsNone(session.next_request(129))
                plugin.bridge.send.assert_not_called()

    def test_postbattle_resync_requires_original_account_proof_before_admission(self):
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        plugin._postbattle_resync_until = 130
        plugin._postbattle_expected_account = (7, (1, 2), 111)
        plugin.bridge.rpg_authenticated = True
        # No uid and no character fields: identity cannot be proven yet.
        session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                         'parameters': [{'rpgBean': player()}]})
        session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
        plugin.tick(129)
        self.assertEqual(plugin._postbattle_resync_until, 130)
        self.assertIn('等待确认原账号', session.status)
        plugin.bridge.send.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, '未能确认是原账号') as error:
            plugin.tick(130)
        self.assertNotIsInstance(error.exception, GameRuntimeFailure)
        self.assertIsNone(session.next_request(131))

    def test_postbattle_resync_accepts_matching_uid_when_profile_omits_character_fields(self):
        # Real late-reattach getClientRpgUserInfo can return rpgBean.uid without
        # kingScuffleBean.charId. The matching uid is sufficient when there is
        # no contradictory identity or shard, and restores the old character.
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        plugin._postbattle_resync_until = 130
        plugin._postbattle_expected_account = (7, (1, 2), 111)
        plugin.bridge.rpg_authenticated = True
        session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                         'parameters': [{'rpgBean': dict(player(), uid=111)}]})
        session.receive({'functionName': 'onGetTeamInfo', 'parameters': [None]})
        session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
        with patch.object(plugin.battle_exit, 'find_battle', return_value=None):
            plugin.tick(129)
        self.assertIsNone(plugin._postbattle_resync_until)
        self.assertEqual(session.identity, 7)
        self.assertEqual(session.report_shard, (1, 2))
        self.assertEqual(session.raw_player['uid'], 111)
        self.assertEqual(session.next_request(129), ('rpg', 'createMultipleRpgTeam', [16, 2]))

    def test_postbattle_resync_accepts_fresh_login_for_original_character_and_shard(self):
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        plugin._postbattle_resync_until = 130
        plugin._postbattle_expected_account = (7, (1, 2), None)
        plugin.bridge.rpg_authenticated = True
        plugin.bridge.observe('master', 'in', {'functionName': 'callBackLoginSuccess', 'parameters': [
            {'characterId': 7, 'loginId': 1, 'operatorId': 2},
        ]}, 2000)
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{'rpgBean': player()}]})
        session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})
        with patch.object(plugin.battle_exit, 'find_battle', return_value=None):
            plugin.tick(129)
        self.assertIsNone(plugin._postbattle_resync_until)
        self.assertEqual(session.report_shard, (1, 2))
        self.assertEqual(session.next_request(129), ('rpg', 'createMultipleRpgTeam', [16, 2]))

    def test_postbattle_resync_rechecks_the_account_after_the_battle_process_probe(self):
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        plugin._postbattle_resync_until = 130
        plugin._postbattle_expected_account = (7, (1, 2), 111)
        plugin.bridge.rpg_authenticated = True
        plugin.bridge.observe('master', 'in', {'functionName': 'callBackLoginSuccess', 'parameters': [
            {'characterId': 7, 'loginId': 1, 'operatorId': 2},
        ]}, 2000)
        session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                         'parameters': [{'rpgBean': dict(player(), uid=111)}]})
        session.receive({'functionName': 'callbackGetRpgRoomList', 'parameters': [[room()]]})

        def change_account_during_probe(_pid):
            session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                             'parameters': [{'rpgBean': dict(player(), uid=222)}]})

        with patch.object(plugin.battle_exit, 'find_battle', side_effect=change_account_during_probe), \
                self.assertRaisesRegex(RuntimeError, '账号已变化'):
            plugin.tick(129)
        self.assertIsNone(session.next_request(129))
        plugin.bridge.send.assert_not_called()

    def test_workflow_native_send_receipt_failure_requests_restart_without_return(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        bridge = plugin.bridge
        del bridge.send
        bridge.master_socket = 'master'
        bridge.socket_tokens['master'] = 3
        script = bridge.script = Mock()
        bridge.close = Mock()
        plugin.recovery.close = Mock()
        plugin.tick = Mock(side_effect=lambda _now: plugin._send('master', 'getClientRpgUserInfo', []))
        def wait(_timeout):
            if plugin.closed.wait.call_count == 2:
                plugin.closed.set()

        plugin.closed.wait = Mock(side_effect=wait)
        with patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', 0), \
                patch('macroflow.execution.adventure_bridge.READ_RECEIPT_GRACE_SECONDS', 0):
            plugin.run()

        state = plugin.snapshot()
        self.assertIsNotNone(state['workflow_restart_reason'])
        self.assertRegex(state['workflow_restart_reason'], 'getClientRpgUserInfo.*未收到原生发送回执')
        plugin.tick.assert_called_once()
        self.assertFalse(plugin.restore_pending)
        plugin.battle_exit.request.assert_not_called()
        packet_posts = [args.args[0] for args in script.post.call_args_list
                        if args.args[0]['type'] == 'send_packet']
        self.assertEqual(len(packet_posts), 1)

    def test_workflow_owned_non_room_only_plugin_restarts_after_network_loss(self):
        plugin = self.loading_plugin()
        plugin.workflow_owned = True
        plugin.auto_restart = False
        plugin.bridge.connection_lost = True

        self.assertTrue(plugin._network_failure(10))
        self.assertEqual(plugin.snapshot()['workflow_restart_reason'], '大厅或冒险连接已断开')
        self.assertFalse(plugin.stop_event.is_set())

    def test_leave_ack_checks_network_before_requesting_fresh_quota(self):
        plugin = self.postbattle_quota_plugin()
        plugin.session.phase = 'leaving_team'
        plugin.session.next_request(99)
        plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
        plugin.last_master_socket = 'master'
        plugin.last_master = 99.8
        plugin._network_failure = Mock(side_effect=[True, False])

        plugin.tick(100)
        plugin.bridge.send.assert_not_called()
        plugin.tick(100.5)

        account_requests = [request for request in plugin.bridge.send.call_args_list
                            if request.args[0] == 'master']
        self.assertEqual(account_requests, [
            call('master', 'getClientRpgUserInfo', [], plugin.activity_stop),
            call('master', 'getTeamInfo', [], plugin.activity_stop),
        ])
        plugin._network_failure.assert_called()

    def test_postbattle_quota_deadline_does_not_restart_an_active_battle(self):
        plugin = self.postbattle_quota_plugin()
        plugin.session.pending = ('joinRpgRoom', 115)
        plugin.session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [1]})
        plugin.session.receive({'functionName': 'callBackStartRpgGame',
                                'parameters': ['', '', 1, '', '']})
        plugin.battle_exit.find_battle.return_value = 18
        plugin.battle_exit.roster.return_value = [100]
        plugin.tick(121)
        self.assertEqual(plugin.session.phase, 'occupied')
        plugin._restart_game.assert_not_called()

    def test_join_ack_window_starts_after_a_slow_native_send(self):
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        session.team_known = True
        session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                         'parameters': [{'rpgBean': player()}]})

        def send(_role, name, _params, _stopped, *, before_post=None):
            if name == 'joinRpgRoom':
                self.assertTrue(before_post())
                session.clock.return_value = 116

        plugin.bridge.send.side_effect = send
        plugin.tick(100)
        plugin.tick(120)
        plugin._restart_game.assert_not_called()
        self.assertTrue(session.running)
        self.assertEqual(session.pending, ('joinRpgRoom', 136))

        session.clock.return_value = 124
        session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [1]})
        self.assertEqual(session.phase, 'occupied')
        self.assertIsNone(session.pending)
        joins = [request for request in plugin.bridge.send.call_args_list
                 if request.args[1] == 'joinRpgRoom']
        self.assertEqual(joins, [call('rpg', 'joinRpgRoom', ['1', ''], plugin.activity_stop, before_post=ANY)])

    def test_definite_unsent_join_does_not_wait_for_a_server_ack_or_restart(self):
        from macroflow.execution.adventure_bridge import SendContextChanged

        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        session.pending = ('joinRpgRoom', 120)
        plugin.bridge.send.side_effect = SendContextChanged('旧连接未发送')

        with self.assertRaises(SendContextChanged):
            plugin._send('rpg', 'joinRpgRoom', ['1', ''])

        self.assertIsNone(session.pending)
        self.assertTrue(session.running)
        plugin._restart_game.assert_not_called()

    def test_join_rechecks_live_occupancy_at_native_send_and_selects_another_room(self):
        for count in (0, 6, None):
            with self.subTest(count=count):
                plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
                self.addCleanup(plugin.close)
                session, bridge = plugin.session, plugin.bridge
                session.start([1])
                session.player, session.guild = player(), ''
                session.team, session.team_known = {'rpgGameDifficultyId': 16, 'multipleId': 2}, True
                session.rooms, session.rooms_ready = {'1': room(), '2': room('2')}, True
                bridge.script = Mock()
                bridge.pid, bridge.rpg_socket = 42, 'rpg'
                bridge.socket_tokens['rpg'] = 100
                plugin.battle_exit.find_battle = Mock(return_value=None)
                wire = mock_packet_send(bridge)
                send_packet = bridge._send_packet

                def change_room_before_post(*args, **kwargs):
                    if count is None:
                        session.receive({'functionName': 'callbackDeleteRpgRoom', 'parameters': ['1']})
                    else:
                        updated = dict(room(), currentUserCount=count)
                        session.receive({'functionName': 'callbackUpdateRpgRoom', 'parameters': [updated]})
                    return send_packet(*args, **kwargs)

                request = plugin._next_room_request(1)
                self.assertEqual(request, ('rpg', 'joinRpgRoom', ['1', '']))
                with patch.object(bridge, '_send_packet', side_effect=change_room_before_post):
                    plugin._send(*request)
                wire.assert_not_called()
                self.assertEqual(session.phase, 'idle')
                self.assertIsNone(session.pending)
                self.assertTrue(session.running)

                request = plugin._next_room_request(2)
                self.assertEqual(request, ('rpg', 'joinRpgRoom', ['2', '']))
                plugin._send(*request)
                wire.assert_called_once()
                rpc, = FrameStream().feed(bytes(wire.call_args.args[1]))
                self.assertEqual(rpc['functionName'], 'joinRpgRoom')
                self.assertEqual(rpc['parameters'], ['2', ''])

    def test_postbattle_quota_watchdog_freezes_through_pause(self):
        plugin = self.postbattle_quota_plugin()
        with patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=105):
            plugin.set_paused(True)
        plugin.tick(1000)
        plugin._restart_game.assert_not_called()
        with patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=1105):
            plugin.set_paused(False)
        plugin.tick(1119)
        plugin._restart_game.assert_not_called()
        plugin.tick(1120)
        plugin._restart_game.assert_called_once()

    def test_postbattle_missing_quota_stops_when_restart_is_disabled(self):
        plugin = self.postbattle_quota_plugin()
        plugin.room_only = plugin.auto_restart = False
        plugin.tick(120)
        plugin._restart_game.assert_not_called()
        self.assertFalse(plugin.session.running)
        self.assertTrue(plugin.stop_event.is_set())

    def test_stop_prevents_the_postbattle_quota_watchdog_from_restarting(self):
        plugin = self.postbattle_quota_plugin()
        plugin.stop_event.set()
        plugin.tick(120)
        plugin._restart_game.assert_not_called()

    def test_room_only_start_attaches_without_login_launch_or_server_switch(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.room_only = True
        candidate = Mock()
        plugin.restart_requested = candidate
        plugin.recovery = Mock(server_id=12, target_server_id=1, platform_supported=True)
        plugin.bridge = Mock()
        plugin._activate = Mock()
        plugin._restart_game = Mock()
        process = SimpleNamespace(pid=123, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)
        with patch('psutil.process_iter', return_value=[process]):
            plugin._begin_start(candidate)
        plugin.bridge.connect.assert_called_once_with(123)
        plugin._activate.assert_called_once_with(candidate, fresh=False)
        plugin.recovery.launch.assert_not_called()
        plugin._restart_game.assert_not_called()

    def test_room_only_tick_skips_local_entry_recognition(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.bridge.master_socket = 'master'
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.entry.step = Mock(side_effect=AssertionError('workflow already entered adventure'))
        plugin.tick(100)
        plugin.entry.step.assert_not_called()
        self.assertTrue(plugin.bridge.send.called)

    def test_room_only_without_an_existing_lobby_never_launches_game(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.room_only = True
        plugin.recovery.launch = Mock()
        with patch('psutil.process_iter', return_value=[]):
            plugin._begin_start(Mock())
        self.assertIsNotNone(plugin.workflow_restart_reason)
        self.assertIsNone(plugin.restart_requested)
        plugin.recovery.launch.assert_not_called()

    def test_current_lobby_only_waits_for_the_client_to_open_adventure(self):
        plugin = self.loading_plugin()
        plugin.current_lobby_only = True
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.bridge.master_socket = 'master'
        plugin.bridge.rpg_socket = None
        plugin.bridge.probe_rpg = Mock(return_value=False)
        plugin.bridge.enter_adventure = Mock()
        plugin.entry.step = Mock()

        plugin.tick(10)

        plugin.bridge.probe_rpg.assert_called_once()
        plugin.bridge.enter_adventure.assert_not_called()
        plugin.entry.step.assert_not_called()
        self.assertIn('等待游戏自己的冒险频道', plugin.session.status)

    def test_workflow_stall_restarts_the_client_when_adventure_channel_never_connects(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.bridge.master_socket = 'master'
        plugin.bridge.rpg_socket = None
        plugin.bridge.probe_rpg = Mock(return_value=False)
        plugin._restart_game = Mock()
        plugin.tick(10)
        self.assertIn('正在同步冒险频道连接及房间列表', plugin.session.status)
        self.assertIn('秒后仍无响应将从工作流第一行重新执行', plugin.session.status)
        plugin.tick(10 + plugin.stall_seconds - 1)
        self.assertIn('秒后仍无响应将从工作流第一行重新执行', plugin.session.status)
        plugin._restart_game.assert_not_called()
        plugin.tick(10 + plugin.stall_seconds)
        plugin._restart_game.assert_called_once()
        self.assertIsNone(plugin.channel_waiting_since)

    def test_workflow_lost_account_and_channel_requests_bounded_recovery(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.bridge.master_socket = None
        plugin.bridge.rpg_socket = None
        plugin._restart_game = Mock()
        plugin.tick(10)
        plugin.tick(10 + plugin.stall_seconds * 3)
        plugin._restart_game.assert_called_once()

    def test_workflow_stuck_loading_page_restarts_the_client_after_the_stall_limit(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.recovery.page, plugin.recovery.page_since = 'client_loading', 100
        plugin.recovery.waiting_until = 2000
        plugin._restart_game = Mock()
        plugin.tick(100 + plugin.stall_seconds - 1)
        plugin._restart_game.assert_not_called()
        self.assertIn('仍无进展将从工作流第一行重新执行', plugin.session.status)
        plugin.tick(100 + plugin.stall_seconds)
        plugin._restart_game.assert_called_once()

    def test_local_entry_resumes_only_after_the_plugin_restarted_the_client(self):
        plugin = self.loading_plugin()
        plugin.room_only, plugin.entry_after_restart = True, True
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.bridge.master_socket = 'master'
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.entry.step = Mock(return_value=False)
        plugin.entry.status = '等待本地冒险首页'
        plugin.tick(100)
        plugin.entry.step.assert_called_once()
        self.assertEqual(plugin.session.status, '等待本地冒险首页')

    def test_standalone_loading_page_keeps_the_paused_message_without_restart(self):
        plugin = self.loading_plugin()
        plugin.recovery.page, plugin.recovery.page_since = 'client_loading', 0
        plugin.auto_restart = False
        plugin._restart_game = Mock()
        plugin.tick(100)
        self.assertIn('已暂停进房', plugin.session.status)
        plugin._restart_game.assert_not_called()

    def setUp(self):
        # Lifecycle/protocol tests run without touching a real desktop.
        entry = patch('macroflow.execution.adventure_entry.AdventureEntry.step', return_value=True)
        entry.start()
        self.addCleanup(entry.stop)
        window_restore = patch('macroflow.input.wininput.user32.ShowWindowAsync', return_value=True)
        window_restore.start()
        self.addCleanup(window_restore.stop)

    def test_socket_and_room_list_never_bypass_local_entry_confirmation(self):
        plugin = self.loading_plugin()
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.bridge.master_socket = 'master'
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.session.rooms_ready, plugin.session.rooms = True, {'1': room()}
        plugin.entry.step = Mock(return_value=False)
        plugin.entry.status = '等待本地冒险首页'
        plugin.tick(100)
        plugin.bridge.send.assert_not_called()
        self.assertEqual(plugin.session.status, '等待本地冒险首页')

    def test_confirmed_local_entry_without_account_data_does_not_allocate_channel(self):
        plugin = self.loading_plugin()
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.bridge.master_socket, plugin.bridge.rpg_socket = 'master', None
        plugin.bridge.probe_rpg = Mock(return_value=False)
        plugin.entry.step = Mock(return_value=True)
        plugin.tick(100)
        self.assertEqual([c.args[1] for c in plugin.bridge.send.call_args_list],
                         ['getClientRpgUserInfo', 'getTeamInfo'])
        self.assertFalse(plugin.bridge.channel_entry_sent)

    def test_flash_failure_remains_visible_after_later_server_callbacks(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.bridge.battle_engine = 0
        plugin.bridge.error = '客户端实际请求了 Flash，未启动 Unity'
        plugin.session.status = '服务器已接受进房'
        state = plugin.snapshot()
        self.assertEqual(state['status'], plugin.bridge.error)
        self.assertEqual(state['battle_engine'], 0)
        self.assertIsNone(state['remaining_seconds'])

    def test_f12_returns_while_adventure_lifecycle_or_session_is_busy(self):
        from macroflow.ui.app.recovery import RecoveryMixin

        for lock_name in ('lifecycle_lock', 'session.lock'):
            with self.subTest(lock=lock_name):
                app = SimpleNamespace(
                    _hotkey_pressed=set(), _emergency_stop_lock=threading.Lock(),
                    _cancel_workflow_recovery=Mock(), workflow_stop=threading.Event(),
                    player=Mock(), _stop_hotkey_script=Mock(), _ui=Mock(), stop_all=Mock())
                plugin = AdventureRoomPlugin(app, RoomPolicy(catalog()))
                app._adventure_room_plugin = plugin
                lock = plugin.lifecycle_lock if lock_name == 'lifecycle_lock' else plugin.session.lock
                returned = threading.Event()

                def emergency_stop():
                    RecoveryMixin._emergency_stop_from_hook(app)
                    returned.set()

                worker = threading.Thread(target=emergency_stop)
                try:
                    with lock:
                        worker.start()
                        self.assertTrue(returned.wait(1), 'F12 blocked the keyboard hook')
                        self.assertTrue(plugin.stop_event.is_set())
                        app.player.stop.assert_called_once()
                finally:
                    worker.join(2)

    def test_start_rejects_busy_native_lifecycle_without_waiting_or_clearing_stop(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = True
        plugin.stop_event.set()
        returned = threading.Event()
        errors = []

        def try_start():
            try:
                plugin.start([1])
            except RuntimeError as exc:
                errors.append(str(exc))
            finally:
                returned.set()

        caller = threading.Thread(target=try_start, daemon=True)
        try:
            with plugin.lifecycle_lock:
                caller.start()
                self.assertTrue(returned.wait(1), 'start waited for native lifecycle lock')
                self.assertEqual(len(errors), 1)
                self.assertIn('初始化或收尾', errors[0])
                self.assertTrue(plugin.stop_event.is_set())
                self.assertIsNone(plugin.restart_requested)
        finally:
            caller.join(2)

        plugin.start([1])
        self.assertFalse(plugin.stop_event.is_set())
        self.assertIsNotNone(plugin.restart_requested)
        plugin.thread.start.assert_not_called()

    def test_start_retries_cleanup_without_reusing_the_retiring_session(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.cleanup_pending = True
        plugin.retry_cleanup = Mock()
        plugin.stop_event.set()

        with patch('threading.Thread') as thread:
            with self.assertRaisesRegex(RuntimeError, '资源尚未释放'):
                plugin.start([1])
            thread.assert_not_called()
        plugin.retry_cleanup.assert_called_once_with()
        self.assertTrue(plugin.stop_event.is_set())
        self.assertIsNone(plugin.restart_requested)

    def test_game_resource_ownership_includes_idle_worker_and_pending_cleanup(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        self.assertFalse(plugin.owns_game_resources)
        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = True
        self.assertFalse(plugin.running)
        self.assertTrue(plugin.owns_game_resources)

        plugin.thread.is_alive.return_value = False
        plugin.cleanup_pending = True
        self.assertTrue(plugin.owns_game_resources)
        plugin.cleanup_pending = False
        self.assertFalse(plugin.owns_game_resources)

    def test_retire_idle_worker_once_and_wait_for_its_release(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = True
        plugin.stop_event.set()  # F12 has completed, but the open panel retains its worker.
        with patch('threading.Thread') as helper:
            self.assertFalse(plugin.retire_if_idle())
            self.assertTrue(plugin.closed.is_set())
            self.assertFalse(plugin.retire_if_idle())
            helper.assert_called_once()
        plugin.thread.is_alive.return_value = False
        self.assertTrue(plugin.retire_if_idle())

    def test_retire_preserves_active_run_and_f12_restore(self):
        for active in (True, False):
            with self.subTest(active=active):
                plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
                plugin.session.running = active
                plugin.restore_pending = not active
                self.assertFalse(plugin.retire_if_idle())
                self.assertFalse(plugin.closed.is_set())
                self.assertFalse(plugin.abandon_event.is_set())

    def test_retire_unused_plugin_needs_no_cleanup_worker(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread') as helper:
            self.assertTrue(plugin.retire_if_idle())
            helper.assert_not_called()
        self.assertTrue(plugin.closed.is_set())

    def test_retire_reschedules_cleanup_but_refuses_current_attempt(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.closed.set()
        plugin.cleanup_pending = True
        plugin.retry_cleanup = Mock(side_effect=lambda: setattr(plugin, 'cleanup_pending', False))
        self.assertFalse(plugin.retire_if_idle())
        plugin.retry_cleanup.assert_called_once_with()
        self.assertTrue(plugin.retire_if_idle())

    def test_worker_finishes_deferred_stop_before_attempting_start(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.restart_requested = plugin.session
        plugin.stop_event.set()
        plugin._begin_start = Mock(side_effect=lambda candidate: plugin.closed.set())
        plugin.tick = Mock(side_effect=lambda now: plugin.closed.set())
        plugin.bridge.close = Mock()
        plugin.battle_exit.close = Mock()
        plugin.recovery.close = Mock()
        plugin.run()
        plugin._begin_start.assert_not_called()
        self.assertFalse(plugin.session.running)
        self.assertIsNone(plugin.restart_requested)

    def test_unexpected_tick_error_keeps_waiting_instead_of_stopping_the_farm(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.bridge.session = Mock()
        plugin.bridge.close = Mock()
        plugin.battle_exit.close = Mock()
        plugin.recovery.close = Mock()
        rounds = []

        def tick(now):
            rounds.append(now)
            if len(rounds) == 1:
                raise KeyError('rpgGameDifficultyId')
            plugin.closed.set()

        plugin.tick = Mock(side_effect=tick)
        with tempfile.TemporaryDirectory() as tmp, patch.object(adventure_plugin, 'os', SimpleNamespace(
                environ={**adventure_plugin.os.environ, 'LOCALAPPDATA': tmp})):
            plugin.run()
            detail = json.loads((Path(tmp) / 'MacroFlowStudio' / 'adventure-tick-error.json').read_text('utf-8'))
        self.assertEqual(len(rounds), 2, '一次异常不应结束轮询')
        self.assertTrue(plugin.session.running)
        self.assertIn('继续等待', plugin.session.status)
        self.assertIn('KeyError', plugin.session.status)
        self.assertEqual(detail['stage'], '同步大厅、冒险及房间状态')
        self.assertIn('KeyError', detail['traceback'])

    def test_missing_frida_agent_stops_immediately_without_returning_or_replaying(self):
        from frida import InvalidArgumentError

        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.bridge.close = Mock()
        plugin.recovery.close = Mock()
        plugin._restore_lobby = Mock()
        plugin._restart_game = Mock()
        error = InvalidArgumentError(
            r"unable to find DLL at 'C:\Temp\frida-test\x86_64\frida-agent.dll'")
        plugin.tick = Mock(side_effect=[error, lambda: None])
        plugin.closed.wait = Mock(side_effect=lambda _timeout: plugin.closed.set())

        with tempfile.TemporaryDirectory() as tmp, patch.object(adventure_plugin, 'os', SimpleNamespace(
                environ={**adventure_plugin.os.environ, 'LOCALAPPDATA': tmp})):
            plugin.run()
            detail = json.loads((Path(tmp) / 'MacroFlowStudio' / 'adventure-tick-error.json').read_text('utf-8'))

        plugin.tick.assert_called_once()
        self.assertFalse(plugin.running)
        self.assertTrue(plugin.stop_event.is_set())
        self.assertIn('frida-agent.dll', plugin.session.status)
        self.assertIn('frida-agent.dll', plugin.snapshot()['workflow_terminal_failure'])
        self.assertIn('重新启动 MacroFlow', plugin.session.status)
        self.assertIn('unable to find DLL', detail['traceback'])
        plugin._restore_lobby.assert_not_called()
        plugin._restart_game.assert_not_called()
        plugin.battle_exit.request.assert_not_called()

    def test_workflow_hides_join_transition_before_page_classification(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.hide_after_battle = True
        plugin.recovery.directory = Path('E:/game')
        plugin.recovery.page = 'lobby'
        plugin.session.phase = 'joining'
        plugin._observe_page = Mock(return_value=True)
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            plugin.tick(100)
            plugin.tick(100.3)
            self.assertEqual(minimize.call_count, 2)

    def test_farm_minimizes_game_windows_but_waits_for_the_entry_click(self):
        plugin = self.loading_plugin()
        plugin.hide_after_battle = True
        plugin.recovery.directory = Path('E:/game')
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            plugin.room_only = True
            plugin.tick(100)
            self.assertEqual(minimize.call_count, 1, '进房插件一接管就该把游戏窗口收走')
            plugin.tick(100.1)
            self.assertEqual(minimize.call_count, 1, '同一个后台轮询周期内不重复枚举窗口')
            plugin.tick(100.3)
            self.assertEqual(minimize.call_count, 2)
            plugin.room_only = False
            plugin.recovery.page = 'joining'
            plugin.entry.ready = False
            plugin._keep_game_minimized(200)
            self.assertEqual(minimize.call_count, 2, '冒险入口还没识别到之前不能最小化')
            plugin.entry.ready = True
            plugin._keep_game_minimized(200)
            self.assertEqual(minimize.call_count, 3)

    def test_minimizing_skips_hidden_windows_and_already_minimized_roots(self):
        process = Mock(pid=7)
        process.name.return_value = 'MicroClient.exe'
        process.exe.return_value = str(Path('E:/Game/MicroClient64/MicroClient.exe').resolve())
        process.children.return_value = []
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={1: 7, 2: 7, 3: 7}), \
                patch('macroflow.input.wininput.user32') as user32:
            user32.GetAncestor.side_effect = lambda hwnd, flag: {1: 11, 2: 12, 3: 13}[hwnd]
            user32.IsWindowVisible.side_effect = lambda hwnd: hwnd == 11
            user32.IsIconic.side_effect = lambda hwnd: hwnd == 12
            minimize_game_windows(process, Path('E:/Game').resolve())
        self.assertEqual([c.args for c in user32.ShowWindowAsync.call_args_list], [(11, 7)],
                         '隐藏的 AIR 辅助窗口不能被最小化动作显示出来')

    def test_start_does_not_erase_an_emergency_stop_during_initialization(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        original_start = type(plugin.session).start

        def initialize(session, *args, **kwargs):
            original_start(session, *args, **kwargs)
            worker = threading.Thread(target=plugin.stop)
            worker.start()
            worker.join(1)
            self.assertFalse(worker.is_alive())

        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = True
        with patch.object(type(plugin.session), 'start', initialize):
            plugin.start([1])
        self.assertTrue(plugin.stop_event.is_set())

    def test_f12_keeps_background_processes_but_plugin_close_waits_and_cleans(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.recovery.close = Mock()
        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = False
        plugin.stop()
        plugin.recovery.close.assert_not_called()
        plugin._release_game_resources()  # The worker owns the final release.
        plugin.close()
        plugin.thread.join.assert_called_once_with(timeout=25)
        plugin.recovery.close.assert_called_once()
        self.assertTrue(plugin.closed.is_set())

    def test_close_timeout_does_not_close_the_desktop_owned_by_the_live_worker(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.recovery.close = Mock()
        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = True

        plugin.close()

        plugin.thread.join.assert_called_once_with(timeout=25)
        plugin.recovery.close.assert_not_called()
        self.assertTrue(plugin.closed.is_set())

    def test_failed_lobby_detach_retains_resources_until_original_process_exits(self):
        from psutil import NoSuchProcess

        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()), on_message=Mock())
        plugin.battle_exit.close = Mock()
        plugin.recovery.close = Mock()
        plugin.closed.set()
        session = mock_lobby_session()
        plugin.bridge.session = session
        plugin.bridge._process_identity = (123, 100.0)
        retry_entered = threading.Event()
        release_retry = threading.Event()
        original = Mock()
        original.create_time.return_value = 100.0

        def probe_original(pid):
            retry_entered.set()
            release_retry.wait(3)
            return original

        session.detach.side_effect = RuntimeError('native detach failed')
        with patch('psutil.Process', return_value=original):
            plugin.run()

        plugin.recovery.close.assert_not_called()
        self.assertTrue(plugin.cleanup_pending)
        self.assertIs(plugin.bridge._retiring_session, session)
        self.assertIn('native detach failed', plugin.on_message.call_args.args[0])

        with patch('psutil.Process', side_effect=probe_original) as lookup:
            plugin.retry_cleanup()
            try:
                self.assertTrue(retry_entered.wait(2))
                plugin.retry_cleanup()
                plugin.stop()
                self.assertTrue(plugin.cleanup_pending)
                self.assertIs(plugin.bridge._retiring_session, session)
            finally:
                release_retry.set()
                plugin._cleanup_thread.join(2)

            lookup.assert_called_once_with(123)
            self.assertTrue(plugin.cleanup_pending)
            lookup.side_effect = NoSuchProcess(123)
            plugin.retry_cleanup()
            plugin._cleanup_thread.join(2)

        session.detach.assert_called_once_with()
        self.assertFalse(plugin.cleanup_pending)
        self.assertIsNone(plugin.bridge._retiring_session)
        plugin.recovery.close.assert_called_once()

    def test_close_retries_private_battle_cleanup_after_original_client_exits(self):
        exited, retry_waiting, released = (threading.Event() for _ in range(3))
        messages = []

        def on_message(message):
            messages.append(message)
            if '后台资源已释放' in message:
                released.set()

        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()), on_message=on_message)
        plugin.workflow_restart_reason = '等待本局私有桌面 Unity 战斗端加载超时'
        plugin.recovery.close = Mock()
        private = plugin._private_battle = Mock(attempt=None)
        private.background.desktop = None

        def close_private():
            if exited.is_set():
                return True
            retry_waiting.set()
            return False

        private.close.side_effect = close_private
        plugin.thread = threading.Thread(target=plugin.run, daemon=True)
        plugin.thread.start()
        plugin.thread.join(2)
        self.assertFalse(plugin.thread.is_alive())
        self.assertTrue(plugin.cleanup_pending)
        self.assertTrue(any('后台资源尚未释放' in message for message in messages))
        retry_waiting.clear()

        plugin.close(wait=False)
        try:
            self.assertTrue(retry_waiting.wait(2), '关闭后应自动补收尾，无须再次启动工作流')
            self.assertTrue(plugin.owns_game_resources)
            plugin.retry_cleanup()  # An attachment check can race with the automatic retry.
        finally:
            exited.set()
        self.assertTrue(released.wait(2))
        self.assertFalse(plugin.owns_game_resources)
        self.assertIsNone(plugin._private_battle)
        plugin.recovery.close.assert_called_once()

    def test_close_retry_window_ends_with_unconfirmed_resources_still_owned(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.recovery.close = Mock()
        plugin._close_private_battle = Mock(side_effect=RuntimeError('等待旧进程退出'))
        plugin._release_game_resources()

        with patch('macroflow.execution.adventure_plugin._CLEANUP_RETRY_SECONDS', 0):
            plugin.close()
            plugin._cleanup_thread.join(2)

        self.assertEqual(plugin._close_private_battle.call_count, 2)
        self.assertTrue(plugin.owns_game_resources)
        plugin.recovery.close.assert_not_called()

    def test_unconfirmed_battle_detach_also_keeps_resources_owned(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.battle_exit.close = Mock(return_value=False)
        plugin.recovery.close = Mock()
        plugin.closed.set()
        plugin.run()
        plugin.recovery.close.assert_not_called()
        self.assertTrue(plugin.cleanup_pending)

    def test_cleanup_logs_reason_changes_and_restarts_dedup_after_success(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()), on_message=Mock())
        plugin.battle_exit.close = Mock()
        plugin.recovery.close = Mock()
        plugin.bridge.close = Mock(side_effect=[
            RuntimeError('detach pending'), RuntimeError('detach pending'),
            RuntimeError('new reason'), RuntimeError('new reason'),
            None, RuntimeError('new reason'),
        ])
        for _ in range(6):
            plugin._release_game_resources()
        self.assertEqual([call.args[0] for call in plugin.on_message.call_args_list], [
            '冒险后台资源尚未释放：detach pending',
            '冒险后台资源尚未释放：new reason',
            '冒险后台资源尚未释放：new reason',
        ])
        plugin.recovery.close.assert_called_once_with()

    def test_existing_private_lobby_is_adopted_without_relaunch(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.recovery.in_background = Mock(return_value=True)
        with patch('threading.Thread'):
            plugin.start([1])
        plugin.recovery.bind = Mock(side_effect=lambda pid: setattr(plugin.recovery, 'server_id', 1))
        plugin.recovery.platform_supported = True
        with patch('psutil.process_iter', return_value=[SimpleNamespace(pid=17, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]), \
                patch.object(plugin, '_restart_game') as restart, \
                patch('macroflow.execution.adventure_bridge.AdventureBridge.connect') as connect:
            plugin._begin_start(plugin.restart_requested)
        restart.assert_not_called()
        connect.assert_called_once_with(17)
        self.assertIn('跳过启动', plugin.session.status)

    def test_adopting_a_private_lobby_never_creates_or_switches_a_desktop(self):
        # An already isolated lobby can be reused without migrating again.
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.recovery.in_background = Mock(return_value=True)
        with patch('threading.Thread'):
            plugin.start([1])
        plugin.recovery.bind = Mock(side_effect=lambda pid: setattr(plugin.recovery, 'server_id', 1))
        plugin.recovery.platform_supported = True
        with patch('psutil.process_iter', return_value=[SimpleNamespace(pid=17, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]), \
                patch.object(plugin, '_battle_in_progress', return_value=False), \
                patch.object(plugin, '_restart_game') as restart, \
                patch('macroflow.execution.adventure_recovery.BackgroundDesktop') as desktop, \
                patch('macroflow.execution.adventure_bridge.AdventureBridge.connect'):
            plugin._begin_start(plugin.restart_requested)
        desktop.assert_not_called()
        restart.assert_not_called()
        self.assertIsNone(plugin.recovery.desktop)
        self.assertIn('不会重启', plugin.session.status)

    def test_confirmed_flash_crash_without_air_lobby_restarts_before_stall_timeout(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.room_only = True
        plugin.session.running = True
        plugin.recovery.directory = Path('E:/Wanted').resolve()
        plugin.recovery.root = Mock(pid=9)
        for hall_reappears in (False, True):
            with self.subTest(hall_reappears=hall_reappears):
                plugin.last_attach = float('-inf')
                plugin.closed.clear()
                second_scan = [Mock(pid=77)] if hall_reappears else []
                with patch('macroflow.execution.adventure_plugin.game_processes', side_effect=[[], second_scan]), \
                        patch('macroflow.execution.adventure_plugin.check_flash_crash',
                              return_value='crashed') as probe, \
                        patch.object(plugin, '_release_game_resources'), \
                        patch.object(plugin, 'tick', side_effect=lambda now: plugin.closed.set()):
                    plugin.run()
                probe.assert_called_once_with(plugin.stop_event, game_directory=plugin.recovery.directory,
                                              root=plugin.recovery.root)
                if hall_reappears:
                    self.assertIsNone(plugin.workflow_restart_reason)
                else:
                    self.assertIn('FlashPlayer', plugin.workflow_restart_reason)
                plugin.workflow_restart_reason = None

    def test_only_residual_chat_routes_to_cold_launch_instead_of_launcher_binding(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.login_cache = Mock()
        plugin.login_cache.configured_directory.return_value = Path('E:/Game')
        with patch('threading.Thread'):
            plugin.start([1])
        chat = Mock()
        chat.name.return_value = 'AirAloneChat.exe'
        with patch('psutil.process_iter', return_value=[]), patch.object(plugin.recovery, 'configure'), \
                patch.object(plugin.recovery, 'starting_clients', return_value=[chat]), \
                patch.object(plugin.recovery, 'bind_starting_client') as bind, \
                patch.object(plugin.recovery, 'launch') as launch:
            plugin._begin_start(plugin.restart_requested)
        bind.assert_not_called()
        launch.assert_called_once()
        self.assertTrue(plugin.bridge.after_restart)

    def test_waiting_lobby_requires_selected_server_and_live_launch_identity(self):
        for server, launched_pid, exited, accepted in (
                (1, 9, None, True), (12, 9, None, False),
                (1, 99, None, False), (1, 9, 0, False)):
            with self.subTest(server=server, launched_pid=launched_pid, exited=exited):
                plugin = self.loading_plugin()
                plugin.recovery.directory = Path('E:/Wanted').resolve()
                plugin.recovery.desktop = Mock()
                plugin.recovery.in_background = Mock(return_value=True)
                plugin.recovery.platform_supported = True
                plugin.recovery.server_id = server
                plugin.recovery.root = Mock(pid=9)
                plugin.recovery.launched = Mock(pid=launched_pid)
                plugin.recovery.launched.poll.return_value = exited
                p = Mock()
                p.exe.return_value = 'E:/Wanted/Lobby/AirLobbyPreloader.exe'
                with patch('psutil.Process', return_value=p), patch.object(plugin.recovery, 'bind'), \
                        patch.object(plugin.bridge, 'connect') as connect:
                    if accepted:
                        plugin._attach_waiting_lobby(77)
                        connect.assert_called_once_with(77)
                    else:
                        with self.assertRaises(RuntimeError):
                            plugin._attach_waiting_lobby(77)
                        connect.assert_not_called()

    def test_adopting_an_existing_lobby_keeps_its_current_server(self):
        plugin = self.loading_plugin()
        plugin.recovery.directory = Path('E:/Wanted').resolve()
        plugin.recovery.desktop = None
        plugin.recovery.platform_supported = True
        plugin.recovery.server_id = 12
        plugin.recovery.launched = None
        p = Mock()
        p.exe.return_value = 'E:/Wanted/Lobby/AirLobbyPreloader.exe'
        with patch('psutil.Process', return_value=p), patch.object(plugin.recovery, 'bind'), \
                patch.object(plugin.bridge, 'connect') as connect:
            plugin._attach_waiting_lobby(77)
        connect.assert_called_once_with(77)
        self.assertIn('不同', plugin.session.status)
        self.assertIn('不会重启', plugin.session.status)

    def test_foreign_lobby_during_startup_never_attaches(self):
        plugin = self.loading_plugin()
        plugin.recovery.directory = Path('E:/Wanted').resolve()
        foreign = Mock()
        foreign.exe.return_value = 'E:/Other/Lobby/AirLobbyPreloader.exe'
        with patch('psutil.Process', return_value=foreign), patch.object(plugin.bridge, 'connect') as connect:
            with self.assertRaises(RuntimeError):
                plugin._attach_waiting_lobby(77)
        connect.assert_not_called()
        plugin.bridge.send.assert_not_called()

    def test_bind_failure_during_startup_never_attaches(self):
        plugin = self.loading_plugin()
        plugin.recovery.directory = Path('E:/Wanted').resolve()
        p = Mock()
        p.exe.return_value = 'E:/Wanted/Lobby/AirLobbyPreloader.exe'
        with patch('psutil.Process', return_value=p), \
                patch.object(plugin.recovery, 'bind', side_effect=RuntimeError('无法确认启动祖先')), \
                patch.object(plugin.bridge, 'connect') as connect:
            with self.assertRaises(RuntimeError):
                plugin._attach_waiting_lobby(77)
        connect.assert_not_called()

    def test_late_failed_preflight_does_not_cancel_new_start(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1])
        newer = []
        def stale_preflight():
            plugin.stop()
            with patch('threading.Thread'):
                plugin.start([1], server_id=12)
            newer.append(plugin.restart_requested)
            plugin.closed.set()  # End the background loop after this simulated race.
            raise RuntimeError('旧预检失败')
        with patch('psutil.process_iter', return_value=[]), \
                patch.object(plugin.login_cache, 'configured_directory', side_effect=stale_preflight):
            plugin.run()
        self.assertIs(plugin.restart_requested, newer[0])
        self.assertFalse(plugin.stop_event.is_set())


    def test_start_with_uncertain_old_request_adopts_the_running_lobby(self):
        plugin = self.loading_plugin()
        plugin.recovery.in_background = Mock(return_value=True)
        plugin.session.pending = ('joinRpgRoom', 30)
        plugin.stop()
        self.complete_lobby_restore(plugin)
        with patch('threading.Thread'):
            plugin.start([1])
        plugin.recovery.platform_supported = True
        plugin.recovery.bind = Mock(side_effect=lambda pid: setattr(plugin.recovery, 'server_id', 1))
        candidate = plugin.restart_requested
        with patch('psutil.process_iter', return_value=[SimpleNamespace(pid=17, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]), patch.object(plugin, '_restart_game') as restart, \
                patch('macroflow.execution.adventure_bridge.AdventureBridge.connect') as connect:
            plugin._begin_start(candidate)
        restart.assert_not_called()
        connect.assert_called_once_with(17)
        self.assertIs(plugin.session, candidate)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertIsNone(plugin.session.pending)

    def test_initial_existing_battle_waits_without_room_mutation(self):
        plugin = self.loading_plugin()
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.recovery.page = 'battle'
        plugin.battle_exit.find_battle.return_value = 22
        plugin.tick(100)
        plugin.bridge.send.assert_not_called()
        self.assertTrue(plugin.session.running)

    def test_pending_join_follows_owned_battle_before_server_ack(self):
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        session.team_known = True
        session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                         'parameters': [{'rpgBean': player()}]})
        plugin.tick(100)
        self.assertEqual(session.pending[0], 'joinRpgRoom')
        plugin.bridge.send.reset_mock()

        plugin.recovery.page = 'battle_loading'
        plugin.battle_exit.find_battle.return_value = 22
        plugin.tick(108)
        self.assertEqual(session.phase, 'occupied')
        self.assertIsNone(session.pending)
        self.assertTrue(session.battle_started)
        self.assertNotIn('启动前', session.status)

        plugin.tick(140)  # The old acknowledgement timer expires during this battle.
        self.assertTrue(session.running)
        self.assertTrue(session.join_ack_missing)
        plugin.battle_exit.request.assert_not_called()

        session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [1]})
        self.assertEqual(session.entered_at, 108)
        self.assertFalse(session.join_ack_missing)
        plugin.battle_exit.find_battle.return_value = None
        plugin.recovery.page = 'adventure'
        session.clock.return_value = 143
        plugin.tick(143)
        self.assertEqual(session.phase, 'idle')
        self.assertEqual(session.quota_wait_started, 143)
        self.assertTrue(session.running)
        plugin._restart_game.assert_not_called()
        self.assertTrue({request.args[1] for request in plugin.bridge.send.call_args_list}
                        <= {'getClientRpgUserInfo', 'getTeamInfo', 'getRpgRoomList'})

    def test_definitely_unsent_join_can_be_attempted_three_times_in_place(self):
        plugin = self.postbattle_quota_plugin()
        session = plugin.session
        session.team_known = True
        session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                         'parameters': [{'rpgBean': player()}]})
        attempts = []

        def send(_role, name, params, _stopped, *, before_post=None):
            if name == 'joinRpgRoom':
                self.assertTrue(before_post())
                attempts.append(params)
                if len(attempts) < 3:
                    raise SendContextChanged('未发送')

        plugin.bridge.send.side_effect = send
        for now in (100, 101):
            with self.assertRaises(SendContextChanged):
                plugin.tick(now)
            self.assertEqual(session.phase, 'idle')
            self.assertIsNone(session.pending)
        plugin.tick(102)
        self.assertEqual(attempts, [['1', '']] * 3)
        self.assertEqual(session.phase, 'joining')
        plugin._restart_game.assert_not_called()

    def test_battle_preflight_failure_cannot_leave_an_unsent_join_pending(self):
        plugin = self.loading_plugin()
        session = plugin.session
        session._set_pending(100, 'rpg', 'joinRpgRoom', ['1', ''])
        plugin.battle_exit.find_battle.side_effect = BattleProcessPending('归属待确认')
        with self.assertRaises(BattleProcessPending):
            plugin._send('rpg', 'joinRpgRoom', ['1', ''])
        self.assertIsNone(session.pending)
        self.assertEqual(session.phase, 'idle')
        plugin.bridge.send.assert_not_called()

    def test_selected_server_is_saved_and_invalid_choice_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rooms.json'
            save_selection([1], [1], path, server_id=12)
            self.assertEqual(load_selection([1], path)[6], 12)
            with self.assertRaises(ValueError):
                save_selection([1], [1], path, server_id=9999)
            self.assertEqual(load_selection([1], path)[6], 12)

    def test_single_start_queues_detection_and_rejects_duplicate(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], server_id=12)
            self.assertTrue(plugin.snapshot()['running'])
            self.assertIsNotNone(plugin.restart_requested)
            with self.assertRaises(RuntimeError):
                plugin.start([1])
        plugin.stop()
        self.assertIsNone(plugin.restart_requested)

    def test_start_in_target_lobby_attaches_without_relaunch(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1])
        plugin.recovery.in_background = Mock(return_value=True)
        plugin.recovery.platform_supported = True
        plugin.recovery.bind = Mock(side_effect=lambda pid: setattr(plugin.recovery, 'server_id', 1))
        with patch('macroflow.execution.adventure_bridge.AdventureBridge.connect') as connect, \
                patch('psutil.process_iter', return_value=[SimpleNamespace(pid=17, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]), patch.object(plugin, '_restart_game') as restart:
            plugin._begin_start(plugin.restart_requested)
        self.assertIsNone(plugin.restart_requested)
        connect.assert_called_once_with(17)
        restart.assert_not_called()

    def test_start_without_game_launches_once_with_latest_cache_hook(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.login_cache = Mock()
        plugin.login_cache.configured_directory.return_value = Path('E:/Game')
        with patch('threading.Thread'):
            plugin.start([1], server_id=12)
        with patch('psutil.process_iter', return_value=[]), patch.object(plugin.recovery, 'configure'), \
                patch.object(plugin.recovery, 'starting_clients', return_value=[]), \
                patch.object(plugin.recovery, 'launch') as launch:
            plugin._begin_start(plugin.restart_requested)
        launch.assert_called_once_with(plugin.activity_stop, plugin.lifecycle_lock, before_launch=ANY)
        self.assertTrue(plugin.bridge.after_restart)
        self.assertIsNone(plugin.restart_requested)

    def test_timeout_diagnoses_missing_stage_without_guessing_cause(self):
        plugin = self.loading_plugin()
        plugin.recovery.waiting_until = 180
        plugin.bridge.session = None
        with self.assertRaisesRegex(RuntimeError, '大厅.*原因未知'):
            plugin.tick(180)

    def test_restart_settings_are_persisted_and_validated(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rooms.json'
            save_selection([1], [1], path, auto_restart=False, stall_seconds=120)
            self.assertEqual(load_selection([1], path)[4:7], (False, 120, 1))
            for value in (True, 10, 90.5):
                with self.assertRaises(ValueError):
                    save_selection([1], [1], path, stall_seconds=value)

    def test_restart_replaces_old_session_and_bridge_and_preserves_hang_settings(self):
        plugin = self.loading_plugin()
        plugin.session.start([1], stay_minutes=4, min_peer_level=75)
        old = plugin.session
        old.pending = ('joinRpgRoom', 30)
        old.rooms = {'1': room()}
        plugin.recovery = Mock(target_server_id=1)
        plugin.recovery.waiting_until = 500
        plugin._restart_game('测试恢复')
        plugin.recovery.restart.assert_called_once_with(plugin.activity_stop, plugin.lifecycle_lock,
                                                         before_launch=ANY)
        self.assertIsNot(plugin.session, old)
        self.assertIs(plugin.bridge.receiver, plugin.session)
        self.assertEqual(plugin.session.chapters, [1])
        self.assertEqual(plugin.session.min_peer_level, 75)
        self.assertEqual(plugin.session.stay_seconds, 240)
        self.assertEqual(plugin.session.rooms, {})
        self.assertIsNone(plugin.session.pending)
        self.assertIsNone(plugin.session.player)

    def test_restart_passes_cache_transaction_before_launch_hook(self):
        plugin = self.loading_plugin()
        def restart(event, lock, *, before_launch):
            before_launch()
        with patch.object(plugin.recovery, 'restart', side_effect=restart):
            plugin._restart_game('缓存保护')
        plugin.login_cache.preflight.assert_called_once_with(plugin.recovery.directory)
        plugin.login_cache.prepare.assert_called_once_with()

    def test_confirmed_transition_blocks_join_and_then_requests_restart(self):
        plugin = self.loading_plugin()
        plugin.recovery = Mock(page='client_loading', lobby=Mock())
        plugin.recovery.waiting_until = None
        plugin.recovery.stalled.return_value = False
        plugin.tick(10)
        plugin.bridge.send.assert_not_called()
        plugin.recovery.stalled.return_value = True
        with patch.object(plugin, '_restart_game') as restart:
            plugin.tick(100)
        restart.assert_called_once()

    def test_workflow_return_to_lobby_stall_recovers_without_normal_auto_restart(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.auto_restart = False
        plugin.recovery.page = 'returning'
        plugin.recovery.page_since = 10
        plugin.session.phase = 'leaving_team'
        plugin.session.pending = ('leaveRpgTeam', 100)
        with patch.object(plugin, '_restart_game') as restart:
            plugin.tick(10 + plugin.stall_seconds - 1)
            restart.assert_not_called()
            plugin.tick(10 + plugin.stall_seconds)
        restart.assert_called_once_with('客户端持续停在加载、返回大厅或未响应状态')

    def test_waiting_for_restart_login_reads_data_but_does_not_join(self):
        plugin = self.loading_plugin()
        plugin.session.phase = 'idle'
        plugin.session.entered_at = None
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.session.rooms_ready, plugin.session.rooms = True, {'1': room()}
        plugin.bridge.master_socket = 'master'
        plugin.recovery.waiting_until = 500
        plugin.recovery.page = 'waiting_login'
        plugin.tick(100)
        self.assertFalse(any('join' in c.args[1].lower() or 'create' in c.args[1].lower()
                             for c in plugin.bridge.send.call_args_list))

    def test_cancel_after_launch_cannot_restore_a_running_session(self):
        plugin = self.loading_plugin()
        old = plugin.session
        plugin.recovery = Mock()
        plugin.recovery.restart.side_effect = lambda event, lock, **kwargs: plugin.stop()
        with self.assertRaises(InterruptedError):
            plugin._restart_game('测试取消')
        self.assertIs(plugin.session, old)
        self.assertFalse(plugin.session.running)
        self.assertIsNone(plugin.recovery.waiting_until)

    def test_manual_restart_can_replace_uncertain_session_without_resending_old_request(self):
        plugin = self.loading_plugin()
        plugin.session.pending = ('joinRpgRoom', 30)
        plugin.session.stop()
        with patch('threading.Thread') as thread:
            plugin.start([1], server_id=1)
        self.assertIsNotNone(plugin.restart_requested)
        self.assertEqual(plugin.session.pending[0], 'joinRpgRoom')
        plugin.bridge.send.assert_not_called()
        thread.return_value.start.assert_called_once()
        plugin.stop()
        self.assertIsNone(plugin.restart_requested)

    def test_exit_timeout_recovers_the_battle_even_when_auto_restart_is_enabled(self):
        plugin = self.loading_plugin()
        plugin.session.phase = 'exiting'
        plugin.session.pending = ('return_to_lobby', 30)
        plugin.recovery.root = Mock()
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.poll.return_value = False
        plugin.battle_exit.find_battle.return_value = 22
        with patch.object(plugin, '_restart_game') as restart:
            plugin.tick(31)
        restart.assert_not_called()
        plugin.battle_exit.recover_stuck_return.assert_called_once()
        plugin.bridge.send.assert_not_called()

    def paused_exit_plugin(self):
        # 不挂全局暂停源，tick 里的 _sync_pause 才不会把暂停状态清掉。
        plugin = self.loading_plugin()
        plugin.session.phase = 'exiting'
        plugin.session.pending = ('return_to_lobby', 100)
        plugin.set_paused(True)
        return plugin

    def test_paused_exit_phase_still_navigates_back_to_the_lobby(self):
        plugin = self.paused_exit_plugin()
        plugin.recovery.page = 'returning'
        plugin.battle_exit.find_battle.return_value = 22
        with patch.object(plugin, '_send') as send:
            plugin.tick(50)
        send.assert_called_with('battle', 'return_to_lobby', [])
        self.assertTrue(plugin.session.running)

    def test_paused_exit_never_joins_or_probes_a_new_battle(self):
        plugin = self.paused_exit_plugin()
        plugin.recovery.page = 'battle'
        with patch.object(plugin, '_send'):
            plugin.tick(50)
        plugin.battle_exit.watch.assert_not_called()
        plugin.battle_exit.roster.assert_not_called()
        self.assertEqual(plugin.session.phase, 'idle')

    def test_paused_exit_confirms_the_finished_battle_process(self):
        plugin = self.paused_exit_plugin()
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.poll.return_value = True
        with patch.object(plugin, '_send') as send:
            plugin.tick(50)
        plugin.battle_exit.close.assert_called()
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertIsNone(plugin.session.pending)
        send.assert_not_called()

    def test_workflow_mode_restarts_the_game_when_a_step_is_never_acknowledged(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.session.pending = ('leaveRpgTeam', 0)
        plugin.session.phase, plugin.session.running = 'uncertain', False
        plugin.recovery.root = Mock()
        with patch.object(plugin, '_restart_game') as restart:
            plugin._unconfirmed_request()
        restart.assert_called_once_with('服务器未确认冒险退队请求')
        self.assertFalse(plugin.stop_event.is_set(), '工作流模式下卡在返回大厅要自愈，不能收摊')

    def test_workflow_login_deadline_requests_workflow_restart_without_restarting_client(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.recovery.root = Mock()
        plugin.recovery.waiting_until = 180
        plugin.bridge.master_socket = 'master'
        plugin.bridge.rpg_socket = None
        plugin.session.player, plugin.session.guild = player(), ''
        with patch.object(plugin, '_restart_game') as restart:
            plugin.tick(180)
        restart.assert_not_called()
        self.assertEqual(plugin.snapshot()['workflow_restart_reason'], '进入冒险频道：180 秒内未收到所需确认')
        self.assertIsNone(plugin.recovery.waiting_until)
        self.assertFalse(plugin.stop_event.is_set(), '工作流模式下 180 秒未确认要自愈，不能收摊')
        with patch.object(plugin, '_send') as send, patch.object(plugin, '_observe_page') as observe:
            plugin.tick(181)
        send.assert_not_called()
        observe.assert_not_called()

    def test_unconfirmed_join_replays_from_workflow_without_resending_in_the_old_session(self):
        plugin = self.loading_plugin()
        plugin.room_only = True
        plugin.session.phase = 'uncertain'
        plugin.session.pending = ('joinRpgRoom', 0)
        plugin.session.running = False
        plugin.recovery.root = Mock()

        plugin._unconfirmed_request()

        self.assertIsNotNone(plugin.snapshot()['workflow_restart_reason'])
        self.assertIn('未确认冒险进房请求', plugin.snapshot()['workflow_restart_reason'])
        self.assertFalse(plugin.stop_event.is_set())
        plugin.bridge.send.assert_not_called()

    def test_restart_login_timeout_stops_with_no_further_mutation(self):
        plugin = self.loading_plugin()
        plugin.recovery.waiting_until = 180
        with self.assertRaisesRegex(RuntimeError, '180'):
            plugin.tick(180)
        plugin.bridge.send.assert_not_called()
        plugin.battle_exit.request.assert_not_called()

    def test_f12_clears_waiting_state_so_user_can_start_again(self):
        plugin = self.loading_plugin()
        plugin.recovery.waiting_until = 180
        plugin.stop()
        self.assertIsNone(plugin.recovery.waiting_until)
        self.complete_lobby_restore(plugin)
        with patch('threading.Thread'):
            plugin.start([1])
        self.assertTrue(plugin.snapshot()['running'])

    def test_restart_failure_releases_busy_flag_and_user_can_retry(self):
        plugin = self.loading_plugin()
        with patch.object(plugin.recovery, 'restart', side_effect=RuntimeError('关闭失败')):
            with self.assertRaises(RuntimeError):
                plugin._restart_game('测试失败')
        plugin.stop()
        self.complete_lobby_restore(plugin)
        self.assertFalse(plugin.restarting)
        with patch('threading.Thread'):
            plugin.start([1], server_id=1)
        self.assertIsNotNone(plugin.restart_requested)

    def test_duplicate_start_during_manual_restart_binding_is_rejected(self):
        plugin = self.loading_plugin()
        plugin.stop()
        self.complete_lobby_restore(plugin)
        with patch('threading.Thread'):
            plugin.start([1], server_id=1)
        def during_bind(pid):
            with self.assertRaisesRegex(RuntimeError, '正在重启'):
                plugin.start([1], server_id=1)
            plugin.closed.set()
            raise InterruptedError()
        with patch('psutil.process_iter', return_value=[SimpleNamespace(pid=17, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]), \
                patch.object(plugin.recovery, 'bind', side_effect=during_bind), \
                patch.object(plugin.recovery, 'restart') as restart:
            plugin.run()
        restart.assert_not_called()

    def test_cancelled_manual_request_cannot_run_after_new_request_is_queued(self):
        plugin = self.loading_plugin()
        plugin.stop()
        self.complete_lobby_restore(plugin)
        with patch('threading.Thread'):
            plugin.start([1], server_id=1)
            cancelled = plugin.restart_requested
            plugin.stop()
            plugin.start([1], server_id=1)
        with patch.object(plugin.recovery, 'restart') as restart, self.assertRaises(InterruptedError):
            plugin._restart_game('旧请求', cancelled)
        restart.assert_not_called()
        self.assertIsNot(plugin.restart_requested, cancelled)


    def test_restart_waits_for_rpg_login_confirmation_before_room_query_or_join(self):
        plugin = self.loading_plugin()
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.session.rooms_ready, plugin.session.rooms = True, {'1': room()}
        plugin.bridge.master_socket = 'master'
        plugin.bridge.after_restart = True
        plugin.bridge.natural_login_seen = True
        plugin.recovery.waiting_until, plugin.recovery.page = 500, 'adventure'
        plugin.tick(100)
        self.assertFalse(any(c.args[1] == 'getRpgRoomList' or c.args[1].startswith(('join', 'create'))
                             for c in plugin.bridge.send.call_args_list))
        plugin.bridge.observe('rpg', 'in', {'functionName': 'callbackEnterRpgServerSuccess',
                                          'parameters': [False]}, 2402)
        plugin.tick(101)
        self.assertIsNone(plugin.recovery.waiting_until)
        self.assertEqual(plugin.bridge.send.call_args.args[1], 'createMultipleRpgTeam')

    def test_new_client_before_natural_login_never_queries_account_or_allocates_channel(self):
        plugin = self.loading_plugin()
        plugin.session.phase, plugin.session.entered_at = 'idle', None
        plugin.bridge.master_socket = 'master'
        plugin.bridge.after_restart = True
        plugin.bridge.probe_rpg = Mock()
        plugin.recovery.waiting_until = 500
        plugin.tick(100)
        plugin.bridge.send.assert_not_called()
        plugin.bridge.probe_rpg.assert_not_called()

    def test_loading_obeys_custom_stall_seconds_and_transition_starts_action_at_twenty(self):
        plugin = self.loading_plugin()
        plugin.stall_seconds = 45
        plugin.tick(44)
        plugin.bridge.send.assert_not_called()
        plugin.tick(45)
        self.assertEqual(plugin.bridge.send.call_args.args[1], 'leaveRpgTeam')
        plugin = self.loading_plugin()
        plugin.recovery.record_page('client_loading', 0)
        with patch.object(plugin, '_restart_game') as restart:
            plugin.tick(19)
            restart.assert_not_called()
            plugin.tick(20)
        restart.assert_called_once()

    def loading_plugin(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.network_entry._capture = Mock(return_value=None)
        plugin.login_cache = Mock()
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.session.target = room()
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.bridge.rpg_socket = 'rpg'
        plugin.bridge.send = Mock()
        plugin.battle_exit = Mock(process=None, close_process=None)
        plugin.battle_exit.roster.return_value = None
        plugin.battle_exit.watch.return_value = None
        plugin.battle_exit.find_battle.return_value = None
        return plugin

    def complete_lobby_restore(self, plugin):
        plugin._restore_lobby(100)
        if plugin.restore_stage == 'join':
            plugin.session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [-1]})
            plugin._restore_lobby(100.5)
        plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
        plugin._restore_lobby(101)
        self.assertFalse(plugin.restore_pending)

    def test_loading_without_battle_process_leaves_team_after_twenty_seconds(self):
        plugin = self.loading_plugin()
        plugin.tick(19)
        plugin.bridge.send.assert_not_called()
        plugin.tick(20)
        plugin.bridge.send.assert_called_once_with('rpg', 'leaveRpgTeam', [], plugin.stop_event)
        self.assertEqual(plugin.session.phase, 'leaving_team')
        self.assertIsNone(plugin.session.entered_at)
        self.assertIn(plugin.session.room_key(room()), plugin.session.skipped_rooms)
        plugin.tick(21)
        self.assertEqual(plugin.bridge.send.call_count, 1)
        plugin.battle_exit.request.assert_not_called()

    def test_stalled_loading_with_process_requests_normal_return_once(self):
        plugin = self.loading_plugin()
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.poll.return_value = False
        plugin.battle_exit.find_battle.return_value = 18
        plugin.battle_exit.request.return_value = 18
        plugin.tick(90)
        plugin.tick(91)
        plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
        plugin.bridge.send.assert_not_called()
        self.assertEqual(plugin.session.phase, 'exiting')
        self.assertIsNone(plugin.session.snapshot()['remaining_seconds'])

    def test_loaded_battle_is_not_subject_to_loading_timeout(self):
        plugin = self.loading_plugin()
        plugin.battle_exit.find_battle.return_value = 22
        plugin.battle_exit.roster.return_value = [60]
        plugin.tick(10)
        plugin.battle_exit.roster.return_value = None
        plugin.tick(90)
        plugin.bridge.send.assert_not_called()
        plugin.battle_exit.request.assert_not_called()
        self.assertEqual(plugin.session.phase, 'occupied')

    def test_loading_return_timeout_recovers_without_retrying_or_joining(self):
        plugin = self.loading_plugin()
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.poll.return_value = False
        plugin.battle_exit.find_battle.return_value = 18
        plugin.battle_exit.request.return_value = 18
        plugin.tick(90)
        plugin.tick(121)
        self.assertTrue(plugin.session.running)
        self.assertEqual(plugin.session.phase, 'exiting')
        plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
        plugin.battle_exit.recover_stuck_return.assert_called_once()
        plugin.bridge.send.assert_not_called()

    def test_loading_watchdog_respects_shorter_room_stay_limit(self):
        plugin = self.loading_plugin()
        plugin.session.stay_seconds = 10
        plugin.tick(10)
        plugin.bridge.send.assert_called_once_with('rpg', 'leaveRpgTeam', [], plugin.stop_event)

    def test_loading_watchdog_stop_prevents_recovery_actions(self):
        plugin = self.loading_plugin()
        plugin.stop()
        plugin.tick(100)
        plugin.battle_exit.find_battle.assert_not_called()
        plugin.bridge.send.assert_not_called()

    def test_selection_keeps_checked_chapters_in_default_descending_order(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rooms.json'
            save_selection([2, 1], [2], path, stay_minutes=9.5, min_peer_level=75)
            self.assertEqual(load_selection([1, 2, 3], path), ([3, 2, 1], [2], 9.5, 75, True, 20, 1, False, False, True, 7, True, None))
            with self.assertRaises(ValueError):
                save_selection([1, 1], [1], path)

    def test_timeout_defaults_to_seven_minutes_and_rejects_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rooms.json'
            self.assertEqual(load_selection([1], path), ([1], [], 7, 60, True, 20, 1, False, False, True, 7, True, None))
            for minutes in (0, -1, float('nan'), float('inf'), 'abc'):
                with self.subTest(minutes=minutes), self.assertRaises(ValueError):
                    save_selection([1], [1], path, stay_minutes=minutes)

    def test_peer_threshold_is_an_integer_and_invalid_input_does_not_overwrite_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rooms.json'
            save_selection([1], [1], path, min_peer_level='65')
            for value in (0, -1, True, 60.5, 'abc', '60.5', 10001):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    save_selection([1], [1], path, min_peer_level=value)
            self.assertEqual(load_selection([1], path)[3], 65)

    def test_occupied_room_watches_levels_and_routes_low_level_exit_through_existing_return(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.session.target = room()
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.bridge.send = Mock()
        plugin.battle_exit = Mock(process=None, close_process=None)
        plugin.battle_exit.watch.return_value = 18
        plugin.battle_exit.roster.return_value = [40, 59]
        plugin.battle_exit.request.return_value = 18
        plugin.tick(10)
        plugin.battle_exit.watch.assert_called_once_with(17, plugin.stop_event)
        plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
        plugin.bridge.send.assert_not_called()

    def test_passive_battle_watch_never_arms_exit_for_qualified_peers(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.battle_exit = Mock(process=None)
        plugin.battle_exit.watch.return_value = 18
        plugin.battle_exit.roster.return_value = [60]
        plugin.tick(10)
        plugin.battle_exit.request.assert_not_called()

    def test_native_activity_resets_solo_countdown_even_if_latest_roster_is_alone(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.session.target = room()
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.battle_exit = Mock(process=None, roster_activity=0)
        plugin.battle_exit.roster.return_value = []
        for now in (10, 11, 12, 13, 14):
            plugin.tick(now)
        plugin.battle_exit.roster_activity = 1
        plugin.tick(14.5)
        plugin.tick(15)
        plugin.battle_exit.request.assert_not_called()

    def test_refreshes_master_then_queries_rpg_without_using_app_worker(self):
        app = SimpleNamespace()
        plugin = AdventureRoomPlugin(app, RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.bridge.session = Mock()
        plugin.bridge.master_socket = 'master'
        plugin.bridge.rpg_socket = 'rpg'
        plugin.bridge.send = Mock()
        plugin.tick(100)
        names = [c.args[1] for c in plugin.bridge.send.call_args_list]
        self.assertIn('getClientRpgUserInfo', names)
        self.assertIn('getRpgRoomList', names)
        self.assertNotIn('getUserDataByLogin', names)
        self.assertFalse(hasattr(app, 'worker'))

    def test_stop_prevents_any_more_requests_and_does_not_stop_combat_player(self):
        app = SimpleNamespace(player=Mock())
        plugin = AdventureRoomPlugin(app, RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.bridge.send = Mock()
        plugin.stop()
        plugin.tick(100)
        plugin.bridge.send.assert_not_called()
        app.player.stop.assert_not_called()

    def test_waiting_for_channel_never_replays_login_or_requests_a_server_switch(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.bridge.session = Mock()
        plugin.bridge.master_socket = 'master'
        plugin.bridge.send = Mock()
        plugin.tick(100)
        self.assertEqual([call.args[1] for call in plugin.bridge.send.call_args_list],
                         ['getClientRpgUserInfo', 'getTeamInfo'])
        self.assertIn('等待游戏自己的频道连接', plugin.session.status)

    def test_existing_adventure_room_list_is_refreshed_without_waiting_for_account(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.bridge.session = Mock()
        plugin.bridge.rpg_socket = 'rpg'
        plugin.bridge.send = Mock()
        plugin.tick(100)
        plugin.bridge.send.assert_called_once_with('rpg', 'getRpgRoomList', [], plugin.activity_stop)
        self.assertIn('已收到冒险频道通信', plugin.session.status)
        plugin.tick(101)
        self.assertEqual(plugin.bridge.send.call_count, 1)

    def test_live_room_push_can_prepare_join_when_full_list_never_arrives(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.bridge.session = Mock()
        plugin.bridge.master_socket = 'master'
        plugin.bridge.send = Mock()
        plugin.bridge.observe('rpg', 'in', {'functionName': 'callbackAddRpgRoom',
                                          'parameters': [room()]}, 2402)
        plugin.tick(100)
        self.assertEqual(plugin.bridge.send.call_args.args,
                         ('rpg', 'createMultipleRpgTeam', [16, 2], plugin.activity_stop))
        self.assertEqual(plugin.snapshot()['room_count'], 1)

    def test_catalog_is_current_and_contains_arid_border_chapter(self):
        from macroflow.execution.adventure_rooms import load_catalog
        data = load_catalog()
        self.assertEqual(next(c['name'] for c in data['chapters'] if c['id'] == 11), '荒漠边城')
        self.assertEqual(len(data['chapters']), 11)
        self.assertEqual(data['difficulties']['1016']['multiples'][-1]['ordinal'], 7)

    def test_f12_stop_dispatch_includes_adventure_plugin(self):
        from macroflow.ui.app.plugins_runtime import stop_interval_plugins
        controller = Mock()
        app = SimpleNamespace(_adventure_room_plugin=controller)
        stop_interval_plugins(app)
        controller.stop_without_return.assert_called_once_with()

    def test_f12_stop_keeps_adventure_room_running(self):
        from macroflow.ui.app.plugins_runtime import stop_interval_plugins
        controller = Mock()
        app = SimpleNamespace(_adventure_room_plugin=controller)
        stop_interval_plugins(app)
        controller.stop.assert_not_called()

    def test_stop_without_return_leaves_game_room_cleanup_disabled(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.bridge.pid = 17
        plugin.stop_without_return()
        self.assertFalse(plugin.session.running)
        self.assertFalse(plugin.restore_pending)
        self.assertTrue(plugin.stop_without_return_requested)

    def test_close_preserves_f12_request_to_leave_current_battle_untouched(self):
        plugin = self.loading_plugin()
        plugin.recovery.close = Mock()
        plugin.stop_without_return()
        plugin.close()
        self.assertTrue(plugin.stop_without_return_requested)
        self.assertFalse(plugin.restore_pending)
        plugin.battle_exit.request.assert_not_called()

    def test_close_reports_unconfirmed_lobby_return_without_claiming_success(self):
        plugin = self.loading_plugin()
        plugin.recovery.close = Mock()
        plugin.on_message = Mock()
        plugin.stop_without_return()
        plugin.session.status = '已停止；返回冒险大厅未获确认，请在游戏内正常返回'
        plugin.close()
        plugin.on_message.assert_called_once_with('冒险停止收尾：' + plugin.session.status)

    def test_f12_requests_return_with_the_live_battle_observer_before_detaching(self):
        plugin = self.loading_plugin()
        observer = plugin.battle_exit = AdventureBattleExit()
        observer.process = Mock(pid=18)
        observer.session = Mock(is_detached=False)
        observer.script = Mock(is_destroyed=False)
        observer._pause_ready_generation = observer._generation
        observer.find_battle = Mock(return_value=18)
        observer.protect = Mock()
        observer.close = Mock(return_value=False)

        plugin.stop()
        plugin._restore_lobby(100)

        observer.script.post.assert_called_once_with({'type': 'return_to_lobby'})
        observer.close.assert_not_called()
        self.assertEqual(plugin.restore_stage, 'battle')

        observer.find_battle.return_value = None
        plugin._restore_lobby(101)

        observer.close.assert_called_once_with()
        plugin.bridge.send.assert_not_called()
        self.assertTrue(plugin.restore_pending)

    def test_f12_during_return_keeps_cleanup_until_lobby_is_confirmed(self):
        plugin = self.loading_plugin()
        plugin.session.phase = 'exiting'
        plugin.session.pending = ('return_to_lobby', 120)
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.return_requested = True
        plugin.battle_exit.find_battle.return_value = 18
        plugin.recovery.close = Mock()
        plugin.stop_without_return()
        self.assertTrue(plugin.restore_pending)
        plugin.battle_exit.cancel.assert_not_called()
        plugin.close()
        self.assertTrue(plugin.restore_pending)
        self.assertEqual(plugin.restore_stage, 'battle')
        with patch('macroflow.input.wininput.user32.ShowWindowAsync', return_value=True):
            plugin._restore_lobby(100)
            self.assertTrue(plugin.restore_pending)
            plugin.battle_exit.request.assert_not_called()
            plugin.bridge.send.assert_not_called()
            plugin.battle_exit.find_battle.return_value = None
            plugin._restore_lobby(101)
            plugin.bridge.send.assert_called_once_with('rpg', 'leaveRpgTeam', [], ANY)
            self.assertTrue(plugin.restore_pending)
            plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
            plugin._restore_lobby(102)
        self.assertFalse(plugin.restore_pending)
        self.assertEqual(plugin.session.status, '已停止，已返回冒险大厅')

    def test_worker_completes_deferred_f12_return_before_detaching(self):
        plugin = self.loading_plugin()
        plugin.session.phase = 'exiting'
        plugin.session.pending = ('return_to_lobby', 120)
        plugin.stop_without_return_requested = True
        plugin.stop_event.set()  # F12 could not acquire a busy room lock.
        plugin.bridge.close = Mock()
        plugin.recovery.close = Mock()
        plugin.tick = Mock()

        def restored(_now):
            self.assertTrue(plugin.restore_pending)
            plugin.bridge.close.assert_not_called()
            plugin.restore_pending = False
            plugin.session.status = '已停止，已返回冒险大厅'
            plugin.closed.set()

        plugin._restore_lobby = Mock(side_effect=restored)
        plugin.run()
        plugin._restore_lobby.assert_called_once()
        plugin.tick.assert_not_called()
        plugin.bridge.close.assert_called_once()

    def test_timeout_dispatches_native_return_once_then_waits_for_confirmed_exit(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.bridge.rpg_socket = 'rpg'
        plugin.bridge.send = Mock()
        plugin.battle_exit = Mock()
        plugin.battle_exit.request.return_value = 18
        plugin.battle_exit.poll.return_value = False
        plugin.tick(420)
        plugin.tick(421)
        plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
        plugin.bridge.send.assert_not_called()
        plugin.session.receive({'functionName': 'callbackRpgUserChangeInGameServer', 'parameters': [False]})
        plugin.battle_exit.poll.return_value = True
        plugin.tick(422)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertNotIn('leaveRpgTeam', [call.args[1] for call in plugin.bridge.send.call_args_list])

    def test_exit_timeout_keeps_waiting_for_the_bound_battle(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.battle_exit = Mock()
        plugin.tick(420)
        plugin.tick(451)
        self.assertTrue(plugin.session.running)
        self.assertEqual(plugin.session.phase, 'exiting')
        plugin.battle_exit.recover_stuck_return.assert_called_once()

    def test_delayed_battle_process_creation_never_synthesizes_lobby_return(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.bridge.send = Mock()
        plugin.battle_exit = Mock(process=None, close_process=None)
        plugin.battle_exit.request.return_value = None
        plugin.tick(420)
        self.assertEqual(plugin.session.phase, 'exiting')
        self.assertFalse(plugin.session.returned)
        plugin.tick(421)
        self.assertEqual(plugin.battle_exit.request.call_count, 2)
        plugin.bridge.send.assert_not_called()

    def test_early_process_end_is_checked_before_watch_discards_the_bound_process(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.bridge.rpg_socket = 'rpg'
        plugin.bridge.send = Mock()
        plugin.battle_exit = Mock(process=Mock())
        plugin.battle_exit.poll.return_value = True
        plugin.tick(10)
        self.assertIsNone(plugin.snapshot()['remaining_seconds'])
        plugin.battle_exit.watch.assert_not_called()
        plugin.battle_exit.request.assert_not_called()
        plugin.battle_exit.close.assert_called_once_with()
        plugin.bridge.send.assert_not_called()
        self.assertEqual(plugin.session.phase, 'idle')

    def test_duration_timeout_does_not_wait_for_another_roster_observation(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.entered_at = 0
        plugin.bridge.session = Mock()
        plugin.bridge.pid = 17
        plugin.bridge.rpg_socket = 'rpg'
        plugin.bridge.send = Mock()
        plugin.battle_exit = Mock(process=Mock())
        plugin.battle_exit.poll.side_effect = [False, True]
        plugin.tick(420)
        plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
        plugin.battle_exit.watch.assert_not_called()
        plugin.bridge.send.assert_not_called()

    def _tick_with_game_clock(self, plugin, now):
        plugin.tick(now)
        probe = plugin._stay_clock_probe.thread
        probe.join(2)
        self.assertFalse(probe.is_alive())
        plugin.tick(now)

    def test_wave_progress_logs_changes_and_restarts_the_count_for_a_new_visit(self):
        plugin = self.loading_plugin()
        session = plugin.session
        session.joined_room = session.target
        session.room_visits[session.target['roomId']] = 1
        session.battle_loaded = True
        session.clock = Mock()
        plugin.battle_exit.process = Mock(pid=23)
        plugin.battle_exit.find_battle.return_value = 23
        plugin.battle_exit.poll.return_value = False
        plugin._network_failure = Mock(return_value=True)
        plugin.on_message = Mock()
        reader = SimpleNamespace(pid=23, read_rift_battle_state=lambda: (101, (None, 2)))
        late_started, release = threading.Event(), threading.Event()
        waves = iter(((2, 5), (2, 5), (2, 5), (3, 5), None, (1, 5), (3, 5)))

        def read_wave(_reader):
            wave = next(waves)
            if wave == (1, 5):
                late_started.set()
                release.wait(3)
            return wave

        with (patch('macroflow.execution.memory_plugin.plugin',
                    SimpleNamespace(SSJJReader=lambda: nullcontext(reader))),
              patch('macroflow.execution.adventure_plugin.read_adventure_wave',
                    side_effect=read_wave),
              patch('macroflow.execution.adventure_plugin.time.monotonic') as clock):
            def poll(now):
                clock.return_value = session.clock.return_value = now
                plugin.tick(now)
                plugin._wave_probe.thread.join(2)
                self.assertFalse(plugin._wave_probe.thread.is_alive())
                plugin.tick(now)

            poll(100)
            self.assertEqual(plugin.snapshot()['wave_progress'], '冒险波次 2/5')
            poll(101)
            plugin.set_paused(True)
            clock.return_value = 111
            plugin.set_paused(False)
            poll(111)
            poll(112)
            self.assertEqual(plugin.snapshot()['wave_progress'], '冒险波次 3/5')
            poll(115)
            self.assertIsNone(plugin.snapshot()['wave_progress'])
            try:
                clock.return_value = session.clock.return_value = 116
                plugin.tick(116)
                self.assertTrue(late_started.wait(2))
                session.entered_at = 116
                session.room_visits[session.target['roomId']] += 1
                self.assertIsNone(plugin.snapshot()['wave_progress'])
            finally:
                release.set()
                plugin._wave_probe.thread.join(3)
            poll(117)
        self.assertEqual(plugin.on_message.call_args_list,
                         [call('冒险波次 2/5'), call('冒险波次 3/5'), call('冒险波次 3/5')])

    def test_room_stay_uses_the_confirmed_battle_countdown_minus_one_minute(self):
        plugin = self.loading_plugin()
        session = plugin.session
        session.stay_seconds = 8 * 60
        session.joined_room = session.target
        session.battle_loaded = True
        session.clock = Mock()
        plugin.battle_exit.process = Mock(pid=23)
        plugin.battle_exit.find_battle.return_value = 23
        plugin.battle_exit.poll.return_value = False
        plugin._network_failure = Mock(return_value=True)
        reader = SimpleNamespace(pid=23, read_rift_battle_state=Mock(side_effect=(
            (101, (110, 2)), (101, (105, 2)), (101, (60, 2)),
        )))
        with patch('macroflow.execution.memory_plugin.plugin',
                   SimpleNamespace(SSJJReader=lambda: nullcontext(reader))):
            for now, expected_remaining in ((100, 50), (105, 45)):
                with self.subTest(now=now):
                    session.clock.return_value = now
                    self._tick_with_game_clock(plugin, now)
                    self.assertEqual(plugin.snapshot()['remaining_seconds'], expected_remaining)
                    self.assertEqual(plugin.snapshot()['stay_minutes'], 8)
                    plugin.battle_exit.request.assert_not_called()
            session.clock.return_value = 150
            self._tick_with_game_clock(plugin, 150)
        plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
        self.assertEqual(session.phase, 'exiting')
        plugin.bridge.send.assert_not_called()

    def test_unverified_battle_timer_keeps_configured_stay_and_does_not_probe_loading(self):
        plugin = self.loading_plugin()
        session = plugin.session
        session.joined_room = session.target
        session.clock = Mock(return_value=100)
        plugin.battle_exit.process = Mock(pid=23)
        plugin.battle_exit.find_battle.return_value = 23
        plugin.battle_exit.poll.return_value = False
        plugin._network_failure = Mock(return_value=True)
        reader = SimpleNamespace(pid=99, read_rift_battle_state=Mock(return_value=(101, (5, 2))))
        open_reader = Mock(side_effect=lambda: nullcontext(reader))
        with (patch('macroflow.execution.memory_plugin.plugin', SimpleNamespace(SSJJReader=open_reader)),
              patch.object(plugin, '_read_adventure_wave')):
            plugin.tick(99)
            open_reader.assert_not_called()
            session.battle_loaded = True
            self._tick_with_game_clock(plugin, 100)
        open_reader.assert_called_once_with()
        reader.read_rift_battle_state.assert_not_called()
        plugin.battle_exit.request.assert_not_called()
        self.assertEqual(plugin.snapshot()['remaining_seconds'], 320)

    def test_resuming_reads_the_game_clock_again_before_requesting_return(self):
        plugin = self.loading_plugin()
        session = plugin.session
        session.joined_room = session.target
        session.battle_loaded = True
        session.clock = Mock(return_value=100)
        plugin.battle_exit.process = Mock(pid=23)
        plugin.battle_exit.find_battle.return_value = 23
        plugin.battle_exit.poll.return_value = False
        plugin._network_failure = Mock(return_value=True)
        reader = SimpleNamespace(pid=23, read_rift_battle_state=Mock(side_effect=(
            (101, (90, 2)), (101, (0, 2)),
        )))
        with (patch('macroflow.execution.memory_plugin.plugin',
                    SimpleNamespace(SSJJReader=lambda: nullcontext(reader))),
              patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=100) as clock):
            self._tick_with_game_clock(plugin, 100)
            plugin.set_paused(True)
            clock.return_value = 200
            plugin.tick(199)
            self.assertEqual(reader.read_rift_battle_state.call_count, 1)
            plugin.battle_exit.request.assert_not_called()
            plugin.set_paused(False)
            self.assertEqual(session.entered_at, 100)
            session.clock.return_value = 200
            self._tick_with_game_clock(plugin, 200)
        self.assertEqual(reader.read_rift_battle_state.call_count, 2)
        plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)

    def test_game_clock_is_rechecked_after_process_lookup_before_returning(self):
        for lookup_finished_at in (101, 105):
            with self.subTest(lookup_finished_at=lookup_finished_at):
                plugin = self.loading_plugin()
                session = plugin.session
                session.joined_room = session.target
                session.battle_loaded = True
                session.clock = Mock(return_value=100)
                plugin.battle_exit.process = Mock(pid=23)
                plugin.battle_exit.poll.return_value = False
                plugin._network_failure = Mock(return_value=True)

                def find_battle(_):
                    session.clock.return_value = lookup_finished_at
                    return 23

                plugin.battle_exit.find_battle.side_effect = find_battle
                reader = SimpleNamespace(pid=23, read_rift_battle_state=lambda: (101, (0, 2)))
                with patch('macroflow.execution.memory_plugin.plugin',
                           SimpleNamespace(SSJJReader=lambda: nullcontext(reader))):
                    self._tick_with_game_clock(plugin, 100)
                if lookup_finished_at == 101:
                    plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
                    self.assertEqual(plugin.last_exit_probe, 101)
                    self.assertEqual(session.pending, ('return_to_lobby', 131))
                else:
                    plugin.battle_exit.request.assert_not_called()
                    self.assertEqual(session.phase, 'occupied')

    def test_blocked_game_clock_cannot_hold_the_tick_or_the_cap_and_stop(self):
        for manual_stop in (False, True):
            with self.subTest(manual_stop=manual_stop):
                plugin = self.loading_plugin()
                plugin.session.stay_seconds = 480
                plugin.session.joined_room = plugin.session.target
                plugin.session.battle_loaded = True
                plugin.battle_exit.process = Mock(pid=23)
                plugin.battle_exit.find_battle.return_value = 23
                plugin.battle_exit.poll.return_value = False
                plugin._network_failure = Mock(return_value=True)
                entered, release = threading.Event(), threading.Event()

                def read():
                    entered.set()
                    release.wait(3)
                    return 101, (100, 2)

                reader = SimpleNamespace(pid=23, read_rift_battle_state=Mock(side_effect=read))
                open_reader = Mock(side_effect=lambda: nullcontext(reader))
                with (patch('macroflow.execution.memory_plugin.plugin', SimpleNamespace(SSJJReader=open_reader)),
                      patch.object(plugin, '_read_adventure_wave')):
                    tick = threading.Thread(target=plugin.tick, args=(478,), daemon=True)
                    try:
                        tick.start()
                        self.assertTrue(entered.wait(2))
                        tick.join(.25)
                        self.assertFalse(tick.is_alive(), 'the optional read held the automation tick')
                        plugin.tick(479)
                        open_reader.assert_called_once_with()
                        plugin.battle_exit.find_battle.assert_not_called()
                        if manual_stop:
                            plugin.stop_event.set()
                        plugin.tick(480)
                        if manual_stop:
                            plugin.battle_exit.request.assert_not_called()
                        else:
                            plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
                    finally:
                        release.set()
                        tick.join(3)
                        if plugin._stay_clock_probe is not None:
                            plugin._stay_clock_probe.thread.join(3)

    def test_late_game_clock_cannot_be_applied_to_a_replacement_room(self):
        plugin = self.loading_plugin()
        session = plugin.session
        session.joined_room = session.target
        session.battle_loaded = True
        session.clock = Mock(return_value=100)
        plugin.battle_exit.process = Mock(pid=23)
        plugin.battle_exit.find_battle.return_value = 23
        plugin.battle_exit.poll.return_value = False
        plugin._network_failure = Mock(return_value=True)
        entered, release = threading.Event(), threading.Event()

        def old_read():
            entered.set()
            release.wait(3)
            return 101, (0, 2)

        old = SimpleNamespace(pid=23, read_rift_battle_state=Mock(side_effect=old_read))
        new = SimpleNamespace(pid=23, read_rift_battle_state=Mock(return_value=(101, (900, 2))))
        open_reader = Mock(side_effect=(nullcontext(old), nullcontext(new)))
        with (patch('macroflow.execution.memory_plugin.plugin', SimpleNamespace(SSJJReader=open_reader)),
              patch.object(plugin, '_read_adventure_wave')):
            try:
                plugin.tick(100)
                self.assertTrue(entered.wait(2))
                session.joined_room = session.target = room('2')
                session.entered_at = 101
                session.clock.return_value = 102
                plugin.tick(102)
                open_reader.assert_called_once_with()
            finally:
                release.set()
                if plugin._stay_clock_probe is not None:
                    plugin._stay_clock_probe.thread.join(3)
            self._tick_with_game_clock(plugin, 102)
        self.assertEqual(open_reader.call_count, 2)
        plugin.battle_exit.request.assert_not_called()
        self.assertEqual(plugin.snapshot()['remaining_seconds'], 419)

    def test_slow_wave_read_does_not_hold_confirmed_game_deadline(self):
        plugin = self.loading_plugin()
        session = plugin.session
        session.joined_room = session.target
        session.battle_loaded = True
        session.clock = Mock(return_value=100)
        plugin.battle_exit.process = Mock(pid=23)
        plugin.battle_exit.find_battle.return_value = 23
        plugin.battle_exit.poll.return_value = False
        plugin._network_failure = Mock(return_value=True)
        wave_started, release = threading.Event(), threading.Event()

        def read_wave(_reader):
            wave_started.set()
            release.wait(3)
            return 2, 5

        reader = SimpleNamespace(pid=23, read_rift_battle_state=Mock(
            side_effect=lambda: (101, (163 - session.clock(), 2))))
        with (patch('macroflow.execution.memory_plugin.plugin',
                    SimpleNamespace(SSJJReader=lambda: nullcontext(reader))),
              patch('macroflow.execution.adventure_plugin.read_adventure_wave', side_effect=read_wave) as read_progress):
            try:
                plugin.tick(100)
                self.assertTrue(wave_started.wait(2))
                for now in range(100, 104):
                    session.clock.return_value = now
                    plugin.tick(now)
                    if plugin._stay_clock_probe is not None:
                        plugin._stay_clock_probe.thread.join(.1)
                    if not plugin.battle_exit.request.called:
                        plugin.tick(now)
                plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
                self.assertEqual(plugin.last_exit_probe, 103)
                self.assertGreaterEqual(reader.read_rift_battle_state.call_count, 3)
                read_progress.assert_called_once_with(reader)
                self.assertEqual(session.phase, 'exiting')
            finally:
                release.set()
                for probe in (plugin._stay_clock_probe, getattr(plugin, '_wave_probe', None)):
                    if probe is not None:
                        probe.thread.join(3)


    def test_start_preserves_desktop_choice_and_rejects_a_non_boolean(self):
        invalid = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with self.assertRaises(ValueError):
            invalid.start([1], private_desktop='yes')
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], private_desktop=True)
        self.assertTrue(plugin.private_desktop)
        plugin.stop()
        with patch('threading.Thread'):
            plugin.start([1])
        self.assertFalse(plugin.private_desktop)

    def test_private_desktop_setting_defaults_off_and_round_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'rooms.json'
            self.assertFalse(load_selection([1], path)[7])
            save_selection([1], [1], path, private_desktop=True)
            self.assertTrue(load_selection([1], path)[7])
            with self.assertRaises(ValueError):
                save_selection([1], [1], path, private_desktop='yes')

    def test_switching_servers_during_a_battle_waits_then_restarts_only_after_it_ends(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], server_id=1)
        plugin.recovery.bind = Mock(side_effect=lambda pid: setattr(plugin.recovery, 'server_id', 12))
        plugin.recovery.platform_supported = True
        candidate = plugin.restart_requested
        lobby = [SimpleNamespace(pid=17, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]
        with patch('psutil.process_iter', return_value=lobby), \
                patch.object(plugin, '_battle_in_progress', return_value=True), \
                patch.object(plugin, '_restart_game') as restart:
            plugin._begin_start(candidate)
            plugin._begin_start(candidate)
        restart.assert_not_called()
        self.assertIs(plugin.restart_requested, candidate)
        self.assertIn('战斗中', plugin.session.status)
        plugin.last_battle_probe = -1e9
        with patch('psutil.process_iter', return_value=lobby), \
                patch.object(plugin, '_battle_in_progress', return_value=False), \
                patch.object(plugin, '_restart_game') as restart:
            plugin._begin_start(candidate)
        restart.assert_called_once()
        self.assertFalse(plugin.battle_waiting)

    def test_other_server_lobby_is_restarted_only_to_select_the_target_server(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], server_id=1)
        plugin.recovery.bind = Mock(side_effect=lambda pid: setattr(plugin.recovery, 'server_id', 12))
        plugin.recovery.platform_supported = True
        with patch('psutil.process_iter', return_value=[SimpleNamespace(pid=17, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]), \
                patch.object(plugin, '_battle_in_progress', return_value=False), \
                patch.object(plugin, '_restart_game') as restart, \
                patch('macroflow.execution.adventure_bridge.AdventureBridge.connect') as connect:
            plugin._begin_start(plugin.restart_requested)
        restart.assert_called_once()
        connect.assert_not_called()

    def test_running_client_without_lobby_waits_instead_of_restarting(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.recovery.in_background = Mock(return_value=True)
        plugin.login_cache = Mock()
        plugin.login_cache.configured_directory.return_value = Path('E:/Game')
        with patch('threading.Thread'):
            plugin.start([1])
        client = Mock()
        client.name.return_value = 'MicroClient.exe'
        with patch('psutil.process_iter', return_value=[]), patch.object(plugin.recovery, 'configure'), \
                patch.object(plugin.recovery, 'starting_clients', return_value=[client]), \
                patch.object(plugin.recovery, 'bind_starting_client') as bind, \
                patch.object(plugin.recovery, 'launch') as launch, \
                patch.object(plugin, '_restart_game') as restart:
            plugin._begin_start(plugin.restart_requested)
        bind.assert_called_once_with(client)
        launch.assert_not_called()
        restart.assert_not_called()
        self.assertIsNone(plugin.restart_requested)
        self.assertTrue(plugin.session.running)
        self.assertIn('不会重启游戏', plugin.session.status)

    def test_legacy_afk_setting_does_not_send_a_custody_request(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.recovery = Mock(page='adventure', waiting_until=None, desktop=None)
        plugin.recovery.stalled.return_value = False
        plugin.battle_exit = Mock(process=None)
        plugin.battle_exit.find_battle.return_value = None
        plugin.bridge = Mock(after_restart=False, rpg_authenticated=True,
                             master_socket='master', rpg_socket='rpg', pid=17)
        plugin.bridge.session = Mock()
        plugin.session.start([1])
        plugin.session.player, plugin.session.guild = player(), ''
        plugin.session.rooms, plugin.session.rooms_ready = {'1': room()}, True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            path.write_text(json.dumps({'selected': [1], 'stay_minutes': 9, 'afk': True}), 'utf-8')
            with (patch('macroflow.execution.adventure_plugin.selection_path', return_value=path),
                  patch.object(plugin, '_network_failure', return_value=False),
                  patch.object(plugin, '_observe_page', return_value=False),
                  patch.object(plugin.entry, 'step', return_value=True),
                  patch.object(plugin, '_keep_game_minimized')):
                plugin.tick(100)
            methods = [request.args[1] for request in plugin.bridge.send.call_args_list]
            self.assertNotIn('kingScuffleStartAfk', methods)
            self.assertIn('createMultipleRpgTeam', methods)
            self.assertEqual(plugin.session.stay_seconds, 9 * 60)
            save_selection([1], [1], path, stay_minutes=9)
            self.assertNotIn('afk', json.loads(path.read_text('utf-8')))

    def test_toggle_game_desktop_shows_then_hides_and_reports_its_state(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        desktop = Mock(visible=False)
        plugin.recovery.desktop = desktop
        self.assertIn('已显示游戏界面', plugin.toggle_game_desktop())
        desktop.show.assert_called_once_with()
        desktop.visible = True
        self.assertIn('已隐藏游戏界面', plugin.toggle_game_desktop())
        desktop.hide.assert_called_once_with()
        plugin.recovery.desktop = None
        self.assertIn('当前未使用私有桌面', plugin.toggle_game_desktop())
        plugin.private_desktop = True
        self.assertIn('没有可切换的战斗窗口', plugin.toggle_game_desktop())

    def test_toggle_game_desktop_reports_switch_failure_without_raising(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        desktop = Mock(visible=False)
        desktop.show.side_effect = RuntimeError('无法切换游戏界面显示；请检查桌面权限后重试')
        plugin.recovery.desktop = desktop
        self.assertIn('桌面权限', plugin.toggle_game_desktop())

    def test_f12_pressed_on_the_shown_game_desktop_stops_the_farm(self):
        request_stop = Mock()
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()), on_stop_request=request_stop)
        plugin.session.start([1])
        plugin.recovery.desktop = Mock(f12_requested=True)
        with patch.object(plugin, 'stop') as stop:
            plugin._poll_display_events()
        request_stop.assert_called_once_with()
        stop.assert_called_once_with()
        self.assertFalse(plugin.recovery.desktop.f12_requested)
        self.assertIn('F12 停止', plugin.session.status)
        plugin.recovery.desktop = None
        plugin._poll_display_events()

    def test_snapshot_exposes_game_visibility_without_afk_progress(self):
        plugin = self.loading_plugin()
        plugin.recovery.desktop = Mock(visible=True)
        state = plugin.snapshot()
        self.assertTrue(state['game_visible'])
        self.assertNotIn('afk', state)
        self.assertNotIn('afk_status', state)
        self.assertIn('settlement', state)


if __name__ == '__main__':
    unittest.main()
