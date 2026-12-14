from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import AdventureBridge, NativeSendUncertain, SendContextChanged
from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_rooms import RoomPolicy
from macroflow.execution import game_network_watch as network
from macroflow.execution.player import MacroPlayer
from tests.helpers.adventure_transport import mock_packet_send
from tests.test_adventure_rooms import catalog, player, room


class AdventureIdleChannelRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        self.plugin.room_only = True
        self.plugin.stall_seconds = 20
        self.plugin._refresh_config = Mock()
        self.plugin.recovery.lobby = Mock(pid=17, **{'create_time.return_value': 42.,
                                                    'is_running.return_value': True,
                                                    'net_connections.return_value': []})
        self.plugin.recovery.client = Mock(pid=12, **{'create_time.return_value': 41.,
                                                      'is_running.return_value': True,
                                                      'children.return_value': []})
        self.plugin.recovery.page = 'adventure'
        self.plugin.battle_exit = Mock(process=None, close_process=None,
                                       **{'find_battle.return_value': None})
        self.plugin.network_entry._capture = Mock(return_value=None)
        self.session = self.plugin.session
        self.session.start([1])
        self.bridge = self.plugin.bridge = self.plugin._make_bridge(self.session)
        self.bridge.pid, self.bridge._process_identity = 17, (17, 42.)
        self.bridge.session, self.bridge.script = object(), object()
        self.bridge.master_socket, self.bridge.rpg_socket = 'master', 'rpg'
        self.bridge.socket_tokens.update(master=3, rpg=4)
        self.bridge.rpg_authenticated = True
        self.bridge.send = Mock()
        self.bridge.probe_rpg = Mock(return_value=False)
        self.bridge.enter_adventure = Mock(return_value=False)
        self.plugin.entry.step = Mock(return_value=False)
        self.observe_account()
        self.bridge.observe('rpg', 'in', {'functionName': 'callbackGetRpgRoomList',
                                          'parameters': [[room('11')]]}, 2400)

        self.watch = network.GameNetworkWatch(MacroPlayer(), lifecycle_lock=self.plugin.lifecycle_lock,
                                              stop_generation=lambda: 0)
        self.addCleanup(self.watch.close)
        self.watch.bind(self.plugin.recovery)
        token = network._active.set(self.watch)
        self.addCleanup(network._active.reset, token)
        self.bridge._network_failure = network.connection_failure_callback(17)
        self.assertIsNotNone(self.bridge._network_failure)
        self.restart = Mock(return_value=True)
        self.clock = self.enterContext(patch('macroflow.execution.adventure_plugin.time.monotonic',
                                            return_value=100.))

    def observe_account(self, *, uid=111):
        self.bridge.observe('master', 'in', {'functionName': 'callbackGetClientRpgUserInfo',
                            'parameters': [{'rpgBean': dict(player(), uid=uid)}]}, 2000)
        self.bridge.observe('master', 'in', {'functionName': 'onGetTeamInfo', 'parameters': [None]}, 2000)

    def tick(self, now):
        self.clock.return_value = now
        self.plugin.tick(now)

    def mutations(self):
        reads = {'getClientRpgUserInfo', 'getTeamInfo', 'getRpgRoomList'}
        return [item.args[1] for item in self.bridge.send.call_args_list if item.args[1] not in reads]

    def reconnect_with_native_entry(self, sender=None):
        self.bridge.script = Mock()
        self.bridge.enter_adventure = AdventureBridge.enter_adventure.__get__(self.bridge)
        self.bridge.socket_closed('rpg')
        self.observe_account()
        self.plugin.entry.step.return_value = True
        return mock_packet_send(self.bridge, sender)

    def test_idle_close_recovers_in_workflow_using_fresh_account_and_room_list(self):
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.watch.checkpoint(room_restart=self.restart)
        self.restart.assert_not_called()
        self.assertFalse(self.session.rooms_ready)
        self.assertIsNone(self.session.player)
        self.tick(101)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertEqual(self.mutations(), [])

        self.bridge.socket_tokens['rpg'] = 5  # Native handles may be reused for a new connection.
        self.bridge.observe('rpg', 'in', {'functionName': 'callbackEnterRpgServerSuccess',
                                          'parameters': [False]}, 2400)
        self.bridge.observe('rpg', 'in', {'functionName': 'callbackGetRpgRoomList',
                                          'parameters': [[room('22')]]}, 2400)
        self.tick(102)
        self.assertEqual(self.mutations(), [])
        self.observe_account()
        self.tick(103)
        self.tick(104)
        self.assertEqual(self.mutations(), ['createMultipleRpgTeam'])
        self.assertEqual(self.session.target['roomId'], '22')
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_idle_channel_never_refreshes_the_recovery_deadline_on_another_close(self):
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.tick(101)
        self.clock.return_value = 112
        self.bridge.socket_tokens['new'] = 5
        self.bridge.observe('new', 'in', {'functionName': 'callbackEnterRpgServerSuccess',
                                          'parameters': [False]}, 2400)
        self.bridge.socket_closed('new')
        self.assertEqual(self.watch.failure, '')
        self.tick(119.9)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.tick(120)
        self.assertIn('20 秒', self.plugin.workflow_restart_reason or '')
        self.assertEqual(self.mutations(), [])

    def test_join_in_flight_channel_replace_waits_in_worker_instead_of_global_restart(self):
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', 105)
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.watch.checkpoint(room_restart=self.restart)
        self.restart.assert_not_called()
        self.assertEqual(self.session.pending[0], 'joinRpgRoom')
        self.assertTrue(self.session.running)
        self.assertIsNotNone(self.plugin._rpg_channel_grace)
        self.assertIn('保留当前进房', self.session.status)
        self.tick(101)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertFalse(self.restart.called)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.session.pending[0], 'joinRpgRoom')
        self.assertTrue(self.session.running)
        self.bridge.socket_tokens['rpg2'] = 5
        self.bridge.observe('rpg2', 'in', {'functionName': 'callbackGetRpgRoomList',
                                          'parameters': [[room('22')]]}, 2400)
        self.tick(102)
        self.assertIsNone(self.plugin._rpg_channel_grace)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertTrue(self.session.running)
        self.assertEqual(self.session.pending[0], 'joinRpgRoom')

    def test_channel_grace_expiry_restarts_once_without_resending_join(self):
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', 105)
        self.bridge.socket_closed('rpg')
        self.tick(119.9)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.tick(120)
        self.assertIn('冒险频道断开后 20 秒未恢复', self.plugin.workflow_restart_reason or '')
        self.assertEqual(self.session.pending[0], 'joinRpgRoom')
        self.assertEqual(self.mutations(), [])

    def test_repeated_channel_close_does_not_extend_grace_deadline(self):
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', 105)
        self.bridge.socket_closed('rpg')
        deadline = self.plugin._rpg_channel_grace.deadline
        self.bridge.socket_tokens['rpg2'] = 5
        self.bridge.observe('rpg2', 'in', {'functionName': 'callbackGetRpgRoomList',
                                          'parameters': [[room('22')]]}, 2400)
        self.clock.return_value = 110
        self.bridge.socket_closed('rpg2')
        self.assertEqual(self.plugin._rpg_channel_grace.deadline, deadline)
        self.assertEqual(self.watch.failure, '')
        self.tick(119.9)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.tick(120)
        self.assertIsNotNone(self.plugin.workflow_restart_reason)
        self.assertEqual(self.mutations(), [])

    def test_loading_room_channel_replace_keeps_joined_progress(self):
        self.session.phase = 'occupied'
        self.session.pending = None
        self.session.entered_at = 105
        self.session.battle_loaded = False
        self.session.joined_room = self.session.target = room('11')
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.assertIn('保留当前进房', self.session.status)
        self.tick(119)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertEqual(self.mutations(), [])
        self.bridge.socket_tokens['rpg2'] = 5
        self.bridge.observe('rpg2', 'in', {'functionName': 'callbackGetRpgRoomList',
                                          'parameters': [[room('22')]]}, 2400)
        self.tick(119.5)
        self.assertIsNone(self.plugin._rpg_channel_grace)
        self.assertEqual(self.session.phase, 'occupied')
        self.assertTrue(self.session.running)

    def test_channel_grace_keeps_observing_battle_loading_and_extends_during_battle(self):
        self.session.phase = 'occupied'
        self.session.pending = None
        self.session.entered_at = 105
        self.session.battle_loaded = False
        self.session.joined_room = self.session.target = room('11')
        self.bridge.socket_closed('rpg')
        self.plugin.battle_exit.find_battle.return_value = 42
        self.plugin.battle_exit.roster.return_value = [60]
        self.plugin.battle_exit.roster_activity = None
        self.plugin.battle_exit.vip_roster.return_value = None
        self.plugin.battle_exit.leader.return_value = None
        self.tick(119)
        self.assertTrue(self.session.battle_loaded)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertIsNotNone(self.plugin._rpg_channel_grace)
        self.tick(130)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertIsNotNone(self.plugin._rpg_channel_grace)
        self.assertGreater(self.plugin._rpg_channel_grace.deadline, 130)
        self.assertEqual(self.mutations(), [])

    def test_channel_grace_handoff_after_battle_uses_fresh_resync_budget(self):
        self.session.phase = 'occupied'
        self.session.pending = None
        self.session.entered_at = 105
        self.session.battle_loaded = True
        self.session.joined_room = self.session.target = room('11')
        self.bridge.socket_closed('rpg')
        self.clock.return_value = 130
        self.session.confirm_battle_process_end()
        self.assertEqual(self.session.phase, 'idle')
        self.plugin.battle_exit.find_battle.return_value = None
        self.tick(131)
        grace = self.plugin._rpg_channel_grace
        self.assertIsNotNone(grace)
        self.assertEqual(grace.phase, 'idle')
        self.assertEqual(grace.deadline, 151)
        self.assertEqual(self.session.quota_wait_started, 131)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertEqual(self.mutations(), [])
        self.bridge.socket_tokens['rpg2'] = 5
        self.bridge.observe('rpg2', 'in', {'functionName': 'callbackGetRpgRoomList',
                                          'parameters': [[room('22')]]}, 2400)
        self.tick(140)
        self.assertIsNone(self.plugin._rpg_channel_grace)
        self.assertEqual(self.session.battle_returned_at, 140)
        self.assertEqual(self.session.quota_wait_started, 140)
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_pause_freezes_channel_grace_deadline(self):
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', 105)
        self.bridge.socket_closed('rpg')
        self.clock.return_value = 106
        self.plugin.set_paused(True)
        self.clock.return_value = 130
        self.plugin.set_paused(False)
        self.assertEqual(self.plugin._rpg_channel_grace.deadline, 144)

    def test_master_close_during_channel_grace_still_reaches_global_guard(self):
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', 105)
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.bridge.socket_closed('master')
        self.assertEqual(self.watch.failure, '大厅账号连接已断开')

    def test_master_loss_during_idle_channel_recovery_still_reaches_global_guard(self):
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.bridge.socket_closed('master')
        self.assertEqual(self.watch.failure, '大厅账号连接已断开')

    def test_reconnect_entry_never_posts_if_master_is_replaced_during_ocr(self):
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.observe_account()
        self.bridge.enter_adventure = AdventureBridge.enter_adventure.__get__(self.bridge)
        self.bridge._send_packet = Mock()

        def read_home(*args):
            self.bridge.socket_tokens['master'] = 7
            return True

        self.plugin.entry.step.side_effect = read_home
        self.tick(101)
        self.bridge._send_packet.assert_not_called()
        self.tick(102)
        self.assertIn('大厅账号连接已变化', self.plugin.workflow_restart_reason or '')

    def test_definite_non_send_keeps_current_recovery_budget(self):
        self.bridge.socket_closed('rpg')
        self.assertEqual(self.watch.failure, '')
        self.bridge.send.side_effect = [SendContextChanged('not posted'), None, None]
        self.tick(101)
        self.tick(102)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertEqual([item.args[1] for item in self.bridge.send.call_args_list],
                         ['getClientRpgUserInfo', 'getClientRpgUserInfo', 'getTeamInfo'])

    def test_definite_native_entry_non_send_can_retry_inside_same_deadline(self):
        wire = self.reconnect_with_native_entry(lambda _socket, _packet, _token: 0)
        self.tick(101)
        self.assertFalse(self.bridge.channel_entry_sent)
        self.assertIsNone(self.bridge._uncertain_script)
        wire.side_effect = lambda _socket, packet, _token: len(packet)
        self.tick(102)
        self.tick(103)
        self.assertEqual(wire.call_count, 2)
        self.assertTrue(self.bridge.channel_entry_sent)
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_independent_native_entry_during_non_send_is_not_cleared(self):
        def native_entry_then_decline(_socket, _packet, _token):
            self.bridge.observe('master', 'out', {'functionName': 'getGameChannelServerInfo',
                                                  'parameters': ['rpg', None]}, 2000)
            return 0

        wire = self.reconnect_with_native_entry(native_entry_then_decline)
        self.tick(101)
        self.tick(102)
        self.assertTrue(self.bridge.channel_entry_sent)
        self.assertEqual(wire.call_count, 1)

    def test_uncertain_channel_entry_send_remains_fenced(self):
        wire = self.reconnect_with_native_entry(lambda _socket, _packet, _token: 1)
        with self.assertRaises(NativeSendUncertain):
            self.tick(101)
        self.tick(102)
        self.assertTrue(self.bridge.channel_entry_sent)
        self.assertIs(self.bridge._uncertain_script, self.bridge.script)
        self.assertEqual(wire.call_count, 1)

    def test_recovery_deadline_crossed_during_ocr_blocks_channel_entry_post(self):
        wire = self.reconnect_with_native_entry()

        def finish_ocr_after_deadline(*args):
            self.clock.return_value = 130
            return True

        self.plugin.entry.step.side_effect = finish_ocr_after_deadline
        self.tick(119)
        wire.assert_not_called()
        self.tick(130)
        self.assertIn('20 秒', self.plugin.workflow_restart_reason or '')

    def test_expired_account_read_does_not_start_more_reads_or_channel_probe(self):
        self.bridge.script = Mock()
        self.bridge.socket_closed('rpg')
        self.bridge.send = AdventureBridge.send.__get__(self.bridge)
        self.bridge.probe_rpg = AdventureBridge.probe_rpg.__get__(self.bridge)
        self.bridge.socket_tokens['new'] = 5
        self.bridge.observe('new', 'out', {'functionName': 'heartBeat', 'parameters': []}, 2400)

        def finish_read_after_deadline(_socket, packet, _token):
            self.clock.return_value = 130
            return len(packet)

        wire = mock_packet_send(self.bridge, finish_read_after_deadline)
        self.tick(119)
        self.assertEqual(wire.call_count, 1)
        self.assertEqual(wire.call_args.args[0], 'master')

    def test_pause_freezes_recovery_deadline_and_stop_cancels_it(self):
        self.bridge.socket_closed('rpg')
        self.clock.return_value = 102
        self.plugin.set_paused(True)
        self.tick(200)
        self.bridge.send.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.plugin.set_paused(False)
        self.tick(217.9)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.plugin.stop_event.set()
        self.bridge.send.reset_mock()
        self.tick(218)
        self.bridge.send.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_room_delta_after_reconnect_does_not_unlock_room_selection(self):
        self.bridge.socket_closed('rpg')
        self.observe_account()
        self.bridge.socket_tokens['new'] = 5
        self.bridge.observe('new', 'in', {'functionName': 'callbackAddRpgRoom',
                                          'parameters': [room('22')]}, 2400)
        self.tick(101)
        self.tick(102)
        self.assertEqual(self.mutations(), [])
        self.assertTrue(any(item.args[1] == 'getRpgRoomList' for item in self.bridge.send.call_args_list))

    def close_during_ordinary_capture(self):
        self.bridge.script = Mock()
        self.bridge.enter_adventure = AdventureBridge.enter_adventure.__get__(self.bridge)

        def finish_capture(*_args):
            self.bridge.socket_closed('rpg')
            self.observe_account()
            return None

        self.plugin.network_entry._capture.side_effect = finish_capture
        return mock_packet_send(self.bridge)

    def test_close_during_capture_cannot_reenter_after_recovery_deadline(self):
        wire = self.close_during_ordinary_capture()

        def finish_ocr(*_args):
            self.clock.return_value = 130
            return True

        self.plugin.entry.step.side_effect = finish_ocr
        self.tick(100)
        wire.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_close_during_capture_cannot_reenter_with_new_master_token(self):
        wire = self.close_during_ordinary_capture()

        def finish_ocr(*_args):
            self.bridge.socket_tokens['master'] = 7
            return True

        self.plugin.entry.step.side_effect = finish_ocr
        self.tick(100)
        wire.assert_not_called()

    def test_close_during_capture_does_not_escalate_stale_ordinary_timeout(self):
        self.close_during_ordinary_capture()
        self.plugin.disconnected_since = self.plugin.channel_waiting_since = 50
        self.tick(100)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.tick(119)
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_close_during_page_observation_does_not_apply_stale_loading_timeout(self):
        self.plugin.recovery.record_page('client_loading', 50)
        self.plugin.recovery.observe = Mock(side_effect=lambda **_kwargs: self.bridge.socket_closed('rpg'))
        self.tick(100)
        self.assertEqual(self.plugin._idle_rpg_recovery.deadline, 120)
        self.assertEqual(self.watch.failure, '')
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.bridge.send.assert_not_called()

    def test_actual_lobby_process_loss_still_replays_during_idle_recovery(self):
        self.bridge.socket_closed('rpg')
        self.plugin.recovery.lobby.is_running.return_value = False
        self.tick(101)
        self.assertIn('原游戏大厅已退出', self.plugin.workflow_restart_reason or '')
        self.bridge.send.assert_not_called()

    def test_close_while_ordinary_entry_ocr_is_running_blocks_late_native_entry(self):
        self.bridge.script = Mock()
        self.bridge.rpg_socket = None
        self.bridge.enter_adventure = AdventureBridge.enter_adventure.__get__(self.bridge)
        wire = mock_packet_send(self.bridge)

        def finish_ocr(*_args):
            self.bridge.observe('rpg', 'in', {'functionName': 'callbackEnterRpgServerSuccess',
                                              'parameters': [False]}, 2400)
            self.bridge.socket_closed('rpg')
            self.observe_account()
            self.bridge.socket_tokens['master'] = 7
            self.clock.return_value = 130
            return True

        self.plugin.entry.step.side_effect = finish_ocr
        self.tick(100)
        self.plugin.entry.step.assert_called_once()
        self.assertIsNotNone(self.plugin._idle_rpg_recovery)
        wire.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_ordinary_entry_does_not_post_if_idle_recovery_starts_at_send_boundary(self):
        self.bridge.script = Mock()
        self.bridge.rpg_socket = None  # The normal tick is still discovering the RPG channel.
        self.bridge.enter_adventure = AdventureBridge.enter_adventure.__get__(self.bridge)
        self.plugin.entry.step.return_value = True
        wire = mock_packet_send(self.bridge)
        send = self.bridge._send_packet

        def switch_after_ocr(*args, **kwargs):
            self.bridge.observe('rpg', 'in', {'functionName': 'callbackEnterRpgServerSuccess',
                                              'parameters': [False]}, 2400)
            self.bridge.socket_closed('rpg')
            self.observe_account()
            return send(*args, **kwargs)

        self.bridge._send_packet = Mock(side_effect=switch_after_ocr)
        self.tick(100)
        self.assertIsNotNone(self.plugin._idle_rpg_recovery)
        self.bridge._send_packet.assert_called_once()
        wire.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_closing_during_account_read_does_not_issue_remaining_ordinary_reads(self):
        self.bridge.script = Mock()
        self.bridge.send = AdventureBridge.send.__get__(self.bridge)
        self.plugin.last_rpg_socket = 'rpg'
        self.plugin.last_rooms = 100

        def close_after_first_read(_socket, packet, _token):
            if self.plugin._idle_rpg_recovery is None:
                self.bridge.socket_closed('rpg')
            return len(packet)

        wire = mock_packet_send(self.bridge, close_after_first_read)
        self.tick(100)
        self.assertIsNotNone(self.plugin._idle_rpg_recovery)
        self.assertEqual(wire.call_count, 1)
        self.bridge.probe_rpg.assert_not_called()


if __name__ == '__main__':
    unittest.main()
