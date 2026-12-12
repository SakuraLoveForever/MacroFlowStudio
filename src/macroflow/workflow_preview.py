"""Read a display-only workflow from the literal source produced by Studio."""
from __future__ import annotations

import ast
from collections.abc import Iterable
from copy import deepcopy
from pathlib import Path

from . import workflow_code
from .core.models import Workflow
from .core.library_model import LibraryItem
from .services.library import ScriptReferences


_STEP_HELPERS = {
    "action": workflow_code.action,
    "plugin": workflow_code.plugin,
    "script": workflow_code.script,
    "watch_process": workflow_code.watch_process,
}
_MODULE_HELPERS = {
    "global_module": ("config", "workflow_global"),
    "module": ("action", "switch"),
}
_SUPPORTED_HELPERS = {*_STEP_HELPERS, *_MODULE_HELPERS, "workflow"}


def _without_docstring(statements: list[ast.stmt]) -> list[ast.stmt]:
    if statements and isinstance(statements[0], ast.Expr):
        value = statements[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return statements[1:]
    return statements


def _return_expression(tree: ast.Module) -> tuple[ast.expr | None, dict[str, str]]:
    imports = {}
    entry = None
    for statement in _without_docstring(tree.body):
        if isinstance(statement, ast.ImportFrom) and not statement.level:
            if statement.module == "__future__" and all(item.asname is None for item in statement.names):
                continue
            if statement.module != "macroflow.workflow_code":
                return None, {}
            for item in statement.names:
                local = item.asname or item.name
                if item.name not in _SUPPORTED_HELPERS or local in imports or local == "build_workflow":
                    return None, {}
                imports[local] = item.name
        elif (isinstance(statement, ast.FunctionDef) and statement.name == "build_workflow"
              and entry is None and not statement.decorator_list):
            entry = statement
        else:
            return None, {}
    if entry is None or any((entry.args.posonlyargs, entry.args.args, entry.args.kwonlyargs,
                             entry.args.vararg, entry.args.kwarg)):
        return None, {}
    body = _without_docstring(entry.body)
    if len(body) == 1 and isinstance(body[0], ast.Return):
        return body[0].value, imports
    return None, {}


def _helper_name(call: ast.AST, imports: dict[str, str]) -> str | None:
    if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
        return imports.get(call.func.id)
    return None


def _literal_options(call: ast.Call) -> dict:
    options = {}
    for argument in call.keywords:
        value = ast.literal_eval(argument.value)
        fields = {argument.arg: value} if argument.arg else value
        if (not isinstance(fields, dict) or any(not isinstance(key, str) for key in fields)
                or options.keys() & fields.keys()):
            raise ValueError("工作流参数无效。")
        options.update(fields)
    return options


def _literal_workflow(expression, imports, module_objects, issues) -> dict:
    if isinstance(expression, ast.Dict):
        return ast.literal_eval(expression)
    if _helper_name(expression, imports) != "workflow":
        raise ValueError("工作流由 Python 代码动态生成。")
    steps = []
    for row, call in enumerate(expression.args, 1):
        helper = _helper_name(call, imports)
        if helper not in _SUPPORTED_HELPERS or helper == "workflow":
            raise ValueError("工作流步骤由 Python 代码动态生成。")
        args = [ast.literal_eval(argument) for argument in call.args]
        options = _literal_options(call)
        if helper == "action" and options.get("step_options") is not None:
            if not isinstance(options["step_options"], dict):
                raise ValueError("动作步骤参数必须是字典。")
        if helper == "script" and not isinstance(args[0] if args else options.get("path"), str):
            raise ValueError("脚本路径必须为文本。")
        if helper in _MODULE_HELPERS:
            slot, category = _MODULE_HELPERS[helper]
            if len(args) > 1 or (args and "name" in options):
                raise ValueError("模块名称参数无效。")
            name = args[0] if args else options.pop("name")
            if not isinstance(name, str):
                raise ValueError("模块名称必须为文本。")
            try:
                binding = workflow_code._module_binding(name, category, module_objects)
            except ValueError:
                issues.append(f"第 {row} 行模块缺失、重名或不可用：{name}")
                binding = {"module_name": name}
            steps.append(workflow_code._step(helper, options, **{slot: binding}))
        else:
            steps.append(_STEP_HELPERS[helper](*args, **options))
    return workflow_code.workflow(*steps, **_literal_options(expression))


def _validate_display_fields(raw: dict) -> None:
    for field in ("start_resolution", "end_resolution"):
        style = raw.get(field)
        if style is not None and (not isinstance(style, dict) or not isinstance(style.get("name", ""), str)):
            raise ValueError(f"工作流参数无效：{field}")
    processes = raw.get("foreground_minimize_processes")
    if processes is not None and not isinstance(processes, list):
        raise ValueError("工作流防遮挡进程必须为列表。")
    if not isinstance(raw.get("steps"), list):
        raise ValueError("工作流步骤必须是列表。")
    for step in raw["steps"]:
        if not isinstance(step, dict):
            raise ValueError("工作流步骤必须是字典。")
        for field, expected in (("script", str), ("action", dict), ("config", dict)):
            if (value := step.get(field)) is not None and not isinstance(value, expected):
                raise ValueError(f"步骤参数无效：{field}")
        int(step.get("repeats", 1) or 1)
        int(step.get("repeat_interval_ms", 0) or 0)


def _resolve_references(raw: dict, source: Path, issues: list[str], references: ScriptReferences) -> dict:
    # A stale binding should not remove the preview of the other source rows.
    resolved = deepcopy(raw)
    try:
        folder = workflow_code._restore_workflow_metadata(resolved, source, references=references)
        resolved = workflow_code._anchor_paths(resolved, folder)
    except (AttributeError, KeyError, OSError, OverflowError, RuntimeError, TypeError, ValueError):
        issues.append("部分引用无法校验，请在源码中检查。")
        resolved = raw
    for row, step in enumerate(resolved["steps"], 1):
        if (step.get("kind") or "script") != "script" or not step.get("enabled", True):
            continue
        path = step.get("script")
        if not path and isinstance(action := step.get("action"), dict):
            field = {"python_script": "path", "script_ref": "script"}.get(str(action.get("type")))
            path = action.get(field) if field else None
        if path:
            try:
                if isinstance(path, str) and (source.parent / path).is_file():
                    continue
            except (OSError, ValueError):
                pass
            issues.append(f"第 {row} 行脚本缺失")
    return resolved


def load_workflow_preview(source: Path, module_objects: dict, *,
                          library: Iterable[LibraryItem] | None = None) -> tuple[Workflow | None, str]:
    """Read rows and warnings without importing the file or calling its builder."""
    issues = []
    try:
        tree = ast.parse(source.read_bytes(), filename=str(source))
        expression, imports = _return_expression(tree)
        raw = _literal_workflow(expression, imports, module_objects, issues)
        raw.setdefault("name", source.stem)
        _validate_display_fields(raw)
        resolved = _resolve_references(raw, source, issues, ScriptReferences(library))
        _validate_display_fields(resolved)
        preview = Workflow.from_dict(resolved)
    except (KeyError, OSError, OverflowError, RecursionError, SyntaxError, TypeError, ValueError):
        return None, "无法静态预览，请检查源码参数。动态步骤在运行后显示。"
    return preview, " ".join(issues[:2])
