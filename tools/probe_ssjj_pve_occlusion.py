"""Check a PvE camera-to-target segment against exported static SCE geometry."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

import numpy as np


# The game's shot mask also includes bodies and corpses, which are not static map geometry.
STATIC_SHOT_CONTENTS = 1 | 2  # SOLID | WEAPONCLIP
ENDPOINT_MARGIN = 1e-7


class OcclusionScene:
    def __init__(self, triangles):
        self.origins = triangles[:, 0]
        self.edge1 = triangles[:, 1] - self.origins
        self.edge2 = triangles[:, 2] - self.origins
        self.area = np.linalg.norm(np.cross(self.edge1, self.edge2), axis=1)
        self.low = triangles.min(axis=1)
        self.high = triangles.max(axis=1)
        # Spatial batches prune most triangles before the exact shot test.
        centers = (self.low + self.high) / 2
        self.groups = []

        def partition(indices):
            if len(indices) <= 256:
                self.groups.append(indices)
                return
            local = centers[indices]
            axis = np.ptp(local, axis=0).argmax()
            middle = len(indices) // 2
            order = np.argpartition(local[:, axis], middle)
            partition(indices[order[:middle]])
            partition(indices[order[middle:]])

        partition(np.arange(len(triangles)))
        self.group_low = np.asarray([self.low[group].min(axis=0) for group in self.groups])
        self.group_high = np.asarray([self.high[group].max(axis=0) for group in self.groups])

    def first_hit_fraction(self, origin, target):
        """Return the nearest interior intersection in (0, 1), or None."""
        origin = np.asarray(origin, dtype=np.float64)
        target = np.asarray(target, dtype=np.float64)
        if origin.shape != (3,) or target.shape != (3,) or not np.isfinite([origin, target]).all():
            raise ValueError('起点和目标须为有限的游戏 XYZ 坐标')
        direction = target - origin
        length = np.linalg.norm(direction)
        if not np.isfinite(length) or length <= 0:
            raise ValueError('检测线段长度无效')

        # Slab-test spatial batches against the actual segment, not its full box.
        moving = direction != 0
        first = (self.group_low[:, moving] - origin[moving]) / direction[moving]
        last = (self.group_high[:, moving] - origin[moving]) / direction[moving]
        enter = np.maximum(np.minimum(first, last).max(axis=1), 0)
        leave = np.minimum(np.maximum(first, last).min(axis=1), 1)
        parallel_inside = ((self.group_low[:, ~moving] <= origin[~moving])
                           & (self.group_high[:, ~moving] >= origin[~moving])).all(axis=1)
        groups = np.flatnonzero((enter <= leave) & parallel_inside)
        if not len(groups):
            return None
        candidates = np.concatenate([self.groups[index] for index in groups])
        candidates = candidates[
            (self.low[candidates] <= np.maximum(origin, target)).all(axis=1)
            & (self.high[candidates] >= np.minimum(origin, target)).all(axis=1)]
        edge1, edge2 = self.edge1[candidates], self.edge2[candidates]
        perpendicular = np.cross(direction, edge2)
        det = np.einsum('ij,ij->i', edge1, perpendicular)
        valid = np.abs(det) > 1e-10 * length * self.area[candidates]
        candidates, det = candidates[valid], det[valid]
        relative = origin - self.origins[candidates]
        side = np.cross(relative, edge1[valid])
        u = np.einsum('ij,ij->i', relative, perpendicular[valid]) / det
        v = (side @ direction) / det
        fraction = np.einsum('ij,ij->i', edge2[valid], side) / det
        hits = fraction[
            (u >= -1e-10) & (v >= -1e-10) & (u + v <= 1 + 1e-10)
            & (fraction > ENDPOINT_MARGIN) & (fraction < 1 - ENDPOINT_MARGIN)
        ]
        return float(hits.min()) if hits.size else None


def _load_array(folder, spec, count, dtype):
    filename = spec['file']
    if (not re.fullmatch(r'[\w.-]+\.bin', filename)
            or spec['shape'] != [count, 3] or spec['dtype'] != dtype):
        raise ValueError('地图碰撞数组格式无效')
    data = (folder / filename).read_bytes()
    if len(data) != count * 12 or hashlib.sha256(data).hexdigest() != spec['sha256']:
        raise ValueError(f'地图碰撞数组长度或 SHA-256 不匹配：{filename}')
    return np.frombuffer(data, dtype=dtype).reshape(count, 3)


def load_scene(folder):
    """Load validated solid triangles in the export's original SSJJ coordinates."""
    geometry = json.loads((folder / 'geometry.json').read_text(encoding='utf-8'))
    vertices, triangles = geometry['vertex_count'], geometry['triangle_count']
    if (geometry['format'] != 'SCE' or geometry['version'] not in (104, 105, 106)
            or type(vertices) is not int or vertices < 3
            or type(triangles) is not int or triangles < 1):
        raise ValueError('遮挡检测需要 SCE104/105/106 地图碰撞数据')
    arrays = geometry['arrays']
    positions = _load_array(folder, arrays['positions'], vertices, '<f4')
    indices = _load_array(folder, arrays['triangles'], triangles, '<i4')
    if not np.isfinite(positions).all() or indices.min() < 0 or indices.max() >= vertices:
        raise ValueError('地图碰撞坐标或三角形索引无效')

    meshes = json.loads((folder / 'meshes.json').read_text(encoding='utf-8'))
    seen = np.zeros(triangles, dtype=bool)
    solid = np.zeros(triangles, dtype=bool)
    for mesh in meshes:
        first, count, contents = (mesh[key] for key in ('first_polygon', 'polygon_count', 'contents'))
        if (any(type(value) is not int or value < 0 for value in (first, count, contents))
                or first + count > triangles or seen[first:first + count].any()):
            raise ValueError('地图碰撞分组范围无效或重复')
        seen[first:first + count] = True
        solid[first:first + count] = bool(contents & STATIC_SHOT_CONTENTS)
    if not seen.all() or not solid.any():
        raise ValueError('地图缺少完整的静态射线碰撞数据')
    scene = OcclusionScene(positions[indices[solid]].astype(np.float64))
    if not scene.area.any():
        raise ValueError('地图缺少有效的静态碰撞三角形')
    return scene


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('geometry_dir', type=Path, help='同一张地图的 SCE104/105/106 导出目录')
    parser.add_argument('--origin', nargs=3, type=float, required=True, metavar=('X', 'Y', 'Z'))
    parser.add_argument('--target', nargs=3, type=float, action='append', required=True,
                        metavar=('X', 'Y', 'Z'), help='目标身体中心，可重复指定')
    args = parser.parse_args()
    try:
        scene = load_scene(args.geometry_dir)
        results = []
        for target in args.target:
            hit = scene.first_hit_fraction(args.origin, target)
            results.append({
                'target': target,
                'status': 'static_blocked' if hit is not None else 'no_static_hit',
                'first_hit_fraction': hit,
                'first_hit_position': [start + (end - start) * hit
                                       for start, end in zip(args.origin, target)]
                if hit is not None else None,
            })
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.exit(1, f'遮挡诊断不可用：{exc}\n')
    print(json.dumps({'origin': args.origin, 'targets': results}, ensure_ascii=False))


if __name__ == '__main__':
    main()
