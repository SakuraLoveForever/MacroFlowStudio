"""Action functions available in handwritten and Studio-generated Python plans."""
from __future__ import annotations

from .core.models import NEXT_WORKFLOW_STEP_TARGET_ID, SCRIPT_START_TARGET_ID
from .core.action_parameters import CHALLENGE_AIM, CREATE_AND_JOIN_ROOM
from .core.action_catalog import ACTION_SPECS


_LABEL = "_source_label"
_MODULE = "_source_module"
_SCRIPT_PATH = "_source_script_path"
_PASSWORD = "_source_password"
_ROUTE_SCOPE = "_source_route_scope"
_ROUTE_ENTRY = "_source_route_entry"
_TARGET_HEIGHT = "_source_target_height"
_ZEUSTOOL_NORMAL_STEPS = tuple((key, 200) for key in "2 E 3 E 4 E 5 E 6 E 1 E C left".split())
_BUILTIN_LABELS = {"脚本开头": SCRIPT_START_TARGET_ID, "下一工作流步骤": NEXT_WORKFLOW_STEP_TARGET_ID}
_KEY_CODES = {"ENTER": 13, "SPACE": 32, "TAB": 9, "ESC": 27,
              "LEFT": 37, "UP": 38, "RIGHT": 39, "DOWN": 40,
              "SHIFT": 16, "CTRL": 17, "ALT": 18, "BACKSPACE": 8, "DELETE": 46}
_KEY_NAMES = {code: name for name, code in _KEY_CODES.items()}
_JUMP_NAMES = {
    "jump_to": "jump_action_id",
    "on_timeout_jump": "timeout_jump_action_id",
    "on_found_jump": "found_jump_action_id",
    "on_equal_jump": "equal_jump_action_id",
    "on_not_equal_jump": "not_equal_jump_action_id",
}


def _defaults(kind):
    spec = ACTION_SPECS.get(kind)
    return spec.factory() if spec else {"type": kind}


class _RouteScope:
    def __init__(self, map_id, *, route=None, route_slot=None):
        if map_id is not None and (type(map_id) is not int or map_id <= 0):
            raise ValueError("sequence 的地图编号必须是正整数。")
        if route is not None and route_slot is not None:
            raise ValueError("编号路线文件和小地图路线槽只能选择一种。")
        if route_slot is not None and map_id is None:
            raise ValueError("引用小地图路线槽时须声明 map_id。")
        self.map_id, self.route, self.route_slot = map_id, route, route_slot
        self._numbered = None
        self.point_number = self.stop = None

    def _route_data(self):
        from .execution.ssjj_numbered_route import load_numbered_route, numbered_route_slot

        if self._numbered is None:
            if self.route is not None:
                self._numbered = load_numbered_route(self.route, map_id=self.map_id)
            elif self.route_slot is not None:
                self._numbered = numbered_route_slot(self.map_id, self.route_slot)
            else:
                raise ValueError("使用编号路线须在 sequence 中指定 route 或 route_slot。")
            self.map_id = self._numbered.map_id
        return self._numbered

    def resolve(self, row):
        if not isinstance(row, dict):
            self.point_number = self.stop = None
            return row
        kind = row.get("type")
        numbered = kind == "ssjj_mojin_navigate" and type(row.get("target")) is int
        named_target = kind == "ssjj_aim" and isinstance(row.get("fixed_target"), str)
        numbered_target = kind == "ssjj_aim" and type(row.get("fixed_target")) is int
        if numbered or named_target or numbered_target:
            data = self._route_data()
            if row.get("map_id") not in (None, data.map_id):
                raise ValueError("动作地图与编号路线不一致。")
            if numbered:
                point = row["target"]
                start = self.point_number
                if entry := row.get(_ROUTE_ENTRY):
                    if start is not None:
                        raise ValueError("等待起点只用于编号路线首段。")
                    start, timeout_seconds = entry
                    position = data.point(start)
                    if start >= point:
                        raise ValueError("等待起点须位于目标编号之前。")
                    row = {key: value for key, value in row.items() if key != _ROUTE_ENTRY}
                    row["numbered_entry"] = dict(number=start, position=list(position), timeout_seconds=timeout_seconds)
                target, required, visits = data.leg(start, point, row.get("waypoints", ()))
                row = row | dict(target=list(target), waypoints=[list(value) for value in required],
                                 numbered_visits=visits)
                self.point_number = point
            else:
                target = data.point(row["fixed_target"]) if numbered_target else data.target(row["fixed_target"])
                row = row | {"fixed_target": list(target)}
        if _TARGET_HEIGHT in row:
            offset = row[_TARGET_HEIGHT]
            target = list(row['fixed_target'])
            target[2] += offset
            row = {key: value for key, value in row.items() if key != _TARGET_HEIGHT}
            row['fixed_target'] = target
        if row.get(_ROUTE_SCOPE):
            row = {key: value for key, value in row.items() if key != _ROUTE_SCOPE}
            if row.get("map_id") is None:
                if self.map_id is None:
                    raise ValueError("请在 sequence 中声明 map_id，或给当前动作指定地图。")
                row["map_id"] = self.map_id
            if kind == "ssjj_aim" and row.get("required_origin") is None:
                if self.stop is None or self.stop[0] != row["map_id"]:
                    raise ValueError("没有可沿用的同地图寻路站位，请先寻路或显式指定站位。")
                row["required_origin"] = list(self.stop[1])

        if kind == "ssjj_mojin_navigate" and row.get("attack_at_goal") is False:
            if not numbered:
                self.point_number = None
            target, map_id = row.get("target"), row.get("map_id")
            self.stop = ((map_id, list(target)) if type(map_id) is int and map_id > 0
                         and isinstance(target, (tuple, list)) and len(target) == 3 else None)
        elif kind != "delay" and not (kind == "ssjj_aim" and
                                      self.stop == (row.get("map_id"), row.get("required_origin"))):
            # A different action can move the player or branch. Do not carry an old stand across it.
            self.point_number = self.stop = None
        return row


