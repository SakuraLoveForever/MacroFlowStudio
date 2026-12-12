import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
import psutil

from macroflow.core.image_match import load_image
from macroflow.execution import mojin_match as m
from macroflow.execution.adventure_battle_exit import AdventureBattleExit


class ProtocolMatchTests(unittest.TestCase):
    def test_busy_match_retries_after_cadence_in_the_same_idle_lobby(self):
        from macroflow.execution import ssjj_room_create as rooms

        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        battle = Mock(pid=400, **{'create_time.return_value': 135.0})
        match = m.MojinProtocolMatch()
        now = [0.0]
        attempts = []

        def enter(**_):
            attempts.append(now[0])
            if len(attempts) < 3:
                raise rooms.FestivalMatchBusy('busy')
            return battle

        with (patch.object(m, 'desktop_key_down', return_value=False),
              patch.object(m, 'monotonic', side_effect=lambda: now[0]),
              patch.object(match, '_wait', side_effect=lambda: now.__setitem__(0, now[0] + .5)),
              patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                           if names == m.LOBBY_PROCESSES else []),
              patch('tools.ssjj_create_room.create_and_enter_activity', side_effect=enter)):
            self.assertEqual(match.wait_for_battle(), (400, 135.0))
        self.assertEqual(attempts, [0.0, m._RETRY_SECONDS, 2 * m._RETRY_SECONDS])

    def test_busy_retry_stops_if_a_battle_appears_during_the_wait(self):
        from macroflow.execution import ssjj_room_create as rooms

        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        active = []
        match = m.MojinProtocolMatch()
        with (patch.object(m, 'desktop_key_down', return_value=False),
              patch.object(match, '_wait', side_effect=lambda: active.append(Mock())),
              patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                           if names == m.LOBBY_PROCESSES else active),
              patch('tools.ssjj_create_room.create_and_enter_activity',
                    side_effect=rooms.FestivalMatchBusy('busy')) as enter,
              self.assertRaisesRegex(RuntimeError, '战斗进程')):
            match.wait_for_battle()
        enter.assert_called_once()

    def test_busy_retry_obeys_stop_and_lobby_identity(self):
        from macroflow.execution import ssjj_room_create as rooms

        for changed in ('stop', 'lobby'):
            with self.subTest(changed=changed):
                lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
                stopped = Event()
                match = m.MojinProtocolMatch(stopped=stopped)

                def changed_state():
                    if changed == 'stop':
                        stopped.set()
                    else:
                        lobby.create_time.return_value = 101.0

                with (patch.object(m, 'desktop_key_down', return_value=False),
                      patch.object(match, '_wait', side_effect=changed_state),
                      patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                                   if names == m.LOBBY_PROCESSES else []),
                      patch('tools.ssjj_create_room.create_and_enter_activity',
                            side_effect=rooms.FestivalMatchBusy('busy')) as enter,
                      self.assertRaises(InterruptedError if changed == 'stop' else RuntimeError)):
                    match.wait_for_battle()
                enter.assert_called_once()

    def test_unconfirmed_or_fatal_match_error_is_not_retried(self):
        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        for error in (TimeoutError('no receipt'), RuntimeError('rejected')):
            with self.subTest(error=error):
                match = m.MojinProtocolMatch()
                with (patch.object(m, 'desktop_key_down', return_value=False),
                      patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                                   if names == m.LOBBY_PROCESSES else []),
                      patch('tools.ssjj_create_room.create_and_enter_activity', side_effect=error) as enter,
                      self.assertRaises(type(error))):
                    match.wait_for_battle()
                enter.assert_called_once()

    def test_unsettled_return_requires_bound_identity_original_lobby_and_no_battles(self):
        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        match = m.MojinProtocolMatch()
        identity = (400, 135.0)
        match._battle_identity = identity
        battles = [Mock()]
        with (patch.object(m, 'desktop_key_down', return_value=False),
              patch.object(m.psutil, 'Process', side_effect=psutil.NoSuchProcess(identity[0])),
              patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                           if names == m.LOBBY_PROCESSES else battles)):
            self.assertFalse(match.resume_matching_if_returned(identity))
            self.assertEqual(match._battle_identity, identity)
            battles.clear()
            self.assertTrue(match.resume_matching_if_returned(identity))
        self.assertIsNone(match._battle_identity)

    def test_unsettled_return_does_not_bind_a_different_lobby_or_ignore_a_new_battle(self):
        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        identity = (400, 135.0)
        match = m.MojinProtocolMatch()
        match._lobby = (300, 100.0)
        match._battle_identity = identity
        def replace_lobby():
            lobby.create_time.return_value = 101.0
            return True

        with (patch.object(m, 'desktop_key_down', return_value=False),
              patch.object(m.psutil, 'Process', side_effect=psutil.NoSuchProcess(identity[0])),
              patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                           if names == m.LOBBY_PROCESSES else []),
              patch.object(match, '_return_ready', side_effect=replace_lobby),
              self.assertRaisesRegex(RuntimeError, '大厅进程已变化')):
            match.resume_matching_if_returned(identity)
        self.assertEqual(match._battle_identity, identity)

    def test_original_live_battle_is_not_forgotten_when_enumeration_is_empty(self):
        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        identity = (400, 135.0)
        original = Mock(pid=identity[0], **{'create_time.return_value': identity[1], 'is_running.return_value': True})
        match = m.MojinProtocolMatch()
        match._battle_identity = identity
        with (patch.object(m, 'desktop_key_down', return_value=False),
              patch.object(m.psutil, 'Process', return_value=original),
              patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                           if names == m.LOBBY_PROCESSES else [])):
            self.assertFalse(match.resume_matching_if_returned(identity))
        self.assertEqual(match._battle_identity, identity)

    def test_wait_for_battle_binds_match_request_to_original_lobby(self):
        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        battle = Mock(pid=400, **{'create_time.return_value': 135.0})
        match = m.MojinProtocolMatch()
        with (patch.object(m, 'desktop_key_down', return_value=False),
              patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                           if names == m.LOBBY_PROCESSES else []),
              patch('tools.ssjj_create_room.create_and_enter_activity', return_value=battle) as enter,
              patch.object(match, '_click_matching') as click):
            self.assertEqual(match.wait_for_battle(), (400, 135.0))
        self.assertEqual(enter.call_args.kwargs['expected_lobby'], (300, 100.0))
        self.assertEqual(enter.call_args.kwargs['scene_id'], 109000)
        click.assert_not_called()

    def test_confirmed_old_battle_exit_prepares_rematch_without_lobby_screen(self):
        lobby = Mock(pid=300, **{'create_time.return_value': 100.0})
        previous = (400, 135.0)
        match = m.MojinProtocolMatch()
        match._battle_identity = previous
        with (patch.object(m, 'desktop_key_down', return_value=False),
              patch.object(m, 'game_processes', side_effect=lambda names: [lobby]
                           if names == m.LOBBY_PROCESSES else []),
              patch.object(m.psutil, 'Process', side_effect=psutil.NoSuchProcess(previous[0])),
              patch.object(match, '_matching_page') as page,
              patch.object(match, '_maybe_open_mojin_entry') as reopen):
            match.wait_for_settlement(previous)
        self.assertIsNone(match._battle_identity)
        page.assert_not_called()
        reopen.assert_not_called()


