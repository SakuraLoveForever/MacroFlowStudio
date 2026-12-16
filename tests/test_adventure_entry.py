import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from macroflow.execution.adventure_entry import AdventureEntry


class AdventureEntryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('macroflow.input.game_window_focus.window_identity',
                                side_effect=lambda hwnd: (hwnd, 7, 'C:/game/lobby.exe')))
        self.entry = AdventureEntry()
        self.stopped = threading.Event()
        self.recovery = SimpleNamespace(desktop=None)
        self.entry._capture = Mock(return_value=('image', (0, 0), 11, (0, 0, 1024, 650)))
        self.entry._click = Mock(return_value=True)
        self.visible = {}
        self.entry._match = Mock(side_effect=lambda name, frame: self.visible.get(name))
        self.hit = {'center_x': 50, 'center_y': 60}

    def test_cleanup_modules_are_closed_in_the_original_macro_order(self):
        self.visible = {'资讯叉叉': self.hit, '精彩活动叉叉': self.hit, '聊天': self.hit, '板块_冒险模式': self.hit}
        self.assertFalse(self.entry.step(self.recovery, self.stopped, 0))
        self.assertEqual(self.entry._click.call_args.args[0], '资讯叉叉')
        del self.visible['资讯叉叉']
        self.assertFalse(self.entry.step(self.recovery, self.stopped, 2))
        self.assertEqual(self.entry._click.call_args.args[0], '精彩活动叉叉')
        del self.visible['精彩活动叉叉']
        self.assertFalse(self.entry.step(self.recovery, self.stopped, 4))
        self.assertEqual(self.entry._click.call_args.args[0], '聊天')
        self.assertFalse(self.entry.step(self.recovery, self.stopped, 6))
        self.assertEqual(self.entry._click.call_args.args[0], '板块_冒险模式')
        self.assertFalse(self.entry.ready)

    def test_only_the_observed_adventure_home_confirms_local_initialization(self):
        self.visible = {'主线关卡': self.hit}
        self.assertTrue(self.entry.step(self.recovery, self.stopped, 0))
        self.entry._click.assert_not_called()
        self.assertTrue(self.entry.ready)

    def test_unknown_or_loading_screen_never_claims_ready_or_clicks(self):
        self.assertFalse(self.entry.step(self.recovery, self.stopped, 0))
        self.entry._click.assert_not_called()

    def test_f12_during_capture_prevents_any_click(self):
        self.visible = {'精彩活动叉叉': self.hit}
        self.entry._capture.side_effect = lambda *a: (self.stopped.set() or ('image', (0, 0), 11, (0, 0, 1024, 650)))
        with self.assertRaises(InterruptedError):
            self.entry.step(self.recovery, self.stopped, 0)
        self.entry._click.assert_not_called()

    def test_chat_is_not_marked_complete_when_focus_guard_declines_click(self):
        self.visible = {'聊天': self.hit}
        self.entry._click.return_value = False
        self.entry.step(self.recovery, self.stopped, 0)
        self.assertFalse(self.entry.chat_done)

    def test_background_click_keeps_the_cursor_and_focus_untouched(self):
        from macroflow.input import wininput
        rect = (100, 100, 1024, 650)
        hit = {'center_x': 150, 'center_y': 160}
        with patch.object(wininput, 'user32') as native, \
                patch.object(wininput, 'get_window_info', return_value=SimpleNamespace(window_rect=rect)), \
                patch.object(wininput, 'send_move_absolute') as move, \
                patch('win32gui.ScreenToClient', return_value=(50, 60)), \
                patch('win32gui.PostMessage') as post:
            self.assertTrue(AdventureEntry()._click('聊天', hit, (None, (100, 100), 11, rect), self.stopped))
        move.assert_not_called()
        native.SetForegroundWindow.assert_not_called()
        self.assertEqual([c.args[1] for c in post.call_args_list], [0x200, 0x201, 0x202])

    def test_confirmed_dispatch_completes_once_without_focus_or_queued_fallback(self):
        from macroflow.input import wininput
        import pywintypes
        from macroflow.execution.adventure_entry import BackgroundClickUnconfirmed

        rect = (100, 100, 1024, 650)
        hit = {'center_x': 150, 'center_y': 160}
        frame = (None, (100, 100), 11, rect)
        position = (60 << 16) | 50
        expected = [call(11, message, keys, position, 0x22, 400)
                    for message, keys in ((0x0200, 0), (0x0201, 1), (0x0202, 0))]
        for scenario, results, length in (
            ('window replies with zero LRESULT', [(1, 0)] * 3, 3),
            ('move timeout stops before the press', [pywintypes.error(1460, 'SendMessageTimeout', 'timeout')], 1),
            ('release timeout does not retry', [(1, 0), (1, 0), pywintypes.error(1460, 'SendMessageTimeout', 'timeout')], 3),
        ):
            with (
                self.subTest(scenario=scenario),
                patch.object(wininput, 'user32') as native,
                patch.object(wininput, 'get_window_info', return_value=SimpleNamespace(window_rect=rect)),
                patch.object(wininput, 'send_move_absolute') as move,
                patch('win32gui.ScreenToClient', return_value=(50, 60)),
                patch('win32gui.PostMessage') as post,
                patch('win32gui.SendMessageTimeout', side_effect=results) as send,
            ):
                entry = AdventureEntry()
                if isinstance(results[-1], pywintypes.error):
                    error_type = BackgroundClickUnconfirmed if length == 3 else pywintypes.error
                    with self.assertRaises(error_type):
                        entry._click('主线快速支援', hit, frame, self.stopped, wait_for_dispatch=True)
                else:
                    self.assertTrue(entry._click('主线快速支援', hit, frame, self.stopped, wait_for_dispatch=True))
                self.assertEqual(send.call_args_list, expected[:length])
                post.assert_not_called()
                move.assert_not_called()
                native.SetForegroundWindow.assert_not_called()

    def test_declined_background_click_reports_the_actual_pre_send_reason(self):
        from macroflow.input import wininput
        rect = (100, 100, 1024, 650)
        for current, hit, reason in (
                (None, self.hit, '窗口已失效'),
                (SimpleNamespace(window_rect=(90, 100, 1024, 650)), self.hit, '位置或尺寸已变化'),
                (SimpleNamespace(window_rect=rect), {'center_x': 99, 'center_y': 160}, '坐标超出')):
            with self.subTest(reason=reason), \
                    patch.object(wininput, 'user32'), \
                    patch.object(wininput, 'get_window_info', return_value=current), \
                    patch('win32gui.PostMessage') as post:
                entry = AdventureEntry()
                self.assertFalse(entry._click('板块_冒险模式', hit, (None, (100, 100), 11, rect), self.stopped))
                self.assertIn(reason, entry.status)
                post.assert_not_called()

    def test_client_relative_surface_click_dispatches_once_without_screen_conversion(self):
        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe', class_name='ApolloRuntimeContentWindow')
        with patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                patch('win32gui.ScreenToClient') as convert, \
                patch('win32gui.SendMessageTimeout', return_value=(1, 0)) as send, \
                patch('win32gui.PostMessage') as post, \
                patch.object(self.stopped, 'wait', return_value=False):
            self.assertTrue(AdventureEntry().click_surface(surface, (780, 330), self.stopped))
        self.assertEqual(send.call_args_list, [call(11, message, keys, (330 << 16) | 780, 0x22, 400)
                         for message, keys in ((0x200, 0), (0x201, 1), (0x202, 0))])
        convert.assert_not_called()
        post.assert_not_called()

    def test_surface_timeout_distinguishes_move_from_a_possible_press_and_releases_it(self):
        import pywintypes
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe', class_name='ApolloRuntimeContentWindow')
        for phase, replies, expected_messages, queued_up in (
            ('move', [1460], [0x200], False),
            ('down', [0, 1460, 0], [0x200, 0x201, 0x202], False),
            ('up', [0, 0, 1460], [0x200, 0x201, 0x202], True),
            ('down', [0, 1460, 1460], [0x200, 0x201, 0x202], True),
        ):
            with self.subTest(phase=phase, replies=replies), \
                    patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                    patch('win32gui.SendMessageTimeout', side_effect=[
                        pywintypes.error(code, 'SendMessageTimeout', 'timeout') if code else (1, 0)
                        for code in replies]) as send, \
                    patch('win32gui.PostMessage') as post, \
                    patch.object(self.stopped, 'wait', return_value=False):
                with self.assertRaises(BackgroundClickTimeout) as error:
                    AdventureEntry().click_surface(surface, (780, 330), self.stopped)
                self.assertEqual(error.exception.phase, phase)
                self.assertEqual(error.exception.press_attempted, phase != 'move')
                self.assertEqual([item.args[1] for item in send.call_args_list], expected_messages)
                self.assertEqual(post.call_count, int(queued_up))
                if queued_up:
                    self.assertEqual(post.call_args.args, (11, 0x202, 0, (330 << 16) | 780))

    def test_uncertain_surface_release_does_not_post_to_a_replaced_owner(self):
        import pywintypes
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe', class_name='ApolloRuntimeContentWindow')
        replaced = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/other.exe', class_name='ApolloRuntimeContentWindow')
        release_attempted = [False]
        def send(_hwnd, message, *_args):
            if message == 0x202:
                release_attempted[0] = True
                raise pywintypes.error(1460, 'SendMessageTimeout', 'timeout')
            return 1, 0
        with patch('macroflow.input.wininput.get_window_info', side_effect=lambda _: replaced if release_attempted[0] else surface), \
                patch('win32gui.SendMessageTimeout', side_effect=send), \
                patch('win32gui.PostMessage') as post, \
                patch.object(self.stopped, 'wait', return_value=False):
            with self.assertRaises(BackgroundClickTimeout):
                AdventureEntry().click_surface(surface, (780, 330), self.stopped)
        post.assert_not_called()

    def test_surface_press_timeout_still_releases_before_cancellation(self):
        import pywintypes

        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe', class_name='ApolloRuntimeContentWindow')
        def send(_hwnd, message, *_args):
            if message == 0x201:
                self.stopped.set()
                raise pywintypes.error(1460, 'SendMessageTimeout', 'timeout')
            return 1, 0
        with patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                patch('win32gui.SendMessageTimeout', side_effect=send) as native:
            with self.assertRaises(InterruptedError):
                AdventureEntry().click_surface(surface, (780, 330), self.stopped)
        self.assertEqual([item.args[1] for item in native.call_args_list], [0x200, 0x201, 0x202])

    def test_surface_non_timeout_error_keeps_the_original_failure(self):
        import pywintypes

        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe', class_name='ApolloRuntimeContentWindow')
        error = pywintypes.error(5, 'SendMessageTimeout', 'access denied')
        with patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                patch('win32gui.SendMessageTimeout', side_effect=error) as send:
            with self.assertRaises(pywintypes.error) as caught:
                AdventureEntry().click_surface(surface, (780, 330), self.stopped)
        self.assertIs(caught.exception, error)
        send.assert_called_once()

    def test_surface_press_timeout_keeps_its_phase_when_release_also_fails(self):
        import pywintypes
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe',
                                  class_name='ApolloRuntimeContentWindow')
        with patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                patch('win32gui.SendMessageTimeout', side_effect=[(1, 0),
                    pywintypes.error(1460, 'SendMessageTimeout', 'timeout'),
                    pywintypes.error(1460, 'SendMessageTimeout', 'timeout')]), \
                patch('win32gui.PostMessage', side_effect=pywintypes.error(1400, 'PostMessage', 'window gone')):
            with self.assertRaises(BackgroundClickTimeout) as caught:
                AdventureEntry().click_surface(surface, (780, 330), self.stopped)
        self.assertEqual(caught.exception.phase, 'down')
        self.assertIn('后台松开排队失败', caught.exception.__notes__[0])

    def test_surface_press_timeout_is_preserved_if_the_window_disappears_before_release(self):
        import pywintypes
        from macroflow.execution.adventure_entry import BackgroundClickTimeout

        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe',
                                  class_name='ApolloRuntimeContentWindow')
        with patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                patch('win32gui.SendMessageTimeout', side_effect=[(1, 0),
                    pywintypes.error(1460, 'SendMessageTimeout', 'timeout'),
                    pywintypes.error(1400, 'SendMessageTimeout', 'window gone')]), \
                patch('win32gui.PostMessage') as post:
            with self.assertRaises(BackgroundClickTimeout) as caught:
                AdventureEntry().click_surface(surface, (780, 330), self.stopped)
        self.assertEqual(caught.exception.phase, 'down')
        self.assertIn('后台松开响应失败', caught.exception.__notes__[0])
        post.assert_not_called()

    def test_surface_click_rejects_changed_size_owner_or_stop_before_native_input(self):
        surface = SimpleNamespace(hwnd=11, window_rect=(0, 0, 1024, 650), client_size=(1024, 650), process_path='C:/game/lobby.exe', class_name='ApolloRuntimeContentWindow')
        for current in (None, SimpleNamespace(client_size=(1000, 650), process_path=surface.process_path),
                        SimpleNamespace(client_size=surface.client_size, process_path='C:/other.exe', class_name='ApolloRuntimeContentWindow')):
            with self.subTest(current=current), \
                    patch('macroflow.input.wininput.get_window_info', return_value=current), \
                    patch('win32gui.SendMessageTimeout') as send:
                self.assertFalse(AdventureEntry().click_surface(surface, (780, 330), self.stopped))
                send.assert_not_called()
        self.stopped.set()
        with patch('macroflow.input.wininput.get_window_info', return_value=surface), \
                patch('win32gui.SendMessageTimeout') as send:
            with self.assertRaises(InterruptedError):
                AdventureEntry().click_surface(surface, (780, 330), self.stopped)
            send.assert_not_called()

    def test_ineffective_background_clicks_never_switch_to_foreground_entry(self):
        self.visible = {'精彩活动叉叉': self.hit}
        for now in (0, 2, 4, 6):
            self.assertFalse(self.entry.step(self.recovery, self.stopped, now))
        self.assertEqual(self.entry._click.call_count, 4)

    def test_unknown_frames_do_not_disable_background_capture(self):
        for now in (0, 2, 4):
            self.assertFalse(self.entry.step(self.recovery, self.stopped, now))
        self.entry._click.assert_not_called()

    def test_timed_out_native_frame_never_blocks_or_queues_another_capture(self):
        from threading import Event

        release, entered = Event(), Event()
        entry = AdventureEntry(capture_timeout=.02)

        def slow_frame(*_args):
            entered.set()
            release.wait(5)
            return 'late'

        with patch('macroflow.execution.adventure_entry.background_frame', side_effect=slow_frame) as capture:
            try:
                self.assertIsNone(entry._paint(11, 1024, 650))
                self.assertTrue(entered.wait(1))
                self.assertIsNone(entry._paint(12, 1024, 650))
                capture.assert_called_once_with(11, 1024, 650)
            finally:
                release.set()

    def test_capture_uses_the_real_window_info_interface_without_activation(self):
        from macroflow.input.wininput import WindowInfo
        info = WindowInfo(11, 'game', 'ApolloRuntimeContentWindow', 'game.exe',
                          (100, 100, 1024, 650), (1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={11: 7}), \
                patch('macroflow.input.wininput.get_window_info', return_value=info), \
                patch('macroflow.execution.adventure_entry.background_frame', return_value='image'), \
                patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=True), \
                patch('win32gui.ClientToScreen', return_value=(104, 12)) as client_to_screen, \
                patch('macroflow.input.wininput.activate_window') as activate:
            frame = AdventureEntry()._capture(recovery, self.stopped)
        # 后台截图是客户区画面，命中坐标要按客户区在屏幕上的位置换算。
        self.assertEqual(frame, ('image', (104, 12), 11, info.window_rect))
        client_to_screen.assert_called_once_with(11, (0, 0))
        activate.assert_not_called()

    def test_capture_excludes_larger_hidden_messaging_window(self):
        from macroflow.input.wininput import WindowInfo
        hidden = WindowInfo(12, '', 'Messaging', 'game.exe', (0, 0, 1440, 789), (1424, 750))
        content = WindowInfo(11, '', 'ApolloRuntimeContentWindow', 'game.exe',
                             (267, 45, 1024, 650), (1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={12: 7, 11: 7}), \
                patch('macroflow.input.wininput.get_window_info', side_effect=lambda h: {11: content, 12: hidden}[h]), \
                patch('macroflow.input.wininput.user32.IsWindowVisible', side_effect=lambda h: h == 11), \
                patch('macroflow.execution.adventure_entry.background_frame', return_value='image') as capture, \
                patch('win32gui.ClientToScreen', return_value=(267, 45)), \
                patch('macroflow.input.wininput.activate_window') as activate:
            frame = AdventureEntry()._capture(recovery, self.stopped)
        capture.assert_called_once_with(11, 1024, 650)
        self.assertEqual(frame[2], 11)
        activate.assert_not_called()

    def test_hidden_air_content_is_not_treated_as_a_ready_render_surface(self):
        from macroflow.input.wininput import WindowInfo
        content = WindowInfo(11, '', 'ApolloRuntimeContentWindow', 'game.exe',
                             (0, 0, 1024, 650), (1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={11: 7}), \
                patch('macroflow.input.wininput.get_window_info', return_value=content), \
                patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=False), \
                patch('macroflow.execution.adventure_entry.background_frame') as capture:
            self.assertIsNone(AdventureEntry()._capture(recovery, self.stopped))
        capture.assert_not_called()

    def test_strict_capture_waits_for_first_rendered_frame_after_protocol_login(self):
        from macroflow.input.wininput import WindowInfo
        content = WindowInfo(11, '', 'ApolloRuntimeContentWindow', 'game.exe',
                             (0, 0, 1024, 650), (1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        entry = AdventureEntry()
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={11: 7}), \
                patch('macroflow.input.wininput.get_window_info', return_value=content), \
                patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=True), \
                patch('macroflow.execution.adventure_entry.background_frame', side_effect=[None, 'image']), \
                patch('win32gui.ClientToScreen', return_value=(0, 0)), \
                patch('macroflow.input.wininput.activate_window') as activate:
            self.assertIsNone(entry._capture(recovery, self.stopped))
            self.assertEqual(entry._capture(recovery, self.stopped)[0], 'image')
        activate.assert_not_called()

    def test_frame_scale_uses_the_captured_content_width(self):
        import numpy as np
        self.assertEqual(AdventureEntry._frame_scale(np.zeros((1080, 1920, 3), dtype=np.uint8)), 1.0)
        self.assertEqual(AdventureEntry._frame_scale(np.zeros((720, 1280, 3), dtype=np.uint8)), 1280 / 1920)
        self.assertEqual(AdventureEntry._frame_scale(None), 1.0)

    def test_window_control_box_scales_with_the_captured_width(self):
        self.assertEqual(AdventureEntry._control_box(1920), (120, 40))
        self.assertEqual(AdventureEntry._control_box(2560), (160, 53))
        self.assertEqual(AdventureEntry._control_box(1280), (80, 27))

    def test_match_ignores_hits_in_the_window_control_corner(self):
        import numpy as np
        frame = (np.full((1080, 1920, 3), 7, dtype=np.uint8), (0, 0), 11, (0, 0, 1920, 1080))
        for hit, expected in (
            ({'center_x': 1880, 'center_y': 10}, None),   # 窗口关闭按钮，不能点
            ({'center_x': 1880, 'center_y': 500}, {'center_x': 1880, 'center_y': 500}),
            ({'center_x': 900, 'center_y': 61}, {'center_x': 900, 'center_y': 61}),
        ):
            with patch('macroflow.execution.adventure_entry.module', return_value={'template': 'x.png'}), \
                    patch('macroflow.execution.adventure_entry.resolve_path', side_effect=lambda p: p), \
                    patch('macroflow.execution.adventure_entry.find_template_in_image', return_value=hit) as find, \
                    patch.object(AdventureEntry, '_frame_scale', return_value=1.0):
                self.assertEqual(AdventureEntry()._match('资讯叉叉', frame), expected)
            self.assertEqual(find.call_args.kwargs['scale'], 1.0)
            # 匹配前遮住右上角窗口控制按钮区（关闭按钮与资讯叉叉几乎一样）。
            sent = find.call_args.args[1]
            self.assertTrue((sent[:40, 1800:] == 0).all())
            self.assertTrue((sent[:40, :1800] == 7).all())
            self.assertTrue((sent[40:, :] == 7).all())