def sequence(*actions, settings=None, description="", is_global=False, version=None,
             map_id=None, route=None, route_slot=None):
    """Keep execution order and expand optional map, numbered route and stand shorthand."""
    scope = _RouteScope(map_id, route=route, route_slot=route_slot)
    return [scope.resolve(row) for row in actions]


def _source_fields(label, fields):
    if "at_ms" in fields:
        fields["recorded_at_ms"] = fields.pop("at_ms")
    for name, key in _JUMP_NAMES.items():
        if name in fields:
            fields[key] = fields.pop(name)
    if label is not None:
        fields[_LABEL] = label
    return fields


def action(kind: str, *, label: str | None = None, **fields):
    """Create a player action using the same defaults as the action editor."""
    return {**_defaults(kind), **_source_fields(label, fields), "type": kind}


def click(x: int, y: int, button: str = "left", **options):
    return action("click", x=x, y=y, button=button, **options)


def key_code(key: str | int) -> int:
    if isinstance(key, str):
        key = key.upper()
        if len(key) == 1 and key.isascii() and key.isalnum():
            key = ord(key)
        elif key.startswith("F") and key[1:].isdecimal() and 1 <= int(key[1:]) <= 24:
            key = 111 + int(key[1:])
        else:
            key = _KEY_CODES.get(key)
    if isinstance(key, bool) or not isinstance(key, int) or not 1 <= key <= 255:
        raise ValueError("无效按键；使用字母、数字、常用键名或 Windows 虚拟键码")
    return key


def _key_argument(code: int) -> str | int:
    if 48 <= code <= 57 or 65 <= code <= 90:
        return chr(code)
    if 112 <= code <= 135:
        return f"F{code - 111}"
    return _KEY_NAMES.get(code, code)


def _key_event(key: str | int, down: bool, **options):
    code = key_code(key)
    fields = {"vk": code, "name": str(_key_argument(code)), "down": down}
    return action("key", **(fields | options))


def key_down(key: str | int, **options):
    return _key_event(key, True, **options)


def key_up(key: str | int, **options):
    return _key_event(key, False, **options)


def press(key: str | int, hold_ms: int = 30, **options):
    return action("key_press", vk=key_code(key), hold_ms=hold_ms, **options)


