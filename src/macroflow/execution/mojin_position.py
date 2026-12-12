"""Read a grounded position in a supported navigation map."""
from .memory_plugin import import_plugin
from .mojin_route import MOJIN_MAP_ID
from .ssjj_navigation import rounded_point
from macroflow.services.actions import validate_action


def capture_mojin_position(*, require_foreground=False):
    position = capture_navigation_position(require_foreground=require_foreground)
    if position["map_id"] != MOJIN_MAP_ID:
        raise ValueError("请采集摸金战场地图 109000 的坐标。")
    return position


def capture_navigation_position(*, require_foreground=False):
    plugin = import_plugin()
    with plugin.SSJJReader() as reader:
        if require_foreground:
            reader.require_foreground(activate=False)
        state = reader.snapshot_stable(attempts=2, pause=.05)
        if require_foreground:
            reader.require_foreground(activate=False)
    if state.dead or not state.on_ground:
        raise ValueError("请在角色存活并落地后采集坐标。")
    position = {"map_id": state.map_id, "target": list(rounded_point(state.position))}
    errors = validate_action({"type": "ssjj_mojin_navigate", **position})
    if errors:
        raise ValueError(errors[0])
    return position
