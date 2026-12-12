"""Script/workflow discovery for the authoring shell.

The library reads paths and metadata without executing scripts. Text files are
validated before indexing because the script folders may also contain notes.
"""
from __future__ import annotations

import ast
from collections.abc import Callable, Iterable
from functools import cache, cached_property
from itertools import chain
import json
import os
from pathlib import Path

from macroflow.core import storage
from macroflow.core.library_model import LibraryItem, is_script_name
from macroflow.core.script_paths import _path_parts


SCRIPT_TYPE_LABELS = storage.SCRIPT_CATEGORY_LABELS
_LEVEL_NAME_TYPES = {
    "challenge": ("挑战", "丧尸围城", "勇者试炼", "禁区"),
    "event": ("摸金", "mojin", "霓虹之夜", "贪婪试炼"),
    "mainline": ("主线", "工业区", "城市突袭", "玛雅迷踪", "沙漠奇兵", "地狱之城",
                 "海岛魅影", "霓幻城寨", "霓虹城寨", "北域雪国"),
}
_MAINLINE_SWEEPS = ("扫荡村庄", "扫荡古堡", "扫荡城堡", "扫荡教堂", "扫荡采石场", "扫荡霓虹")
_MAINLINE_SHORT_NAMES = ("工业", "城市", "玛雅", "沙漠")
_DIRECT_SOURCE_EXAMPLES = {"mojin_actions", "ssjj_follow_route", "ssjj_rift_exit"}


class ScriptReferences:
    """Resolve source references against one snapshot of the Studio script library."""

    def __init__(self, library: Iterable[LibraryItem] | None = None):
        self._library = library

    @cached_property
    def _by_name(self) -> dict[str, set[Path]]:
        library = self._library
        if library is None:
            library = discover_library(storage.load_app_settings(), studio_scripts=True)
        names: dict[str, set[Path]] = {}
        for item in library:
            if item.kind == "script":
                names.setdefault(item.name.casefold(), set()).add(item.path.resolve())
        return names

    def resolve(self, reference: str | Path, folder: Path, *, expected: Path | None = None) -> Path:
        reference = str(reference)
        if not is_script_name(reference):
            return (folder / reference).resolve()
        paths = self._by_name.get(reference.casefold(), set())
        if not paths:
            raise ValueError(f"脚本库中不存在名为「{reference}」的脚本。")
        if len(paths) > 1:
            choices = "、".join(storage.display_path(path) for path in sorted(paths))
            raise ValueError(f"脚本「{reference}」重名，请指定文件路径：{choices}")
        target, = paths
        if expected is not None and expected.exists() and expected.resolve() != target:
            raise ValueError(f"脚本名称「{reference}」已指向其他文件，请确认后指定文件路径。")
        return target

    def shorten(self, target: Path, folder: Path) -> str:
        target = target.resolve()
        name = target.stem
        if is_script_name(name) and self._by_name.get(name.casefold()) == {target}:
            return name
        try:
            relative = Path(os.path.relpath(target, folder)).as_posix()
        except ValueError:  # Windows paths on separate volumes.
            return target.as_posix()
        return f"./{relative}" if is_script_name(relative) else relative


def script_type_for_picker(path: str | Path | None, *, name: str | None = None,
                           category: str = "", script_type: str | None = None,
                           settings: dict | None = None) -> str:
    """Classify by save directory. Python source files can declare their category."""
    folder_category = _category(path, settings)
    if folder_category:
        return folder_category
    return _script_type_from_metadata(path, name=name, category=category, script_type=script_type)


def _script_type_from_metadata(path: str | Path | None, *, name: str | None = None,
                               category: str = "", script_type: str | None = None) -> str:
    if isinstance(category, str) and category in SCRIPT_TYPE_LABELS:
        return category
    if path is None or Path(path).suffix.casefold() != ".py":
        return "level"
    if isinstance(script_type, str) and script_type in SCRIPT_TYPE_LABELS:
        return script_type
    for label in (name or "", Path(path).stem):
        label = label.casefold()
        for key, words in _LEVEL_NAME_TYPES.items():
            if any(word in label for word in words):
                return key
        if label.startswith(_MAINLINE_SWEEPS):
            return "mainline"
        if any(label.startswith(part) and label[len(part):len(part) + 1].isdigit()
               for part in _MAINLINE_SHORT_NAMES):
            return "mainline"
    return "level"


