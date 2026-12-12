"""Scripts assume local adventure mode; only protocol and Unity readiness are checked."""
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.execution import background_game_actions as actions
from macroflow.execution import python_script
from tests import test_unity_room_start as unity
from tools import ssjj_create_room as rooms


class AdventureNoAutoEntryTests(unittest.TestCase):
    def setUp(self):
        self.stopped = Event()
        self.client = Mock()
        self.client.stopped = self.stopped
        self.bridge = self.client.bridge
        self.bridge.pid, self.bridge.error = 73, ''
        self.bridge.adventure_user_id = 17
        self.bridge.rpg_authenticated = True
        self.enterContext(patch.object(rooms, 'lobby_pid', return_value=73))
        self.enterContext(patch.object(rooms, 'desktop_key_down', return_value=False))
        self.automatic_entry = self.enterContext(patch.object(actions, 'run_background_game_action',
                                                             side_effect=AssertionError('Script invoked local-mode entry')))
        self.capture = self.enterContext(patch.object(actions.AdventureEntry, '_capture',
                                                     side_effect=AssertionError('Script captured the adventure home')))
        self.click = self.enterContext(patch.object(actions.AdventureEntry, 'click_surface',
                                                   side_effect=AssertionError('Script clicked the adventure tile')))

    def assert_no_entry(self):
        self.automatic_entry.assert_not_called()
        self.capture.assert_not_called()
        self.click.assert_not_called()

    def test_authenticated_channel_continues_without_local_home_or_entry(self):
        rooms._confirm_adventure_channel(self.client)
        self.bridge.send.assert_not_called()
        self.bridge.enter_room_adventure.assert_not_called()
        self.assert_no_entry()

    def test_missing_account_and_channel_still_use_protocol_confirmation(self):
        self.bridge.adventure_user_id = None
        self.bridge.rpg_authenticated = False
        self.bridge.rpg_socket = 'rpg'
        self.bridge.probe_rpg.return_value = False

        def reply(role, name, params, stopped):
            if name == 'getClientRpgUserInfo':
                self.bridge.adventure_user_id = 17
            elif name == 'getRpgRoomList':
                self.bridge.rpg_authenticated = True

        self.bridge.send.side_effect = reply
        rooms._confirm_adventure_channel(self.client)
        self.assertEqual(self.bridge.send.call_args_list, [
            call('master', 'getClientRpgUserInfo', [], self.stopped),
            call('rpg', 'getRpgRoomList', [], self.stopped),
        ])
        self.assertTrue(self.bridge.rpg_authenticated)
        self.assert_no_entry()

    def test_industrial_one_two_three_share_nonvisual_room_entry(self):
        for mode, difficulty, scene in (('1', 1012, 100001), ('2', 1026, 100002), ('3', 1036, 100003)):
            with self.subTest(mode=mode):
                self.bridge.create_adventure_room.return_value = SimpleNamespace(
                    room_id='917', difficulty_id=difficulty, multiple_id=1,
                    password_protected=False, camp=None)
                progress, process = Mock(), Mock(pid=211)
                with (patch.object(rooms, '_connect', return_value=(self.client, 73)),
                      patch.object(rooms, '_require_no_battle'),
                      patch.object(rooms, '_confirm_battle_entry', return_value=process)):
                    self.assertIs(rooms.create_and_enter_adventure(
                        difficulty_id=difficulty, scene_id=scene, password='', stopped=self.stopped,
                        report=Mock(), progress=progress), process)
                self.assertFalse(any('确认本地冒险首页' in item.args[0] for item in progress.call_args_list))
                self.assert_no_entry()

    def test_changed_lobby_still_prevents_room_creation(self):
        with (patch.object(rooms, 'lobby_pid', side_effect=[73, 74]),
              self.assertRaisesRegex(rooms.RoomEntryError, '游戏大厅已改变')):
            rooms.create_and_enter_adventure(
                difficulty_id=1012, scene_id=100001, stopped=self.stopped, report=Mock())
        self.bridge.create_adventure_room.assert_not_called()
        self.assert_no_entry()

    def test_script_context_has_no_implicit_adventure_click_api(self):
        self.assertFalse(hasattr(python_script.ScriptContext, 'open_adventure_mode'))

    def test_deleted_script_request_is_rejected_without_calling_background_entry(self):
        with self.assertRaisesRegex(ValueError, '未知 脚本接口'):
            python_script._request('open_adventure_mode', {'timeout_seconds': 120},
                                   Mock(), None, set(), 0, {})
        self.assert_no_entry()

    def test_flash_and_normal_stop_workflow_diagnostics_are_preserved(self):
        case = unity.WorkflowRoomDiagnosticTests()
        result, events, _ = case.run_room_workflow(flash=True)
        self.assertFalse(result['ok'])
        self.assertTrue(any(event['kind'] == 'log' and 'Flash' in event['text'] for event in events))
        result, events, _ = case.run_room_workflow(flash=False)
        self.assertEqual(result, {'ok': False, 'detail': '工作流已停止'})
        self.assertFalse(any('Flash' in event.get('text', '') for event in events))
        self.assert_no_entry()

    def test_existing_unity_process_is_not_playable_before_matching_game_init(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        with (patch.object(rooms.psutil, 'Process', return_value=process),
              patch.object(rooms.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(rooms, 'initialized_battle_launch', return_value=False),
              patch.object(rooms, 'close_disconnected_loading_battle', return_value=None),
              patch.object(rooms, 'monotonic', side_effect=[0, 1, 91]),
              patch.object(rooms, '_playing') as playable,
              self.assertRaisesRegex(TimeoutError, '未确认本房间')):
            rooms._wait_for_new_battle(73, '917', 100, self.stopped, scene_id=100001)
        playable.assert_not_called()
        self.assert_no_entry()

    def test_active_adventure_reuse_still_requires_same_map_difficulty_and_game_init(self):
        from macroflow.execution import ssjj_challenge_actions as room_actions

        process = Mock(pid=211)
        player = SimpleNamespace(_created_challenge_battle=SimpleNamespace(
            map_id=100001, adventure_difficulty=(1016, 101602), process=process, room_id='917'))
        room = {'channel': 'adventure', 'mode': '1', 'difficulty': 1016, 'multiple_id': 101602}
        with patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch', return_value=True) as initialized:
            self.assertIs(room_actions.native_adventure_process(player, room), process)
        initialized.assert_called_once_with(process, '917')
        with patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch', return_value=False):
            with self.assertRaisesRegex(RuntimeError, '房间已离开或发生变化'):
                room_actions.native_adventure_process(player, room)
        player._created_challenge_battle.map_id = 100002
        with self.assertRaisesRegex(RuntimeError, '关卡或冒险难度不一致'):
            room_actions.native_adventure_process(player, room)
        self.assert_no_entry()

    def test_adventure_activity_uses_its_protocol_without_a_local_mode_entry(self):
        self.bridge.festival_socket = 'festival'
        self.bridge.create_festival_room.return_value = SimpleNamespace(
            room_id='918', festival_id=66, difficulty_id=1340011)
        process = Mock(pid=212)
        with (patch.object(rooms, '_connect', return_value=(self.client, 73)),
              patch.object(rooms, '_require_no_battle'),
              patch.object(rooms, '_confirm_battle_entry', return_value=process)):
            self.assertIs(rooms.create_and_enter_activity(
                festival_id=66, difficulty_id=1340011, scene_id=134001,
                stopped=self.stopped, report=Mock()), process)
        self.bridge.enter_festival.assert_called_once_with(self.stopped)
        self.bridge.create_festival_room.assert_called_once_with(66, 1340011, self.stopped)
        self.assert_no_entry()

    def test_active_native_battle_skips_room_creation_without_any_local_entry(self):
        from macroflow.execution import ssjj_challenge_actions as room_actions, ssjj_input_hooks
        from macroflow.execution import zeustool_native_runner as runner

        room = {'channel': 'adventure', 'mode': '1', 'difficulty': 1016, 'multiple_id': 101602}
        player = SimpleNamespace(stop_event=Event(), wait_while_paused=Mock(return_value=0),
                                 _stop_mojin_aim=Mock(), _log_event=Mock(),
                                 _created_challenge_battle=SimpleNamespace(
                                     map_id=100001, adventure_difficulty=(1016, 101602),
                                     process=Mock(pid=211), room_id='917'))
        metadata, program, driver, runtime = {'map_ids': [100001]}, Mock(), Mock(), Mock()
        runtime.run.return_value = 'finished'
        with (patch.object(runner, 'load_native_program', return_value=(metadata, program)),
              patch.object(ssjj_input_hooks, 'battle_pids', return_value=[211]),
              patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch', return_value=True),
              patch.object(room_actions, 'run_challenge_action') as create,
              patch.object(runner, 'NativeBattleDriver', return_value=driver) as bind,
              patch.object(runner, 'NativeAutorouteRuntime', return_value=runtime)):
            self.assertEqual(runner.run_native_autoroute('unused.py', player, room=room), 'finished')
        create.assert_not_called()
        bind.assert_called_once_with(player, metadata, room=room)
        runtime.run.assert_called_once_with(program, source_globals=None)
        self.assert_no_entry()

    def test_protocol_checkpoint_pause_does_not_expire_account_confirmation(self):
        self.bridge.adventure_user_id = None
        clock, checkpoints = [0.0], [0]

        def checkpoint():
            checkpoints[0] += 1
            if checkpoints[0] == 2:
                clock[0] += 100
                self.bridge.adventure_user_id = 17

        with patch.object(rooms, 'monotonic', side_effect=lambda: clock[0]):
            try:
                rooms._confirm_adventure_channel(self.client, checkpoint=checkpoint)
            except TimeoutError as error:
                self.fail(f'Paused checkpoint expired account confirmation: {error}')
        self.assertEqual(checkpoints[0], 2)
        self.assert_no_entry()

    def test_protocol_checkpoint_pause_does_not_expire_channel_confirmation(self):
        self.bridge.rpg_authenticated = False
        self.bridge.rpg_socket = 'rpg'
        self.bridge.probe_rpg.return_value = False
        clock, checkpoints = [0.0], [0]

        def checkpoint():
            checkpoints[0] += 1
            if checkpoints[0] == 2:
                clock[0] += 100
                self.bridge.rpg_authenticated = True

        with patch.object(rooms, 'monotonic', side_effect=lambda: clock[0]):
            try:
                rooms._confirm_adventure_channel(self.client, checkpoint=checkpoint)
            except TimeoutError as error:
                self.fail(f'Paused checkpoint expired channel confirmation: {error}')
        self.assertEqual(checkpoints[0], 2)
        self.assert_no_entry()

    def test_unconfirmed_protocol_channel_times_out_without_local_entry_or_room_create(self):
        self.bridge.rpg_authenticated = False
        self.bridge.rpg_socket = 'rpg'
        self.bridge.probe_rpg.return_value = False
        clock = [0.0]
        stopped = self.client.stopped = Mock()
        stopped.is_set.return_value = False
        stopped.wait.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        with (patch.object(rooms, 'monotonic', side_effect=lambda: clock[0]),
              self.assertRaisesRegex(TimeoutError, '未确认服务器频道') as caught):
            rooms._confirm_adventure_channel(self.client)
        self.assertNotIn('首页', str(caught.exception))
        self.assertFalse(self.bridge.rpg_authenticated)
        self.bridge.create_adventure_room.assert_not_called()
        self.assert_no_entry()
