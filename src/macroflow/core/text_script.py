"""Parse native text scripts into actions without running any source code."""
from __future__ import annotations

import ast
import warnings
from typing import Any

from macroflow.core.action_parameters import AIM_TARGETS, CHALLENGE_AIM, CREATE_AND_JOIN_ROOM, ZOMBIE_MAP_ID
from macroflow.core.action_catalog import action_spec


_AIM_TARGET_NAMES = {"中心": "center", "脚底": "feet", **{name: key for key, name in AIM_TARGETS}}


def _room(密码="", 难度=1):
    return action_spec(CREATE_AND_JOIN_ROOM).factory() | {"room_password": 密码, "difficulty": 难度}


def _navigate(x, y, z, 地图=ZOMBIE_MAP_ID, 算法="dijkstra"):
    return action_spec("ssjj_mojin_navigate").factory() | {
        "target": [x, y, z], "map_id": 地图, "algorithm": 算法,
    }


def _aim(秒数=0, 目标="脚部", 武器技能=True):
    return action_spec(CHALLENGE_AIM).factory() | {
        "seconds": 秒数, "target_point": _AIM_TARGET_NAMES.get(目标), "use_weapon_skill": 武器技能,
    }


_COMMANDS = {"建房": _room, "寻路": _navigate, "自瞄": _aim}


def _literal(node: ast.expr) -> str | int | float | bool:
    if isinstance(node, ast.Constant) and type(node.value) in (str, int, float, bool):
        return node.value
    if (isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub))
            and isinstance(node.operand, ast.Constant) and type(node.operand.value) in (int, float)):
        return -node.operand.value if isinstance(node.op, ast.USub) else node.operand.value
    raise ValueError("参数必须是字符串、数字或布尔值。")


def parse_command(line: str) -> dict[str, Any]:
    """Convert one literal command to an action; callers own semantic validation."""
    # Compiler warnings about malformed string literals can reproduce part of the input.
    try:
        with warnings.catch_warnings(action="error", category=SyntaxWarning):
            node = ast.parse(line, mode="eval").body
    except (SyntaxError, SyntaxWarning, RecursionError):
        raise ValueError("命令语法无效，请使用 命令(参数) 格式。") from None
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
        raise ValueError("每行须为一条命令，格式为 命令(参数)。")
    command = _COMMANDS.get(node.func.id)
    if command is None:
        raise ValueError("未知命令。支持建房、寻路和自瞄。")
    kwargs = {}
    for keyword in node.keywords:
        if keyword.arg is None or keyword.arg in kwargs:
            raise ValueError("参数名称须明确且不能重复。")
        kwargs[keyword.arg] = _literal(keyword.value)
    args = [_literal(arg) for arg in node.args]
    try:
        action = command(*args, **kwargs)
    except TypeError:
        raise ValueError("命令参数名称或数量不正确。") from None
    return action
