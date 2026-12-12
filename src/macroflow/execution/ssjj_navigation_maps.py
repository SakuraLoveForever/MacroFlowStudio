"""Calibrated map targets and offline NavMesh surface queries."""
from contextlib import closing
from hashlib import sha256
from math import dist
from pathlib import Path
from shutil import which

from macroflow.core import storage
from macroflow.core.action_parameters import ZOMBIE_MAP_ID

from .mojin_route import MOJIN_MAP_ID, mojin_map, read_mojin_map_image, resolve_mojin_surface
from .ssjj_rift_maps import MinimapProjection, Point, load_rift_map
from .ssjj_navigation_resources import navigation_map_choices, navigation_resources


ZOMBIE_GEOMETRY_PATH = (
    Path('研究/SSJJ-map-analysis/output/maps/maps_map47') / 'dcdbb6b964f42b5b58e26e7cf7cc910b'
)
_ZOMBIE_HEIGHT_RANGE = (0, 1819.2750244140625)
_ZOMBIE_IMAGE_HASH = 'b441e82bc1bfdfa132448a22675827bc0a50bfc3f0626b6d343ba2cdba792622'
NAVIGATION_MAPS = navigation_map_choices()


def _minimap_resources(map_id: int):
    if map_id not in (MOJIN_MAP_ID, ZOMBIE_MAP_ID):
        return navigation_resources(map_id, require_mesh=False)
    return None


def _minimap_chart(map_id: int, resources) -> MinimapProjection:
    if map_id == MOJIN_MAP_ID:
        return mojin_map()
    if resources is not None:
        calibrated = load_rift_map(map_id)
        if calibrated is not None and calibrated.image_path.name.startswith(str(map_id) + '-' + resources['spec']['map_version']):
            return calibrated
        metadata, geometry = resources['metadata'], resources['geometry']
        images = [item for item in metadata.get('images', ()) if item.get('name') == 'map']
        configs = metadata.get('minimap_config', ())
        if len(images) != 1 or not configs:
            raise ValueError(f'地图 {map_id} 缺少小地图图像或坐标配置。')
        config = configs[0]
        bounds = geometry.get('bounds')
        if not bounds:
            raise ValueError(f'地图 {map_id} 缺少地图几何边界。')
        return MinimapProjection(resources['image_folder'] / images[0]['file'],
                                (int(config['width']), int(config['height'])),
                                tuple(bounds['min'][:2]), tuple(bounds['max'][:2]),
                                tuple(int(config[key]) for key in ('left', 'right', 'top', 'bottom')))
    # Use the scene bounds in the SCE105 header and crop/margins from scenemapdataconfig.
    return MinimapProjection(
        storage.BASE_DIR / ZOMBIE_GEOMETRY_PATH / 'map_-3679038867426747873.png',
        (700, 550), (0, -0.0006268945289775729), (15097.125, 11541.759765625), (0, 9, 12, 11),
    )


def load_navigation_map(map_id: int) -> MinimapProjection:
    return _minimap_chart(map_id, _minimap_resources(map_id))


def load_navigation_minimap(map_id: int) -> tuple[MinimapProjection, bytes]:
    """Read the calibrated projection and its image from the same resource bindings."""
    resources = _minimap_resources(map_id)
    chart = _minimap_chart(map_id, resources)
    if map_id == MOJIN_MAP_ID:
        return chart, read_mojin_map_image(chart)
    data = chart.image_path.read_bytes()
    expected = (_ZOMBIE_IMAGE_HASH if resources is None else resources['spec'].get('image_sha256'))
    if expected and sha256(data).hexdigest() != expected:
        raise ValueError(f'地图 {map_id} 小地图与当前坐标配置不匹配。')
    return chart, data


def read_navigation_map_image(map_id: int) -> bytes:
    return load_navigation_minimap(map_id)[1]


def resolve_navigation_surface(map_id: int, xy: tuple[float, float], *, query=None, resources=None,
                               chart=None) -> tuple[Point, ...]:
    chart = load_navigation_map(map_id) if chart is None else chart
    if map_id == MOJIN_MAP_ID:
        return resolve_mojin_surface(xy)
    if not all(low <= value <= high for value, low, high in zip(xy, chart.world_min, chart.world_max, strict=True)):
        return ()

    from .ssjj_rift_navigation import _NavmeshWorker

    root = storage.BASE_DIR
    resources = navigation_resources(map_id) if resources is None else resources
    geometry, mesh = resources['folder'], resources['mesh']
    height_range = tuple(resources['geometry']['bounds'][side][2] for side in ('min', 'max'))
    query_path = root / 'tools/ssjj_navmesh/query.mjs'
    options = {'routePoint': xy, 'heightRange': height_range, 'geometryFolder': str(geometry)}
    if query is not None:
        reply = query(options)
    else:
        if not (node := which('node')) or not query_path.is_file():
            raise RuntimeError(f'地图 {map_id} 缺少 Node.js 或导航查询程序。')
        with closing(_NavmeshWorker(node, query_path, mesh)) as planner:
            reply = planner.request(options, lambda: None, timeout=5.0)
    points = reply.get('candidates')
    if not isinstance(points, list) or any(
        not isinstance(point, list) or len(point) != 3 or any(type(coord) not in (float, int) for coord in point)
        or not dist(point[:2], xy) < 0.01 or not height_range[0] <= point[2] <= height_range[1]
        for point in points
    ):
        raise RuntimeError(f'地图 {map_id} 的本地导航返回了无效站立坐标。')
    return tuple(tuple(point) for point in points)
