"""Read action-plan structure and metadata without constructing or running a script."""
from __future__ import annotations

import ast
from copy import deepcopy
import json
from pathlib import Path

from .script_code import _FACTORIES, sequence
from .script_literals import literal_keyword_nodes



def plan_entry(tree: ast.Module) -> ast.FunctionDef | None:
    for item in tree.body:
        if isinstance(item, ast.FunctionDef) and item.name == "build_script":
            return item
    return None


def plan_call(tree: ast.Module, entry: ast.FunctionDef):
    imports, constants = {}, {}
    for index, node in enumerate(tree.body):
        if node is entry or (index == 0 and isinstance(node, ast.Expr)
                             and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            continue
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in constants or name in imports or name == entry.name:
                raise ValueError(f"第 {node.lineno} 行：重复或冲突的常量名：{name}")
            try:
                ast.literal_eval(node.value)
            except (TypeError, ValueError):
                raise ValueError(f"第 {node.lineno} 行：常量 {name} 必须是字面量。") from None
            constants[name] = node.value
            continue
        if not isinstance(node, ast.ImportFrom) or node.module != "macroflow.script_code" or node.level:
            raise ValueError("动作脚本只导入 macroflow.script_code 的动作函数。任意 脚本逻辑请使用 main(ctx)。")
        for name in node.names:
            alias = name.asname or name.name
            if name.name not in {*_FACTORIES, "sequence"} or alias in imports or alias in constants:
                raise ValueError(f"未知或重复导入的动作脚本函数：{name.name}")
            imports[alias] = name.name
    args = entry.args
    if entry.decorator_list or args.posonlyargs or args.args or args.kwonlyargs or args.vararg or args.kwarg:
        raise ValueError("动作脚本必须定义无参 build_script()。")
    if len(entry.body) != 1 or not isinstance(entry.body[0], ast.Return):
        raise ValueError("build_script() 应返回 sequence(...)；任意 脚本逻辑请使用 main(ctx)。")
    result = entry.body[0].value
    if (not isinstance(result, ast.Call) or not isinstance(result.func, ast.Name)
            or imports.get(result.func.id) != "sequence"):
        raise ValueError("build_script() 应返回 sequence(...)。")
    return imports, result, constants


class _ConstantReferences(ast.NodeTransformer):
    def __init__(self, constants):
        self.constants = constants

    def visit_Name(self, node):
        return self.constants.get(node.id, node)


def _literal_value(node: ast.expr, constants: dict):
    if constants and any(isinstance(part, ast.Name) and part.id in constants for part in ast.walk(node)):
        node = _ConstantReferences(constants).visit(deepcopy(node))
    return ast.literal_eval(node)


def _literal_keywords(call: ast.Call, constants: dict) -> dict:
    return {name: _literal_value(node, constants) for name, node in literal_keyword_nodes(call).items()}


def _sequence_fields(call: ast.Call, constants: dict) -> dict:
    try:
        options = _literal_keywords(call, constants)
        sequence(**options)
        for name, allowed in (("settings", dict), ("description", str), ("is_global", bool), ("version", int)):
            if name in options and type(options[name]) is not allowed:
                raise ValueError(f"{name} 的类型无效。")
        return options
    except (TypeError, ValueError) as exc:
        raise ValueError(f"第 {call.lineno} 行：sequence 参数无效。{exc}") from None


def read_action_plan_settings(source: Path, tree: ast.Module, entry: ast.FunctionDef) -> dict:
    _, call, constants = plan_call(tree, entry)
    if call.keywords:
        return _sequence_fields(call, constants).get("settings", {})
    return read_legacy_metadata(source).get("script", {}).get("settings", {})



def script_metadata_path(source: Path) -> Path:
    return Path(source).with_suffix(".py.meta")


def read_legacy_metadata(source: Path) -> dict:
    try:
        metadata = json.loads(script_metadata_path(source).read_text("utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(metadata, dict) or metadata.get("format") != "macroflow-script-1":
        raise ValueError(f"动作脚本元数据格式无效：{script_metadata_path(source)}")
    return metadata
