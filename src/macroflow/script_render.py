"""Render a native action plan as a self-contained Python source file."""
from __future__ import annotations

import ast
import keyword
import os
from pathlib import Path

from .core import storage
from .core.models import ACTION_ID_KEY, SCRIPT_VERSION, MacroScript
from .core.action_parameters import CHALLENGE_AIM, CREATE_AND_JOIN_ROOM
from .script_code import _BUILTIN_LABELS, _FACTORIES, _JUMP_NAMES, _defaults, _key_argument
from .core.library_model import is_script_name


def relative_script_path(target: Path, folder: Path) -> str:
    try:
        relative = Path(os.path.relpath(target, folder)).as_posix()
    except ValueError:  # Different Windows drives.
        return target.as_posix()
    return f"./{relative}" if is_script_name(relative) else relative


def _literal(value) -> str:
    expression = repr(value)
    try:
        ast.literal_eval(expression)
    except (SyntaxError, ValueError, TypeError):
        raise ValueError("脚本参数必须能保存为 Python 字面量。") from None
    return expression


def _code_call(name, args, options):
    arguments = [_literal(arg) for arg in args]
    extra = {}
    for key, value in options.items():
        if key.isidentifier() and not keyword.iskeyword(key):
            arguments.append(f"{key}={_literal(value)}")
        else:
            extra[key] = value
    if extra:
        arguments.append(f"**{_literal(extra)}")
    return f"{name}({', '.join(arguments)})"


def _action_call(kind: str, fields: dict, folder: Path):
    if kind == "click" and {"x", "y"} <= fields.keys():
        return "click", [fields.pop("x"), fields.pop("y")], {}
    code = fields.get("vk")
    if type(code) is int and 1 <= code <= 255:
        if kind == "key_press":
            fields.pop("vk")
            return "press", [_key_argument(code)], {}
        if kind == "key" and type(fields.get("down")) is bool:
            fields.pop("vk")
            return ("key_down" if fields.pop("down") else "key_up"), [_key_argument(code)], {}
    if kind == "delay" and type(fields.get("ms")) is int:
        return "wait", [fields.pop("ms")], {}
    if kind == "script_ref" and fields.get("script"):
        target = storage.resolve_path(fields.pop("script")).resolve()
        return "run_script", [relative_script_path(target, folder)], {}
    if kind in {"image_match", "global_detect"} and fields.get("module_ref"):
        reference = fields.get("module_key") or fields.get("template")
        if reference:
            return ("global_module" if kind == "global_detect" else "module"), [
                fields.get("module_name") or reference
            ], {}
    if kind == CREATE_AND_JOIN_ROOM:
        if isinstance(fields.get("room_password", ""), str):
            password = {"password": fields.pop("room_password")} if "room_password" in fields else {}
            return "create_room", [], password
    if kind == "ssjj_mojin_navigate" and isinstance(fields.get("target"), list) and len(fields["target"]) == 3:
        return "navigate", fields.pop("target"), {}
    if kind == CHALLENGE_AIM:
        return "aim", [], {}
    return "action", [kind], {}


def _render_action(raw: dict, labels: dict, folder: Path) -> tuple[str, str]:
    fields = dict(raw)
    kind = fields.pop("type")
    name, args, options = _action_call(kind, fields, folder)
    preserve = []
    for alias, field in _JUMP_NAMES.items():
        target = fields.get(field)
        if not target:
            continue
        if target not in labels:
            preserve.append(field)
            continue
        fields.pop(field)
        if kind == "jump" and field == "jump_action_id":
            name, args = "jump", [labels[target]]
        else:
            options[alias] = labels[target]

    baseline = _FACTORIES[name](*args, **options)
    if name in {"module", "global_module"}:
        baseline = {**_defaults(kind), **baseline}
    for key, value in fields.items():
        # Keep the binding and IDs explicit even when a factory has defaults for these fields.
        explicit = key in {"module_key", "module_ref", "template", ACTION_ID_KEY}
        if explicit or key not in baseline or type(value) is not type(baseline[key]) or value != baseline[key]:
            options["at_ms" if key == "recorded_at_ms" else key] = value
    label = labels.get(raw.get(ACTION_ID_KEY))
    if label:
        options["label"] = label
    if preserve:
        options["_preserve_jumps"] = tuple(preserve)
    omitted = {key for key in baseline if key not in raw and not key.startswith("_source_")}
    if ACTION_ID_KEY not in raw:
        omitted.add(ACTION_ID_KEY)
    if omitted:
        options["_omit"] = tuple(sorted(omitted))
    return name, _code_call(name, args, options)


def render_action_plan(script: MacroScript, destination: Path) -> bytes:
    folder = destination.resolve().parent
    targets = {value for row in script.actions for key, value in row.items()
               if key in _JUMP_NAMES.values() and isinstance(value, str) and value}
    labels = {action[ACTION_ID_KEY]: f"第 {index} 步" for index, action in enumerate(script.actions, 1)
              if action.get(ACTION_ID_KEY) in targets}
    jump_labels = {identifier: name for name, identifier in _BUILTIN_LABELS.items()} | labels
    steps = [_render_action(action, jump_labels, folder) for action in script.actions]
    functions = ", ".join(sorted({"sequence", *(name for name, _ in steps)}))
    options = {"settings": script.settings}
    if script.description:
        options["description"] = script.description
    if script.is_global:
        options["is_global"] = script.is_global
    if script.version != SCRIPT_VERSION:
        options["version"] = script.version
    lines = [f"from macroflow.script_code import {functions}", "", "",
             "def build_script():", "    return sequence("]
    lines.extend(f"        {code}," for _, code in steps)
    lines.extend(f"        {key}={_literal(value)}," for key, value in options.items())
    lines.extend(("    )", ""))
    return "\n".join(lines).encode("utf-8")
