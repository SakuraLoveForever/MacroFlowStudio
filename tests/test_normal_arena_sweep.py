"""普通角斗场协议扫荡：只验证组包、次数约束与状态捕获，不接触游戏。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.execution.normal_arena_sweep import (
    ARENA_RAID_TYPE, FLOORS, NormalArenaSweep, floor_by_id,
)


def user(used=0):
    return {'uid': 1, 'lv': 100, 'vipExpireTimestamp': 0, 'challengeNumRecord': {},
            'raidNumRecord': {str(ARENA_RAID_TYPE): used}}


class NormalArenaTests(unittest.TestCase):
    def client(self, used=0, *, floor=34011):
        client = NormalArenaSweep(timeout=.001)
        client.bridge = SimpleNamespace(session=object(), pid=4321, master_socket='master', send=Mock())
        client.user = user(used)
        client.receive({'functionName': 'callBackGetRpgArenaInfo', 'parameters': [{
            'userId': 1, 'raceType': 18901, 'currentDifficultId': floor, 'challengeNum': 0}]})
        client.refresh = Mock()
        return client

    def test_catalog_covers_the_ten_configured_floors(self):
        self.assertEqual(tuple(FLOORS), tuple(range(34011, 34102, 10)))
        self.assertTrue(all(floor['raid_type'] == ARENA_RAID_TYPE for floor in FLOORS.values()))
        self.assertTrue(all(floor['floor'] == index + 1 for index, floor in enumerate(FLOORS.values())))

    def test_sweep_serializes_difficulty_multiplier_and_count(self):
        client = self.client(floor=34021)
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackRaidRpgBattleField',
            'parameters': [ARENA_RAID_TYPE, 3, 0, 0, 0, 0, 0, 0, []]})
        self.assertEqual(client.sweep(3, floor=34021), 3)
        self.assertEqual(client.bridge.send.call_args.args[:3],
                         ('master', 'raidRpgBattleField', [34021, 1, 3]))
        self.assertFalse(client.unknown)

    def test_count_is_capped_by_server_quota_and_raid_limit(self):
        client = self.client(used=8)
        self.assertEqual(client.remaining(), 2)
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackRaidRpgBattleField',
            'parameters': [ARENA_RAID_TYPE, 10, 0, 0, 0, 0, 0, 0, []]})
        with self.assertRaises(TimeoutError):
            client.sweep(5, floor=34011)  # 回执次数不符，不能当作已扫荡
        self.assertEqual(client.bridge.send.call_args.args[2][2], 2)
        self.assertTrue(client.unknown)

    def test_exhausted_quota_stops_before_sending(self):
        client = self.client(used=10)
        with self.assertRaises(RuntimeError):
            client.sweep(1, floor=34011)
        client.bridge.send.assert_not_called()

    def test_sweep_auto_uses_the_server_floor_independently_of_the_used_count(self):
        client = self.client(used=3, floor=34071)
        self.assertEqual(client.current_floor()['id'], 34071)
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackRaidRpgBattleField',
            'parameters': [ARENA_RAID_TYPE, 1, 0, 0, 0, 0, 0, 0, []]})
        self.assertEqual(client.sweep_auto(1), (34071, 1))
        client.bridge.send.assert_called_once()

    def test_sweep_auto_timeout_keeps_unknown_and_does_not_probe_other_floors(self):
        client = self.client(used=3, floor=34041)
        client.bridge.send.side_effect = TimeoutError('no ack')
        with self.assertRaisesRegex(TimeoutError, '结果未知'):
            client.sweep_auto(1)
        self.assertEqual(client.bridge.send.call_args.args[2], [34041, 1, 1])
        client.bridge.send.assert_called_once()
        self.assertTrue(client.unknown)
        with self.assertRaisesRegex(RuntimeError, '上次扫荡结果未知'):
            client.sweep_auto(1)
        client.bridge.send.assert_called_once()

    def test_explicit_start_does_not_probe_subsequent_floors(self):
        client = self.client(used=3, floor=34051)
        client.bridge.send.side_effect = TimeoutError('no ack')
        with self.assertRaises(TimeoutError):
            client.sweep_auto(1, start=34051)
        self.assertEqual(client.bridge.send.call_args.args[2], [34051, 1, 1])
        client.bridge.send.assert_called_once()
        self.assertTrue(client.unknown)

    def test_daily_completion_does_not_send_another_request(self):
        client = self.client(used=9, floor=34101)
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackRaidRpgBattleField',
            'parameters': [ARENA_RAID_TYPE, 1, 0, 0, 0, 0, 0, 0, []]})
        self.assertEqual(client.sweep_progress(), [(34101, 1)])
        self.assertEqual(client.used_raids(), 10)
        client.bridge.send.assert_called_once()

    def test_already_exhausted_progress_completes_without_sending(self):
        client = self.client(used=10)
        self.assertEqual(client.sweep_progress(), [])
        client.bridge.send.assert_not_called()

    def test_unknown_floor_and_out_of_range_count_are_rejected(self):
        client = self.client()
        with self.assertRaises(ValueError):
            floor_by_id(34111)
        with self.assertRaises(ValueError):
            client.sweep(0, floor=34011)
        with self.assertRaises(ValueError):
            client.sweep(11, floor=34011)
        with self.assertRaises(ValueError):
            client.sweep(1, floor=34711)
        client.bridge.send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
