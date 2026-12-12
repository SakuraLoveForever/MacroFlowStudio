"""Unity room startup uses confirmed local adventure state, never a rewritten login."""
from contextlib import ExitStack
import json
import shutil
import subprocess
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import adventure_bridge as bridges
from macroflow.execution import background_game_actions as actions
from macroflow.execution.adventure_protocol import FrameStream, arguments
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.ssjj_room_create import _packet
from macroflow.core.models import Workflow
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from macroflow.execution.ssjj_challenge_actions import CREATE_AND_JOIN_ROOM
from macroflow.services.actions import action_defaults
from tools import ssjj_create_room as rooms
from tools.probe_season_weekly import PassiveSeasonWeeklyClient
from tests.helpers.adventure_transport import mock_lobby_session


class AdventureModeConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0
        self.stopped = False
        self.progress = Mock()
        self.stack = self.enterContext(ExitStack())
        self.recovery = self.stack.enter_context(patch.object(actions, 'AdventureRecovery')).return_value
        self.recovery.platform_supported = True
        self.recovery.desktop = None
        self.stack.enter_context(patch.object(actions, 'game_processes', return_value=[Mock(pid=73)]))
        self.stack.enter_context(patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock))
        self.entry = self.stack.enter_context(patch.object(actions, 'AdventureEntry')).return_value
        self.entry.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
        self.entry.click_surface.return_value = True
        self.entry._capture.return_value = 'frame'
        self.entry._match.return_value = None

    def wait(self, seconds):
        self.clock += seconds
        return not self.stopped

    def run_action(self, **kwargs):
        return actions.run_background_game_action(
            'lobby_adventure_open', stopped=lambda: self.stopped, wait=self.wait,
            progress=self.progress, wait_timeout_seconds=20, **kwargs)

    def test_successful_click_waits_for_two_consecutive_home_frames(self):
        self.entry._match.side_effect = [None, None, {'home': 1}, None, {'home': 1}, {'home': 1}]
        self.assertTrue(self.run_action())
        self.assertEqual(self.entry._capture.call_count, 6)
        self.entry.click_surface.assert_called_once()
        self.assertGreater(self.clock, 0)
        self.assertFalse(any('插件完成' in call.args[0] for call in self.progress.call_args_list))

    def test_open_home_is_confirmed_without_clicking_an_unrelated_coordinate(self):
        self.entry._match.return_value = {'home': 1}
        self.assertTrue(self.run_action())
        self.assertEqual(self.entry._capture.call_count, 2)
        self.entry.click_surface.assert_not_called()

    def test_delivered_click_with_no_home_is_bounded_even_in_blocking_mode(self):
        with self.assertRaisesRegex(actions.GameRuntimeFailure, '冒险首页超时'):
            self.run_action(block_until_success=True)
        self.entry.click_surface.assert_called_once()
        self.assertLessEqual(self.clock, 15)

    def test_stop_during_successful_click_confirmation_never_reports_success(self):
        def capture(*_args):
            if self.entry.click_surface.called:
                self.stopped = True
            return 'frame'
        self.entry._capture.side_effect = capture
        self.assertIsNone(self.run_action())
        self.entry.click_surface.assert_called_once()


