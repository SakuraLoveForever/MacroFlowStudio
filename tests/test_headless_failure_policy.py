"""Fixture assertions fail promptly; ordinary workflow failures still recover."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.services import workflow
from macroflow.services.playback import PlaybackService
from tests import run_headless


class HeadlessFailurePolicyTests(unittest.TestCase):
    def test_runner_exposes_assertions_from_namespace_hosts(self):
        with self.assertRaisesRegex(AssertionError, 'namespace fixture'):
            workflow._record_recoverable_failure(SimpleNamespace(), AssertionError('namespace fixture'))

    def test_runner_installs_assertion_fail_fast_policy(self):
        self.assertTrue(hasattr(run_headless, 'assertion_aware_recorder'))
        with self.assertRaisesRegex(AssertionError, 'broken fixture'):
            workflow._record_recoverable_failure(PlaybackService(), AssertionError('broken fixture'))

    def test_assertion_is_rethrown_without_recording_or_replacement(self):
        original = Mock()
        error = AssertionError('process boundary')
        record = run_headless.assertion_aware_recorder(original)
        with self.assertRaises(AssertionError) as raised:
            record(object(), error)
        self.assertIs(raised.exception, error)
        original.assert_not_called()

    def test_ordinary_failures_delegate_to_the_original_recorder(self):
        original = Mock(return_value='recorded')
        playback = object()
        record = run_headless.assertion_aware_recorder(original)
        for error in (RuntimeError('runtime'), OSError('I/O')):
            with self.subTest(error=error):
                self.assertEqual(record(playback, error), 'recorded')
                original.assert_called_with(playback, error)

    def test_ordinary_workflow_error_still_retries_and_completes(self):
        playback = PlaybackService()
        plan = Workflow(steps=[{'kind': 'module', 'repeats': 1}])
        with (patch.object(type(playback.player), '_execute_close_app'),
              patch.object(workflow, 'close_targets', return_value=False),
              patch.object(workflow, '_WORKFLOW_REPLAY_INTERVAL', 0),
              patch.object(workflow, '_run_module_step', side_effect=[OSError('temporary'), True]) as step):
            result = workflow.run_workflow(playback, plan, include_global_modules=False)
        self.assertTrue(result['ok'])
        self.assertEqual(step.call_count, 2)
