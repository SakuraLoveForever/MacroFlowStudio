import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from macroflow.execution.ssjj_rift_catalog import CHAPTER_ID
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute, RiftBattleLost
from macroflow.execution.ssjj_rift_plugin import RiftRoomPlugin, _Navigation


class RiftRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.plugin = RiftRoomPlugin(SimpleNamespace())
        self.addCleanup(self.plugin.close)
        self.session = self.plugin.session
        self.session.clock = Mock(return_value=35)
        self.session.start([CHAPTER_ID], difficulty_ids=[1260011])
        self.room = dict(roomId='7', rpgGameDifficultyId=1260011, multipleId=1,
                         capacity=6, currentUserCount=1, roomStatus=0, isPswRoom=False,
                         isTeamMember=False, isFriend=False, isBlackList=False, bonus=0, rpgLevel=0)
        self.session.target = self.room
        self.lobby = SimpleNamespace(pid=42, is_running=Mock(return_value=True))
        self.plugin.recovery.lobby = self.lobby
        self.plugin.recovery.observe = Mock()
        self.bridge = self.plugin.bridge
        self.bridge.pid, self.bridge.session = 42, Mock()
        self.bridge.master_socket, self.bridge.rpg_socket = 'master', 'old'
        self.bridge.socket_tokens['master'] = 1
        self.plugin.battle_exit.find_battle = Mock(return_value=None)
        self.plugin.battle_exit.recover_stuck_return = Mock(return_value=None)
        self.plugin._send = Mock()

    def reply(self, name, *values, socket='old'):
        self.bridge.observe(socket, 'in', {'functionName': name, 'parameters': list(values)}, 2400)

    def test_post_battle_handoff_blocks_account_writes_until_workflow_releases_it(self):
        self.plugin.settlement_guards = True
        self.session.phase = 'occupied'
        self.session.battle_loaded = True
        self.session.joined_room = self.room
        self.plugin.tick(35)

        token = self.plugin.settlement_pending
        self.assertIsNotNone(token)
        self.plugin._send.assert_not_called()
        with patch.object(RiftRoomPlugin, 'navigation_active', new_callable=PropertyMock, return_value=True):
            self.assertIsNone(self.plugin.settlement_pending)
            self.plugin.finish_settlement(token, now=37)
        self.assertIs(self.plugin.settlement_pending, token)
        self.plugin.finish_settlement(object(), now=38)
        self.plugin.tick(39)
        self.assertIs(self.plugin.settlement_pending, token)
        self.plugin._send.assert_not_called()

        self.plugin.finish_settlement(token, now=40)
        self.plugin.tick(41)
        self.assertIsNone(self.plugin.settlement_pending)
        self.assertIn(('master', 'getClientRpgUserInfo', []),
                      [call.args for call in self.plugin._send.call_args_list])
        self.assertEqual(self.session.quota_wait_started, 40)

    def timeout(self):
        self.session.pending = ('joinRpgRoom', 20)
        self.session.phase = 'joining'
        for now in (20, 25, 30):
            self.assertEqual(self.session.next_request(now), ('rpg', 'getRpgRoomList', []))
        self.assertIsNone(self.session.next_request(35))
        self.plugin._unconfirmed_request()

    def test_three_checks_do_not_authorize_switch_until_late_refusal(self):
        self.timeout()
        self.reply('callbackGetRpgRoomList', [])
        self.plugin.tick(36)
        self.assertTrue(self.plugin.running)
        self.assertIsNotNone(self.session.pending)
        self.plugin._send.assert_not_called()

        self.reply('callbackJoinRpgRoom', -4, None)
        self.plugin.tick(37)
        self.assertTrue(self.session.running)
        self.assertIsNone(self.session.pending)
        self.assertTrue(self.session.join_sync_pending)
        self.assertIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.assertIsNone(self.session.player)

    def test_fresh_channel_must_confirm_idle_before_a_switch(self):
        self.timeout()
        self.bridge.socket_closed('old')
        self.reply('callbackGetRpgRoomList', [], socket='new')
        self.plugin.tick(36)
        self.assertFalse(self.session.skipped_rooms)
        self.assertIsNotNone(self.plugin._room_recovery)
        self.reply('callbackEnterRpgServerSuccess', True, socket='new')
        self.plugin.tick(37)
        self.assertFalse(self.session.skipped_rooms)
        self.assertIsNotNone(self.plugin._room_recovery)
        self.reply('callbackEnterRpgServerSuccess', False, socket='new')
        self.plugin.tick(38)
        self.assertIsNone(self.session.pending)
        self.assertTrue(self.session.join_sync_pending)
        self.assertIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.reply('callbackAddRpgRoom', dict(self.room, roomId='8'), socket='new')
        self.reply('callbackGetClientRpgUserInfo',
                   {'rpgBean': dict(bonus=1, lv=1, challengeNumRecord={})}, socket='master')
        self.reply('onGetTeamInfo', None, socket='master')
        self.assertIsNone(self.plugin._next_room_request(39))
        self.reply('callbackGetRpgRoomList', [self.room, dict(self.room, roomId='8')], socket='new')
        self.assertEqual(self.plugin._next_room_request(40), ('rpg', 'createRpgTeam', [1260011]))
        self.assertEqual(self.session.target['roomId'], '8')

    def test_unresolved_old_join_stops_after_bounded_recovery_without_sending(self):
        self.timeout()
        self.plugin.tick(94)
        self.assertFalse(self.plugin.stop_event.is_set())
        self.plugin.tick(95)
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertFalse(self.session.skipped_rooms)
        self.plugin._send.assert_not_called()
        self.plugin.battle_exit.recover_stuck_return.assert_not_called()

    def test_loading_recovery_does_not_close_a_later_process_without_failure_evidence(self):
        self.session._accept_join(10)
        self.plugin._join_posted = self.room, 100
        self.bridge.socket_closed('old')
        self.plugin.battle_exit.find_battle.return_value = 17
        process = SimpleNamespace(pid=17, create_time=lambda: 10**12, is_running=lambda: True)
        with patch('psutil.Process', return_value=process), \
                patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=False), \
                patch.object(self.plugin, '_advance_battle_navigation'):
            self.plugin.tick(40)
        self.plugin.battle_exit.recover_stuck_return.assert_not_called()
        self.plugin._send.assert_not_called()

    def test_acknowledged_room_recovers_when_its_uninitialized_unity_receives_eof(self):
        self.session._accept_join(10)
        self.plugin._join_posted = self.room, 100
        self.plugin.battle_exit.find_battle.return_value = 17
        process = SimpleNamespace(pid=17, create_time=lambda: 101, is_running=lambda: True)

        with (patch('psutil.Process', return_value=process),
              patch('macroflow.execution.ssjj_rift_plugin.initialized_battle_launch', return_value=False),
              patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=True) as failed):
            self.plugin.tick(15)

        failed.assert_called_once_with(process, '7')
        self.assertTrue(self.plugin._room_recovery.failed_launch)
        self.plugin.battle_exit.recover_stuck_return.assert_called_once_with(
            42, self.plugin.stop_event, 15, self.plugin.recovery.desktop, expected_process=process)
        self.plugin._send.assert_not_called()

    def test_late_success_keeps_the_confirmed_room(self):
        self.timeout()
        self.reply('callbackJoinRpgRoom', 1, None)
        self.plugin.tick(36)
        self.assertTrue(self.session.running)
        self.assertIs(self.session.joined_room, self.room)
        self.assertIsNone(self.plugin._room_recovery)
        self.assertFalse(self.session.skipped_rooms)
        self.plugin._send.assert_not_called()

    def test_channel_eof_keeps_the_owned_battle_loading_and_then_running(self):
        self.session._accept_join(10)
        self.plugin._join_posted = self.room, 100
        self.bridge.socket_closed('old')
        self.assertIs(self.session.joined_room, self.room)
        self.assertEqual(self.session.phase, 'occupied')
        self.plugin.tick(36)  # Unity has not appeared yet.
        self.plugin.battle_exit.find_battle.return_value = 17
        process = SimpleNamespace(pid=17, create_time=lambda: 101, is_running=Mock(return_value=True))

        def advance(now, pid):
            self.assertIs(self.plugin._target(self.session), self.room)
            self.assertEqual(pid, 17)
            if now == 40:
                self.session.battle_loaded = True

        with patch('psutil.Process', return_value=process), \
                patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=False), \
                patch.object(self.plugin, '_advance_battle_navigation', side_effect=advance) as drive:
            self.plugin.tick(38)
            self.assertIn('本局战斗', self.session.status)
            self.reply('callbackEnterRpgServerSuccess', True, socket='reconnected')
            self.bridge.socket_closed('reconnected')
            self.plugin.tick(40)
            self.reply('callbackEnterRpgServerSuccess', False, socket='early-idle')
            self.assertIs(self.session.joined_room, self.room)
            self.plugin.tick(86)  # Original recovery deadline passed, but battle is ready.
        self.assertEqual([call.args for call in drive.call_args_list], [(38, 17), (40, 17), (86, 17)])
        self.assertTrue(self.session.running)
        self.plugin.battle_exit.recover_stuck_return.assert_not_called()
        self.plugin._send.assert_not_called()
        self.assertNotIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.plugin.battle_exit.find_battle.return_value = None
        process.is_running.return_value = False
        self.plugin.tick(87)
        self.assertIsNone(self.plugin._room_recovery)
        self.assertTrue(self.session.join_sync_pending)

    def test_eof_after_battle_is_ready_keeps_navigation_and_waits_for_fresh_idle_on_exit(self):
        self.session._accept_join(10)
        self.session.battle_loaded = True
        self.plugin._join_posted = self.room, 100
        self.bridge.socket_closed('old')
        self.assertIs(self.session.joined_room, self.room)
        process = SimpleNamespace(pid=17, create_time=lambda: 101, is_running=Mock(return_value=True))
        self.plugin.battle_exit.find_battle.return_value = 17
        with patch('psutil.Process', return_value=process), \
                patch.object(self.plugin, '_advance_battle_navigation') as drive:
            self.plugin.tick(38)
        drive.assert_called_once_with(38, 17)
        self.plugin._navigation = SimpleNamespace(session=self.session, target=self.room, thread=None, won=True)
        self.plugin.battle_exit.find_battle.return_value = None
        process.is_running.return_value = False
        self.plugin.tick(42)
        self.assertIsNotNone(self.plugin._room_recovery)
        self.reply('callbackEnterRpgServerSuccess', False, socket='new')
        self.plugin.tick(43)
        self.assertIsNone(self.plugin._room_recovery)
        self.assertTrue(self.session.join_sync_pending)
        self.assertNotIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.plugin.battle_exit.recover_stuck_return.assert_not_called()

    def _settled_room(self):
        self.session._accept_join(10)
        self.plugin._join_posted = self.room, 100
        self.session.battle_started = self.session.battle_loaded = True
        self.plugin._navigation = SimpleNamespace(session=self.session, target=self.room, pid=17,
                                                   ready=Mock(), thread=None, won=True)
        self.plugin._navigation.ready.is_set.return_value = True
        self.reply('callBackBattleEnd', {'roomId': 7.0})
        self.reply('callbackRpgUserChangeInGameServer', False)
        self.assertEqual(self.session.phase, 'idle')
        self.assertTrue(self.session.battle_return_pending)

    def _assert_settled_room_reconnects(self):
        self.bridge.socket_closed('old')
        self.assertIsNotNone(self.plugin._room_recovery)
        self.plugin.tick(36)
        self.assertTrue(self.plugin.running)
        self.assertIsNone(self.plugin._next_room_request(36))
        self.reply('callbackEnterRpgServerSuccess', False, socket='new')
        self.plugin.tick(37)
        self.assertIsNone(self.plugin._room_recovery)
        self.assertTrue(self.session.join_sync_pending)
        self.assertNotIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.plugin.battle_exit.recover_stuck_return.assert_not_called()

    def test_settled_battle_recovers_channel_eof_during_return(self):
        self._settled_room()
        self._assert_settled_room_reconnects()

    def test_settled_battle_recovers_channel_eof_after_process_exit(self):
        self._settled_room()
        self.session.confirm_battle_process_end()
        self.assertIsNone(self.session.joined_room)
        self._assert_settled_room_reconnects()

    def test_winning_room_with_return_receipt_finishes_even_if_battle_report_is_late(self):
        self.session._accept_join(10)
        self.session.battle_started = self.session.battle_loaded = True
        process = SimpleNamespace(pid=17, is_running=Mock(return_value=True))
        self.plugin._navigation = _Navigation(self.session, self.room, 17, Mock(), process, won=True)
        self.plugin.battle_exit.process = process
        self.plugin.battle_exit.find_battle.return_value = 17

        self.assertFalse(self.plugin._finish_battle_return(34))
        self.plugin._send.assert_not_called()
        self.reply('callbackRpgUserChangeInGameServer', False)

        # A different battle process is never asked to return on the old result.
        self.plugin.battle_exit.find_battle.return_value = 18
        self.assertFalse(self.plugin._finish_battle_return(35))
        self.plugin._send.assert_not_called()
        self.plugin.battle_exit.find_battle.return_value = 17
        self.assertTrue(self.plugin._finish_battle_return(36))
        self.assertEqual(self.session.phase, 'exiting')
        self.plugin._send.assert_called_once_with('battle', 'return_to_lobby', [])
        self.assertEqual(self.session.settlement, '')
        self.assertFalse(self.session.ended)

        self.session.identity = 7
        self.session.team = {'rpgGameDifficultyId': 1260011, 'multipleId': 1}
        self.session.team_known = True
        self.plugin.battle_exit.find_battle.return_value = None
        process.is_running.return_value = False
        self.plugin.battle_exit.close = Mock()
        self.plugin._advance_exit(37)
        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNone(self.plugin._next_room_request(37))

        self.reply('callBackBattleEnd', {'roomId': 7.0, 'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 25}},
        ]})
        self.assertIn('银币 +25', self.session.settlement)
        # The public room can remain listed after our own successful evacuation.
        self.reply('callbackGetRpgRoomList', [self.room, dict(self.room, roomId='8')])
        self.reply('callbackGetClientRpgUserInfo', {
            'rpgBean': {'bonus': 100, 'lv': 100, 'challengeNumRecord': {}},
            'rpgCompletedGameDifficultyIdArray': [1260011],
        }, socket='master')
        self.reply('onGetTeamInfo', None, socket='master')
        self.assertEqual(self.plugin._next_room_request(40), ('rpg', 'joinRpgRoom', ['8', '']))

    def test_next_room_excludes_evacuated_id_after_server_changes_its_stage(self):
        self.session.difficulty_ids = {1260011, 1260021}
        self.session._accept_join(10)
        self.plugin._navigation = SimpleNamespace(session=self.session, target=self.room, thread=None, won=True)
        self.session.team = {'rpgGameDifficultyId': 1260011, 'multipleId': 1}
        self.session.team_known = True
        self.session.confirm_battle_process_end()
        self.reply('callbackGetRpgRoomList', [self.room, dict(self.room, roomId='8')])
        self.reply('callbackUpdateRpgRoom', dict(self.room, rpgGameDifficultyId=1260021))
        self.reply('callbackGetClientRpgUserInfo', {
            'rpgBean': {'bonus': 100, 'lv': 100, 'challengeNumRecord': {}},
            'rpgCompletedGameDifficultyIdArray': [1260011],
        }, socket='master')
        self.reply('onGetTeamInfo', None, socket='master')

        self.assertEqual(self.plugin._next_room_request(40), ('rpg', 'joinRpgRoom', ['8', '']))

    def test_next_room_excludes_settled_room_without_a_unity_win_read(self):
        self.session._accept_join(10)
        self.session.identity = 7
        self.session.battle_started = self.session.battle_loaded = True
        self.plugin._navigation = SimpleNamespace(session=self.session, target=self.room, thread=None, won=False)
        self.session.team = {'rpgGameDifficultyId': 1260011, 'multipleId': 1}
        self.session.team_known = True
        self.reply('callbackRpgUserChangeInGameServer', False)
        self.reply('callBackBattleEnd', {'roomId': 7.0, 'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 25}},
        ]})
        self.session.confirm_battle_process_end()
        self.reply('callbackGetRpgRoomList', [self.room, dict(self.room, roomId='8')])
        self.reply('callbackGetClientRpgUserInfo', {
            'rpgBean': {'bonus': 100, 'lv': 100, 'challengeNumRecord': {}},
        }, socket='master')
        self.reply('onGetTeamInfo', None, socket='master')

        self.assertIn('银币 +25', self.session.settlement)
        self.assertEqual(self.plugin._next_room_request(40), ('rpg', 'joinRpgRoom', ['8', '']))

    def test_rotation_reuses_the_only_eligible_room_after_native_exit(self):
        self.session._accept_join(10)
        self.session.team = {'rpgGameDifficultyId': 1260011, 'multipleId': 1}
        self.session.team_known = True
        process = SimpleNamespace(pid=17, is_running=Mock(return_value=False))
        self.plugin._navigation = _Navigation(self.session, self.room, 17, Mock(), process, won=True)
        self.session.confirm_battle_process_end()

        self.reply('callbackGetRpgRoomList', [self.room])
        self.reply('callbackGetClientRpgUserInfo', {
            'rpgBean': {'bonus': 100, 'lv': 100, 'challengeNumRecord': {}},
        }, socket='master')
        self.reply('onGetTeamInfo', None, socket='master')

        self.assertEqual(self.plugin._next_room_request(40), ('rpg', 'joinRpgRoom', ['7', '']))
        pending = self.session.pending
        self.reply('callbackEnterRpgServerSuccess', False)
        self.reply('callBackStartRpgGame', 7.0)
        self.assertIs(self.session.pending, pending)
        self.assertIsNone(self.session.battle_start_target)
        self.assertIsNone(self.plugin._target(self.session))

        self.reply('callbackJoinRpgRoom', 1)
        self.reply('callBackStartRpgGame', 7.0)
        self.reply('callbackEnterRpgServerSuccess', False)
        target = self.session.target
        self.assertIs(self.session.battle_start_target, target)
        self.assertIs(self.plugin._target(self.session), target)

        self.plugin._join_posted = target, 100
        old_process = Mock(pid=17, **{'create_time.return_value': 99})
        next_process = Mock(pid=18, **{'create_time.return_value': 101})
        with (patch.object(self.plugin, '_initialized_process', side_effect=(old_process, next_process)),
              patch('macroflow.execution.ssjj_rift_plugin.threading.Thread') as worker):
            self.plugin._advance_battle_navigation(41, 17)
            worker.assert_not_called()
            self.plugin._advance_battle_navigation(42, 18)
            worker.return_value.start.assert_called_once()
        self.assertIs(self.plugin._navigation.process, next_process)

    def test_rotation_returns_to_an_older_room_and_keeps_failure_exclusions(self):
        self.session.team = {'rpgGameDifficultyId': 1260011, 'multipleId': 1}
        self.session.team_known = True
        failed_room = dict(self.room, roomId='6')
        self.session.skipped_rooms.add(self.session.room_key(failed_room))
        rooms = [failed_room, self.room, dict(self.room, roomId='8')]
        self.session._accept_join(10)

        for now, expected in ((40, '8'), (80, '7')):
            self.session.confirm_battle_process_end()
            self.reply('callbackGetRpgRoomList', rooms)
            self.reply('callbackGetClientRpgUserInfo', {
                'rpgBean': {'bonus': 100, 'lv': 100, 'challengeNumRecord': {}},
            }, socket='master')
            self.reply('onGetTeamInfo', None, socket='master')
            self.assertEqual(self.plugin._next_room_request(now), ('rpg', 'joinRpgRoom', [expected, '']))
            self.reply('callbackJoinRpgRoom', 1)

    def test_reused_room_waits_for_its_own_native_win_without_attributing_an_old_report(self):
        self.session.identity = 7
        self.session._accept_join(10)
        self.session.battle_started = self.session.battle_loaded = True
        report = {'roomId': 7.0, 'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 25}},
        ]}
        self.reply('callBackBattleEnd', report)
        self.assertIn('银币 +25', self.session.settlement)
        self.session.confirm_battle_process_end()

        new_target = dict(self.room)
        self.session.target = new_target
        self.session._accept_join(40)
        self.session.battle_started = self.session.battle_loaded = True
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        job = _Navigation(self.session, new_target, 18, Mock(), process)
        self.plugin._navigation = job
        self.plugin.battle_exit.process = process
        self.plugin.battle_exit.find_battle.return_value = 18

        self.reply('callbackRpgUserChangeInGameServer', False)
        self.reply('callbackRpgTeamChangeStatus', 0)
        self.assertIs(self.plugin._target(self.session), new_target)
        self.reply('callBackBattleEnd', report)
        revised_old_report = dict(report, userReportList=[
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 50}},
        ])
        self.reply('callBackBattleEnd', revised_old_report)
        self.assertIs(self.plugin._target(self.session), new_target)
        self.assertFalse(self.session.ended)
        self.assertEqual(self.session.settlement, '')
        self.assertFalse(self.plugin._finish_battle_return(41))
        self.plugin._send.assert_not_called()

        job.won, job.terminal_at = True, 42
        self.plugin.battle_exit.find_battle.return_value = 17
        self.reply('callbackRpgUserChangeInGameServer', False)
        self.assertTrue(self.plugin._finish_battle_return(43))
        self.plugin._send.assert_not_called()
        self.assertEqual(self.session.phase, 'occupied')
        self.assertIn('自行退出', self.session.status)

        process.is_running.return_value = False
        self.plugin.battle_exit.find_battle.return_value = None
        self.plugin.battle_exit.close = Mock()
        self.plugin._finish_battle_return(44)
        self.assertEqual(self.session.phase, 'idle')
        self.reply('callBackBattleEnd', revised_old_report)
        self.assertEqual(self.session.settlement, '')
        self.assertIsNone(self.plugin._next_room_request(45))

    def test_actor_death_returns_the_bound_battle_and_keeps_room_search_running(self):
        self.session._accept_join(10)
        self.session.battle_started = True
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        player = Mock()
        player.stop_event.is_set.return_value = False
        job = _Navigation(self.session, self.room, process.pid, player, process)
        self.plugin._navigation = job
        job.ready.set()
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation',
                   side_effect=NoCompleteRoute('角色已死亡，停止跑图')):
            self.plugin._run_navigation(job, 126001, 120)

        self.plugin._advance_battle_navigation(35, process.pid)

        self.assertTrue(self.session.running)
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertFalse(job.won)
        self.assertEqual(self.session.phase, 'exiting')
        self.assertIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.plugin._send.assert_called_once_with('battle', 'return_to_lobby', [])

    def test_native_outcome_can_finish_after_exact_lobby_settlement(self):
        self.session._accept_join(10)
        self.session.battle_loaded = self.session.battle_started = True
        self.session.returned = self.session.ended = True
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        player = Mock()
        player.stop_event.is_set.return_value = False
        thread = Mock()
        job = _Navigation(self.session, self.room, process.pid, player, process, thread=thread)
        job.set_result_wait(True)
        self.plugin._navigation = job
        self.plugin.battle_exit.process = process
        self.plugin.battle_exit.find_battle.return_value = process.pid
        self.session._returned_from_battle()

        self.plugin._cancel_stale_navigation()
        self.assertTrue(self.plugin._finish_battle_return(35.5))
        player.stop.assert_not_called()
        self.plugin._send.assert_not_called()

        self.session.clock.return_value = 37
        self.plugin._cancel_stale_navigation()
        player.stop.assert_called_once_with()
        player.stop.reset_mock()
        job.set_result_wait(False)
        self.assertFalse(job.waiting_for_result.is_set())
        player.stop.assert_called_once_with()

    def test_reused_room_native_loss_waits_for_exit_with_a_bounded_deadline(self):
        self.session._accept_join(10)
        self.session.confirm_battle_process_end()
        self.session.target = dict(self.room)
        self.session._accept_join(40)
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        job = _Navigation(self.session, self.session.target, 18, Mock(), process)
        self.plugin._navigation = job
        with (patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation',
                    side_effect=RiftBattleLost('服务器已判定本局失败')),
              patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', return_value=41)):
            self.plugin._run_navigation(job, 126001, 120)

        self.assertFalse(job.won)
        self.assertEqual(job.terminal_at, 41)
        self.assertEqual(job.error, '')
        self.assertTrue(self.plugin._finish_battle_return(100))
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertTrue(self.plugin._finish_battle_return(101))
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertIn('未自行退出', self.session.status)
        self.plugin._send.assert_not_called()

    def test_reused_room_native_exit_deadline_excludes_pause_time(self):
        self.session._accept_join(10)
        self.session.confirm_battle_process_end()
        self.session.target = dict(self.room)
        self.session._accept_join(40)
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        job = _Navigation(self.session, self.session.target, 18, Mock(), process, won=True, terminal_at=41)
        self.plugin._navigation = job

        with patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', return_value=51):
            self.plugin.set_paused(True)
        self.assertTrue(self.plugin._finish_battle_return(81))
        self.assertFalse(self.plugin.stop_event.is_set())
        with patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', return_value=91):
            self.plugin.set_paused(False)
        self.assertTrue(self.plugin._finish_battle_return(140))
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertTrue(self.plugin._finish_battle_return(141))
        self.assertTrue(self.plugin.stop_event.is_set())
        self.plugin._send.assert_not_called()

    def test_reused_room_terminal_grace_takes_priority_over_the_stay_deadline(self):
        self.session._accept_join(10)
        self.session.confirm_battle_process_end()
        self.session.target = dict(self.room)
        self.session._accept_join(40)
        deadline = 40 + self.session.room_stay_seconds()
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        self.plugin.battle_exit.find_battle.return_value = 18
        self.plugin._navigation = _Navigation(self.session, self.session.target, 18, Mock(), process,
                                              won=True, terminal_at=deadline - 1)

        self.plugin.tick(deadline)

        self.assertEqual(self.session.phase, 'occupied')
        self.assertIn('等待战斗端自行退出', self.session.status)
        self.plugin._send.assert_not_called()

    def test_reused_room_exit_is_rechecked_before_timeout_stop(self):
        self.session._accept_join(10)
        self.session.confirm_battle_process_end()
        self.session.target = dict(self.room)
        self.session._accept_join(40)
        process = SimpleNamespace(pid=18, is_running=Mock(side_effect=(True, False)))
        self.plugin._navigation = _Navigation(self.session, self.session.target, 18, Mock(), process,
                                              won=True, terminal_at=41)

        self.assertTrue(self.plugin._finish_battle_return(71))
        self.assertFalse(self.plugin.stop_event.is_set())
        process.is_running.side_effect = None
        process.is_running.return_value = False
        self.plugin.battle_exit.close = Mock()
        self.plugin._finish_battle_return(72)
        self.assertEqual(self.session.phase, 'idle')
        self.plugin._send.assert_not_called()

    def test_reused_room_terminal_during_pause_still_observes_natural_exit(self):
        self.session._accept_join(10)
        self.session.confirm_battle_process_end()
        self.session.target = dict(self.room)
        self.session._accept_join(40)
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        job = _Navigation(self.session, self.session.target, 18, Mock(), process, won=True)
        self.plugin._navigation = job

        with patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', return_value=51):
            self.plugin.set_paused(True)
        job.terminal_at = 60
        self.assertTrue(self.plugin._finish_battle_return(91))
        self.assertFalse(self.plugin.stop_event.is_set())
        with patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', return_value=91):
            self.plugin.set_paused(False)
        self.assertEqual(job.terminal_at, 91)
        self.assertTrue(self.plugin._finish_battle_return(120))
        self.assertFalse(self.plugin.stop_event.is_set())

        with patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', return_value=120):
            self.plugin.set_paused(True)
        process.is_running.return_value = False
        self.plugin.battle_exit.close = Mock()
        self.plugin._finish_battle_return(121)
        self.assertEqual(self.session.phase, 'idle')
        self.plugin._send.assert_not_called()

    def test_untagged_settlement_cannot_finish_an_acknowledged_rift_room(self):
        self.session._accept_join(10)
        self.session.identity = 7
        self.session.battle_started = self.session.battle_loaded = True
        report = {'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 25}},
        ]}

        self.reply('callBackBattleEnd', report)

        self.assertFalse(self.session.ended)
        self.assertIs(self.session.joined_room, self.room)
        self.assertEqual(self.session.settlement, '')
        self.reply('callBackBattleEnd', dict(report, roomId=7.0))
        self.assertTrue(self.session.ended)
        self.assertIn('银币 +25', self.session.settlement)

    def test_report_does_not_finish_a_rift_room_that_was_never_bound(self):
        self.session.phase = 'occupied'
        self.reply('callBackBattleEnd', {'roomId': 7.0})

        self.assertFalse(self.session.ended)
        self.assertIsNone(self.session.joined_room)

    def test_next_room_keeps_launch_receipt_that_precedes_join_ack(self):
        self.session._accept_join(10)
        self.session.confirm_battle_process_end()
        self.session.team = {'rpgGameDifficultyId': 1260011, 'multipleId': 1}
        self.session.team_known = True
        self.reply('callbackGetRpgRoomList', [dict(self.room, roomId='8')])
        self.reply('callbackGetClientRpgUserInfo', {
            'rpgBean': {'bonus': 100, 'lv': 100, 'challengeNumRecord': {}},
        }, socket='master')
        self.reply('onGetTeamInfo', None, socket='master')
        self.assertEqual(self.plugin._next_room_request(35), ('rpg', 'joinRpgRoom', ['8', '']))
        pending = self.session.pending

        self.reply('callBackStartRpgGame', 7.0)
        self.assertIsNone(self.session.battle_start_target)
        self.reply('callBackStartRpgGame', 8.0)
        self.assertIs(self.session.battle_start_target, self.session.target)
        self.assertIs(self.session.pending, pending)
        self.assertEqual(self.session.phase, 'joining')
        self.assertIsNone(self.plugin._target(self.session))

        self.reply('callbackJoinRpgRoom', 1)
        self.plugin._recover_battle_loading(66, None, timeout=30)
        self.assertEqual(self.session.phase, 'occupied')
        self.assertIn('等待 Unity 启动', self.session.status)

    def test_next_room_does_not_control_a_same_map_process_initialized_for_the_old_room(self):
        self.session._accept_join(10)
        self.session.confirm_battle_process_end()
        self.session.target = dict(self.room, roomId='8')
        self.session._accept_join(35)
        self.reply('callBackStartRpgGame', 8.0)
        previous_process = Mock(pid=17)
        previous_process.is_running.return_value = True
        old_launch = (
            '23:32:43,053 INFO ConnectToServerUtility - Now Send LoginData To Server,RoomId 7',
            '23:32:43,193 INFO OnGameinitDataHandler - Receive Data,Loading.....',
        )
        with (patch('macroflow.execution.adventure_battle_exit._battle_launch_log', return_value=old_launch),
              patch('macroflow.execution.ssjj_rift_plugin.psutil.Process', return_value=previous_process),
              patch('macroflow.execution.ssjj_rift_plugin.threading.Thread') as worker):
            self.plugin._advance_battle_navigation(66, 17)
            worker.assert_not_called()

        self.assertIsNone(self.plugin._recover_battle_loading(66, 17, timeout=30))
        self.assertEqual(self.session.phase, 'occupied')
        self.assertTrue(self.session.running)
        self.assertIsNone(self.plugin._recover_battle_loading(110, 17, timeout=30))
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertFalse(self.plugin.restore_pending)
        self.plugin._send.assert_not_called()

    def test_old_unity_exit_does_not_finish_a_new_acknowledged_room(self):
        self.session._accept_join(10)
        self.reply('callBackStartRpgGame', 7.0)
        observer = self.plugin.battle_exit
        observer.process = SimpleNamespace(pid=17, is_running=lambda: False)
        observer.poll = Mock(return_value=True)
        observer.protect = Mock()
        observer.watch = Mock()
        observer.close = Mock(side_effect=lambda: setattr(observer, 'process', None))

        with (patch.object(self.plugin, '_observe_page', return_value=False),
              patch.object(self.plugin, '_keep_game_minimized'),
              patch.object(self.plugin, '_network_failure', return_value=False)):
            self.plugin.tick(35)

        self.assertEqual(self.session.phase, 'occupied')
        self.assertIs(self.session.joined_room, self.room)
        self.assertIs(self.session.battle_start_target, self.room)
        self.assertIsNone(self.session.battle_returned_at)
        observer.close.assert_called_once_with()
        observer.protect.assert_not_called()
        observer.watch.assert_not_called()
        self.plugin._send.assert_not_called()

    def test_bound_unity_stays_current_when_process_discovery_temporarily_misses_it(self):
        self.session._accept_join(10)
        self.session.battle_loaded = self.session.battle_process_seen = True
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        self.plugin._navigation = _Navigation(self.session, self.room, 18, Mock(), process)
        observer = self.plugin.battle_exit
        observer.protect = Mock()
        observer.watch = Mock()
        observer.close = Mock()

        with (patch.object(self.plugin, '_observe_page', return_value=False),
              patch.object(self.plugin, '_keep_game_minimized'),
              patch.object(self.plugin, '_network_failure', return_value=False)):
            self.plugin.tick(35)
            self.assertEqual(self.session.phase, 'occupied')
            self.assertIsNone(self.session.battle_returned_at)
            observer.protect.assert_called_once_with(42, self.plugin.stop_event, expected_process=process)
            observer.watch.assert_called_once_with(42, self.plugin.stop_event, expected_process=process)

            process.is_running.return_value = False
            self.plugin.tick(36)

        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNotNone(self.session.battle_returned_at)

    def test_paused_return_waits_for_the_bound_unity_to_exit(self):
        self.session._accept_join(10)
        self.session.battle_loaded = True
        self.session._begin_exit(34, '本局已结算')
        self.plugin.paused = True
        process = SimpleNamespace(pid=18, is_running=Mock(return_value=True))
        self.plugin._navigation = _Navigation(self.session, self.room, 18, Mock(), process)
        observer = self.plugin.battle_exit
        observer.process = SimpleNamespace(pid=17, is_running=lambda: False)
        observer.poll = Mock(return_value=True)
        observer.close = Mock()

        self.plugin.tick(35)
        self.assertEqual(self.session.phase, 'exiting')
        self.assertIsNone(self.session.battle_returned_at)
        self.plugin._send.assert_not_called()

        process.is_running.return_value = False
        self.plugin.tick(36)
        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNotNone(self.session.battle_returned_at)

    def test_only_bound_winning_battle_ignores_its_tcp_teardown(self):
        self.session._accept_join(10)
        self.session.battle_loaded = True
        self.plugin._navigation = SimpleNamespace(session=self.session, target=self.room, pid=17,
                                                   thread=None, won=True)
        self.plugin.battle_exit.process = SimpleNamespace(pid=17)
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin._battle_disconnected',
                   return_value=True) as generic:
            self.assertFalse(self.plugin._battle_disconnected(35))
            generic.assert_not_called()
            self.plugin.battle_exit.process = SimpleNamespace(pid=18)
            self.assertTrue(self.plugin._battle_disconnected(36))
            generic.assert_called_once_with(36)

    def test_disconnected_loading_only_closes_confirmed_battle_before_refresh(self):
        self.session._accept_join(10)
        self.plugin._join_posted = self.room, 100
        process = SimpleNamespace(pid=17, create_time=lambda: 101, is_running=Mock(return_value=True))
        self.plugin.battle_exit.find_battle.return_value = 17
        self.bridge.socket_closed('old')
        self.plugin._recover_network('大厅或冒险连接已断开')
        self.assertFalse(self.plugin.stop_event.is_set())
        self.reply('callbackEnterRpgServerSuccess', False, socket='new')
        with patch('psutil.Process', return_value=process), \
                patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=True), \
                patch.object(self.plugin, '_advance_battle_navigation'):
            self.plugin.tick(69)
            self.plugin.battle_exit.recover_stuck_return.assert_not_called()
            self.plugin.tick(70)
        self.plugin.battle_exit.recover_stuck_return.assert_called_once_with(
            42, self.plugin.stop_event, 70, self.plugin.recovery.desktop, expected_process=process)
        self.plugin._send.assert_not_called()
        self.plugin.battle_exit.find_battle.return_value = None
        self.plugin.tick(71)
        self.assertFalse(self.session.skipped_rooms)
        process.is_running.return_value = False
        self.plugin.tick(72)
        self.assertTrue(self.session.running)
        self.assertTrue(self.session.join_sync_pending)
        self.assertIn(self.session.room_key(self.room), self.session.skipped_rooms)


    def test_confirmed_loading_uses_watchdog_before_generic_tcp_failure(self):
        self.session._accept_join(10)
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin._battle_disconnected',
                   return_value=True) as generic:
            self.assertFalse(self.plugin._battle_disconnected(35))
            generic.assert_not_called()
            self.session.battle_loaded = True
            self.assertTrue(self.plugin._battle_disconnected(36))
            generic.assert_called_once_with(36)

    def test_acknowledged_start_does_not_leave_while_unity_can_still_launch(self):
        self.session._accept_join(10)
        self.plugin.stall_seconds = 30
        self.reply('callBackStartRpgGame', '7', '', 1, '', '')

        self.plugin.tick(40)
        self.plugin.tick(57)

        self.assertIs(self.session.joined_room, self.room)
        self.assertEqual(self.session.phase, 'occupied')
        self.assertFalse(self.session.skipped_rooms)
        self.plugin._send.assert_not_called()

    def test_unresolved_acknowledged_launch_stops_without_joining_another_room(self):
        self.session._accept_join(10)
        self.session.chapter_minutes = {CHAPTER_ID: 1}
        self.plugin.stall_seconds = 30
        self.reply('callBackStartRpgGame', '7', '', 1, '', '')

        self.plugin.tick(70)

        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertIn('启动结果未确认', self.session.status)
        self.plugin._send.assert_not_called()

    def test_late_unity_process_gets_its_own_map_load_window(self):
        self.session._accept_join(10)
        self.plugin.stall_seconds = 30
        self.reply('callBackStartRpgGame', '7', '', 1, '', '')
        self.plugin.battle_exit.find_battle.return_value = 17
        job = _Navigation(self.session, self.room, 17, Mock(), process=Mock(pid=17))

        with patch.object(self.plugin, '_advance_battle_navigation') as advance, \
                patch.object(self.plugin.battle_exit, 'protect'), patch.object(self.plugin.battle_exit, 'watch'):
            advance.side_effect = lambda *_: setattr(self.plugin, '_navigation', job)
            self.plugin.tick(57)
            self.assertEqual(self.session.phase, 'occupied')
            self.plugin._send.assert_not_called()

            job.load_timed_out = True
            self.plugin.tick(88)

        self.assertEqual(self.session.phase, 'exiting')
        self.plugin._send.assert_called_once_with('battle', 'return_to_lobby', [])

    def test_return_does_not_report_missing_win_while_navigation_finishes(self):
        self.session.battle_returned_at = 35
        job = self.plugin._navigation = _Navigation(self.session, self.room, 17, Mock(), process=Mock(pid=17),
                                                     thread=Mock())
        job.thread.is_alive.return_value = True
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin.tick'):
            self.plugin.tick(36)
            self.assertFalse(job.return_reported)

            job.won = True
            job.thread.is_alive.return_value = False
            self.plugin.tick(37)

        self.assertFalse(job.return_reported)
        self.assertFalse(any('未读取到本局胜利' in row[3] for row in self.plugin.log_entries()))

    def test_final_room_list_refresh_is_bounded_even_with_fresh_profile(self):
        self.timeout()
        self.reply('callbackJoinRpgRoom', -4, None)
        self.plugin.tick(37)
        self.reply('callbackGetClientRpgUserInfo',
                   {'rpgBean': dict(bonus=1, lv=1, challengeNumRecord={})}, socket='master')
        self.reply('onGetTeamInfo', None, socket='master')
        self.plugin.tick(96)
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertEqual([call.args for call in self.plugin._send.call_args_list], [
            ('rpg', 'getRpgRoomList', []), ('master', 'getClientRpgUserInfo', []), ('master', 'getTeamInfo', [])])
        self.plugin._send.reset_mock()
        self.plugin.tick(97)
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertIn('刷新', self.session.status)
        self.plugin._send.assert_not_called()

    def test_worker_keeps_cleanup_failure_reason_after_stopping(self):
        self.session._accept_join(10)
        self.plugin._join_posted = self.room, 100
        self.bridge.socket_closed('old')
        process = SimpleNamespace(pid=17, create_time=lambda: 101, is_running=lambda: True)
        self.plugin.battle_exit.find_battle.return_value = 17
        self.plugin.battle_exit.recover_stuck_return.return_value = '无法安全关闭本局 Unity 战斗端（AccessDenied）'
        with patch('psutil.Process', return_value=process), \
                patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=True):
            self.plugin.tick(70)
        self.plugin.tick(130)
        with patch.object(self.plugin, '_release_game_resources'):
            self.plugin.run()
        state = self.plugin.snapshot()
        self.assertFalse(state['running'])
        self.assertIn('AccessDenied', state['status'])
        self.assertIn('旧战斗端仍在运行', state['status'])

    def test_matching_server_start_recovers_loading_even_without_generic_join_ack(self):
        self.session.pending = ('joinRpgRoom', 30)
        self.session.phase = 'joining'
        self.session.clock.return_value = 10
        self.plugin._join_posted = self.room, 100
        self.reply('callBackStartRpgGame', '7', '', 1, '', '')
        self.bridge.socket_closed('old')
        self.assertIs(self.session.joined_room, self.room)
        self.assertFalse(self.session.join_ack_missing)
        self.plugin.battle_exit.find_battle.return_value = 17
        process = SimpleNamespace(pid=17, create_time=lambda: 101, is_running=lambda: True)
        with patch('psutil.Process', return_value=process), \
                patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=True):
            self.plugin.tick(70)
        self.plugin.battle_exit.recover_stuck_return.assert_called_once_with(
            42, self.plugin.stop_event, 70, self.plugin.recovery.desktop, expected_process=process)

    def test_exact_failed_launch_can_bind_a_process_started_after_disconnection(self):
        self.session.pending = ('joinRpgRoom', 30)
        self.session.phase = 'joining'
        self.plugin._join_posted = self.room, 100
        self.bridge.socket_closed('old')
        created = time.time() + 1
        self.plugin.battle_exit.find_battle.return_value = 17
        process = SimpleNamespace(pid=17, create_time=lambda: created, is_running=lambda: True)
        with patch('psutil.Process', return_value=process), \
                patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=True) as verify:
            self.plugin.tick(40)
        verify.assert_called_once_with(process, '7')
        self.plugin.battle_exit.recover_stuck_return.assert_called_once_with(
            42, self.plugin.stop_event, 40, self.plugin.recovery.desktop, expected_process=process)

    def test_unacknowledged_battle_closes_on_exact_failure_and_waits_for_old_ack(self):
        self.session.pending = ('joinRpgRoom', 30)
        self.session.confirm_join_from_battle(self.session.pending, 10)
        self.plugin._join_posted = self.room, 100
        self.plugin.battle_exit.find_battle.return_value = 17
        process = SimpleNamespace(pid=17, create_time=lambda: 101, is_running=Mock(return_value=True))
        with patch('psutil.Process', return_value=process), \
                patch('macroflow.execution.ssjj_rift_plugin.failed_battle_launch', return_value=True):
            self.plugin.tick(40)
        self.plugin.battle_exit.recover_stuck_return.assert_called_once()
        process.is_running.return_value = False
        self.plugin.battle_exit.find_battle.return_value = None
        self.plugin.tick(41)
        self.assertFalse(self.session.skipped_rooms)
        self.plugin._send.assert_not_called()
        self.reply('callbackJoinRpgRoom', 1, None)
        self.plugin.tick(42)
        self.assertIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.assertTrue(self.session.join_sync_pending)


if __name__ == '__main__':
    unittest.main()
