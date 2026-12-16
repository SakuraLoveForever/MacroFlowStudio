"""Workflow plugins retain the workflow's enabled global guards."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.core.workflow_plugins import process_absence_guard_config
from macroflow.services.guards import GuardService
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_plugin_step
from tests.test_global_detect import GuardTestHelpers


class BackgroundGuardTests(GuardTestHelpers, unittest.TestCase):
    def test_settlement_button_can_fire_on_the_first_matching_sweep(self):
        now = [100.0]
        service = GuardService(clock=lambda: now[0])
        service.register_module('confirm', {'recognize': 'image', 'start_delay_ms': 0,
            'action_module': {}, 'on_success_actions': [{'type': 'match_click'}]}, interval_ms=1000)
        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))), \
                patch.object(service, '_recognition', side_effect=[(False, None, ''), (True, None, '')]):
            self.assertIsNone(service.poll(only_present_keys={'confirm'}))
            now[0] += 0.21
            hit = service.poll(only_present_keys={'confirm'})
        self.assertIsNotNone(hit)
        self.assertEqual(hit['guard_key'], 'confirm')

    def test_settlement_scope_observes_visible_cooldown_without_running_absent_actions(self):
        service = GuardService(clock=lambda: 100.)
        settlement = service.register_module('settlement', {'recognize': 'image',
            'run_code_on_timeout': True, 'on_timeout_actions': [{'type': 'delay'}],
            'action_module': {}, 'not_found_timeout_ms': 1, 'start_delay_ms': 0})
        service.register_module('other', {'recognize': 'image'})
        observed = set()
        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))), \
                patch.object(service, '_recognition', return_value=(False, None, '')) as recognize:
            self.assertIsNone(service.poll(only_present_keys={'settlement'}, observed=observed))
            self.assertEqual(observed, set())
            settlement.cooldown_until = 105
            service._next_sweep = 0
            recognize.return_value = (True, None, '')
            self.assertIsNone(service.poll(only_present_keys={'settlement'}, observed=observed))
            self.assertEqual(observed, {'settlement'})
        self.assertEqual([call.args[0] for call in recognize.call_args_list], [settlement, settlement])

    def test_guard_sweep_retains_process_absence_restart_from_first_row(self):
        now = [100.]
        service = GuardService(clock=lambda: now[0])
        service.register_module('watchdog', process_absence_guard_config({
            'process_name': 'game.exe', 'duration_ms': 1000}))
        with patch('macroflow.services.guards.running_process_names', return_value=set()), \
                patch('macroflow.services.guards.capture_bgr') as capture:
            self.assertIsNone(service.poll())
            now[0] += 1.1
            hit = service.poll()
        self.assertEqual(hit['actions'], [{'type': 'restart_workflow',
                                         'restart_workflow_target_row': 1,
                                         'restart_workflow_restore_repeats': True}])
        capture.assert_not_called()

    def test_paused_time_does_not_trigger_the_shared_process_absence_watchdog(self):
        now = [100.]
        service = GuardService(clock=lambda: now[0])
        service.register_module('watchdog', process_absence_guard_config({
            'process_name': 'game.exe', 'duration_ms': 1000}))
        playback = PlaybackService()
        playback.set_guard_poll(service.poll, lambda paused: setattr(service, 'paused', paused))

        with patch('macroflow.services.guards.running_process_names', return_value=[]) as names:
            self.assertIsNone(service.poll())
            now[0] = 100.5
            playback.pause()
            now[0] = 200.5
            self.assertIsNone(service.poll())
            names.assert_called_once()
            playback.resume()
            self.assertIsNone(service.poll())
            now[0] = 201.
            hit = service.poll()

        self.assertEqual(hit['actions'][0]['type'], 'restart_workflow')

    def test_failed_process_snapshot_breaks_continuous_absence_evidence(self):
        now = [100.]
        service = GuardService(clock=lambda: now[0])
        service.register_module('watchdog', process_absence_guard_config({
            'process_name': 'game.exe', 'duration_ms': 1000}))

        with patch('macroflow.services.guards.running_process_names',
                   side_effect=[[], OSError('snapshot unavailable'), [], []]):
            self.assertIsNone(service.poll())
            now[0] = 100.5
            self.assertIsNone(service.poll())
            now[0] = 101.5
            self.assertIsNone(service.poll())
            now[0] = 102.5
            hit = service.poll()

        self.assertEqual(hit['actions'][0]['type'], 'restart_workflow')

    def test_plugin_dispatch_keeps_workflow_guard_callback_even_on_failure(self):
        for plugin in ('game_server', 'lobby_adventure_open', 'adventure_rooms'):
            for fail in (False, True):
                with self.subTest(plugin=plugin, fail=fail):
                    original = Mock(name='workflow_poll', return_value=None)
                    player = SimpleNamespace(stop_event=threading.Event(), on_guard_poll=original)
                    playback = SimpleNamespace(player=player)
                    guards = Mock()
                    guards.poll.return_value = None
                    target = {'game_server': 'macroflow.execution.game_server.enter_game_server',
                              'lobby_adventure_open': 'macroflow.services.workflow.run_background_game_action',
                              'adventure_rooms': 'macroflow.services.workflow._run_adventure_rooms'}[plugin]
                    def run(*_args, **_kwargs):
                        player.on_guard_poll()
                        if fail:
                            raise RuntimeError('plugin failed')
                    with patch('macroflow.services.workflow.get_plugin_settings', return_value={}), \
                            patch(target, side_effect=run):
                        if fail:
                            with self.assertRaisesRegex(RuntimeError, 'plugin failed'):
                                _run_plugin_step(playback, {'plugin': plugin}, guards, 0)
                        else:
                            _run_plugin_step(playback, {'plugin': plugin}, guards, 0)
                    original.assert_called_once_with()
                    guards.poll.assert_not_called()
                    self.assertIs(player.on_guard_poll, original)

    def test_tk_guard_sweep_delivers_queued_hit_then_process_watchdog(self):
        app = self._make_guard_app()
        app.workflow_stop = threading.Event()
        queued = {'click': (0, 0)}
        app._pending_global_guard_hits = [queued]
        step = {'kind': 'global_module', 'step_id': 'watchdog', 'config': {
            'plugin': 'process_absence_restart', 'process_name': 'game.exe', 'duration_ms': 1000}}
        app.workflow = Workflow(steps=[step])
        app._register_workflow_global_modules([step])
        app._pending_global_guard_hits = [queued]
        self.assertEqual(app._evaluate_global_guards_sync().hit, queued)
        guard = app.global_guards['workflow:watchdog']
        with patch('macroflow.ui.app.guards.is_process_running', return_value=False), \
                patch('macroflow.ui.app.guards.capture_bgr') as capture, \
                patch('macroflow.ui.app.guards.time.perf_counter', return_value=100.):
            guard['last_check_time'] = 0
            guard['not_found_since'] = None
            self.assertIsNone(app._evaluate_global_guards())
        with patch('macroflow.ui.app.guards.is_process_running', return_value=False), \
                patch('macroflow.ui.app.guards.time.perf_counter', return_value=101.1):
            hit = app._evaluate_global_guards()
        self.assertEqual(hit['actions'][0]['restart_workflow_target_row'], 1)
        self.assertTrue(hit['actions'][0]['restart_workflow_restore_repeats'])
        self.assertEqual(app._pending_global_guard_hits, [])
        capture.assert_not_called()

    def test_finite_background_waits_poll_all_workflow_guards(self):
        from macroflow.ui.app.background_game_plugin import run_background_game_workflow
        app = self._make_guard_app()
        app.workflow_stop = threading.Event()
        app._guard_wait = Mock(return_value=True)
        def action(_kind, **kwargs):
            self.assertTrue(kwargs['wait'](0))
        with patch('macroflow.ui.app.background_game_plugin.run_background_game_action', side_effect=action), \
                patch('macroflow.ui.app.background_game_plugin.get_plugin_settings', return_value={}):
            run_background_game_workflow(app, 'lobby_adventure_open')
        app._guard_wait.assert_called_once_with(0)

    def test_visual_global_hit_is_handled_before_finite_plugin_proceeds(self):
        import numpy as np
        from macroflow.execution.background_game_guards import GuardFrame
        playback = PlaybackService()
        service = GuardService(clock=lambda: 100.)
        service.register_module('expired', {'recognize': 'image', 'start_delay_ms': 0,
            'action_module': {'module_kind': 'action'}, 'recognition_module': {'recognize': 'image'},
            'on_success_actions': [{'type': 'delay', 'delay_ms': 1}]})
        playback.set_guard_poll(service.poll)
        events = []

        def action(_kind, **kwargs):
            self.assertTrue(kwargs['wait'](0))
            events.append('plugin')
            return True

        with patch('macroflow.services.workflow.get_plugin_settings', return_value={}), \
                patch('macroflow.services.workflow.run_background_game_action', side_effect=action), \
                patch('macroflow.execution.background_game_guards.BackgroundGameGuard.capture',
                      return_value=GuardFrame(np.zeros((650, 1024, 3)), (0, 0),
                                              SimpleNamespace(hwnd=5), (5, 7, 'game.exe'), SimpleNamespace(pid=7))), \
                patch('macroflow.services.guards.capture_bgr') as desktop, \
                patch.object(service, '_recognition', return_value=(True, None, '')), \
                patch.object(playback.player, 'handle_guard_hit', side_effect=lambda hit: events.append(hit['guard_key'])):
            self.assertIs(_run_plugin_step(playback, {'plugin': 'lobby_adventure_open'}, service, 0), True)
        self.assertEqual(events, ['expired', 'plugin'])
        desktop.assert_not_called()

    def test_global_step_control_request_finishes_finite_plugin_step(self):
        from macroflow.execution.player import EndCurrentScriptRequest, EndCurrentScriptRepeatRequest, GuardJumpRequest

        for request in (EndCurrentScriptRequest(), EndCurrentScriptRepeatRequest(), GuardJumpRequest(jump_row=2)):
            playback = PlaybackService()
            playback.set_guard_poll(Mock(side_effect=request))

            def action(_kind, **kwargs):
                kwargs['wait'](0)
                self.fail('插件继续执行了已经结束的步骤')

            with self.subTest(request=type(request).__name__), \
                    patch('macroflow.services.workflow.get_plugin_settings', return_value={}), \
                    patch('macroflow.services.workflow.run_background_game_action', side_effect=action):
                self.assertIs(_run_plugin_step(playback, {'plugin': 'lobby_adventure_open'}, None, 0), True)


if __name__ == '__main__':
    unittest.main()
