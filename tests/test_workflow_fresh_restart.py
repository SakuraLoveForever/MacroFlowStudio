"""Recovery starts a fresh full workflow without constructing a Qt window."""
import unittest
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from macroflow.ui.qt.context import AppContext


class FreshWorkflowRestartTests(unittest.TestCase):
    def setUp(self):
        # Run the actual replay reset without touching the machine's game processes.
        self.enterContext(patch('macroflow.execution.player.apps.close_targets', return_value=[]))
        self.enterContext(patch('macroflow.services.workflow.close_targets', return_value=[]))

    def test_supervisor_recovery_does_not_start_a_different_open_document(self):
        context = SimpleNamespace(
            _workflow_run_options={'test_mode': False},
            workflow_session=SimpleNamespace(workflow=Workflow(name='另一份工作流')),
            start_workflow=Mock(), statusChanged=Mock(),
        )
        self.assertFalse(AppContext._recovery_restart(context, Workflow(name='发生故障的工作流')))
        context.start_workflow.assert_not_called()

    def test_f12_during_recovery_publication_cannot_start_replacement_worker(self):
        playback = PlaybackService()
        ran = threading.Event()
        context = SimpleNamespace(
            _workflow_run_options={'test_mode': False}, _append_log=Mock(),
            _workflow_restart_generation=0, playback=playback,
            workflow_session=SimpleNamespace(workflow=Workflow(steps=[
                {'kind': 'module', 'repeats': 0, 'original_repeats': 1}])),
            workflowChanged=Mock())
        context.workflowChanged.emit.side_effect = playback.stop
        context.start_workflow = lambda **options: playback.start_workflow(
            context.workflow_session.workflow, **options)
        with patch('macroflow.services.workflow.run_workflow', side_effect=lambda *_a, **_kw: ran.set()):
            self.assertFalse(AppContext._recovery_restart(context))
            self.assertFalse(ran.is_set())
            self.assertTrue(playback.player.stop_event.is_set())

    def test_f12_after_workflow_was_armed_invalidates_late_recovery_callback(self):
        playback = PlaybackService()
        context = SimpleNamespace(
            _workflow_run_options={'test_mode': False}, _append_log=Mock(),
            _workflow_restart_generation=0, playback=playback,
            workflow_session=SimpleNamespace(workflow=Workflow()),
            workflowChanged=Mock(), start_workflow=Mock())
        playback.stop()
        self.assertFalse(AppContext._recovery_restart(context))
        context.start_workflow.assert_not_called()
        self.assertTrue(playback.player.stop_event.is_set())

    def test_reentrant_f12_at_started_event_does_not_launch_recovery_worker(self):
        playback = PlaybackService()
        playback.on_event = lambda event: playback.stop() if event['kind'] == 'started' else None
        workflow = Workflow(steps=[{'kind': 'module'}])
        with patch('macroflow.services.workflow.run_workflow') as run:
            self.assertFalse(playback.start_workflow(workflow, restart_generation=0))
            run.assert_not_called()
            self.assertFalse(playback.running)
            self.assertTrue(playback.player.stop_event.is_set())

    def test_manual_start_after_stop_remains_allowed(self):
        playback = PlaybackService()
        playback.stop()
        ran = threading.Event()
        self.assertTrue(playback.start_background_job(ran.set, label='manual'))
        self.assertTrue(playback.wait(1))
        self.assertTrue(ran.is_set())

    def test_recovery_discards_segment_and_consumed_counts_and_runtime(self):
        playback = PlaybackService()
        callback = Mock()
        playback.on_workflow_restart = callback
        old_player = playback.player
        background_query = Mock()
        old_player.on_background_query = background_query
        old_player.park_cursor_after_click = False
        old_player._battle_reader_cache = Mock()
        reader = old_player._battle_reader_cache
        old_player._workflow_repeat_number = 99
        old_player._runtime_target_hwnd = 999
        old_player._capture_failure_since = 1
        old_player._key_sequence_clock = (1, 2, 3)
        old_player._total_pause_seconds = 500
        played = []
        guards = []
        workflow = Workflow(steps=[
            {'kind': 'module', 'label': label, 'repeats': 0 if label != 'H' else 1,
             'original_repeats': 1} for label in 'ABCDEFGH'
        ])

        def make_guards(**kwargs):
            from macroflow.services.guards import Guard, GuardService
            guard = GuardService(**kwargs)
            guard.guards.append(Guard('sentinel', {}))
            guards.append(guard)
            return guard

        def play(service, step, _hwnd, _interval, repeats, on_repeat_complete):
            played.append(step['label'])
            if len(played) == 1:
                guards[0]._last_hit_at = 777
                guards[0].guards[0].cooldown_until = 999999
                guards[0].guards[0].timeout_triggered = True
                guards[0].guards[0].rechecked = True
                service._request_restart({'restart_workflow_target_row': 1,
                                          'restart_workflow_restore_repeats': True})
            elif len(played) == 2:
                self.assertIs(service.player, old_player)
                self.assertIs(service.player._timeline._wait.__self__, old_player)
                self.assertEqual(service.player._workflow_repeat_number, 0)
                self.assertIsNone(service.player._runtime_target_hwnd)
                self.assertIsNone(service.player._capture_failure_since)
                self.assertIsNone(service.player._key_sequence_clock)
                self.assertEqual(service.player._total_pause_seconds, 0)
                self.assertIs(service.player.on_background_query, background_query)
                self.assertFalse(service.player.park_cursor_after_click)
                self.assertEqual(len(guards), 2)
                self.assertNotEqual(guards[1]._last_hit_at, 777)
                self.assertEqual(guards[1].guards[0].cooldown_until, 0)
                self.assertFalse(guards[1].guards[0].timeout_triggered)
                self.assertFalse(guards[1].guards[0].rechecked)
                callback.assert_called_once()
                reader.close.assert_called_once()
            if len(played) > 1 and on_repeat_complete is not None:
                on_repeat_complete(repeats, repeats)
            return True

        with patch('macroflow.services.workflow.GuardService', side_effect=make_guards), \
                patch('macroflow.services.workflow._run_module_step', side_effect=play):
            self.assertTrue(run_workflow(playback, workflow, start_index=7,
                                        segment=(7, 7), segment_repeats=3)['ok'])
        self.assertEqual(played, list('HABCDEFGH'))
        self.assertEqual([step['repeats'] for step in workflow.steps], [0] * 8)

    def test_supervisor_recovery_clears_old_scope_and_expands_to_full_workflow(self):
        context = SimpleNamespace(
            _workflow_restart_generation=0,
            _workflow_run_options={'start_index': 7, 'segment': (7, 7),
                                   'segment_repeats': 4, 'test_mode': False},
            _append_log=Mock(), start_workflow=Mock(return_value=True),
            _reset_workflow_local_effects=Mock(), playback=PlaybackService(),
            workflow_session=SimpleNamespace(workflow=Workflow(steps=[
                {'kind': 'module', 'repeats': 0, 'original_repeats': 2},
                {'kind': 'global_module'}])),
            workflowChanged=Mock(),
        )
        context.playback.on_workflow_restart = context._reset_workflow_local_effects
        self.assertTrue(AppContext._recovery_restart(context))
        options = context.start_workflow.call_args.kwargs
        self.assertEqual(options['start_index'], 0)
        self.assertIsNone(options['segment'])
        self.assertEqual(options['segment_repeats'], 1)
        self.assertEqual(context.workflow_session.workflow.steps[0]['repeats'], 2)
        context._reset_workflow_local_effects.assert_called_once()

    def test_runtime_reset_keeps_a_concurrent_user_stop(self):
        playback = PlaybackService()
        stop_event = playback.player.stop_event
        playback.on_workflow_restart = stop_event.set
        playback.reset_workflow_runtime()
        self.assertIs(playback.player.stop_event, stop_event)
        self.assertTrue(stop_event.is_set())

    def test_runtime_reset_keeps_ongoing_pause_with_fresh_counters(self):
        playback = PlaybackService()
        player = playback.player
        player._total_pause_seconds = 500
        player.pause()
        resume_event = player._resume_event
        pause_started_at = player._pause_started_at

        playback.reset_workflow_runtime()

        self.assertTrue(player.paused)
        self.assertIs(player._resume_event, resume_event)
        self.assertEqual(player._pause_started_at, pause_started_at)
        self.assertEqual(player._total_pause_seconds, 0)
        player.resume()
        self.assertFalse(player.paused)
        self.assertIsNone(player._pause_started_at)

    def test_qt_action_keeps_recovery_intent_until_worker_has_finished(self):
        from tests.test_qt_restart_action import make_context
        context = make_context()
        context._workflow_run_options.update(start_index=7, segment=(7, 7), segment_repeats=3)
        context._recovery_restart = Mock(return_value=True)
        context._restart_workflow_from_action({'restart_workflow_restore_repeats': True,
                                               'trigger_reason': '冒险频道连接已断开'})
        context.playback.running = True
        with patch('macroflow.ui.qt.context.QTimer.singleShot'):
            context._resume_workflow_restart()
        context._recovery_restart.assert_not_called()
        context.playback.running = False
        context._resume_workflow_restart()
        context._recovery_restart.assert_called_once_with(reason='冒险频道连接已断开')
        context.start_workflow.assert_not_called()

    def test_qt_boundary_resets_local_effects_guards_and_timers(self):
        order = []
        workflow = Workflow()
        context = SimpleNamespace(
            _reset_workflow_local_effects=lambda: order.append('stop old effects'),
            guard_service=Mock(), interval_plugins=Mock(),
            playback=SimpleNamespace(running=True, workflow_id=id(workflow)),
            _workflow_run_options={'start_index': 7, 'segment': (7, 7), 'segment_repeats': 3},
            recovery=Mock(), workflow_session=SimpleNamespace(workflow=workflow))
        context.guard_service.clear.side_effect = lambda: order.append('clear guards')
        context.interval_plugins.disarm_all.side_effect = lambda: order.append('disarm timers')
        context.interval_plugins.arm_all.side_effect = lambda: order.append('arm timers')
        AppContext._reset_workflow_runtime(context)
        self.assertEqual(order, ['stop old effects', 'clear guards', 'disarm timers', 'arm timers'])
        self.assertFalse(context.guard_service.paused)
        self.assertEqual(context._workflow_run_options,
                         {'start_index': 0, 'segment': None, 'segment_repeats': 1})
        context.recovery.arm.assert_called_once_with(context.workflow_session.workflow,
                                                    run_options=context._workflow_run_options)

    def test_old_worker_cannot_arm_recovery_for_a_new_document(self):
        old, new = Workflow(), Workflow()
        context = SimpleNamespace(
            _reset_workflow_local_effects=Mock(), recovery=Mock(),
            playback=SimpleNamespace(running=True, workflow_id=id(old)),
            workflow_session=SimpleNamespace(workflow=new))

        AppContext._reset_workflow_runtime(context)

        context._reset_workflow_local_effects.assert_not_called()
        context.recovery.arm.assert_not_called()

    def test_adventure_close_is_requested_before_first_row_restarts(self):
        self._check_adventure_shutdown(worker_alive=False)

    def test_live_adventure_thread_allows_replay_but_blocks_manual_reentry(self):
        self._check_adventure_shutdown(worker_alive=True)

    def _check_adventure_shutdown(self, *, worker_alive):
        playback = PlaybackService()
        order = []
        plugin = Mock()
        plugin.thread.is_alive.return_value = worker_alive
        plugin.snapshot.return_value = {'running': False, 'status': '已停止'}
        plugin.close.side_effect = lambda **_options: order.append('close adventure')
        workflow = Workflow(steps=[
            {'kind': 'module', 'repeats': 0, 'original_repeats': 1},
            {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1}])

        def first_row(*_args):
            order.append('first row')
            playback.player.stop_event.set()
            return True

        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}), \
                patch('macroflow.services.workflow._run_module_step', side_effect=first_row):
            run_workflow(playback, workflow, start_index=1, include_global_modules=False)
            plugin.close.assert_called_once_with(wait=False)
            self.assertEqual(order, ['close adventure', 'first row'])
            if worker_alive:
                self.assertIs(playback._adventure_plugin, plugin)

                playback.player.stop_event.clear()
                with self.assertRaisesRegex(RuntimeError, '冒险后台线程尚未退出'):
                    run_workflow(playback, workflow, include_global_modules=False)
                self.assertEqual(order, ['close adventure', 'first row'])

                plugin.thread.is_alive.return_value = False
                run_workflow(playback, workflow, include_global_modules=False)
                self.assertEqual(order, ['close adventure', 'first row', 'first row'])
            self.assertIsNone(playback._adventure_plugin)


if __name__ == '__main__':
    unittest.main()
