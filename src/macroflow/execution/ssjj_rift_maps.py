"""Calibrated SSJJ minimaps and offline Rift route examples."""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from macroflow.core.storage import BASE_DIR


Point = tuple[float, float, float]
Segment = tuple[Point, ...]


@dataclass(frozen=True)
class MinimapProjection:
    image_path: Path
    size: tuple[int, int]
    world_min: tuple[float, float]
    world_max: tuple[float, float]
    margins: tuple[int, int, int, int]

    def project(self, point: Point) -> tuple[float, float]:
        """Convert SSJJ world XY to pixels in the top-left crop of the map image."""
        width, height = self.size
        left, right, top, bottom = self.margins
        min_x, min_y = self.world_min
        max_x, max_y = self.world_max
        u = left + (point[0] - min_x) * (width - left - right) / (max_x - min_x)
        v = height - bottom - (point[1] - min_y) * (height - top - bottom) / (max_y - min_y)
        return u, v

    def unproject(self, pixel: tuple[float, float]) -> tuple[float, float] | None:
        """Convert a point inside the map margins back to game XY."""
        u, v = pixel
        width, height = self.size
        left, right, top, bottom = self.margins
        if not (left <= u <= width - right and top <= v <= height - bottom):
            return None
        min_x, min_y = self.world_min
        max_x, max_y = self.world_max
        return (min_x + (u - left) * (max_x - min_x) / (width - left - right),
                min_y + (height - bottom - v) * (max_y - min_y) / (height - top - bottom))


@dataclass(frozen=True)
class RiftMap(MinimapProjection):
    reference_kind: str
    reference_segments: tuple[Segment, ...]
    reference_crossing: Segment
    reference_start: Point | None
    reference_target: Point | None
    reference_drop_height: int | None


def _segment(points) -> Segment:
    return tuple(tuple(point) for point in points)


@cache
def _maps() -> dict[int, RiftMap]:
    data = json.loads(Path(__file__).with_name('ssjj_rift_maps.json').read_text(encoding='utf-8'))
    folder = BASE_DIR / '.deps' / 'ssjj-navmesh' / 'minimaps'
    return {
        int(map_id): RiftMap(
            image_path=folder / f'{map_id}-{entry["version"]}.png',
            size=tuple(entry['size']),
            world_min=tuple(entry['min']),
            world_max=tuple(entry['max']),
            margins=tuple(entry['margins']),
            reference_kind=entry['kind'],
            reference_segments=tuple(_segment(points) for points in entry.get('segments', ())),
            reference_crossing=_segment(entry.get('crossing', ())),
            reference_start=tuple(entry['start']) if 'start' in entry else None,
            reference_target=tuple(entry['target']) if 'target' in entry else None,
            reference_drop_height=entry.get('drop_height'),
        )
        for map_id, entry in data.items()
    }


def load_rift_map(map_id: int) -> RiftMap | None:
    return _maps().get(map_id)
