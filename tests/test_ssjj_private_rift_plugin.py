from types import SimpleNamespace
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.adventure_battle_exit import BattleProcessPending
from macroflow.execution.adventure_bridge import NativeSendNotSent, SendContextChanged
from macroflow.execution.ssjj_private_rift_plugin import PrivateRiftRoomPlugin
from macroflow.execution.ssjj_rift_plugin import RiftRoomPlugin
from macroflow.execution.ssjj_rift_room_launch import OwnedRiftProcessPending


class PrivateRiftRoomPluginTests(TestCase):
    def setUp(self):
        self.plugin = PrivateRiftRoomPlugin(SimpleNamespace())
        self.session = self.plugin.session
        self.room = {'roomId': '17', 'rpgGameDifficultyId': 1260021, 'multipleId': 1}
        self.session.target = self.room
        self.launch = self.plugin._launch = Mock()
        self.launch.attempt = SimpleNamespace(bridge=self.plugin.bridge, session=self.session, target=self.room,
                                              previous_return=None)
        self.launch.same_connection.return_value = True
        self.launch.background.status.return_value = {'state': 'guarded'}
        self.launch.background.suppressed_without_child = False
        self.launch.find_battle.return_value = None

    def test_missing_window_never_allows_a_second_room_or_a_restart(self):
        self.launch.background.status.return_value = {'state': 'awaiting_private_window'}
        self.launch.bound_process = Mock(is_running=Mock(return_value=True))
        self.session.battle_returned_at = 5
        self.assertFalse(self.plugin._can_select_room())
        self.assertFalse(self.plugin._can_restart_workflow)
        self.launch.reset_terminal.assert_not_called()

    def test_return_scope_requires_the_exact_channel_at_post_time(self):
        guard = self.plugin._restore_leave_guard()
        self.assertTrue(guard())
        self.launch.same_connection.return_value = False
        with self.assertRaises(SendContextChanged):
            guard()

    def test_foreground_network_probe_is_skipped_while_lobby_is_alive(self):
        self.plugin.recovery.lobby = Mock(is_running=Mock(return_value=True))
        self.plugin.bridge.connection_lost = False
        with patch.object(self.plugin.network_entry, '_capture') as capture:
            self.assertFalse(self.plugin._network_failure(5))
        capture.assert_not_called()

    def test_private_guard_is_retained_if_retirement_is_unconfirmed(self):
        self.launch.close.return_value = False
        with patch.object(self.plugin.bridge, 'close') as close:
            self.plugin._release_game_resources()
        close.assert_not_called()
        self.assertTrue(self.plugin.cleanup_pending)
        self.assertTrue(self.plugin.owns_game_resources)

    def test_cleanup_exception_retains_ownership_and_the_lobby_bridge(self):
        self.launch.close.side_effect = TimeoutError
        with patch.object(self.plugin.bridge, 'close') as close:
            self.plugin._release_game_resources()
        close.assert_not_called()
        self.assertTrue(self.plugin.cleanup_pending)
        self.assertIs(self.plugin._launch, self.launch)

    def test_cleanup_retries_log_only_changes_in_the_pending_reason(self):
        self.launch.close.side_effect = [False, False, TimeoutError, TimeoutError, False]
        self.plugin.on_message = Mock()
        for _ in range(5):
            self.plugin._release_game_resources()
        self.assertEqual(self.launch.close.call_count, 5)
        self.assertEqual([call.args[0] for call in self.plugin.on_message.call_args_list], [
            '裂隙后台战斗尚未确认清理，保留本局启动保护',
            '裂隙后台保护暂无法释放（TimeoutError）',
            '裂隙后台战斗尚未确认清理，保留本局启动保护',
        ])
        self.assertTrue(self.plugin.cleanup_pending)

    def test_refused_join_releases_only_the_exact_attempt(self):
        self.launch.bound_process = None
        self.launch.background.status.return_value = {'state': 'armed', 'captured': False}
        self.session.rejected.add(self.room['roomId'])
        self.launch.reset_terminal.return_value = True
        self.assertTrue(self.plugin._can_select_room())
        self.launch.reset_terminal.assert_called_once_with()

    def test_idle_stop_lets_worker_finish_and_release_the_launch_guard(self):
        self.plugin._finish_stop()
        self.assertFalse(self.plugin.restore_pending)
        self.assertTrue(self.plugin.stop_without_return_requested)

    def test_workflow_publication_counts_as_owned_before_the_worker_starts(self):
        self.assertFalse(self.plugin.owns_game_resources)
        self.plugin.workflow_starting = True
        self.assertTrue(self.plugin.owns_game_resources)

    def test_expected_startup_uses_the_rift_deadline_not_the_generic_stall_limit(self):
        self.plugin._armed_at = 10
        self.launch.bound_process = None
        with (patch.object(RiftRoomPlugin, 'tick', side_effect=OwnedRiftProcessPending),
              patch.object(self.plugin, '_stop_room_recovery') as stop):
            self.plugin.tick(51)
            stop.assert_not_called()
            self.plugin.tick(85)
            stop.assert_called_once_with('本局后台 Unity 启动未获确认')

    def test_owned_pending_in_page_probe_replays_without_releasing_the_guard(self):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.launch.bound_process = Mock(is_running=Mock(return_value=True))
        with patch.object(self.plugin, '_send') as send:
            self.plugin.tick(now)
            self.assertEqual(self.plugin.last_page_probe, now)
            self.plugin.tick(now + self.plugin.stall_seconds)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            self.plugin.tick(now + 75)
        self.assertIn('本局', self.plugin.workflow_restart_reason)
        self.assertIsNotNone(self.launch.attempt)
        self.launch.background.cancel_pending.assert_called_once_with()
        self.launch.close.assert_not_called()
        self.launch.reset_terminal.assert_not_called()
        self.assertTrue(all(call.args == ('rpg', 'getRpgRoomList', []) for call in send.call_args_list))

    def test_pending_battle_probe_preserves_the_join_and_allows_read_only_checks(self):
        now = self.pending_owned_visit()
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', now)
        with patch.object(self.plugin, '_send') as send:
            self.plugin.tick(now)
        self.assertEqual(self.session.phase, 'joining')
        self.assertEqual(self.session.join_checks, 1)
        send.assert_called_once_with('rpg', 'getRpgRoomList', [])
        self.launch.reset_terminal.assert_not_called()

    def test_owned_join_recovery_replays_at_its_deadline_after_read_only_checks(self):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', now)
        with patch.object(self.plugin, '_send') as send:
            for offset in (0, 5, 10, 15):
                self.session.clock = Mock(return_value=now + offset)
                self.plugin.tick(now + offset)
            self.assertEqual(self.session.join_checks, 3)
            recovery = self.plugin._room_recovery
            self.assertIsNotNone(recovery)
            self.plugin.tick(recovery.deadline)
        self.assertIsNotNone(self.plugin.workflow_restart_reason)
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertEqual([call.args for call in send.call_args_list], [('rpg', 'getRpgRoomList', [])] * 3)
        self.launch.background.cancel_pending.assert_called_once_with()
        self.launch.reset_terminal.assert_not_called()

    def failed_owned_visit(self):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.session.clock = Mock(return_value=now)
        self.session._accept_join(now)
        self.plugin._join_posted = self.room, 100
        self.launch.lobby = self.plugin.recovery.lobby
        attempt = self.launch.attempt
        attempt.native = self.plugin.bridge.session
        attempt.master, attempt.master_token = self.plugin._master_connection()
        attempt.room = self.room['roomId']
        process = Mock(pid=17, create_time=Mock(return_value=101),
                       is_running=Mock(return_value=True))
        self.launch.process = self.launch.bound_process = process
        self.launch.find_battle.side_effect = None
        self.launch.find_battle.return_value = process.pid
        log = self.enterContext(patch(
            'macroflow.execution.adventure_battle_exit._battle_launch_log', return_value=(
                '01:06:24,346 Now Send LoginData To Server,RoomId 17',
                '01:06:24,421 TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0',
            )))
        self.enterContext(patch('macroflow.execution.ssjj_rift_plugin.psutil.Process', return_value=process))
        self.enterContext(patch('macroflow.execution.ssjj_private_rift_plugin.is_private_desktop',
                                return_value=True, create=True))
        close = self.enterContext(patch('macroflow.execution.adventure_recovery.close_windows'))
        self.enterContext(patch.object(self.plugin, '_send'))
        return now, process, close, log

    def test_failed_private_login_closes_exact_battle_then_refreshes_same_lobby(self):
        now, process, close, _ = self.failed_owned_visit()
        self.plugin.tick(now)
        close.assert_called_once_with({process.pid}, self.launch.background.desktop)
        process.terminate.assert_not_called()
        self.plugin._send.assert_not_called()

        self.plugin.tick(now + 3)
        process.terminate.assert_called_once_with()
        self.assertIsNotNone(self.plugin._room_recovery)
        self.plugin._send.assert_not_called()

        process.is_running.return_value = False
        self.launch.process = None
        self.launch.find_battle.return_value = None
        self.plugin.tick(now + 4)
        self.assertIsNone(self.plugin._room_recovery)
        self.assertTrue(self.session.join_sync_pending)
        self.assertIn(self.session.room_key(self.room), self.session.skipped_rooms)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertTrue(self.session.running)
        self.plugin._send.assert_not_called()

    def test_failed_private_login_does_not_replay_if_exit_is_unconfirmed(self):
        now, process, _, _ = self.failed_owned_visit()
        self.plugin.tick(now)
        self.launch.process = None  # Losing the private window does not prove process exit.
        self.launch.find_battle.side_effect = OwnedRiftProcessPending
        deadline = self.plugin._room_recovery.deadline
        self.plugin.tick(deadline)
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertIn('仍未确认退出', self.plugin.snapshot()['workflow_terminal_failure'])
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertIs(self.launch.bound_process, process)
        self.launch.reset_terminal.assert_not_called()
        self.plugin._send.assert_not_called()

    def test_failed_private_login_does_not_force_exit_after_init_evidence_appears(self):
        now, process, close, log = self.failed_owned_visit()
        self.plugin.tick(now)
        close.assert_called_once_with({process.pid}, self.launch.background.desktop)
        log.return_value = (*log.return_value, '01:06:25,000 OnGameinitDataHandler - Receive Data')
        self.plugin.tick(now + 3)
        process.terminate.assert_not_called()
        close.assert_called_once()

    def test_failed_private_login_does_not_close_if_f12_arrives_during_cancel(self):
        now, process, close, _ = self.failed_owned_visit()
        battle_exit = self.plugin.battle_exit
        with patch.object(battle_exit, 'cancel', side_effect=self.plugin.stop_event.set):
            self.plugin.tick(now)

        close.assert_not_called()
        process.terminate.assert_not_called()
        self.assertIsNone(battle_exit.close_process)
        self.assertIsNone(battle_exit.close_deadline)

    def test_failed_private_login_does_not_close_if_game_init_arrives_during_cancel(self):
        now, process, close, log = self.failed_owned_visit()
        battle_exit = self.plugin.battle_exit

        def cancel():
            log.return_value = (*log.return_value, '01:06:25,000 OnGameinitDataHandler - Receive Data')

        with patch.object(battle_exit, 'cancel', side_effect=cancel):
            self.plugin.tick(now)

        close.assert_not_called()
        process.terminate.assert_not_called()
        self.assertIsNone(battle_exit.close_process)
        self.assertIsNone(battle_exit.close_deadline)

    def test_failed_private_login_does_not_force_exit_if_paused_during_log_probe(self):
        now, process, close, log = self.failed_owned_visit()
        self.plugin.tick(now)
        close.assert_called_once()
        paused = False
        self.plugin.pause_source = lambda: paused

        def probe(_process):
            nonlocal paused
            paused = True
            return log.return_value

        log.side_effect = probe
        self.plugin.tick(now + 3)

        process.terminate.assert_not_called()
        self.assertTrue(self.plugin.paused)

    def test_failed_private_login_does_not_close_a_replacement_process(self):
        now, process, close, _ = self.failed_owned_visit()
        self.plugin.tick(now)
        close.assert_called_once_with({process.pid}, self.launch.background.desktop)
        replacement = Mock(pid=process.pid)
        self.launch.process = replacement
        self.plugin.tick(now + 3)
        process.terminate.assert_not_called()
        replacement.terminate.assert_not_called()
        close.assert_called_once()

    def test_failed_private_login_replays_on_a_new_idle_channel_only_after_exit(self):
        now, process, close, _ = self.failed_owned_visit()
        self.plugin.tick(now)
        close.assert_called_once()
        bridge = self.plugin.bridge
        bridge.rpg_socket = 'new-rpg'
        bridge.rpg_generation += 1
        bridge.rpg_idle_generation = bridge.rpg_generation
        self.session._accept_rpg_idle()

        self.plugin.tick(now + 3)
        process.terminate.assert_called_once_with()
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertIsNone(self.plugin.workflow_restart_reason)

        process.is_running.return_value = False
        self.launch.process = None
        self.launch.find_battle.return_value = None
        self.plugin.tick(now + 4)
        state = self.plugin.snapshot()
        self.assertFalse(state['running'])
        self.assertIn('Unity 已退出', state['status'])
        self.assertIsNone(state['workflow_terminal_failure'])
        self.launch.reset_terminal.assert_not_called()
        self.plugin._send.assert_not_called()

    def test_failed_private_login_does_not_replay_after_exit_without_idle_receipt(self):
        now, process, close, _ = self.failed_owned_visit()
        self.plugin.tick(now)
        close.assert_called_once()
        bridge = self.plugin.bridge
        bridge.rpg_socket = None
        bridge.rpg_generation += 1
        process.is_running.return_value = False
        self.launch.process = None
        self.launch.find_battle.return_value = None

        self.plugin.tick(self.plugin._room_recovery.deadline)

        state = self.plugin.snapshot()
        self.assertFalse(state['running'])
        self.assertIsNotNone(state['workflow_terminal_failure'])
        self.assertIn('Unity 已退出', state['workflow_terminal_failure'])
        self.assertIn('返厅状态仍未确认', state['workflow_terminal_failure'])
        self.assertIsNone(state['workflow_restart_reason'])
        self.launch.reset_terminal.assert_not_called()

    def test_failed_private_login_does_not_replay_if_master_changes_after_idle_confirmation(self):
        now, process, _, _ = self.failed_owned_visit()
        self.plugin.tick(now)
        bridge = self.plugin.bridge
        bridge.rpg_socket = 'new-rpg'
        bridge.rpg_generation += 1
        bridge.rpg_idle_generation = bridge.rpg_generation
        self.session._accept_rpg_idle()
        process.is_running.return_value = False
        self.launch.process = None
        self.launch.find_battle.return_value = None

        recover = RiftRoomPlugin._recover_room

        def recover_then_change_master(plugin, tick):
            recover(plugin, tick)
            bridge.socket_tokens[bridge.master_socket] = 'master-changed'

        with patch.object(RiftRoomPlugin, '_recover_room', recover_then_change_master):
            self.plugin.tick(now + 4)
        self.plugin.tick(now + 5)

        state = self.plugin.snapshot()
        self.assertFalse(state['running'])
        self.assertIsNotNone(state['workflow_terminal_failure'])
        self.assertIn('返厅状态仍未确认', state['workflow_terminal_failure'])
        self.assertIsNone(state['workflow_restart_reason'])
        self.launch.reset_terminal.assert_not_called()

    def test_suppressed_unloaded_battle_replays_at_startup_deadline(self):
        self.assert_suppressed_launch_replays_at(600, 75)

    def test_suppressed_unloaded_battle_replays_at_shorter_room_deadline(self):
        self.assert_suppressed_launch_replays_at(60, 60)

    def assert_suppressed_launch_replays_at(self, stay_seconds, deadline):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.session.stay_seconds = stay_seconds
        self.session._accept_join(now)
        self.session.battle_start_target = self.room
        self.launch.find_battle.side_effect = None
        self.launch.background.suppressed_without_child = True
        self.launch.background.status.return_value = {'state': 'exited', 'captured': True}
        attempt = self.launch.attempt
        with patch.object(self.plugin, '_send') as send:
            self.plugin.tick(now + deadline - 1)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            send.reset_mock()
            with patch.object(self.plugin, '_next_room_request') as next_request:
                self.plugin.tick(now + deadline)
            next_request.assert_not_called()
        self.assertIsNotNone(self.plugin.workflow_restart_reason)
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertIs(self.session.joined_room, self.room)
        self.assertIs(self.launch.attempt, attempt)
        send.assert_not_called()
        self.launch.background.cancel_pending.assert_called_once_with()
        self.launch.reset_terminal.assert_not_called()
        self.launch.close.assert_not_called()

    def test_late_join_confirmation_wins_over_the_recovery_deadline(self):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', now)
        self.session.clock = Mock(return_value=now)
        self.assertTrue(self.plugin._begin_room_recovery(self.plugin.bridge.rpg_generation))
        launch_deadline = now + 75
        self.session._accept_join(launch_deadline)
        self.plugin.tick(launch_deadline)
        self.plugin.tick(launch_deadline + 1)
        self.assertIsNone(self.plugin._room_recovery)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertIs(self.session.joined_room, self.room)
        self.assertTrue(self.session.running)

    def test_f12_and_pause_prevent_pending_visit_replay(self):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.enterContext(patch.object(self.plugin, '_send'))
        self.plugin.tick(now)
        with patch('macroflow.execution.ssjj_private_rift_plugin.time.monotonic', return_value=now + 5) as clock:
            self.plugin.set_paused(True)
            self.plugin.tick(now + 80)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            clock.return_value = now + 85
            self.plugin.set_paused(False)
        self.plugin.tick(now + 100)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.plugin.stop()
        self.plugin.tick(now + 200)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.launch.background.cancel_pending.assert_not_called()

    def test_failed_native_arm_is_a_definite_unsent_join_but_keeps_its_fence(self):
        now = self.ready_for_first_room()
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', now + 20)
        attempt = SimpleNamespace(bridge=self.plugin.bridge, session=self.session, target=self.room,
                                  previous_return=None)

        def arm(*_):
            self.launch.attempt = attempt
            raise TimeoutError('native arm reply lost')

        self.launch.arm.side_effect = arm
        self.launch.background.status.return_value = {'state': 'lost', 'captured': False}
        with (patch.object(self.plugin, '_join_guard', return_value=lambda: self.plugin._before_join_post(self.room)),
              patch.object(self.plugin.bridge, 'send', side_effect=lambda *_, before_post: before_post())):
            with self.assertRaises(SendContextChanged):
                self.plugin._send('rpg', 'joinRpgRoom', ['17', ''])
        self.assertIs(self.launch.attempt, attempt)
        self.assertIsNotNone(self.plugin._armed_at)
        self.assertIsNone(self.session.pending)
        self.assertEqual(self.session.phase, 'idle')
        self.launch.reset_terminal.assert_not_called()
        self.plugin.workflow_owned = True
        self.launch.bound_process = None
        self.launch.find_battle.side_effect = OwnedRiftProcessPending
        self.plugin.recovery.waiting_until = None
        with (patch.object(self.plugin, '_send'), patch.object(self.plugin, '_query_lobby_account')):
            self.plugin.tick(self.plugin._armed_at + 75)
        self.assertIsNotNone(self.plugin.workflow_restart_reason)
        self.assertIs(self.launch.attempt, attempt)
        self.launch.reset_terminal.assert_not_called()

    def test_foreign_battle_is_not_treated_as_owned_pending(self):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.launch.find_battle.side_effect = BattleProcessPending('foreign battle')
        with patch.object(self.plugin, '_send') as send:
            with self.assertRaisesRegex(BattleProcessPending, 'foreign battle'):
                self.plugin.tick(now + 75)
        send.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.launch.background.cancel_pending.assert_not_called()
        self.launch.reset_terminal.assert_not_called()

    def test_rejected_join_retires_before_the_optional_page_probe(self):
        now = self.pending_owned_visit()
        self.session.rejected.add(self.room['roomId'])
        self.launch.background.status.return_value = {'state': 'armed', 'captured': False}

        def reset():
            self.launch.attempt = None
            self.launch.find_battle.side_effect = None
            return True

        self.launch.reset_terminal.side_effect = reset
        with (patch.object(self.plugin, '_next_room_request', return_value=None) as next_request,
              patch.object(self.plugin, '_send')):
            self.plugin.tick(now)
        self.launch.reset_terminal.assert_called_once_with()
        next_request.assert_called_once_with(now)

    def test_exact_late_refusal_refreshes_the_room_list_at_the_recovery_deadline(self):
        now = self.pending_owned_visit()
        self.plugin.workflow_owned = True
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', now + 20)
        self.session.clock = Mock(return_value=now)
        self.assertTrue(self.plugin._begin_room_recovery(self.plugin.bridge.rpg_generation))
        deadline = self.plugin._room_recovery.deadline
        self.session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [-4, None]})
        self.launch.background.status.return_value = {'state': 'armed', 'captured': False}

        def reset():
            self.launch.attempt = None
            self.launch.find_battle.side_effect = None
            return True

        self.launch.reset_terminal.side_effect = reset
        with patch.object(self.plugin, '_send') as send:
            self.plugin.tick(deadline)
        self.launch.reset_terminal.assert_called_once_with()
        self.assertIsNone(self.plugin._room_recovery)
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertTrue(self.session.join_sync_pending)
        self.assertIn(self.session.room_key(self.room), self.session.skipped_rooms)
        send.assert_not_called()

    def test_confirmed_return_retires_after_physical_exit_before_selecting_room(self):
        now = self.pending_owned_visit()
        self.session.battle_returned_at = now
        self.session.target = None
        self.launch.background.status.return_value = {'state': 'returning'}
        with patch.object(self.plugin, '_send'):
            self.plugin.tick(now)
            self.launch.reset_terminal.assert_not_called()
            self.launch.background.status.return_value = {'state': 'exited'}

            def reset():
                self.launch.attempt = None
                self.launch.find_battle.side_effect = None
                return True

            self.launch.reset_terminal.side_effect = reset
            self.plugin.tick(now + 1)
        self.launch.reset_terminal.assert_called_once_with()
        self.assertIsNone(self.launch.attempt)
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_definite_unsent_join_can_release_but_a_captured_start_cannot(self):
        self.launch.background.status.return_value = {'state': 'armed', 'captured': False}
        attempt = self.launch.attempt

        def unsent(*_):
            self.launch.attempt = attempt
            self.plugin._armed_at = 20
            raise SendContextChanged

        with patch.object(RiftRoomPlugin, '_send', side_effect=unsent):
            self.launch.attempt = None
            with self.assertRaises(SendContextChanged):
                self.plugin._send('rpg', 'joinRpgRoom', ['17', ''])
            self.launch.reset_terminal.assert_called_once_with()
            self.assertIsNone(self.plugin._armed_at)
            self.launch.reset_terminal.reset_mock()
            self.launch.background.status.return_value['captured'] = True
            self.launch.attempt = None
            with self.assertRaises(SendContextChanged):
                self.plugin._send('rpg', 'joinRpgRoom', ['17', ''])
            self.launch.reset_terminal.assert_not_called()
            self.assertEqual(self.plugin._armed_at, 20)

    def test_late_server_confirmation_prevents_an_unsent_result_from_resetting_the_fence(self):
        attempt = self.launch.attempt
        self.launch.attempt = None
        self.launch.background.status.return_value = {'state': 'armed', 'captured': False}
        self.session.phase = 'joining'
        self.session.pending = ('joinRpgRoom', 50)

        def confirm_before_receipt(*_):
            self.launch.attempt = attempt
            self.session._accept_join(20)
            self.session.battle_start_target = self.room
            raise NativeSendNotSent('not sent')

        with patch.object(RiftRoomPlugin, '_send', side_effect=confirm_before_receipt):
            with self.assertRaises(NativeSendNotSent):
                self.plugin._send('rpg', 'joinRpgRoom', ['17', ''])
        self.assertIs(self.session.joined_room, self.room)
        self.assertIs(self.launch.attempt, attempt)
        self.launch.reset_terminal.assert_not_called()

    def test_reused_team_waits_for_verified_shard_before_joining(self):
        self.launch.attempt = None
        self.session.team_known = True
        self.session.team = {'rpgGameDifficultyId': 1211041}
        self.session.identity = 7
        self.assertFalse(self.plugin._can_select_room())
        self.assertIn('区服', self.session.status)
        self.session.report_shard = (1, 2)
        self.assertTrue(self.plugin._can_select_room())

    def test_authenticated_profile_can_be_checked_before_a_room_is_available(self):
        self.launch.attempt = None
        with (patch.object(self.plugin.bridge, 'recover_rift_identity') as recover,
              patch.object(RiftRoomPlugin, 'tick')):
            self.plugin.tick(20)
        recover.assert_called_once_with(self.plugin.activity_stop)

    def waiting_for_local_adventure(self):
        self.launch.attempt = None
        self.plugin.battle_exit.find_battle = self.launch.find_battle
        self.session.running = True
        self.plugin.recovery.lobby = Mock(pid=41, is_running=Mock(return_value=True))
        self.plugin.bridge.pid = 41
        self.plugin.bridge.session = object()
        self.plugin.bridge.master_socket = 'master'
        self.plugin.bridge.connection_lost = False

    def ready_for_first_room(self):
        self.waiting_for_local_adventure()
        self.enterContext(patch.object(self.plugin.recovery, 'observe'))
        bridge = self.plugin.bridge
        bridge.rpg_socket = 'rpg'
        bridge.rpg_authenticated = True
        bridge.socket_tokens.update(master='master-first', rpg='rpg-first')
        self.session.player = {}
        self.session.guild = {}
        self.session.rooms_ready = True
        now = time.monotonic()
        self.plugin.recovery.waiting_until = now + 180
        return now

    def pending_owned_visit(self):
        attempt = self.launch.attempt
        now = self.ready_for_first_room()
        self.launch.attempt = attempt
        self.launch.process = self.launch.bound_process = None
        self.launch.find_battle.side_effect = OwnedRiftProcessPending
        self.plugin.battle_exit.find_battle = self.plugin._find_owned_battle
        self.plugin._armed_at = now
        self.plugin.recovery.waiting_until = None
        self.enterContext(patch.object(self.plugin, '_query_lobby_account'))
        return now

    def test_first_room_waits_on_positive_local_loading_until_confirmed_home(self):
        now = self.ready_for_first_room()
        with (patch.object(self.plugin.network_entry, '_capture',
                           side_effect=[('loading',), None, ('bad OCR',), ('modal',),
                                        ('adventure',), ('adventure',)]) as capture,
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible',
                    side_effect=[True, RuntimeError('OCR unavailable'), False, False, False]) as loading,
              patch.object(self.plugin.network_entry, '_match', side_effect=lambda name, frame: (
                  {'center_x': 1} if (name, frame[0]) == ('主线关卡', 'adventure') else None)),
              patch.object(self.plugin.network_entry, '_click') as click):
            self.assertTrue(self.plugin._observe_page(now))
            self.assertIn('本地', self.session.status)
            self.assertIn('加载', self.session.status)
            self.plugin.set_paused(True)
            self.plugin.set_paused(False)
            self.assertTrue(self.plugin._observe_page(now + .1))
            self.assertTrue(self.plugin._observe_page(now + 2))
            self.assertTrue(self.plugin._observe_page(now + 4))
            self.assertTrue(self.plugin._observe_page(now + 6))
            self.assertTrue(self.plugin._observe_page(now + 8))
            self.assertFalse(self.plugin._observe_page(now + 10))
        self.assertEqual(self.plugin.network_entry.template_reference_width, 1024)
        self.assertEqual(capture.call_count, 6)
        self.assertEqual(loading.call_count, 5)
        click.assert_not_called()

    def test_unreadable_initial_frame_does_not_block_first_room(self):
        now = self.ready_for_first_room()
        with (patch.object(self.plugin.network_entry, '_capture', return_value=None) as capture,
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible') as loading):
            self.assertFalse(self.plugin._observe_page(now))
        capture.assert_called_once()
        loading.assert_not_called()

    def test_linked_ordinary_lobby_opens_adventure_before_first_join(self):
        now = self.ready_for_first_room()
        hit = {'center_x': 1, 'center_y': 2}
        with (patch.object(self.plugin.network_entry, '_capture', side_effect=[
                    ('ordinary',), ('ordinary',), ('home',), None, ('home',), ('home',)]),
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible', return_value=False),
              patch.object(self.plugin.network_entry, '_match', side_effect=lambda name, frame: (
                  hit if (name, frame[0]) in (('板块_冒险模式', 'ordinary'), ('主线关卡', 'home')) else None)),
              patch.object(self.plugin.network_entry, '_click', return_value=True) as click):
            self.assertEqual([self.plugin._observe_page(now + step) for step in range(0, 12, 2)],
                             [True, True, True, True, True, False])
        click.assert_called_once()
        self.assertEqual(click.call_args.args[:3], ('板块_冒险模式', hit, ('ordinary',)))

    def test_linked_ordinary_frame_does_not_click_after_rpg_socket_is_reused(self):
        now = self.ready_for_first_room()

        def match(name, _):
            if name == '板块_冒险模式':
                self.plugin.bridge.socket_tokens['rpg'] = 'replacement'
                return {'center_x': 1}

        with (patch.object(self.plugin.network_entry, '_capture', return_value=('ordinary',)),
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible', return_value=False),
              patch.object(self.plugin.network_entry, '_match', side_effect=match),
              patch.object(self.plugin.network_entry, '_click') as click):
            self.assertTrue(self.plugin._observe_page(now))
        click.assert_not_called()

    def test_loading_with_a_modal_does_not_click_an_ordinary_lobby_behind_it(self):
        now = self.ready_for_first_room()
        hit = {'center_x': 1, 'center_y': 2}
        with (patch.object(self.plugin.network_entry, '_capture', side_effect=[
                    ('loading',), ('modal',), ('ordinary',)]),
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible',
                    side_effect=[True, False, False]),
              patch.object(self.plugin.network_entry, '_match', side_effect=lambda name, frame: (
                  hit if (name, frame[0]) in (('退出冒险频道的确定', 'modal'),
                                             ('板块_冒险模式', 'modal'), ('板块_冒险模式', 'ordinary')) else None)),
              patch.object(self.plugin.network_entry, '_click', return_value=True) as click):
            self.assertTrue(self.plugin._observe_page(now))
            self.assertTrue(self.plugin._observe_page(now + 2))
            click.assert_not_called()
            self.assertTrue(self.plugin._observe_page(now + 4))
        click.assert_called_once()
        self.assertEqual(click.call_args.args[:3], ('板块_冒险模式', hit, ('ordinary',)))

    def test_missing_template_only_blocks_join_when_loading_was_already_seen(self):
        now = self.ready_for_first_room()
        with (patch.object(self.plugin.network_entry, '_capture', return_value=('frame',)),
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible',
                    side_effect=[False, True, False, False]),
              patch.object(self.plugin.network_entry, '_match', side_effect=ValueError('missing template'))):
            self.assertFalse(self.plugin._observe_page(now))
            self.assertTrue(self.plugin._observe_page(now + 2))
            self.assertTrue(self.plugin._observe_page(now + 4))
            self.plugin.bridge.session = object()
            self.assertFalse(self.plugin._observe_page(now + 6))

    def test_local_loading_gate_preserves_startup_workflow_deadline(self):
        now = self.ready_for_first_room()
        self.plugin.workflow_owned = True
        with (patch.object(self.plugin.network_entry, '_capture', return_value=('loading',)) as capture,
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible',
                    return_value=True)):
            self.assertTrue(self.plugin._observe_page(now))
            self.assertTrue(self.plugin._observe_page(now + 180))
        capture.assert_called_once()
        self.assertIn('180 秒', self.plugin.workflow_restart_reason)
        self.assertIn('本地客户端加载', self.plugin.workflow_restart_reason)
        self.assertNotIn('房间列表', self.plugin.workflow_restart_reason)

    def test_linked_ordinary_lobby_times_out_waiting_for_local_home(self):
        now = self.ready_for_first_room()
        self.plugin.workflow_owned = True
        with (patch.object(self.plugin.network_entry, '_capture', return_value=('ordinary',)) as capture,
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible', return_value=False),
              patch.object(self.plugin.network_entry, '_match', side_effect=lambda name, _: (
                  {'center_x': 1} if name == '板块_冒险模式' else None)),
              patch.object(self.plugin.network_entry, '_click', return_value=True) as click):
            self.assertTrue(self.plugin._observe_page(now))
            self.assertTrue(self.plugin._observe_page(now + 180))
        capture.assert_called_once()
        click.assert_called_once()
        self.assertIn('等待本地冒险首页', self.plugin.workflow_restart_reason)

    def test_late_first_room_loading_starts_one_existing_style_deadline(self):
        now = self.ready_for_first_room()
        self.plugin.recovery.waiting_until = None
        with (patch.object(self.plugin.network_entry, '_capture', side_effect=[None, ('loading',), ('loading',)]),
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible', return_value=True)):
            self.assertFalse(self.plugin._observe_page(now))
            self.assertIsNone(self.plugin.recovery.waiting_until)
            self.assertTrue(self.plugin._observe_page(now + 2))
            self.assertEqual(self.plugin.recovery.waiting_until, now + 182)
            self.assertTrue(self.plugin._observe_page(now + 4))
            self.assertEqual(self.plugin.recovery.waiting_until, now + 182)

    def test_owned_visit_and_active_battle_never_run_the_first_room_probe(self):
        now = self.ready_for_first_room()
        self.plugin._armed_at = now
        with patch.object(self.plugin.network_entry, '_capture') as capture:
            self.assertFalse(self.plugin._observe_page(now))
            self.plugin._armed_at = None
            self.launch.find_battle.return_value = Mock()
            self.assertFalse(self.plugin._observe_page(now + 2))
        capture.assert_not_called()

    def test_first_room_probe_discards_stale_pause_and_native_observations(self):
        for invalidate in (
            lambda: (self.plugin.set_paused(True), self.plugin.set_paused(False)),
            lambda: setattr(self.plugin.bridge, 'session', object()),
        ):
            with self.subTest(invalidate=invalidate):
                now = self.ready_for_first_room()

                def capture(*_):
                    invalidate()
                    return ('stale loading',)

                with (patch.object(self.plugin.network_entry, '_capture', side_effect=capture) as paint,
                      patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible',
                            return_value=True) as loading):
                    self.plugin._observe_page(now)
                    paint.assert_called_once()
                    paint.side_effect = None
                    paint.return_value = None
                    self.assertFalse(self.plugin._observe_page(now + 2))
                loading.assert_not_called()

    def test_loading_probe_precedes_same_tick_adventure_authentication(self):
        now = self.ready_for_first_room()
        bridge = self.plugin.bridge
        bridge.rpg_socket = None
        bridge.rpg_authenticated = False

        def capture(*_):
            bridge.rpg_socket = 'rpg'
            bridge.rpg_authenticated = True
            return ('loading',)

        with (patch.object(self.plugin.network_entry, '_capture', side_effect=capture) as paint,
              patch('macroflow.execution.ssjj_private_rift_plugin.loading_shell_visible',
                    return_value=True)):
            self.assertTrue(self.plugin._observe_page(now))
            paint.side_effect = None
            paint.return_value = None
            self.assertTrue(self.plugin._observe_page(now + 2))

    def test_missing_adventure_channel_uses_one_local_click_and_two_home_frames(self):
        self.waiting_for_local_adventure()
        with (patch('macroflow.execution.adventure_entry.AdventureEntry._capture',
                    side_effect=['lobby', 'lobby', 'home', 'home']) as capture,
              patch('macroflow.execution.adventure_entry.AdventureEntry._match', side_effect=lambda name, frame: (
                  {'center_x': 1, 'center_y': 2} if (name, frame) in (
                      ('板块_冒险模式', 'lobby'), ('主线关卡', 'home')) else None)),
              patch('macroflow.execution.adventure_entry.AdventureEntry._click', return_value=True) as click):
            for now in (20, 22, 24):
                self.plugin._recover_missing_adventure_channel(now)
                self.assertNotIn('已确认本地冒险首页', self.session.status)
            self.plugin._recover_missing_adventure_channel(26)
        self.assertEqual(capture.call_count, 4)
        click.assert_called_once()
        self.assertEqual(click.call_args.args[0], '板块_冒险模式')
        self.assertIn('已确认本地冒险首页', self.session.status)

    def test_new_adventure_connection_during_capture_prevents_local_click(self):
        self.waiting_for_local_adventure()

        def capture(*_):
            self.plugin.bridge.rpg_socket = 'rpg'
            return 'lobby'

        with (patch('macroflow.execution.adventure_entry.AdventureEntry._capture', side_effect=capture) as paint,
              patch('macroflow.execution.adventure_entry.AdventureEntry._match', return_value={'center_x': 1}),
              patch('macroflow.execution.adventure_entry.AdventureEntry._click') as click):
            self.plugin._recover_missing_adventure_channel(20)
        paint.assert_called_once()
        click.assert_not_called()

    def test_reused_master_socket_during_capture_prevents_local_click(self):
        self.waiting_for_local_adventure()
        self.plugin.bridge.socket_tokens['master'] = 'first'

        def capture(*_):
            self.plugin.bridge.socket_tokens['master'] = 'replacement'
            return 'lobby'

        with (patch('macroflow.execution.adventure_entry.AdventureEntry._capture', side_effect=capture),
              patch('macroflow.execution.adventure_entry.AdventureEntry._match') as match):
            self.plugin._recover_missing_adventure_channel(20)
        match.assert_not_called()

    def test_already_adventure_waits_for_confirmation_without_clicking(self):
        self.waiting_for_local_adventure()
        with (patch('macroflow.execution.adventure_entry.AdventureEntry._capture', return_value='home'),
              patch('macroflow.execution.adventure_entry.AdventureEntry._match', return_value={'center_x': 1}),
              patch('macroflow.execution.adventure_entry.AdventureEntry._click') as click):
            self.plugin._recover_missing_adventure_channel(20)
            self.assertNotIn('已确认本地冒险首页', self.session.status)
            self.plugin._recover_missing_adventure_channel(22)
        click.assert_not_called()
        self.assertIn('已确认本地冒险首页', self.session.status)

    def test_adventure_frame_from_before_pause_is_discarded(self):
        self.waiting_for_local_adventure()

        def capture(*_):
            self.plugin.set_paused(True)
            self.plugin.set_paused(False)
            return 'lobby'

        with (patch('macroflow.execution.adventure_entry.AdventureEntry._capture', side_effect=capture),
              patch('macroflow.execution.adventure_entry.AdventureEntry._match') as match,
              patch('macroflow.execution.adventure_entry.AdventureEntry._click') as click):
            self.plugin._recover_missing_adventure_channel(20)
        match.assert_not_called()
        click.assert_not_called()

    def test_interrupted_adventure_click_does_not_trigger_failure_or_a_second_click(self):
        self.waiting_for_local_adventure()
        with (patch('macroflow.execution.adventure_entry.AdventureEntry._capture', return_value='lobby'),
              patch('macroflow.execution.adventure_entry.AdventureEntry._match',
                    side_effect=lambda name, _: {'center_x': 1} if name == '板块_冒险模式' else None),
              patch('macroflow.execution.adventure_entry.AdventureEntry._click',
                    side_effect=InterruptedError('已取消冒险入口操作')) as click):
            self.plugin._recover_missing_adventure_channel(20)
            self.plugin._recover_missing_adventure_channel(22)
        click.assert_called_once()

    def test_mode_capture_cannot_click_after_the_workflow_restart_deadline(self):
        self.waiting_for_local_adventure()
        self.plugin.workflow_owned = True
        self.plugin.stall_seconds = 3
        now = 20

        def capture(*_):
            nonlocal now
            now = 24
            return 'lobby'

        with (patch('macroflow.execution.ssjj_private_rift_plugin.time.monotonic', side_effect=lambda: now),
              patch('macroflow.execution.adventure_entry.AdventureEntry._capture', side_effect=capture) as paint,
              patch('macroflow.execution.adventure_entry.AdventureEntry._match') as match,
              patch('macroflow.execution.adventure_entry.AdventureEntry._click') as click):
            self.plugin._recover_missing_adventure_channel(now)
            self.plugin._recover_missing_adventure_channel(now)
        paint.assert_called_once()
        match.assert_not_called()
        click.assert_not_called()
        self.assertIn('从工作流第一行重新执行', self.session.status)