def _json_script_settings(path: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    settings = document.get("settings") if isinstance(document, dict) else None
    return settings if isinstance(settings, dict) else {}


def _python_assignment(tree: ast.Module, key: str) -> ast.expr | None:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == key
                                              for target in node.targets):
            return node.value
    return None


def _python_script_type(tree: ast.Module) -> str | None:
    value = _python_assignment(tree, "MACROFLOW")
    try:
        metadata = ast.literal_eval(value) if value is not None else None
    except (TypeError, ValueError):
        return None
    script_type = metadata.get("script_type") if isinstance(metadata, dict) else None
    return script_type if isinstance(script_type, str) else None


def _is_studio_source_entry(path: Path, tree: ast.Module) -> bool:
    name = path.stem.casefold()
    if name in _DIRECT_SOURCE_EXAMPLES or name.startswith(("_", ".", "test_", "debug_")):
        return False
    if _python_assignment(tree, "PLUGIN") is not None:
        return False
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "build_script":
            return True
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            args = node.args
            positional = len(args.posonlyargs) + len(args.args)
            if (positional or args.vararg) and positional - len(args.defaults) <= 1 and all(
                    default is not None for default in args.kw_defaults):
                return True
    return False


def _category(path: str | Path | None, settings: dict | None) -> str:
    try:
        return storage.script_category_from_dir(path, settings)
    except (OSError, ValueError):
        return ""


def _is_reserved(path: Path, reserved: tuple[tuple[str, ...], ...]) -> bool:
    parts = _path_parts(path)
    return any(parts[:len(root)] == root for root in reserved)


