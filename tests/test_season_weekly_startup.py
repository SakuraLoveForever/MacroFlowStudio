"""Task reads need the account channel, not a joined room-list channel."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.season_weekly import SeasonWeeklyClient
from macroflow.services.season_weekly import SeasonWeeklyService
from tests.test_season_weekly import NOW


class WeeklyStartupTests(unittest.TestCase):
    def service(self, *, claimable=None, other_tasks_claimed=False):
        client = SeasonWeeklyClient(clock=lambda: 10, timeout=.01)
        bridge = Mock(session=object(), master_socket='master', normal_socket=None, global_socket=None,
                      socket_tokens={'master': 1})
        client.bridge = bridge
        claimable = claimable or {}
        progress = {str(task_id): {'taskInfo': {'id': task_id, 'targetValue': target}, 'value': target}
                    for task_id, target in claimable.items()}
        claimed = set()

        def send(role, name, params, stopped, **kwargs):
            self.assertEqual(role, 'master')
            if name == 'syncServerTime':
                client.receive({'functionName': 'callBackSyncServerTime', 'parameters': [NOW, 0]})
            elif name == 'getActivityDrawTasks':
                if other_tasks_claimed:
                    claimed.update(task['id'] for task in client.tasks() if task['id'] not in claimable)
                client.receive({'functionName': 'callbackGetActivityDrawTasks', 'parameters': [progress, sorted(claimed)]})
            elif name == 'completeTask' and claimable:
                before_post = kwargs.get('before_post')
                if before_post is not None and not before_post():
                    return False
                task_id = params[0]
                self.assertIn(task_id, claimable)
                self.assertEqual(params, [task_id, False])
                self.assertEqual(kwargs['expected_context'], client.tasks_context)
                client.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, task_id, []]})
                self.assertNotIn(task_id, client.claimed)
                claimed.add(task_id)
            else:
                self.fail(f'Unexpected request {name}')
        bridge.send.side_effect = send
        return SeasonWeeklyService(client=client, clock=lambda: 10)

    def test_unsynchronized_is_not_presented_as_confirmed_no_tasks(self):
        service = self.service()
        self.assertTrue(all(row['status'] == '待同步' for row in service.snapshot()['modes']))

    def test_reads_current_week_before_normal_channel_is_available(self):
        service = self.service()
        service.start({}, auto_read=True, listen=False)
        service.next_discovery = 100
        service.tick()
        self.assertGreater(len(service.task_rows), 0)
        mode = next(row for row in service.snapshot()['modes'] if row['id'] == 6)
        self.assertEqual(mode['target'], 3)
        self.assertEqual(mode['status'], '待执行')
        self.assertTrue(service.running)
        names = [call.args[1] for call in service.client.bridge.send.call_args_list]
        self.assertEqual(names, ['syncServerTime', 'getActivityDrawTasks'])

    def test_claims_weekly_rewards_before_room_channel_is_available(self):
        for other_tasks_claimed in (False, True):
            with self.subTest(other_tasks_claimed=other_tasks_claimed):
                service = self.service(claimable={8003533: 1}, other_tasks_claimed=other_tasks_claimed)
                service.start({}, auto_read=True, listen=False)
                service.next_discovery = 100

                service.tick()
                service.tick()

                names = [call.args[1] for call in service.client.bridge.send.call_args_list]
                self.assertEqual(names, ['syncServerTime', 'getActivityDrawTasks', 'completeTask', 'getActivityDrawTasks'])
                self.assertIn(8003533, service.client.claimed)
                self.assertEqual(service.completed_run, other_tasks_claimed)
                self.assertEqual(service.running, not other_tasks_claimed)
                if not other_tasks_claimed:
                    self.assertIn('频道', service.status)

    def test_busy_adventure_allows_only_reads_before_room_channel_is_available(self):
        service = self.service(claimable={8003533: 1})
        service.busy_provider = lambda: True
        service.start({}, auto_read=True, listen=False)
        service.next_discovery = 100

        service.tick()

        names = [call.args[1] for call in service.client.bridge.send.call_args_list]
        self.assertEqual(names, ['syncServerTime', 'getActivityDrawTasks'])
        self.assertTrue(service.running)

    def test_adventure_start_during_lobby_read_defers_claim_until_idle(self):
        service = self.service(claimable={8003533: 1}, other_tasks_claimed=True)
        service.clock = Mock(return_value=10)
        service.busy_provider = Mock(return_value=False)
        bridge = service.client.bridge
        send_response = bridge.send.side_effect

        def send(role, name, params, stopped, **kwargs):
            send_response(role, name, params, stopped, **kwargs)
            if name == 'getActivityDrawTasks' and service.clock() == 10:
                service.busy_provider.return_value = True

        bridge.send.side_effect = send
        service.start({}, auto_read=True, listen=False)
        service.next_discovery = 100
        service.tick()

        names = [call.args[1] for call in bridge.send.call_args_list]
        self.assertEqual(names, ['syncServerTime', 'getActivityDrawTasks'])
        self.assertIn(8003533, service.client.claimable_tasks())
        self.assertEqual(service.tasks_generation, service.client.generation)
        self.assertTrue(service.running)
        self.assertFalse(service.completed_run)

        service.busy_provider.return_value = False
        service.clock.return_value = 25
        service.tick()

        names = [call.args[1] for call in bridge.send.call_args_list[len(names):]]
        self.assertEqual(names, ['syncServerTime', 'getActivityDrawTasks', 'completeTask', 'getActivityDrawTasks'])
        self.assertIn(8003533, service.client.claimed)
        self.assertTrue(service.completed_run)

    def test_adventure_start_between_claims_defers_remaining_reward_until_idle(self):
        first, second = 8003533, 8003534
        service = self.service(claimable={first: 1, second: 3}, other_tasks_claimed=True)
        service.clock = Mock(return_value=10)
        service.busy_provider = Mock(return_value=False)
        bridge = service.client.bridge
        send_response = bridge.send.side_effect
        claim_ids = []

        def send(role, name, params, stopped, **kwargs):
            send_response(role, name, params, stopped, **kwargs)
            if name == 'completeTask':
                claim_ids.append(params[0])
            elif name == 'getActivityDrawTasks' and claim_ids == [first] and service.clock() == 10:
                service.busy_provider.return_value = True

        bridge.send.side_effect = send
        service.start({}, auto_read=True, listen=False)
        service.next_discovery = 100
        service.tick()

        self.assertEqual(claim_ids, [first])
        self.assertIn(first, service.client.claimed)
        self.assertNotIn(second, service.client.claimed)
        self.assertTrue(service.running)
        self.assertFalse(service.client.unknown)

        service.busy_provider.return_value = False
        service.clock.return_value = 25
        service.tick()

        self.assertEqual(claim_ids, [first, second])
        self.assertIn(second, service.client.claimed)
        self.assertTrue(service.completed_run)

    def test_adventure_start_at_transport_post_defers_without_uncertain_result(self):
        service = self.service(claimable={8003533: 1})
        service.busy_provider = Mock(return_value=False)
        bridge = service.client.bridge
        send_response = bridge.send.side_effect

        def send(role, name, params, stopped, **kwargs):
            if name == 'completeTask':
                service.busy_provider.return_value = True
            return send_response(role, name, params, stopped, **kwargs)

        bridge.send.side_effect = send
        service.start({}, auto_read=True, listen=False)
        service.next_discovery = 100
        service.tick()

        self.assertIsNone(service.client.pending)
        self.assertFalse(service.client.unknown)
        self.assertIn(8003533, service.client.claimable_tasks())
        self.assertTrue(service.running)

    def test_claim_readback_skips_reward_already_claimed_elsewhere(self):
        first, second = 8003533, 8003534
        service = self.service(claimable={first: 1, second: 3}, other_tasks_claimed=True)
        client = service.client
        bridge = client.bridge
        send_response = bridge.send.side_effect
        claim_ids = []

        def send(role, name, params, stopped, **kwargs):
            if name == 'completeTask':
                claim_ids.append(params[0])
            elif name == 'getActivityDrawTasks' and claim_ids == [first]:
                client.receive({'functionName': 'callbackGetActivityDrawTasks',
                                'parameters': [{}, sorted(client.claimed | {first, second})]})
                return
            return send_response(role, name, params, stopped, **kwargs)

        bridge.send.side_effect = send
        service.start({}, auto_read=True, listen=False)
        service.next_discovery = 100
        service.tick()

        self.assertEqual(claim_ids, [first])
        self.assertIn(second, client.claimed)
        self.assertTrue(service.completed_run)

    def test_read_timeout_does_not_stop_or_send_room_mutations(self):
        service = self.service()
        service.start({}, auto_read=True, listen=False)
        service.next_discovery = 100
        service.client.refresh = Mock(side_effect=TimeoutError('test timeout'))
        service.tick()
        self.assertTrue(service.running)
        self.assertIn('重试', service.status)
        self.assertFalse(service.client.unknown)
        service.client.bridge.send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
