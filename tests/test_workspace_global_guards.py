"""Private-workspace image guards must never fall back to desktop input."""
import copy
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from macroflow.core.models import Workflow
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.execution.player.guards import GuardsMixin
from macroflow.execution.workspace_instance import current_workspace, execution_workspace
from macroflow.services.guards import GuardService
from macroflow.services.playback import PlaybackService


@contextmanager
def workspace():
    with patch('macroflow.execution.workspace_instance._session', None), \
            patch('macroflow.execution.workspace_instance._execution_sessions', []):
        with execution_workspace(SimpleNamespace(handle=object())):
            yield


class WorkspaceGlobalGuardTests(unittest.TestCase):
    def service(self, actions=None, mode='image'):
        recognition = dict(module_kind='recognition', name='image', enabled=True,
                           recognize=mode, template='test.png', region=[10, 20, 40, 30], threshold=.85)
        action = dict(module_kind='action', category='workflow_global', name='close-popup', enabled=True,
                      recognition_key='r', start_delay_ms=0, interval_ms=100, hold_enabled=False,
                      on_success_actions=copy.deepcopy(actions if actions is not None else [
                          dict(type='match_click', target='region', button='left', count=1)]),
                      on_timeout_actions=[])
        events = []
        service = GuardService(clock=lambda: 1., emit=events.append)
        with patch('macroflow.services.guards.load_module_objects', return_value={'r': recognition, 'a': action}):
            self.assertEqual(service.register_workflow(Workflow(steps=[
                dict(kind='global_module', enabled=True, config={'module_key': 'a'})])), 1)
        return service, events

    def player(self):
        player = MacroPlayer()
        player._private_execution = True
        player.guard_settle_ms = 0
        player._play_guard_actions = Mock()
        return player

    def hit(self, **extra):
        result = dict(kind='success', guard_key='a', log_subject='close-popup',
                      action_module=dict(module_kind='action', enabled=True,
                                         on_success_actions=[dict(type='match_click', target='region')],
                                         on_timeout_actions=[]),
                      recognition=dict(recognize='image', region=[10, 20, 40, 30]),
                      match=dict(x=10, y=20, width=40, height=30, center_x=30, center_y=35),
                      actions=[dict(type='match_click', target='region')])
        result.update(extra)
        result['_guard_workspace'] = current_workspace()
        return result

    def test_safe_service_is_polled_in_current_workspace(self):
        service, _ = self.service()
        player = self.player()
        owner = SimpleNamespace(player=player, _guard_poll_impl=service.poll)
        with workspace(), patch('macroflow.services.guards.capture_bgr', return_value=(np.zeros((100, 100, 3)), (0, 0))), \
                patch.object(service, '_recognition', return_value=(True, self.hit()['match'], 'matched')):
            result = PlaybackService._poll_guards(owner)
        self.assertIsNotNone(result)
        self.assertEqual(result['guard_key'], 'a')

    def test_arbitrary_poller_remains_blocked(self):
        callback = Mock()
        owner = SimpleNamespace(player=self.player(), _guard_poll_impl=callback)
        with workspace():
            self.assertIsNone(PlaybackService._poll_guards(owner))
        callback.assert_not_called()

    def test_private_battle_without_workspace_remains_blocked(self):
        service, _ = self.service()
        with patch.object(service, 'poll', wraps=service.poll) as callback:
            owner = SimpleNamespace(player=self.player(), _guard_poll_impl=callback)
            self.assertIsNone(PlaybackService._poll_guards(owner))
            callback.assert_not_called()

    def test_unsafe_bound_actions_are_not_captured_or_evaluated(self):
        for action in (dict(type='open_app', path='not-run.exe'), dict(type='restart_workflow'),
                       dict(type='mouse_click', x=20, y=20), dict(type='key_press', key='w')):
            with self.subTest(action=action['type']):
                service, events = self.service([action])
                with workspace(), patch('macroflow.services.guards.capture_bgr', return_value=(np.zeros((100, 100, 3)), (0, 0))) as capture, \
                        patch.object(service, '_recognition', return_value=(True, self.hit()['match'], 'matched')) as recognize:
                    self.assertIsNone(service.poll())
                capture.assert_not_called()
                recognize.assert_not_called()
                self.assertTrue(any('私有桌面' in event.get('text', '') for event in events))

    def test_non_image_recognition_stays_blocked(self):
        for mode in ('text', 'number', 'process'):
            with self.subTest(mode=mode):
                service, _ = self.service(mode=mode)
                with workspace(), patch('macroflow.services.guards.capture_bgr', return_value=(np.zeros((100, 100, 3)), (0, 0))) as capture, \
                        patch.object(service, '_recognition', return_value=(True, self.hit()['match'], 'matched')) as recognize:
                    self.assertIsNone(service.poll())
                capture.assert_not_called()
                recognize.assert_not_called()

    def test_safe_handler_runs_inline_and_restores_guard_state(self):
        player = self.player()
        with workspace():
            player.handle_guard_hit(self.hit())
        player._play_guard_actions.assert_called_once()
        self.assertEqual(player._handler_depth, 0)

    def test_workspace_poll_can_interrupt_then_resume_same_player(self):
        player = self.player()
        with workspace():
            player.on_guard_poll = Mock(side_effect=[self.hit(), None])
            self.assertTrue(player._poll_guards())
        self.assertEqual(player.on_guard_poll.call_count, 2)
        self.assertEqual(player._handler_depth, 0)
        player._play_guard_actions.assert_called_once()

    def test_unsafe_hit_is_rejected_even_with_safe_module_payload(self):
        for extra in (dict(activation_hwnd=123), dict(script='not-run.py'),
                      dict(click=[1, 2]), dict(close_process_name='not-run.exe'),
                      dict(actions=[dict(type='restart_workflow')])):
            with self.subTest(extra=extra):
                player = self.player()
                with workspace():
                    self.assertFalse(player.handle_guard_hit(self.hit(**extra)))
                player._play_guard_actions.assert_not_called()

    def test_held_input_and_stop_keep_priority(self):
        player = self.player()
        player.on_guard_poll = Mock()
        player._held_keys.add('w')
        with workspace():
            self.assertFalse(player._poll_guards())
            player.stop_event.set()
            with self.assertRaises(PlaybackStopped):
                player._poll_guards()
        player.on_guard_poll.assert_not_called()

    def test_private_match_uses_existing_owned_window_click_route(self):
        service, _ = self.service()
        player = self.player()
        owner = SimpleNamespace(player=player, _guard_poll_impl=service.poll)
        player.on_guard_poll = lambda: PlaybackService._poll_guards(owner)
        player._scale_region = lambda region: region
        player._mouse_click_group = lambda: nullcontext()
        player._click_workspace_point = Mock()
        player._play_guard_actions = lambda actions, hwnd, hit, **kwargs: GuardsMixin._play_guard_actions(
            player, actions, hwnd, hit, **kwargs)
        player._run_action_sequence = Mock(side_effect=lambda actions, hwnd, **_kwargs: [
            player._execute_bound_match_click(action, hwnd) for action in actions])
        with workspace(), patch('macroflow.services.guards.capture_bgr', return_value=(np.zeros((100, 100, 3)), (0, 0))), \
                patch.object(service, '_recognition', return_value=(True, self.hit()['match'], 'matched')), \
                patch('macroflow.execution.player.modules.send_move_absolute') as foreground_move:
            self.assertTrue(player._poll_guards())
        foreground_move.assert_not_called()
        self.assertEqual(player._click_workspace_point.call_count, 1)
        self.assertEqual(player._click_workspace_point.call_args.args[:5], (30, 35, 'left', 1, None))
        self.assertEqual(player._handler_depth, 0)
        self.assertEqual(player._guard_processing_depth, 0)
        self.assertIsNone(player._bound_match_context)

    def test_image_observation_is_logged_on_change_not_each_poll(self):
        service, events = self.service()
        clock = Mock(return_value=1.)
        service.clock = clock
        with patch('macroflow.services.guards.capture_bgr', return_value=(np.zeros((100, 100, 3)), (0, 0))), \
                patch.object(service, '_recognition', return_value=(False, None, 'not matched')):
            service.poll()
            clock.return_value = 2.
            service.poll()
        observations = [e for e in events if '已执行图像检测' in e.get('text', '')]
        self.assertEqual(len(observations), 1)
        self.assertIn('未命中', observations[0]['text'])

    def test_workspace_change_during_recognition_discards_hit(self):
        service, _ = self.service()
        nested = execution_workspace(SimpleNamespace(handle=object()))

        def recognize(*_args):
            nested.__enter__()
            return True, self.hit()['match'], 'matched'

        with workspace(), patch('macroflow.services.guards.capture_bgr', return_value=(np.zeros((100, 100, 3)), (0, 0))), \
                patch.object(service, '_recognition', side_effect=recognize):
            try:
                self.assertIsNone(service.poll())
            finally:
                nested.__exit__(None, None, None)

    def test_workspace_change_before_handler_or_click_is_rejected(self):
        player = self.player()
        player._click_workspace_point = Mock()
        with workspace():
            hit = self.hit()
            player._bound_match_context = dict(recognition=hit['recognition'], match=hit['match'],
                                               _guard_workspace=current_workspace())
            with execution_workspace(SimpleNamespace(handle=object())):
                self.assertIs(player.handle_guard_hit(hit), False)
                with self.assertRaisesRegex(RuntimeError, '桌面已变化'):
                    player._execute_bound_match_click(dict(type='match_click', target='region'), None)
        player._play_guard_actions.assert_not_called()
        player._click_workspace_point.assert_not_called()


if __name__ == '__main__':
    unittest.main()