def _resolve(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _can_scan_local(path: Path, reserved: tuple[tuple[str, ...], ...]) -> bool:
    if _is_reserved(path, reserved):
        return False
    resolved = _resolve(path)
    return resolved is not None and not _is_reserved(resolved, reserved)


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise InterruptedError('资料库刷新已取消')


def _local_script_paths(root: Path, reserved: tuple[tuple[str, ...], ...], cancelled=None):
    _check_cancelled(cancelled)
    if not _can_scan_local(root, reserved):
        return
    for directory, subdirs, files in root.walk():
        _check_cancelled(cancelled)
        subdirs[:] = [name for name in _checked_paths(subdirs, cancelled)
                      if _can_scan_local(directory / name, reserved)]
        for name in files:
            _check_cancelled(cancelled)
            if name.lower().endswith((".json", *storage.SCRIPT_SOURCE_SUFFIXES)):
                yield directory / name


def _checked_paths(paths, cancelled):
    for path in paths:
        _check_cancelled(cancelled)
        yield path


def _cancellable_document_paths(root, suffixes, cancelled):
    # Path.rglob can traverse many empty directories before yielding a candidate.
    # Walk exposes directory boundaries without changing symlink traversal policy.
    _check_cancelled(cancelled)
    for directory, _subdirs, files in root.walk():
        _check_cancelled(cancelled)
        for name in files:
            _check_cancelled(cancelled)
            if os.path.normcase(name).endswith(suffixes):
                yield directory / name


def _import_roots(imports, name, cancelled):
    if cancelled is None:
        return sorted(imports.glob(f'*/{name}'))
    roots = []
    try:
        for folder in imports.iterdir():
            _check_cancelled(cancelled)
            path = folder / name
            try:
                if folder.is_dir() and path.exists():
                    roots.append(path)
            except InterruptedError:
                raise
            except OSError:
                continue  # One inaccessible bundle must not hide later bundles.
    except InterruptedError:
        raise
    except OSError:
        pass  # Match pathlib glob's suppressed filesystem errors.
    return sorted(roots)


def discover_library(settings: dict | None = None, *, studio_scripts: bool = False,
                     cancelled: Callable[[], bool] | None = None) -> list[LibraryItem]:
    """Return scripts, then workflows, sorted case-insensitively per root.

    Local scripts can live in the default script tree or a configured category directory.
    Installed bundles contribute their script and workflow documents. Studio also
    classifies scripts and includes runnable Python script and workflow entries.
    """
    _check_cancelled(cancelled)
    items: list[LibraryItem] = []
    seen: set[Path] = set()
    imports = storage.BASE_DIR / "imports"
    imported_category_root = _resolve(imports)

    @cache
    def category_index():
        try:
            return storage.script_category_index(settings)
        except (OSError, ValueError):
            return None

    workflow_root = storage.WORKFLOWS_DIR
    direct_scripts = storage.SCRIPTS_DIR / "python"
    direct_roots = tuple(_path_parts(path) for path in (direct_scripts, _resolve(direct_scripts) or direct_scripts))
    reserved_roots = (workflow_root, imports) if studio_scripts else (workflow_root, imports, direct_scripts)
    reserved = tuple(_path_parts(path) for path in
                     (*reserved_roots, *(_resolve(path) or path for path in reserved_roots)))
    local_scripts = [storage.SCRIPTS_DIR]
    for _, setting_key, _ in storage.SCRIPT_CATEGORY_DIRS:
        value = (settings or {}).get(setting_key)
        if not isinstance(value, str) or not value.strip().strip('"').strip():
            continue
        try:
            root = storage.resolve_path(value)
        except (OSError, ValueError):
            continue
        if root not in local_scripts:
            local_scripts.append(root)
    roots = [(root, "script", True) for root in local_scripts]
    roots.extend((root, "script", False) for root in _import_roots(imports, 'scripts', cancelled))
    roots.append((workflow_root, "workflow", False))
    roots.extend((root, "workflow", False) for root in _import_roots(imports, 'workflows', cancelled))
    for root, kind, local in roots:
        _check_cancelled(cancelled)
        if local:
            paths = _local_script_paths(root, reserved, cancelled)
        elif cancelled is not None:
            suffixes = ('.json', '.py') if kind == 'workflow' and studio_scripts else ('.json',)
            paths = _cancellable_document_paths(root, suffixes, cancelled)
        elif kind == "workflow" and studio_scripts:
            paths = chain(root.rglob("*.json"), root.rglob("*.py"))
        else:
            paths = root.rglob("*.json")
        for path in sorted(
            _checked_paths(paths, cancelled),
            key=lambda item: (item.suffix.lower() != ".json", str(item).casefold()),
        ):
            _check_cancelled(cancelled)
            try:
                if not path.is_file():
                    continue
            except (OSError, ValueError):
                continue
            resolved = _resolve(path)
            if resolved is None or resolved in seen or (local and _is_reserved(resolved, reserved)):
                continue
            suffix = path.suffix.lower()
            python = suffix == ".py"
            direct = local and (_is_reserved(path, direct_roots) or _is_reserved(resolved, direct_roots))
            if direct and suffix == ".json":
                continue  # The Python source folder also holds routes and other companion data.
            if python and kind == "workflow":
                try:
                    storage.validate_python_workflow_source(resolved)
                except (OSError, ValueError):
                    continue
            elif python:
                try:
                    tree = storage.read_python_entry(path)
                except (OSError, SyntaxError, ValueError):
                    continue
                if direct and not _is_studio_source_entry(path, tree):
                    continue
            elif suffix == ".txt":
                try:
                    if not storage.load_script(path).actions:
                        continue
                except (OSError, ValueError):
                    continue
            index = category_index()
            category = index.category(resolved) if index is not None else ""
            if not category and index is not None and imported_category_root is not None:
                category = index.imported_category(resolved, imported_category_root)
            if studio_scripts and kind == "script":
                document_settings = _json_script_settings(path) if suffix == ".json" and not category else {}
                if python and not category:
                    from macroflow.script_metadata import plan_entry, read_action_plan_settings

                    if entry := plan_entry(tree):
                        try:
                            document_settings = read_action_plan_settings(path, tree, entry)
                        except (OSError, ValueError):
                            continue
                category = category or _script_type_from_metadata(
                    path,
                    category=document_settings.get("category", ""),
                    script_type=_python_script_type(tree) if python else None,
                )
            seen.add(resolved)
            items.append(LibraryItem(
                kind=kind,
                path=path,
                    name=path.stem,
                category=category,
                detail=str(path.parent.relative_to(storage.BASE_DIR)) if path.is_relative_to(storage.BASE_DIR) else str(path.parent),
            ))
    _check_cancelled(cancelled)
    return items
