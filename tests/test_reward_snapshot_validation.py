"""Malformed reward snapshots cannot acknowledge a claim or erase known data."""
import unittest

from tests.test_lobby_rewards import ready_rewards


class RewardSnapshotValidationTests(unittest.TestCase):
    def test_malformed_fetch_does_not_confirm_or_erase_a_claim(self):
        for events, count in ((None, None), ({}, 0), ('', 0), ([], None),
                              ([], '0'), ([], False), ([], -1), ([None], 0),
                              ([{'eventId': True}], 0), ([{'eventId': False}], 0),
                              ([{'eventId': 1.9}], 0), ([{'eventId': 1.0}], 0),
                              ([{'eventId': -1}], 0), ([{'eventId': '1'}], 0),
                              ([{'eventId': float('inf')}], 0)):
            with self.subTest(events=events, count=count):
                rewards, bridge = ready_rewards()
                before = (list(rewards.events), rewards.event_count, rewards.event_seq,
                          rewards.fetch_seq)
                bridge._echo = lambda *_: {
                    'functionName': 'callbackFetchRpgAdventureReward',
                    'parameters': [[], 0, events, count],
                }
                with self.assertRaises(TimeoutError):
                    rewards.claim_free_event(timeout=.001)
                self.assertEqual((rewards.events, rewards.event_count, rewards.event_seq,
                                  rewards.fetch_seq), before)
                self.assertFalse(rewards.event_claimed)

    def test_malformed_list_refresh_preserves_the_known_snapshot(self):
        rewards, _ = ready_rewards()
        before = (list(rewards.events), rewards.event_count, rewards.event_seq)
        rewards.receive({'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [
            {'bean': {'eventList': None, 'eventCount': None}}]})
        self.assertEqual((rewards.events, rewards.event_count, rewards.event_seq), before)

    def test_valid_empty_snapshot_still_updates_counts(self):
        rewards, _ = ready_rewards()
        rewards.receive({'functionName': 'callbackFetchRpgAdventureReward',
                         'parameters': [[], 0, [], 0]})
        self.assertEqual(rewards.events, [])
        self.assertEqual(rewards.event_count, 0)
        self.assertEqual(rewards.fetch_seq, 1)

    def test_zero_event_id_is_a_valid_snapshot(self):
        rewards, _ = ready_rewards()
        rewards.receive({'functionName': 'callbackFetchRpgAdventureReward',
                         'parameters': [[], 0, [{'eventId': 0}], 0]})
        self.assertEqual(rewards.events[0]['id'], 0)
        self.assertEqual(rewards.event_count, 1)
        self.assertEqual(rewards.fetch_seq, 1)
