"""No client process is launched: deterministic callback protocol tests."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.execution.lobby_rewards import LobbyRewards, RewardRefused, RewardQueryError
from macroflow.execution.weekly_tasks import completed_weekly_tasks


def progress(task_id, value=1, target=1, task_type=19):
    return {'taskInfo': {'id': task_id, 'targetValue': target, 'taskType': 19,
                         'type': task_type}, 'value': value}


class WeeklyEligibilityTests(unittest.TestCase):
    def test_finished_tasks_and_chests_without_claimed_duplicates(self):
        data = {'1': progress(1), '2': progress(2, 0), '3': progress(3),
                '4': progress(4, 30, 30, 305), 'duplicate': progress(4)}
        self.assertEqual([task['id'] for task in completed_weekly_tasks(data, [3])], [1, 4])

    def test_chests_use_config_type_instead_of_task_type(self):
        task = progress(1, task_type=301)
        chest = progress(2, task_type=305)
        self.assertEqual([item['is_chest'] for item in completed_weekly_tasks(
            {'task': task, 'chest': chest}, [])], [False, True])

    def test_missing_or_invalid_config_type_refuses_classification(self):
        for invalid in (None, True, '305'):
            data = progress(1)
            data['taskInfo']['type'] = invalid
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, '类型'):
                completed_weekly_tasks({'1': data}, [])

    def test_weekly_callback_does_not_claim_other_task_families(self):
        standard = progress(1, task_type=301)
        standard['taskInfo']['taskType'] = 1
        self.assertEqual(completed_weekly_tasks({'1': standard}, []), [])

    def test_invalid_progress_cannot_be_reported_clean(self):
        for data, completed in [(None, []), ({}, None), ({}, [True]),
                                ({'1': {}}, []), ({'1': progress(True)}, []),
                                ({'1': progress(1, float('nan'))}, []),
                                ({'1': progress(1, target=-1)}, [])]:
            with self.subTest(data=data, completed=completed), self.assertRaises(ValueError):
                completed_weekly_tasks(data, completed)


class WeeklyClaimTests(unittest.TestCase):
    def rewards(self):
        rewards = LobbyRewards()
        rewards.ready = True
        rewards.bridge = SimpleNamespace(session=object(), send=Mock())
        return rewards

    def install(self, rewards, weekly, *, code=1, keep=False):
        claimed = set()
        def reply(_socket, name, params, _stopped):
            if name == 'getClientRpgUserInfo':
                rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgTaskProgressMap': {}, 'completedTaskSet': []}]})
            elif name == 'getWeeklyActiveTask':
                rewards.receive({'functionName': 'callbackGetWeeklyActiveTaskNew',
                                 'parameters': [weekly(claimed), [] if keep else list(claimed)]})
            elif name == 'completeTask':
                claimed.add(params[0])
                rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [code, params[0], []]})
            else:
                self.fail('unexpected request: ' + name)
        rewards.bridge.send.side_effect = reply
        return claimed

    def test_refetch_unlocks_activity_chest_and_confirms_empty(self):
        rewards = self.rewards()
        def weekly(claimed):
            return {'1': progress(1), '100': progress(100, 30 if 1 in claimed else 0, 30, 305)}
        claimed = self.install(rewards, weekly)
        self.assertTrue(rewards.claim_task_rewards(.1)['done'])
        self.assertEqual(claimed, {1, 100})
        self.assertTrue(rewards.task_clean)
        names = [call.args[1] for call in rewards.bridge.send.call_args_list]
        self.assertEqual(names, ['getClientRpgUserInfo', 'getWeeklyActiveTask', 'completeTask'] * 2
                         + ['getClientRpgUserInfo', 'getWeeklyActiveTask'])
        self.assertEqual([call.args[2] for call in rewards.bridge.send.call_args_list
                          if call.args[1] == 'completeTask'], [[1, False], [100, False]])

    def test_confirmed_list_is_drained_without_requerying_between_every_claim(self):
        rewards = self.rewards()
        claimed = self.install(rewards, lambda _: {str(key): progress(key) for key in range(1, 6)})
        result = rewards.claim_task_rewards(.1, include_standard=False)
        self.assertTrue(result['done'])
        self.assertEqual(claimed, set(range(1, 6)))
        names = [call.args[1] for call in rewards.bridge.send.call_args_list]
        self.assertEqual(names, ['getWeeklyActiveTask'] + ['completeTask'] * 5 + ['getWeeklyActiveTask'])

    def test_account_change_between_confirmed_claims_discards_previous_task_list(self):
        rewards = self.rewards()
        claimed = self.install(rewards, lambda _: {'1': progress(1), '2': progress(2)})
        send = rewards._send
        def send_and_change(name, *args):
            send(name, *args)
            if name == 'completeTask':
                rewards.session_generation += 1
        rewards._send = send_and_change
        with self.assertRaises(RewardQueryError):
            rewards.claim_task_rewards(.1, include_standard=False)
        self.assertEqual(claimed, {1})

    def test_weekly_selection_claims_only_selected_branch_without_standard_query(self):
        for include_tasks, include_chests, expected in (
                (True, False, {1}), (False, True, {100}), (True, True, {1, 100})):
            with self.subTest(tasks=include_tasks, chests=include_chests):
                rewards = self.rewards()
                claimed = self.install(rewards, lambda _: {
                    '1': progress(1, task_type=301), '100': progress(100, task_type=305)})
                result = rewards.claim_task_rewards(.1, include_standard=False,
                    include_weekly_tasks=include_tasks, include_weekly_chests=include_chests)
                self.assertTrue(result['done'])
                self.assertEqual(claimed, expected)
                self.assertTrue(rewards.task_clean)
                self.assertNotIn('getClientRpgUserInfo',
                                 [call.args[1] for call in rewards.bridge.send.call_args_list])

    def test_standard_only_never_queries_or_claims_weekly(self):
        rewards = self.rewards()
        self.install(rewards, lambda _: self.fail('unselected weekly branch queried'))
        rewards.weekly_error = '未选择的周活跃错误'
        self.assertFalse(rewards.claim_task_rewards(.1, include_weekly_tasks=False,
                         include_weekly_chests=False)['done'])
        self.assertTrue(rewards.task_clean)
        self.assertEqual([call.args[1] for call in rewards.bridge.send.call_args_list],
                         ['getClientRpgUserInfo'])

    def test_unreadable_standard_task_reports_id_instead_of_claiming_clean(self):
        rewards = self.rewards()
        data = progress(20385159, 100, 100)
        data['taskInfo']['taskType'] = None

        def reply(_socket, name, _params, _stopped):
            self.assertEqual(name, 'getClientRpgUserInfo')
            rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                'rpgTaskProgressMap': {'20385159': data}, 'completedTaskSet': []}]})

        rewards.bridge.send.side_effect = reply
        with self.assertRaisesRegex(RewardRefused, '20385159'):
            rewards.claim_task_rewards(.1, include_weekly_tasks=False, include_weekly_chests=False)
        self.assertFalse(rewards.task_clean)
        self.assertIn('20385159', rewards.task_note)

    def test_missing_standard_task_target_is_not_an_empty_success(self):
        rewards = self.rewards()
        data = progress(20385159, 100, 100)
        data['taskInfo']['taskType'] = 0
        del data['taskInfo']['targetValue']

        def reply(_socket, name, _params, _stopped):
            rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                'rpgTaskProgressMap': {'20385159': data}, 'completedTaskSet': []}]})

        rewards.bridge.send.side_effect = reply
        with self.assertRaisesRegex(RewardRefused, '20385159'):
            rewards.claim_task_rewards(.1, include_weekly_tasks=False, include_weekly_chests=False)
        self.assertFalse(rewards.task_clean)

    def test_standard_only_does_not_claim_weekly_rewards_in_shared_map(self):
        rewards = self.rewards()
        def reply(_socket, name, _params, _stopped):
            self.assertEqual(name, 'getClientRpgUserInfo')
            rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                'rpgTaskProgressMap': {'weekly': progress(1), 'chest': progress(2, task_type=305)},
                'completedTaskSet': []}]})
        rewards.bridge.send.side_effect = reply
        self.assertFalse(rewards.claim_task_rewards(.1, include_weekly_tasks=False,
                         include_weekly_chests=False)['done'])
        self.assertTrue(rewards.task_clean)

    def test_all_task_options_disabled_do_not_require_login_or_send(self):
        rewards = self.rewards()
        rewards.ready = False
        self.assertFalse(rewards.claim_task_rewards(.1, include_standard=False,
                         include_weekly_tasks=False, include_weekly_chests=False)['done'])
        self.assertTrue(rewards.task_clean)
        rewards.bridge.send.assert_not_called()

    def test_success_without_progress_is_not_claimed_twice(self):
        rewards = self.rewards()
        self.install(rewards, lambda _: {'1': progress(1)}, keep=True)
        with self.assertRaisesRegex(RewardRefused, '重复领取'):
            rewards.claim_task_rewards(.1)
        self.assertEqual(sum(call.args[1] == 'completeTask'
                             for call in rewards.bridge.send.call_args_list), 1)
        self.assertFalse(rewards.task_clean)

    def test_normal_tasks_and_weekly_tasks_unlock_and_claim_activity_chest(self):
        rewards = self.rewards()
        claimed = set()
        def reply(_socket, name, params, _stopped):
            if name == 'getClientRpgUserInfo':
                standard = progress(7, 1, 1, 0)
                standard['taskInfo']['taskType'] = 0
                rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgTaskProgressMap': {'normal': standard},
                    'completedTaskSet': list(claimed)}]})
            elif name == 'getWeeklyActiveTask':
                rewards.receive({'functionName': 'callbackGetWeeklyActiveTaskNew', 'parameters': [{
                    '1': progress(1),
                    '100': progress(100, 30 if 1 in claimed else 0, 30, 305)}, list(claimed)]})
            elif name == 'completeTask':
                self.assertEqual(params[1], False)
                self.assertNotIn(params[0], claimed)
                claimed.add(params[0])
                rewards.receive({'functionName': 'callbackCompleteRpgTask',
                                 'parameters': [1, params[0], []]})
            else:
                self.fail('Unexpected RPC: ' + name)
        rewards.bridge.send.side_effect = reply
        self.assertTrue(rewards.claim_task_rewards(.1)['done'])
        self.assertEqual(claimed, {1, 7, 100})
        self.assertTrue(rewards.task_clean)
        self.assertEqual([call.args[1] for call in rewards.bridge.send.call_args_list][-2:],
                         ['getClientRpgUserInfo', 'getWeeklyActiveTask'])

    def test_refused_claim_stops_without_next_query(self):
        rewards = self.rewards()
        self.install(rewards, lambda _: {'1': progress(1)}, code=0)
        with self.assertRaises(RewardRefused):
            rewards.claim_task_rewards(.1)
        self.assertEqual(rewards.bridge.send.call_count, 3)

    def test_stale_cached_weekly_state_cannot_confirm_query(self):
        rewards = self.rewards()
        rewards.receive({'functionName': 'callbackGetWeeklyActiveTaskNew', 'parameters': [{}, []]})
        self.install(rewards, lambda _: {})
        original = rewards.bridge.send.side_effect
        rewards.bridge.send.side_effect = lambda *args: original(*args) if args[1] != 'getWeeklyActiveTask' else None
        with self.assertRaises(TimeoutError):
            rewards.claim_task_rewards(.01)
        self.assertFalse(rewards.unknown)

    def test_legacy_callback_does_not_trigger_obsolete_claims(self):
        rewards = self.rewards()
        self.install(rewards, lambda _: {})
        original = rewards.bridge.send.side_effect
        def reply(*args):
            if args[1] == 'getWeeklyActiveTask':
                rewards.receive({'functionName': 'callbackGetWeeklyActiveTask', 'parameters': [{
                    'weeklyActiveTaskList': [{'taskId': 1, 'currentValue': 99}], 'activeValue': 300}]})
                rewards.receive({'functionName': 'callbackGetWeeklyActiveTaskNew', 'parameters': [{}, []]})
            else:
                original(*args)
        rewards.bridge.send.side_effect = reply
        self.assertFalse(rewards.claim_task_rewards(.1)['done'])
        self.assertTrue(rewards.task_clean)

    def test_malformed_weekly_query_refuses_before_claim(self):
        rewards = self.rewards()
        self.install(rewards, lambda _: {'bad': {}})
        with self.assertRaisesRegex(RewardRefused, '目标数据'):
            rewards.claim_task_rewards(.1)
        self.assertFalse(rewards.task_clean)
