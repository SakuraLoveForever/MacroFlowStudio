"""Statically parse and load the two supported Python action-plan layouts."""
from __future__ import annotations

import ast
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

from .core import storage
from .core.models import ACTION_ID_KEY, JUMP_TARGET_KEYS, MacroScript
from .script_code import (
    _BUILTIN_LABELS, _FACTORIES, _LABEL, _MODULE, _PASSWORD, _SCRIPT_PATH, _RouteScope, _defaults,
)
from .script_metadata import (
    _literal_keywords, _literal_value, _sequence_fields, plan_call, read_legacy_metadata,
)
from .services.library import ScriptReferences


def _parse_rows(imports, result, constants, **route_options):
    scope = _RouteScope(**route_options)
    for call in result.args:
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
            raise ValueError(f"第 {call.lineno} 行：每步应为一个动作函数调用。")
        name = imports.get(call.func.id)
        if name not in _FACTORIES:
            raise ValueError(f"第 {call.lineno} 行：未知动作函数 {call.func.id}。")
        try:
            positional = [_literal_value(arg, constants) for arg in call.args]
            keywords = _literal_keywords(call, constants)
            value = scope.resolve(_FACTORIES[name](*positional, **keywords))
            key = fingerprint(name, positional, keywords)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"第 {call.lineno} 行：动作参数无效，动作计划使用字面量或已定义的常量。{exc}") from None
        yield call.lineno, key, value


def fingerprint(name: str, positional: list, keywords: dict) -> str:
    payload = json.dumps([name, positional, keywords], ensure_ascii=False, sort_keys=True).encode("utf-8")
    return sha256(payload).hexdigest()


def named_binding(name: str, kind: str) -> dict:
    from .core.modules import action_module_key_for_name, module_action_for_key

    objects = storage.load_module_objects()
    key = action_module_key_for_name(name, objects)
    category = "script_global" if kind == "global_detect" else "switch"
    return module_action_for_key(key, category, modules=objects)


def load_action_plan(source: Path, tree: ast.Module, entry: ast.FunctionDef, *, metadata=None,
                     references: ScriptReferences | None = None) -> MacroScript:
    imports, call, constants = plan_call(tree, entry)
    fields = _sequence_fields(call, constants)
    route_options = {name: fields.pop(name, None) for name in ("map_id", "route", "route_slot")}
    parsed = list(_parse_rows(imports, call, constants, **route_options))
    if not call.keywords:
        from .script_sidecar import load_legacy_plan

        metadata = read_legacy_metadata(source) if metadata is None else metadata
        if metadata:
            return load_legacy_plan(source, parsed, metadata, references=references)
    return MacroScript(name=source.stem, actions=_load_inline_rows(
        source, parsed, pinned=bool(call.keywords), references=references), **fields)


def _field_names(value, field: str) -> tuple:
    if not isinstance(value, (tuple, list)) or any(not isinstance(name, str) for name in value):
        raise ValueError(f"{field} 必须为字段名称列表。")
    return tuple(value)


def _inline_action(value: dict, source: Path, references: ScriptReferences, *, pinned: bool):
    label = value.pop(_LABEL, "")
    if not isinstance(label, str):
        raise ValueError("动作标签必须为字符串。")
    omitted = _field_names(value.pop("_omit", ()), "_omit")
    preserved = _field_names(value.pop("_preserve_jumps", ()), "_preserve_jumps")
    value.pop(_PASSWORD, None)
    name = value.pop(_MODULE, None)
    kind = value["type"]
    if name is not None:
        if not isinstance(name, str):
            raise ValueError("模块名称必须为字符串。")
        inline_binding = value.get("module_key") or (value.get("module_ref") and value.get("template"))
        binding = {} if inline_binding else named_binding(name, kind)
        value = {**_defaults(kind), **binding, **value}
    if (script := value.pop(_SCRIPT_PATH, None)) is not None:
        if not isinstance(script, str):
            raise ValueError("脚本名称或路径必须为字符串。")
        target = references.resolve(script, source.parent)
        if pinned and not target.is_file():
            raise ValueError(f"引用的脚本文件不存在：{script}")
        value["script"] = str(target)
    for key in omitted:
        value.pop(key, None)
    return value, label, omitted, preserved


def _load_inline_rows(source: Path, parsed, *, pinned: bool, references: ScriptReferences | None = None) -> list[dict]:
    labels = dict(_BUILTIN_LABELS)
    occurrences = defaultdict(int)
    references = ScriptReferences() if references is None else references
    reserved = {value[ACTION_ID_KEY] for _, _, value in parsed if isinstance(value.get(ACTION_ID_KEY), str)}
    used = set()
    actions, unresolved = [], []
    for line, key, row in parsed:
        occurrences[key] += 1
        try:
            value, label, omitted, preserved = _inline_action(row, source, references, pinned=pinned)
            if label and label in labels:
                raise ValueError(f"重复的动作标签：{label}")
            if (label or ACTION_ID_KEY not in omitted) and ACTION_ID_KEY not in value:
                anchor = label or f"{key}:{occurrences[key]}"
                generated = sha256(f"{source.resolve()}:{anchor}".encode()).hexdigest()[:32]
                while generated in reserved:
                    generated = sha256(generated.encode()).hexdigest()[:32]
                reserved.add(generated)
                value[ACTION_ID_KEY] = generated
            identifier = value.get(ACTION_ID_KEY)
            if identifier is not None and (not isinstance(identifier, str) or identifier in used):
                raise ValueError(f"重复或无效的动作 ID：{identifier}")
            if identifier is not None:
                used.add(identifier)
            if label:
                if not identifier:
                    raise ValueError("带标签的动作必须有动作 ID。")
                labels[label] = identifier
        except ValueError as exc:
            raise ValueError(f"第 {line} 行：{exc}") from None
        for target in JUMP_TARGET_KEYS:
            if value.get(target) and target not in preserved:
                unresolved.append((line, value, target))
        actions.append(value)
    for line, value, target in unresolved:
        name = value[target]
        if not isinstance(name, str) or name not in labels:
            raise ValueError(f"第 {line} 行：跳转目标不存在：{name}")
        value[target] = labels[name]
    return actions


def atomic_write(target: Path, data: bytes):
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.close()
            os.replace(temporary, target)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)
