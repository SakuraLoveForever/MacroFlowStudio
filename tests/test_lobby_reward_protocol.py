import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.execution.lobby_rewards import LobbyRewards, RewardRefused
from macroflow.execution.adventure_protocol import FrameStream, encode_rpc


class CorrectRewardProtocolTests(unittest.TestCase):
    def rewards(self, events=None):
        rewards = LobbyRewards()
        rewards.bridge = SimpleNamespace(session=object(), master_socket='master', send=Mock())
        rewards.receive({'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [
            {'bean': {'eventList': events or [{'eventId': 90, 'freeRewardId': 3}], 'eventCount': 0}}]})
        return rewards

    def test_materialized_log_is_available_when_queue_count_is_zero(self):
        rewards = self.rewards()
        self.assertEqual(rewards.event_count, 1)
        self.assertEqual(rewards.events[0]['id'], 90)
        def reply(role, name, params, stopped):
            rewards.receive({'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [0]}
                            if name == 'getRpgAdventureEvent' else {
                'functionName': 'callbackFetchRpgAdventureReward', 'parameters': [[], 0, [], 0]})
        rewards.bridge.send.side_effect = reply
        self.assertEqual(rewards.claim_all_free_events(timeout=.1), [1])
        self.assertEqual(rewards.bridge.send.call_args.args[:3],
                         ('master', 'fetchRpgAdventureReward', [1]))
        self.assertEqual(rewards.event_count, 0)

    def test_list_refresh_cannot_confirm_a_free_claim(self):
        rewards = self.rewards()
        rewards.bridge.send.side_effect = lambda *args: rewards.receive({
            'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [
                {'bean': {'eventList': [], 'eventCount': 0}}]})
        with self.assertRaises(TimeoutError):
            rewards.claim_free_event(timeout=.01)
        rewards.bridge.send.assert_called_once()

    def test_task_request_serializes_boolean_as_boolean(self):
        obj = FrameStream().feed(encode_rpc('completeTask', [42, False]))[0]
        self.assertEqual(list(obj['parameters']), [42, False])
        self.assertIs(obj['parameters'][1], False)

    def test_confirmed_empty_month_reward_is_not_reported_as_claim_and_can_be_checked_again(self):
        rewards = self.rewards()
        rewards.bridge.send.side_effect = lambda *args: rewards.receive({
            'functionName': 'callbackClaimMonthlyCardPack', 'parameters': [1, []]})
        self.assertFalse(rewards.claim_month_card(timeout=.1)['done'])
        self.assertFalse(rewards.claim_month_card(timeout=.1)['done'])
        self.assertEqual(rewards.bridge.send.call_count, 2)

    def test_task_callback_for_another_id_does_not_confirm_current_claim(self):
        rewards = self.rewards()
        rewards.tasks_ready = True
        rewards.tasks = [{'id': 42, 'name': 'task'}]
        def reply(_socket, name, _params, _stopped):
            if name == 'getClientRpgUserInfo':
                rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgTaskProgressMap': {'42': {'taskInfo': {'id': 42, 'targetValue': 1,
                                                              'taskType': 1}, 'value': 1}},
                    'completedTaskSet': []}]})
            elif name == 'getWeeklyActiveTask':
                rewards.receive({'functionName': 'callbackGetWeeklyActiveTaskNew', 'parameters': [{}, []]})
            else:
                rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 99, []]})
        rewards.bridge.send.side_effect = reply
        with self.assertRaises(TimeoutError):
            rewards.claim_task_rewards(timeout=.01)
        self.assertTrue(rewards.unknown)

    def test_changed_log_head_confirms_claim_during_replenishment(self):
        rewards = self.rewards()
        rewards.bridge.send.side_effect = lambda *args: rewards.receive({
            'functionName': 'callbackFetchRpgAdventureReward',
            'parameters': [[], 0, [{'eventId': 91, 'freeRewardId': 4}], 0]})
        rewards.claim_free_event(timeout=.1)
        self.assertTrue(rewards.event_claimed)
        self.assertEqual(rewards.events[0]['id'], 91)

    def test_send_error_marks_unknown_even_before_response_wait(self):
        rewards = self.rewards()
        rewards.bridge.send.side_effect = RuntimeError('请求结果未知')
        with self.assertRaises(RuntimeError):
            rewards.claim_free_event(timeout=.1)
        self.assertTrue(rewards.unknown)

    def test_invalidating_session_clears_month_cache(self):
        rewards = self.rewards()
        rewards.month_state = 'empty'
        rewards.invalidate('account changed')
        self.assertEqual(rewards.month_state, '')

    def test_claims_only_finished_tasks_and_confirms_the_matching_id(self):
        rewards = self.rewards()
        rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
            'rpgTaskProgressMap': {'42': {'taskInfo': {'id': 42, 'targetValue': 2, 'taskType': 1}, 'value': 2},
                                   '43': {'taskInfo': {'id': 43, 'targetValue': 2, 'taskType': 1}, 'value': 1}},
            'completedTaskSet': []}]})
        def reply(_socket, name, params, _stopped):
            if name == 'getClientRpgUserInfo':
                rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgTaskProgressMap': {}, 'completedTaskSet': []}]})
                if not any(call.args[1] == 'completeTask' for call in rewards.bridge.send.call_args_list):
                    rewards.tasks = [{'id': 42, 'name': 'task'}]
            elif name == 'getWeeklyActiveTask':
                rewards.receive({'functionName': 'callbackGetWeeklyActiveTaskNew', 'parameters': [{}, []]})
            else:
                rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, params[0], []]})
        rewards.bridge.send.side_effect = reply
        result = rewards.claim_task_rewards(timeout=.1)
        self.assertTrue(result['done'])
        claims = [call.args[:3] for call in rewards.bridge.send.call_args_list if call.args[1] == 'completeTask']
        self.assertEqual(claims, [('master', 'completeTask', [42, False])])
        self.assertTrue(rewards.task_clean)


if __name__ == '__main__':
    unittest.main()
