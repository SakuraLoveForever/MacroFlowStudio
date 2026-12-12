from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.execution.mojin_route import (
    MOJIN_ROUTE_PATH, load_mojin_route, mojin_map,
    save_mojin_route, resolve_mojin_surface,
)


PLATFORM = (6090.91, 5549.29, 1325.97)


class MojinRouteTests(unittest.TestCase):
    def test_minimap_uses_verified_xy_axes_and_is_invertible(self):
        chart = mojin_map()
        self.assertEqual(chart.size, (550, 550))
        self.assertEqual(chart.project((*chart.world_min, 0)), (0, 523))
        self.assertEqual(chart.project((*chart.world_max, 0)), (550, 28))
        self.assertIsNone(chart.unproject((85, 15)))
        for observed_xy in ((6090.91, 5549.29), (8205.97, 8940.22)):
            world_xy = chart.unproject(chart.project((*observed_xy, 1325.97)))
            for measured, expected in zip(world_xy, observed_xy, strict=True):
                self.assertAlmostEqual(measured, expected, places=6)

    def test_missing_route_is_empty_and_save_roundtrips_order(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / MOJIN_ROUTE_PATH.name
            self.assertIsNone(load_mojin_route(path))
            points = ((8205.97, 8940.22, 746.85), PLATFORM)
            save_mojin_route(points, path)
            self.assertEqual(load_mojin_route(path), points)
            save_mojin_route(points[-1:], path)
            self.assertEqual(load_mojin_route(path), points[-1:])

    def test_failed_or_invalid_saves_preserve_the_previous_route(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / MOJIN_ROUTE_PATH.name
            save_mojin_route((PLATFORM,), path)
            raw = path.read_bytes()
            with self.assertRaises(ValueError):
                save_mojin_route(((100, 200, float('nan')),), path)
            with patch.object(storage.os, 'replace', side_effect=OSError('试验写入故障')):
                with self.assertRaises(OSError):
                    save_mojin_route(((8205.97, 8940.22, 746.85),), path)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_corrupt_wrong_map_and_out_of_bounds_routes_are_rejected(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / MOJIN_ROUTE_PATH.name
            save_mojin_route((PLATFORM,), path)
            correct = path.read_text(encoding='utf-8')
            for bad in ('{', correct.replace('109000', '1'), correct.replace('6090.91', '10'),
                        correct.replace('1325.97', 'true')):
                with self.subTest(bad=bad):
                    path.write_text(bad, encoding='utf-8')
                    with self.assertRaises(ValueError):
                        load_mojin_route(path)

    def test_offline_query_reads_stacked_floors_and_excludes_the_roof(self):
        from tools.ssjj_mojin_dodge import DodgePlanner

        planner = DodgePlanner.open(storage.BASE_DIR)
        if planner is None:
            self.skipTest('本地摸金导航资源未准备')
        planner.close()
        ground, platform = resolve_mojin_surface(PLATFORM[:2])
        self.assertEqual(ground[:2], PLATFORM[:2])
        self.assertAlmostEqual(ground[2], 746.55, delta=1)
        self.assertAlmostEqual(platform[2], PLATFORM[2], delta=1)
        self.assertEqual(resolve_mojin_surface((400, 240)), ())
