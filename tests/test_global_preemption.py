"""Cooperative global handling without desktop input or UI construction."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import MacroScript, NEXT_WORKFLOW_STEP_TARGET_ID, Workflow
from macroflow.core.storage import save_script
from macroflow.execution.background_policy import NoFocusError
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.execution.player.control import EndCurrentScriptRequest, GuardJumpRequest
from macroflow.services.guards import GuardService
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import (
    PLUGIN_LABELS, _dispatch_plugin_step, _run_room_plugin,
    _wait_active, _wait_for_adventure_attachment, run_workflow,
)


class GlobalPreemptionTests(unittest.TestCase):
    def test_plugin_zero_wait_stops_before_global_handler(self):
        playback = PlaybackService()
        player = playback.player

        def poll():
            player.stop_event.set()
            return {'guard_key': 'popup'}

        player.on_guard_poll = poll
        player.handle_guard_hit = Mock()
        with patch('macroflow.services.workflow.get_plugin_settings', return_value={}), \
                patch('macroflow.execution.game_server.enter_game_server',
                      side_effect=lambda _server, **options: self.assertFalse(options['wait'](0))):
            _dispatch_plugin_step(playback, {'plugin': 'game_server'}, None, 0)
        player.handle_guard_hit.assert_not_called()

    def test_plugin_zero_wait_completes_each_global_once(self):
        playback = PlaybackService()
        completed = Mock()
        hits = iter([{'guard_key': key, '_on_handled': completed} for key in ('a', 'b', 'a')])
        playback.player.on_guard_poll = lambda: next(hits, None)
        playback.player.handle_guard_hit = Mock()
        with patch('macroflow.services.workflow.get_plugin_settings', return_value={}), \
                patch('macroflow.execution.game_server.enter_game_server',
                      side_effect=lambda _server, **options: self.assertTrue(options['wait'](0))):
            _dispatch_plugin_step(playback, {'plugin': 'game_server'}, None, 0)
        self.assertEqual([call.args[0]['guard_key'] for call in playback.player.handle_guard_hit.call_args_list], ['a', 'b'])
        self.assertEqual(completed.call_count, 3)

    def test_attachment_wait_stops_before_global_handler(self):
        playback = PlaybackService()

        def poll():
            playback.player.stop_event.set()
            return {'guard_key': 'popup'}

        playback.player.on_guard_poll = poll
        playback.player.handle_guard_hit = Mock()
        with patch('macroflow.services.workflow.adventure_cleanup_blocker', side_effect=['pending', None]), \
                patch.object(playback.player.stop_event, 'wait', return_value=False):
            with self.assertRaises(PlaybackStopped):
                _wait_for_adventure_attachment(playback)
        playback.player.handle_guard_hit.assert_not_called()

    def test_attachment_wait_completes_global(self):
        playback = PlaybackService()
        completed = Mock()
        hits = iter([{'guard_key': 'popup', '_on_handled': completed}])
        playback.player.on_guard_poll = lambda: next(hits, None)
        playback.player.handle_guard_hit = Mock()
        with patch('macroflow.services.workflow.adventure_cleanup_blocker', side_effect=['pending', None]), \
                patch.object(playback.player.stop_event, 'wait', return_value=False):
            _wait_for_adventure_attachment(playback)
        completed.assert_called_once_with()

    def _room_plugin(self, player):
        def snapshot():
            player.stop_event.set()
            return {'running': True}

        closed = Event()
        closed.set()
        return SimpleNamespace(private_startup_pending=False, private_desktop=False,
                               thread=None, snapshot=snapshot, closed=closed, close=Mock(),
                                stop=Mock(), cleanup_pending=False, set_paused=Mock(), paused=False)

    def test_room_monitor_stops_before_global_handler(self):
        playback = PlaybackService()
        plugin = self._room_plugin(playback.player)

        def poll():
            playback.player.stop_event.set()
            return {'guard_key': 'popup'}

        playback.player.on_guard_poll = poll
        playback.player.handle_guard_hit = Mock()
        with self.assertRaises(PlaybackStopped):
            _run_room_plugin(playback, plugin, Mock(), label=PLUGIN_LABELS['adventure_rooms'], activity='test')
        playback.player.handle_guard_hit.assert_not_called()

    def test_room_monitor_completes_global(self):
        playback = PlaybackService()
        plugin = self._room_plugin(playback.player)
        completed = Mock()
        hits = iter([{'guard_key': 'popup', '_on_handled': completed}])
        playback.player.on_guard_poll = lambda: next(hits, None)
        playback.player.handle_guard_hit = Mock()
        _run_room_plugin(playback, plugin, Mock(), label=PLUGIN_LABELS['adventure_rooms'], activity='test')
        completed.assert_called_once_with()
        self.assertEqual(plugin.set_paused.call_args_list, [unittest.mock.call(True), unittest.mock.call(False)])
        self.assertIsNone(plugin.pause_source)

    def test_room_globals_bind_owned_recovery_and_freeze_worker_without_losing_user_pause(self):
        from macroflow.execution.background_game_guards import current_background_guard
        for was_paused in (False, True):
            with self.subTest(was_paused=was_paused):
                playback = PlaybackService()
                plugin = self._room_plugin(playback.player)
                plugin.recovery = SimpleNamespace(lobby=None, desktop=None)
                plugin.paused = was_paused
                plugin.set_paused.side_effect = lambda value: setattr(plugin, 'paused', value)
                hits = [{'guard_key': 'reward'}]
                def poll():
                    self.assertIs(current_background_guard().recovery, plugin.recovery)
                    return hits.pop() if hits else None
                def handle(_hit):
                    self.assertTrue(plugin.paused)
                    self.assertTrue(plugin.pause_source())  # Worker _sync_pause cannot undo the interruption.
                    plugin.set_paused(bool(plugin.pause_source()))
                playback.player.on_guard_poll = poll
                playback.player.handle_guard_hit = handle
                _run_room_plugin(playback, plugin, Mock(), label=PLUGIN_LABELS['adventure_rooms'], activity='test')
                self.assertIs(plugin.paused, was_paused)
                self.assertIsNone(current_background_guard())

    def test_room_startup_recheck_cancels_reserved_plugin_without_handling(self):
        playback = PlaybackService()
        plugin = self._room_plugin(playback.player)
        cancelled = Mock()
        calls = []

        def poll():
            calls.append('poll')
            plugin.private_startup_pending = True
            return {'guard_key': 'scheduled', '_plugin_complete': cancelled}

        playback.player.on_guard_poll = poll
        playback.player.handle_guard_hit = Mock()
        _run_room_plugin(playback, plugin, Mock(), label=PLUGIN_LABELS['adventure_rooms'], activity='test')
        playback.player.handle_guard_hit.assert_not_called()
        cancelled.assert_called_once_with(False)
        self.assertEqual(calls, ['poll'])

    def test_room_startup_pending_does_not_claim_any_global(self):
        playback = PlaybackService()
        plugin = self._room_plugin(playback.player)
        plugin.private_startup_pending = True
        playback.player.on_guard_poll = Mock()
        _run_room_plugin(playback, plugin, Mock(), label=PLUGIN_LABELS['adventure_rooms'], activity='test')
        playback.player.on_guard_poll.assert_not_called()

    def test_room_no_focus_failure_keeps_monitor_running_and_completes_hit(self):
        playback = PlaybackService()
        plugin = self._room_plugin(playback.player)
        completed, progress = Mock(), Mock()
        hits = iter([{'guard_key': 'popup', '_on_handled': completed, 'log_subject': 'popup'}])
        playback.player.on_guard_poll = lambda: next(hits, None)
        playback.player.handle_guard_hit = Mock(side_effect=NoFocusError('not foreground'))
        with patch('macroflow.services.workflow.player_no_focus', return_value=True):
            _run_room_plugin(playback, plugin, progress, label=PLUGIN_LABELS['adventure_rooms'], activity='test')
        completed.assert_called_once_with()
        self.assertIn('跳过本次处理', progress.call_args.args[0])

    def test_room_global_flow_requests_complete_hit_and_end_only_plugin_step(self):
        for request in (GuardJumpRequest(NEXT_WORKFLOW_STEP_TARGET_ID), EndCurrentScriptRequest()):
            with self.subTest(request=type(request).__name__):
                playback = PlaybackService()
                plugin = self._room_plugin(playback.player)
                plugin.snapshot = Mock()
                completed = Mock()
                hits = iter([{'guard_key': 'popup', '_on_handled': completed}])
                playback.player.on_guard_poll = lambda: next(hits, None)
                playback.player.handle_guard_hit = Mock(side_effect=request)
                _run_room_plugin(playback, plugin, Mock(), label=PLUGIN_LABELS['adventure_rooms'], activity='test')
                completed.assert_called_once_with()
                plugin.snapshot.assert_not_called()
                plugin.close.assert_called_once_with()
                self.assertFalse(playback.player.stop_event.is_set())

    def _workflow_wait_player(self):
        now, waits = [0.0], []
        player = MacroPlayer()
        player.wait_while_paused = Mock()

        def wait(seconds):
            now[0] += seconds
            waits.append(seconds)
            return False

        player.stop_event.wait = wait
        return player, now, waits

    def test_workflow_wait_keeps_remaining_time_and_bounds_multiple_globals(self):
        player, now, waits = self._workflow_wait_player()
        hits = iter([{'guard_key': key} for key in ('a', 'b', 'a')])
        completed = Mock()
        handled = []

        def poll():
            hit = next(hits, None)
            if hit is not None:
                hit['_on_handled'] = completed
            return hit

        def handle(hit):
            handled.append(hit['guard_key'])
            now[0] += 5.0

        player.on_guard_poll = poll
        player.handle_guard_hit = handle
        with patch('macroflow.services.workflow.time.monotonic', side_effect=lambda: now[0]):
            _wait_active(SimpleNamespace(player=player), 0.5)
        self.assertAlmostEqual(sum(waits), 0.5)
        self.assertEqual(handled, ['a', 'b'])
        self.assertTrue(completed.called)

    def test_workflow_wait_stop_during_recognition_prevents_handler(self):
        player, now, _waits = self._workflow_wait_player()

        def poll():
            player.stop_event.set()
            return {'guard_key': 'popup'}

        player.on_guard_poll = poll
        player.handle_guard_hit = Mock()
        with patch('macroflow.services.workflow.time.monotonic', side_effect=lambda: now[0]):
            with self.assertRaises(PlaybackStopped):
                _wait_active(SimpleNamespace(player=player), 0.5)
        player.handle_guard_hit.assert_not_called()

    def test_workflow_wait_uses_wall_clock_for_recognition_overhead(self):
        player, now, waits = self._workflow_wait_player()

        def poll():
            now[0] += 0.05
            return None

        player.on_guard_poll = poll
        with patch('macroflow.services.workflow.time.monotonic', side_effect=lambda: now[0]):
            _wait_active(SimpleNamespace(player=player), 0.5)
        self.assertAlmostEqual(sum(waits), 0.35)
        self.assertAlmostEqual(now[0], 0.55)

    def test_long_click_interval_restores_target_after_global_in_wait(self):
        player = MacroPlayer()
        player._clamp_click_point = lambda x, y, hwnd: (x, y)
        player._skip_duplicate_click = Mock(return_value=False)
        player._prepare_foreground_input = Mock()
        player._record_click = Mock()
        player._park_mouse_after_click = Mock()
        player._track_page = Mock()
        player._between_actions = Mock()
        position = [0, 0]
        clicks = []
        fired = []

        def poll():
            if clicks and not fired:
                fired.append(True)
                return {'guard_key': 'popup'}
            return None

        def move(x, y):
            position[:] = [x, y]

        def button(_button, down):
            if down:
                clicks.append(tuple(position))

        player.on_guard_poll = poll
        player.handle_guard_hit = lambda hit: position.__setitem__(slice(None), [900, 900])
        with patch('macroflow.execution.player.modules.send_move_absolute', side_effect=move), \
                patch('macroflow.execution.player.modules.send_button', side_effect=button):
            player._click_module_point(40, 60, 'left', 2, hold_ms=0, interval_ms=200)
        self.assertEqual(clicks, [(40, 60), (40, 60)])

    def test_multi_match_click_resumes_next_unfinished_target(self):
        player = MacroPlayer()
        player._wait = Mock()
        targets = [{'center_x': x, 'center_y': 60} for x in (10, 20, 30)]
        player._bound_match_context = {'match': dict(targets[0], matches=targets), 'recognition': {}}
        events = []
        player._click_module_point = lambda x, y, *args, **kwargs: events.append(x)
        player.on_guard_poll = lambda: {'guard_key': 'popup'} if events == [10] else None
        player.handle_guard_hit = lambda hit: events.append('global')
        player._execute_bound_match_click({'type': 'match_click'}, None)
        self.assertEqual(events, [10, 'global', 20, 30])

    def test_global_waits_for_pressed_input_release(self):
        for attribute, value in (('_held_buttons', 'left'), ('_held_keys', 65)):
            with self.subTest(attribute=attribute):
                player = MacroPlayer(on_guard_poll=Mock(return_value=None))
                getattr(player, attribute).add(value)
                self.assertFalse(player._poll_guards())
                player.on_guard_poll.assert_not_called()

    def test_workflow_resumes_exact_action_and_repeat_after_global(self):
        events = []
        playback = PlaybackService()
        playback.player.guard_settle_ms = 0
        playback.player.on_action_start = lambda event: events.append(event['action'].get('text'))
        guard_service = Mock()
        guard_service.poll.side_effect = lambda: {
            'guard_key': 'popup', 'actions': [{'type': 'comment', 'text': 'global'}],
        } if events == ['A'] else None
        root = Path('.tmp/global-preemption')
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=root) as folder:
            script_path = Path(folder) / 'part.json'
            save_script(MacroScript(name='part', actions=[
                {'type': 'comment', 'text': letter} for letter in 'ABC'
            ]), script_path)
            workflow = Workflow(steps=[
                {'kind': 'script', 'script': str(script_path.resolve()), 'repeats': 2},
                {'kind': 'script', 'action': {'type': 'comment', 'text': 'D'}, 'repeats': 1},
            ])
            with patch('macroflow.services.workflow.GuardService', return_value=guard_service), \
                    patch('macroflow.services.workflow.close_targets', return_value=[]), \
                    patch('macroflow.execution.player.apps.close_targets', return_value=[]):
                result = run_workflow(playback, workflow, activate_target=False)
        self.assertTrue(result['ok'])
        guard_service.register_workflow.assert_called_once_with(workflow)
        self.assertEqual(events, ['A', 'global', 'B', 'C', 'A', 'B', 'C', 'D'])

    def test_long_wait_preserves_remaining_time_after_global(self):
        clock = [0.0]
        waits = []
        player = MacroPlayer()
        handled = []

        def wait(seconds):
            waits.append(seconds)
            clock[0] += seconds
            return False

        def handle(hit):
            handled.append('global')
            clock[0] += 5.0

        player._wait_for_stop = wait
        player.handle_guard_hit = handle
        player.on_guard_poll = lambda: {'guard_key': 'popup'} if not handled else None
        with patch('macroflow.execution.player.core.time.perf_counter', side_effect=lambda: clock[0]):
            player._wait(500)
        self.assertEqual(handled, ['global'])
        self.assertAlmostEqual(sum(waits), 0.5)

    def test_handler_failure_still_completes_live_guard_interval(self):
        completed = Mock()
        hits = iter([{'guard_key': 'popup', '_on_handled': completed}])
        player = MacroPlayer(on_guard_poll=lambda: next(hits, None))
        player.handle_guard_hit = Mock(side_effect=RuntimeError('handler failed'))
        with self.assertRaisesRegex(RuntimeError, 'handler failed'):
            player._poll_guards()
        completed.assert_called_once_with()

    def test_completion_does_not_rearm_deleted_or_replaced_guard(self):
        service = GuardService(clock=lambda: 10.0)
        guard = service.register_module('popup', {'name': 'old', 'recognize': 'process'})
        # Use an actual handler payload so this observation produces a hit.
        guard.obj['on_success_actions'] = [{'type': 'comment'}]
        hit = service._build_hit(guard, None, kind='success')
        service.clear()
        replacement = service.register_module('popup', {'name': 'new', 'recognize': 'process'})
        due = replacement.next_due
        hit['_on_handled']()
        self.assertEqual(replacement.next_due, due)

    def test_multiple_persistent_globals_do_not_starve_interrupted_task(self):
        player = MacroPlayer()
        hits = iter([{'guard_key': key} for key in ('a', 'b', 'a', 'b')])
        player.on_guard_poll = lambda: next(hits, None)
        handled = []
        player.handle_guard_hit = lambda hit: handled.append(hit['guard_key'])
        self.assertTrue(player._poll_guards())
        self.assertEqual(handled, ['a', 'b'])

    def test_handler_rearms_existing_interval_after_completion(self):
        clock = [10.0]
        service = GuardService(clock=lambda: clock[0])
        guard = service.register_module('popup', {
            'name': 'popup', 'recognize': 'process', 'process_name': 'game.exe',
            'interval_ms': 1000, 'on_success_actions': [{'type': 'comment'}],
        }, interval_ms=1000, cooldown_ms=0)
        player = MacroPlayer()
        player.on_guard_poll = lambda: service._build_hit(guard, None, kind='success') if guard.next_due <= clock[0] else None
        handled = []

        def handle(hit):
            handled.append(hit['guard_key'])
            if len(handled) > 1:
                self.fail('persistent global re-entered before the interrupted task resumed')
            clock[0] += 5.0  # Handler outlasts the configured detection interval.

        player.handle_guard_hit = handle
        self.assertTrue(player._poll_guards())
        self.assertEqual(handled, ['popup'])
        self.assertGreater(guard.next_due, clock[0])

    def test_stop_during_recognition_does_not_start_global_handler(self):
        player = MacroPlayer()
        completed, cancelled = Mock(), Mock()
        hits = [{'actions': [{'type': 'comment'}], '_on_handled': completed,
                 '_plugin_complete': cancelled}, None]

        def poll():
            player.stop_event.set()
            return hits.pop(0)

        player.on_guard_poll = poll
        player.handle_guard_hit = Mock()
        with self.assertRaises(PlaybackStopped):
            player._poll_guards()
        player.handle_guard_hit.assert_not_called()
        completed.assert_called_once_with()
        cancelled.assert_called_once_with(False)

    def test_stopped_player_does_not_even_start_recognition(self):
        player = MacroPlayer(on_guard_poll=Mock(return_value=None))
        player.stop_event.set()
        with self.assertRaises(PlaybackStopped):
            player._poll_guards()
        player.on_guard_poll.assert_not_called()

    def test_repeat_click_preempts_only_after_release_and_resumes_remaining_clicks(self):
        player = MacroPlayer()
        player._wait = Mock()
        player._prepare_foreground_input = Mock()
        player._clamp_click_point = lambda x, y, hwnd: (x, y)
        player._park_mouse_after_click = Mock()
        events = []
        player.on_guard_poll = lambda: {'actions': [{'type': 'comment'}]} if events.count('down') == 1 and 'global' not in events else None

        def handle(hit):
            self.assertFalse(player._held_buttons)
            events.append('global')

        player.handle_guard_hit = handle
        with patch('macroflow.execution.player.modules.send_move_absolute', side_effect=lambda *args: events.append('move')), \
                patch('macroflow.execution.player.modules.send_button', side_effect=lambda button, down: events.append('down' if down else 'up')):
            player._click_module_point(40, 60, 'left', 3, interval_ms=50)
        self.assertEqual(events, ['move', 'down', 'up', 'global', 'move', 'down', 'up', 'move', 'down', 'up'])

    def test_key_sequence_handles_global_between_completed_keys_without_replay(self):
        player = MacroPlayer()
        player._wait = Mock()
        player._prepare_foreground_input = Mock()
        player._validate_execution_display = Mock()
        player._ensure_foreground_for_input = Mock()
        events = []
        player.on_guard_poll = lambda: {'actions': [{'type': 'comment'}]} if events == ['A'] else None
        player.handle_guard_hit = lambda hit: events.append('global')

        def key(vk, down):
            if not down:
                events.append(chr(vk))

        with patch('macroflow.execution.player.core.send_key', side_effect=key):
            player._execute_action({'type': 'key_sequence', 'keys': 'ABC'}, None)
        self.assertEqual(events, ['A', 'global', 'B', 'C'])


if __name__ == '__main__':
    unittest.main()
