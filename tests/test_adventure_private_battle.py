from collections import namedtuple
from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import psutil

from macroflow.execution import game_network_watch as network, ssjj_rift_background, ssjj_rift_launch
from macroflow.execution.adventure_battle_exit import AdventureBattleExit, BattleProcessPending
from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.adventure_plugin import AdventureRoomPlugin, _PrivateLauncherPreparationPending
from macroflow.execution.adventure_recovery import AdventureRecovery
from macroflow.execution.adventure_protocol import encode_rpc
from macroflow.execution.background_policy import NoFocusError
from macroflow.execution.adventure_rooms import JOIN_CHECK_SECONDS, JOIN_CHECKS, ROOM_ACK_SECONDS, RoomPolicy
from macroflow.execution.ssjj_rift_room_launch import OwnedRiftProcessPending, RiftRoomLaunch
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_adventure_rooms, _run_room_plugin
from tests.helpers.adventure_transport import mock_packet_send
from tests.test_adventure_rooms import catalog, player, room
from tests.test_ssjj_rift_launch import _body, _connection, _process


class AdventurePrivateBattleTests(TestCase):
    def setUp(self):
        self.plugin = AdventureRoomPlugin(SimpleNamespace(), policy=RoomPolicy(catalog()))
        self.plugin.private_desktop = True
        self.session = self.plugin.session
        self.session.start([1])
        self.session.player = self.session.raw_player = dict(player(), uid=9)
        self.session.identity, self.session.report_shard = 7, (1, 3)
        self.session.guild = ''
        self.session.team_known = True
        self.session.team = {'rpgGameDifficultyId': room()['rpgGameDifficultyId'],
                             'multipleId': room()['multipleId']}
        self.session.rooms_ready = True
        self.session.rooms = {'1': room()}
        self.plugin.recovery.lobby = Mock(pid=13)
        self.plugin.recovery.server_id = 1
        self.plugin.bridge.pid = 13
        self.plugin.bridge.session = object()
        self.plugin.bridge.master_socket = 'master'
        self.plugin.bridge.rpg_socket = 'rpg'
        self.plugin.bridge.rpg_authenticated = True
        self.plugin.bridge.socket_tokens = {'master': 1, 'rpg': 2}

    def test_validated_join_arms_the_battle_launcher_with_lobby_unmoved(self):
        with patch('macroflow.execution.ssjj_rift_room_launch.RiftRoomLaunch') as factory, \
                patch('macroflow.execution.adventure_plugin.AdventureBattleExit.find_battle', return_value=None):
            launch = factory.return_value
            launch.attempt = None
            request = self.plugin._next_room_request(100)
            self.assertEqual(request, ('rpg', 'joinRpgRoom', ['1', '']))
            self.assertTrue(self.plugin._join_still_allowed(self.session, self.session.target, *request[1:]))
        factory.assert_called_once_with(self.plugin.recovery.lobby)
        launch.prepare.assert_called_once()
        launch.arm.assert_called_once_with(self.plugin.bridge, self.session, self.session.target)
        self.assertIsNone(self.plugin.recovery.desktop)

    def test_unsupported_server_fails_before_preparing_or_entering(self):
        self.plugin.recovery.server_id = 12
        with self.assertRaisesRegex(RuntimeError, '双线一区'):
            self.plugin._next_room_request(100)
        self.assertIsNone(self.session.pending)

    def test_preexisting_battle_blocks_private_preparation_without_moving_it(self):
        with patch('macroflow.execution.ssjj_rift_room_launch.RiftRoomLaunch') as factory, \
                patch.object(self.plugin.battle_exit, 'find_battle', return_value=42):
            self.assertIsNone(self.plugin._next_room_request(100))
        self.assertIsNone(self.session.pending)
        factory.assert_not_called()

    def test_create_team_receipt_confirms_shard_before_preparing_private_join(self):
        self.session.team = self.session.report_shard = None
        self.session.team_known = False
        with (patch('macroflow.execution.ssjj_rift_room_launch.RiftRoomLaunch') as factory,
              patch.object(self.plugin.battle_exit, 'find_battle', return_value=None)):
            factory.return_value.attempt = None
            self.assertEqual(self.plugin._next_room_request(100), ('rpg', 'createMultipleRpgTeam', [16, 2]))
            factory.assert_not_called()

            self.plugin.bridge.observe('rpg', 'in', {'functionName': 'callbackCreateRpgTeam', 'parameters': [1, {
                'rpgGameDifficultyId': 16, 'multipleId': 2, 'owner': {'uid': 9, 'gCid': 3000100000007},
            }]}, 2402)

            self.assertEqual(self.session.report_shard, (1, 3))
            self.assertEqual(self.plugin._next_room_request(101), ('rpg', 'joinRpgRoom', ['1', '']))
        factory.return_value.prepare.assert_called_once_with()

    def test_existing_team_restore_finishes_before_waiting_for_shard(self):
        self.session.team = self.session.report_shard = None
        self.session.team_known = False
        bridge = self.plugin.bridge
        with (patch('macroflow.execution.ssjj_rift_room_launch.RiftRoomLaunch') as factory,
              patch.object(self.plugin.battle_exit, 'find_battle', return_value=None)):
            self.assertEqual(self.plugin._next_room_request(100), ('rpg', 'createMultipleRpgTeam', [16, 2]))
            bridge.observe('rpg', 'in', {'functionName': 'callbackCreateRpgTeam', 'parameters': [-2, None]}, 2402)
            self.assertEqual(self.plugin._next_room_request(101), ('rpg', 'changeMultipleRpgTeam', [16, 2]))
            bridge.observe('rpg', 'in', {'functionName': 'callbackChangeRpgTeam', 'parameters': [1, 16, 2]}, 2402)

            self.assertIsNone(self.plugin._next_room_request(102))
            self.assertIsNone(self.session.pending)
            self.assertIn('等待当前角色的区服信息', self.session.status)
        factory.assert_not_called()

    def test_missing_shard_times_out_after_rooms_are_ready(self):
        self.session.report_shard = None
        plugin = self.plugin
        plugin.room_only = True
        plugin.stall_seconds = 60
        with (patch('macroflow.execution.ssjj_rift_room_launch.RiftRoomLaunch') as factory,
              patch.object(plugin.battle_exit, 'find_battle', return_value=None)):
            self.assertIsNone(plugin._next_room_request(100))
            self.assertIsNone(plugin._next_room_request(159))
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertIsNone(plugin._next_room_request(160))

        self.assertIn('区服信息', plugin.workflow_restart_reason or '')
        self.assertIn('从工作流第一行重新执行', self.session.status)
        self.assertIsNone(self.session.pending)
        factory.assert_not_called()

    def test_private_shard_wait_excludes_paused_time(self):
        self.session.report_shard = None
        plugin = self.plugin
        plugin.room_only = True
        with patch.object(plugin.battle_exit, 'find_battle', return_value=None):
            plugin._next_room_request(100)
            with patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=[110, 210]):
                plugin.set_paused(True)
                plugin.set_paused(False)
            plugin._next_room_request(219)
            self.assertIsNone(plugin.workflow_restart_reason)
            plugin._next_room_request(220)
        self.assertIn('区服信息', plugin.workflow_restart_reason or '')

    def test_replaced_rpg_socket_gets_its_own_shard_wait(self):
        self.session.report_shard = None
        plugin = self.plugin
        plugin.room_only = True
        with patch.object(plugin.battle_exit, 'find_battle', return_value=None):
            plugin._next_room_request(100)
            plugin.bridge.socket_tokens['rpg'] = 3
            plugin._next_room_request(120)
            self.assertIsNone(plugin.workflow_restart_reason)
            plugin._next_room_request(139)
            self.assertIsNone(plugin.workflow_restart_reason)
            plugin._next_room_request(140)
        self.assertIn('区服信息', plugin.workflow_restart_reason or '')

    def _run_launcher_preparation(self, reciprocal_samples, *, room_only=True, close=True):
        plugin = self.plugin
        plugin.room_only = room_only
        air = plugin.recovery.lobby
        micro = Mock()
        air.parents.return_value = [micro]
        air.net_connections.return_value = [_connection(40000, 41000)]
        micro.net_connections.side_effect = reciprocal_samples
        installed = SimpleNamespace(air=Mock(process=air, pid=air.pid), micro=Mock(process=micro))
        launchers = []
        now = 100

        def construct(_lobby):
            launch = Mock(attempt=None)
            launch.background.desktop.visible = False
            launch.prepare.side_effect = lambda: ssjj_rift_launch.exact_endpoints(installed)
            launch.close.return_value = close
            launchers.append(launch)
            return launch

        def tick(stamp):
            if plugin.stop_event.is_set():
                plugin.closed.set()
                return
            request = plugin._next_room_request(stamp)
            if request is not None:
                plugin._send(*request)
                plugin.closed.set()

        def advance(_seconds):
            nonlocal now
            now += plugin.stall_seconds
            self.assertLessEqual(now, 100 + 2 * plugin.stall_seconds)

        with (patch('macroflow.execution.ssjj_rift_room_launch.RiftRoomLaunch', side_effect=construct),
              patch.object(AdventureBattleExit, 'find_battle', return_value=None),
              patch.object(plugin, 'tick', side_effect=tick), patch.object(plugin, '_send') as send,
              patch.object(plugin, '_poll_display_events'), patch.object(plugin, '_release_game_resources'),
              patch.object(plugin.closed, 'wait', side_effect=advance),
              patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=lambda: now),
              patch('macroflow.execution.adventure_plugin.tick_error_path', side_effect=OSError)):
            plugin.run()
        return launchers, send

    def test_waits_for_reciprocal_launcher_before_joining(self):
        launchers, send = self._run_launcher_preparation([[], [_connection(41000, 40000)]])

        self.assertEqual(len(launchers), 2)
        launchers[0].close.assert_called_once_with()
        launchers[0].arm.assert_not_called()
        self.assertIs(self.plugin._private_battle, launchers[1])
        send.assert_called_once_with('rpg', 'joinRpgRoom', ['1', ''])
        self.assertIsNone(self.plugin.workflow_terminal_failure)
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_persistent_missing_reciprocal_launcher_replays_only_the_workflow(self):
        for room_only in (True, False):
            with self.subTest(room_only=room_only):
                self.setUp()
                launchers, send = self._run_launcher_preparation([[], []], room_only=room_only)

                self.assertEqual(len(launchers), 2)
                for launch in launchers:
                    launch.close.assert_called_once_with()
                    launch.arm.assert_not_called()
                send.assert_not_called()
                self.assertIsNone(self.plugin._private_battle)
                if room_only:
                    self.assertIn('从工作流第一行重新执行', self.session.status)
                    self.assertIsNotNone(self.plugin.workflow_restart_reason)
                    self.assertIsNone(self.plugin.workflow_terminal_failure)
                else:
                    self.assertIsNone(self.plugin.workflow_restart_reason)
                    self.assertIsNotNone(self.plugin.workflow_terminal_failure)

    def test_failed_launcher_cleanup_retains_owner_and_prevents_join_or_replay(self):
        launchers, send = self._run_launcher_preparation([[]], close=False)

        self.assertEqual(len(launchers), 1)
        launchers[0].close.assert_called_once_with()
        launchers[0].arm.assert_not_called()
        self.assertIs(self.plugin._private_battle, launchers[0])
        send.assert_not_called()
        self.assertIsNone(self.plugin.workflow_restart_reason)
        self.assertIn('保留启动保护', self.plugin.workflow_terminal_failure)

    def _leftover_setup(self, stack):
        plugin = self.plugin
        directory = Path.cwd() / 'fixture-client'
        lobby = plugin.recovery.lobby = _process(13, directory / 'Lobby/AirLobbyPreloader.exe', 10)
        launcher = _process(21, directory / 'WDlauncher.exe', 11)
        unity = _process(22, directory / 'battle/1_64/ssjj_battleclient_unity.exe', 12)
        token = json.loads(_body(room=77, character=3_000_100_000_007))['args'].split('&')[0][3:]
        unity.name.return_value = 'ssjj_battleclient_unity.exe'
        unity.cmdline.return_value = [unity.exe(), '--la', token]
        unity.parent.return_value = launcher
        unity.parents.return_value = [launcher]
        launcher.parent.return_value = None
        lobby.parent.return_value = None
        plugin.room_only = plugin.recovery.platform_supported = True
        plugin.recovery.client = Mock(pid=12)
        plugin.bridge.master_socket = plugin.bridge.rpg_socket = None
        plugin.disconnected_since = plugin.channel_waiting_since = 0
        plugin.recovery.waiting_until = 60
        desktop = Mock(name='private-desktop')
        desktop.name = 'MacroFlowAdventure-' + 'a' * 32
        installed = SimpleNamespace(air=SimpleNamespace(created=10, current=lobby.is_running),
                                    micro=Mock(current=Mock(return_value=True)),
                                    launcher_path=Path(launcher.exe()), unity_path=Path(unity.exe()))
        stack.enter_context(patch('psutil.Process', return_value=lobby))
        stack.enter_context(patch('psutil.process_iter', side_effect=lambda *a: [unity] if unity.is_running() else []))
        stack.enter_context(patch('macroflow.execution.ssjj_rift_launch.installation', return_value=installed))
        station = Mock(EnumDesktops=Mock(return_value=[desktop.name]))
        stack.enter_context(patch('win32service.GetProcessWindowStation', return_value=station))
        stack.enter_context(patch('macroflow.execution.adventure_desktop.BackgroundDesktop', return_value=desktop))
        stack.enter_context(patch('macroflow.execution.adventure_recovery._windows_for', return_value={100: 21}))
        stack.enter_context(patch('macroflow.execution.adventure_recovery.window_snapshot', return_value={}))
        membership = stack.enter_context(patch('macroflow.execution.ssjj_private_desktop.owns_private_unity_windows',
                                               return_value=True))
        log = stack.enter_context(patch('macroflow.execution.adventure_battle_exit._battle_launch_log', return_value=(
            '18:10:00,883 Now Send LoginData To Server,RoomId 77',
            '18:10:00,982 TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0',
        )))
        stack.enter_context(patch.object(plugin, '_network_failure', return_value=False))
        stack.enter_context(patch.object(plugin.bridge, 'probe_master'))
        close = stack.enter_context(patch('macroflow.execution.adventure_recovery.close_windows'))
        return lobby, unity, desktop, membership, log, close

    def test_old_failed_private_battle_is_closed_and_same_step_resumes(self):
        with ExitStack() as stack:
            lobby, unity, desktop, _, _, close = self._leftover_setup(stack)
            bridge, session = self.plugin.bridge, self.plugin.session
            self.plugin.tick(61)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            close.assert_called_once_with({22}, desktop)
            self.plugin.tick(62)
            unity.terminate.assert_not_called()

            unity.is_running.return_value = False
            self.plugin.tick(63)

            self.assertIsNone(self.plugin.workflow_restart_reason)
            self.assertIs(self.plugin.bridge, bridge)
            self.assertIs(self.plugin.session, session)
            self.assertIs(self.plugin.recovery.lobby, lobby)
            self.assertGreater(self.plugin.recovery.waiting_until, 63)
            bridge.probe_master.assert_called_once()
            close.assert_called_once()

            bridge.master_socket = 'master'
            with patch.object(bridge, 'probe_rpg'), patch.object(bridge, 'enter_adventure') as enter, \
                    patch.object(self.plugin, '_query_lobby_account'), \
                    patch.object(self.plugin.entry, 'step', return_value=True):
                self.plugin.tick(64)

            enter.assert_called_once_with(self.plugin.activity_stop)
            self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_old_battle_without_private_proof_waits_past_connection_deadline(self):
        with ExitStack() as stack:
            _, unity, _, membership, _, close = self._leftover_setup(stack)
            membership.return_value = False
            self.plugin.tick(61)
            self.plugin.tick(180)

            self.assertIsNone(self.plugin.workflow_restart_reason)
            close.assert_not_called()
            unity.terminate.assert_not_called()

    def test_init_during_old_private_battle_close_grace_prevents_termination(self):
        with ExitStack() as stack:
            _, unity, desktop, _, log, close = self._leftover_setup(stack)
            self.plugin.tick(61)
            close.assert_called_once_with({22}, desktop)
            log.return_value += ('18:10:02,000 OnGameinitDataHandler - Receive Data',)
            self.plugin.tick(65)

            self.assertIsNone(self.plugin.workflow_restart_reason)
            close.assert_called_once()
            unity.terminate.assert_not_called()

    def test_gap_in_old_battle_scan_does_not_confirm_an_unowned_active_room(self):
        with ExitStack() as stack:
            _, unity, _, membership, _, close = self._leftover_setup(stack)
            membership.return_value = False
            self.session.phase = 'occupied'
            self.plugin.tick(61)
            with patch('psutil.process_iter', return_value=[]):
                self.plugin.tick(62)

            self.assertEqual(self.session.phase, 'occupied')
            self.assertIsNone(self.session.battle_returned_at)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            self.assertTrue(unity.is_running())
            close.assert_not_called()

    def test_other_live_launcher_owner_and_multiple_candidates_are_left_alone(self):
        with ExitStack() as stack:
            _, unity, _, _, _, close = self._leftover_setup(stack)
            unity.parent().parent.return_value = Mock(pid=11)
            self.plugin.tick(61)
            unity.parent().parent.return_value = None
            other = Mock(pid=23)
            other.name.return_value, other.exe.return_value = unity.name(), unity.exe()
            other.parents.return_value = [unity.parent()]
            with patch('psutil.process_iter', return_value=[unity, other]):
                self.plugin.tick(62)

            self.assertIsNone(self.plugin.workflow_restart_reason)
            close.assert_not_called()
            unity.terminate.assert_not_called()
            other.terminate.assert_not_called()

    def test_reused_pid_and_stop_during_grace_prevent_termination(self):
        for changed in ('creation', 'stop', 'pause'):
            with self.subTest(changed=changed), ExitStack() as stack:
                self.setUp()
                _, unity, _, _, _, close = self._leftover_setup(stack)
                self.plugin.tick(61)
                if changed == 'creation':
                    unity.create_time.return_value = 19
                elif changed == 'stop':
                    self.plugin.stop_event.set()
                else:
                    self.plugin.set_paused(True)
                self.plugin.tick(65)

                close.assert_called_once()
                unity.terminate.assert_not_called()

    def test_confirmed_old_failed_battle_escalates_only_once_and_keeps_waiting(self):
        with ExitStack() as stack:
            _, unity, _, _, _, close = self._leftover_setup(stack)
            for now in (61, 62, 65, 66):
                self.plugin.tick(now)

            self.assertIsNone(self.plugin.workflow_restart_reason)
            close.assert_called_once()
            unity.terminate.assert_called_once_with()
            self.plugin.bridge.probe_master.assert_not_called()

    def test_no_old_battle_preserves_unrelated_connection_timeout(self):
        with ExitStack() as stack:
            _, unity, _, _, _, close = self._leftover_setup(stack)
            unity.is_running.return_value = False
            self.plugin.tick(61)

            self.assertIn('大厅或冒险连接持续异常', self.plugin.workflow_restart_reason)
            close.assert_not_called()

    def test_private_option_does_not_minimize_the_lobby(self):
        self.plugin.recovery.directory = object()
        self.plugin.recovery.page = 'battle'
        self.plugin.hide_after_battle = True
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            self.plugin._keep_game_minimized(100)
        minimize.assert_not_called()

    def test_confirmed_network_loss_requests_workflow_replay_with_the_private_fence_retained(self):
        self.plugin.room_only = True
        self.plugin.bridge.connection_lost = True
        launch = self.plugin._private_battle = Mock()
        launch.background.desktop.visible = False
        launch.close.return_value = False
        self.plugin._recover_network('大厅或冒险连接已断开')
        self.assertEqual(self.plugin.workflow_restart_reason, '大厅或冒险连接已断开')
        self.assertIsNone(self.plugin.workflow_terminal_failure)
        with self.assertRaisesRegex(RuntimeError, '保留启动保护'):
            self.plugin._close_private_battle()
        launch.background.cancel_pending.assert_called_once_with()
        self.assertIs(self.plugin._private_battle, launch)

    def test_pending_private_battle_replays_workflow_when_polling_deadline_expires(self):
        self.plugin.room_only = True
        launch = self.plugin._private_battle = Mock()
        launch.background.desktop.visible = False
        launch.close.return_value = False
        self.plugin.failure_stage = '同步大厅、冒险及房间状态'
        self.plugin.tick_error_since = 0
        pending = OwnedRiftProcessPending('本局后台启动或战斗进程收尾尚未确认')

        with (patch('macroflow.execution.adventure_plugin.time.monotonic',
                    return_value=self.plugin.stall_seconds),
              patch.object(self.plugin, 'stop') as stop):
            self.assertFalse(self.plugin._note_tick_error(pending))
            stop.assert_not_called()

        reason = '同步大厅、冒险及房间状态持续异常：本局后台启动或战斗进程收尾尚未确认'
        self.assertEqual(self.plugin.workflow_restart_reason, reason)
        self.assertIsNone(self.plugin.workflow_terminal_failure)
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertTrue(self.session.running)
        with self.assertRaisesRegex(RuntimeError, '保留启动保护'):
            self.plugin._close_private_battle()
        launch.background.cancel_pending.assert_called_once_with()
        self.assertIs(self.plugin._private_battle, launch)

    def test_standalone_private_network_loss_does_not_request_workflow_replay(self):
        self.plugin.bridge.connection_lost = True
        self.plugin._private_battle = Mock()
        with patch.object(self.plugin, '_stop_private_battle') as stop:
            self.plugin._recover_network('大厅或冒险连接已断开')
        stop.assert_called_once()
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def test_failed_prepost_arm_does_not_allow_sending_the_join(self):
        with patch('macroflow.execution.ssjj_rift_room_launch.RiftRoomLaunch') as factory, \
                patch('macroflow.execution.adventure_plugin.AdventureBattleExit.find_battle', return_value=None):
            launch = factory.return_value
            launch.attempt = None
            launch.arm.return_value = False
            request = self.plugin._next_room_request(100)
            with self.assertRaises(SendContextChanged):
                self.plugin._join_still_allowed(self.session, self.session.target, *request[1:])

    def _native_arm_fixture(self, stack):
        self.plugin.bridge.script = Mock()
        wire = mock_packet_send(self.plugin.bridge)
        desktop = Mock(visible=False)
        air = SimpleNamespace(process=self.plugin.recovery.lobby, path=Path('fixture/AirLobbyPreloader.exe'))
        installed = SimpleNamespace(air=air)
        endpoint = {'pid': air.process.pid, 'local': 40000, 'remote': 41000}
        sessions = [Mock(), Mock()]
        exports = [session.create_script.return_value.exports_sync for session in sessions]
        for agent in exports:
            agent.status.return_value = {'heartbeats': 1, 'armed': False, 'transport_error': False, 'foreign_tuple': 0}
            agent.arm.return_value = agent.dispose.return_value = agent.reset.return_value = True
        frida = SimpleNamespace(attach=Mock(side_effect=sessions), __version__='17.26.1')
        stack.enter_context(patch.dict('sys.modules', frida=frida))
        stack.enter_context(patch.object(ssjj_rift_background, 'installation', return_value=installed))
        stack.enter_context(patch.object(ssjj_rift_background, 'exact_endpoints', return_value=endpoint))
        stack.enter_context(patch.object(ssjj_rift_background, 'BackgroundDesktop', return_value=desktop))
        stack.enter_context(patch.object(ssjj_rift_background, 'is_private_desktop', return_value=True))
        stack.enter_context(patch.object(ssjj_rift_launch, 'exact_endpoints', return_value=endpoint))
        stack.enter_context(patch.object(ssjj_rift_launch, 'launcher_environment', return_value={'SSJJ_PORT': '41000'}))
        stack.enter_context(patch.object(ssjj_rift_launch, 'frida_native_deadline', return_value=nullcontext()))
        stack.enter_context(patch.object(ssjj_rift_launch, 'wait_battle_agent', return_value=True))
        detach = Mock()
        detach.wait.return_value = True
        stack.enter_context(patch.object(ssjj_rift_launch, 'BattleSessionDetach', return_value=detach))
        stack.enter_context(patch.object(AdventureBattleExit, 'find_battle', return_value=None))
        return wire, exports, endpoint

    def test_definitely_unarmed_join_reprepares_before_selecting_again(self):
        for preflight_failed in (False, True):
            with self.subTest(preflight_failed=preflight_failed), ExitStack() as stack:
                self.setUp()
                wire, (first, second), endpoint = self._native_arm_fixture(stack)
                request = self.plugin._next_room_request(100)
                old = self.plugin._private_battle
                if preflight_failed:
                    endpoint['local'] = 40001
                else:
                    first.arm.return_value = False

                with self.assertRaisesRegex(_PrivateLauncherPreparationPending, '未发送进房请求'):
                    self.plugin._send(*request)

                wire.assert_not_called()
                self.assertEqual(first.arm.call_count, int(not preflight_failed))
                first.reset.assert_not_called()
                first.dispose.assert_called_once_with()
                self.assertIsNone(old.attempt)
                self.assertIsNone(self.plugin._private_battle)
                self.assertIsNone(self.session.pending)
                self.assertEqual(self.session.phase, 'idle')
                self.assertIsNone(self.plugin.workflow_terminal_failure)
                self.assertFalse(self.plugin.stop_event.is_set())

                self.session.rooms = {'2': room('2')}
                self.plugin._send(*self.plugin._next_room_request(101))

                second.arm.assert_called_once_with()
                wire.assert_called_once_with('rpg', list(encode_rpc('joinRpgRoom', ['2', ''])), 2)
                self.assertEqual(self.plugin._private_battle.attempt.room, '2')

    def test_definitely_unarmed_join_stops_if_old_protection_cannot_detach(self):
        with ExitStack() as stack:
            wire, (first, second), _ = self._native_arm_fixture(stack)
            first.arm.return_value = first.dispose.return_value = False
            request = self.plugin._next_room_request(100)
            old = self.plugin._private_battle

            with self.assertRaisesRegex(SendContextChanged, '未确认旧启动保护已释放'):
                self.plugin._send(*request)

            self.assertIs(self.plugin._private_battle, old)
            self.assertIsNone(old.attempt)
            self.assertTrue(self.plugin.stop_event.is_set())
            wire.assert_not_called()
            second.arm.assert_not_called()

    def test_ambiguous_native_arm_does_not_send_or_release_the_fence(self):
        for failure in ('timeout', 'changed', 'invalid_reply'):
            with self.subTest(failure=failure), ExitStack() as stack:
                self.setUp()
                wire, (first, second), endpoint = self._native_arm_fixture(stack)
                if failure == 'timeout':
                    first.arm.side_effect = TimeoutError('opaque data')
                elif failure == 'changed':
                    def lose_binding():
                        endpoint['local'] = 40001
                        return True
                    first.arm.side_effect = lose_binding
                else:
                    first.arm.return_value = None
                request = self.plugin._next_room_request(100)
                old = self.plugin._private_battle

                with self.assertRaisesRegex(SendContextChanged, '启动保护状态未确认'):
                    self.plugin._send(*request)

                self.assertTrue(self.plugin.stop_event.is_set())
                self.assertNotIn('opaque data', self.plugin.workflow_terminal_failure)
                self.assertEqual(old.attempt.room, '1')
                with self.assertRaisesRegex(RuntimeError, '保留启动保护'):
                    self.plugin._close_private_battle()
                self.assertIs(self.plugin._private_battle, old)
                first.reset.assert_not_called()
                first.dispose.assert_not_called()
                second.arm.assert_not_called()
                wire.assert_not_called()

    def test_refusing_a_second_join_does_not_reset_the_existing_arm(self):
        with ExitStack() as stack:
            wire, (first, _), _ = self._native_arm_fixture(stack)
            request = self.plugin._next_room_request(100)
            self.plugin._send(*request)
            first.status.return_value['armed'] = True
            old = self.plugin._private_battle.attempt

            with self.assertRaises(SendContextChanged):
                self.plugin._send(*request)

            wire.assert_called_once()
            self.assertIs(self.plugin._private_battle.attempt, old)
            first.reset.assert_not_called()

    def test_cold_private_battle_mode_starts_lobby_on_user_desktop(self):
        recovery = AdventureRecovery()
        recovery.target_server_id = 1
        recovery.client_entry = Mock()
        recovery.client_entry.is_file.return_value = True
        recovery.platform_supported = True
        recovery.starting_clients = Mock(return_value=[])
        previous_desktop = recovery.desktop = Mock()
        with patch('macroflow.execution.adventure_recovery.launch_on_user_desktop') as launch, \
                patch('macroflow.execution.adventure_recovery.microclient_launch_env', return_value={}), \
                patch('macroflow.execution.adventure_recovery.BackgroundDesktop') as desktop:
            recovery._launch(self.plugin.stop_event, lobby_on_user_desktop=True)
        launch.assert_called_once()
        desktop.assert_not_called()
        previous_desktop.close.assert_called_once()
        self.assertIsNone(recovery.desktop)
        self.assertIs(recovery.launched, launch.return_value)

    def test_owned_launch_waits_for_join_start_engine_and_unpaused_state(self):
        with patch('macroflow.execution.ssjj_rift_room_launch.RiftBackground') as factory, \
                patch('macroflow.execution.adventure_plugin.AdventureBattleExit.find_battle', return_value=None):
            background = factory.return_value
            background.prepare.return_value = background.arm.return_value = True
            background.guarded_process = None
            request = self.plugin._next_room_request(100)
            self.assertTrue(self.plugin._join_still_allowed(self.session, self.session.target, *request[1:]))
            self.plugin._advance_private_battle(101)
            background.start.assert_not_called()
            self.session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [1]})
            self.session.receive({'functionName': 'callBackStartRpgGame', 'parameters': ['1']})
            self.plugin._advance_private_battle(102)
            background.start.assert_not_called()
            self.plugin.bridge.battle_engine = 1
            self.plugin.paused = True
            self.plugin._advance_private_battle(103)
            background.start.assert_not_called()
            self.plugin.paused = False
            self.plugin._advance_private_battle(104)
            background.start.assert_called_once()
            self.assertEqual(background.start.call_args.args, ('1', 3_000_100_000_007))

    def test_refused_private_join_allows_next_room_only_without_a_captured_launch(self):
        for captured in (False, True):
            with self.subTest(captured=captured):
                self.setUp()
                self.plugin.room_only = True
                self.plugin._selection_stamp = self.plugin._config_stamp()
                self.plugin.last_master_socket = 'master'
                self.plugin.last_rpg_socket = 'rpg'
                self.plugin.last_master = self.plugin.last_rooms = 100
                with patch('macroflow.execution.ssjj_rift_room_launch.RiftBackground') as factory, \
                        patch('macroflow.execution.adventure_plugin.AdventureBattleExit.find_battle',
                              return_value=None), \
                        patch.object(self.plugin.network_entry, '_capture', return_value=None), \
                        patch.object(self.plugin.recovery, 'observe'), \
                        patch.object(self.plugin, '_send') as send:
                    background = factory.return_value
                    background.prepare.return_value = background.arm.return_value = True
                    background.guarded_process = background.desktop = None
                    background.suppressed_without_child = False
                    background.status.return_value = {'state': 'captured' if captured else 'armed',
                                                      'captured': captured}
                    background.reset.return_value = True
                    request = self.plugin._next_room_request(100)
                    self.assertTrue(self.plugin._join_still_allowed(self.session, self.session.target, *request[1:]))
                    self.session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [-1]})
                    self.session.rooms['2'] = room('2')
                    if captured:
                        with self.assertRaises(OwnedRiftProcessPending):
                            self.plugin.tick(101)
                        background.reset.assert_not_called()
                        send.assert_not_called()
                        self.assertEqual(self.plugin._private_battle.attempt.room, '1')
                    else:
                        self.plugin.tick(101)
                        send.assert_called_once_with('rpg', 'joinRpgRoom', ['2', ''])
                        background.reset.assert_called_once_with(terminal=True)

    def _join_timeout_fixture(self, stack):
        plugin, session, bridge = self.plugin, self.session, self.plugin.bridge
        plugin.room_only = True
        plugin._selection_stamp = plugin._config_stamp()
        bridge.script = Mock()
        wire = mock_packet_send(bridge)
        session.rooms['2'] = room('2')
        session.clock = Mock(return_value=100)
        factory = stack.enter_context(patch('macroflow.execution.ssjj_rift_room_launch.RiftBackground'))
        find_battle = stack.enter_context(patch.object(AdventureBattleExit, 'find_battle', return_value=None))
        stack.enter_context(patch.object(plugin.network_entry, '_capture', return_value=None))
        stack.enter_context(patch.object(plugin.recovery, 'observe'))
        stack.enter_context(patch.object(plugin, '_query_lobby_account'))
        background = factory.return_value
        background.prepare.return_value = background.arm.return_value = background.reset.return_value = True
        background.guarded_process = background.desktop = None
        background.status.return_value = {'state': 'armed', 'captured': False}

        def receive(name, *parameters):
            with bridge.lock:
                bridge.observe('rpg', 'in', {'functionName': name, 'parameters': list(parameters)}, 2400)

        def sent(name, *parameters):
            packet = list(encode_rpc(name, list(parameters)))
            return sum(args[1] == packet for args, _ in wire.call_args_list)

        def tick(now):
            session.clock.return_value = now
            plugin.tick(now)

        tick(100)
        self.assertEqual(sent('joinRpgRoom', '1', ''), 1)
        receive('callbackEnterRpgServerSuccess', False)
        for check in range(JOIN_CHECKS):
            tick(100 + ROOM_ACK_SECONDS + check * JOIN_CHECK_SECONDS)
            receive('callbackGetRpgRoomList', [room(), room('2')])
            self.assertTrue(session.running)
            self.assertEqual(sent('leaveRpgTeam'), 0)
        self.assertEqual(sent('getRpgRoomList'), 1 + JOIN_CHECKS)  # Initial room refresh and three checks.
        return (100 + ROOM_ACK_SECONDS + JOIN_CHECKS * JOIN_CHECK_SECONDS,
                tick, receive, sent, find_battle, background)

    def test_unconfirmed_private_join_keeps_running_and_switches_after_leave_and_refresh(self):
        plugin, session = self.plugin, self.session
        plugin.stall_seconds = 3 * ROOM_ACK_SECONDS
        with ExitStack() as stack:
            now, tick, receive, sent, _, background = self._join_timeout_fixture(stack)
            tick(now)
            self.assertTrue(session.running)
            self.assertFalse(plugin.stop_event.is_set())
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertIsNone(plugin.workflow_terminal_failure)
            self.assertEqual(sent('leaveRpgTeam'), 1)
            receive('callbackJoinRpgRoom', 1)
            receive('callbackGetRpgRoomList', [room(), room('2')])
            now += 2 * ROOM_ACK_SECONDS
            tick(now)
            self.assertTrue(session.running)
            self.assertEqual(sent('leaveRpgTeam'), 1)
            self.assertEqual(sent('joinRpgRoom', '2', ''), 0)
            background.reset.assert_not_called()
            receive('callbackLeaveRpgTeam')
            receive('callBackStartRpgGame', '1')
            receive('callbackEnterRpgServerSuccess', False)
            tick(now)
            self.assertEqual(sent('joinRpgRoom', '2', ''), 0)
            receive('callbackGetRpgRoomList', [room(), room('2')])
            now += 1
            tick(now)
            receive('callbackCreateRpgTeam', 1, {'rpgGameDifficultyId': room()['rpgGameDifficultyId'],
                                                'multipleId': room()['multipleId']})
            now += 1
            tick(now)
            self.assertEqual(sent('joinRpgRoom', '1', ''), 1)
            self.assertEqual(sent('joinRpgRoom', '2', ''), 1)
            background.reset.assert_called_once_with(terminal=True)

    def test_unresolved_join_recovery_replays_the_workflow(self):
        for state in ('capture', 'missing_channel', 'missing_leave', 'missing_list', 'private_retirement'):
            with self.subTest(state=state), ExitStack() as stack:
                self.setUp()
                plugin = self.plugin
                now, tick, receive, sent, _, background = self._join_timeout_fixture(stack)
                if state == 'capture':
                    background.status.return_value = {'state': 'captured', 'captured': True}
                elif state == 'missing_channel':
                    plugin.bridge.rpg_authenticated = False
                tick(now)
                expected_leave = int(state in ('missing_leave', 'missing_list', 'private_retirement'))
                self.assertEqual(sent('leaveRpgTeam'), expected_leave)
                if state in ('missing_list', 'private_retirement'):
                    receive('callbackLeaveRpgTeam')
                if state == 'private_retirement':
                    background.status.return_value = {'state': 'lost', 'captured': False}
                    receive('callbackGetRpgRoomList', [room(), room('2')])
                tick(now + plugin.stall_seconds - 1)
                self.assertIsNone(plugin.workflow_restart_reason)
                tick(now + plugin.stall_seconds)
                self.assertIn('进房状态', plugin.workflow_restart_reason or '')
                self.assertIsNone(plugin.workflow_terminal_failure)
                self.assertFalse(plugin.stop_event.is_set())
                self.assertEqual(sent('leaveRpgTeam'), expected_leave)
                self.assertEqual(sent('joinRpgRoom', '2', ''), 0)
                if state != 'missing_list':
                    background.reset.assert_not_called()

    def test_join_recovery_timeout_pauses_and_does_not_restart_after_f12(self):
        plugin = self.plugin
        with ExitStack() as stack:
            now, tick, _, sent, _, _ = self._join_timeout_fixture(stack)
            tick(now)
            clock = stack.enter_context(patch('macroflow.execution.adventure_plugin.time.monotonic'))
            clock.return_value = now + 5
            plugin.set_paused(True)
            clock.return_value += plugin.stall_seconds * 2
            tick(clock.return_value)
            self.assertIsNone(plugin.workflow_restart_reason)
            plugin.set_paused(False)
            tick(clock.return_value + plugin.stall_seconds - 6)
            self.assertIsNone(plugin.workflow_restart_reason)
            plugin.stop()
            tick(clock.return_value + plugin.stall_seconds)
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertEqual(sent('leaveRpgTeam'), 1)

    def test_join_recovery_does_not_send_a_new_leave_at_the_replay_deadline(self):
        plugin = self.plugin
        with ExitStack() as stack:
            now, tick, _, sent, _, background = self._join_timeout_fixture(stack)
            background.status.return_value = {'state': 'captured', 'captured': True}
            tick(now)
            background.status.return_value = {'state': 'armed', 'captured': False}
            tick(now + plugin.stall_seconds)
            self.assertIsNotNone(plugin.workflow_restart_reason)
            self.assertEqual(sent('leaveRpgTeam'), 0)

    def test_standalone_join_recovery_has_no_workflow_to_replay(self):
        plugin = self.plugin
        with ExitStack() as stack:
            now, tick, _, sent, _, _ = self._join_timeout_fixture(stack)
            plugin.room_only = False
            tick(now)
            tick(now + 2 * plugin.stall_seconds)
            self.assertTrue(self.session.running)
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertEqual(sent('leaveRpgTeam'), 1)

    def _admitted_private_room(self, *, suppressed=False):
        plugin, session = self.plugin, self.session
        plugin.room_only = True
        session.target = session.joined_room = room()
        session.phase, session.entered_at = 'occupied', 100
        launch = plugin._private_battle = Mock(process=None, bound_process=None)
        launch.attempt = SimpleNamespace(target=session.target, session=session, previous_return=None, room='1')
        launch.same_connection.return_value = True
        launch.confirm_suppressed_without_child.return_value = suppressed
        launch.background.suppressed_without_child = suppressed
        launch.background.status.return_value = {'state': 'captured', 'captured': True}
        return launch

    def test_unconfirmed_private_start_replays_only_after_the_loading_timeout(self):
        for pending in ('none', 'suppression', 'launch'):
            with self.subTest(pending=pending):
                self.setUp()
                launch = self._admitted_private_room()
                if pending == 'suppression':
                    launch.confirm_suppressed_without_child.side_effect = OwnedRiftProcessPending('归属待确认')
                if pending == 'launch':
                    launch.advance.side_effect = OwnedRiftProcessPending('启动待确认')
                self.assertTrue(self.plugin._advance_private_battle(189))
                self.assertIsNone(self.plugin.workflow_restart_reason)
                self.assertTrue(self.plugin._advance_private_battle(190))
                self.assertIn('本局私有 Unity 启动未获确认', self.plugin.workflow_restart_reason or '')
                self.assertIsNone(self.plugin.workflow_terminal_failure)
                self.assertFalse(self.plugin.stop_event.is_set())
                launch.reset_terminal.assert_not_called()

    def test_uncaptured_private_start_leaves_then_retires_in_the_same_step(self):
        plugin, session = self.plugin, self.session
        launch = self._admitted_private_room()
        launch.background.status.return_value = {'state': 'armed', 'captured': False, 'error': None,
                                                 'launcher_pid': None, 'unity_pid': None,
                                                 'blocked_start_requests': 0, 'cursor_hooks': 0}
        with patch.object(AdventureBattleExit, 'find_battle', return_value=None):
            self.assertTrue(plugin._advance_private_battle(190))
            self.assertEqual(session.phase, 'leaving_team')
            self.assertIs(session.join_timeout_leave, launch.attempt.target)
            self.assertIsNone(plugin.workflow_restart_reason)
            with patch.object(plugin, '_send') as send:
                self.assertTrue(plugin._advance_private_battle(191))
            send.assert_called_once_with('rpg', 'leaveRpgTeam', [])
            session.clock = Mock(return_value=192)
            session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
            launch.reset_terminal.side_effect = lambda: setattr(launch, 'attempt', None) or True
            self.assertFalse(plugin._advance_private_battle(192))
        self.assertIsNone(plugin.workflow_restart_reason)
        self.assertEqual(session.phase, 'idle')
        self.assertTrue(session.join_sync_pending)
        launch.reset_terminal.assert_called_once_with()

    def test_uncaptured_private_start_requires_no_foreign_battle_and_fresh_evidence(self):
        for change in ('foreign', 'captured', 'connection', 'stop'):
            with self.subTest(change=change):
                self.setUp()
                launch = self._admitted_private_room()
                launch.background.status.return_value = {'state': 'armed', 'captured': False}
                if change == 'foreign':
                    launch._reject_foreign_unity.side_effect = BattleProcessPending('其他 Unity')
                elif change == 'captured':
                    launch._reject_foreign_unity.side_effect = lambda _process: setattr(
                        launch.background.status, 'return_value', {'state': 'captured', 'captured': True})
                elif change == 'connection':
                    launch._reject_foreign_unity.side_effect = lambda _process: setattr(
                        launch.same_connection, 'return_value', False)
                else:
                    launch._reject_foreign_unity.side_effect = lambda _process: self.plugin.stop_event.set()
                with patch.object(AdventureBattleExit, 'find_battle', return_value=None):
                    self.plugin._advance_private_battle(190)
                self.assertEqual(self.session.phase, 'occupied')
                self.assertIsNone(self.session.join_timeout_leave)

    def test_uncaptured_leave_rechecks_evidence_before_posting(self):
        launch = self._admitted_private_room()
        launch.background.status.return_value = {'state': 'armed', 'captured': False}
        launch.find_battle.side_effect = OwnedRiftProcessPending('启动待确认')
        self.session.phase = 'leaving_team'
        self.session.join_timeout_leave = self.session.target
        guard = self.plugin._restore_leave_guard()
        with patch.object(AdventureBattleExit, 'find_battle', return_value=None):
            self.assertTrue(guard())
            launch.background.status.return_value = {'state': 'captured', 'captured': True}
            with self.assertRaises(OwnedRiftProcessPending):
                guard()

    def test_owned_private_startup_suppresses_workflow_guards_until_display_is_ready(self):
        self._admitted_private_room()
        self.assertTrue(self.plugin.private_startup_pending)
        self.plugin._private_battle_display_ready = True
        self.assertFalse(self.plugin.private_startup_pending)
        self.plugin._private_battle_display_ready = False
        self.plugin._private_battle.bound_process = object()
        self.assertFalse(self.plugin.private_startup_pending)
        self.plugin._private_battle.bound_process = None
        self.session.battle_loaded = True
        self.assertFalse(self.plugin.private_startup_pending)
        self.session.battle_loaded = False
        self.plugin._private_battle.attempt.session = object()
        self.assertFalse(self.plugin.private_startup_pending)

    def test_room_loop_holds_global_clicks_only_during_adventure_private_startup(self):
        for label in ('冒险自动进房', '次元裂隙'):
            with self.subTest(label=label):
                playback = PlaybackService()
                plugin = Mock(thread=None, private_startup_pending=True)
                snapshots = 0

                def snapshot():
                    nonlocal snapshots
                    snapshots += 1
                    if snapshots == 1:
                        plugin.private_startup_pending = False
                    else:
                        playback.player.stop_event.set()
                    return {'running': True, 'room_count': 1, 'status': 'waiting'}

                plugin.snapshot.side_effect = snapshot
                playback.player.on_guard_poll = Mock(return_value=None)
                _run_room_plugin(playback, plugin, Mock(), label=label, activity=label)
                self.assertEqual(playback.player.on_guard_poll.call_count, 1 if label == '冒险自动进房' else 2)

    def test_startup_beginning_during_global_recognition_discards_the_click(self):
        playback = PlaybackService()
        plugin = Mock(thread=None, private_startup_pending=False)

        def poll():
            plugin.private_startup_pending = True
            return {'actions': []}

        def snapshot():
            playback.player.stop_event.set()
            return {'running': True}

        playback.player.on_guard_poll = Mock(side_effect=poll)
        playback.player.handle_guard_hit = Mock()
        plugin.snapshot.side_effect = snapshot
        _run_room_plugin(playback, plugin, Mock(), label='冒险自动进房', activity='冒险挂机')
        playback.player.handle_guard_hit.assert_not_called()

    def test_startup_beginning_during_claim_releases_the_interval_plugin(self):
        playback = PlaybackService()
        plugin = Mock(thread=None, private_startup_pending=False)
        complete = Mock()

        def poll():
            plugin.private_startup_pending = True
            return {'actions': [], '_plugin_complete': complete}

        def snapshot():
            playback.player.stop_event.set()
            return {'running': True}

        playback.player.on_guard_poll = Mock(side_effect=poll)
        playback.player.handle_guard_hit = Mock()
        plugin.snapshot.side_effect = snapshot
        _run_room_plugin(playback, plugin, Mock(), label='冒险自动进房', activity='冒险挂机')
        playback.player.handle_guard_hit.assert_not_called()
        complete.assert_called_once_with(False)

    def test_foreground_guard_is_skipped_after_battle_ready_and_background_guard_runs(self):
        playback = PlaybackService()
        playback.player._background_no_focus = True
        plugin = Mock(thread=None, private_startup_pending=False)
        denied = {'log_subject': '第一名分数为0', 'actions': [{'type': 'key_press', 'name': 'ESC'}]}
        background = {'log_subject': '后台弹窗', 'actions': []}
        playback.player.on_guard_poll = Mock(side_effect=[denied, denied, background, None])
        playback.player.handle_guard_hit = Mock(side_effect=[NoFocusError('当前动作需要前台输入'),
                                                            NoFocusError('当前动作需要前台输入'), None])
        snapshots = 0

        def snapshot():
            nonlocal snapshots
            snapshots += 1
            if snapshots == 4:
                playback.player.stop_event.set()
            return {'running': True, 'room_count': 1, 'status': 'Unity 战斗已就绪'}

        plugin.snapshot.side_effect = snapshot
        progress = Mock()
        _run_room_plugin(playback, plugin, progress, label='冒险自动进房', activity='冒险挂机')
        self.assertEqual(playback.player.handle_guard_hit.call_count, 3)
        self.assertEqual(playback.player.handle_guard_hit.call_args.args[0], background)
        denied_messages = [str(call.args[0]) for call in progress.call_args_list if '第一名分数为0' in str(call)]
        self.assertEqual(len(denied_messages), 1)
        self.assertIn('当前动作需要前台输入', denied_messages[0])
        plugin.stop_without_return.assert_not_called()

    def test_other_room_plugin_or_focus_mode_still_reports_guard_failure(self):
        for label, no_focus in (('次元裂隙', True), ('冒险自动进房', False)):
            with self.subTest(label=label, no_focus=no_focus):
                playback = PlaybackService()
                playback.player._background_no_focus = no_focus
                plugin = Mock(thread=None, private_startup_pending=False)
                playback.player.on_guard_poll = Mock(return_value={'actions': []})
                playback.player.handle_guard_hit = Mock(side_effect=NoFocusError('后台绑定待确认'))
                with self.assertRaisesRegex(NoFocusError, '后台绑定待确认'):
                    _run_room_plugin(playback, plugin, Mock(), label=label, activity=label)

    def test_suppressed_private_start_leaves_in_place_and_waits_for_cleanup(self):
        for phase in ('leave_pending', 'retired'):
            with self.subTest(phase=phase):
                self.setUp()
                launch = self._admitted_private_room(suppressed=True)
                self.assertTrue(self.plugin._advance_private_battle(190))
                self.assertEqual(self.session.phase, 'leaving_team')
                self.assertIsNone(self.plugin.workflow_restart_reason)
                with patch.object(self.plugin, '_send') as send:
                    self.assertTrue(self.plugin._advance_private_battle(191))
                    self.assertTrue(self.plugin._advance_private_battle(209))
                send.assert_called_once_with('rpg', 'leaveRpgTeam', [])
                if phase == 'retired':
                    self.session.clock = Mock(return_value=209)
                    self.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
                    launch.reset_terminal.side_effect = lambda: setattr(launch, 'attempt', None) or True
                    self.assertFalse(self.plugin._advance_private_battle(210))
                    launch.reset_terminal.assert_called_once_with()
                    self.assertIsNone(self.plugin.workflow_restart_reason)
                else:
                    self.assertTrue(self.plugin._advance_private_battle(210))
                    self.assertIn('退队', self.plugin.workflow_restart_reason or '')
                    launch.reset_terminal.assert_not_called()

    def test_lifecycle_change_during_private_start_timeout_does_not_request_replay(self):
        for change in ('stop', 'pause', 'generation'):
            with self.subTest(change=change):
                self.setUp()
                launch = self._admitted_private_room()

                def replace_context():
                    if change == 'stop':
                        self.plugin.stop_event.set()
                    elif change == 'pause':
                        self.plugin.paused = True
                    else:
                        self.plugin.generation += 1
                    return True

                launch.confirm_suppressed_without_child.side_effect = replace_context
                self.assertTrue(self.plugin._advance_private_battle(190))
                self.assertIsNone(self.plugin.workflow_restart_reason)
                self.assertEqual(self.session.phase, 'occupied')

    def test_standalone_private_start_timeout_has_no_workflow_to_replay(self):
        self._admitted_private_room()
        self.plugin.room_only = False
        with self.assertRaisesRegex(RuntimeError, '本局私有 Unity 启动未获确认'):
            self.plugin._advance_private_battle(190)
        self.assertIsNone(self.plugin.workflow_restart_reason)

    def _admitted_rpg_handoff(self, stack):
        plugin, session, bridge = self.plugin, self.session, self.plugin.bridge
        plugin.room_only = True
        session.clock = Mock(return_value=100)
        session.phase, session.pending, session.target = 'joining', ('joinRpgRoom', 120), room()
        factory = stack.enter_context(patch('macroflow.execution.ssjj_rift_room_launch.RiftBackground'))
        stack.enter_context(patch.object(AdventureBattleExit, 'find_battle', return_value=None))
        launch = plugin._private_battle = RiftRoomLaunch(plugin.recovery.lobby)
        background = factory.return_value
        background.guarded_process = None
        background.status.return_value = {'state': 'launching'}
        self.assertTrue(launch.arm(bridge, session, session.target))
        session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [1]})
        session.receive({'functionName': 'callBackStartRpgGame', 'parameters': ['1']})
        bridge.battle_engine = 1
        self.assertTrue(launch.advance(bridge, session, allowed=lambda: True))
        plugin.recovery.client = Mock(pid=12, **{'children.return_value': []})
        plugin.recovery.lobby.net_connections.return_value = []
        playback = PlaybackService()
        watch = network.GameNetworkWatch(playback.player, lifecycle_lock=plugin.lifecycle_lock,
                                         stop_generation=lambda: 0)
        stack.callback(watch.close)
        watch.bind(plugin.recovery)
        token = network._active.set(watch)
        stack.callback(network._active.reset, token)
        bridge._network_failure = network.connection_failure_callback(bridge.pid)
        return launch, background, watch

    def test_admitted_private_launch_survives_rpg_close_and_early_idle(self):
        with ExitStack() as stack:
            launch, background, watch = self._admitted_rpg_handoff(stack)
            plugin, session, bridge = self.plugin, self.session, self.plugin.bridge
            bridge.socket_closed('rpg')
            watch.checkpoint(room_restart=Mock(return_value=True))
            self.assertIs(session.joined_room, launch.attempt.target)
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertTrue(plugin._advance_private_rpg_handoff(107))
            with patch.object(plugin, '_send') as send:
                bridge.observe('replacement', 'in', {'functionName': 'callbackEnterRpgServerSuccess',
                                                     'parameters': [False]}, 9020)
                bridge.socket_tokens['replacement'] = 3
                self.assertIs(session.joined_room, launch.attempt.target)
                child = background.guarded_process = Mock(pid=14)
                with (patch('macroflow.execution.adventure_plugin.initialized_battle_launch', return_value=True),
                      patch('macroflow.execution.adventure_plugin.battle_loading_tcp_eof', return_value=None)):
                    self.assertTrue(plugin._advance_private_rpg_handoff(111))
                    self.assertTrue(plugin._advance_private_rpg_handoff(210))
                self.assertTrue(session.battle_loaded)
                self.assertIsNone(plugin.workflow_restart_reason)
                background.reset.assert_not_called()
                background.guarded_process = None
                child.is_running.return_value = False
                background.status.return_value = {'state': 'exited'}
                self.assertTrue(plugin._advance_private_rpg_handoff(211))
                send.assert_not_called()
            background.reset.assert_called_once_with(terminal=True)
            self.assertIsNone(launch.attempt)
            self.assertEqual(session.phase, 'idle')
            self.assertTrue(session.join_sync_pending)
            self.assertFalse(session.rooms_ready)

    def test_rpg_handoff_load_deadline_is_not_extended_by_repeat_closes(self):
        with ExitStack() as stack:
            launch, background, watch = self._admitted_rpg_handoff(stack)
            plugin, bridge = self.plugin, self.plugin.bridge
            bridge.socket_closed('rpg')
            watch.checkpoint(room_restart=Mock(return_value=True))
            bridge.observe('replacement', 'in', {'functionName': 'callbackEnterRpgServerSuccess',
                                                 'parameters': [False]}, 9020)
            bridge.socket_closed('replacement')
            self.assertTrue(plugin._advance_private_rpg_handoff(189))
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertTrue(plugin._advance_private_rpg_handoff(190))
            self.assertIn('冒险频道', plugin.workflow_restart_reason)
            self.assertIsNotNone(launch.attempt)
            background.reset.assert_not_called()
            background.start.assert_called_once()

    def test_loading_tcp_disconnect_replays_early_after_three_spaced_observations(self):
        with ExitStack() as stack:
            launch, background, _ = self._admitted_rpg_handoff(stack)
            plugin = self.plugin
            plugin.bridge.socket_closed('rpg')
            process = background.guarded_process = Mock(pid=14)
            process.net_connections.return_value = []
            stack.enter_context(patch('macroflow.execution.adventure_battle_exit._battle_launch_log', return_value=(
                '22:45:23,013 ConnectToServerUtility - Now Send LoginData To Server,RoomId 1',
                '22:45:23,124 OnGameinitDataHandler - Receive Data,Loading.....',
                '22:45:23,728 event.stage - StartStageEnum.LoadStart',
                '22:45:23,900 event.stage - StartStageEnum.LoadMap',
                '22:45:25,854 TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0',
                '22:45:28,923 event.stage - StartStageEnum.GameStart',
            )))
            for now in (107, 108, 109, 110):
                self.assertTrue(plugin._advance_private_rpg_handoff(now))
                self.assertIsNone(plugin.workflow_restart_reason)
            self.assertTrue(plugin._advance_private_rpg_handoff(111))
            self.assertIsNotNone(plugin.workflow_restart_reason)
            self.assertIn('战斗 TCP', plugin.workflow_restart_reason)
            self.assertEqual(process.net_connections.call_count, 3)
            self.assertIs(plugin.session.joined_room, launch.attempt.target)
            self.assertFalse(plugin.stop_event.is_set())
            background.reset.assert_not_called()
            process.terminate.assert_not_called()

    def test_loading_tcp_disconnect_requires_uninterrupted_confirmed_absence(self):
        established = SimpleNamespace(status=psutil.CONN_ESTABLISHED, raddr=namedtuple('addr', 'ip port')('198.51.100.7', 5024))
        for interruption in ([established], psutil.AccessDenied(14)):
            with self.subTest(interruption=interruption), ExitStack() as stack:
                self.setUp()
                _, background, _ = self._admitted_rpg_handoff(stack)
                plugin = self.plugin
                plugin.bridge.socket_closed('rpg')
                process = background.guarded_process = Mock(pid=14)
                process.net_connections.side_effect = [[], [], interruption, [], [], []]
                stack.enter_context(patch('macroflow.execution.adventure_plugin.initialized_battle_launch',
                                          return_value=False))
                stack.enter_context(patch('macroflow.execution.adventure_plugin.battle_loading_tcp_eof',
                                          return_value=('22:45:23,013', '22:45:25,854')))
                for now in (107, 109, 111, 113, 115):
                    self.assertTrue(plugin._advance_private_rpg_handoff(now))
                    self.assertIsNone(plugin.workflow_restart_reason)
                self.assertTrue(plugin._advance_private_rpg_handoff(117))
                self.assertIn('战斗 TCP', plugin.workflow_restart_reason)

    def test_loading_tcp_disconnect_requires_three_observations_of_the_same_eof(self):
        with ExitStack() as stack:
            _, background, _ = self._admitted_rpg_handoff(stack)
            plugin = self.plugin
            plugin.bridge.socket_closed('rpg')
            process = background.guarded_process = Mock(pid=14)
            process.net_connections.return_value = []
            failed = (
                '22:45:23,013 ConnectToServerUtility - Now Send LoginData To Server,RoomId 1',
                '22:45:23,124 OnGameinitDataHandler - Receive Data,Loading.....',
                '22:45:23,728 event.stage - StartStageEnum.LoadStart',
                '22:45:25,854 TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0',
            )
            log = stack.enter_context(patch('macroflow.execution.adventure_battle_exit._battle_launch_log',
                                            return_value=failed))
            for now in (107, 109):
                plugin._advance_private_rpg_handoff(now)
                self.assertIsNone(plugin.workflow_restart_reason)
            log.return_value += tuple(line.replace('22:45:', '22:46:') for line in failed)
            for now in (111, 113):
                plugin._advance_private_rpg_handoff(now)
                self.assertIsNone(plugin.workflow_restart_reason)
            plugin._advance_private_rpg_handoff(115)
            self.assertIn('战斗 TCP', plugin.workflow_restart_reason)

    def test_loading_tcp_disconnect_streak_restarts_after_resume(self):
        with ExitStack() as stack:
            _, background, _ = self._admitted_rpg_handoff(stack)
            plugin = self.plugin
            plugin.bridge.socket_closed('rpg')
            process = background.guarded_process = Mock(pid=14)
            process.net_connections.return_value = []
            stack.enter_context(patch('macroflow.execution.adventure_plugin.initialized_battle_launch',
                                      return_value=False))
            stack.enter_context(patch('macroflow.execution.adventure_plugin.battle_loading_tcp_eof',
                                      return_value=('22:45:23,013', '22:45:25,854')))
            for now in (107, 109):
                plugin._advance_private_rpg_handoff(now)
                self.assertIsNone(plugin.workflow_restart_reason)
            with patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=(109.5, 110.5)):
                plugin.set_paused(True)
                plugin.set_paused(False)
            for now in (111, 113):
                plugin._advance_private_rpg_handoff(now)
                self.assertIsNone(plugin.workflow_restart_reason)
            plugin._advance_private_rpg_handoff(115)
            self.assertIn('战斗 TCP', plugin.workflow_restart_reason)

    def test_loading_tcp_disconnect_rechecks_visit_and_cancellation_after_probe(self):
        for change in ('process exited', 'visit replaced', 'settled', 'paused', 'stop'):
            with self.subTest(change=change), ExitStack() as stack:
                self.setUp()
                _, background, _ = self._admitted_rpg_handoff(stack)
                plugin, session = self.plugin, self.session
                plugin.bridge.socket_closed('rpg')
                process = background.guarded_process = Mock(pid=14)

                def read_tcp(*, kind):
                    self.assertEqual(kind, 'tcp')
                    if process.net_connections.call_count == 3:
                        if change == 'process exited':
                            process.is_running.return_value = False
                            background.guarded_process = None
                            background.status.return_value = {'state': 'exited'}
                        elif change == 'visit replaced':
                            session.joined_room = session.target = dict(session.target)
                        elif change == 'settled':
                            session.ended = True
                        elif change == 'paused':
                            plugin.set_paused(True)
                        else:
                            plugin.stop_event.set()
                    return []

                process.net_connections.side_effect = read_tcp
                stack.enter_context(patch('macroflow.execution.adventure_plugin.initialized_battle_launch',
                                          return_value=False))
                stack.enter_context(patch('macroflow.execution.adventure_plugin.battle_loading_tcp_eof',
                                          return_value=('22:45:23,013', '22:45:25,854')))
                for now in (107, 109, 111):
                    self.assertTrue(plugin._advance_private_rpg_handoff(now))
                    self.assertIsNone(plugin.workflow_restart_reason)
                self.assertEqual(process.net_connections.call_count, 3)
                background.reset.assert_not_called()

    def test_master_close_still_replays_during_private_rpg_handoff(self):
        with ExitStack() as stack:
            _, _, watch = self._admitted_rpg_handoff(stack)
            self.plugin.bridge.socket_closed('rpg')
            self.plugin.bridge.socket_closed('master')
            with self.assertRaises(network.GameNetworkReplayRequested) as caught:
                watch.checkpoint(room_restart=Mock(return_value=True))
            self.assertIn('大厅账号连接已断开', caught.exception.reason)

    def test_rpg_handoff_also_fences_a_worker_poll_already_in_progress(self):
        with ExitStack() as stack:
            launch, _, watch = self._admitted_rpg_handoff(stack)
            plugin = self.plugin
            plugin.bridge.socket_closed('rpg')
            watch.checkpoint(room_restart=Mock(return_value=True))
            self.assertTrue(plugin._network_failure(107))
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertIs(self.session.joined_room, launch.attempt.target)
            plugin.recovery.lobby.is_running.return_value = False
            self.assertTrue(plugin._network_failure(108))
            self.assertIn('大厅进程已关闭', plugin.workflow_restart_reason)

    def test_f12_cancels_private_rpg_handoff_without_replay(self):
        with ExitStack() as stack:
            _, background, watch = self._admitted_rpg_handoff(stack)
            self.plugin.bridge.socket_closed('rpg')
            watch.checkpoint(room_restart=Mock(return_value=True))
            self.plugin.stop_event.set()
            self.assertTrue(self.plugin._advance_private_rpg_handoff(240))
            self.assertIsNone(self.plugin.workflow_restart_reason)
            background.reset.assert_not_called()

    def test_transport_stop_without_f12_cannot_stall_private_rpg_handoff(self):
        with ExitStack() as stack:
            _, background, watch = self._admitted_rpg_handoff(stack)
            self.plugin.bridge.socket_closed('rpg')
            watch.checkpoint(room_restart=Mock(return_value=True))
            self.session.stop()
            self.assertTrue(self.plugin.running)  # Workflow ownership is still active.
            self.assertTrue(self.plugin._advance_private_rpg_handoff(107))
            self.assertIn('无法继续确认本局状态', self.plugin.workflow_restart_reason)
            background.reset.assert_not_called()

    def test_private_capture_holds_the_old_join_and_accepts_a_late_success(self):
        with ExitStack() as stack:
            now, tick, receive, sent, _, background = self._join_timeout_fixture(stack)
            background.status.return_value = {'state': 'captured', 'captured': True}
            tick(now)
            tick(now + JOIN_CHECK_SECONDS)
            self.assertTrue(self.session.running)
            self.assertEqual(sent('leaveRpgTeam'), 0)
            background.reset.assert_not_called()
            receive('callbackJoinRpgRoom', 1)
            tick(now + self.plugin.stall_seconds)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            self.assertEqual(self.session.joined_room['roomId'], '1')

    def test_normal_desktop_late_unity_reconciles_even_after_three_checks(self):
        self.plugin.private_desktop = False
        with ExitStack() as stack:
            now, tick, _, sent, find_battle, _ = self._join_timeout_fixture(stack)
            self.plugin.bridge.battle_engine = 1
            find_battle.side_effect = OwnedRiftProcessPending('战斗端尚未确认')
            tick(now)
            tick(now + self.plugin.stall_seconds - 1)
            find_battle.side_effect = None
            find_battle.return_value = 87
            tick(now + self.plugin.stall_seconds)
            self.assertTrue(self.session.running)
            self.assertTrue(self.session.join_ack_missing)
            self.assertIsNone(self.plugin.workflow_restart_reason)
            self.assertEqual(self.session.joined_room['roomId'], '1')
            self.assertEqual(sent('leaveRpgTeam'), 0)

    def test_normal_desktop_can_skip_with_a_previous_battle_engine(self):
        self.plugin.private_desktop = False
        with ExitStack() as stack:
            now, tick, _, sent, _, _ = self._join_timeout_fixture(stack)
            self.plugin.bridge.battle_engine = 1
            tick(now)
            self.assertTrue(self.session.running)
            self.assertEqual(sent('leaveRpgTeam'), 1)

    def test_f12_stops_recovery_without_posting_another_leave_or_join(self):
        plugin = self.plugin
        with ExitStack() as stack:
            now, tick, receive, sent, _, _ = self._join_timeout_fixture(stack)
            tick(now)
            self.assertEqual(sent('leaveRpgTeam'), 1)
            plugin.stop()
            receive('callbackLeaveRpgTeam')
            tick(now + ROOM_ACK_SECONDS)
            self.assertTrue(plugin.stop_event.is_set())
            self.assertFalse(self.session.running)
            self.assertEqual(sent('leaveRpgTeam'), 1)
            self.assertEqual(sent('joinRpgRoom', '2', ''), 0)

    def test_confirmed_lobby_exit_can_replay_while_the_private_fence_is_held(self):
        plugin = self.plugin
        with ExitStack() as stack:
            now, tick, receive, sent, _, background = self._join_timeout_fixture(stack)
            tick(now)
            self.assertEqual(sent('leaveRpgTeam'), 1)
            receive('callbackLeaveRpgTeam')
            background.status.return_value = {'state': 'lost', 'captured': False}
            plugin.recovery.lobby.is_running.return_value = False
            self.assertFalse(plugin.bridge.connection_lost)
            tick(now + 1)
            self.assertEqual(plugin.workflow_restart_reason, '本次游戏大厅进程已关闭')
            self.assertIsNone(plugin.workflow_terminal_failure)
            background.reset.assert_not_called()

    def test_stop_does_not_return_from_a_preexisting_unowned_battle(self):
        self.session.phase = 'occupied'
        self.plugin.stop()
        self.assertFalse(self.plugin.restore_pending)
        self.assertFalse(self.session.running)

    def test_return_only_uses_initialized_owned_process_and_current_connection(self):
        launch = self.plugin._private_battle = Mock()
        target = self.session.target = self.session.joined_room = room()
        launch.attempt = SimpleNamespace(target=target, room='1')
        with patch('macroflow.execution.adventure_plugin.initialized_battle_launch', return_value=True) as initialized:
            self.assertEqual(self.plugin._battle_return_options(), {'expected_process': launch.process})
        initialized.assert_called_once_with(launch.process, '1')
        launch.same_connection.return_value = False
        with self.assertRaisesRegex(RuntimeError, '房间归属'):
            self.plugin._battle_return_options()

    def test_private_normal_return_rejects_attempt_replaced_during_launch_log_check(self):
        plugin, session = self.plugin, self.session
        launch = plugin._private_battle = Mock()
        target = session.target = session.joined_room = room()
        launch.attempt = SimpleNamespace(target=target, room='1')

        def replace_attempt(_process, _room):
            launch.attempt = SimpleNamespace(target=target, room='1')
            return True

        with patch('macroflow.execution.adventure_plugin.initialized_battle_launch', side_effect=replace_attempt):
            with self.assertRaisesRegex(RuntimeError, '房间归属'):
                plugin._battle_return_options()

    def test_failed_private_launch_closes_only_owned_child_and_waits_for_native_exit(self):
        plugin, session = self.plugin, self.session
        process = Mock(pid=22)
        process.is_running.return_value = True
        launch = plugin._private_battle = Mock(process=process, bound_process=process)
        target = session.target = session.joined_room = room()
        launch.attempt = SimpleNamespace(target=target, room='1', session=session, previous_return=None)
        launch.same_connection.return_value = True
        launch.background.status.return_value = {'state': 'guarded'}
        session.phase = 'exiting'
        session.pending = ('return_to_lobby', 100)
        plugin.battle_exit.find_battle = Mock(return_value=22)

        with patch('macroflow.execution.adventure_plugin.failed_battle_launch', create=True, return_value=True) as failed, \
                patch('macroflow.execution.adventure_recovery.close_windows') as close_windows:
            plugin._advance_exit(100)
            failed.assert_called_once_with(process, '1')
            close_windows.assert_called_once_with({22}, launch.background.desktop)
            self.assertIs(plugin.battle_exit.close_process, process)
            self.assertIsNone(plugin.workflow_terminal_failure)

            process.is_running.return_value = False
            plugin._advance_exit(101)
            self.assertEqual(session.phase, 'exiting')
            launch.reset_terminal.assert_not_called()

            launch.background.status.return_value = {'state': 'exited'}
            with patch.object(plugin.battle_exit, 'close', return_value=False):
                plugin._advance_exit(102)
            self.assertEqual(session.phase, 'exiting')
            launch.reset_terminal.assert_not_called()
            plugin._advance_exit(103)

        process.terminate.assert_not_called()
        self.assertEqual(session.phase, 'idle')
        self.assertTrue(session.running)
        self.assertIsNotNone(session.quota_wait_started)
        launch.reset_terminal.assert_called_once()
        self.assertIsNone(plugin.workflow_restart_reason)

    def test_game_init_during_private_close_grace_prevents_force_exit(self):
        plugin, session = self.plugin, self.session
        process = Mock(pid=22)
        process.is_running.return_value = True
        launch = plugin._private_battle = Mock(process=process, bound_process=process)
        target = session.target = session.joined_room = room()
        launch.attempt = SimpleNamespace(target=target, room='1', session=session)
        session.phase = 'exiting'
        session.pending = ('return_to_lobby', 100)
        plugin.battle_exit.find_battle = Mock(return_value=22)

        def request(*_args, **_kwargs):
            plugin.battle_exit.return_requested = True
            return 22

        with patch('macroflow.execution.adventure_plugin.failed_battle_launch', side_effect=[True, False]), \
                patch('macroflow.execution.adventure_plugin.initialized_battle_launch', return_value=True), \
                patch('macroflow.execution.adventure_recovery.close_windows') as close_windows, \
                patch.object(plugin.battle_exit, 'request', side_effect=request) as native_return:
            plugin._advance_exit(100)
            plugin._advance_exit(102)
            plugin._advance_exit(103)

        close_windows.assert_called_once_with({22}, launch.background.desktop)
        process.terminate.assert_not_called()
        native_return.assert_called_once_with(13, plugin.stop_event, expected_process=process)

    def test_ambiguous_private_return_keeps_monitoring_without_closing_any_process(self):
        plugin, session = self.plugin, self.session
        process = Mock(pid=22)
        process.is_running.return_value = True
        launch = plugin._private_battle = Mock(process=process, bound_process=process)
        target = session.target = session.joined_room = room()
        launch.attempt = SimpleNamespace(target=target, room='1', session=session)
        launch.same_connection.return_value = True
        session.phase = 'exiting'
        session.pending = ('return_to_lobby', 100)
        plugin.battle_exit.find_battle = Mock(return_value=22)

        with patch('macroflow.execution.adventure_plugin.failed_battle_launch', return_value=False), \
                patch('macroflow.execution.adventure_plugin.initialized_battle_launch', return_value=False), \
                patch('macroflow.execution.adventure_recovery.close_windows') as close_windows:
            plugin._advance_exit(100)

        close_windows.assert_not_called()
        process.terminate.assert_not_called()
        self.assertEqual(session.phase, 'exiting')
        self.assertTrue(session.running)
        self.assertFalse(plugin.stop_event.is_set())
        self.assertIsNone(plugin.workflow_terminal_failure)

    def test_private_return_with_unconfirmed_ownership_replays_after_recovery_window(self):
        plugin, session = self.plugin, self.session
        launch = self._admitted_private_room()
        plugin.stall_seconds = 20
        plugin.battle_exit.find_battle = Mock(side_effect=[22, 22, OwnedRiftProcessPending('归属待确认'), 22])

        with patch.object(plugin.battle_exit, 'request') as request, \
                patch('macroflow.execution.adventure_recovery.close_windows') as close_windows:
            session.ended = True
            with self.assertRaisesRegex(BattleProcessPending, '房间归属未确认'):
                plugin._finish_battle_return(100)
            self.assertEqual(session.pending, ('return_to_lobby', 130))

            self.assertTrue(plugin._finish_battle_return(130))
            self.assertTrue(plugin._finish_battle_return(149))
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertTrue(plugin._finish_battle_return(150))

        self.assertIn('私有 Unity', plugin.workflow_restart_reason or '')
        self.assertIsNone(plugin.workflow_terminal_failure)
        self.assertTrue(session.running)
        self.assertIs(plugin._private_battle, launch)
        launch.reset_terminal.assert_not_called()
        request.assert_not_called()
        close_windows.assert_not_called()

    def test_private_return_confirms_native_exit_at_replay_deadline(self):
        plugin, session = self.plugin, self.session
        launch = self._admitted_private_room()
        launch.bound_process = Mock(is_running=Mock(return_value=False))
        launch.background.status.return_value = {'state': 'exited'}
        session._begin_exit(100, '本局已结算')
        session.settlement = '本局结算：礼包 #139205、奖励 ×2'

        self.assertFalse(plugin._finish_battle_return(150))

        self.assertEqual(session.phase, 'idle')
        self.assertIsNone(session.pending)
        self.assertIsNotNone(session.quota_wait_started)
        self.assertIn('本局结算：礼包 #139205、奖励 ×2', session.status)
        self.assertIsNone(plugin.workflow_restart_reason)
        launch.reset_terminal.assert_called_once_with()

    def test_private_return_replay_deadline_excludes_paused_time(self):
        plugin, session = self.plugin, self.session
        self._admitted_private_room()
        session._begin_exit(100, '退出本局')
        plugin.battle_exit.find_battle = Mock(side_effect=OwnedRiftProcessPending('归属待确认'))

        with patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=140) as clock:
            plugin.set_paused(True)
            self.assertTrue(plugin._finish_battle_return(200))
            self.assertIsNone(plugin.workflow_restart_reason)
            clock.return_value = 200
            plugin.set_paused(False)
            self.assertTrue(plugin._finish_battle_return(209))
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertTrue(plugin._finish_battle_return(210))

        self.assertIsNotNone(plugin.workflow_restart_reason)

    def test_private_return_timeout_rejects_changed_context(self):
        for change in ('stop', 'pause', 'generation', 'native', 'attempt', 'standalone'):
            with self.subTest(change=change):
                self.setUp()
                plugin, session = self.plugin, self.session
                launch = self._admitted_private_room()
                session._begin_exit(100, '退出本局')
                if change == 'standalone':
                    plugin.room_only = False

                def find_battle(_pid):
                    if change == 'stop':
                        plugin.stop_event.set()
                    elif change == 'pause':
                        plugin.set_paused(True)
                    elif change == 'generation':
                        plugin.generation += 1
                    elif change == 'native':
                        plugin.bridge.session = object()
                    elif change == 'attempt':
                        launch.attempt = SimpleNamespace(**vars(launch.attempt))
                    raise OwnedRiftProcessPending('归属待确认')

                plugin.battle_exit.find_battle = find_battle
                self.assertTrue(plugin._finish_battle_return(150))
                self.assertIsNone(plugin.workflow_restart_reason)
                launch.reset_terminal.assert_not_called()

    def test_timed_out_private_return_can_start_once_when_owned_game_init_arrives(self):
        plugin, session = self.plugin, self.session
        process = Mock(pid=22)
        launch = plugin._private_battle = Mock(process=process, bound_process=process)
        target = session.target = session.joined_room = room()
        launch.attempt = SimpleNamespace(target=target, room='1', session=session)
        launch.same_connection.return_value = True
        session.phase = 'exiting'
        session.pending = ('return_to_lobby', 100)
        plugin.battle_exit.find_battle = Mock(return_value=22)

        def request(*_args, **_kwargs):
            plugin.battle_exit.return_requested = True
            return 22

        with patch('macroflow.execution.adventure_plugin.failed_battle_launch', return_value=False), \
                patch('macroflow.execution.adventure_plugin.initialized_battle_launch', side_effect=[False, True]), \
                patch.object(plugin.battle_exit, 'request', side_effect=request) as native_return:
            plugin._advance_exit(100)
            native_return.assert_not_called()
            plugin._advance_exit(100.5)
            native_return.assert_not_called()
            plugin._advance_exit(101)
            plugin._advance_exit(102)

        native_return.assert_called_once_with(13, plugin.stop_event, expected_process=process)

    def test_f7_and_snapshot_use_only_the_owned_battle_desktop(self):
        self.plugin.recovery.desktop = Mock()
        battle_desktop = self.plugin._private_battle_desktop = Mock(visible=False)
        self.plugin._private_battle = Mock()
        self.assertIsNone(self.plugin.display_desktop)
        self.assertFalse(self.plugin.snapshot()['game_desktop'])
        self.plugin._private_battle_display_ready = True
        self.assertIs(self.plugin.display_desktop, battle_desktop)
        self.assertTrue(self.plugin.snapshot()['game_desktop'])
        self.assertIsNone(self.plugin.toggle_game_desktop(expected_desktop=self.plugin.recovery.desktop))
        battle_desktop.show.assert_not_called()
        message = self.plugin.toggle_game_desktop(expected_desktop=battle_desktop)
        self.assertIn('按 F7 返回原生桌面', message)
        battle_desktop.show.assert_called_once()
        self.plugin.recovery.desktop.show.assert_not_called()

        battle_desktop.visible = True
        self.assertIsNone(self.plugin.toggle_game_desktop(expected_desktop=battle_desktop, target_visible=True))
        battle_desktop.hide.assert_not_called()

    def test_active_private_battle_blocks_game_restart(self):
        self.plugin._private_battle = Mock()
        self.plugin.recovery.restart = Mock()
        self.session.phase = 'occupied'
        self.plugin._restart_game('通道已断开')
        self.assertIn('未重启大厅', self.plugin.workflow_terminal_failure)
        self.assertTrue(self.plugin.stop_event.is_set())
        self.plugin.recovery.restart.assert_not_called()

    def test_adventure_syncs_native_workflow_pause_in_both_desktop_modes(self):
        playback = PlaybackService()
        playback._thread = Mock(is_alive=Mock(return_value=True))
        config = {'chapters': [1], 'stall_seconds': 20, 'server_id': 1}

        def check_plugin(_playback, plugin, _progress, **_options):
            playback.toggle_pause()
            plugin._sync_pause()
            self.assertTrue(playback.paused)
            self.assertTrue(plugin.paused)
            playback.toggle_pause()
            plugin._sync_pause()
            self.assertFalse(playback.paused)
            self.assertFalse(plugin.paused)

        for private in (False, True):
            with self.subTest(private=private), \
                    patch('macroflow.execution.adventure_plugin.current_adventure_config',
                          return_value=dict(config, private_desktop=private)), \
                    patch.object(AdventureRoomPlugin, 'start'), \
                    patch('macroflow.services.workflow._run_room_plugin', side_effect=check_plugin):
                _run_adventure_rooms(playback, {}, Mock())
