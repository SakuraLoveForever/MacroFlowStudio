"""Convert verified IBSP world-brush collision into explicit navigation surfaces.

Planes bound a solid with n.dot(x) <= distance. Render meshes and dynamic
submodels are never used to infer static collision. Outputs use their own format.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile

import numpy as np


PLAYER_CLIP = 1 | 8 | 65536
CAMERA_CLIP = 64
EPSILON = 1e-5
EXPOSURE_PROBE = 1e-4


def _clip(polygon, normal, distance):
    if len(polygon) < 3:
        return np.empty((0, 3))
    signed = polygon @ normal - distance
    inside = signed <= EPSILON
    if inside.all():
        return polygon
    if not inside.any():
        return np.empty((0, 3))
    result = []
    for index, point in enumerate(polygon):
        previous = index - 1
        if inside[index] != inside[previous]:
            fraction = signed[previous] / (signed[previous] - signed[index])
            result.append(polygon[previous] + fraction * (point - polygon[previous]))
        if inside[index]:
            result.append(point)
    clean = []
    for point in result:
        if not clean or np.linalg.norm(point - clean[-1]) > EPSILON:
            clean.append(point)
    if len(clean) > 1 and np.linalg.norm(clean[0] - clean[-1]) <= EPSILON:
        clean.pop()
    return np.asarray(clean) if len(clean) >= 3 else np.empty((0, 3))


def _area(polygon):
    if len(polygon) < 3:
        return 0
    return np.linalg.norm(np.cross(polygon[1:-1] - polygon[0], polygon[2:] - polygon[0]).sum(axis=0)) / 2


def _brush_faces(planes, low, high, index):
    center = (low + high) / 2
    extent = max(1, np.linalg.norm(high - low)) * 4
    faces = []
    for normal, distance in zip(planes[:, :3], planes[:, 3]):
        axis = np.eye(3)[np.argmin(np.abs(normal))]
        u = np.cross(axis, normal)
        u /= np.linalg.norm(u)
        v = np.cross(normal, u)
        origin = center - (center @ normal - distance) * normal
        polygon = origin + extent * np.array([-u - v, u - v, u + v, -u + v])
        for clip_plane in planes:
            polygon = _clip(polygon, clip_plane[:3], clip_plane[3])
            if not len(polygon):
                break
        if _area(polygon) <= EPSILON:
            continue
        local = polygon - origin
        if np.any(np.abs(local @ u) >= extent - EPSILON) or np.any(np.abs(local @ v) >= extent - EPSILON):
            raise ValueError(f'brush {index} is unbounded or incomplete')
        faces.append((polygon, normal))
    volume = sum(np.dot(polygon[0] - center,
                        np.cross(polygon[1:-1] - center, polygon[2:] - center).sum(axis=0)) / 6
                 for polygon, _ in faces)
    if len(faces) < 4 or not np.isfinite(volume) or volume <= EPSILON:
        raise ValueError(f'brush {index} has no closed positive-volume solid')
    return faces


def _subtract(polygon, normal, planes, *, keep_coplanar):
    coplanar = (np.linalg.norm(planes[:, :3] - normal, axis=1) <= EPSILON) & np.all(
        np.abs(polygon @ planes[:, :3].T - planes[:, 3]) <= EPSILON, axis=0)
    if keep_coplanar and coplanar.any():
        return [polygon]
    distances = planes[:, 3] - planes[:, :3] @ (normal * EXPOSURE_PROBE)
    distances[coplanar] = planes[coplanar, 3]
    signed = polygon @ planes[:, :3].T - distances
    if np.any(np.all(signed > EPSILON, axis=0)):
        return [polygon]
    if np.all(signed <= EPSILON):
        return []
    outside = []
    remaining = polygon
    for index, (plane, distance) in enumerate(zip(planes[:, :3], distances)):
        if not coplanar[index]:
            piece = _clip(remaining, -plane, -distance)
            if _area(piece) > EPSILON:
                outside.append(piece)
        remaining = _clip(remaining, plane, distance)
        if not len(remaining):
            break
    return outside


def convert_collision(data, *, active_brushes=None):
    """Return the exposed union surfaces of static world-model player brushes."""
    if data.get('format') != 'IBSP' or data.get('version') not in (1, 2, 46):
        raise ValueError('expected verified IBSP collision data')
    models = data.get('models')
    if not isinstance(models, list) or not models:
        raise ValueError('IBSP collision has no world model')
    world = models[0]
    low, high = np.asarray(world['min'], dtype=float), np.asarray(world['max'], dtype=float)
    if low.shape != (3,) or high.shape != (3,) or not np.isfinite([low, high]).all() or not np.all(low < high):
        raise ValueError('invalid world-model bounds')
    planes = np.asarray(data['planes'], dtype=float)
    if planes.ndim != 2 or planes.shape[1] != 4 or not np.isfinite(planes).all():
        raise ValueError('invalid IBSP planes')
    brushes, sides, shaders = data['brushes'], data['brush_sides'], data['shaders']
    first, count = world['first_brush'], world['brush_count']
    if type(first) is not int or type(count) is not int or first < 0 or count < 1 or first + count > len(brushes):
        raise ValueError('invalid world-model brush range')
    solids = []
    for index in range(first, first + count):
        if active_brushes is not None and index not in active_brushes:
            continue
        brush = brushes[index]
        shader = brush['shader_index']
        if type(shader) is not int or not 0 <= shader < len(shaders) or brush['contents'] != shaders[shader]['contents']:
            raise ValueError(f'brush {index} has an invalid shader or contents')
        contents = brush['contents']
        if type(contents) is not int:
            raise ValueError(f'brush {index} has invalid contents')
        if not contents & PLAYER_CLIP or contents & CAMERA_CLIP:
            continue
        start, length = brush['first_side'], brush['side_count']
        if type(start) is not int or type(length) is not int or start < 0 or length < 4 or start + length > len(sides):
            raise ValueError(f'brush {index} has an invalid side range')
        selected = []
        for side in sides[start:start + length]:
            if (len(side) != 2 or any(type(value) is not int for value in side)
                    or not 0 <= side[0] < len(planes) or not 0 <= side[1] < len(shaders)):
                raise ValueError(f'brush {index} has an invalid side index')
            plane = planes[side[0]]
            magnitude = np.linalg.norm(plane[:3])
            if magnitude <= EPSILON:
                raise ValueError(f'brush {index} has a zero plane normal')
            selected.append(plane / magnitude)
        normalized = np.unique(np.round(selected, 10), axis=0)
        faces = _brush_faces(normalized, low, high, index)
        vertices = np.concatenate([polygon for polygon, _ in faces])
        solids.append({'index': index, 'contents': contents, 'shader': shader, 'planes': normalized,
                       'faces': faces, 'low': vertices.min(axis=0), 'high': vertices.max(axis=0)})
    if not solids:
        raise ValueError('world model contains no static player collision brushes')
    lows = np.array([solid['low'] for solid in solids])
    highs = np.array([solid['high'] for solid in solids])
    positions, triangles, meshes = [], [], []
    discarded_degenerate_triangles = 0
    vertex_index, seen_triangles = {}, set()
    for solid_number, solid in enumerate(solids):
        start = len(triangles)
        for polygon, normal in solid['faces']:
            pieces = [polygon]
            candidates = np.flatnonzero(np.all(lows <= polygon.max(axis=0) + EPSILON, axis=1)
                                       & np.all(highs >= polygon.min(axis=0) - EPSILON, axis=1))
            for other in candidates:
                if other != solid_number:
                    pieces = [part for piece in pieces for part in _subtract(
                        piece, normal, solids[other]['planes'], keep_coplanar=solid_number < other)]
                    if not pieces:
                        break
            for piece in pieces:
                ids = []
                for point in piece.astype('<f4'):
                    key = tuple(float(value) for value in point)
                    if key not in vertex_index:
                        vertex_index[key] = len(positions)
                        positions.append(point)
                    ids.append(vertex_index[key])
                for a, b, c in zip([ids[0]] * (len(ids) - 2), ids[1:-1], ids[2:]):
                    if len({a, b, c}) < 3:
                        discarded_degenerate_triangles += 1
                        continue
                    cross = np.cross(positions[b] - positions[a], positions[c] - positions[a])
                    orientation = np.dot(cross, normal)
                    if orientation == 0:
                        discarded_degenerate_triangles += 1
                        continue
                    if orientation < 0:
                        b, c = c, b
                    key = (solid['contents'], *sorted((a, b, c)))
                    if key not in seen_triangles:
                        seen_triangles.add(key)
                        triangles.append((a, b, c))
        if len(triangles) > start:
            meshes.append({'index': len(meshes), 'source_brush': solid['index'],
                           'shader_index': solid['shader'], 'contents': solid['contents'],
                           'first_polygon': start, 'polygon_count': len(triangles) - start})
    if not triangles:
        raise ValueError('static brush union produced no collision triangles')
    return {'positions': np.asarray(positions, dtype='<f4'), 'triangles': np.asarray(triangles, dtype='<i4'),
            'meshes': meshes, 'bounds': {'min': low.tolist(), 'max': high.tolist()},
            'world_brush_count': count, 'player_brush_count': len(solids),
            'discarded_degenerate_triangles': discarded_degenerate_triangles}


def _check_patches(raw, collision):
    if len(raw) < 144 or raw[:4] != b'IBSP' or struct.unpack_from('<i', raw, 4)[0] != collision['version']:
        raise ValueError('raw BSP header does not match collision export')
    offset, size = struct.unpack_from('<2i', raw, 8 + 13 * 8)
    if offset < 0 or size < 0 or offset + size > len(raw) or size % 104:
        raise ValueError('invalid raw BSP surface range')
    world = collision['models'][0]
    first, count = world['first_surface'], world['surface_count']
    if first < 0 or count < 0 or first + count > size // 104:
        raise ValueError('invalid world surface range')
    for index in range(first, first + count):
        shader, _, kind = struct.unpack_from('<3i', raw, offset + index * 104)
        if not 0 <= shader < len(collision['shaders']):
            raise ValueError('invalid BSP surface shader')
        contents = collision['shaders'][shader]['contents']
        if kind == 2 and contents & PLAYER_CLIP and not contents & CAMERA_CLIP:
            raise ValueError(f'world collision patch {index} needs a separate curved-surface converter')


def _active_brushes(raw, collision):
    offset, size = struct.unpack_from('<2i', raw, 8 + 6 * 8)
    if offset < 0 or size < 0 or offset + size > len(raw) or size % 4:
        raise ValueError('invalid raw BSP leaf-brush range')
    active = {index for index, in struct.iter_unpack('<i', raw[offset:offset + size])}
    if any(index < 0 or index >= len(collision['brushes']) for index in active):
        raise ValueError('invalid raw BSP leaf-brush index')
    return active


def prepare_navigation(source: Path, destination: Path | None = None):
    source = Path(source)
    destination = source / 'navigation' if destination is None else Path(destination)
    metadata_bytes = (source / 'metadata.json').read_bytes()
    metadata = json.loads(metadata_bytes)
    collision_bytes = (source / 'collision.json').read_bytes()
    raw = (source / 'model.bsp.raw').read_bytes()
    raw_hash, collision_hash = hashlib.sha256(raw).hexdigest(), hashlib.sha256(collision_bytes).hexdigest()
    if raw_hash != metadata.get('raw_sha256') or collision_hash != metadata.get('collision', {}).get('sha256'):
        raise ValueError('source BSP/collision hash mismatch')
    if destination.resolve() == source.resolve():
        raise ValueError('derived geometry must not replace the original export')
    existing = destination / 'geometry.json'
    if existing.exists() and json.loads(existing.read_text())['format'] != 'IBSP_BRUSH_SURFACES':
        raise ValueError('destination contains a different geometry format')
    collision = json.loads(collision_bytes)
    _check_patches(raw, collision)
    active = _active_brushes(raw, collision)
    result = convert_collision(collision, active_brushes=active)
    arrays, files = {}, {}
    for name in ('positions', 'triangles'):
        data = result[name]
        payload = data.tobytes()
        arrays[name] = {'file': f'{name}.bin', 'shape': list(data.shape), 'dtype': data.dtype.str,
                        'sha256': hashlib.sha256(payload).hexdigest()}
        files[f'{name}.bin'] = payload
    geometry = {'format': 'IBSP_BRUSH_SURFACES', 'version': 1, 'triangle_winding': 'outward_ccw',
                'vertex_count': len(result['positions']), 'triangle_count': len(result['triangles']),
                'mesh_count': len(result['meshes']), 'bounds': result['bounds'], 'arrays': arrays}
    derived_metadata = {'bundle': metadata['bundle'], 'cache_hash': metadata['cache_hash'],
                        'geometry_status': 'derived_world_brush_surfaces',
                        'source_raw_sha256': raw_hash, 'source_collision_sha256': collision_hash,
                        'source_metadata_sha256': hashlib.sha256(metadata_bytes).hexdigest(),
                        'source_bsp_version': collision['version'], 'world_model': 0,
                        'world_brush_count': result['world_brush_count'],
                        'player_brush_count': result['player_brush_count'],
                        'discarded_degenerate_triangles': result['discarded_degenerate_triangles'],
                        'unreferenced_world_brushes': sum(
                            index not in active for index in range(collision['models'][0]['first_brush'],
                                collision['models'][0]['first_brush'] + collision['models'][0]['brush_count'])),
                        'excluded_submodels': len(collision['models']) - 1,
                        'conversion': {'solid_mask': PLAYER_CLIP, 'excluded_mask': CAMERA_CLIP,
                                       'halfspace': 'n.dot(x)<=distance', 'epsilon': EPSILON,
                                       'exposure_probe': EXPOSURE_PROBE,
                                       'surfaces': 'outward convex faces minus other world brush volumes',
                                       'coplanar_ownership': 'lowest source brush index owns shared outward faces',
                                       'curved_player_collision_patches': 'reject',
                                       'leaf_brushes': 'only world brushes referenced by raw leaf-brush lump',
                                       'dynamic_submodels': 'excluded'}}
    for name, value in (('geometry.json', geometry), ('meshes.json', result['meshes']),
                        ('metadata.json', derived_metadata)):
        files[name] = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.navigation-', dir=destination.parent) as temporary:
        staged = Path(temporary)
        for name, payload in files.items():
            (staged / name).write_bytes(payload)
        destination.mkdir(parents=True, exist_ok=True)
        for name in files:
            os.replace(staged / name, destination / name)
    return {'bundle': metadata['bundle'], 'destination': str(destination), **{
        key: geometry[key] for key in ('vertex_count', 'triangle_count', 'mesh_count')}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='verified IBSP export directory')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare_navigation(args.source, args.output), ensure_ascii=False))


if __name__ == '__main__':
    main()
