"""News guard dismissal stays on the matched game window."""
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from macroflow.execution import lobby_popup_windows as popup
from macroflow.execution.player import MacroPlayer, modules
from macroflow.execution.player.control import PlaybackStopped
from macroflow.input import wininput


class BackgroundNewsClickTests(TestCase):
    def setUp(self):
        self.window = SimpleNamespace(hwnd=5, title='提示', class_name='CAirLinkDialog',
                                      process_path='E:/game/MicroClient.exe',
                                      window_rect=(100, 150, 400, 300), client_size=(400, 300))
        self.identity = (5, 7, 'e:/game/microclient.exe')
        self.token = Event()
        self.wait = Mock()
        self.enterContext(patch('win32gui.WindowFromPoint', return_value=5))
        self.parent = self.enterContext(patch('win32gui.GetParent', return_value=0))
        self.info = self.enterContext(patch.object(wininput, 'get_window_info', return_value=self.window))
        self.enterContext(patch('macroflow.input.game_window_focus.window_identity', side_effect=lambda _h: self.identity))
        self.api = self.enterContext(patch.object(wininput, 'user32'))
        self.api.GetAncestor.return_value = 5
        self.api.GetWindow.return_value = 0
        self.api.IsWindowVisible.return_value = True
        self.api.IsWindow.return_value = True
        self.api.PostMessageW.return_value = True
        self.enterContext(patch('win32gui.ScreenToClient', return_value=(25, 35)))
        self.enterContext(patch('win32gui.ClientToScreen', return_value=(100, 150)))
        self.enterContext(patch('win32gui.ChildWindowFromPointEx', side_effect=lambda target, *_a: target))
        self.send = self.enterContext(patch('win32gui.SendMessageTimeout', return_value=0))

    def run_click(self):
        return popup.dismiss_news_at_point(125, 185, None, self.token, self.wait)

    def test_native_close_is_attempted_before_click_and_confirmed_absence_skips_click(self):
        self.wait.side_effect = lambda _ms: setattr(self.api.IsWindowVisible, 'return_value', False)
        self.assertEqual(self.run_click(), 'close')
        self.api.PostMessageW.assert_called_once_with(5, 0x0010, 0, 0)
        self.send.assert_not_called()

    def test_ignored_native_close_is_followed_by_client_messages(self):
        self.assertEqual(self.run_click(), 'click')
        self.api.PostMessageW.assert_called_once_with(5, 0x0010, 0, 0)
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201, 0x0202])
        self.assertTrue(all(c.args[0] == 5 and c.args[3] == (35 << 16) | 25
                            for c in self.send.call_args_list))

    def test_embedded_air_receives_click_without_window_close(self):
        self.window.class_name = 'ApolloRuntimeContentWindow'
        self.window.title = '生死狙击'
        self.window.process_path = 'E:/game/Lobby/AirLobbyPreloader.exe'
        self.identity = (5, 8, self.window.process_path.casefold())
        self.assertEqual(self.run_click(), 'click')
        self.api.PostMessageW.assert_not_called()
        self.assertEqual(self.send.call_count, 3)

    def test_air_child_keeps_its_render_surface_under_native_wrapper(self):
        outer = SimpleNamespace(hwnd=9, class_name='SSJJ_MainWnd')
        child = SimpleNamespace(hwnd=6, class_name='AirControl')
        self.window.class_name = 'ApolloRuntimeContentWindow'
        self.window.process_path = 'E:/game/Lobby/AirLobbyPreloader.exe'
        self.identity = (5, 8, self.window.process_path.casefold())
        self.info.side_effect = lambda h: {5: self.window, 6: child, 9: outer}.get(h)
        self.parent.return_value = 5
        with patch('win32gui.WindowFromPoint', return_value=6):
            self.assertEqual(self.run_click(), 'click')
        self.assertTrue(all(c.args[0] == 5 for c in self.send.call_args_list))
        self.api.PostMessageW.assert_not_called()

    def test_main_binding_resolves_notice_in_same_exact_process(self):
        bound = SimpleNamespace(hwnd=9, class_name='SSJJ_MainWnd')
        self.info.side_effect = lambda h: {5: self.window, 9: bound}.get(h)
        self.assertEqual(popup.dismiss_news_at_point(125, 185, 9, self.token, self.wait), 'click')
        self.api.PostMessageW.assert_called_once_with(5, 0x0010, 0, 0)

    def test_main_binding_rejects_notice_in_a_different_process(self):
        bound = SimpleNamespace(hwnd=9, class_name='SSJJ_MainWnd')
        self.info.side_effect = lambda h: {5: self.window, 9: bound}.get(h)
        with patch('macroflow.input.game_window_focus.window_identity',
                   side_effect=lambda h: (h, 99 if h == 9 else 7, 'e:/game/microclient.exe')):
            with self.assertRaisesRegex(RuntimeError, '绑定'):
                popup.dismiss_news_at_point(125, 185, 9, self.token, self.wait)
        self.api.PostMessageW.assert_not_called()
        self.send.assert_not_called()

    def test_foreign_main_and_outside_client_windows_receive_no_messages(self):
        for kind in ('foreign', 'main', 'outside'):
            with self.subTest(kind=kind):
                self.window.class_name = 'CAirLinkDialog'
                self.window.process_path = 'E:/game/MicroClient.exe'
                self.window.client_size = (400, 300)
                if kind == 'foreign':
                    self.window.process_path = 'E:/other/editor.exe'
                elif kind == 'main':
                    self.window.class_name = 'SSJJ_MainWnd'
                else:
                    self.window.client_size = (10, 10)
                with self.assertRaises(RuntimeError):
                    self.run_click()
        self.api.PostMessageW.assert_not_called()
        self.send.assert_not_called()

    def test_cancel_after_down_releases_same_target_and_preserves_cancellation(self):
        self.wait.side_effect = [None, PlaybackStopped()]
        with self.assertRaises(PlaybackStopped):
            self.run_click()
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201, 0x0202])

    def test_reused_target_after_close_never_receives_a_click(self):
        self.wait.side_effect = lambda _ms: setattr(self, 'identity', (5, 99, 'e:/other/editor.exe'))
        with self.assertRaises(RuntimeError):
            self.run_click()
        self.send.assert_not_called()

    def test_cancel_before_close_sends_nothing(self):
        self.token.set()
        with self.assertRaises(InterruptedError):
            self.run_click()
        self.api.PostMessageW.assert_not_called()
        self.send.assert_not_called()


