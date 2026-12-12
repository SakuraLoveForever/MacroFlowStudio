"""Workflow control regressions using only background service objects."""
import unittest
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from macroflow.core.models import NEXT_WORKFLOW_STEP_TARGET_ID, Workflow
from macroflow.core.storage import load_workflow
from macroflow.core.workflow_plugins import process_absence_guard_config
from macroflow.services.guards import Guard, GuardService, inline_guard_object
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from macroflow.execution.player import PlaybackStopped


class WorkflowRuntimeRegressions(unittest.TestCase):
    def setUp(self):
        # Keep workflow replay/reset real; only the OS process inventory is synthetic.
        self.enterContext(patch('macroflow.execution.player.apps.close_targets', return_value=[]))
        self.enterContext(patch('macroflow.services.workflow.close_targets', return_value=[]))

    def test_explicit_start_executes_unavailable_script_module_and_plugin_once(self):
        for kind, enabled, remaining, position in (
            ('script', False, 3, 'first'),
            ('module', True, 0, 'middle'),
            ('plugin', False, 0, 'last'),
        ):
            with self.subTest(kind=kind, position=position):
                playback = PlaybackService()
                playback.player.execution_display = None
                chosen = {'kind': kind, 'label': 'selected', 'enabled': enabled, 'repeats': remaining,
                          'original_repeats': 3}
                before = [] if position == 'first' else [{'kind': 'module', 'label': 'before', 'repeats': 1}]
                later = [] if position == 'last' else [
                    {'kind': 'module', 'label': 'disabled', 'enabled': False, 'repeats': 4},
                    {'kind': 'module', 'label': 'exhausted', 'repeats': 0},
                    {'kind': 'module', 'label': 'later', 'repeats': 2},
                ]
                workflow = Workflow(steps=[*before, chosen, *later])
                events, visits, results = [], [], []
                playback.on_event = events.append

                def counted_step(kind_, step, repeats, on_repeat_complete):
                    visits.append((kind_, step['label'], repeats))
                    if on_repeat_complete is not None:
                        for completed in range(1, repeats + 1):
                            on_repeat_complete(completed, repeats)
                    return True

                def script(_playback, step, _hwnd, _activation, _interval, repeats,
                           _guards, _row, _script_globals, on_repeat_complete):
                    return counted_step('script', step, repeats, on_repeat_complete)

                def module(_playback, step, _hwnd, _interval, repeats, on_repeat_complete):
                    return counted_step('module', step, repeats, on_repeat_complete)

                def plugin(_playback, step, *_args):
                    return counted_step('plugin', step, 1, None)

                def run_job(_label, job, **_kwargs):
                    results.append(job())
                    return True

                with (TemporaryDirectory() as folder,
                      patch.object(playback, '_start', side_effect=run_job),
                      patch('macroflow.services.workflow._run_script_step', side_effect=script),
                      patch('macroflow.services.workflow._run_module_step', side_effect=module),
                      patch('macroflow.services.workflow._run_plugin_step', side_effect=plugin)):
                    path = Path(folder) / 'workflow.json'
                    self.assertTrue(playback.start_workflow(workflow, path=path, start_index=len(before),
                                                            run_start_row=True, include_global_modules=False))
                    self.assertTrue(results[0]['ok'])
                    self.assertEqual(visits, [(kind, 'selected', 1)] + ([('module', 'later', 2)] if later else []))
                    self.assertEqual(chosen['enabled'], enabled)
                    self.assertEqual(chosen['repeats'], remaining)
                    self.assertEqual(chosen['original_repeats'], 3)
                    self.assertEqual([event['index'] for event in events if event['kind'] == 'step_changed'],
                                     [len(workflow.steps) - 1] * 2 if later else [])
                    if later:
                        saved = load_workflow(path)
                        self.assertEqual(saved.steps[len(before)]['repeats'], remaining)
                        self.assertEqual(saved.steps[len(before)]['enabled'], enabled)
                    else:
                        self.assertFalse(path.exists())

    def test_explicit_start_obeys_normal_counts_when_available(self):
        playback = PlaybackService()
        workflow = Workflow(steps=[{
            'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2, 'repeat_interval_ms': 0,
        }])
        self.assertTrue(run_workflow(playback, workflow, run_start_row=True, include_global_modules=False)['ok'])
        self.assertEqual(workflow.steps[0]['repeats'], 0)

    def test_automatic_restart_does_not_force_the_original_selection_again(self):
        playback = PlaybackService()
        visits = []

        def run_step(service, step, *_args):
            visits.append(step['label'])
            if visits == ['selected', 'later']:
                service._restart_impl({'type': 'restart_workflow', 'restart_workflow_target_row': 1})
            return True

        workflow = Workflow(steps=[
            {'kind': 'module', 'label': 'selected', 'enabled': False, 'repeats': 3},
            {'kind': 'module', 'label': 'later', 'repeats': 1},
        ])
        with patch('macroflow.services.workflow._run_module_step', side_effect=run_step):
            result = run_workflow(playback, workflow, run_start_row=True, include_global_modules=False)
        self.assertTrue(result['ok'])
        self.assertEqual(visits, ['selected', 'later', 'later'])

    def test_failure_before_selected_row_clears_override_on_replay(self):
        playback = PlaybackService()
        workflow = Workflow(steps=[
            {'kind': 'module', 'label': 'before', 'repeats': 1},
            {'kind': 'module', 'label': 'selected', 'enabled': False, 'repeats': 3},
        ])
        with (patch('macroflow.services.workflow._ForegroundMinimizer.start',
                    side_effect=[RuntimeError('前置窗口初始化失败'), None]) as prepare,
              patch('macroflow.services.workflow._wait_before_replay'),
              patch('macroflow.services.workflow._run_module_step', return_value=True) as play):
            result = run_workflow(playback, workflow, start_index=1, run_start_row=True,
                                  include_global_modules=False)
        self.assertTrue(result['ok'])
        self.assertEqual(prepare.call_count, 2)
        self.assertEqual([call.args[1]['label'] for call in play.call_args_list], ['before'])

    def test_counted_row_saves_each_completed_repeat_and_does_not_run_again(self):
        playback = PlaybackService()
        playback.player.execution_display = None
        workflow = Workflow(steps=[{
            'kind': 'script', 'action': {'type': 'delay', 'ms': 0},
            'repeats': 3, 'original_repeats': 3, 'repeat_interval_ms': 0,
        }])
        events = []
        playback.on_event = events.append
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'workflow.json'
            self.assertTrue(run_workflow(playback, workflow, workflow_path=path,
                                         include_global_modules=False)['ok'])
            remaining = [event['step']['repeats'] for event in events if event['kind'] == 'step_changed']
            self.assertEqual(remaining, [2, 1, 0])
            restored = load_workflow(path)
            self.assertEqual(restored.steps[0]['repeats'], 0)
            self.assertEqual(restored.steps[0]['original_repeats'], 3)
            self.assertFalse(run_workflow(playback, restored, include_global_modules=False)['ok'])

    def test_stop_between_repeats_preserves_only_the_unfinished_attempts(self):
        playback = PlaybackService()
        playback.player.execution_display = None
        workflow = Workflow(steps=[{
            'kind': 'script', 'action': {'type': 'delay', 'ms': 0},
            'repeats': 3, 'original_repeats': 3, 'repeat_interval_ms': 100,
        }])

        wait = playback.player._wait

        def stop_during_interval(milliseconds):
            if milliseconds == 100:
                playback.player.stop()
                raise PlaybackStopped()
            return wait(milliseconds)

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'workflow.json'
            with patch.object(playback.player, '_wait', side_effect=stop_during_interval):
                result = run_workflow(playback, workflow, workflow_path=path,
                                      include_global_modules=False)
            self.assertFalse(result['ok'])
            self.assertEqual(workflow.steps[0]['repeats'], 2)
            self.assertEqual(load_workflow(path).steps[0]['repeats'], 2)

    def test_only_a_completed_background_plugin_consumes_its_repeat(self):
        playback = PlaybackService()
        workflow = Workflow(steps=[{
            'kind': 'plugin', 'plugin': 'lobby_chat_collapse',
            'repeats': 1, 'original_repeats': 1,
        }])
        with patch('macroflow.services.workflow.run_background_game_action', side_effect=[False, True]):
            self.assertFalse(run_workflow(playback, workflow, include_global_modules=False)['ok'])
            self.assertEqual(workflow.steps[0]['repeats'], 1)
            self.assertTrue(run_workflow(playback, workflow, include_global_modules=False)['ok'])
        self.assertEqual(workflow.steps[0]['repeats'], 0)

    def test_process_absence_recovery_replays_consumed_rows(self):
        playback = PlaybackService()
        played = []
        restarted = False
        action = process_absence_guard_config({'process_name': 'game.exe'})['on_timeout_actions'][0]

        def play(service, step, *_args):
            nonlocal restarted
            played.append(step['label'])
            if step['label'] == 'B' and not restarted:
                restarted = True
                service._restart_impl(action)
            return True

        workflow = Workflow(steps=[
            {'kind': 'module', 'label': label, 'repeats': 1} for label in 'ABC'
        ])
        with patch('macroflow.services.workflow._run_module_step', side_effect=play):
            result = run_workflow(playback, workflow, include_global_modules=False)
        self.assertTrue(result['ok'])
        self.assertEqual(played, ['A', 'B', 'A', 'B', 'C'])

    def test_process_absence_restarts_again_after_worker_replacement(self):
        playback = PlaybackService()
        playback.player.execution_display = None
        workflow = Workflow(steps=[
            {'kind': 'global_module', 'config': {
                'plugin': 'process_absence_restart', 'process_name': 'game.exe', 'duration_ms': 1000}},
            {'kind': 'module', 'before_ms': 1000, 'repeats': 1},
        ])
        requests = []

        def restart(action):
            requests.append(action)
            playback.player.stop_event.set()
            return True

        playback.set_restart_handler(restart)
        clock = count(1)
        with patch('macroflow.services.workflow.GuardService',
                   side_effect=lambda **kwargs: GuardService(clock=lambda: next(clock), **kwargs)), \
                patch('macroflow.services.guards.running_process_names', return_value=[]), \
                patch('macroflow.services.workflow._run_module_step') as play:
            for expected_requests in (1, 2):
                self.assertTrue(playback.start_workflow(workflow))
                playback._thread.join(3)
                self.assertFalse(playback.running)
                self.assertEqual(len(requests), expected_requests)
                self.assertFalse(playback.last_error)
            play.assert_not_called()

    def test_global_restart_during_adventure_runs_the_requested_workflow_row(self):
        playback = PlaybackService()
        guards = Mock()
        guards.poll.return_value = {
            'actions': [{'type': 'restart_workflow', 'restart_workflow_target_row': 2}],
        }
        workflow = Workflow(steps=[
            {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1},
            {'kind': 'module', 'repeats': 1},
        ])
        config = {'chapters': [1], 'stall_seconds': 20, 'server_id': 1}
        with patch('macroflow.services.workflow.GuardService', return_value=guards), \
                patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin') as plugin, \
                patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value=config), \
                patch('macroflow.services.workflow._run_module_step', return_value=True) as play:
            plugin.return_value.thread = None
            result = run_workflow(playback, workflow)
        self.assertTrue(result['ok'])
        plugin.return_value.close.assert_called_once()
        self.assertIs(play.call_args.args[1], workflow.steps[1])
        self.assertEqual(workflow.steps[0]['repeats'], 1)

    def test_adventure_room_count_updates_progress_without_repeating_the_same_log(self):
        events = []
        playback = PlaybackService(on_event=events.append)
        workflow = Workflow(steps=[{'kind': 'plugin', 'plugin': 'adventure_rooms'}])
        config = {'chapters': [1], 'stall_seconds': 20, 'server_id': 1}
        snapshots = iter([
            {'running': True, 'status': '正在加入房间', 'room_count': 1000},
            {'running': True, 'status': '正在加入房间', 'room_count': 1001},
            {'running': True, 'status': 'Unity 战斗已就绪', 'room_count': 1001},
        ])

        def snapshot():
            state = next(snapshots, None)
            if state is None:
                playback.player.stop_event.set()
            return state

        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin') as plugin, \
                patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value=config):
            plugin.return_value.snapshot.side_effect = snapshot
            run_workflow(playback, workflow, include_global_modules=False)

        joining = [event['kind'] for event in events if '正在加入房间' in event.get('text', '')]
        self.assertEqual(joining, ['progress', 'log', 'progress'])
        self.assertTrue(any(event['kind'] == 'progress' and '1001 个房间 · 正在加入房间' in event.get('text', '')
                            for event in events))
        self.assertTrue(any(event['kind'] == 'log' and 'Unity 战斗已就绪' in event.get('text', '')
                            for event in events))

    def test_global_restart_during_before_wait_runs_the_target_row(self):
        playback = PlaybackService()
        guards = Mock()
        guards.poll.return_value = {
            'actions': [{'type': 'restart_workflow', 'restart_workflow_target_row': 2}],
        }
        workflow = Workflow(steps=[
            {'kind': 'module', 'before_ms': 200, 'repeats': 1},
            {'kind': 'module', 'repeats': 1},
        ])
        with patch('macroflow.services.workflow.GuardService', return_value=guards), \
                patch('macroflow.services.workflow._run_module_step', return_value=True) as play:
            result = run_workflow(playback, workflow)
        self.assertTrue(result['ok'])
        self.assertEqual(play.call_count, 1)
        self.assertIs(play.call_args.args[1], workflow.steps[1])

    def test_deliberate_stop_wins_even_when_a_restart_is_pending(self):
        playback = PlaybackService()
        workflow = Workflow(steps=[{'kind': 'plugin', 'plugin': 'adventure_rooms'}])

        def stop(service, *_args):
            service._restart_impl({'restart_workflow_target_row': 1})
            service.player.stop_event.set()
            raise PlaybackStopped()

        with patch('macroflow.services.workflow._run_plugin_step', side_effect=stop), \
                self.assertRaises(PlaybackStopped):
            run_workflow(playback, workflow, include_global_modules=False)

    def test_recovery_stop_at_row_start_is_not_cleared_or_counted_as_completion(self):
        playback = PlaybackService()
        playback.player.execution_display = None
        workflow = Workflow(steps=[
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2},
        ])
        actions = []
        playback.player.on_action_start = actions.append
        play = playback.player.play

        def enter_row(*args, **kwargs):
            playback.player.stop()  # Same stop signal as the recovery supervisor.
            return play(*args, **kwargs)

        with patch.object(playback.player, 'play', side_effect=enter_row):
            result = run_workflow(playback, workflow, include_global_modules=False)

        self.assertFalse(result['ok'])
        self.assertEqual(actions, [])
        self.assertEqual(workflow.steps[0]['repeats'], 2)

    def test_pause_at_row_start_is_honored_in_workflow_test_mode(self):
        playback = PlaybackService()
        playback.player.execution_display = None
        workflow = Workflow(steps=[
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2},
        ])
        order = []
        playback.player.on_action_start = lambda _action: order.append('action')
        play = playback.player.play

        def enter_row(*args, **kwargs):
            playback.pause()
            return play(*args, **kwargs)

        def heartbeat():
            if playback.paused:
                order.append('paused')
                playback.resume()

        playback.player.on_heartbeat = heartbeat
        with patch.object(playback.player, 'play', side_effect=enter_row):
            result = run_workflow(playback, workflow, include_global_modules=False, test_mode=True)

        self.assertTrue(result['ok'])
        self.assertEqual(order, ['paused', 'action'])
        self.assertEqual(workflow.steps[0]['repeats'], 2)

    def test_disabled_success_code_is_not_added_to_guard_hit(self):
        for inline in (False, True):
            with self.subTest(inline=inline):
                obj = {'run_code_after_action': False, 'after_action': 'click_match',
                       'on_success_actions': [{'type': 'restart_workflow'}]}
                if inline:
                    obj = inline_guard_object(obj)
                hit = GuardService()._build_hit(
                    Guard('test', obj), {'center_x': 1, 'center_y': 2}, kind='success')
                self.assertEqual(hit['click'], [1, 2])
                self.assertNotIn('actions', hit)

    def test_next_step_guard_during_before_wait_skips_only_current_row(self):
        playback = PlaybackService()
        guard_service = Mock()
        guard_service.poll.side_effect = [
            {'jump_action_id': NEXT_WORKFLOW_STEP_TARGET_ID}, None,
        ]
        workflow = Workflow(steps=[
            {'kind': 'module', 'before_ms': 200, 'repeats': 2},
            {'kind': 'module', 'repeats': 1},
        ])
        with patch('macroflow.services.workflow.GuardService', return_value=guard_service), \
                patch('macroflow.services.workflow._run_module_step', return_value=True) as play:
            result = run_workflow(playback, workflow)
        self.assertTrue(result['ok'])
        self.assertEqual(play.call_count, 1)
        self.assertIs(play.call_args.args[1], workflow.steps[1])
        self.assertEqual(workflow.steps[0]['repeats'], 2)

    def test_restart_can_return_before_original_start_row(self):
        playback = PlaybackService()
        played = []
        restarted = False

        def play(service, step, *_args):
            nonlocal restarted
            played.append(step['label'])
            if not restarted:
                restarted = True
                service._restart_impl({'restart_workflow_target_row': 1})
            return True

        workflow = Workflow(steps=[
            {'kind': 'module', 'label': label, 'unlimited': True} for label in 'ABC'
        ])
        with patch('macroflow.services.workflow._run_module_step', side_effect=play):
            result = run_workflow(playback, workflow, start_index=1,
                                  include_global_modules=False)
        self.assertTrue(result['ok'])
        self.assertEqual(played, ['B', 'A', 'B', 'C'])

    def test_stopping_first_segment_step_does_not_plan_remaining_rounds(self):
        playback = PlaybackService()
        playback.player.execution_display = None
        workflow = Workflow(steps=[{
            'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2,
        }])
        planned_rounds = []

        def count_rounds(*bounds):
            values = range(*bounds)
            if bounds not in ((9999,), (0, 9999)):
                return values

            def rounds():
                for value in values:
                    planned_rounds.append(value)
                    yield value

            return rounds()

        def stop_on_first_step(event):
            if event['kind'] == 'workflow_step':
                playback.player.stop_event.set()

        playback.on_event = stop_on_first_step
        with patch('macroflow.services.workflow.range', count_rounds, create=True):
            result = run_workflow(playback, workflow, segment=(0, 0), segment_repeats=9999,
                                  include_global_modules=False)

        self.assertFalse(result['ok'])
        self.assertEqual(len(planned_rounds), 1)
        self.assertEqual(workflow.steps[0]['repeats'], 2)

    def test_second_segment_round_restarts_within_scope_without_replaying_finished_round(self):
        for target in (3, 4):
            with self.subTest(target=target):
                events = []
                rows = []

                def record(event):
                    if event['kind'] == 'workflow_step':
                        rows.append(event['row'])
                    elif event['kind'] == 'step_changed':
                        events.append(event)

                playback = PlaybackService(on_event=record)
                playback.player.execution_display = None
                workflow = Workflow(steps=[
                    {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2},
                    {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2},
                    {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2},
                    {'kind': 'global_module'},
                    {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 2},
                ])
                requested = False

                def poll():
                    nonlocal requested
                    if len(rows) == 4 and not requested:
                        requested = True
                        return {'actions': [{'type': 'restart_workflow',
                                             'restart_workflow_target_row': target}]}

                guards = Mock()
                guards.poll.side_effect = poll
                with patch('macroflow.services.workflow.GuardService', return_value=guards):
                    result = run_workflow(playback, workflow, segment=(1, 3), segment_repeats=3)

                self.assertTrue(result['ok'])
                self.assertTrue(requested)
                self.assertEqual(rows, [2, 3, 2, 3, 3, 2, 3])
                self.assertEqual(events, [])
