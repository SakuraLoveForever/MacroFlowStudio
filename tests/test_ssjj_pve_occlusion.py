import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from tools.probe_ssjj_pve_occlusion import OcclusionScene, load_scene


class StaticOcclusionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        positions = np.array(
            [[x, -4, -4] if corner == 0 else [x, 4, -4] if corner == 1 else [x, 0, 4]
             for x in (2, 4, 6, 8) for corner in range(3)], dtype='<f4')
        triangles = np.arange(12, dtype='<i4').reshape(4, 3)
        arrays = {}
        for name, data in [('positions', positions), ('triangles', triangles)]:
            payload = data.tobytes()
            filename = f'{name}.bin'
            (self.folder / filename).write_bytes(payload)
            arrays[name] = {'file': filename, 'shape': list(data.shape), 'dtype': data.dtype.str,
                            'sha256': hashlib.sha256(payload).hexdigest()}
        (self.folder / 'geometry.json').write_text(json.dumps({
            'format': 'SCE', 'version': 106, 'vertex_count': 12, 'triangle_count': 4,
            'arrays': arrays,
        }), encoding='utf-8')
        (self.folder / 'meshes.json').write_text(json.dumps([
            {'first_polygon': i, 'polygon_count': 1, 'contents': mask}
            for i, mask in enumerate((8, 64, 2, 1))
        ]), encoding='utf-8')

    def test_finds_first_solid_on_segment_without_counting_movement_or_camera_clips(self):
        scene = load_scene(self.folder)
        self.assertIsNone(scene.first_hit_fraction((0, 0, 0), (5, 0, 0)))
        self.assertAlmostEqual(scene.first_hit_fraction((0, 0, 0), (10, 0, 0)), .6)
        self.assertAlmostEqual(scene.first_hit_fraction((10, 0, 0), (0, 0, 0)), .2)
        self.assertIsNone(scene.first_hit_fraction((0, 0, 0), (6, 0, 0)))
        self.assertIsNone(scene.first_hit_fraction((0, 0, 0), (0, 5, 0)))

    def test_older_sce_exports_share_the_shot_collision_format(self):
        path = self.folder / 'geometry.json'
        geometry = json.loads(path.read_text(encoding='utf-8'))
        for version in (104, 105, 106):
            with self.subTest(version=version):
                geometry['version'] = version
                path.write_text(json.dumps(geometry), encoding='utf-8')
                scene = load_scene(self.folder)
                self.assertAlmostEqual(scene.first_hit_fraction((0, 0, 0), (10, 0, 0)), .6)

    def test_navigation_only_geometry_is_not_used_as_shot_collision(self):
        path = self.folder / 'geometry.json'
        geometry = json.loads(path.read_text(encoding='utf-8'))
        geometry['format'] = 'IBSP_BRUSH_SURFACES'
        path.write_text(json.dumps(geometry), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'SCE'):
            load_scene(self.folder)

    def test_spatial_batches_match_unpruned_exact_queries(self):
        rng = np.random.default_rng(1947)
        triangles = rng.uniform(-100, 100, (1800, 1, 3)) + rng.uniform(-5, 5, (1800, 3, 3))
        scene = OcclusionScene(triangles)
        unpruned = OcclusionScene(triangles)
        unpruned.groups = [np.arange(len(triangles))]
        unpruned.group_low = triangles.min(axis=(0, 1))[None, :]
        unpruned.group_high = triangles.max(axis=(0, 1))[None, :]
        rays = list(rng.uniform(-120, 120, (100, 2, 3)))
        rays += [(np.zeros(3), np.eye(3)[axis] * sign * 120)
                 for axis in range(3) for sign in (-1, 1)]
        for origin, target in rays:
            expected = unpruned.first_hit_fraction(origin, target)
            actual = scene.first_hit_fraction(origin, target)
            if expected is None:
                self.assertIsNone(actual)
            else:
                self.assertAlmostEqual(actual, expected)

    def test_rejects_nonfinite_or_empty_segment(self):
        scene = load_scene(self.folder)
        for target in ((0, 0, 0), (float('nan'), 0, 0)):
            with self.subTest(target=target), self.assertRaises(ValueError):
                scene.first_hit_fraction((0, 0, 0), target)

    def test_rejects_modified_collision_asset(self):
        path = self.folder / 'positions.bin'
        payload = path.read_bytes()
        path.write_bytes(bytes([payload[0] ^ 1]) + payload[1:])
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            load_scene(self.folder)
