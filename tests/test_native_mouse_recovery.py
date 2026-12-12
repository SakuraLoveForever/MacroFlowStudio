"""Native recovery uses shared CLI/Qt workflow semantics, with host boundaries fake."""
from unittest import TestCase
from unittest.mock import Mock, patch
from macroflow.core.models import Workflow
from macroflow.execution import zeustool_native_runner as native
from macroflow.execution.background_policy import NoFocusError
from macroflow.execution.player.control import PlaybackStopped
from macroflow.services import workflow as engine
from macroflow.services.playback import PlaybackService


class NativeWorkflowRecoveryTests(TestCase):
    def setUp(self):
        self.playback = PlaybackService(on_event=Mock())
        self.playback.player._workflow_context = True
        self.plan = Workflow(steps=[{'kind': 'script', 'repeats': 1, 'original_repeats': 1}])
        # These are the host-facing boundaries. The restart loop and native
        # fault handoff run unchanged, on the current test thread.
        self.enterContext(patch.object(engine, '_prepare_workflow_replay'))
        self.enterContext(patch.object(engine, '_wait_before_replay'))
        self.enterContext(patch.object(engine, '_ForegroundMinimizer'))
        self.enterContext(patch('macroflow.execution.game_network_watch.GameNetworkWatch'))
        self.enterContext(patch.object(native, 'load_native_program', return_value=({'map_ids': (47,)}, Mock())))

    def run_workflow(self, **options):
        return engine.run_workflow(self.playback, self.plan, include_global_modules=False,
                                   include_script_globals=False, **options)

    def test_cli_handoff_restarts_shared_workflow_and_then_finishes_once(self):
        first, second = Mock(), Mock()
        first.run.side_effect = NoFocusError('native channel unavailable')
        second.run.return_value = {'settled': True, 'victory': True}
        def script(*args):
            native.run_native_autoroute('unused', self.playback.player)
            return True
        with (patch.object(native, 'NativeAutorouteRuntime', side_effect=[first, second]),
              patch.object(engine, '_run_script_step', side_effect=script) as runs):
            self.assertTrue(self.run_workflow()['ok'])
        self.assertEqual(runs.call_count, 2)
        engine._prepare_workflow_replay.assert_called_once()

    def test_qt_external_handler_unwinds_then_reentry_cleans_before_row_one(self):
        first = Mock()
        first.run.side_effect = [RuntimeError('native initialization failed'), PlaybackStopped()]
        requested = []
        def external(action):
            requested.append(action)
            self.playback.player.stop_event.set()
            return True
        self.playback.player.on_restart_workflow_request = external
        with (patch.object(native, 'NativeAutorouteRuntime', return_value=first),
              patch.object(engine, '_run_script_step', side_effect=lambda *args:
                  native.run_native_autoroute('unused', self.playback.player)),
              self.assertRaises(PlaybackStopped)):
            self.run_workflow()
        self.assertEqual(len(requested), 1)
        engine._prepare_workflow_replay.assert_not_called()
        # UI owns cancellation and starts a fresh playback host; the native
        # code never clears the old host's stop event.
        self.assertTrue(self.playback.player.stop_event.is_set())
        self.playback = PlaybackService(on_event=Mock())
        with patch.object(engine, '_run_script_step', return_value=True):
            self.assertTrue(self.run_workflow(restart_reason=requested[0]['trigger_reason'])['ok'])
        engine._prepare_workflow_replay.assert_called_once()

    def test_user_stop_during_native_fault_never_requests_restart(self):
        runtime = Mock()
        def fail(*args, **kwargs):
            self.playback.stop()
            raise OSError('binding lost')
        runtime.run.side_effect = fail
        restart = self.playback.player.on_restart_workflow_request = Mock()
        with (patch.object(native, 'NativeAutorouteRuntime', return_value=runtime),
              self.assertRaises(PlaybackStopped)):
            native.run_native_autoroute('unused', self.playback.player)
        restart.assert_not_called()