class BackgroundMatchTests(unittest.TestCase):
    def setUp(self):
        self.elapsed = 0
        self.stopped = Event()
        self.lobby = Mock(pid=300)
        self.lobby.create_time.return_value = 100.0
        self.lobbies = [self.lobby]
        self.battle = Mock(pid=400)
        self.battle.create_time.return_value = 135.0
        self.battle.exe.return_value = 'SSJJ_BattleClient_Unity.exe'
        self.battle.cmdline.return_value = []
        self.clicks = []
        self.logs = []
        self.match = m.MojinMatch(stopped=self.stopped, log=self.logs.append)
        self.enterContext(patch.object(self.match, '_wait', self.wait))
        self.enterContext(patch.object(m, 'monotonic', lambda: self.elapsed))
        self.enterContext(patch.object(m, 'time', lambda: 100 + self.elapsed))
        self.enterContext(patch.object(m, 'game_processes', self.processes))
        self.enterContext(patch.object(AdventureBattleExit, 'find_battle', return_value=400))
        self.playing = self.enterContext(patch.object(m, '_playing', side_effect=lambda _: self.elapsed == 40))
        self.key = self.enterContext(patch.object(m, 'desktop_key_down', return_value=False))
        self.page = self.enterContext(patch.object(self.match, '_matching_page',
                                                   side_effect=lambda: self.page_with_button(self.elapsed >= 2)))
        self.enterContext(patch.object(self.match._entry, '_capture', return_value=None))
        self.click = self.enterContext(patch.object(self.match, '_click_matching', side_effect=self.clicked))

    def wait(self):
        self.elapsed += 1
        if self.elapsed >= 60:
            self.fail('matching did not finish')

    def clicked(self, _):
        self.clicks.append(self.elapsed)
        return True

    @staticmethod
    def page_with_button(enabled):
        return (object() if enabled else None), True

    def processes(self, names):
        if names == m.LOBBY_PROCESSES:
            return self.lobbies
        return [self.battle] if 35 <= self.elapsed <= 40 else []

    def test_retries_recognized_button_until_battle_appears(self):
        self.assertEqual(self.match.wait_for_battle(), (400, 135.0))
        self.assertEqual(self.clicks, [2, 10, 18, 26, 34])
        self.assertEqual(self.elapsed, 40)

    def test_button_must_still_be_recognized_on_each_retry(self):
        self.page.side_effect = lambda: self.page_with_button(self.elapsed in (2, 27))
        self.assertEqual(self.match.wait_for_battle(), (400, 135.0))
        self.assertEqual(self.clicks, [2, 27])

    def test_click_and_battle_loading_have_distinct_diagnostics(self):
        self.page.side_effect = lambda: self.page_with_button(self.elapsed == 2)
        self.assertEqual(self.match.wait_for_battle(), (400, 135.0))
        self.assertEqual(self.clicks, [2])
        self.assertEqual(sum('已后台投递' in message for message in self.logs), 1)
        self.assertEqual(sum('当前大厅画面未识别到可用' in message for message in self.logs), 1)
        launch = next(i for i, message in enumerate(self.logs) if '检测到新战斗进程（PID 400）' in message)
        ready = next(i for i, message in enumerate(self.logs) if '摸金战场加载完成（PID 400）' in message)
        self.assertLess(launch, ready)

    def test_timeout_distinguishes_blocked_click_from_unconfirmed_click(self):
        with patch.object(m, '_MATCH_TIMEOUT', 12):
            self.click.side_effect = None
            self.click.return_value = False
            with self.assertRaisesRegex(TimeoutError, '识别到可用.*未能投递点击'):
                self.match.wait_for_battle()
            self.assertEqual(sum('未能投递点击' in message for message in self.logs), 1)

            self.elapsed = 0
            self.click.side_effect = self.clicked
            with self.assertRaisesRegex(TimeoutError, '已后台投递.*2 次.*未确认启动新的摸金战斗进程'):
                self.match.wait_for_battle()
            self.assertEqual(self.clicks, [2, 10])

    def test_timeout_distinguishes_missing_frame_from_unrecognized_control(self):
        with patch.object(m, '_MATCH_TIMEOUT', 3):
            self.page.side_effect = None
            self.page.return_value = None, False
            with self.assertRaisesRegex(TimeoutError, '未能取得大厅后台画面'):
                self.match.wait_for_battle()

            self.elapsed = 0
            self.page.return_value = None, True
            with self.assertRaisesRegex(TimeoutError, '取得大厅后台画面.*未识别到.*可用'):
                self.match.wait_for_battle()

    def test_loading_timeout_preserves_process_evidence(self):
        self.playing.side_effect = None
        self.playing.return_value = False
        with patch.object(m, '_LOADING_TIMEOUT', 4):
            with self.assertRaisesRegex(TimeoutError, '等待摸金战场加载超时（PID 400）'):
                self.match.wait_for_battle()
        self.assertFalse(any('加载完成' in message for message in self.logs))

    def test_matching_loading_eof_closes_only_its_owned_battle_after_confirmation(self):
        self.playing.side_effect = None
        self.playing.return_value = True  # A local GameStart cannot outweigh a confirmed TCP EOF.
        self.battle.net_connections.return_value = []
        self.battle.is_running.return_value = True
        self.battle.wait.side_effect = lambda **_: setattr(self.battle.is_running, 'return_value', False)
        with (patch.object(AdventureBattleExit, 'find_battle', return_value=400),
              patch('macroflow.execution.adventure_battle_exit.battle_loading_tcp_eof',
                    return_value=('05:37:59,355', '05:38:04,489')) as eof,
              patch.object(self.match._stopped, 'wait')):
            with self.assertRaisesRegex(RuntimeError, r'摸金.*400.*TCP EOF'):
                self.match.wait_for_battle()
        self.battle.kill.assert_called_once_with()
        self.battle.wait.assert_called_once()
        self.assertGreaterEqual(eof.call_count, 3)
        self.assertTrue(all(item.args == (self.battle, None) for item in eof.call_args_list))
        self.assertFalse(any('加载完成' in message for message in self.logs))

    def test_battle_disappearing_during_eof_confirmation_cannot_report_success(self):
        self.playing.side_effect = None
        self.playing.return_value = True
        self.battle.net_connections.return_value = []
        self.battle.is_running.return_value = True

        def battles_while_current(names):
            if names == m.BATTLE_PROCESSES and not self.battle.is_running():
                return []
            return self.processes(names)

        def depart_during_wait(_seconds):
            self.battle.is_running.return_value = False

        with (patch.object(m, 'game_processes', side_effect=battles_while_current),
              patch.object(AdventureBattleExit, 'find_battle', return_value=400),
              patch('macroflow.execution.adventure_battle_exit.battle_loading_tcp_eof',
                    return_value=('05:37:59,355', '05:38:04,489')),
              patch.object(self.match._stopped, 'wait', side_effect=depart_during_wait),
              self.assertRaisesRegex(RuntimeError, '确认进入摸金战场前已退出')):
            self.match.wait_for_battle()
        self.playing.assert_not_called()
        self.battle.kill.assert_not_called()
        self.assertFalse(any('加载完成' in message for message in self.logs))

    def test_replaced_lobby_while_loading_prevents_battle_handoff(self):
        replacement = Mock(pid=301)
        replacement.create_time.return_value = 137.0

        def sample(_):
            if self.elapsed == 37:
                self.lobbies = [replacement]
            return self.elapsed == 40

        self.playing.side_effect = sample
        with self.assertRaisesRegex(RuntimeError, '大厅进程已变化'):
            self.match.wait_for_battle()
        self.assertLess(self.elapsed, 40)

    def test_second_lobby_appearing_during_final_sample_prevents_battle_handoff(self):
        def sample(_):
            if self.elapsed == 40:
                self.lobbies.append(Mock(pid=301))
                return True
            return False

        self.playing.side_effect = sample
        with self.assertRaisesRegex(RuntimeError, '只能有一个运行中的游戏大厅'):
            self.match.wait_for_battle()
        self.assertEqual(self.elapsed, 40)

    def test_existing_battle_is_not_adopted(self):
        self.elapsed = 36
        with self.assertRaisesRegex(RuntimeError, '已有未确认'):
            self.match.wait_for_battle()
        self.assertEqual(self.clicks, [])

    def test_adopts_only_the_running_mojin_battle_owned_by_the_bound_lobby(self):
        self.elapsed = 40
        with patch.object(AdventureBattleExit, 'find_battle', return_value=400) as owner:
            identity = self.match.adopt_current_battle()
        self.assertEqual(identity, (400, 135.0))
        self.match._require_round(identity)
        owner.assert_called_with(300)
        self.playing.assert_called_once_with(self.battle)
        self.assertEqual(self.clicks, [])

    def test_adoption_without_existing_battle_does_not_post_a_click(self):
        self.assertIsNone(self.match.adopt_current_battle())
        self.playing.assert_not_called()
        self.assertEqual(self.clicks, [])

    def test_adoption_rejects_multiple_existing_battles_before_sampling(self):
        with (patch.object(m, 'game_processes', return_value=[self.battle, Mock(pid=401)]),
              self.assertRaisesRegex(RuntimeError, '无法唯一确认')):
            self.match.adopt_current_battle()
        self.playing.assert_not_called()
        self.assertIsNone(self.match._battle_identity)
        self.assertEqual(self.clicks, [])

    def test_adoption_rejects_an_unowned_battle_and_an_unready_battle(self):
        self.elapsed = 36
        for owner in (None, 400):
            with (self.subTest(owner=owner), patch.object(AdventureBattleExit, 'find_battle', return_value=owner),
                  self.assertRaisesRegex(RuntimeError, '未确认当前摸金对局')):
                self.match.adopt_current_battle()
        self.assertIsNone(self.match._battle_identity)
        self.assertEqual(self.clicks, [])

    def test_adoption_refuses_battle_replaced_during_playing_check(self):
        self.elapsed = 40

        def replace(_):
            replacement = Mock(pid=400)
            replacement.create_time.return_value = 140.0
            self.battle = replacement
            return True

        self.playing.side_effect = replace
        with (patch.object(AdventureBattleExit, 'find_battle', return_value=400),
              self.assertRaisesRegex(RuntimeError, '战斗进程已变化')):
            self.match.adopt_current_battle()
        self.assertIsNone(self.match._battle_identity)
        self.assertEqual(self.clicks, [])

    def test_adoption_refuses_wrong_map_without_clicking(self):
        self.elapsed = 40
        self.playing.side_effect = RuntimeError('新战斗地图 47 不是摸金战场')
        with (patch.object(AdventureBattleExit, 'find_battle', return_value=400),
              self.assertRaisesRegex(RuntimeError, '地图 47')):
            self.match.adopt_current_battle()
        self.assertIsNone(self.match._battle_identity)
        self.assertEqual(self.clicks, [])

    def test_stop_during_adoption_prevents_battle_handoff(self):
        self.elapsed = 40

        def stop(_):
            self.stopped.set()
            return True

        self.playing.side_effect = stop
        with patch.object(AdventureBattleExit, 'find_battle', return_value=400), self.assertRaises(InterruptedError):
            self.match.adopt_current_battle()
        self.assertIsNone(self.match._battle_identity)
        self.assertEqual(self.clicks, [])

    def test_battle_before_first_click_is_not_adopted(self):
        self.page.side_effect = None
        self.page.return_value = None, True
        with self.assertRaisesRegex(RuntimeError, '非本次匹配'):
            self.match.wait_for_battle()
        self.assertEqual(self.clicks, [])

    def test_f12_stops_before_clicking_a_captured_button(self):
        def stop_during_capture():
            self.key.return_value = True
            return self.page_with_button(True)

        self.page.side_effect = stop_during_capture
        with self.assertRaises(InterruptedError):
            self.match.wait_for_battle()
        self.assertEqual(self.clicks, [])
        self.key.assert_called_with(m.VK_F12)

    def test_settlement_waits_for_exact_process_and_matching_page(self):
        identity = self.match.wait_for_battle()
        with self.assertRaisesRegex(RuntimeError, '上局尚未'):
            self.match.wait_for_battle()
        clicks = list(self.clicks)
        self.page.side_effect = lambda: self.page_with_button(self.elapsed >= 45)

        def process(pid):
            self.assertEqual(pid, 400)
            if self.elapsed < 43:
                return self.battle
            raise psutil.NoSuchProcess(pid)

        with patch.object(m.psutil, 'Process', side_effect=process):
            self.match.wait_for_settlement(identity)
        self.assertEqual(self.elapsed, 45)
        self.assertEqual(self.clicks, clicks)

    def test_return_can_open_lobby_entry_but_does_not_confirm_until_start_match(self):
        identity = self.match.wait_for_battle()
        self.page.side_effect = lambda: self.page_with_button(self.elapsed >= 46)
        self.clicks.clear()

        def process(pid):
            if self.elapsed < 43:
                return self.battle
            raise psutil.NoSuchProcess(pid)

        navigation = Mock(side_effect=lambda: self.clicks.append(self.elapsed))
        with (patch.object(m.psutil, 'Process', side_effect=process),
              patch.object(self.match, '_maybe_open_mojin_entry', navigation, create=True)):
            self.match.wait_for_settlement(identity)

        self.assertEqual(self.clicks, [43, 44, 45])
        self.assertEqual(self.elapsed, 46)

    def test_entry_uses_the_same_guarded_lobby_click_and_has_a_retry_limit(self):
        self.page.side_effect = lambda: self.page_with_button(self.elapsed >= 12)
        self.click.side_effect = lambda target, **kwargs: self.clicked(target)
        finder = Mock(return_value={'center_x': 300, 'center_y': 200})
        frame = np.zeros((500, 800, 3), dtype=np.uint8), (100, 200), 77, (100, 200, 800, 500)
        with (patch.object(self.match._entry, '_capture', return_value=frame),
              patch.object(m, '_find_lobby_mojin_entry', finder, create=True)):
            self.match.wait_for_battle()

        opened = [item for item in self.click.call_args_list if item.kwargs.get('label') == '摸金战场']
        self.assertEqual(len(opened), 2)
        self.assertTrue(all(item.args[0][0] == finder.return_value and item.args[0][1] is frame for item in opened))
        self.assertEqual(self.clicks[:3], [0, 8, 12])

    def prepare_reconnect(self, texts):
        identity = self.match.wait_for_battle()
        self.enterContext(patch.object(m, 'game_processes',
                                       side_effect=lambda names: self.lobbies if names == m.LOBBY_PROCESSES else [self.battle]))
        self.enterContext(patch.object(m, '_windows_for', create=True, return_value={99: self.battle.pid}))
        self.enterContext(patch.object(m, 'get_window_info', return_value=SimpleNamespace(
            hwnd=99, class_name='UnityWndClass', client_size=(1260, 840))))
        self.owner = self.enterContext(patch.object(m.win32process, 'GetWindowThreadProcessId',
                                                    return_value=(430, self.battle.pid)))
        self.paint = self.enterContext(patch.object(self.match._battle_capture, '_paint',
                                                    return_value=np.zeros((840, 1260, 3), dtype=np.uint8)))
        self.ocr = self.enterContext(patch.object(m, 'recognize_image', create=True, side_effect=texts))
        self.enterContext(patch.object(m, 'Thread', create=True,
                                       side_effect=lambda *, target, **_: SimpleNamespace(start=target)))
        return identity

    def test_reconnect_needs_distinct_consecutive_valid_frames_of_same_window(self):
        identity = self.prepare_reconnect([
            '断线重连次数:14剩', RuntimeError('OCR unavailable'), '断线重连次数 20',
            '断线重连次数 19', '断线重连次数 18', '断线重连次数 17',
        ])
        checker = getattr(self.match, 'check_reconnect', None)
        self.assertIsNotNone(checker, 'confirmed rounds need an independent reconnect check')
        checker(identity)
        checker(identity)
        self.assertEqual(self.paint.call_count, 1)
        self.elapsed += 1
        checker(identity)
        self.elapsed += 1
        checker(identity)
        self.owner.return_value = (431, 400)
        self.elapsed += 1
        checker(identity)
        self.owner.return_value = (430, 400)
        self.elapsed += 1
        checker(identity)
        self.elapsed += 1
        with self.assertRaises(m.MojinReconnectDetected):
            checker(identity)
        self.assertEqual(self.paint.call_count, 6)
        self.assertEqual(self.ocr.call_args.args[0].shape, (420, 756, 3))

    def test_unreadable_or_unrelated_text_cannot_confirm_reconnect(self):
        identity = self.prepare_reconnect(['网络不稳定，正在尝试重连', '断线重连次数说明', '已检测到本局结算'])
        for _ in range(3):
            self.match.check_reconnect(identity)
            self.elapsed += 4
        self.assertEqual(self.ocr.call_count, 3)

    def test_stale_worker_result_cannot_supply_one_of_the_two_reconnect_frames(self):
        identity = self.prepare_reconnect(['断线重连次数:14剩', '断线重连次数 13', '断线重连次数 12'])
        jobs = []
        m.Thread.side_effect = lambda *, target, **_: SimpleNamespace(start=lambda: jobs.append(target))
        self.match.check_reconnect(identity)
        for _ in range(4):
            self.elapsed += 1
            self.match.check_reconnect(identity)
        self.assertEqual(len(jobs), 1)
        jobs.pop()()
        self.match.check_reconnect(identity)
        for expected_count in (2, 3):
            self.elapsed += 1
            self.match.check_reconnect(identity)
            jobs.pop()()
            if expected_count == 2:
                self.match.check_reconnect(identity)
            else:
                with self.assertRaises(m.MojinReconnectDetected):
                    self.match.check_reconnect(identity)
            self.assertEqual(self.paint.call_count, expected_count)

    def confirm_reconnect(self):
        identity = self.prepare_reconnect(['断线重连次数:14剩', '断线重连次数 13'])
        self.match.check_reconnect(identity)
        self.elapsed += 1
        with self.assertRaises(m.MojinReconnectDetected):
            self.match.check_reconnect(identity)
        return identity

    def test_reconnect_closes_one_bound_process_then_waits_for_its_exit_and_matching_page(self):
        identity = self.confirm_reconnect()
        clicks = list(self.clicks)
        self.page.side_effect = lambda: self.page_with_button(self.elapsed >= 46)
        handle = SimpleNamespace(Close=Mock())

        def running(pid):
            self.assertEqual(pid, 400)
            if self.elapsed < 44:
                return self.battle
            raise psutil.NoSuchProcess(pid)

        def processes(names):
            if names == m.LOBBY_PROCESSES:
                return self.lobbies
            return [self.battle] if self.elapsed < 44 else []

        with (patch.object(m.game_processes, 'side_effect', processes),
              patch.object(m.psutil, 'Process', side_effect=running),
              patch.object(m.win32api, 'OpenProcess', return_value=handle) as bind,
              patch.object(m.win32api, 'TerminateProcess') as close_process):
            self.match.recover_reconnect(identity)
            with self.assertRaises(RuntimeError):
                self.match.recover_reconnect(identity)
        bind.assert_called_once_with(m.win32con.PROCESS_TERMINATE, False, 400)
        close_process.assert_called_once_with(handle, 1)
        handle.Close.assert_called_once_with()
        self.assertEqual(self.elapsed, 46)
        self.assertEqual(self.clicks, clicks)

    def test_reconnect_rechecks_f12_after_binding(self):
        self.run_reconnect_abort('f12')

    def test_reconnect_rechecks_window_after_binding(self):
        self.run_reconnect_abort('window')

    def test_reconnect_rechecks_lobby_after_binding(self):
        self.run_reconnect_abort('lobby')

    def test_reconnect_rechecks_process_after_binding(self):
        self.run_reconnect_abort('pid reuse')

    def test_reconnect_aborts_if_multiple_battles_appear(self):
        self.run_reconnect_abort('multiple')

    def test_reconnect_rechecks_freshness_after_binding(self):
        self.run_reconnect_abort('stale')

    def test_reconnect_stops_when_close_permission_is_denied(self):
        self.run_reconnect_abort('access denied')

    def run_reconnect_abort(self, case):
        identity = self.confirm_reconnect()
        handle = SimpleNamespace(Close=Mock())

        def bind(*_):
            if case == 'f12':
                self.key.return_value = True
            elif case == 'window':
                m.get_window_info.return_value.client_size = (1920, 1080)
            elif case == 'lobby':
                self.lobby.create_time.return_value += 1
            elif case == 'pid reuse':
                self.battle.create_time.return_value += 1
            elif case == 'multiple':
                m.game_processes.side_effect = lambda names: [self.battle, Mock()] if names == m.BATTLE_PROCESSES else self.lobbies
            elif case == 'stale':
                self.elapsed += 10
            elif case == 'access denied':
                raise m.pywintypes.error(5, 'OpenProcess', 'Access is denied')
            return handle

        with (patch.object(m.win32api, 'OpenProcess', side_effect=bind),
              patch.object(m.win32api, 'TerminateProcess') as close_process):
            with self.assertRaises(InterruptedError if case == 'f12' else RuntimeError):
                self.match.recover_reconnect(identity)
            close_process.assert_not_called()
            self.assertEqual(handle.Close.call_count, 0 if case == 'access denied' else 1)


