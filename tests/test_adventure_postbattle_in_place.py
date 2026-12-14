import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import AdventureBridge, GameRuntimeFailure, LobbyDetachPending, SendContextChanged
from macroflow.execution.adventure_plugin import AdventureRoomPlugin, refresh_interval
from macroflow.execution.adventure_protocol import FrameStream
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.test_adventure_rooms import catalog, player, room


class AdventurePostbattleInPlaceTests(unittest.TestCase):
    def setUp(self):
        self.plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        self.plugin.room_only = True
        self.plugin.stall_seconds = 20
        self.plugin._refresh_config = Mock()
        self.plugin._observe_page = Mock(return_value=False)
        self.plugin.recovery.lobby = Mock(pid=17, **{'create_time.return_value': 42.,
                                                    'is_running.return_value': True})
        self.plugin.battle_exit = Mock(process=None, close_process=None,
                                       **{'find_battle.return_value': None})
        self.plugin.network_entry._capture = Mock(return_value=None)
        self.session = self.plugin.session
        self.session.start([1])
        self.bridge = self.plugin.bridge = self.plugin._make_bridge(self.session)
        self.bridge.pid, self.bridge._process_identity = 17, (17, 42.)
        self.bridge.session, self.bridge.script = object(), Mock()
        self.bridge.master_socket, self.bridge.rpg_socket = 'master', 'rpg'
        self.bridge.socket_tokens.update(master=3, rpg=4)
        self.bridge.rpg_authenticated = True
        self.bridge.read_receipt_grace_seconds = 0
        self.bridge._network_failure = Mock()
        self.bridge.close = Mock()
        self.plugin.entry.step = Mock(return_value=True)
        self.plugin.on_message = Mock()
        self.clock = self.enterContext(patch('macroflow.execution.adventure_plugin.time.monotonic',
                                            return_value=100.0))
        self.session.clock = self.clock
        self.enterContext(patch('macroflow.execution.adventure_bridge.SEND_RECEIPT_SECONDS', 0))
        self.requests = []
        self.held_receipt = None
        self.drop_next_receipt = False
        self.bridge.script.post.side_effect = self.on_post
        self.session.identity, self.session.report_shard = 7, (1, 2)
        self.observe_account()
        self.observe('rpg', 'callbackGetRpgRoomList', [[room('11')]])
        self.session.phase = 'exiting'
        self.session.confirm_exit_process()

    def on_post(self, message):
        if message['type'] != 'send_packet':
            return
        decoded, = FrameStream().feed(bytes(message['bytes']))
        self.requests.append(decoded['functionName'])
        receipt_id = message['request_id']
        if self.drop_next_receipt:
            self.held_receipt = receipt_id
            self.drop_next_receipt = False
        else:
            self.receipt(receipt_id, 'sent')

    def receipt(self, request_id, outcome):
        self.bridge._on_script_message({'type': 'send', 'payload': {
            'kind': 'send_result', 'request_id': request_id, 'outcome': outcome,
        }}, None, source_script=self.bridge.script)

    def observe(self, socket, name, values):
        self.bridge.observe(socket, 'in', {'functionName': name, 'parameters': values},
                            2000 if socket == 'master' else 2400)

    def observe_account(self, uid=111):
        self.observe('master', 'callbackGetClientRpgUserInfo', [{'rpgBean': dict(player(), uid=uid)}])

    def tick(self, now):
        self.clock.return_value = now
        self.plugin.tick(now)

    def test_late_exact_receipt_allows_in_place_refresh_without_changing_identity(self):
        self.drop_next_receipt = True
        self.tick(100)
        self.bridge.close.assert_not_called()
        self.assertTrue(self.session.running)
        self.assertEqual(self.session._known_account()[:2], (7, (1, 2)))
        self.assertFalse(self.bridge.transport_usable)
        self.assertIn('本地发送回执超时', str(self.plugin.on_message.call_args_list))
        self.tick(101)
        self.assertEqual(self.requests, ['getClientRpgUserInfo'])
        self.receipt(self.held_receipt + 1, 'sent')
        self.tick(102)
        self.assertEqual(self.requests, ['getClientRpgUserInfo'])
        self.receipt(self.held_receipt, 'sent')
        self.tick(103)
        self.assertTrue(self.bridge.transport_usable)
        self.observe_account()
        self.observe('rpg', 'callbackAddRpgRoom', [room('22')])
        self.tick(104)
        self.assertIsNone(self.session.next_request(104))
        self.observe('rpg', 'callbackGetRpgRoomList', [[room('22')]])
        self.tick(105)
        self.assertIsNone(self.session.next_request(105))
        self.observe('master', 'onGetTeamInfo', [None])
        self.tick(106)
        request = self.session.next_request(107)
        self.assertIsNotNone(request)
        self.assertEqual(self.session.target['roomId'], '22')
        self.assertEqual(self.session._known_account(), (7, (1, 2), 111))

    def test_only_the_rpg_channel_is_replaced_after_return(self):
        self.bridge.socket_closed('rpg')
        self.bridge._network_failure.assert_not_called()
        self.bridge.close.assert_not_called()
        self.assertEqual(self.session._known_account()[:2], (7, (1, 2)))
        self.bridge.probe_rpg = Mock(return_value=False)
        self.bridge.enter_adventure = Mock()
        self.tick(101)
        self.bridge.enter_adventure.assert_called_once()
        self.bridge.socket_tokens['rpg'] = 5
        self.observe('rpg', 'callbackEnterRpgServerSuccess', [False])
        self.observe_account()
        self.observe('master', 'onGetTeamInfo', [None])
        self.observe('rpg', 'callbackGetRpgRoomList', [[room('22')]])
        self.tick(102)
        self.assertIsNotNone(self.session.next_request(103))
        self.assertEqual(self.session.target['roomId'], '22')
        self.assertEqual(self.session._known_account(), (7, (1, 2), 111))
        self.bridge.close.assert_not_called()

    def replacement_bridge(self):
        replacement = AdventureBridge(self.session)
        replacement.pid, replacement._process_identity = 17, (17, 42.)
        replacement.session, replacement.script = object(), Mock()
        replacement.master_socket, replacement.rpg_socket = 'fresh-master', 'fresh-rpg'
        replacement.socket_tokens.update({'fresh-master': 30, 'fresh-rpg': 40})
        replacement.rpg_authenticated = True
        replacement.connect = Mock()
        replacement.send = Mock()
        return replacement

    def test_local_receipt_timeout_reattaches_once_and_requires_fresh_server_state(self):
        self.drop_next_receipt = True
        self.tick(100)
        self.tick(119)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        del self.bridge.close
        self.bridge._detach_retired_session = Mock()
        replacement = self.replacement_bridge()
        with patch.object(self.plugin, '_make_bridge', return_value=replacement) as factory:
            self.tick(120)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            self.assertIs(self.plugin.bridge, replacement)
            replacement.connect.assert_called_once_with(17, expected_identity=(17, 42.))
            self.assertIsNone(self.session.next_request(121))
            self.clock.return_value = 121
            replacement.observe('fresh-master', 'in', {'functionName': 'callBackLoginSuccess', 'parameters': [
                {'characterId': 7, 'loginId': 1, 'operatorId': 2}]}, 2000)
            replacement.observe('fresh-master', 'in', {'functionName': 'callbackGetClientRpgUserInfo',
                'parameters': [{'rpgBean': dict(player(), uid=111)}]}, 2000)
            replacement.observe('fresh-master', 'in', {'functionName': 'onGetTeamInfo', 'parameters': [None]}, 2000)
            replacement.observe('fresh-rpg', 'in', {'functionName': 'callbackGetRpgRoomList',
                'parameters': [[room('22')]]}, 2400)
            self.tick(121)
            self.assertTrue(self.session.postbattle_refresh_complete)
            self.assertIsNone(self.plugin._postbattle_resync_until)
            factory.assert_called_once_with(self.session)
        self.bridge._detach_retired_session.assert_called_once()
        self.assertFalse(self.bridge.transport_usable)
        self.assertEqual(self.requests, ['getClientRpgUserInfo'])

    def test_no_account_reply_has_its_own_workflow_replay_reason(self):
        self.tick(100)
        with patch.object(self.plugin, '_reattach_postbattle_bridge', return_value=False):
            self.tick(120)
        self.assertIn('账号资料未回', self.plugin.workflow_restart_reason)
        self.assertNotIn('本地发送回执超时', self.plugin.workflow_restart_reason)

    def test_partial_room_deltas_keep_fast_polling_until_the_complete_list_arrives(self):
        self.plugin.stall_seconds = 60
        self.tick(100)
        self.observe_account()
        self.observe('master', 'onGetTeamInfo', [None])
        self.observe('rpg', 'callbackAddRpgRoom', [room('22')])
        self.tick(121)
        self.assertTrue(self.session.rooms_ready)
        self.assertTrue(self.session.join_sync_pending)
        self.assertEqual(refresh_interval(self.session, 124), 3)
        before = self.requests.count('getRpgRoomList')
        self.tick(124)
        self.assertEqual(self.requests.count('getRpgRoomList'), before + 1)
        self.assertIsNone(self.session.next_request(124))

    def test_complete_verified_refresh_at_deadline_continues_in_place(self):
        self.tick(100)
        self.observe_account()
        self.observe('master', 'onGetTeamInfo', [None])
        self.observe('rpg', 'callbackGetRpgRoomList', [[room('22')]])
        self.tick(120)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertTrue(self.session.postbattle_refresh_complete)
        self.assertIsNone(self.plugin._postbattle_resync_until)
        self.bridge.close.assert_not_called()

    def test_last_native_receipt_at_deadline_completes_without_detaching(self):
        self.drop_next_receipt = True
        self.tick(100)
        self.observe_account()
        self.observe('master', 'onGetTeamInfo', [None])
        self.observe('rpg', 'callbackGetRpgRoomList', [[room('22')]])
        self.receipt(self.held_receipt, 'sent')
        with patch.object(self.plugin, '_make_bridge') as factory:
            self.tick(120)
        self.assertTrue(self.session.postbattle_refresh_complete)
        self.assertTrue(self.bridge.transport_usable)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        factory.assert_not_called()
        self.bridge.close.assert_not_called()

    def test_non_read_uncertainty_at_deadline_stays_on_failure_path(self):
        self.tick(100)
        self.bridge._uncertain_script = self.bridge.script
        with patch.object(self.plugin, '_make_bridge') as factory:
            self.tick(120)
        self.assertIsNotNone(self.plugin.workflow_restart_reason)
        self.assertIn('发送结果未知', self.plugin.workflow_restart_reason)
        factory.assert_not_called()
        self.bridge.close.assert_not_called()

    def test_timeout_with_partial_rooms_reattaches_outside_bridge_and_session_locks(self):
        self.tick(100)
        self.observe_account()
        self.observe('master', 'onGetTeamInfo', [None])
        self.observe('rpg', 'callbackAddRpgRoom', [room('22')])
        replacement = self.replacement_bridge()
        def make_replacement(_session):
            self.assertFalse(self.bridge.lock._is_owned())
            self.assertFalse(self.session.lock._is_owned())
            return replacement
        with patch.object(self.plugin, '_make_bridge', side_effect=make_replacement) as factory:
            self.tick(120)
            self.assertIs(self.plugin.bridge, replacement)
            self.assertIsNone(self.plugin._postbattle_in_place)
            replacement.observe('fresh-master', 'in', {'functionName': 'callBackLoginSuccess', 'parameters': [
                {'characterId': 7, 'loginId': 1, 'operatorId': 2}]}, 2000)
            replacement.observe('fresh-master', 'in', {'functionName': 'callbackGetClientRpgUserInfo',
                'parameters': [{'rpgBean': dict(player(), uid=111)}]}, 2000)
            self.clock.return_value = 140
            with self.assertRaisesRegex(GameRuntimeFailure, '未能同步|账号资料未回'):
                self.plugin._resync_postbattle(140)
            factory.assert_called_once_with(self.session)

    def test_timeout_fallback_identifies_the_missing_complete_room_list(self):
        self.tick(100)
        self.observe_account()
        self.observe('master', 'onGetTeamInfo', [None])
        self.observe('rpg', 'callbackAddRpgRoom', [room('22')])
        with patch.object(self.plugin, '_reattach_postbattle_bridge', return_value=False):
            self.tick(120)
        self.assertIn('完整房间列表', self.plugin.workflow_restart_reason)
        self.assertNotIn('战队', self.plugin.workflow_restart_reason)

    def test_unknown_native_result_at_deadline_does_not_allow_reattachment(self):
        self.drop_next_receipt = True
        self.tick(100)
        self.receipt(self.held_receipt, 'unknown')
        with patch.object(self.plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(120)
        factory.assert_not_called()
        self.bridge.close.assert_not_called()

    def test_unknown_result_arriving_during_reattach_probe_stays_fenced(self):
        self.drop_next_receipt = True
        self.tick(100)
        del self.bridge.close
        self.bridge._detach_retired_session = Mock()
        probes = []
        def unknown_during_second_probe(_pid):
            probes.append(None)
            if len(probes) == 2:
                self.receipt(self.held_receipt, 'unknown')
        self.plugin.battle_exit.find_battle.side_effect = unknown_during_second_probe
        with patch.object(self.plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(120)
        factory.assert_not_called()
        self.bridge._detach_retired_session.assert_not_called()

    def test_expired_recovery_keeps_private_and_mutating_operation_fences(self):
        self.tick(100)
        for condition in ('battle', 'private', 'pending', 'stop'):
            with self.subTest(condition=condition), \
                    patch.object(self.plugin, '_make_bridge') as factory:
                self.session.pending = None
                self.plugin.stop_event.clear()
                self.plugin.workflow_restart_reason = None
                self.plugin.battle_exit.find_battle.return_value = None
                self.plugin._private_battle = None
                if condition == 'battle':
                    self.plugin.battle_exit.find_battle.return_value = object()
                elif condition == 'private':
                    self.plugin._private_battle = Mock(attempt=object())
                    self.plugin._retire_private_battle = Mock(return_value=False)
                elif condition == 'pending':
                    self.session.pending = ('changeRpgTeam', 150)
                else:
                    self.plugin.stop_event.set()
                self.clock.return_value = 120
                self.plugin._resync_postbattle_in_place(self.plugin._postbattle_in_place, 120)
                factory.assert_not_called()
                self.bridge.close.assert_not_called()

    def test_account_change_during_expired_battle_probe_stops_before_detach(self):
        self.tick(100)
        self.plugin.battle_exit.find_battle.side_effect = lambda _pid: self.observe_account(uid=222)
        with patch.object(self.plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(RuntimeError, '账号已变化'):
            self.tick(120)
        factory.assert_not_called()
        self.bridge.close.assert_not_called()

    def test_reattached_complete_refresh_at_deadline_continues_without_second_attach(self):
        self.tick(100)
        replacement = self.replacement_bridge()
        with patch.object(self.plugin, '_make_bridge', return_value=replacement) as factory:
            self.tick(120)
            replacement.observe('fresh-master', 'in', {'functionName': 'callBackLoginSuccess', 'parameters': [
                {'characterId': 7, 'loginId': 1, 'operatorId': 2}]}, 2000)
            replacement.observe('fresh-master', 'in', {'functionName': 'callbackGetClientRpgUserInfo',
                'parameters': [{'rpgBean': dict(player(), uid=111)}]}, 2000)
            replacement.observe('fresh-master', 'in', {'functionName': 'onGetTeamInfo', 'parameters': [None]}, 2000)
            replacement.observe('fresh-rpg', 'in', {'functionName': 'callbackGetRpgRoomList',
                'parameters': [[room('22')]]}, 2400)
            self.tick(140)
        self.assertTrue(self.session.postbattle_refresh_complete)
        self.assertIsNone(self.plugin._postbattle_resync_until)
        factory.assert_called_once_with(self.session)

    def test_postbattle_detach_uses_session_stall_budget(self):
        self.drop_next_receipt = True
        self.tick(100)
        del self.bridge.close
        self.bridge._detach_retired_session = Mock(side_effect=LobbyDetachPending('仍在分离'))
        self.tick(120)
        detach = self.plugin._postbattle_detach
        self.assertIsNotNone(detach)
        self.assertEqual(detach.deadline - detach.started_at, 20)
        self.tick(128)
        self.assertIsNotNone(self.plugin._postbattle_detach)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        with self.assertRaisesRegex(GameRuntimeFailure, '旧大厅会话分离超时'):
            self.tick(140)

    def test_pause_after_expired_receipt_lookup_prevents_detach_and_replay(self):
        self.drop_next_receipt = True
        self.tick(100)
        def pause_during_receipt(_stopped):
            self.plugin.set_paused(True)
            return False
        with patch.object(self.bridge, 'resume_read_receipt', side_effect=pause_during_receipt), \
                patch.object(self.plugin, '_reattach_postbattle_bridge') as reattach:
            self.tick(120)
        reattach.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertTrue(self.plugin.paused)

    def test_pause_after_rejected_reattachment_prevents_fallback_replay(self):
        self.tick(100)
        def pause_before_replay(*_args, **_kwargs):
            self.plugin.set_paused(True)
            return False
        with patch.object(self.plugin, '_reattach_postbattle_bridge', side_effect=pause_before_replay):
            self.tick(120)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertTrue(self.plugin.paused)

    def test_unknown_receipt_while_detach_is_paused_prevents_retirement(self):
        self.drop_next_receipt = True
        self.tick(100)
        del self.bridge.close
        self.bridge._detach_retired_session = Mock()
        def pause_before_detach(message):
            if '等待旧大厅会话分离' in message:
                self.plugin.set_paused(True)
        self.plugin.on_message.side_effect = pause_before_detach
        self.tick(120)
        self.assertTrue(self.plugin.paused)
        self.assertIsNotNone(self.plugin._postbattle_detach)
        self.receipt(self.held_receipt, 'unknown')
        self.plugin.set_paused(False)
        with patch.object(self.plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(121)
        factory.assert_not_called()
        self.bridge._detach_retired_session.assert_not_called()
        self.assertFalse(self.bridge.closed)

    def test_unknown_receipt_during_pending_native_detach_prevents_replacement(self):
        self.drop_next_receipt = True
        self.tick(100)
        original_script = self.bridge.script
        del self.bridge.close
        self.bridge._detach_retired_session = Mock(side_effect=LobbyDetachPending('仍在分离'))
        self.tick(120)
        self.assertTrue(self.bridge.closed)
        self.assertIsNotNone(self.plugin._postbattle_detach)
        self.plugin.set_paused(True)
        self.bridge._on_script_message({'type': 'send', 'payload': {
            'kind': 'send_result', 'request_id': self.held_receipt, 'outcome': 'unknown',
        }}, None, source_script=original_script)
        self.plugin.set_paused(False)
        with patch.object(self.plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(121)
        self.assertEqual(self.bridge._detach_retired_session.call_count, 1)
        factory.assert_not_called()

    def test_unknown_receipt_at_native_detach_completion_prevents_replacement(self):
        self.drop_next_receipt = True
        self.tick(100)
        original_script = self.bridge.script
        del self.bridge.close
        def finish_with_unknown(**_kwargs):
            self.bridge._on_script_message({'type': 'send', 'payload': {
                'kind': 'send_result', 'request_id': self.held_receipt, 'outcome': 'unknown',
            }}, None, source_script=original_script)
        self.bridge._detach_retired_session = Mock(side_effect=finish_with_unknown)
        with patch.object(self.plugin, '_make_bridge') as factory, \
                self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(120)
        factory.assert_not_called()

    def test_sent_receipt_during_pending_native_detach_allows_one_replacement(self):
        self.drop_next_receipt = True
        self.tick(100)
        original_script = self.bridge.script
        del self.bridge.close
        self.bridge._detach_retired_session = Mock(side_effect=[LobbyDetachPending('仍在分离'), None])
        self.tick(120)
        self.bridge._on_script_message({'type': 'send', 'payload': {
            'kind': 'send_result', 'request_id': self.held_receipt, 'outcome': 'sent',
        }}, None, source_script=original_script)
        replacement = self.replacement_bridge()
        with patch.object(self.plugin, '_make_bridge', return_value=replacement) as factory:
            self.tick(121)
        self.assertIs(self.plugin.bridge, replacement)
        replacement.connect.assert_called_once_with(17, expected_identity=(17, 42.))
        factory.assert_called_once_with(self.session)

    def test_unknown_receipt_before_replacement_commit_prevents_attachment(self):
        self.drop_next_receipt = True
        self.tick(100)
        original_script = self.bridge.script
        del self.bridge.close
        self.bridge._detach_retired_session = Mock()
        replacement = self.replacement_bridge()
        def make_replacement(_session):
            self.bridge._on_script_message({'type': 'send', 'payload': {
                'kind': 'send_result', 'request_id': self.held_receipt, 'outcome': 'unknown',
            }}, None, source_script=original_script)
            return replacement
        with patch.object(self.plugin, '_make_bridge', side_effect=make_replacement), \
                self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(120)
        self.assertIs(self.plugin.bridge, self.bridge)
        replacement.connect.assert_not_called()

    def test_unknown_receipt_during_session_reset_prevents_replacement_publication(self):
        self.drop_next_receipt = True
        self.tick(100)
        original_script = self.bridge.script
        del self.bridge.close
        self.bridge._detach_retired_session = Mock()
        replacement = self.replacement_bridge()
        invalidate = self.session.invalidate
        def reset_with_unknown(*args, **kwargs):
            invalidate(*args, **kwargs)
            self.bridge._on_script_message({'type': 'send', 'payload': {
                'kind': 'send_result', 'request_id': self.held_receipt, 'outcome': 'unknown',
            }}, None, source_script=original_script)
        with patch.object(self.session, 'invalidate', side_effect=reset_with_unknown), \
                patch.object(self.plugin, '_make_bridge', return_value=replacement), \
                self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(120)
        self.assertIs(self.plugin.bridge, self.bridge)
        replacement.connect.assert_not_called()

    def test_early_profile_still_waits_for_fresh_team_and_complete_rooms(self):
        self.observe_account()
        self.assertIsNone(self.session.quota_wait_started)
        self.plugin.last_rooms = 99.5
        self.tick(100)
        self.assertEqual(self.requests, ['getTeamInfo', 'getRpgRoomList'])
        self.assertIsNone(self.session.next_request(101))
        self.observe('master', 'onGetTeamInfo', [None])
        self.observe('rpg', 'callbackAddRpgRoom', [room('22')])
        self.tick(101)
        self.assertIsNone(self.session.next_request(101))
        self.observe('rpg', 'callbackGetRpgRoomList', [[room('22')]])
        self.tick(102)
        self.assertTrue(self.session.postbattle_refresh_complete)
        self.assertIsNotNone(self.session.next_request(103))

    def test_uncertain_write_outcome_does_not_unfence_late_read(self):
        self.drop_next_receipt = True
        self.tick(100)
        self.receipt(self.held_receipt, 'unknown')
        with self.assertRaisesRegex(GameRuntimeFailure, '未知发送结果'):
            self.tick(101)
        with self.assertRaises(SendContextChanged):
            self.bridge.send('rpg', 'createRpgTeam', [16], self.plugin.activity_stop)
        self.assertEqual(self.requests, ['getClientRpgUserInfo'])
        self.assertFalse(self.bridge.transport_usable)

    def test_old_master_token_cannot_restore_the_session_even_after_exact_receipt(self):
        self.drop_next_receipt = True
        self.tick(100)
        self.bridge.socket_tokens['master'] = 6
        self.receipt(self.held_receipt, 'sent')
        self.tick(101)
        self.assertIn('账号主连接已变化', self.plugin.workflow_restart_reason)
        self.assertFalse(self.bridge.transport_usable)
        self.assertEqual(self.requests, ['getClientRpgUserInfo'])

    def test_pause_freezes_recovery_and_stop_leaves_no_further_posts(self):
        self.drop_next_receipt = True
        self.tick(100)
        self.clock.return_value = 106
        self.plugin.set_paused(True)
        self.tick(130)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.plugin.set_paused(False)
        self.tick(143)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        posts = self.bridge.script.post.call_count
        self.plugin.stop_event.set()
        self.tick(145)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertEqual(self.bridge.script.post.call_count, posts)

    def test_pause_at_read_dispatch_suppresses_posts_without_waiting_on_session_lock(self):
        original_send = self.bridge.send
        def pause_before_send(*args, **kwargs):
            self.plugin.set_paused(True)
            return original_send(*args, **kwargs)
        with patch.object(self.bridge, 'send', side_effect=pause_before_send):
            self.tick(100)
        self.assertTrue(self.plugin.paused)
        self.assertEqual(self.requests, [])
        self.plugin.set_paused(False)
        self.tick(101)
        self.assertEqual(self.requests, ['getClientRpgUserInfo', 'getTeamInfo', 'getRpgRoomList'])

    def test_channel_entry_does_not_post_after_deadline_crossed_during_page_check(self):
        self.bridge.socket_closed('rpg')
        self.bridge.probe_rpg = Mock(return_value=False)
        def late_page(*_args):
            self.clock.return_value = 121
            return True
        self.plugin.entry.step.side_effect = late_page
        self.observe_account()
        self.observe('master', 'onGetTeamInfo', [None])
        self.tick(101)
        self.assertEqual(self.requests, [])
        self.assertFalse(self.bridge.channel_entry_sent)

    def test_reattached_account_reply_without_identity_has_its_own_reason(self):
        self.observe_account(uid=None)
        self.session.identity = self.session.report_shard = None
        self.plugin._postbattle_resync_until = 120
        self.plugin._postbattle_expected_account = (7, (1, 2), 111)
        with self.assertRaisesRegex(RuntimeError, '账号资料已回.*缺少.*身份'):
            self.plugin._resync_postbattle(120)