class NewsGuardPlayerRouteTests(TestCase):
    def test_global_guard_actions_use_the_same_background_route(self):
        player = MacroPlayer()
        player._game_windows_no_focus = True
        player._wait = Mock()
        player.guard_settle_ms = 0
        hit = {
            'kind': 'success', 'log_subject': '全局模块 资讯叉叉', 'hwnd': None,
            'recognition': {'recognize': 'image', 'template': r'images\部分\资讯叉叉.png'},
            'action_module': {'name': '资讯叉叉'},
            'match': {'center_x': 125, 'center_y': 185},
            'actions': [{'type': 'match_click'}],
        }
        with (patch.object(popup, 'dismiss_news_at_point', return_value='click') as dismiss,
              patch.object(player, '_prepare_foreground_input', side_effect=AssertionError('foreground')),
              patch.object(modules, 'send_move_absolute', side_effect=AssertionError('cursor')),
              patch.object(modules, 'send_button', side_effect=AssertionError('physical click'))):
            player.handle_guard_hit(hit)
        dismiss.assert_called_once()
        self.assertEqual(dismiss.call_args.args[:3], (125, 185, None))

    def test_bound_news_match_uses_background_dismissal_under_no_focus(self):
        player = MacroPlayer()
        player._game_windows_no_focus = True
        player._wait = Mock()
        player._bound_match_context = {
            'match': {'center_x': 125, 'center_y': 185},
            'recognition': {'template': r'images\部分\资讯叉叉.png'},
        }
        with (patch.object(popup, 'dismiss_news_at_point', return_value='close') as dismiss,
              patch.object(player, '_prepare_foreground_input', side_effect=AssertionError('foreground')),
              patch.object(modules, 'send_move_absolute', side_effect=AssertionError('cursor')),
              patch.object(modules, 'send_button', side_effect=AssertionError('physical click'))):
            player._execute_bound_match_click({'type': 'match_click'}, None)
        dismiss.assert_called_once()
        self.assertEqual(dismiss.call_args.args[:3], (125, 185, None))

    def test_unrelated_module_retains_strict_input_check(self):
        player = MacroPlayer()
        player._game_windows_no_focus = True
        player._bound_match_context = {'recognition': {'template': 'other.png'}}
        with (patch.object(popup, 'dismiss_news_at_point') as dismiss,
              patch.object(player, '_prepare_foreground_input', side_effect=RuntimeError('strict'))):
            with self.assertRaisesRegex(RuntimeError, 'strict'):
                player._click_module_point(125, 185, 'left', 1)
        dismiss.assert_not_called()
