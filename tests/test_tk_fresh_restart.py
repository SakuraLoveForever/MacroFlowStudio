"""Tk recovery must request an entirely fresh workflow, without any GUI."""
import threading
import unittest
from unittest.mock import Mock

from macroflow.core.models import Workflow
from macroflow.execution.player import MacroPlayer
from macroflow.ui.app.main import MacroFlowApp


class TkFreshRestartTests(unittest.TestCase):
    def app(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.workflow = Workflow(steps=[{'kind': 'script', 'script': str(i),
            'repeats': 1 if i == 7 else 0, 'original_repeats': 2} for i in range(8)])
        app.player = MacroPlayer()
        app.player._release_all = Mock()
        app.player._battle_reset = Mock()
        app.player._workflow_repeat_number = 99
        app.player._runtime_target_hwnd = 456
        app.player._total_pause_seconds = 789
        app.player.on_log = Mock()
        app.current_workflow_step_index = 7
        app.current_workflow_repeat_index = 9
        app.current_workflow_action_index = 30
        app.workflow_stop = threading.Event()
        app.workflow_segment = (7, 7)
        app.workflow_segment_rounds_remaining = 4
        app.workflow_segment_total_rounds = 4
        app._clear_global_guards = Mock()
        app._clear_global_detect_cooldowns = Mock()
        app.rebuild_workflow_tree = Mock()
        app._persist_workflow_draft = Mock()
        app._log = Mock()
        app._append_mini_step = Mock()
        app._ui = Mock()
        app.run_workflow = Mock()
        return app

    def test_full_restart_discards_segment_repeats_and_player_state(self):
        app = self.app()
        player, stop_event, callback = app.player, app.player.stop_event, app.player.on_log
        self.assertTrue(app._on_restart_workflow_request({
            'restart_workflow_target_row': 8, 'restart_workflow_restore_repeats': True}))
        app._launch_workflow_restart()
        self.assertEqual([step['repeats'] for step in app.workflow.steps], [2] * 8)
        self.assertIsNone(app.workflow_segment)
        self.assertEqual(app.current_workflow_action_index, 0)
        self.assertIs(app.player, player)
        self.assertIs(app.player.stop_event, stop_event)
        self.assertIs(app.player.on_log, callback)
        self.assertEqual(app.player._workflow_repeat_number, 0)
        self.assertIsNone(app.player._runtime_target_hwnd)
        self.assertEqual(app.player._total_pause_seconds, 0)
        self.assertIs(app.player._timeline._wait.__self__, app.player)
        app.run_workflow.assert_called_once_with(start_index=0, start_repeat=0,
            resume_action_index=0, preserve_global_cooldowns=False, suppress_start_sound=True)

    def test_f12_during_restart_publication_cancels_the_replacement(self):
        app = self.app()
        app._on_restart_workflow_request({'restart_workflow_restore_repeats': True})
        app._persist_workflow_draft.side_effect = app._cancel_workflow_recovery
        app._launch_workflow_restart()
        app.run_workflow.assert_not_called()

    def test_regular_restart_keeps_the_explicit_row_and_segment(self):
        app = self.app()
        app._on_restart_workflow_request({'restart_workflow_target_row': 8})
        app._launch_workflow_restart()
        self.assertEqual(app.workflow.steps[0]['repeats'], 0)
        app.run_workflow.assert_called_once_with(start_index=7, start_repeat=0,
            resume_action_index=0, preserve_global_cooldowns=True, suppress_start_sound=True,
            segment=(7, 7), segment_repeats=4)

    def watchdog(self, app):
        recovery = Mock(cancelled=threading.Event())
        recovery.cancel.side_effect = recovery.cancelled.set
        app.worker = None
        app._workflow_recovery = recovery
        return recovery

    def test_watchdog_recovery_discards_consumed_counts_and_old_execution(self):
        app = self.app()
        recovery = self.watchdog(app)
        app.workflow_restart_requested = True
        app.workflow_restart_target_row = 8
        app.workflow_restart_restore_repeats = True
        app._restart_recovered_workflow(recovery)
        self.assertEqual([step['repeats'] for step in app.workflow.steps], [2] * 8)
        self.assertIsNone(app.workflow_segment)
        self.assertEqual(app.workflow_segment_rounds_remaining, 0)
        self.assertIsNone(app.current_workflow_step_index)
        self.assertEqual(app.current_workflow_action_index, 0)
        self.assertEqual(app.player._workflow_repeat_number, 0)
        self.assertIsNone(app.player._runtime_target_hwnd)
        self.assertFalse(app.workflow_restart_requested)
        self.assertEqual(app.workflow_restart_target_row, 1)
        self.assertFalse(app.workflow_restart_restore_repeats)
        app._clear_global_guards.assert_called_once()
        app.rebuild_workflow_tree.assert_called_once()
        app._persist_workflow_draft.assert_called_once()
        app.run_workflow.assert_called_once_with(suppress_start_sound=True)
        self.assertTrue(recovery.cancelled.is_set())

    def test_f12_while_publishing_watchdog_reset_prevents_new_run(self):
        app = self.app()
        recovery = self.watchdog(app)
        app._persist_workflow_draft.side_effect = app._cancel_workflow_recovery
        app._restart_recovered_workflow(recovery)
        app.run_workflow.assert_not_called()

    def test_watchdog_does_not_reset_a_still_running_player(self):
        app = self.app()
        recovery = self.watchdog(app)
        app.worker = Mock()
        app.worker.is_alive.return_value = True
        app._restart_recovered_workflow(recovery)
        self.assertEqual(app.player._workflow_repeat_number, 99)
        self.assertEqual(app.workflow.steps[0]['repeats'], 0)
        recovery.cancel.assert_not_called()
        app.run_workflow.assert_not_called()
