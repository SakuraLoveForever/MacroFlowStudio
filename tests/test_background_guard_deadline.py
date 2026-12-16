"""Background guard and finite-plugin regressions, with no native game operations."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from macroflow.execution import background_game_actions as actions
from macroflow.services.guards import Guard, GuardService
from macroflow.services.plugin_settings import _normalized
from macroflow.core.module_schema import new_action_module, new_recognition_module, resolve_bound_module
from macroflow.execution.background_game_guards import BackgroundGameGuard, GuardFrame, background_game_guard_scope, current_background_guard
from macroflow.execution.player import MacroPlayer


class BackgroundGuardDeadlineTests(unittest.TestCase):
    def test_production_plugin_settings_always_use_two_minutes(self):
        for plugin in ('lobby_adventure_open', 'lobby_popup_cleanup', 'lobby_chat_collapse', 'king_scuffle_afk'):
            for timeout in (20, 50, 100):
                with self.subTest(plugin=plugin, timeout=timeout):
                    config = _normalized(plugin, {'wait_timeout_seconds': timeout, 'block_until_success': False})
                    self.assertEqual(config['wait_timeout_seconds'], 120)
                    self.assertIs(config['block_until_success'], True)

    def test_background_guard_capture_never_falls_back_to_desktop(self):
        source = Mock()
        source.capture.return_value = None
        service = GuardService(clock=lambda: 0)
        service.guards = [Guard('reward', {'enabled': True, 'recognize': 'image', 'template': 'reward.png',
            'region': [1372, 55, 68, 48], 'action_module': {'module_kind': 'action', 'enabled': True},
            'recognition_module': {'recognize': 'image', 'enabled': True}})]
        with patch('macroflow.services.guards.current_background_guard', return_value=source, create=True), \
                patch('macroflow.services.guards.capture_bgr', return_value=(np.zeros((20, 20, 3)), (0, 0))) as desktop, \
                patch.object(service, '_recognition', return_value=(False, None, 'miss')):
            self.assertIsNone(service.poll())
        source.capture.assert_called_once()
        desktop.assert_not_called()

    def run_adventure(self, *, success_after=None, blocking=True):
        self.clock = 0.
        progress = Mock()
        def wait(seconds):
            self.clock += seconds
            return self.clock < 100
        with patch.object(actions, 'AdventureRecovery') as recovery, \
                patch.object(actions, 'game_processes', return_value=[SimpleNamespace(pid=7)]), \
                patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock), \
                patch.object(actions, 'AdventureEntry') as entry:
            recovery.return_value.platform_supported = True
            recovery.return_value.desktop = None
            entry.return_value.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
            entry.return_value.click_surface.return_value = True
            entry.return_value._match.side_effect = lambda *_: ({'home': 1} if success_after is not None and self.clock >= success_after else None)
            result = actions.run_background_game_action('lobby_adventure_open', stopped=lambda: False,
                    wait=wait, progress=progress, wait_timeout_seconds=60, block_until_success=blocking)
            return result, entry.return_value.click_surface.call_count

    def test_adventure_confirmation_keeps_checking_after_old_twelve_seconds(self):
        result, clicks = self.run_adventure(success_after=30)
        self.assertIs(result, True)
        self.assertEqual(clicks, 1)
        self.assertGreaterEqual(self.clock, 30)
        self.assertLess(self.clock, 60)

    def test_block_until_success_still_fails_at_one_minute(self):
        with self.assertRaises(actions.GameRuntimeFailure):
            self.run_adventure()
        self.assertEqual(self.clock, 60)

    def reward_guard(self, template):
        recognition = new_recognition_module(name='30元奖励叉叉', template=str(template),
            region=[1372, 55, 68, 48], threshold=.99)
        action = new_action_module(name='30元奖励叉叉', recognition_key='reward-image',
            on_success_actions=[{'type': 'match_click', 'target': 'region', 'button': 'left', 'count': 1}])
        return Guard('reward', resolve_bound_module(action, {'reward-image': recognition}))

    def test_reward_uses_background_frame_origin_and_clicks_region_without_foreground_input(self):
        import cv2
        template = np.random.default_rng(7).integers(0, 255, (19, 18, 3), dtype=np.uint8)
        image = np.zeros((650, 1024, 3), np.uint8)
        image[60:79, 960:978] = template
        surface = SimpleNamespace(hwnd=11, window_rect=(416, 0, 1024, 650))
        source = Mock()
        source.capture.return_value = GuardFrame(image, (416, 0), surface, (11, 7, 'game'), Mock())
        player = MacroPlayer()
        player.guard_settle_ms = 0
        player._game_windows_no_focus = True
        player._source_screen = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        player._target_screen = {'left': 0, 'top': 0, 'width': 1280, 'height': 720}
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'reward.png'
            cv2.imwrite(str(path), template)
            service = GuardService(clock=lambda: 0)
            service.guards = [self.reward_guard(path)]
            with patch('macroflow.services.guards.current_background_guard', return_value=source), \
                    patch('macroflow.services.guards.capture_bgr') as desktop, \
                    patch('macroflow.execution.player.guards.is_window', return_value=True), \
                    patch.object(player, '_wait'), \
                    patch('macroflow.execution.player.modules.send_move_absolute') as move, \
                    patch('macroflow.execution.player.modules.send_button') as button:
                hit = service.poll()
                self.assertIsNotNone(hit)
                self.assertEqual((hit['match']['center_x'], hit['match']['center_y']), (1385, 69))
                player.handle_guard_hit(hit)
            desktop.assert_not_called()
            move.assert_not_called()
            button.assert_not_called()
            self.assertEqual(source.click.call_count, 1)
            self.assertEqual(source.click.call_args.args[1:5], (1406, 79, 'left', 1))

    def test_region_outside_background_frame_is_explicit_and_does_not_search_elsewhere(self):
        source = Mock()
        source.capture.return_value = GuardFrame(np.zeros((650, 1024, 3)), (0, 0), Mock(), Mock(), Mock())
        events = []
        service = GuardService(clock=lambda: 0, emit=events.append)
        service.guards = [self.reward_guard('unused.png')]
        with patch('macroflow.services.guards.current_background_guard', return_value=source), \
                patch.object(service, '_recognition') as recognize:
            self.assertIsNone(service.poll())
        recognize.assert_not_called()
        self.assertIn('识别区域不在绑定后台画面内', str(events))

    def test_guard_scope_clears_binding_on_exception(self):
        self.assertIsNone(current_background_guard())
        with self.assertRaisesRegex(RuntimeError, 'cancel'):
            with background_game_guard_scope() as source:
                source.bind(Mock(desktop=None), Mock())
                self.assertIs(current_background_guard(), source)
                raise RuntimeError('cancel')
        self.assertIsNone(current_background_guard())
        self.assertIsNone(source.recovery)

    def test_background_click_refuses_changed_window_and_never_falls_back(self):
        surface = SimpleNamespace(hwnd=11, window_rect=(416, 0, 1024, 650),
            client_size=(1024, 650), process_path='game.exe')
        lobby = Mock(pid=7, **{'is_running.return_value': True})
        frame = GuardFrame(None, (416, 0), surface, (11, 7, 'game.exe'), lobby)
        with background_game_guard_scope() as source:
            source.bind(SimpleNamespace(lobby=lobby, desktop=None), Mock(is_set=lambda: False))
            source.entry = Mock()
            moved = SimpleNamespace(**vars(surface))
            moved.window_rect = (500, 0, 1024, 650)
            with patch('macroflow.input.wininput.get_window_info', return_value=moved), \
                    patch('macroflow.input.game_window_focus.window_identity', return_value=frame.identity):
                self.assertIs(source.click(frame, 1406, 79, 'left', 1), False)
            source.entry.click_surface.assert_not_called()

    def test_global_handler_time_and_overlapping_pause_do_not_consume_plugin_budget(self):
        from macroflow.services.playback import PlaybackService
        from macroflow.services import workflow
        playback = PlaybackService()
        player = playback.player
        player.guard_settle_ms = 0
        now = [0.]
        player.on_guard_poll = Mock(side_effect=[{'guard_key': 'reward'}, None])
        def handle(_hit):
            now[0] += 30
            player._total_pause_seconds += 10
        player.handle_guard_hit = handle
        def operation(_kind, **options):
            active_started = now[0] - options['paused_seconds']()
            self.assertTrue(options['wait'](0))
            self.assertEqual(now[0] - options['paused_seconds'](), active_started)
            self.assertEqual(player._guard_handling_seconds, 20)
            return True
        with patch('macroflow.services.workflow.get_plugin_settings', return_value={'wait_timeout_seconds': 60}), \
                patch('macroflow.services.workflow.run_background_game_action', side_effect=operation), \
                patch('macroflow.services.workflow._wait_active'), \
                patch('time.monotonic', side_effect=lambda: now[0]), \
                patch('time.perf_counter', side_effect=lambda: now[0]):
            self.assertIs(workflow._dispatch_plugin_step(playback, {'plugin': 'lobby_adventure_open'}, None, 0), True)
        self.assertIsNone(current_background_guard())

    def test_capture_pins_lobby_binding_and_rejects_a_replaced_source(self):
        lobby = Mock(pid=7)
        replacement = Mock(pid=8)
        recovery = SimpleNamespace(lobby=lobby, desktop=None)
        surface = SimpleNamespace(hwnd=11)
        image = np.zeros((650, 1024, 3))
        with background_game_guard_scope() as source:
            source.bind(recovery, Mock(is_set=lambda: False))
            source.entry = Mock()
            source.entry.find_surface.return_value = surface
            def replace_lobby(_surface):
                recovery.lobby = replacement
                return image, (416, 0), 11, (416, 0, 1024, 650)
            source.entry.capture_surface.side_effect = replace_lobby
            with patch('macroflow.input.game_window_focus.window_identity', return_value=(11, 7, 'game.exe')):
                self.assertIsNone(source.capture())
            source.entry.capture_surface.side_effect = None
            source.entry.capture_surface.return_value = image, (416, 0), 11, (416, 0, 1024, 650)
            with patch('macroflow.input.game_window_focus.window_identity', return_value=(11, 8, 'game.exe')):
                self.assertIs(source.capture().lobby, replacement)

    def test_cancelled_background_click_raises_playback_stop_without_input(self):
        from macroflow.execution.player.control import PlaybackStopped
        with background_game_guard_scope() as source:
            source.bind(Mock(desktop=None), Mock(is_set=lambda: True))
            source.entry = Mock()
            with self.assertRaises(PlaybackStopped):
                source.click(Mock(), 1406, 79, 'left', 1)
            source.entry.click_surface.assert_not_called()

    def test_server_first_wait_has_no_desktop_capture_before_a_verified_lobby(self):
        from macroflow.execution.game_server import enter_game_server
        source_seen = []
        service = GuardService(clock=lambda: 0)
        service.guards = [self.reward_guard('unused.png')]
        def wait(_seconds):
            source_seen.append(current_background_guard())
            service.poll()
            return False
        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))) as desktop, \
                patch.object(service, '_recognition', return_value=(False, None, '')):
            enter_game_server(1, stopped=lambda: False, wait=wait, progress=Mock(), existing_client_only=True)
        self.assertIsNotNone(source_seen[0])
        desktop.assert_not_called()
        self.assertIsNone(current_background_guard())

    def test_server_context_restores_its_caller_after_cancelled_first_wait(self):
        import inspect
        from macroflow.execution.game_server import enter_game_server
        self.assertIn('existing_client_only', inspect.signature(enter_game_server).parameters)
        seen = []
        with background_game_guard_scope() as outer:
            enter_game_server(1, stopped=lambda: False,
                wait=lambda _: seen.append(current_background_guard()) or False, progress=Mock())
            self.assertIs(current_background_guard(), outer)
            self.assertIsNot(seen[0], outer)
        self.assertIsNone(current_background_guard())

    def test_missing_background_frame_requires_a_fresh_continuous_hold(self):
        now = [0.]
        service = GuardService(clock=lambda: now[0])
        guard = self.reward_guard('unused.png')
        guard.obj.update(hold_enabled=True, hold_ms=10000)
        guard.interval_ms = 100
        service.guards = [guard]
        frame = GuardFrame(np.zeros((650, 1024, 3)), (416, 0), SimpleNamespace(hwnd=11),
                           (11, 7, 'game.exe'), SimpleNamespace(pid=7))
        source = Mock()
        source.capture.side_effect = [frame, None, frame, frame, frame]
        with patch('macroflow.services.guards.current_background_guard', return_value=source), \
                patch.object(service, '_recognition', return_value=(True, {'center_x': 1406, 'center_y': 79}, 'hit')):
            self.assertIsNone(service.poll())
            now[0] = 5
            self.assertIsNone(service.poll())
            self.assertEqual(guard.hold_state, {})
            now[0] = 11
            self.assertIsNone(service.poll())
            now[0] = 20.9
            self.assertIsNone(service.poll())
            now[0] = 21.2
            self.assertIsNotNone(service.poll())

    def test_missing_pixels_clear_only_visual_continuity_not_process_watchdog(self):
        from macroflow.core.workflow_plugins import process_absence_guard_config
        now = [0.]
        visual = self.reward_guard('unused.png')
        visual.obj.update(hold_enabled=True, hold_ms=10000)
        watchdog = Guard('watchdog', process_absence_guard_config({'process_name': 'MicroClient.exe', 'duration_ms': 5000}),
                         interval_ms=500)
        service = GuardService(clock=lambda: now[0])
        service.guards = [visual, watchdog]
        frame = GuardFrame(np.zeros((650, 1024, 3)), (416, 0), SimpleNamespace(hwnd=11),
                           (11, 7, 'game.exe'), SimpleNamespace(pid=7))
        source = Mock()
        source.capture.side_effect = [frame, None]
        def recognize(guard, *_):
            return (True, {'center_x': 1406, 'center_y': 79}, 'hit') if guard is visual else (False, None, 'missing')
        with patch('macroflow.services.guards.current_background_guard', return_value=source), \
                patch.object(service, '_recognition', side_effect=recognize):
            self.assertIsNone(service.poll())
            self.assertEqual(watchdog.missing_since, 0)
            now[0] = 5.1
            hit = service.poll()
        self.assertEqual(hit['guard_key'], 'watchdog')
        self.assertEqual(visual.hold_state, {})
        self.assertEqual(hit['kind'], 'timeout')

    def test_missing_shared_frame_also_invalidates_visual_guards_not_due_yet(self):
        now = [0.]
        holding = self.reward_guard('unused.png')
        holding.obj.update(hold_enabled=True, hold_ms=10000)
        holding.interval_ms = 10000
        other = self.reward_guard('unused.png')
        other.key = 'other'
        other.interval_ms = 100
        service = GuardService(clock=lambda: now[0])
        service.guards = [holding, other]
        source = Mock()
        source.capture.side_effect = [GuardFrame(np.zeros((650, 1024, 3)), (416, 0), SimpleNamespace(hwnd=11),
                           (11, 7, 'game.exe'), SimpleNamespace(pid=7)), None]
        with patch('macroflow.services.guards.current_background_guard', return_value=source), \
                patch.object(service, '_recognition', side_effect=lambda guard, *_:
                             (guard is holding, {'center_x': 1406, 'center_y': 79}, 'observation')):
            self.assertIsNone(service.poll())
            self.assertTrue(holding.hold_state)
            now[0] = 5
            self.assertIsNone(service.poll())
        self.assertEqual(holding.hold_state, {})

    def test_uncertain_guard_receipt_is_logged_as_unconfirmed_not_success(self):
        from macroflow.execution.adventure_entry import BackgroundClickReceipt
        player = MacroPlayer()
        player.on_log = Mock()
        player._bound_match_context = {'_background_click': Mock(return_value=BackgroundClickReceipt('原窗口已变化'))}
        with patch('macroflow.execution.player.modules.send_move_absolute') as move:
            player._click_module_point(5, 5, 'left', 1)
        message = player.on_log.call_args.args[0]
        self.assertIn('结果未确认', message)
        self.assertIn('原窗口已变化', message)
        self.assertNotIn('已发送后台点击', message)
        move.assert_not_called()