class RoomAdventureInitializationTests(unittest.TestCase):
    def setUp(self):
        self.stopped = Event()
        self.client = Mock()
        self.client.stopped = self.stopped
        self.client.bridge.pid = 73
        self.client.bridge.error = ''
        self.client.bridge.adventure_user_id = 17
        self.client.bridge.rpg_authenticated = True
        self.enterContext(patch.object(rooms, 'lobby_pid', return_value=73))
        self.enterContext(patch.object(rooms, 'desktop_key_down', return_value=False))

    def test_authenticated_channel_assumes_local_adventure_mode(self):
        with patch.object(actions, 'run_background_game_action', return_value=True) as initialize:
            rooms._confirm_adventure_channel(self.client)
        initialize.assert_not_called()

    def test_script_channel_confirmation_does_not_query_local_home(self):
        with patch.object(actions, 'run_background_game_action', return_value=False) as initialize:
            rooms._confirm_adventure_channel(self.client)
        initialize.assert_not_called()
        self.client.bridge.send.assert_not_called()
        self.client.bridge.create_adventure_room.assert_not_called()

    def test_protocol_confirmation_honors_stop_even_for_authenticated_channel(self):
        self.stopped.set()
        with self.assertRaises(InterruptedError):
            rooms._confirm_adventure_channel(self.client)

    def test_protocol_confirmation_rejects_a_replaced_lobby(self):
        with patch.object(rooms, 'lobby_pid', return_value=74):
            with self.assertRaisesRegex(RuntimeError, '游戏大厅已改变'):
                rooms._confirm_adventure_channel(self.client)
        self.client.bridge.send.assert_not_called()

    def test_protocol_confirmation_honors_player_checkpoint(self):
        checkpoint = Mock()
        rooms._confirm_adventure_channel(self.client, checkpoint=checkpoint)
        checkpoint.assert_called_once_with()

    def test_adventure_entry_uses_confirmed_channel_without_home_wait(self):
        self.client.bridge.create_adventure_room.return_value = SimpleNamespace(
            room_id='917', difficulty_id=1012, multiple_id=1, password_protected=False, camp=None)
        process = Mock()
        with (patch.object(rooms, '_connect', return_value=(self.client, 73)),
              patch.object(rooms, '_require_no_battle'),
              patch.object(rooms, '_confirm_battle_entry', return_value=process),
              patch.object(actions, 'run_background_game_action', return_value=False) as initialize):
            self.assertIs(rooms.create_and_enter_adventure(
                difficulty_id=1012, scene_id=100001, stopped=self.stopped, report=Mock()), process)
        initialize.assert_not_called()
        self.client.bridge.create_adventure_room.assert_called_once()

    def test_flash_bridge_failure_is_not_hidden_as_an_ordinary_user_stop(self):
        self.client.bridge.error = '客户端实际请求了 Flash 战斗引擎，未启动 Unity'
        with patch.object(rooms, '_connect', return_value=(self.client, 73)):
            with self.assertRaises((RuntimeError, InterruptedError)) as caught:
                with rooms._room_connection(self.stopped):
                    raise InterruptedError('已停止')
        self.assertIsInstance(caught.exception, RuntimeError)
        self.assertRegex(str(caught.exception), 'Flash.*Unity')

    def test_real_player_checkpoint_preserves_flash_failure_during_battle_wait(self):
        player = MacroPlayer()
        client = PassiveSeasonWeeklyClient()
        client.stopped = player.stop_event
        bridge = client.bridge = bridges.AdventureBridge(client, require_unity=True)
        bridge.master_socket = 'master'
        bridge.observe('master', 'out', {
            'functionName': 'loginBattle', 'parameters': ['617905739', 0]}, 2000)
        self.assertTrue(player.stop_event.is_set())
        with (patch.object(rooms, '_connect', return_value=(client, 73)),
              patch.object(rooms.psutil, 'Process', return_value=Mock())):
            with self.assertRaises((RuntimeError, PlaybackStopped)) as caught:
                with rooms._room_connection(player.stop_event):
                    rooms._wait_for_new_battle(
                        73, '917', 100, player.stop_event, scene_id=100001,
                        checkpoint=player.wait_while_paused)
        self.assertIsInstance(caught.exception, RuntimeError)
        self.assertRegex(str(caught.exception), 'Flash.*Unity')

    def test_real_player_user_stop_remains_a_playback_stop_without_bridge_error(self):
        player = MacroPlayer()
        client = PassiveSeasonWeeklyClient()
        client.stopped = player.stop_event
        client.bridge = bridges.AdventureBridge(client, require_unity=True)
        player.stop_event.set()
        with (patch.object(rooms, '_connect', return_value=(client, 73)),
              patch.object(rooms.psutil, 'Process', return_value=Mock())):
            with self.assertRaises(PlaybackStopped):
                with rooms._room_connection(player.stop_event):
                    rooms._wait_for_new_battle(
                        73, '917', 100, player.stop_event, scene_id=100001,
                        checkpoint=player.wait_while_paused)


class NaturalEngineTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node executes the isolated bridge source')
    def test_connected_unity_bridge_preserves_client_engine_and_room_bytes(self):
        session, process = mock_lobby_session(), Mock()
        process.name.return_value = 'AirLobbyPreloader.exe'
        process.create_time.return_value = 100
        script = session.create_script.return_value
        script.load.side_effect = lambda: script.on.call_args.args[1](
            {'type': 'send', 'payload': {'kind': 'agent_ready'}}, None)
        bridge = bridges.AdventureBridge(Mock(), require_unity=True)
        with patch('frida.attach', return_value=session), patch.object(bridges.psutil, 'Process', return_value=process):
            try:
                bridge.connect(73)
                source = session.create_script.call_args.args[0]
            finally:
                bridge.close()
        frame = _packet('loginBattle', ('617905739', 0))
        harness = r'''
const vm = require('node:vm'), input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const hooks = new Map(), data = Uint8Array.from(input.frame);
const pointer = {readByteArray: () => data, add: offset => ({writeU8: value => {data[offset] = value;}})};
const context = {
    Process: {arch: 'x64', getModuleByName: () => ({getExportByName: name => name})},
    NativeFunction: function() {return () => 0;},
    Memory: {alloc: () => ({writeInt() {}, readU16: () => 2, add: () => ({readU8: () => 1})})},
    Interceptor: {attach(name, hooksForName) {hooks.set(name, hooksForName); return {detach() {}};}, flush() {}},
    rpc: {}, send() {}, recv() {},
};
vm.runInNewContext(input.source, context);
hooks.get('send').onEnter.call({}, ['master', pointer, {toInt32: () => data.length}]);
process.stdout.write(JSON.stringify(Array.from(data)));
'''
        result = subprocess.run([shutil.which('node'), '-e', harness],
                                input=json.dumps({'source': source, 'frame': list(frame)}),
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = bytes(json.loads(result.stdout))
        self.assertEqual(actual, frame, 'Server login bytes must agree with the client-side engine selection')
        decoded, = FrameStream().feed(actual)
        self.assertEqual(arguments(decoded), ['617905739', 0])

    def test_real_flash_selection_sets_error_and_stops_the_room_receiver(self):
        receiver = Mock()
        bridge = bridges.AdventureBridge(receiver, require_unity=True)
        bridge.master_socket = 'master'
        bridge.observe('master', 'out', {'functionName': 'loginBattle', 'parameters': ['617905739', 0]}, 2000)
        self.assertEqual(bridge.battle_engine, 0)
        self.assertIn('Flash', bridge.error)
        receiver.stop.assert_called_once()

    def test_real_unity_selection_is_accepted_without_a_flash_error(self):
        receiver = Mock()
        bridge = bridges.AdventureBridge(receiver, require_unity=True)
        bridge.master_socket = 'master'
        bridge.observe('master', 'out', {'functionName': 'loginBattle', 'parameters': ['617905739', 1]}, 2000)
        self.assertEqual(bridge.battle_engine, 1)
        self.assertEqual(bridge.error, '')
        receiver.stop.assert_not_called()

    def test_gameplay_waits_for_this_rooms_unity_game_init(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        stopped = Mock()
        stopped.is_set.return_value = False
        clock = [0.0]
        stopped.wait.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        with (patch.object(rooms.psutil, 'Process', return_value=process),
              patch.object(rooms.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(rooms, 'lobby_pid', return_value=73),
              patch.object(rooms, 'desktop_key_down', return_value=False),
              patch.object(rooms, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(rooms, 'close_disconnected_loading_battle', return_value=None),
              patch.object(rooms, 'initialized_battle_launch', side_effect=[False, True, True]) as initialized,
              patch.object(rooms, '_playing', return_value=True) as playable):
            self.assertIs(rooms._wait_for_new_battle(
                73, '917', 100, stopped, scene_id=100001), process)
        self.assertEqual([call.args for call in initialized.call_args_list], [(process, '917')] * 3)
        playable.assert_called_once_with(process, expected_map=100001)


class WorkflowRoomDiagnosticTests(unittest.TestCase):
    def run_room_workflow(self, *, flash, sensitive_detail=False):
        events = []
        playback = PlaybackService(on_event=events.append)
        client = PassiveSeasonWeeklyClient()
        client.stopped = playback.player.stop_event
        bridge = client.bridge = rooms.RoomCreationBridge(client, require_unity=True)
        bridge.master_socket, bridge.pid = 'master', 73
        password = 'abc123'
        action = action_defaults(CREATE_AND_JOIN_ROOM) | {
            'channel': 'adventure', 'mode': '1', 'difficulty': 1012,
            'room_password': password,
        }
        plan = Workflow(steps=[
            {'kind': 'script', 'repeats': 1, 'action': action},
            {'kind': 'module', 'repeats': 1},
        ])

        def create(*_args, **_kwargs):
            if flash:
                bridge.observe('master', 'out', {
                    'functionName': 'loginBattle', 'parameters': ['617905739', 0]}, 2000)
                if sensitive_detail:
                    bridge.error += f' ({password})'
            else:
                playback.player.stop_event.set()
            return SimpleNamespace(room_id='917', difficulty_id=1012, multiple_id=1,
                                   password_protected=True, camp=None)

        with (patch.object(rooms, '_connect', return_value=(client, 73)),
              patch.object(rooms, '_confirm_adventure_channel'),
              patch.object(rooms, '_require_no_battle'),
              patch.object(rooms, 'lobby_pid', return_value=73),
              patch.object(rooms, 'desktop_key_down', return_value=False),
              patch.object(rooms.psutil, 'Process', return_value=Mock(pid=73)),
              patch.object(bridge, 'send'),
              patch.object(bridge, 'create_adventure_room', side_effect=create),
              patch('macroflow.services.workflow._ForegroundMinimizer'),
              patch('macroflow.services.workflow._run_module_step') as following,
              patch('macroflow.execution.game_network_watch.GameNetworkWatch._run')):
            result = run_workflow(playback, plan, include_global_modules=False,
                                  include_script_globals=False)
        following.assert_not_called()
        self.assertTrue(playback.player.stop_event.is_set())
        return result, events, password

    def test_real_script_workflow_emits_flash_reason_in_user_visible_event_log(self):
        result, events, _ = self.run_room_workflow(flash=True)
        self.assertFalse(result['ok'])
        logs = [event['text'] for event in events if event['kind'] == 'log']
        self.assertTrue(any('Flash' in text and 'Unity' in text for text in logs), logs)
        self.assertTrue(any('进入战斗失败' in text for text in logs), logs)

    def test_real_script_workflow_redacts_password_from_flash_failure_log(self):
        _, events, password = self.run_room_workflow(flash=True, sensitive_detail=True)
        logs = [event['text'] for event in events if event['kind'] == 'log']
        failures = [text for text in logs if 'Flash' in text]
        self.assertEqual(len(failures), 1)
        self.assertNotIn(password, failures[0])
        self.assertIn('***', failures[0])

    def test_real_script_workflow_user_stop_emits_no_false_flash_failure(self):
        result, events, _ = self.run_room_workflow(flash=False)
        self.assertFalse(result['ok'])
        self.assertEqual(result['detail'], '工作流已停止')
        self.assertFalse(any('Flash' in event.get('text', '') for event in events))