def wait(ms: float = 0, *, seconds: float = 0, **options):
    return action("delay", ms=int(ms + seconds * 1000), **options)


def run_script(path: str, *, repeats: int = 1, **options):
    """Call a script by its library name, or by an explicit file path."""
    return action("script_ref", script=path, repeats=repeats, **options) | {_SCRIPT_PATH: path}


def jump(target: str, **options):
    return action("jump", jump_to=target, **options)


def module(name: str, *, label: str | None = None, **options):
    return {**_source_fields(label, options), "type": "image_match", _MODULE: name}


def global_module(name: str, *, label: str | None = None, **options):
    return {**_source_fields(label, options), "type": "global_detect", _MODULE: name}


def create_room(*, channel: str = "challenge", mode: str = "zombie_siege",
                difficulty: int = 1, password: str | None = None, **options):
    result = action(CREATE_AND_JOIN_ROOM, channel=channel, mode=mode, difficulty=difficulty,
                    room_password=password if password is not None else "132", **options)
    if password is not None:
        result[_PASSWORD] = True
    return result


def navigate(x: float, y: float, z: float, *, map_id: int = 47, waypoints=(), algorithm="dijkstra", **options):
    return action("ssjj_mojin_navigate", target=[x, y, z], map_id=map_id,
                  waypoints=[list(point) for point in waypoints], algorithm=algorithm, **options)


def navigate_to(point, *, map_id: int | None = None, via=(), algorithm="astar", **options):
    """Walk to a named point on the local navigation mesh, without fighting at the destination."""
    row = navigate(*point, map_id=map_id, waypoints=via, algorithm=algorithm,
                   custom_route=True, attack_at_goal=False, **options)
    return row | {_ROUTE_SCOPE: True} if map_id is None else row


def _stand_attack(map_id, stand, *, hold_until_settle=False, **options):
    origin = list(stand) if stand is not None else None
    row = action("ssjj_aim", map_id=map_id, required_origin=origin, hold_until_settle=hold_until_settle, **options)
    return row | {_ROUTE_SCOPE: True} if map_id is None or stand is None or isinstance(row.get("fixed_target"), str) else row


def clear_enemies(*, map_id: int | None = None, stand=None, no_target_seconds: float,
                  use_weapon_skill: bool = True, **options):
    """Fight from a verified stand until no target remains for the specified time."""
    return _stand_attack(map_id, stand, clear_ms=round(no_target_seconds * 1000),
                         use_weapon_skill=use_weapon_skill, **options)


def attack_point(target, *, map_id: int | None = None, stand=None, seconds: float, **options):
    """Fire towards a fixed point from a verified stand for at most the specified time."""
    point = target if isinstance(target, str) else list(target)
    return _stand_attack(map_id, stand, fixed_target=point, fixed_duration_ms=round(seconds * 1000), **options)


def 寻路到(目标, *, 经过=(), 必经=(), 地图=None, 途中接战=None, 算法="astar",
         起点=None, 等待起点秒数=None, **options):
    if 起点 is not None and (type(起点) is not int or 起点 < 1 or type(目标) is not int):
        raise ValueError("等待起点须使用编号路线中的正整数编号。")
    if 等待起点秒数 is not None and (起点 is None or type(等待起点秒数) is not int
                              or not 1 <= 等待起点秒数 <= 600):
        raise ValueError("等待起点秒数须配合起点使用，范围为 1 到 600 秒。")
    if 起点 is not None:
        options[_ROUTE_ENTRY] = (起点, 120 if 等待起点秒数 is None else 等待起点秒数)
    if 途中接战 is not None:
        options["attack_on_route"] = 途中接战
    if type(目标) is int:
        if 经过:
            raise ValueError("编号路线的中间约束请用必经编号，而不是坐标。")
        return action("ssjj_mojin_navigate", target=目标, waypoints=必经, map_id=地图, algorithm=算法,
                      custom_route=True, attack_at_goal=False, **options) | {_ROUTE_SCOPE: True}
    if 必经:
        raise ValueError("必经编号只能用于编号路线。")
    return navigate_to(目标, via=经过, map_id=地图, algorithm=算法, **options)


