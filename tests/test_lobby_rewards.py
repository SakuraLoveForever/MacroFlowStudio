import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_protocol import FrameStream, encode_rpc
from macroflow.execution.lobby_rewards import LobbyRewards


class FakeBridge:
    """只记录发出的请求，用 receive() 灌回服务器推送。"""

    def __init__(self, receiver):
        self.receiver = receiver
        self.sent = []
        self.session = object()
        self.master_socket = 'master'
        self.closed = False

    def send(self, role, name, params, stopped):
        self.sent.append((role, name, list(params)))
        self.receiver.receive(self._echo(name, params))

    def close(self):
        self.closed = True
        self.session = None

    @staticmethod
    def _echo(name, params):
        if name == 'fetchRpgAdventureReward':
            # callbackFetchRpgAdventureReward(Array, int, Array, int)：只有 eventCount 有效。
            return {'functionName': 'callbackFetchRpgAdventureReward',
                    'parameters': [None, 0, [], 2]}
        if name == 'claimMonthlyCardPack':
            return {'functionName': 'callbackClaimMonthlyCardPack', 'parameters': [1, [{'itemId': 1}]]}
        return {'functionName': 'callbackGetRpgAdventureEvent',
                'parameters': [{'bean': {'eventList': [
                    {'eventId': 0, 'name': '事件一'}, {'eventId': 1, 'name': '事件二'},
                    {'eventId': 2, 'name': '事件三'}], 'eventCount': 0}}]}


def ready_rewards():
    rewards = LobbyRewards()
    bridge = FakeBridge(rewards)
    rewards.bridge = bridge
    rewards.receive(FakeBridge._echo('getRpgAdventureEvent', []))
    return rewards, bridge


