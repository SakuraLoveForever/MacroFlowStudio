import hashlib
import json
from pathlib import Path
import struct
import random
import tempfile
import unittest

import numpy as np

from tools import prepare_ssjj_bsp_navigation as bsp


def collision(boxes):
    data = {'format': 'IBSP', 'version': 46, 'planes': [], 'brush_sides': [], 'brushes': [],
            'shaders': [], 'models': [{'min': [-100, -100, -100], 'max': [3000, 3000, 3000],
                                     'first_brush': 0, 'brush_count': len(boxes),
                                     'first_surface': 0, 'surface_count': 0}], 'entities': []}
    for low, high, contents in boxes:
        shader = len(data['shaders'])
        data['shaders'].append({'name': f'shader{shader}', 'contents': contents, 'surface_flags': 0})
        first = len(data['brush_sides'])
        for axis in range(3):
            for sign, distance in ((1, high[axis]), (-1, -low[axis])):
                plane = [0, 0, 0, distance]
                plane[axis] = sign
                data['brush_sides'].append([len(data['planes']), shader])
                data['planes'].append(plane)
        data['brushes'].append({'first_side': first, 'side_count': 6,
                                'shader_index': shader, 'contents': contents})
    return data


class BspNavigationTests(unittest.TestCase):
    def measure_surface(self, result):
        vertices = result['positions'].astype(float)
        a, b, c = (vertices[result['triangles'][:, index]] for index in range(3))
        area = np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2
        volume = np.einsum('ij,ij->i', a, np.cross(b, c)).sum() / 6
        return area, volume

    def axis_box_union(self, boxes):
        axes = [sorted({value[axis] for low, high, _ in boxes for value in (low, high)}) for axis in range(3)]
        occupied = set()
        for x in range(len(axes[0]) - 1):
            for y in range(len(axes[1]) - 1):
                for z in range(len(axes[2]) - 1):
                    center = [(axes[a][i] + axes[a][i + 1]) / 2 for a, i in enumerate((x, y, z))]
                    if any(all(lo <= coordinate <= hi for lo, coordinate, hi in zip(low, center, high))
                           for low, high, _ in boxes):
                        occupied.add((x, y, z))
        area = volume = 0
        for cell in occupied:
            lengths = [axes[axis][index + 1] - axes[axis][index] for axis, index in enumerate(cell)]
            volume += lengths[0] * lengths[1] * lengths[2]
            for axis in range(3):
                face_area = lengths[(axis + 1) % 3] * lengths[(axis + 2) % 3]
                for sign in (-1, 1):
                    neighbor = tuple(index + (sign if dimension == axis else 0)
                                     for dimension, index in enumerate(cell))
                    if neighbor not in occupied:
                        area += face_area
        return area, volume

    def test_coplanar_overlapping_boxes_have_exact_union_area_and_volume(self):
        for height in (0, 100):
            boxes = [([0, 0, height], [100, 100, height + 100], 1),
                     ([50, 0, height], [150, 100, height + 100], 1)]
            for ordered in (boxes, list(reversed(boxes))):
                with self.subTest(height=height, first=ordered[0][0]):
                    area, volume = self.measure_surface(bsp.convert_collision(collision(ordered)))
                    self.assertAlmostEqual(area, 80000, places=6)
                    self.assertAlmostEqual(volume, 1500000, places=6)

    def test_small_random_axis_box_unions_match_partition_area_and_volume(self):
        generator = random.Random(20261116)
        cases = [([([0, 0, 0], [100, 100, 100], 1)] * 2),
                 [([0, 0, 0], [100, 100, 100], 1), ([25, 25, 25], [75, 75, 75], 1)]]
        for _ in range(12):
            boxes = []
            for _ in range(generator.randint(2, 4)):
                low = [generator.randint(0, 3) * 25 for _ in range(3)]
                high = [coordinate + generator.randint(1, 4) * 25 for coordinate in low]
                boxes.append((low, high, 1))
            cases.append(boxes)
        for index, boxes in enumerate(cases):
            with self.subTest(case=index):
                expected_area, expected_volume = self.axis_box_union(boxes)
                area, volume = self.measure_surface(bsp.convert_collision(collision(boxes)))
                self.assertAlmostEqual(area, expected_area, places=6)
                self.assertAlmostEqual(volume, expected_volume, places=6)

    def test_box_has_closed_outward_surface_and_preserves_contents(self):
        data = collision([([0, 0, 0], [1000, 1000, 1000], 65537)])
        result = bsp.convert_collision(data)
        vertices, triangles = result['positions'], result['triangles']
        self.assertEqual(len(triangles), 12)
        self.assertEqual(result['meshes'][0]['contents'], 65537)
        center = np.array([500, 500, 500])
        edges = {}
        for triangle in triangles:
            a, b, c = vertices[triangle].astype(float)
            self.assertGreater(np.dot(np.cross(b - a, c - a), (a + b + c) / 3 - center), 0)
            for x, y in zip(triangle, np.roll(triangle, -1)):
                key = tuple(sorted((int(x), int(y))))
                edges[key] = edges.get(key, 0) + 1
        self.assertTrue(all(count == 2 for count in edges.values()))

    def test_sloped_plane_and_adjacent_union_do_not_create_internal_faces(self):
        data = collision([([0, 0, 0], [1000, 1000, 1000], 1)])
        data['planes'][4] = [-.5, 0, 1, 500]
        result = bsp.convert_collision(data)
        positions = result['positions']
        self.assertTrue(np.all(positions[:, 2] <= .5 * positions[:, 0] + 500 + .001))
        self.assertTrue(np.any(np.isclose(positions[:, 2], .5 * positions[:, 0] + 500)))
        adjacent = collision([([0, 0, 0], [1000, 1000, 1000], 1),
                              ([1000, 0, 0], [2000, 1000, 1000], 1)])
        result = bsp.convert_collision(adjacent)
        self.assertEqual(len(result['triangles']), 20)
        for triangle in result['triangles']:
            self.assertFalse(np.all(result['positions'][triangle, 0] == 1000))

    def test_non_player_solids_camera_clips_and_submodels_are_excluded(self):
        data = collision([([0, 0, 0], [1000, 1000, 1000], 1),
                          ([0, 0, 1100], [1000, 1000, 1200], 32),
                          ([0, 0, 1300], [1000, 1000, 1400], 65),
                          ([0, 0, 1500], [1000, 1000, 1600], 1)])
        data['models'][0]['brush_count'] = 3
        data['models'].append({'min': [0, 0, 1500], 'max': [1000, 1000, 1600],
                               'first_brush': 3, 'brush_count': 1, 'first_surface': 0, 'surface_count': 0})
        result = bsp.convert_collision(data)
        self.assertEqual(len(result['triangles']), 12)
        self.assertEqual(len(result['meshes']), 1)
        self.assertLessEqual(result['positions'][:, 2].max(), 1000)

    def test_overlap_keeps_union_boundary_and_nondegenerate_triangles(self):
        data = collision([([0, 0, 0], [1000, 1000, 1000], 1),
                          ([500, 250, 250], [1500, 1250, 1250], 1)])
        result = bsp.convert_collision(data)
        for triangle in result['triangles']:
            a, b, c = result['positions'][triangle].astype(float)
            normal = np.cross(b - a, c - a)
            self.assertGreater(np.linalg.norm(normal), 0)
            probe = (a + b + c) / 3 + normal / np.linalg.norm(normal) * .001
            for low, high in ((np.array([0, 0, 0]), np.array([1000, 1000, 1000])),
                              (np.array([500, 250, 250]), np.array([1500, 1250, 1250]))):
                self.assertFalse(np.all(probe > low) and np.all(probe < high))

    def test_incomplete_and_invalid_brushes_raise_instead_of_fabricating_caps(self):
        for change in ('missing_plane', 'zero_normal', 'bad_side'):
            with self.subTest(change=change):
                data = collision([([0, 0, 0], [1000, 1000, 1000], 1)])
                if change == 'missing_plane':
                    data['brushes'][0]['side_count'] = 5
                elif change == 'zero_normal':
                    data['planes'][0][:3] = [0, 0, 0]
                else:
                    data['brush_sides'][0][0] = 10000
                with self.assertRaises(ValueError):
                    bsp.convert_collision(data)

    def test_world_brush_unreferenced_by_leaf_collision_is_excluded(self):
        data = collision([([0, 0, 0], [1000, 1000, 1000], 1),
                          ([1500, 0, 0], [2500, 1000, 1000], 1)])
        result = bsp.convert_collision(data, active_brushes={0})
        self.assertEqual(result['player_brush_count'], 1)
        self.assertEqual(len(result['triangles']), 12)
        self.assertLessEqual(result['positions'][:, 0].max(), 1000)

    def test_preparation_preserves_originals_and_verifies_source_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = bytearray(b'IBSP' + struct.pack('<i', 46) + struct.pack('<34i', *([144, 0] * 17)))
            struct.pack_into('<2i', raw, 8 + 6 * 8, 144, 4)
            raw.extend(struct.pack('<i', 0))
            data = collision([([0, 0, 0], [1000, 1000, 1000], 1)])
            collision_bytes = json.dumps(data).encode()
            metadata = {'bundle': 'maps/map1', 'cache_hash': 'abc',
                        'raw_sha256': hashlib.sha256(raw).hexdigest(),
                        'collision': {'sha256': hashlib.sha256(collision_bytes).hexdigest()}}
            (root / 'model.bsp.raw').write_bytes(raw)
            (root / 'collision.json').write_bytes(collision_bytes)
            (root / 'metadata.json').write_text(json.dumps(metadata), encoding='utf-8')
            originals = {path.name: path.read_bytes() for path in root.iterdir()}
            result = bsp.prepare_navigation(root)
            destination = root / 'navigation'
            geometry = json.loads((destination / 'geometry.json').read_text())
            self.assertEqual(geometry['format'], 'IBSP_BRUSH_SURFACES')
            self.assertEqual(geometry['version'], 1)
            self.assertEqual(geometry['triangle_winding'], 'outward_ccw')
            self.assertEqual(geometry['triangle_count'], 12)
            for spec in geometry['arrays'].values():
                self.assertEqual(hashlib.sha256((destination / spec['file']).read_bytes()).hexdigest(), spec['sha256'])
            for name, payload in originals.items():
                self.assertEqual((root / name).read_bytes(), payload)
            with self.assertRaisesRegex(ValueError, 'original export'):
                bsp.prepare_navigation(root, root)
            sce = root / 'existing-sce'
            sce.mkdir()
            (sce / 'geometry.json').write_text('{"format":"SCE"}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'different geometry format'):
                bsp.prepare_navigation(root, sce)
            before = {path.name: path.read_bytes() for path in destination.iterdir()}
            (root / 'collision.json').write_bytes(collision_bytes + b' ')
            with self.assertRaisesRegex(ValueError, 'hash'):
                bsp.prepare_navigation(root)
            self.assertEqual(before, {path.name: path.read_bytes() for path in destination.iterdir()})
            self.assertEqual(result['triangle_count'], 12)
            (root / 'collision.json').write_bytes(collision_bytes)
            (root / 'model.bsp.raw').write_bytes(raw + b'changed')
            with self.assertRaisesRegex(ValueError, 'hash'):
                bsp.prepare_navigation(root)

    def test_player_collision_patches_require_a_separate_converter(self):
        data = collision([([0, 0, 0], [1000, 1000, 1000], 1)])
        data['models'][0]['surface_count'] = 1
        raw = bytearray(b'IBSP' + struct.pack('<i', 46) + struct.pack('<34i', *([144, 0] * 17)))
        struct.pack_into('<2i', raw, 8 + 13 * 8, 144, 104)
        raw.extend(struct.pack('<3i', 0, 0, 2) + bytes(92))
        with self.assertRaisesRegex(ValueError, 'curved-surface'):
            bsp._check_patches(raw, data)