class MatchingPageTests(unittest.TestCase):
    def test_recognizes_controls_with_margins_and_footer(self):
        title = load_image(m._ASSETS / 'mojin_title.png')
        button = load_image(m._ASSETS / 'mojin_start_match.png')
        frame = np.zeros((1419, 2222, 3), dtype=np.uint8)
        frame[160:244, 680:1020] = title
        frame[960:1045, 1160:1442] = button
        origin = (-60, 150)
        for scale in (1, .75, .5, .4):
            with self.subTest(scale=scale):
                resized = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                hit = m._find_matching_button(resized, origin)
                self.assertIsNotNone(hit)
                self.assertAlmostEqual(hit['center_x'], origin[0] + 1301 * scale, delta=2)
                self.assertAlmostEqual(hit['center_y'], origin[1] + 1002.5 * scale, delta=2)

    def test_requires_matching_title_and_enabled_button_at_client_scale(self):
        assets = m._ASSETS
        title = load_image(assets / 'mojin_title.png')
        button = load_image(assets / 'mojin_start_match.png')
        frame = np.zeros((1310, 2080, 3), dtype=np.uint8)
        origin = (200, -50)
        for title_visible, state in ((True, 'enabled'), (False, 'enabled'), (True, 'disabled'), (True, 'missing')):
            with self.subTest(title=title_visible, button=state):
                frame.fill(0)
                if title_visible:
                    frame[150:234, 620:960] = title
                if state == 'enabled':
                    frame[945:1030, 1110:1392] = button
                elif state == 'disabled':
                    frame[945:1030, 1110:1392] = cv2.cvtColor(button, cv2.COLOR_BGR2GRAY)[:, :, None]
                resized = cv2.resize(frame, None, fx=.75, fy=.75, interpolation=cv2.INTER_AREA)
                hit = m._find_matching_button(resized, origin)
                if title_visible and state == 'enabled':
                    self.assertIsNotNone(hit)
                    self.assertLessEqual(abs(hit['center_x'] - 1138), 1)
                    self.assertLessEqual(abs(hit['center_y'] - 691), 1)
                else:
                    self.assertIsNone(hit)

    def test_lobby_entry_needs_lobby_header_and_unique_exact_label_away_from_activity_title(self):
        frame = np.zeros((500, 800, 3), dtype=np.uint8)

        def box(label, x, y, score=.96):
            return {'text': label, 'center_x': round(x * 1.6), 'center_y': round(y * 1.6), 'score': score}

        lobby = [box('游戏大厅', 400, 31), box('精彩活动', 520, 30)]
        entry = box('摸金战场', 270, 226)
        with patch.object(m, 'recognize_image_with_boxes', create=True) as ocr:
            explicit = getattr(m, '_find_lobby_mojin_entry', None)
            self.assertIsNotNone(explicit, 'lobby navigation needs to verify the visible entry first')
            for labels, accepted in (
                (lobby + [entry], True),
                (lobby + [entry, box('玩法说明', 60, 110)], False),
                (lobby + [entry, box('摸金战场', 600, 234)], False),
                (lobby + [box('进阶摸金战场说明', 270, 226)], False),
                (lobby + [box('摸金战场', 270, 42)], False),
                ([entry], False),
            ):
                with self.subTest(labels=labels):
                    ocr.return_value = '', labels
                    target = explicit(frame, (80, -30))
                    if accepted:
                        self.assertEqual((target['center_x'], target['center_y']), (350, 196))
                    else:
                        self.assertIsNone(target)