class LobbyRewardsTests(unittest.TestCase):
    def test_reply_on_another_thread_can_finish_before_send_returns(self):
        rewards, bridge = ready_rewards()
        received = threading.Event()
        workers = []
        def send(role, name, params, stopped):
            def reply():
                rewards.receive(FakeBridge._echo(name, params))
                received.set()
            worker = threading.Thread(target=reply, daemon=True)
            workers.append(worker)
            worker.start()
            if not received.wait(.3):
                raise TimeoutError('response thread blocked behind the sender')
        bridge.send = send
        try:
            rewards.refresh()
        finally:
            for worker in workers:
                worker.join(1)
        self.assertTrue(received.is_set())

    def test_detached_session_is_replaced_even_if_bridge_was_not_closed(self):
        rewards, old = ready_rewards()
        old.session = None
        replacement = FakeBridge(rewards)
        replacement.connect = Mock()
        old.close = Mock()
        with patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=123), \
                patch('macroflow.execution.lobby_rewards.AdventureBridge', return_value=replacement):
            rewards._attach_once()
        self.assertIs(rewards.bridge, replacement)
        replacement.connect.assert_called_once_with(123)
        old.close.assert_called_once()

    def test_login_data_arriving_during_attach_is_not_invalidated_after_connect(self):
        rewards = LobbyRewards()
        bridge = FakeBridge(rewards)
        bridge.connect = Mock(side_effect=lambda pid: rewards.receive(
            FakeBridge._echo('getRpgAdventureEvent', [])))
        with patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=123), \
                patch('macroflow.execution.lobby_rewards.AdventureBridge', return_value=bridge):
            rewards._attach_once()
        self.assertTrue(rewards.ready)
        self.assertEqual(rewards.event_count, 3)

    def test_refresh_can_initialize_an_attached_session_without_an_event_list(self):
        rewards = LobbyRewards()
        rewards.bridge = FakeBridge(rewards)
        rewards.refresh()
        self.assertTrue(rewards.ready)
        self.assertEqual(rewards.bridge.sent, [('master', 'getRpgAdventureEvent', [])])

    def test_event_list_comes_from_the_login_callback(self):
        rewards, _bridge = ready_rewards()
        state = rewards.snapshot()
        self.assertTrue(state['ready'])
        self.assertEqual([e['id'] for e in state['events']], [0, 1, 2])
        self.assertEqual(state['event_count'], 3)

    def test_free_claim_sends_choice_type_one_not_an_event_id(self):
        rewards, bridge = ready_rewards()
        rewards.claim_free_event(timeout=1)
        self.assertEqual(bridge.sent, [('master', 'fetchRpgAdventureReward', [1])])
        self.assertIn('已领取', rewards.snapshot()['messages'][0])

    def test_free_claim_requires_a_materialized_event(self):
        rewards, bridge = ready_rewards()
        rewards.events = []
        with self.assertRaises(ValueError):
            rewards.claim_free_event(timeout=.2)
        self.assertEqual(bridge.sent, [])

    def test_claim_all_loops_on_free_choice_one_until_the_list_is_empty(self):
        rewards, bridge = ready_rewards()
        remaining = [3]

        def send(role, name, params, stopped):
            bridge.sent.append((role, name, list(params)))
            if name == 'getRpgAdventureEvent':
                bridge.receiver.receive(FakeBridge._echo(name, params))
                return
            if name != 'fetchRpgAdventureReward':
                return
            remaining[0] -= 1
            bridge.receiver.receive({'functionName': 'callbackFetchRpgAdventureReward',
                                     'parameters': [None, 0, [{'eventId': remaining[0]}] if remaining[0] else [], max(0, remaining[0]-1)]})

        bridge.send = send
        self.assertEqual(rewards.claim_all_free_events(timeout=1), [1, 1, 1])
        self.assertEqual([params for _role, name, params in bridge.sent if name == 'fetchRpgAdventureReward'],
                         [[1], [1], [1]])

    def test_month_card_claim_sends_the_verified_empty_rpc(self):
        rewards, bridge = ready_rewards()
        rewards.claim_month_card(timeout=1)
        self.assertEqual(bridge.sent, [('master', 'claimMonthlyCardPack', [])])
        self.assertTrue(rewards.snapshot()['month_card']['ok'])

    def test_unconfirmed_claim_times_out_and_is_never_resent(self):
        rewards, bridge = ready_rewards()
        bridge._echo = lambda name, params: {'functionName': 'unrelated', 'parameters': []}
        with self.assertRaises(TimeoutError):
            rewards.claim_free_event(timeout=.2)
        self.assertEqual(len(bridge.sent), 1)

    def test_messages_stay_bounded_when_nobody_drains_them(self):
        rewards, _bridge = ready_rewards()
        for _ in range(40):
            rewards._note('x')
        self.assertEqual(len(rewards.messages), 20)

    def test_claims_require_a_ready_event_list(self):
        rewards = LobbyRewards()
        rewards.bridge = FakeBridge(rewards)
        with self.assertRaises(RuntimeError):
            rewards.claim_month_card(timeout=1)

    def test_stop_interrupts_a_waiting_claim_without_resending(self):
        rewards, bridge = ready_rewards()
        bridge._echo = lambda name, params: {'functionName': 'unrelated', 'parameters': []}
        threading.Timer(.1, rewards.close).start()
        with self.assertRaises(InterruptedError):
            rewards.claim_free_event(timeout=5)
        self.assertEqual(len(bridge.sent), 1)

    def test_a_bridge_failure_drops_the_link_but_keeps_the_relay_alive(self):
        # 桥在中途失败时会调 receiver.stop()：那只是「这次请求别再发」，常驻挂接
        # 要留着，下一轮 watch_lobby 自己重挂。
        rewards, bridge = ready_rewards()
        rewards.write.bridge = bridge
        bridge.close = Mock()
        rewards.stop()
        bridge.close.assert_not_called()
        self.assertFalse(rewards.stopped.is_set(), "桥报错不该关掉整个后台通道")
        self.assertIsNone(rewards.bridge)
        self.assertIsNone(rewards.write.bridge)
        rewards.receive(FakeBridge._echo('getRpgAdventureEvent', []))
        self.assertFalse(rewards.ready)

    def test_failed_close_retains_exact_bridge_until_the_owner_can_detach_it(self):
        rewards, old = ready_rewards()
        old.close = Mock(side_effect=[OSError('detach failed'), None])
        replacement = FakeBridge(rewards)
        replacement.connect = Mock()
        rewards.stop()
        with patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=123), \
                patch('macroflow.execution.lobby_rewards.AdventureBridge', return_value=replacement):
            rewards._attach_once()
            self.assertIsNone(rewards.bridge)
            replacement.connect.assert_not_called()
            old.close.assert_called_once()
            rewards._attach_once()
        self.assertIs(rewards.bridge, replacement)
        self.assertEqual(old.close.call_count, 2)
        replacement.connect.assert_called_once_with(123)
        rewards.transport_failed(old)
        self.assertIs(rewards.write.bridge, replacement)

    def test_reattach_does_not_compete_with_a_pending_native_detach(self):
        rewards, old = ready_rewards()
        closing = threading.Event()
        release = threading.Event()
        replacement = FakeBridge(rewards)
        replacement.connect = Mock()

        def close():
            closing.set()
            release.wait(2)

        old.close = Mock(side_effect=close)
        worker = threading.Thread(target=rewards.detach, args=('关闭大厅连接',), daemon=True)
        worker.start()
        try:
            self.assertTrue(closing.wait(1))
            with patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=123), \
                    patch('macroflow.execution.lobby_rewards.AdventureBridge', return_value=replacement):
                rewards._attach_once()
                replacement.connect.assert_not_called()
                old.close.assert_called_once()
                release.set()
                worker.join(1)
                rewards._attach_once()
            self.assertIs(rewards.bridge, replacement)
        finally:
            release.set()
            worker.join(1)

    def test_failure_after_the_attach_owner_checks_for_retired_links_defers_replacement(self):
        rewards, old = ready_rewards()
        old.close = Mock()
        replacement = FakeBridge(rewards)
        replacement.connect = Mock()
        close_retiring = rewards._close_retiring_bridge

        def fail_after_check():
            result = close_retiring()
            rewards.transport_failed(old)
            return result

        with patch('macroflow.execution.lobby_rewards.lobby_pid', return_value=123), \
                patch('macroflow.execution.lobby_rewards.AdventureBridge', return_value=replacement):
            with patch.object(rewards, '_close_retiring_bridge', side_effect=fail_after_check):
                rewards._attach_once()
            replacement.connect.assert_not_called()
            rewards._attach_once()

        old.close.assert_called_once()
        self.assertIs(rewards.bridge, replacement)

    def test_close_stops_the_relay(self):
        rewards = LobbyRewards()
        rewards.close()
        self.assertTrue(rewards.stopped.is_set())

    def test_an_attach_error_keeps_watching_instead_of_dying(self):
        # 线程静默退场后对象还在，调用方会一直拿到它并永远报「尚未挂接」。
        rewards = LobbyRewards()
        calls = []

        def boom():
            calls.append(1)
            if len(calls) >= 2:
                rewards.close()
            raise OSError('psutil 枚举失败')

        rewards._attach_once = boom
        rewards.watch_lobby()
        self.assertGreaterEqual(len(calls), 2)
        self.assertFalse(rewards.watching)
        self.assertIn('正在重试', rewards.snapshot()['reason'])

    def test_reattaching_clears_the_previous_failure_reason(self):
        # 重挂成功后状态不能还停在「正在重新挂接」：界面靠这句话判断要不要重登。
        rewards, _bridge = ready_rewards()
        rewards.detach('大厅连接已关闭，正在重新挂接')
        self.assertIn('重新挂接', rewards.snapshot()['reason'])
        rewards.invalidate('已重新挂接大厅，等待登录数据')
        self.assertIn('等待登录数据', rewards.snapshot()['reason'])
        self.assertFalse(rewards.snapshot()['ready'])

    def test_a_closed_bridge_is_replaced_on_the_next_look(self):
        # watch_lobby 只在 bridge 为 None 时重挂会把死桥留到关软件为止。
        rewards, bridge = ready_rewards()
        bridge.closed = True
        bridge.close = lambda: None
        self.assertTrue(rewards.dead_bridge())
        rewards.detach('大厅连接已关闭，正在重新挂接')
        self.assertIsNone(rewards.bridge)
        self.assertFalse(rewards.dead_bridge())

    def test_stale_list_from_another_refresh_does_not_confirm_a_claim(self):
        # 上一次领取迟到的回包/别的界面刷出来的列表会把 eventCount 改小，
        # 但序号没超过发送时的值，不能当成这次领取的确认。
        rewards, bridge = ready_rewards()
        def send(role, name, params, stopped):
            # 回包和本次领取无关：只把可领数改小，序号仍是发送时的值。
            bridge.sent.append((role, name, list(params)))
            rewards.event_count = 2
        bridge.send = send
        with self.assertRaises(TimeoutError):
            rewards.claim_free_event(timeout=.2)
        self.assertEqual(len(bridge.sent), 1)

    def test_frames_replayed_from_the_wire_are_accepted(self):
        rewards = LobbyRewards()
        rewards.bridge = FakeBridge(rewards)
        frame = FrameStream().feed(encode_rpc('getRpgAdventureEvent', []))[0]
        self.assertEqual(frame['functionName'], 'getRpgAdventureEvent')


if __name__ == '__main__':
    unittest.main()
