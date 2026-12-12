"""Offline map coordinates and the shared route for the internal Mojin plugin."""
from hashlib import sha256
import json
from pathlib import Path

from macroflow.core import storage

from .ssjj_navigation import rounded_point
from .ssjj_rift_maps import MinimapProjection, Point


MOJIN_MAP_ID = 109000
MOJIN_ROUTE_PATH = storage.SCRIPTS_DIR / "python" / "ssjj_mojin_route.json"
MAX_ROUTE_POINTS = 64
MOJIN_MAP_VERSION = "2ddc41d0ddd89afdd4b05d5b069bfa94"
MOJIN_GEOMETRY_PATH = (
    Path("研究/SSJJ-map-analysis/output/maps/maps_map109000") / MOJIN_MAP_VERSION
)
_IMAGE_SHA256 = "62a8584e99b6dfd1a56ce0bd076a1a6b62f74c8ac3bb14e4714bf198d1ad4cc7"
# The map-covering roof begins at 4405.33.
_HEIGHT_RANGE = (230.36, 4400.0)


def mojin_map() -> MinimapProjection:
    return MinimapProjection(
        storage.BASE_DIR / MOJIN_GEOMETRY_PATH / "map_-1560329794588109110.png",
        (550, 550),
        (309.9647521972656, 131.39378356933594),
        (15791.0673828125, 14081.40234375),
        (0, 0, 28, 27),
    )


def read_mojin_map_image(chart: MinimapProjection) -> bytes:
    image = chart.image_path.read_bytes()
    if sha256(image).hexdigest() != _IMAGE_SHA256:
        raise ValueError("摸金小地图与当前坐标配置不匹配。")
    return image


def _route_points(points) -> tuple[Point, ...]:
    if not isinstance(points, (tuple, list)) or len(points) > MAX_ROUTE_POINTS:
        raise ValueError(f"摸金路线最多可保存 {MAX_ROUTE_POINTS} 个点。")
    minimum, maximum = mojin_map().world_min, mojin_map().world_max
    lower, upper = (*minimum, _HEIGHT_RANGE[0]), (*maximum, _HEIGHT_RANGE[1])
    parsed = []
    for number, point in enumerate(points, 1):
        if (not isinstance(point, (tuple, list)) or len(point) != 3
                or not all(type(value) in (int, float) and low <= value <= high
                           for value, low, high in zip(point, lower, upper))):
            raise ValueError(f"摸金路线第 {number} 个点不在地图范围内。")
        parsed.append(rounded_point(point))
    return tuple(parsed)


def load_mojin_route(path: Path | None = None) -> tuple[Point, ...] | None:
    path = MOJIN_ROUTE_PATH if path is None else path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise ValueError("摸金路线文件损坏，请重新保存路线。") from exc
    if (not isinstance(data, dict) or data.get("map_id") != MOJIN_MAP_ID
            or data.get("map_version") != MOJIN_MAP_VERSION or "points" not in data):
        raise ValueError("摸金路线与当前地图版本不匹配，请重新保存路线。")
    return _route_points(data["points"]) or None


def require_mojin_route() -> tuple[Point, ...]:
    points = load_mojin_route()
    if not points:
        raise ValueError("请先在摸金路线编辑中选点并保存路线。")
    return points


def save_mojin_route(points, path: Path | None = None) -> None:
    path = MOJIN_ROUTE_PATH if path is None else path
    points = _route_points(points)
    path.parent.mkdir(parents=True, exist_ok=True)
    storage._write_json(path, {"map_id": MOJIN_MAP_ID, "map_version": MOJIN_MAP_VERSION, "points": points})


def resolve_mojin_surface(xy: tuple[float, float]) -> tuple[Point, ...]:
    """Resolve walkable standing surfaces at a minimap's world XY."""
    from tools.ssjj_mojin_dodge import DodgePlanner

    planner = DodgePlanner.open(storage.BASE_DIR)
    if planner is None:
        raise RuntimeError("摸金导航资源不可用。")
    try:
        reply = planner.worker.request(
            {"routePoint": xy, "heightRange": _HEIGHT_RANGE, "geometryFolder": planner.geometry},
            lambda: None, timeout=5.0,
        )
        return _route_points(reply.get("candidates"))
    finally:
        planner.close()
