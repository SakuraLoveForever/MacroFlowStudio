"""Module-to-script operations shared by both editors and the CLI."""
from __future__ import annotations

from pathlib import Path

from macroflow.core.models import ACTION_ID_KEY, ensure_action_ids
from macroflow.core.module_schema import resolve_bound_module
from macroflow.core.modules import module_action_for_key
from macroflow.core.storage import (
    SCRIPT_CATEGORY_DIRS,
    load_app_settings,
    load_script,
    load_module_objects,
    resolve_path,
    save_script,
)
from macroflow.services.library import ScriptReferences

def pinyin_sort_key(value: str) -> tuple[str, str]:
    from pypinyin import lazy_pinyin

    text = str(value).strip()
    return ("".join(lazy_pinyin(text)).casefold(), text.casefold())


def valid_scripts_in(root: Path, *, references: ScriptReferences | None = None) -> list[Path]:
    if not root.is_dir():
        return []
    references = ScriptReferences() if references is None else references
    paths: dict[str, Path] = {}
    for path in (*root.rglob("*.json"), *root.rglob("*.py")):
        try:
            resolved = path.resolve()
            load_script(resolved, strict=True, references=references)
        except (OSError, RuntimeError, ValueError, SyntaxError, TypeError, AttributeError, OverflowError):
            continue
        paths[str(resolved).casefold()] = resolved
    return sorted(paths.values(), key=lambda path: pinyin_sort_key(path.stem))


def configured_script_files(settings: dict | None = None) -> list[Path]:
    settings = settings or load_app_settings()
    paths: dict[str, Path] = {}
    references = ScriptReferences()
    for _, setting_key, default in SCRIPT_CATEGORY_DIRS:
        value = settings.get(setting_key, default)
        if not isinstance(value, str) or not value.strip().strip('"').strip():
            continue
        try:
            scripts = valid_scripts_in(resolve_path(value), references=references)
        except (OSError, RuntimeError, ValueError):
            continue
        for path in scripts:
            paths[str(path).casefold()] = path
    return sorted(paths.values(), key=lambda path: pinyin_sort_key(path.stem))


def prepend_module_to_scripts(key: str, category: str,
                              script_paths: list[str | Path]) -> tuple[int, list[Path], list[tuple[Path, str]]]:
    """Insert one module at row 1 of selected scripts and report added/skipped/errors."""
    added = 0
    skipped: list[Path] = []
    errors: list[tuple[Path, str]] = []
    modules = load_module_objects()
    module_obj = modules.get(key)
    if module_obj is None or module_obj.get("module_kind") != "action":
        return 0, [], [
            (Path(raw_path), "脚本只能绑定动作模块，不能直接插入识别模块")
            for raw_path in script_paths
        ]
    try:
        bound = resolve_bound_module(module_obj, modules)
    except ValueError as exc:
        return 0, [], [(Path(raw_path), str(exc)) for raw_path in script_paths]
    category = module_obj['category']
    if bound.get("recognize") == "number":
        return 0, [], [
            (Path(raw_path), "读取数字需要为每个脚本行设置比较值和两路跳转，不能批量加入")
            for raw_path in script_paths
        ]
    if module_obj is not None and not module_obj.get("enabled", True):
        return 0, [], [
            (Path(raw_path), "模块已禁用，不能插入到脚本")
            for raw_path in script_paths
        ]
    references = ScriptReferences()
    for raw_path in script_paths:
        path = Path(raw_path)
        try:
            script = load_script(path, references=references)
            if category in ("workflow_global", "script_global", "global") and (
                script.is_global or str(script.settings.get("category", "")) in (
                    "global", "workflow_global", "script_global",
                )
                or bool(script.settings.get("trigger"))
            ):
                skipped.append(path)
                continue
            ensure_action_ids(script.actions)
            action = module_action_for_key(key, category, module_obj, modules)
            if category in ("script_global", "global"):
                action["jump_row"] = 2
                if script.actions:
                    action["jump_action_id"] = str(
                        script.actions[0].get(ACTION_ID_KEY, "")
                    ).strip()
            script.actions.insert(0, action)
            ensure_action_ids(script.actions)
            save_script(script, path, references=references)
            added += 1
        except Exception as exc:
            errors.append((path, str(exc)))
    return added, skipped, errors


def remove_module_from_scripts(key: str,
                               script_paths: list[str | Path]) -> tuple[int, list[Path], list[tuple[Path, str]]]:
    """Remove every top-level row referencing one module from selected scripts."""
    removed = 0
    untouched: list[Path] = []
    errors: list[tuple[Path, str]] = []
    references = ScriptReferences()
    for raw_path in script_paths:
        path = Path(raw_path)
        try:
            script = load_script(path, references=references)
            before = len(script.actions)
            script.actions = [
                action for action in script.actions
                if str(action.get("module_key", "")).strip() != key
            ]
            if len(script.actions) == before:
                untouched.append(path)
                continue
            ensure_action_ids(script.actions)
            save_script(script, path, references=references)
            removed += 1
        except Exception as exc:
            errors.append((path, str(exc)))
    return removed, untouched, errors


def find_module_references(key: str, script_paths: list[str | Path], *, strict: bool = False) -> list[dict]:
    """Return every top-level script action referencing the module, in order."""
    references: list[dict] = []
    script_references = ScriptReferences()
    for raw_path in script_paths:
        path = Path(raw_path)
        try:
            script = load_script(path, strict=True, references=script_references)
        except (OSError, ValueError, SyntaxError, TypeError, AttributeError, OverflowError) as exc:
            if strict:
                raise ValueError(f"无法读取脚本 {path}：{exc}") from exc
            continue
        for index, action in enumerate(script.actions):
            if (action.get("module_ref")
                    and str(action.get("module_key", "")).strip() == key):
                references.append({"path": path, "index": index, "action": action})
    return references


def module_usage_counts(key: str, script_paths: list[str | Path]) -> dict[Path, int]:
    """Per-script count of top-level rows referencing one module."""
    counts: dict[Path, int] = {}
    for reference in find_module_references(key, script_paths):
        path = Path(reference["path"])
        counts[path] = counts.get(path, 0) + 1
    return counts


def remove_module_references(references: list[dict]) -> tuple[int, list[Path], list[tuple[Path, str]]]:
    """Remove only the supplied reference locations, grouped by script."""
    grouped: dict[Path, list[int]] = {}
    for reference in references:
        grouped.setdefault(Path(reference["path"]), []).append(int(reference["index"]))
    changed = 0
    untouched: list[Path] = []
    errors: list[tuple[Path, str]] = []
    script_references = ScriptReferences()
    for path, indices in grouped.items():
        try:
            script = load_script(path, references=script_references)
            valid = {index for index in indices if 0 <= index < len(script.actions)}
            if not valid:
                untouched.append(path)
                continue
            script.actions = [
                action for index, action in enumerate(script.actions)
                if index not in valid
            ]
            ensure_action_ids(script.actions)
            save_script(script, path, references=script_references)
            changed += len(valid)
        except Exception as exc:
            errors.append((path, str(exc)))
    return changed, untouched, errors


def image_inventory(objects: dict[str, dict], directory=None, status: str = "all") -> list[dict]:
    """Module image directory listing filtered by adoption status."""
    from macroflow.core.storage import load_module_images_dir, module_image_inventory

    folder = directory or load_module_images_dir()
    rows = module_image_inventory(folder, objects or {})
    if status == "adopted":
        return [row for row in rows if row.get("module_keys")]
    if status == "unused":
        return [row for row in rows if not row.get("module_keys")]
    return rows
