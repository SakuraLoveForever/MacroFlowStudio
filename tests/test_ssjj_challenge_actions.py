import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.execution import ssjj_challenge_actions as challenge
from macroflow.execution.adventure_battle_exit import BattleProcessPending
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.control import PlaybackStopped
from macroflow.services.actions import action_defaults, action_summary, trace_action_text, validate_action
from tools.ssjj_challenge_battle import ChallengeBattleSettled


class ChallengeActionTests(TestCase):
    def test_saved_neon_activity_reopens_in_adventure_without_changing_its_stage(self):
        code = textwrap.dedent('''
            from PySide6.QtWidgets import QApplication
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog

            app = QApplication([])
            action = action_defaults('ssjj_create_and_join_room') | {
                'channel': 'activity', 'mode': '66:134001', 'difficulty': 1340011,
            }
            dialog = ActionDialog(None, action)
            tabs = dialog.widgets['channel']
            assert tabs.tabData(tabs.currentIndex()) == 'adventure'
            assert dialog.widgets['room_group'].currentData() == 66
            assert dialog.widgets['mode'].currentData() == '66:134001'
            assert dialog.widgets['difficulty'].currentData() == 1340011
            saved = dialog._collect()
            assert (saved['channel'], saved['mode'], saved['difficulty']) == ('adventure', '66:134001', 1340011)
            activity_tab = next(i for i in range(tabs.count()) if tabs.tabData(i) == 'activity')
            tabs.setCurrentIndex(activity_tab)
            group = dialog.widgets['room_group']
            assert {group.itemData(i) for i in range(group.count())} == {68}
        ''')
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', code], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, encoding='utf-8', timeout=30,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_head_labels_and_saved_scripts_preserve_target_and_default_feet(self):
        self.assertEqual(challenge.AIM_TARGETS, (('head', '头部'), ('center', '身体'), ('feet', '脚部')))
        self.assertEqual(action_defaults('ssjj_challenge_aim')['target_point'], 'feet')
        with tempfile.TemporaryDirectory() as folder:
            for point, label in challenge.AIM_TARGETS:
                action = {**action_defaults('ssjj_challenge_aim'), 'target_point': point}
                self.assertEqual(action_summary(action)[1], f'{label} · 持续 · 左键开火')
                for suffix in ('.json', '.py'):
                    path = Path(folder) / ('aim' + suffix)
                    storage.save_script(MacroScript(name='aim', actions=[action]), path)
                    self.assertEqual(storage.load_script(path).actions[0]['target_point'], point)

    def test_aim_editor_options_and_head_selection_roundtrip_offscreen(self):
        code = textwrap.dedent('''
            from PySide6.QtWidgets import QApplication
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            dialog = ActionDialog(None, action_defaults('ssjj_challenge_aim'))
            target = dialog.widgets['target_point']
            assert [target.itemText(i) for i in range(target.count())] == ['头部', '身体', '脚部']
            assert [target.itemData(i) for i in range(target.count())] == ['head', 'center', 'feet']
            assert target.currentData() == 'feet'
            target.setCurrentIndex(target.findData('head'))
            saved = dialog._collect()
            assert saved['target_point'] == 'head'
            reopened = ActionDialog(None, saved)
            assert reopened.widgets['target_point'].currentData() == 'head'
        ''')
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', code], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, encoding='utf-8', timeout=30,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_room_config_validates_and_keeps_password_out_of_summary(self):
        action = {**action_defaults('ssjj_create_and_join_room'), 'room_password': 'mypw22'}
        self.assertEqual(validate_action(action), [])
        self.assertEqual(action_summary(action)[:2], ('创建并加入房间', '挑战 · 丧尸围城 · 普通 · 已设密码'))
        self.assertTrue(validate_action({**action, 'channel': 'competitive'}))
        self.assertTrue(validate_action({**action, 'mode': 'titan_lab'}))
        self.assertTrue(validate_action({**action, 'difficulty': True}))
        self.assertTrue(validate_action({**action, 'room_password': ' UP '}))

    def test_unavailable_aim_stops_before_backend_and_can_be_saved(self):
        player = MacroPlayer()
        with (patch('macroflow.execution.ssjj_challenge_actions.AIM_EXECUTION_AVAILABLE', False),
              patch('tools.ssjj_create_room.create_and_enter_zombie') as enter,
              patch('tools.ssjj_challenge_battle.ChallengeBattle') as battle):
            action = action_defaults('ssjj_challenge_aim')
            self.assertEqual(validate_action(action), [])
            with self.assertRaisesRegex(RuntimeError, '实机验证'):
                player._execute_action(action, None)
            enter.assert_not_called()
            battle.assert_not_called()

    def test_confirmed_room_is_required_for_following_aim(self):
        player = MacroPlayer()
        process = Mock(pid=36801)
        room = {**action_defaults('ssjj_create_and_join_room'), 'room_password': 'sample'}
        aim = {**action_defaults('ssjj_challenge_aim'), 'target_point': 'center', 'seconds': 13}
        route = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47, 'target': [6127, 4352, 968]}

        def enter_room(*, password, stopped, report, checkpoint, rule_value, on_lobby_bound):
            self.assertEqual((password, rule_value), ('sample', 1))
            self.assertIs(stopped, player.stop_event)
            self.assertEqual(checkpoint, player.wait_while_paused)
            on_lobby_bound(Mock(pid=73))
            report({'room_id': '90001'})
            report({'started_room_id': '90001'})
            report({'timed_out_room_id': '90001', 'timeout_seconds': 50})
            report({'room_id': '90002'})
            report({'left_room_id': '90002'})
            report({'retrying_normal_room_create': True, 'reason': '重新建房请求尚未发送，正在重试一次。'})
            report({'room_id': '90003'})
            report({'started_room_id': '90003'})
            report({'joined_room_id': '90003', 'battle_pid': process.pid})
            return process

        with (patch('macroflow.execution.ssjj_challenge_actions.AIM_EXECUTION_AVAILABLE', True),
              patch('tools.ssjj_create_room.create_and_enter_zombie', side_effect=enter_room),
              patch('tools.ssjj_challenge_battle.ChallengeBattle') as battle,
              patch('tools.ssjj_mojin_actions.execute_mojin_action') as navigate,
              patch.object(player, '_log_event') as log,
              patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch',
                    return_value=False) as verify):
            player._execute_action(room, None)
            with self.assertRaisesRegex(RuntimeError, '刚创建的房间'):
                player._execute_action(aim, None)
            battle.assert_not_called()
            verify.return_value = True
            player._execute_action(route, None)
            player._execute_action(aim, None)
        log.assert_any_call('房间 90001 等待 50 秒未加载，确认旧局退出后将建新房。')
        log.assert_any_call('服务器确认已离开房间 90002，正在重新建房。')
        log.assert_any_call('重新建房请求尚未发送，正在重试一次。')
        verify.assert_called_with(process, '90003')
        navigate.assert_called_once_with(player, route, expected_process=process)
        battle.assert_called_once_with(player=player, expected_process=process)
        battle.return_value.__enter__.return_value.aim.assert_called_once_with(
            seconds=13, target_point='center', use_weapon_skill=True)

    def test_protected_room_playback_events_show_valid_configuration_without_password(self):
        trace, started = Mock(), Mock()
        player = MacroPlayer(on_trace=trace)
        player.on_action_start = started
        room = {**action_defaults('ssjj_create_and_join_room'), 'room_password': 'sample'}

        def enter_room(**options):
            self.assertEqual(options['password'], 'sample')
            options['on_lobby_bound'](Mock(pid=73))
            options['report']({'joined_room_id': '90001', 'battle_pid': 36801})
            return Mock(pid=36801)

        with patch('tools.ssjj_create_room.create_and_enter_zombie', side_effect=enter_room):
            player.play([room])
        self.assertEqual(room['room_password'], 'sample')
        for callback in (trace, started):
            event = callback.call_args.args[0]
            self.assertEqual(event['action']['room_password'], '***')
            self.assertEqual(trace_action_text(event),
                             '创建并加入房间 · 挑战 · 丧尸围城 · 普通 · 已设密码')

    def test_owned_challenge_actions_release_combat_before_return(self):
        aim = {**action_defaults('ssjj_challenge_aim'), 'seconds': 0}
        navigate = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47, 'target': [6127, 4352, 968]}
        for action, method in ((aim, 'aim'), (navigate, 'navigate_and_fight')):
            with self.subTest(action=action['type']):
                player = MacroPlayer()
                match = self._created_match(player)
                with (patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch', return_value=True),
                      patch.object(challenge, '_return_settled_challenge') as finish,
                      patch('tools.ssjj_challenge_battle.ChallengeBattle') as battle):
                    context = battle.return_value
                    combat = getattr(context.__enter__.return_value, method)
                    combat.side_effect = ChallengeBattleSettled('已结算')
                    finish.side_effect = lambda *args: context.__exit__.assert_called_once()
                    player._execute_action(action, None)
                finish.assert_called_once_with(player, match)

    def test_scope_does_not_handle_focus_errors_or_settlement_without_owned_process(self):
        player = MacroPlayer()
        match = self._created_match(player)
        with (patch.object(challenge, '_return_settled_challenge') as finish,
              patch('tools.ssjj_challenge_battle.ChallengeBattle')):
            for error in (RuntimeError('当前准星未锁定'), ValueError('目标坐标无效'), PlaybackStopped()):
                with self.assertRaises(type(error)) as raised:
                    with challenge.challenge_battle_scope(player, expected_process=match.process):
                        raise error
                self.assertIs(raised.exception, error)
            with challenge.challenge_battle_scope(player, expected_process=Mock(pid=45)):
                raise ChallengeBattleSettled('已结算')
            player._created_challenge_battle = None
            with challenge.challenge_battle_scope(player):
                raise ChallengeBattleSettled('已结算')
        finish.assert_not_called()

    def test_retries_return_until_exact_battle_exits_with_original_lobby(self):
        player = MacroPlayer()
        match = self._created_match(player)
        match.process.is_running.side_effect = [True, True, False]
        with (patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit') as exit_service,
              patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=match.lobby.pid),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch.object(challenge, 'monotonic', return_value=0),
              patch.object(player.stop_event, 'wait', return_value=False),
              patch.object(player, '_log_event') as log):
            exit = exit_service.return_value
            exit.find_battle.side_effect = [match.process.pid, match.process.pid, None]
            exit.return_requested = False
            exit.manual_return_observed = False
            exit.error = ''
            exit.watch.side_effect = [BattleProcessPending('旧会话正在分离'), match.process.pid]
            exit.request.return_value = match.process.pid
            challenge._return_settled_challenge(player, match)
        self.assertEqual(exit.watch.call_count, 2)
        exit.request.assert_called_once_with(match.lobby.pid, player.stop_event, expected_process=match.process,
                                             ready_only=True)
        exit.recover_stuck_return.assert_not_called()
        exit.close.assert_called_once()
        self.assertIsNone(player._created_challenge_battle)
        log.assert_any_call('房间 90001 的 Unity 战斗端已退出，大厅画面恢复尚未确认。')

    def test_stuck_return_times_out_without_forcing_owned_battle_closed(self):
        player = MacroPlayer()
        match = self._created_match(player)
        now = [0]

        def elapse(_):
            now[0] += 30
            return False

        with (patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit') as exit_service,
              patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=match.lobby.pid),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(player.stop_event, 'wait', side_effect=elapse),
              self.assertRaisesRegex(TimeoutError, '本局 Unity 战斗端仍在运行')):
            exit = exit_service.return_value
            exit.find_battle.return_value = match.process.pid
            exit.return_requested = False
            exit.manual_return_observed = False
            exit.error = ''
            exit.watch.return_value = match.process.pid
            exit.request.return_value = match.process.pid
            exit.recover_stuck_return.side_effect = AssertionError('不能强退原战斗进程')
            challenge._return_settled_challenge(player, match)
        exit.request.assert_called_once_with(match.lobby.pid, player.stop_event, expected_process=match.process,
                                             ready_only=True)
        exit.recover_stuck_return.assert_not_called()
        exit.close.assert_called_once()
        self.assertIs(player._created_challenge_battle, match)

    def test_settled_return_grace_does_not_run_during_pause(self):
        player = MacroPlayer()
        match = self._created_match(player)
        now = [0]

        def resume():
            elapsed = 45 - now[0]
            now[0] = 45
            return elapsed

        match.process.is_running.side_effect = [True, False]
        with (patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit') as exit_service,
              patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=match.lobby.pid),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(player, 'wait_while_paused', side_effect=resume),
              patch.object(player.stop_event, 'wait', return_value=False)):
            exit = exit_service.return_value
            exit.find_battle.side_effect = [match.process.pid, None]
            exit.manual_return_observed = False
            exit.watch.return_value = match.process.pid
            exit.request.return_value = match.process.pid
            challenge._return_settled_challenge(player, match)
        exit.request.assert_called_once_with(match.lobby.pid, player.stop_event, expected_process=match.process,
                                             ready_only=True)
        self.assertIsNone(player._created_challenge_battle)

    def test_manual_return_observed_during_preparation_suppresses_request(self):
        player = MacroPlayer()
        match = self._created_match(player)
        match.process.is_running.side_effect = [True, False]
        with (patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit') as exit_service,
              patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=match.lobby.pid),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch.object(challenge, 'monotonic', return_value=0),
              patch.object(player.stop_event, 'wait', return_value=False)):
            exit = exit_service.return_value
            exit.find_battle.side_effect = [match.process.pid, None]
            exit.return_requested = False
            exit.manual_return_observed = False
            exit.error = ''

            def observe(*args, **kwargs):
                exit.manual_return_observed = True
                return match.process.pid

            exit.watch.side_effect = observe
            challenge._return_settled_challenge(player, match)

        exit.watch.assert_called_once()
        exit.request.assert_not_called()
        exit.recover_stuck_return.assert_not_called()
        exit.close.assert_called_once()
        self.assertIsNone(player._created_challenge_battle)

    def test_return_timeout_identifies_the_unconfirmed_stage(self):
        cases = [
            ('replacement', '未能确认原游戏大厅和本局 Unity 战斗端的身份', 0),
            ('unavailable', '原生返厅入口尚未就绪', 0),
            ('failed', '原生返厅执行失败', 1),
            ('uncertain', '原生返厅请求结果未确认', 1),
        ]
        for phase, reason, requests in cases:
            with self.subTest(phase=phase):
                player = MacroPlayer()
                match = self._created_match(player)
                now = [0]

                def elapse(_):
                    now[0] += 15
                    return False

                with (patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit') as exit_service,
                      patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=match.lobby.pid),
                      patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
                      patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
                      patch.object(player.stop_event, 'wait', side_effect=elapse),
                      self.assertRaisesRegex(TimeoutError, reason)):
                    exit = exit_service.return_value
                    exit.find_battle.return_value = 42 if phase == 'replacement' else match.process.pid
                    exit.manual_return_observed = False
                    exit.error = ''
                    exit.watch.return_value = None if phase == 'unavailable' else match.process.pid

                    def request(*args, **kwargs):
                        if phase == 'uncertain':
                            raise OSError('返厅发送结果未知')
                        exit.error = '原生方法调用失败'
                        return match.process.pid

                    exit.request.side_effect = request
                    challenge._return_settled_challenge(player, match)
                self.assertEqual(exit.request.call_count, requests)
                exit.recover_stuck_return.assert_not_called()
                exit.close.assert_called_once()
                self.assertIs(player._created_challenge_battle, match)

    def test_wrong_lobby_or_battle_waits_without_return_until_manual_stop(self):
        for pid, replacement in [(42, None), (73, 36100)]:
            with self.subTest(lobby=pid, battle=replacement):
                player = MacroPlayer()
                match = self._created_match(player)
                with (patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit') as exit_service,
                      patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=pid),
                      patch('macroflow.execution.adventure_desktop.desktop_key_down', side_effect=[False, True]),
                      patch.object(player.stop_event, 'wait', return_value=False)):
                    exit = exit_service.return_value
                    exit.find_battle.return_value = replacement
                    with self.assertRaises(PlaybackStopped):
                        challenge._return_settled_challenge(player, match)
                if pid != match.lobby.pid:
                    exit.find_battle.assert_not_called()
                exit.request.assert_not_called()
                exit.recover_stuck_return.assert_not_called()
                exit.close.assert_called_once()
                self.assertTrue(player.stop_event.is_set())
                self.assertIs(player._created_challenge_battle, match)

    def _created_match(self, player):
        lobby = Mock(pid=73)
        lobby.is_running.return_value = True
        process = Mock(pid=36801)
        process.is_running.return_value = True
        match = challenge._CreatedChallenge('90001', process, lobby)
        player._created_challenge_battle = match
        return match

    def test_invalid_aim_configuration_is_rejected_before_input(self):
        action = action_defaults('ssjj_challenge_aim')
        for changes in ({'seconds': True}, {'seconds': -1}, {'seconds': 31},
                        {'target_point': 'arm'}, {'use_weapon_skill': 'false'}):
            with self.subTest(changes=changes):
                self.assertTrue(validate_action({**action, **changes}))

    def test_head_center_and_feet_aim_actions_reach_the_same_backend(self):
        for target_point in ('head', 'center', 'feet'):
            with self.subTest(target_point=target_point):
                action = {**action_defaults('ssjj_challenge_aim'), 'target_point': target_point}
                self.assertEqual(validate_action(action), [])
                player = Mock(_held_keys=set(), _held_buttons=set())
                process = Mock()
                with (patch.object(challenge, 'challenge_process', return_value=process),
                      patch.object(challenge, 'challenge_battle_scope') as scope):
                    challenge.run_challenge_action(player, action)
                scope.assert_called_once_with(player, expected_process=process, infer_map=True)
                scope.return_value.__enter__.return_value.aim.assert_called_once_with(
                    seconds=0, target_point=target_point, use_weapon_skill=True)

    def test_mojin_activity_waits_for_the_existing_confirmed_match_flow(self):
        player = MacroPlayer()
        action = {**action_defaults('ssjj_create_and_join_room'), 'channel': 'activity',
                  'mode': '68:10014', 'difficulty': 100021}
        self.assertEqual(validate_action(action), [])
        with (patch('macroflow.execution.mojin_match.MojinMatch') as matcher,
              patch('tools.ssjj_create_room.create_and_enter_zombie') as ordinary):
            player._execute_action(action, None)
        matcher.assert_called_once_with(stopped=player.stop_event, checkpoint=player.wait_while_paused,
                                        log=player._log_event)
        matcher.return_value.__enter__.return_value.wait_for_battle.assert_called_once_with()
        ordinary.assert_not_called()

    def test_titan_catalog_entry_uses_its_own_room_parameters(self):
        player = MacroPlayer()
        mode = {**action_defaults('ssjj_create_and_join_room'), 'mode': '1002:62'}
        self.assertEqual(validate_action(mode), [])
        def enter(**options):
            self.assertEqual(options['channel_type'], 2)
            settings = options['settings']
            self.assertEqual((settings.race_type, settings.scene_id, settings.rule_type, settings.rule_value),
                             (1002, 62, 4, 1))
            options['on_lobby_bound'](Mock(pid=73))
            options['report']({'joined_room_id': '90001', 'battle_pid': 36801})
            return Mock(pid=36801)

        with (patch('tools.ssjj_create_room.create_and_enter_zombie') as zombie,
              patch('tools.ssjj_create_room.create_and_enter_normal', side_effect=enter) as ordinary):
            player._execute_action(mode, None)
        zombie.assert_not_called()
        ordinary.assert_called_once()
        self.assertEqual(player._created_challenge_battle.map_id, 62)
