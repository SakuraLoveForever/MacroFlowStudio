"""Real batch scheduling with generated readiness changes and fake reward IO."""
import inspect
import textwrap
import unittest
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st

from macroflow.services import rewards as module
from tests import test_rewards, test_unified_rewards


def remote_only():
    service = test_rewards.make_service(ready=True, session=object())
    service.selection = test_unified_rewards.only('month_card')
    service.rewards.session_generation = 1
    service.rewards.month_state = ''
    service.rewards.claim_month_card.return_value = {'done': False, 'reason': ''}
    return service


class RewardReadinessProperties(unittest.TestCase):
    def assert_released(self, service):
        self.assertFalse(service.busy())
        self.assertTrue(service._batch_lock.acquire(blocking=False))
        service._batch_lock.release()

    def check_partial_warehouse(self, wait_ticks, warehouse_fails):
        service = test_unified_rewards.UnifiedBatchTests().service(ready=False)
        service.rewards.session_generation = 1
        service.rewards.month_state = 'empty'
        service.warehouse.inventory.revision = 1
        if warehouse_fails:
            service.warehouse.claim.side_effect = RuntimeError('warehouse fixture')
        else:
            service.warehouse.claim.return_value = 0
        with patch.object(module.time, 'monotonic', return_value=100.):
            for _ in range(wait_ticks):
                service._claim_after_login()
                self.assertTrue(service.looping())
                self.assertEqual(service._idle_cycles, 0)
                self.assertEqual(service.stop_reason, '')
                service.rewards.claim_month_card.assert_not_called()
                self.assert_released(service)
            service.rewards.ready = True
            service.rewards.snapshot.return_value['ready'] = True
            service._claim_after_login()
        service.rewards.claim_month_card.assert_called_once()
        self.assertEqual(service.stop_reason, 'failed' if warehouse_fails else 'completed')
        self.assertFalse(service.looping())
        self.assert_released(service)

    @settings(max_examples=20, derandomize=True, deadline=None)
    @given(wait_ticks=st.integers(1, 6), warehouse_fails=st.booleans())
    def test_partial_warehouse_waits_for_remote_then_checks_it(self, wait_ticks, warehouse_fails):
        self.check_partial_warehouse(wait_ticks, warehouse_fails)

    @settings(max_examples=12, derandomize=True, deadline=None)
    @given(wait_ticks=st.integers(1, 6))
    def test_no_work_then_remote_then_warehouse_readiness(self, wait_ticks):
        service = test_unified_rewards.UnifiedBatchTests().service(ready=False)
        service.rewards.month_state = 'empty'
        service.warehouse.inventory.snapshot.return_value['ready'] = False
        for _ in range(wait_ticks):
            service._claim_after_login()
        self.assertEqual(service.cycles, 0)
        self.assertTrue(service.looping())
        service.warehouse.claim.assert_not_called()
        service.rewards.ready = True
        service.rewards.snapshot.return_value['ready'] = True
        service._claim_after_login()
        self.assertTrue(service.looping())
        self.assertEqual(service._idle_cycles, 0)
        service.rewards.claim_all_free_events.assert_called_once()
        service.warehouse.inventory.snapshot.return_value['ready'] = True
        service.warehouse.claim.return_value = 0
        service._claim_after_login()
        self.assertEqual(service.stop_reason, 'completed')
        self.assert_released(service)

    def check_session_transition(self, event):
        service = remote_only()
        if event.startswith('warehouse:'):
            warehouse = test_unified_rewards.UnifiedBatchTests().service().warehouse
            warehouse.inventory.revision = 1
            service.warehouse = warehouse
            service.selection['warehouse'] = True
        if event == 'warehouse:ready':
            service.rewards.ready = False
            service.rewards.snapshot.return_value['ready'] = False

        def change():
            if event.endswith(':generation'):
                service.rewards.session_generation += 1
            elif event.endswith(':session'):
                service.rewards.bridge.session = object()
            elif event.endswith(':unready'):
                service.rewards.ready = False
                service.rewards.snapshot.return_value['ready'] = False
            elif event == 'warehouse:ready':
                service.rewards.ready = True
                service.rewards.snapshot.return_value['ready'] = True
            return {'done': False, 'reason': ''}

        if event.startswith('warehouse:'):
            def warehouse_claim(**kwargs):
                change()
                return 0
            service.warehouse.claim.side_effect = warehouse_claim
        elif event.startswith('claim:'):
            service.rewards.claim_month_card.side_effect = lambda **kwargs: change()
        elif event.startswith('cleanup:'):
            service.rewards.dismiss_reward_popups.side_effect = change
        with patch.object(module.time, 'monotonic', return_value=100.):
            service._claim_after_login()
            service.rewards.claim_month_card.assert_called_once()
            complete = event == 'stable' or event.startswith('warehouse:')
            self.assertEqual(service._idle_cycles, int(complete))
            self.assertEqual(service.looping(), not complete)
            self.assertEqual(service.stop_reason, 'completed' if complete else '')
            self.assert_released(service)
            if not complete:
                service.rewards.ready = True
                service.rewards.snapshot.return_value['ready'] = True
                service.rewards.claim_month_card.side_effect = None
                service.rewards.dismiss_reward_popups.side_effect = None
                service._claim_after_login()
                self.assertEqual(service.stop_reason, 'completed')
                self.assertEqual(service.rewards.claim_month_card.call_count, 2)
                self.assert_released(service)

    @settings(max_examples=20, derandomize=True, deadline=None)
    @example(event='warehouse:ready')
    @example(event='claim:generation')
    @example(event='cleanup:session')
    @given(event=st.sampled_from(('stable', 'warehouse:ready', 'warehouse:generation', 'warehouse:session',
                                 'claim:generation', 'claim:session', 'claim:unready',
                                 'cleanup:generation', 'cleanup:session', 'cleanup:unready')))
    def test_actual_batch_captured_session_controls_empty_cycle(self, event):
        self.check_session_transition(event)

    @settings(max_examples=12, derandomize=True, deadline=None)
    @given(interruption=st.sampled_from(('stop', 'restart', 'closed')), claimed=st.booleans())
    def test_stop_generation_and_closed_do_not_finish_an_old_batch(self, interruption, claimed):
        service = remote_only()
        def claim(**kwargs):
            if interruption == 'closed':
                service.closed = True
            else:
                service.stop_loop()
                if interruption == 'restart':
                    service.start_loop(reset_feedback=False)
            return {'done': claimed, 'reason': ''}
        service.rewards.claim_month_card.side_effect = claim
        with patch.object(service, '_finish_batch', wraps=service._finish_batch) as finish:
            service._claim_after_login()
        finish.assert_not_called()
        self.assertEqual(service._idle_cycles, 0)
        self.assertEqual(service.stop_reason, 'stopped' if interruption == 'stop' else '')
        self.assert_released(service)

    @settings(max_examples=12, derandomize=True, deadline=None)
    @given(prior_empty=st.booleans(), outcome=st.sampled_from(('empty', 'claimed', 'pending')))
    def test_manual_counter_keeps_original_completion_and_restart_effects(self, prior_empty, outcome):
        service = remote_only()
        if prior_empty:
            service._claim_after_login()
        else:
            service.stop_loop()
        previous = service._idle_cycles
        service.rewards.month_state = 'empty' if outcome == 'empty' else ''
        def claim(**kwargs):
            if outcome == 'claimed':
                service.rewards.month_state = 'done'
            return {'done': outcome == 'claimed', 'reason': ''}
        service.rewards.claim_month_card.side_effect = claim
        service.claim()
        self.assertEqual(service._idle_cycles, 0 if outcome == 'pending' else previous)
        self.assertEqual(service.looping(), outcome == 'pending')
        self.assert_released(service)

    @settings(max_examples=8, derandomize=True, deadline=None)
    @given(card_done=st.booleans())
    def test_makeup_only_path_retains_its_throttle_and_completion(self, card_done):
        service = remote_only()
        service.selection = test_unified_rewards.only('daily_sign_in')
        card = service.rewards.snapshot.return_value['daily_rewards']['makeup_card']
        card['clean'] = False
        service._makeup_only_session = service._remote_session()
        def claim(**kwargs):
            card['clean'] = card_done
            return {'done': card_done, 'reason': ''}
        service.rewards.claim_makeup_card.side_effect = claim
        with patch.object(module.time, 'monotonic', return_value=100.):
            service._claim_after_login()
        self.assertEqual(service._idle_cycles, 0)
        self.assertEqual(service.looping(), not card_done)
        self.assertEqual(service.stop_reason, 'completed' if card_done else '')
        if not card_done:
            self.assertEqual(service.claim_retry_at, 100. + module.CLAIM_RETRY_INTERVAL)
        service.rewards.claim_month_card.assert_not_called()
        service.rewards.claim_makeup_card.assert_called_once()
        self.assert_released(service)

    def test_idle_completion_callbacks_observe_released_resources(self):
        service = remote_only()
        events = []
        def record(kind):
            acquired = service._batch_lock.acquire(blocking=False)
            events.append((kind, service.busy(), acquired))
            if acquired:
                service._batch_lock.release()
        service.on_loop_changed = lambda enabled: record(('preference', enabled))
        service.on_message = lambda message: record('message')
        service._claim_after_login()
        print(f'reward idle callback events={events!r}', flush=True)
        self.assertEqual(events, [(('preference', False), False, True), ('message', False, True)])
        self.assertEqual(service.stop_reason, 'completed')
        self.assert_released(service)

    def test_unknown_still_fails_closed_without_a_batch(self):
        service = remote_only()
        service.rewards.unknown = True
        service._claim_after_login()
        service.rewards.claim_month_card.assert_not_called()
        self.assertEqual(service.stop_reason, 'failed')
        self.assertFalse(service.looping())
        self.assert_released(service)

    def test_partial_oracle_catches_removed_remote_readiness_guard(self):
        source = textwrap.dedent(inspect.getsource(module.RewardService._run_batch))
        guard = 'and remote_session is not None'
        identity = 'and remote_session == self._remote_session()'
        self.assertIn(guard, source)
        self.assertIn(identity, source)
        # Only mutate the final idle guard, not the earlier makeup-only selector.
        before, after = source.rsplit(guard, 1)
        source = (before + after).replace(identity, '')
        namespace = dict(module.__dict__)
        exec(compile(source, '<removed-readiness-guard>', 'exec'), namespace)
        with patch.object(module.RewardService, '_run_batch', namespace['_run_batch']):
            with self.assertRaises(AssertionError):
                self.check_partial_warehouse(1, True)

    def test_session_oracle_catches_removed_generation_comparison(self):
        source = textwrap.dedent(inspect.getsource(module.RewardService._run_batch))
        identity = 'and remote_session == self._remote_session()'
        self.assertIn(identity, source)
        source = source.replace(identity, '')
        namespace = dict(module.__dict__)
        exec(compile(source, '<removed-session-comparison>', 'exec'), namespace)
        with patch.object(module.RewardService, '_run_batch', namespace['_run_batch']):
            with self.assertRaises(AssertionError):
                self.check_session_transition('claim:generation')
