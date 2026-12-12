"""A repeat event query without a list must not block known free rewards."""
import unittest
from types import SimpleNamespace

from macroflow.execution.lobby_rewards import LobbyRewards


class CachedEventClaimTests(unittest.TestCase):
    def test_cached_free_reward_is_claimable_when_repeat_query_returns_scalar(self):
        rewards = LobbyRewards()
        sent = []

        def send(_role, name, _params, _stopped):
            sent.append(name)
            if name == 'getRpgAdventureEvent':
                rewards.receive({'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [0]})
            elif name == 'fetchRpgAdventureReward':
                rewards.receive({'functionName': 'callbackFetchRpgAdventureReward',
                                 'parameters': [[], 0, [], 0]})
            else:
                self.fail(name)

        rewards.bridge = SimpleNamespace(session=object(), master_socket='master', send=send)
        rewards.receive({'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [
            {'bean': {'eventList': [{'eventId': 90}], 'eventCount': 0}}]})
        self.assertEqual(rewards.claim_all_free_events(timeout=.01), [1])
        self.assertIn('fetchRpgAdventureReward', sent)
        self.assertEqual(rewards.events, [])


if __name__ == '__main__':
    unittest.main()
