from types import SimpleNamespace
from unittest import TestCase

from macroflow.execution.ssjj_rift_battle_state import read_battle_state


class RiftBattleStateTests(TestCase):
    def test_validates_each_measurement_independently(self):
        for reported, expected in [
            ((299.999, 1), (299.999, 1)),
            ((None, 2), (None, 2)),
            ((300, None), (300, None)),
            ((0, 0), (0, None)),
            ((float('nan'), True), (None, None)),
        ]:
            with self.subTest(reported=reported):
                reader = SimpleNamespace(read_rift_battle_state=lambda: (126001, reported))
                self.assertEqual(read_battle_state(reader, 126001), expected)

    def test_rejects_a_state_from_a_different_map(self):
        reader = SimpleNamespace(read_rift_battle_state=lambda: (126002, (299, 1)))
        with self.assertRaisesRegex(RuntimeError, '地图已变化'):
            read_battle_state(reader, 126001)
