"""Read native text scripts and save/copy Python scripts without executing them."""
from __future__ import annotations

import ast
from codecs import BOM_UTF8
from io import BytesIO
from itertools import accumulate
from pathlib import Path
import tokenize

from .core import storage
from .script_literals import literal_keyword_nodes
from .script_render import relative_script_path, render_action_plan
from .script_sidecar import save_legacy_plan
from .script_source import atomic_write, load_action_plan
from .script_metadata import plan_call, plan_entry, script_metadata_path
from .core.library_model import is_script_name


def save_action_plan(script, target: Path, *, keep_sidecar: bool = True, references=None) -> Path:
    if target.is_file():
        tree = storage.read_python_entry(target)
        entry = plan_entry(tree)
        if entry is None:
            raise ValueError("手写 脚本源码请在外部编辑器保存。")
        if keep_sidecar and script_metadata_path(target).is_file() and not plan_call(tree, entry)[1].keywords:
            return save_legacy_plan(script, target, references=references)
    content = render_action_plan(script, target)
    tree = ast.parse(content, filename=str(target))
    load_action_plan(target, tree, plan_entry(tree), references=references)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(target, content)
    return target


def _constant_node(node, constants):
    return constants.get(node.id, node) if isinstance(node, ast.Name) else node


def _script_reference_nodes(imports, call, constants):
    for action in call.args:
        if not isinstance(action, ast.Call) or not isinstance(action.func, ast.Name):
            continue
        try:
            named = literal_keyword_nodes(action)
        except ValueError:
            continue
        function = imports.get(action.func.id)
        if function == "run_script":
            argument = action.args[0] if action.args else named.get("path")
            value = _constant_node(argument, constants)
            if isinstance(value, ast.Constant) and isinstance(value.value, str) and not is_script_name(value.value):
                yield argument, True
        elif function == "action":
            kind = _constant_node(action.args[0] if action.args else named.get("kind"), constants)
            if isinstance(kind, ast.Constant) and kind.value == "script_ref":
                yield named.get("script"), False
    for node in ast.walk(call):
        if isinstance(node, ast.Dict):
            items = {key.value: value for key, value in zip(node.keys, node.values)
                     if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            kind = items.get("type")
            if isinstance(kind, ast.Constant) and kind.value == "script_ref":
                yield items.get("script"), False


def remap_action_plan_references(path: Path, replacements: dict[Path, str]) -> int:
    """Replace explicit paths in Studio-generated sources without rewriting user edits."""
    _, rewritten, changed = prepare_action_plan_reference_remap(path, replacements)
    if rewritten is not None:
        atomic_write(path, rewritten)
    return changed


def prepare_action_plan_reference_remap(path: Path, replacements: dict[Path, str]) -> tuple[bytes | None, bytes | None, int]:
    """Prepare explicit-path edits without writing or executing user source."""
    try:
        raw = path.read_bytes()
        tree = ast.parse(raw, filename=str(path))
        entry = plan_entry(tree)
        if entry is None:
            return None, None, 0
        imports, call, constants = plan_call(tree, entry)
        if not call.keywords:
            return None, None, 0
        encoding, _ = tokenize.detect_encoding(BytesIO(raw).readline)
        content = raw.decode(encoding).encode("utf-8")
    except (FileNotFoundError, SyntaxError, ValueError):
        return None, None, 0
    offsets = list(accumulate(map(len, content.splitlines(keepends=True)), initial=0))
    edits = {}
    for node, relative in _script_reference_nodes(imports, call, constants):
        value = _constant_node(node, constants)
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str) or not value.value.strip():
            continue
        current = path.parent / value.value if relative else storage.resolve_path(value.value)
        replacement = replacements.get(current.resolve())
        if replacement is None:
            continue
        if relative:
            replacement = relative_script_path(storage.resolve_path(replacement), path.parent)
        start = offsets[node.lineno - 1] + node.col_offset
        end = offsets[node.end_lineno - 1] + node.end_col_offset
        literal = repr(replacement).encode("utf-8")
        if edits.setdefault((start, end), literal) != literal:
            raise ValueError(f"脚本引用位置有冲突：{path}")
    if edits:
        preceding = len(content)
        for (start, end), replacement in sorted(edits.items(), reverse=True):
            if not 0 <= start < end <= preceding:
                raise ValueError(f"脚本引用位置重叠或无效：{path}")
            content = content[:start] + replacement + content[end:]
            preceding = start
        rewritten = content.decode("utf-8").encode(encoding, errors="backslashreplace")
        try:
            compile(rewritten, str(path), "exec")
        except SyntaxError as exc:
            raise ValueError(f"重写脚本引用后语法无效：{path}") from exc
        return raw, rewritten, len(edits)
    return None, None, 0


def copy_logic_source(source: Path, target: Path, *, contents: bytes | None = None) -> None:
    """Copy a handwritten entry (or its edit buffer) and its source dependencies."""
    contents = source.read_bytes() if contents is None else contents
    definition = storage.read_python_logic_buffer(source, contents)
    dependencies = {}
    if source.parent != target.parent:
        pending = [source]
        seen = set()
        while pending:
            module = pending.pop()
            if module in seen:
                continue
            seen.add(module)
            data = contents if module == source else module.read_bytes()
            for node in ast.walk(ast.parse(data)):
                if isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module]
                else:
                    continue
                for name in names:
                    local = source.parent.joinpath(*name.split("."))
                    package = source.parent / name.split(".", 1)[0]
                    if (package / "__init__.py").is_file():
                        pending.extend(package.rglob("*.py"))
                    for candidate in (local.with_suffix(".py"), local / "__init__.py"):
                        if candidate.is_file():
                            pending.append(candidate)
        for declaration in definition.actions[0].get("dependencies", {}).get("files", []):
            asset = (source.parent / declaration).resolve()
            if not asset.is_relative_to(source.parent) or not asset.exists():
                raise ValueError(f"依赖文件必须存在于源码目录内：{declaration}")
            if asset.is_dir():
                seen.update(path for path in asset.rglob("*") if path.is_file())
            else:
                seen.add(asset)
        seen.discard(source)
        seen.update(companion for path in tuple(seen) if path.suffix.casefold() == ".py"
                    and (companion := script_metadata_path(path)).is_file())
        for asset in seen:
            if not asset.resolve().is_relative_to(source.parent):
                raise ValueError(f"依赖文件不能链接到源码目录外：{asset.name}")
            destination = target.parent / asset.relative_to(source.parent)
            data = asset.read_bytes()
            if destination == target or (destination.exists() and destination.read_bytes() != data):
                raise ValueError(f"另存会覆盖不同的依赖文件：{destination}")
            dependencies[destination] = data
    target.parent.mkdir(parents=True, exist_ok=True)
    for destination, data in dependencies.items():
        if not destination.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(destination, data)
    atomic_write(target, contents)


def read_text_actions(path: Path) -> list[dict]:
    """Decode and validate commands, preserving source line diagnostics."""
    from .core.text_script import parse_command
    from .services.actions import validate_action

    actions = []
    data = path.read_bytes().removeprefix(BOM_UTF8)
    for number, raw_line in enumerate(data.splitlines(), start=1):
        try:
            line = raw_line.decode("utf-8").strip()
            if line and not line.startswith("#"):
                action = parse_command(line)
                if errors := validate_action(action):
                    raise ValueError(errors[0])
                actions.append(action)
        except UnicodeDecodeError:
            raise ValueError(f"{path} 第 {number} 行：文件必须使用 UTF-8 编码。") from None
        except ValueError as exc:
            raise ValueError(f"{path} 第 {number} 行：{exc}") from None
    return actions
