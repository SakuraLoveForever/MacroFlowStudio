import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.services.rewards import REWARD_OPTIONS, RewardService, claim_all, reward_selection
from macroflow.ui.qt.rewards_dialog import reward_status_text


def only(key):
    return {name: name == key for name in REWARD_OPTIONS}


class EtherIntegrationTests(unittest.TestCase):
    def test_selectable_and_unselected_never_queried(self):
        self.assertIn('ether', REWARD_OPTIONS)
        self.assertTrue(reward_selection()['ether'])
        rewards = Mock()
        rewards.claim_ether_rewards.return_value = {'done': True, 'reason': ''}
        self.assertEqual(claim_all(rewards, only('ether')), ['以钛领取'])
        rewards.claim_month_card.assert_not_called()
        rewards.claim_all_free_events.assert_not_called()
        rewards.claim_task_rewards.assert_not_called()
        rewards.claim_ether_rewards.reset_mock()
        claim_all(rewards, only('activity'))
        rewards.claim_ether_rewards.assert_not_called()

    def test_bridge_delivers_ether_packets_from_master_socket(self):
        receiver = Mock()
        bridge = AdventureBridge(receiver)
        bridge.master_socket = 18
        for name in ('callbackUserEtherBeanInfo', 'callbackGiveTitaniumGift',
                     'callbackTitaniumStatePush', 'callbackSyncEtherCalcStatus'):
            message = {'functionName': name, 'parameters': []}
            bridge.observe(18, 'in', message, None)
            receiver.receive.assert_called_with(message)

    def test_ether_selection_participates_in_service_completion(self):
        service = RewardService(autostart=False, selection=only('ether'))
        self.assertTrue(service._remote_selected())
        self.assertFalse(service._remote_clean())
        service.rewards.ether_clean = True
        self.assertTrue(service._remote_clean())

    def test_query_failure_stops_ether_cycle_and_is_reported(self):
        service = RewardService(autostart=False, selection=only('ether'))
        service.rewards.claim_ether_rewards = Mock(side_effect=TimeoutError('以钛查询超时'))
        claim_all(service.rewards, service.selection)
        self.assertTrue(service._failed())
        self.assertIn('以钛查询超时', service.rewards.ether_note)

    def test_ether_status_is_selected_only(self):
        state = {'selection': only('ether'), 'pid': 1, 'ready': True,
                 'ether_note': '已领取 2 个以钛果实；没有已成熟果实', 'looping': False}
        self.assertIn('以钛：已领取 2', reward_status_text(state))
        state['selection']['ether'] = False
        self.assertNotIn('以钛', reward_status_text(state))
