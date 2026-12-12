import unittest

from macroflow.execution.ssjj_rift_catalog import STAGES
from macroflow.execution.ssjj_rift_maps import load_rift_map


class RiftMapTests(unittest.TestCase):
    def test_all_stages_have_calibrated_maps_and_distinct_reference_states(self):
        maps = {stage.map_id: load_rift_map(stage.map_id) for stage in STAGES}
        self.assertEqual(len(maps), 12)
        self.assertIsNone(load_rift_map(999999))
        self.assertEqual(maps[121105].reference_kind, 'archive')
        self.assertTrue(maps[121105].reference_segments)
        self.assertEqual(maps[121106].reference_kind, 'blocked')
        self.assertEqual(maps[121106].reference_segments, ())
        self.assertIsNotNone(maps[121106].reference_target)
        self.assertEqual(maps[126005].reference_drop_height, 2869)
        self.assertTrue(maps[126005].reference_crossing)
        self.assertEqual(sum(rift_map.reference_kind == 'plan' for rift_map in maps.values()), 10)
        for map_id, rift_map in maps.items():
            with self.subTest(map_id=map_id):
                self.assertEqual(rift_map.size, (550, 550))
                self.assertTrue(rift_map.image_path.name.startswith(f'{map_id}-'))
                self.assertEqual(rift_map.image_path.suffix, '.png')
                for segment in (*rift_map.reference_segments, rift_map.reference_crossing):
                    for point in segment:
                        x, y = rift_map.project(point)
                        self.assertTrue(0 <= x <= 550 and 0 <= y <= 550, (point, x, y))

    def test_projection_uses_game_margins_and_y_up_coordinates(self):
        rift_map = load_rift_map(126002)
        x, y = rift_map.project((4859, 5506, 105.66))
        self.assertAlmostEqual(x, 475.229392, places=6)
        self.assertAlmostEqual(y, 178.063020, places=6)
        self.assertEqual(rift_map.project((4859, 5506, 2500)), (x, y))
        self.assertLess(rift_map.project((4859, 5516, 105.66))[1], y)
