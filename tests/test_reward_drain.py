"""Reward draining follows confirmed remaining items, never a fixed round count."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.lobby_rewards import LobbyRewards, RewardQueryTimeout
from macroflow.services.rewards import RewardService, REWARD_OPTIONS
from tests import test_ether_rewards as ether
from tests import test_weekly_rewards as weekly


class RewardDrainTests(unittest.TestCase):
    def logs(self, count):
        rewards = LobbyRewards()
        remaining = [count]
        sent = []

        def reply(name, values):
            rewards.receive({'functionName': name, 'parameters': values})

        def send(role, name, params, stopped):
            sent.append(name)
            events = [{'eventId': remaining[0]}] if remaining[0] else []
            if name == 'getRpgAdventureEvent':
                reply('callbackGetRpgAdventureEvent', [{'bean': {
                    'eventList': events, 'eventCount': max(0, remaining[0] - 1)}}])
            elif name == 'fetchRpgAdventureReward':
                remaining[0] -= 1
                reply('callbackFetchRpgAdventureReward', [[], 0,
                    [{'eventId': remaining[0]}] if remaining[0] else [], max(0, remaining[0] - 1)])
            else:
                self.fail(name)

        rewards.bridge = SimpleNamespace(session=object(), master_socket='master', send=send)
        return rewards, remaining, sent

    def test_logs_keep_claiming_beyond_fifty_until_confirmed_empty(self):
        rewards, remaining, _ = self.logs(77)
        self.assertEqual(len(rewards.claim_all_free_events(timeout=.01)), 77)
        self.assertEqual(remaining[0], 0)
        self.assertEqual(rewards.event_count, 0)

    def test_confirmed_empty_stops_the_run_until_an_explicit_restart(self):
        rewards, remaining, sent = self.logs(0)
        preferences = []
        service = RewardService(autostart=False, auto_claim=True,
            selection={key: key == 'adventure_log' for key in REWARD_OPTIONS},
            on_loop_changed=preferences.append)
        service.rewards = rewards
        rewards.dismiss_reward_popups = Mock()
        rewards.refresh()
        with patch('macroflow.services.rewards.time.monotonic', return_value=100):
            service._claim_after_login()
        with patch('macroflow.services.rewards.time.monotonic', return_value=111):
            service._claim_after_login()
        self.assertEqual(sent, ['getRpgAdventureEvent'] * 2)
        self.assertEqual(service.cycles, 1)
        self.assertFalse(service.looping())
        self.assertEqual(preferences, [False])

        remaining[0] = 2
        with patch.object(service, 'start_listening'):
            service.request_claim()
        service._claim_after_login()
        self.assertEqual(sent.count('fetchRpgAdventureReward'), 2)
        self.assertEqual(remaining[0], 0)
        self.assertEqual(service.cycles, 2)
        self.assertFalse(service.looping())
        self.assertEqual(preferences, [False, True, False])

    def test_task_rewards_keep_claiming_beyond_two_hundred_until_fresh_list_is_empty(self):
        fixture = weekly.WeeklyClaimTests()
        rewards = fixture.rewards()
        claimed = fixture.install(rewards, lambda _: {
            str(key): weekly.progress(key) for key in range(1, 212)})
        result = rewards.claim_task_rewards(.01, include_standard=False)
        self.assertTrue(result['done'])
        self.assertEqual(len(claimed), 211)
        self.assertTrue(rewards.task_clean)

    def test_ether_keeps_claiming_beyond_two_hundred_until_fresh_list_is_empty(self):
        rewards, bridge = ether.attached([ether.fruit()] * 211)
        result = rewards.claim_ether_rewards(.01)
        self.assertEqual(result['claimed'], 211)
        self.assertEqual(bridge.fruits, [])
        self.assertTrue(rewards.ether_clean)

    def test_scalar_query_ack_preserves_known_list_without_becoming_new_data(self):
        rewards, _, _ = self.logs(2)
        rewards.refresh()
        before = (list(rewards.events), rewards.event_count, rewards.event_seq)
        rewards.bridge.send = lambda *_: rewards.receive({
            'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [0]})
        rewards.refresh(timeout=.01)
        self.assertEqual((rewards.events, rewards.event_count, rewards.event_seq), before)

    def test_scalar_query_ack_cannot_bootstrap_a_missing_list(self):
        rewards, _, _ = self.logs(0)
        rewards.bridge.send = lambda *_: rewards.receive({
            'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [0]})
        with self.assertRaises(RewardQueryTimeout):
            rewards.refresh(timeout=.001)
        self.assertFalse(rewards.ready)
        self.assertFalse(rewards.unknown)