class MatchingClickTests(unittest.TestCase):
    def test_click_requires_current_air_window_owner_and_geometry_and_no_battle(self):
        lobby = Mock(pid=300)
        endpoint = m.MojinMatch()
        image = np.zeros((500, 800, 3), dtype=np.uint8)
        rect, origin = (10, 20, 800, 500), (10, 20)
        hit = {'center_x': 400, 'center_y': 340}
        target = hit, (image, origin, 100, rect)
        window = SimpleNamespace(class_name='ApolloRuntimeContentWindow', window_rect=rect,
                                 client_size=(800, 500))
        with (patch.object(endpoint, '_require_lobby', return_value=lobby),
              patch.object(m, 'get_window_info', return_value=window),
              patch.object(m.user32, 'IsWindowVisible', return_value=True),
              patch.object(m.win32process, 'GetWindowThreadProcessId') as owner,
              patch.object(m.win32gui, 'ClientToScreen') as translate,
              patch.object(m, 'game_processes') as processes,
              patch.object(endpoint._entry, '_click', return_value=True) as click):
            for pid, current_origin, battles in ((310, origin, []), (300, (20, 30), []),
                                                 (300, origin, [Mock()])):
                with self.subTest(pid=pid, origin=current_origin, battles=bool(battles)):
                    owner.return_value = (1, pid)
                    translate.return_value = current_origin
                    processes.return_value = battles
                    self.assertFalse(endpoint._click_matching(target))
            click.assert_not_called()
            processes.return_value = []
            self.assertTrue(endpoint._click_matching(target))
            click.assert_called_once_with('开始匹配', hit, target[1], endpoint._stopped)


class MojinBattleConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.read = Mock()
        self.read.pid = 100
        self.read.field.side_effect = lambda component, field: field
        self.read.u32.return_value = 4
        self.read.read.side_effect = lambda field, size: {
            'RoomId': bytes(8),
            'LoadingFinish': b'\x01',
            'IsGameOver': b'\x00',
        }[field]
        self.map_id = 109000
        self.read._read_rift_context.side_effect = lambda name, sample: (
            self.map_id, sample([1], self.check))
        self.check = Mock()
        memory = SimpleNamespace(
            __name__='fixture',
            GameUnavailable=type('GameUnavailable', (RuntimeError,), {}),
            SnapshotChanged=type('SnapshotChanged', (RuntimeError,), {}),
            SSJJReader=Mock(),
        )
        context = memory.SSJJReader.return_value
        context.__enter__ = Mock(return_value=self.read)
        context.__exit__ = Mock(return_value=None)
        self.memory = memory
        self.process = Mock(pid=100)
        self.components = {name: name for name in ('RoomDataComponent', 'GameStateComponent', 'GameOverComponent')}
        patch('macroflow.execution.mojin_match.import_plugin', return_value=memory).start()
        patch('macroflow.execution.mojin_match.import_module',
              return_value=SimpleNamespace(component_map=lambda reader, entity: self.components)).start()
        self.addCleanup(patch.stopall)

    def test_loaded_expected_map_with_zero_room_id(self):
        self.assertTrue(m._playing(self.process))
        self.check.assert_called_once()

    def test_loaded_expected_map_without_room_component(self):
        del self.components['RoomDataComponent']
        self.assertTrue(m._playing(self.process))

    def test_wrong_map_cannot_confirm(self):
        self.map_id = 110000
        with self.assertRaisesRegex(RuntimeError, '不是摸金战场'):
            m._playing(self.process)

    def test_readiness_can_require_a_different_configured_map(self):
        self.map_id = 36
        self.assertTrue(m._playing(self.process, expected_map=36))
        with self.assertRaisesRegex(RuntimeError, '预期地图 37'):
            m._playing(self.process, expected_map=37)

    def test_uninitialized_map_is_transient(self):
        self.map_id = 0
        self.assertFalse(m._playing(self.process))

    def test_loading_or_ended_battle_cannot_confirm(self):
        initial_values = {'LoadingFinish': b'\x01', 'IsGameOver': b'\x00'}
        for field, value in (('LoadingFinish', b'\x00'), ('IsGameOver', b'\x01')):
            with self.subTest(field=field):
                values = initial_values | {field: value}
                self.read.read.side_effect = lambda name, size: values[name]
                self.assertFalse(m._playing(self.process))

    def test_reader_bound_to_different_pid_cannot_confirm(self):
        self.read.pid = 99
        self.assertFalse(m._playing(self.process))
        self.check.assert_not_called()

    def test_known_mono_initialization_failures_are_transient(self):
        self.memory.SSJJReader.side_effect = KeyError('Assembly-CSharp')
        self.assertFalse(m._playing(self.process))
        self.memory.SSJJReader.side_effect = RuntimeError(
            '尚未加载游戏类：Assets.Sources.Modules.Ui.UiEventCondition.UiIEventCondition，请进入关卡')
        self.assertFalse(m._playing(self.process))
        self.memory.SSJJReader.side_effect = RuntimeError('未核实的读取故障')
        with self.assertRaisesRegex(RuntimeError, '未核实的读取故障'):
            m._playing(self.process)
