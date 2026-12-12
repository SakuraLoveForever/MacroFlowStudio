from dataclasses import replace
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tools import ssjj_mojin_growth as growth


class SnapshotChanged(RuntimeError):
    pass


class GrowthTests(unittest.TestCase):
    def setUp(self):
        self.state = growth.GrowthState(7, False, True, 5800, (6, 0), (9, 3), (3000, 2000))
        self.opened = replace(self.state, panel_id=8, visible=True, user_closed=False)
        self.wait = Mock()
        self.allowed = Mock(return_value=True)

    def try_upgrade(self, *frames):
        read = Mock(side_effect=frames)
        with patch.object(growth, 'send_key') as send:
            result = growth.try_upgrade(read, self.allowed, self.wait)
        return result, send.call_args_list

    def test_key_one_has_priority_and_automatic_panel_close_needs_no_p(self):
        upgraded = replace(self.opened, visible=False, user_closed=True, gold=2800, levels=(7, 0))
        result, keys = self.try_upgrade(self.state, self.opened, upgraded)
        self.assertEqual(result, (1, 7))
        self.assertEqual(keys, [call(80, True), call(80, False), call(49, True), call(49, False)])
        self.assertEqual(self.allowed.call_args_list[0], call(False))
        self.assertIn(call(True), self.allowed.call_args_list)

    def test_key_two_waits_until_damage_is_maximum(self):
        affordable_only_for_hp = replace(self.state, gold=2500)
        self.assertEqual(self.try_upgrade(affordable_only_for_hp), (None, []))
        max_damage = replace(affordable_only_for_hp, levels=(9, 0), need_golds=(-1, 2000))
        opened = replace(max_damage, panel_id=8, visible=True, user_closed=False)
        upgraded = replace(opened, visible=False, user_closed=True, levels=(9, 1), gold=500)
        result, keys = self.try_upgrade(max_damage, opened, upgraded)
        self.assertEqual(result, (2, 1))
        self.assertEqual(keys, [call(80, True), call(80, False), call(50, True), call(50, False)])

    def test_respects_manual_panel_and_refuses_different_panel_id(self):
        self.assertEqual(self.try_upgrade(self.opened), (None, []))
        wrong = replace(self.opened, panel_id=9)
        self.assertEqual(self.try_upgrade(self.state, wrong), (None, [call(80, True), call(80, False)]))

    def test_verified_own_panel_is_closed_if_purchase_no_longer_affordable(self):
        opened = replace(self.opened, gold=2800)
        result, keys = self.try_upgrade(self.state, opened, opened)
        self.assertIsNone(result)
        self.assertEqual(keys, [call(80, True), call(80, False), call(80, True), call(80, False)])

    def test_transient_last_sample_still_checks_verified_panel_for_cleanup(self):
        with patch.object(growth, 'monotonic', side_effect=(0, 0, 0, 0, 2)):
            result, keys = self.try_upgrade(self.state, self.opened, None, self.opened)
        self.assertIsNone(result)
        self.assertEqual(keys, [call(80, True), call(80, False), call(49, True), call(49, False),
                                call(80, True), call(80, False)])

    def test_stop_during_press_releases_key_without_sending_another(self):
        self.wait.side_effect = InterruptedError
        with patch.object(growth, 'send_key') as send:
            with self.assertRaises(InterruptedError):
                growth.try_upgrade(lambda: self.state, self.allowed, self.wait)
        self.assertEqual(send.call_args_list, [call(80, True), call(80, False)])


class GrowthReaderTests(unittest.TestCase):
    def setUp(self):
        self.reader = Mock(contexts=1)
        self.reader.static.return_value = 100
        self.reader.fields.return_value = {'_sharedInstance': 8}
        fields = {'levels': 16, 'maxLevels': 24, 'needGolds': 32, 'growthPanelVisible': 40,
                  'panelId': 44, 'userClosedPanel': 48, 'gold': 52}
        self.reader.field.side_effect = lambda obj, name: obj + fields[name]
        self.reader.map_id.return_value = 109000
        self.pointers = {108: 200, 316: 400, 324: 500, 332: 600, 424: 4, 524: 4, 624: 4}
        self.reader.ptr.side_effect = lambda address: self.pointers[address]
        self.data = {(340, 1): b'\x00', (344, 4): struct.pack('<i', 7), (348, 1): b'\x01',
                     (352, 4): struct.pack('<i', 5800), (432, 16): struct.pack('<4i', 0, 6, 0, 0),
                     (532, 16): struct.pack('<4i', 0, 9, 3, 0), (632, 16): struct.pack('<4i', 0, 3000, 2000, 0)}
        self.reader.read.side_effect = lambda address, size: self.data[address, size]
        self.pve = SimpleNamespace(SnapshotChanged=SnapshotChanged,
                                   context_entities=Mock(return_value=([201], Mock())),
                                   component_map=Mock(return_value={'MoJin2026Component': 300}))

    def test_reads_one_based_damage_and_hp_entries(self):
        self.assertEqual(growth.read_growth(self.reader, self.pve),
                         growth.GrowthState(7, False, True, 5800, (6, 0), (9, 3), (3000, 2000)))
        self.pve.context_entities.assert_called_once_with(self.reader, 200, 'gameRule')

    def test_accepts_negative_cost_sentinel_only_for_capped_skill(self):
        self.data[432, 16] = struct.pack('<4i', 0, 9, 0, 0)
        self.data[632, 16] = struct.pack('<4i', 0, -1, 2000, 0)
        state = growth.read_growth(self.reader, self.pve)
        self.assertEqual((state.levels, state.need_golds), ((9, 0), (-1, 2000)))
        self.data[432, 16] = struct.pack('<4i', 0, 8, 0, 0)
        with self.assertRaises(SnapshotChanged):
            growth.read_growth(self.reader, self.pve)

    def test_rejects_wrong_array_size_and_inconsistent_purchase(self):
        self.pointers[524] = 5
        with self.assertRaises(SnapshotChanged):
            growth.read_growth(self.reader, self.pve)
        self.pointers[524] = 4

        def read(address, size):
            original = self.data[address, size]
            if address == 352:
                self.data[352, 4] = struct.pack('<i', 2800)
            return original

        self.reader.read.side_effect = read
        with self.assertRaises(SnapshotChanged):
            growth.read_growth(self.reader, self.pve)