def 原地清怪(*, 无目标秒数, 站位=None, 地图=None, **options):
    return clear_enemies(no_target_seconds=无目标秒数, stand=站位, map_id=地图, **options)


def 原地自瞄(*, 无目标秒数=None, 持续秒数=None, 站位=None, 地图=None, 自动E=True,
           普通怪加成=None, **options):
    if (无目标秒数 is None) == (持续秒数 is None):
        raise ValueError("原地自瞄须指定一种结束条件：无目标秒数或持续秒数。")
    if 普通怪加成 is not None:
        if 普通怪加成 != "ZeusTool" or "normal_combo" in options:
            raise ValueError("普通怪加成请选择 ZeusTool，或单独指定自定义按键队列。")
        options["normal_combo"] = [list(step) for step in _ZEUSTOOL_NORMAL_STEPS]
        options.setdefault("combo_cooldown_ms", 20000)
    if 持续秒数 is None:
        return 原地清怪(无目标秒数=无目标秒数, 站位=站位, 地图=地图, use_weapon_skill=自动E, **options)
    if type(持续秒数) is not int or not 1 <= 持续秒数 <= 3600:
        raise ValueError("自瞄持续秒数须为 1 到 3600 的整数。")
    return _stand_attack(地图, 站位, seconds=持续秒数, hold_until_settle=True,
                         use_weapon_skill=自动E, **options)


def 定点攻击(目标, *, 最多秒数, 站位=None, 地图=None, **options):
    return attack_point(目标, seconds=最多秒数, stand=站位, map_id=地图, **options)


def 红门攻击(目标, *, 抬高=0, 超时秒数=120, 站位=None, 地图=None, **options):
    """Hold the reached stand and fire until this battle reports a fresh door break."""
    if type(抬高) not in (int, float) or not abs(抬高) < 1e8:
        raise ValueError('红门瞄准高度须为有限的地图坐标偏移。')
    target = 目标 if type(目标) is int or isinstance(目标, str) else list(目标)
    return _stand_attack(地图, 站位, completion='red_door', fixed_target=target,
                         timeout_seconds=超时秒数, **options) | {_TARGET_HEIGHT: 抬高}


def Boss战(*, 加成=(), 加成冷却秒数=20, 超时秒数=600, 站位=None, 地图=None, 自动E=True,
          hold_until_settle=True, **options):
    """Boost only while a real Boss is targeted, and finish at same-battle settlement."""
    if hold_until_settle is not True:
        raise ValueError('Boss 战固定等待同局结算，不能关闭持续到结算。')
    if type(加成冷却秒数) not in (int, float) or not 0.5 <= 加成冷却秒数 <= 120:
        raise ValueError('Boss 加成冷却须为 0.5–120 秒。')
    return _stand_attack(地图, 站位, completion='boss', hold_until_settle=True,
                         boss_combo=加成, boss_combo_cooldown_ms=round(加成冷却秒数 * 1000),
                         timeout_seconds=超时秒数, use_weapon_skill=自动E, **options)


def aim(seconds: int = 0, *, target_point: str = "feet", use_weapon_skill: bool = True, **options):
    return action(CHALLENGE_AIM, seconds=seconds, target_point=target_point,
                  use_weapon_skill=use_weapon_skill, **options)


def account_login(account: str = "", *, server_id: int = 0, clear_page_cache: bool = True,
                  close_existing: bool = True, wait_for_lobby: bool = True, game_dir: str = "", **options):
    """多账号直登：account 可填账号 ID / UID / 备注名，留空使用默认账号。"""
    return action("ssjj_account_login", account_id=str(account or "").strip(), server_id=int(server_id or 0),
                  clear_page_cache=bool(clear_page_cache), close_existing=bool(close_existing),
                  wait_for_lobby=bool(wait_for_lobby), game_dir=str(game_dir or "").strip(), **options)


_FACTORIES = {
    func.__name__: func for func in (
        action, click, key_down, key_up, press, wait, run_script, jump, module, global_module,
        create_room, navigate, navigate_to, clear_enemies, attack_point, 寻路到, 原地清怪, 原地自瞄, 定点攻击,
        红门攻击, Boss战, aim, account_login,
    )
}
