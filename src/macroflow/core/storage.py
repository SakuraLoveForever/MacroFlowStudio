from __future__ import annotations

import ast
import copy
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha1
from pathlib import Path
from typing import TypeVar

from macroflow.core.models import END_CURRENT_SCRIPT_LABEL, MacroScript, Workflow
from macroflow.core.resolution import DEFAULT_RESOLUTION_STYLES
from .client_mode import is_runner
from .script_paths import SCRIPT_SOURCE_SUFFIXES, ScriptCategoryIndex


T = TypeVar("T", MacroScript, Workflow)
_logger = logging.getLogger(__name__)
_module_snapshot = ContextVar('module_snapshot', default=None)


@contextmanager
def module_snapshot(modules: dict[str, dict]):
    """Use an isolated module draft for one diagnostic execution thread."""
    token = _module_snapshot.set(copy.deepcopy(modules))
    try:
        yield
    finally:
        _module_snapshot.reset(token)


def app_dir() -> Path:
    """数据目录：打包版为 exe 同目录；源码版为项目根（src/ 的上级）。

    源码结构为 src/macroflow/core/storage.py，向上四级即项目根——运行时
    数据（scripts/workflows/images/backups/app_settings.json 等）始终生成
    在项目根目录，与打包版的“exe 同目录”语义一致，源码与数据互不污染。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent.parent


BASE_DIR = app_dir()
SCRIPTS_DIR = BASE_DIR / "scripts"
# 方向类别的默认脚本目录；快捷键支持全部脚本类别。
DIRECTION_SCRIPTS_DIR = "scripts/方向"
WORKFLOWS_DIR = BASE_DIR / "workflows"
IMAGES_DIR = BASE_DIR / "images"
SETTINGS_PATH = BASE_DIR / ("runner_settings.json" if is_runner() else "app_settings.json")
OVERWRITTEN_BACKUPS_DIR = BASE_DIR / "backups" / "overwritten"
TEMPLATE_REGIONS_PATH = BASE_DIR / "template_regions.json"
MODULE_SETTINGS_PATH = BASE_DIR / "module_settings.json"
MODULE_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp"}

# 已发布数据里出现过的文件改名。配置文件本身会逐步写回新路径，解析器
# 同时保留读取旧配置的能力，避免用户升级后第一次运行就被路径错误打断。
LEGACY_REFERENCE_ALIASES = {
    "scripts/切换/跳过结算界面.json": "scripts/关卡/跳过结算界面.json",
    "scripts/全局/聊天前_星愿值确定检测.json": "scripts/切换/聊天前_星愿值确定检测.json",
    "images/部分/退出冒险频道.png": "images/部分/退出冒险频道的确定.png",
    "images/部分/以钛工坊.png": "images/部分/以太工坊.png",
    "images/部分/不再提醒.png": "images/部分/神器不再提醒.png",
}


def ensure_dirs() -> None:
    for folder in (SCRIPTS_DIR, WORKFLOWS_DIR, IMAGES_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def safe_name(name: str, fallback: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return text or fallback


def _write_json(path: Path, value) -> None:
    """Replace a JSON file only after the entire new document has been written."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                break
            except OSError as error:
                # Windows readers may briefly open the destination without
                # FILE_SHARE_DELETE. Keep the complete temporary file and retry
                # only that atomic replacement, never the caller's operation.
                if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 5:
                    raise
                time.sleep(.01 * 2 ** attempt)
    finally:
        Path(temporary).unlink(missing_ok=True)


def save_script(script: MacroScript, path: Path | None = None, *, keep_sidecar: bool = True, references=None) -> Path:
    if path is not None:
        path = Path(path)
        if path.suffix.lower() == ".txt":
            raise ValueError("文本脚本请在外部编辑器保存。")
        if path.suffix.lower() == ".pyc":
            raise ValueError("编译的内置脚本为只读文件。")
        if path.suffix.lower() == ".py":
            from macroflow.script_files import save_action_plan

            return save_action_plan(script, path, keep_sidecar=keep_sidecar, references=references)
    ensure_dirs()
    path = path or SCRIPTS_DIR / f"{safe_name(script.name, 'script')}.json"
    _write_json(path, script.to_dict())
    return path


def archive_overwritten_script(source: str | Path) -> Path | None:
    """覆盖保存前保留旧版本：复制到 backups/overwritten/（时间戳历史）。

    同一脚本每次被覆盖都留下独立历史文件（backups/overwritten/相对路径/
    时间戳_原文件名.json），可随时找回被覆盖的版本；脚本目录之外的路径
    归入 external/<摘要>/ 下。复制失败时返回 None（不阻断覆盖保存本身）。
    """
    try:
        source_path = Path(source).resolve()
        if not source_path.is_file():
            return None
        try:
            relative = source_path.relative_to(BASE_DIR.resolve())
            folder = OVERWRITTEN_BACKUPS_DIR / relative.parent
        except ValueError:
            digest = sha1(str(source_path).casefold().encode("utf-8")).hexdigest()[:12]
            folder = OVERWRITTEN_BACKUPS_DIR / "external" / digest
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        folder.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=folder, prefix=f"{stamp}_", suffix=f"_{source_path.name}")
        os.close(handle)
        target = Path(temporary)
        try:
            shutil.copy2(source_path, target)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        return target
    except OSError:
        return None


def available_script_path(name: str, folder: Path | None = None, *, suffix: str = ".json") -> Path:
    """Return a new script path without ever replacing an existing file."""
    folder = folder or SCRIPTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stem = safe_name(name, "script")
    candidate = folder / f"{stem}{suffix}"
    number = 2
    while candidate.exists() or (suffix == ".py" and candidate.with_suffix(".py.meta").exists()):
        candidate = folder / f"{stem} ({number}){suffix}"
        number += 1
    return candidate


def read_python_entry(path: Path) -> ast.Module:
    """Parse a Python script and require its entry point without executing it."""
    tree = ast.parse(path.read_bytes(), filename=str(path))
    if not any(isinstance(node, ast.FunctionDef) and node.name in ("main", "build_script") for node in tree.body):
        raise ValueError("脚本必须定义 main(ctx) 或 build_script()")
    return tree


def is_python_logic_script(script: MacroScript, path: str | Path | None) -> bool:
    """A handwritten entry uses the worker; a Python action plan uses native playback."""
    if path is None or Path(path).suffix.casefold() != ".py" or len(script.actions) != 1:
        return False
    action = script.actions[0]
    return action.get("type") == "python_script" and action.get("path") == str(Path(path).resolve())


def _python_logic_metadata(path: Path, tree: ast.Module) -> MacroScript:
    action = {"type": "python_script", "path": str(path.resolve())}
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "MACROFLOW" for target in node.targets):
            metadata = ast.literal_eval(node.value)
            if not isinstance(metadata, dict) or any(
                    not isinstance(metadata.get(key, []), list) or any(
                        not isinstance(item, str) for item in metadata.get(key, []))
                    for key in ("files", "modules")):
                raise ValueError("MACROFLOW 的 files/modules 必须是字符串列表")
            action["dependencies"] = metadata
            action["module_bindings"] = {key: key for key in metadata.get("modules", [])}
    return MacroScript(name=path.stem, actions=[action])


def read_python_logic_buffer(path: Path, data: bytes) -> MacroScript:
    """Validate the edited source and its metadata before committing any bytes."""
    from macroflow.script_metadata import plan_entry

    tree = ast.parse(data, filename=str(path))
    compile(tree, str(path), 'exec')
    if plan_entry(tree) is not None or not any(isinstance(node, ast.FunctionDef) and node.name == 'main'
                                               for node in tree.body):
        raise ValueError('独立 脚本需保留 main(ctx) 入口。')
    return _python_logic_metadata(path, tree)


def load_script(path: str | Path, *, strict: bool = False, references=None) -> MacroScript:
    """Read a script without execution. Strict mode also checks the JSON document shape."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".txt":
        from macroflow.core.action_migration import migrate_actions
        from macroflow.script_files import read_text_actions

        return MacroScript(name=path.stem, actions=migrate_actions(read_text_actions(path)))
    if suffix == ".pyc":
        from importlib.machinery import SourcelessFileLoader
        from types import CodeType

        try:
            code = SourcelessFileLoader("macroflow_builtin_script", str(path)).get_code("macroflow_builtin_script")
        except (ImportError, EOFError, ValueError) as exc:
            raise ValueError(f"编译脚本无效：{exc}") from exc
        if not any(isinstance(value, CodeType) and value.co_name == "main" for value in code.co_consts):
            raise ValueError("脚本必须定义 main(ctx)")
        return MacroScript(name=path.stem, actions=[{"type": "python_script", "path": str(path.resolve())}])
    if suffix == ".py":
        tree = read_python_entry(path)
        from macroflow.script_source import load_action_plan
        from macroflow.script_metadata import plan_entry

        entry = plan_entry(tree)
        if entry is not None:
            from macroflow.core.action_migration import migrate_actions

            compile(tree, str(path), "exec")
            plan = load_action_plan(path, tree, entry, references=references)
            plan.actions = migrate_actions(plan.actions)
            return plan
        return _python_logic_metadata(path, tree)
    if strict and suffix != ".json":
        raise ValueError("脚本文件必须使用 .json、.py 或 .txt 扩展名。")
    data = json.loads(path.read_text(encoding="utf-8"))
    if strict and (not isinstance(data, dict) or not isinstance(data.get("actions"), list)
                   or any(not isinstance(action, dict) for action in data["actions"])):
        raise ValueError("JSON 脚本必须包含动作数组。")
    from macroflow.core.action_migration import migrate_structure

    return MacroScript.from_dict(migrate_structure(data))


def save_workflow(workflow: Workflow, path: Path | None = None) -> Path:
    path = path or WORKFLOWS_DIR / f"{safe_name(workflow.name, 'workflow')}.json"
    if path.suffix.casefold() == ".py":
        raise ValueError("无法将工作流数据写入 Python 源文件。")
    ensure_dirs()
    _write_json(path, workflow.to_dict())
    return path


def validate_python_workflow_source(path: Path) -> None:
    """Check source syntax and its declared entry point without evaluating it."""
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
        compile(tree, str(path), "exec")
    except SyntaxError as exc:
        raise ValueError(f"工作流语法错误：{exc}") from exc
    for node in reversed(tree.body):
        if isinstance(node, ast.FunctionDef) and node.name == "build_workflow":
            args = node.args
            if len(args.posonlyargs) + len(args.args) == len(args.defaults) and all(
                    default is not None for default in args.kw_defaults):
                return
            break
    raise ValueError("工作流必须定义可无参调用的 build_workflow()。")


def load_workflow(path: str | Path) -> Workflow:
    from macroflow.core.action_migration import migrate_structure

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Workflow.from_dict(migrate_structure(data))


def migrate_workflow_templates() -> int:
    """一次性迁移：把旧的工作流恢复模板（workflow_templates.json）转成普通工作流文件。

    每个模板写成 workflows/<名称>.json（不覆盖已存在的工作流文件）；迁移成功后旧文件
    改名为 workflow_templates.migrated.json 保留备份，避免重复迁移。返回迁移数量
    （0 表示无需迁移或全部跳过）。
    """
    path = BASE_DIR / "workflow_templates.json"
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    templates = data.get("templates", {}) if isinstance(data, dict) else {}
    if not isinstance(templates, dict):
        return 0
    ensure_dirs()
    migrated = 0
    for name, snapshot in templates.items():
        if not str(name).strip() or not isinstance(snapshot, dict):
            continue
        try:
            from macroflow.core.action_migration import migrate_structure

            workflow = Workflow.from_dict(migrate_structure(snapshot))
        except Exception:
            continue
        target = WORKFLOWS_DIR / f"{safe_name(str(workflow.name or name), 'workflow')}.json"
        if target.is_file():
            continue
        target.write_text(
            json.dumps(workflow.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        migrated += 1
    if migrated:
        try:
            path.rename(BASE_DIR / "workflow_templates.migrated.json")
        except OSError:
            pass
    return migrated


def display_path(path: str | Path) -> str:
    path = Path(path)
    # 配置中的相对路径始终相对于程序/EXE 目录，而不是进程启动目录。
    # 否则从快捷方式、终端或其他目录启动时，同一个模块会被展开成不同
    # 的绝对路径，导致仓库明明有对象却误报“对象不存在”。
    if not path.is_absolute():
        path = BASE_DIR / path
    path = path.resolve()
    try:
        return str(path.relative_to(BASE_DIR))
    except ValueError:
        return str(path)


def resolve_path(path: str | Path) -> Path:
    raw = str(path or "").strip().strip('"')
    normalized = raw.replace("\\", "/")
    alias = LEGACY_REFERENCE_ALIASES.get(normalized.casefold())
    if alias:
        normalized = alias
    value = Path(normalized)
    resolved = value if value.is_absolute() else BASE_DIR / value
    if resolved.exists():
        return resolved
    # 单文件插件改成目录插件后（旧脚本仍指向 <plugin>.py），自动落到 <plugin>/main.py。
    if resolved.suffix.lower() == ".py":
        converted = resolved.with_suffix("") / "main.py"
        if converted.is_file():
            return converted
    # 旧配置可能保存了另一台机器的绝对工程路径。只取 scripts/images 之后的
    # 项目相对部分，避免把任意外部路径错误地映射进当前工程。
    lowered = normalized.casefold()
    for root_name in ("scripts", "images"):
        marker = f"/{root_name}/"
        index = lowered.find(marker)
        if index >= 0:
            relative = normalized[index + 1:]
            relative = LEGACY_REFERENCE_ALIASES.get(relative.casefold(), relative)
            rebased = BASE_DIR / relative
            if rebased.exists():
                return rebased
            if root_name == "scripts":
                matches = list((BASE_DIR / "scripts").rglob(Path(relative).name))
                if len(matches) == 1:
                    return matches[0]
            break
    # 脚本分类目录曾调整过；同名脚本在当前仓库只有一个时可以安全恢复。
    if normalized.casefold().startswith("scripts/"):
        matches = list((BASE_DIR / "scripts").rglob(Path(normalized).name))
        if len(matches) == 1:
            return matches[0]
    return resolved


# 脚本类别 ↔ 脚本目录。脚本的类别就是它所在的目录（保存时按类别写入对应
# 目录），因此判定类别时以目录为准，文件不在任何脚本目录内才用脚本里保存的
# 类别。编辑器、批量加/删脚本的“分类”列共用这份表，避免两处规则不一致。
SCRIPT_CATEGORY_DIRS = (
    ("challenge", "challenge_scripts_dir", "scripts/挑战"),
    ("mainline", "mainline_scripts_dir", "scripts/主线"),
    ("event", "event_scripts_dir", "scripts/活动"),
    ("level", "level_scripts_dir", "scripts/关卡"),
    ("level_pack", "level_pack_scripts_dir", "scripts/关卡封装"),
    ("switch", "switch_scripts_dir", "scripts/切换"),
    ("direction", "direction_scripts_dir", DIRECTION_SCRIPTS_DIR),
)
SCRIPT_CATEGORY_LABELS = {key: Path(default).name for key, _, default in SCRIPT_CATEGORY_DIRS}


def script_category_index(settings: dict | None = None) -> ScriptCategoryIndex:
    """Resolve category directories once for one operation, never across settings changes."""
    roots = (
        (category, (BASE_DIR / Path(str((settings or {}).get(setting_key) or default).strip().strip('"'))).resolve())
        for category, setting_key, default in SCRIPT_CATEGORY_DIRS
    )
    # A category can be configured inside another category's folder.
    return ScriptCategoryIndex(tuple(sorted(roots, key=lambda item: -len(item[1].parts))),
                               tuple(SCRIPT_CATEGORY_LABELS.items()))


def script_category_from_dir(path: str | Path | None, settings: dict | None = None) -> str:
    """脚本所在目录 → 类别键；不在任何脚本目录内时返回空字符串。"""
    if path is None:
        return ""
    try:
        resolved = (BASE_DIR / Path(path)).resolve()
    except (OSError, RuntimeError, ValueError):
        return ""
    index = script_category_index(settings)
    category = index.category(resolved)
    if category:
        return category
    return index.imported_category(resolved, (BASE_DIR / "imports").resolve())


def script_category_for_path(path: str | Path | None, settings: dict | None = None,
                             script: MacroScript | None = None) -> str:
    """脚本文件 → 类别键：先按所在目录，再按脚本里保存的类别。

    调用方没给 script 时会去读这个文件；读不出来（文件损坏/已删除）直接抛错，
    交给调用方处理——把损坏的脚本静默当成“关卡”只会掩盖真正的问题。
    """
    category = script_category_from_dir(path, settings)
    if category:
        return category
    if script is None and path is not None:
        script = load_script(path)
    if script is not None:
        saved = str(script.settings.get("category", "")).strip()
        if saved in SCRIPT_CATEGORY_LABELS:
            return saved
    return "level"


def remap_hotkey_script_bindings(
    bindings: list[dict], old_path: str | Path, new_path: str | Path,
) -> int:
    """Update bindings that point exactly to a renamed script file."""
    old_resolved = resolve_path(old_path).resolve()
    replacement = display_path(new_path)
    updated = 0
    for binding in bindings:
        if not isinstance(binding, dict):
            continue
        raw_path = str(binding.get("script", "")).strip()
        if not raw_path or resolve_path(raw_path).resolve() != old_resolved:
            continue
        binding["script"] = replacement
        updated += 1
    return updated


def remap_script_references(document: object, replacements: dict[Path, str]) -> int:
    """Update script actions and workflow steps using resolved old paths as keys."""
    def visit(value: object, *, workflow_step: bool = False) -> int:
        if isinstance(value, list):
            return sum(visit(item, workflow_step=workflow_step) for item in value)
        if not isinstance(value, dict):
            return 0
        changed = 0
        kind = value.get("kind")
        script_step = kind == "script" or (workflow_step and not kind)
        path = value.get("script")
        if (script_step or value.get("type") == "script_ref") and isinstance(path, str) and path.strip():
            replacement = replacements.get(resolve_path(path).resolve())
            if replacement is not None and replacement != path:
                value["script"] = replacement
                changed = 1
        workflow = not kind and "type" not in value
        return changed + sum(visit(item, workflow_step=workflow and key == "steps") for key, item in value.items())

    return visit(document)


def remap_script_references_in_file(path: Path, replacements: dict[Path, str]) -> int:
    """Write only changed JSON, atomically, retaining unrelated fields."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return 0
    changed = remap_script_references(document, replacements)
    if changed:
        _write_json(path, document)
    return changed


def load_app_settings() -> dict:
    defaults = {
        "sound_enabled": True,
        "mini_window_enabled": True,
        "execution_main_window_topmost": True,
        "main_window_always_on_top": False,
        "record_mode": "auto",
        "floating_notice_position": "顶部居中",
        "repeat": 1,
        "bound_window": None,
        "activation_window_draft_enabled": False,
        "activation_window_draft": None,
        "activation_window_draft_interval_ms": 0,
        "workflow_draft": None,
        "workflow_path": "",
        # 上次关闭时脚本编辑页正在编辑的脚本（启动时自动恢复打开）。
        "last_script_path": "",
        # 上次关闭时编辑器的完整快照，包含尚未手动保存的录制动作和脚本设置。
        "editor_draft": None,
        # 主窗口最后一次关闭时的尺寸与位置。
        "main_window_geometry": "",
        # 快捷键脚本绑定：[{"key": "J", "vk": 74, "script": "scripts/关卡/xx.json"}, ...]
        "hotkey_scripts": [],
        "homeland_resume": None,
        "resolution_styles": [dict(style) for style in DEFAULT_RESOLUTION_STYLES],
    }
    if not SETTINGS_PATH.exists():
        return defaults
    try:
        value = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(value, dict):
            defaults.update(value)
            # activation_window(_enabled) 自 1.48 起改为脚本属性，不再全局保存。
            for obsolete_key in (
                "execution_mode", "dxdy_port", "target_relative_enabled",
                "activation_window", "activation_window_enabled",
                "backup_interval_minutes", "move_interval_ms",
                "timed_backup_enabled", "backup_interval", "windows_startup_enabled",
                "start_minimized_to_tray", "startup_run_workflow", "startup_workflow_path",
            ):
                defaults.pop(obsolete_key, None)
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


_app_settings_write_lock = threading.Lock()


def save_app_settings(settings: dict) -> None:
    # Resident services share one settings dict. Capture it only after the
    # preceding writer has finished, so an older snapshot cannot overwrite it.
    with _app_settings_write_lock:
        _write_json(SETTINGS_PATH, dict(settings))


def update_app_settings(settings: dict, updates: dict) -> None:
    """Publish a settings update only after the complete file is saved."""
    with _app_settings_write_lock:
        _write_json(SETTINGS_PATH, {**settings, **updates})
        settings.update(updates)


def patch_app_settings(updates: dict) -> None:
    """Update stored keys without rewriting defaults or replacing damaged settings."""
    with _app_settings_write_lock:
        try:
            current = json.loads(SETTINGS_PATH.read_text(encoding='utf-8'))
        except FileNotFoundError:
            current = {}
        if not isinstance(current, dict):
            raise ValueError('应用设置文件必须是 JSON 对象。')
        _write_json(SETTINGS_PATH, {**current, **updates})


def load_module_settings() -> dict:
    """Load the module-manager settings file (images dir, restart default row…)."""
    if not MODULE_SETTINGS_PATH.exists():
        return {}
    try:
        value = json.loads(MODULE_SETTINGS_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_module_settings(settings: dict) -> None:
    _write_json(MODULE_SETTINGS_PATH, settings)


def load_module_images_dir() -> Path:
    """Return the configured recognition-image folder.

    A separate settings file keeps this manager preference independent from
    sidebar setting snapshots. Packaged builds therefore default to
    ``dist/images/部分`` while source runs default to the matching source path.
    """
    default = IMAGES_DIR / "部分"
    raw = str(load_module_settings().get("images_dir", "")).strip()
    return resolve_path(raw) if raw else default


def save_module_images_dir(path: str | Path) -> Path:
    directory = Path(path).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    settings = load_module_settings()
    settings["images_dir"] = display_path(directory)
    save_module_settings(settings)
    return directory


def module_image_inventory(directory: str | Path, objects: dict[str, dict]) -> list[dict]:
    """List supported image files recursively and mark registered module keys."""
    folder = Path(directory)
    if not folder.is_dir():
        return []
    adopted: dict[str, list[str]] = {}
    for key, obj in objects.items():
        if obj.get("module_kind") != "recognition" or str(obj.get("recognize") or "image") != "image":
            continue
        template = str(obj.get("template") or key).strip()
        try:
            normalized = str(resolve_path(template).resolve()).casefold()
        except (OSError, ValueError):
            continue
        adopted.setdefault(normalized, []).append(key)
    result = []
    for path in sorted(
        (item for item in folder.rglob("*") if item.is_file() and item.suffix.lower() in MODULE_IMAGE_EXTENSIONS),
        key=lambda item: str(item).casefold(),
    ):
        resolved = str(path.resolve()).casefold()
        keys = adopted.get(resolved, [])
        key = keys[0] if keys else ""
        result.append({
            "path": display_path(path),
            "module_key": key,
            "module_keys": keys,
            "status": f"已采用（{len(keys)} 个）" if keys else "未采用",
        })
    return result


# 模块对象：模块区域仓库中的结构化识图对象。
# 旧格式（v1.79 及更早）是 {display path: [x, y, w, h]} 列表；
# 新对象以 module:<uuid> 为独立身份，图片路径保存在 template 字段。同一图片可被
# 多个不同名称、类别和行为的模块共用；旧图片路径 key 继续兼容。
# 四类：切换模块 / 工作流全局模块 / 脚本全局模块 / 特殊模块。
MODULE_CATEGORIES = ("switch", "recognition", "workflow_global", "script_global", "special")
from macroflow.core.module_schema import ACTION_DEFAULTS, normalize_module, validate_module

DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS = 5000
DEFAULT_MODULE_INTERVAL_MS = 3000
DEFAULT_MODULE_TRIGGER_COOLDOWN_MS = 2000
DEFAULT_MODULE_RECHECK_DELAY_MS = 5000
DEFAULT_MODULE_OBJECT = {
    **ACTION_DEFAULTS,
    'region': [0, 0, 0, 0], 'threshold': 0.85,
    'interval_ms': DEFAULT_MODULE_INTERVAL_MS,
    'cooldown_ms': DEFAULT_MODULE_TRIGGER_COOLDOWN_MS,
    'recheck_enabled': False, 'recheck_delay_ms': DEFAULT_MODULE_RECHECK_DELAY_MS,
    'blocking': False, 'wait_text_absent': False,
    'hold_ms': 1000, 'after_action': 'click_match',
    'run_code_after_action': False, 'run_code_on_timeout': False,
    'not_found_timeout_ms': DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS,
    'on_success_actions': [], 'on_timeout_actions': [],
    'process_name': '', 'click_point': [],
    'ocr_offset_up': 0, 'ocr_offset_down': 0,
    'ocr_offset_left': 0, 'ocr_offset_right': 0,
}


def minimum_module_interval_ms(obj: dict) -> int:
    return 100 if obj.get('recognize') == 'image' else 1000


def _normalize_object(value, key: str = ''):
    strict = normalize_module(value, key)
    if strict is not None:
        return strict
    # Read legacy module entries while new editors use the strict schema.
    if isinstance(value, (list, tuple)):
        try:
            region = [int(part) for part in value]
        except (TypeError, ValueError):
            return None
        if len(region) != 4 or region[2] < 0 or region[3] < 0:
            return None
        template = key if key and not key.startswith('module:') else ''
        return {'category': 'switch', 'enabled': True, 'template': template,
                'region': region, 'threshold': 0.85,
                'interval_ms': DEFAULT_MODULE_INTERVAL_MS, 'start_delay_ms': 0,
                'cooldown_ms': DEFAULT_MODULE_TRIGGER_COOLDOWN_MS,
                'name': Path(template.replace('\\', '/')).stem or key,
                'recognize': 'image', 'pure_action': False}
    if not isinstance(value, dict):
        return None
    obj = dict(value)
    for field in ('fallback_module_key', 'fallback_on_match', 'fallback_click',
                  'fallback_click_count', 'fallback_click_interval_ms',
                  'timed_detection', 'timed_condition', 'timed_duration_ms', 'timed_actions'):
        obj.pop(field, None)
    obj.pop('delay_ms', None)
    obj.pop('recheck_after_3s', None)
    if obj.get('category') == 'global':
        obj['category'] = 'workflow_global'
    if obj.get('category') == 'special' and not obj.get('pure_action'):
        obj['category'] = 'workflow_global'
    if obj.get('category') not in MODULE_CATEGORIES:
        obj['category'] = 'switch'
    obj['pure_action'] = obj.get('category') == 'special'
    obj.setdefault('enabled', True)
    obj.setdefault('recognize', 'image')
    obj.setdefault('template', '' if key.startswith('module:') else key)
    obj['template'] = str(obj.get('template') or '').strip()
    obj.setdefault('name', Path(str(obj.get('template') or key).replace('\\', '/')).stem or key)
    raw_region = obj.get('region', [0, 0, 0, 0])
    try:
        region = [int(part) for part in raw_region]
        obj['region'] = region if len(region) == 4 and region[2] >= 0 and region[3] >= 0 else [0, 0, 0, 0]
    except (TypeError, ValueError):
        obj['region'] = [0, 0, 0, 0]
    try:
        obj['threshold'] = min(1.0, max(0.1, float(obj.get('threshold', 0.85))))
    except (TypeError, ValueError):
        obj['threshold'] = 0.85
    obj.setdefault('interval_ms', DEFAULT_MODULE_INTERVAL_MS)
    obj.setdefault('start_delay_ms', 0)
    obj.setdefault('cooldown_ms', DEFAULT_MODULE_TRIGGER_COOLDOWN_MS)
    obj.setdefault('recheck_enabled', False)
    obj.setdefault('recheck_delay_ms', DEFAULT_MODULE_RECHECK_DELAY_MS)
    obj.setdefault('hold_enabled', False)
    obj.setdefault('hold_ms', 1000)
    obj.setdefault('on_success_actions', [])
    obj.setdefault('on_timeout_actions', [])
    obj.setdefault('process_name', '')
    obj['process_name'] = str(obj.get('process_name') or '').strip()
    obj.setdefault('close_process_on_success', False)
    obj.setdefault('wait_text_absent', False)
    obj.setdefault('run_code_after_action', False)
    obj.setdefault('run_code_on_timeout', False)
    obj.setdefault('not_found_timeout_ms', DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS)
    obj.setdefault('blocking', False)
    obj.setdefault('click_point', [])
    obj.setdefault('after_action', 'click_match')
    if obj.get('after_action') == 'run_actions':
        obj['after_action'] = 'continue'
        obj['run_code_after_action'] = True
    if obj.get('recognize') in ('number', 'process'):
        if obj.get('recognize') == 'number':
            obj.update({'category': 'switch', 'template': '', 'after_action': 'continue',
                        'run_code_after_action': False, 'on_success_actions': [],
                        'run_code_on_timeout': False, 'on_timeout_actions': []})
        else:
            obj.update({'template': '', 'region': [], 'blocking': False,
                        'wait_text_absent': False,
                        'close_process_on_success': bool(obj.get('close_process_on_success', False))})
            obj.update({'recheck_enabled': False, 'second_match_template': ''})
            if obj.get('category') == 'switch':
                obj.update({'hold_enabled': False, 'run_code_on_timeout': False,
                            'not_found_timeout_ms': 0, 'on_timeout_actions': []})
    obj['close_process_on_success'] = (
        obj.get('recognize') == 'process' and not obj.get('pure_action')
        and bool(obj.get('close_process_on_success', False))
    )
    if obj.get('category') == 'recognition':
        obj.update({'pure_action': False, 'after_action': 'continue',
                    'run_code_after_action': False, 'on_success_actions': [],
                    'run_code_on_timeout': False, 'on_timeout_actions': [],
                    'blocking': False, 'wait_text_absent': False,
                    'hold_enabled': False})
    obj['enabled'] = bool(obj.get('enabled', True))
    try:
        obj['not_found_timeout_ms'] = max(0, min(86400000, int(obj['not_found_timeout_ms'])))
    except (TypeError, ValueError):
        obj['not_found_timeout_ms'] = DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS
    try:
        obj['recheck_delay_ms'] = max(1000, min(600000, int(obj['recheck_delay_ms'])))
    except (TypeError, ValueError):
        obj['recheck_delay_ms'] = DEFAULT_MODULE_RECHECK_DELAY_MS
    for field in ('ocr_offset_up', 'ocr_offset_down', 'ocr_offset_left', 'ocr_offset_right'):
        try:
            obj[field] = max(0, min(10000, int(obj.get(field, 0))))
        except (TypeError, ValueError):
            obj[field] = 0
    return obj


def _read_module_repository() -> tuple[dict, bytes | None]:
    try:
        data = TEMPLATE_REGIONS_PATH.read_bytes()
    except FileNotFoundError:
        return {}, None
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}, data
    return (value, None) if isinstance(value, dict) else ({}, data)


def _normalize_module_repository(value: dict, *, key: str | None = None) -> dict[str, dict]:
    result: dict[str, dict] = {}
    selected = value if key is None else {
        name: value[name] for name in (key, '重新执行工作流', END_CURRENT_SCRIPT_LABEL)
        if name in value
    }
    for name, raw in selected.items():
        if not isinstance(name, str) or not name.strip():
            continue
        normalized = _normalize_object(raw, name)
        if normalized is not None:
            result[name] = normalized
    if key is not None and result.get(key, {}).get('module_kind') == 'action':
        # Resolve the direct binding from the normalized action and the same raw read.
        reference = str(result[key].get('recognition_key') or '').strip()
        if reference and reference not in result and reference in value:
            normalized = _normalize_object(value[reference], reference)
            if normalized is not None:
                result[reference] = normalized
    # 固定特殊动作常驻仓库（仅内存态补种，不落盘），每一项独立补齐。
    # 固定动作的旧误导名称不再展示或持久化。动作本身按 type 保存，改名
    # 不影响脚本和模块代码段中的 end_current_script。
    result.pop("结束当前脚本，执行工作流下一项", None)
    for name in ('重新执行工作流', END_CURRENT_SCRIPT_LABEL):
        result.setdefault(name, {
            **ACTION_DEFAULTS, 'category': 'special', 'name': name,
            'pure_action': True,
            'recognition_enabled': False,
            'on_success_actions': [{'type': 'end_current_script' if name == END_CURRENT_SCRIPT_LABEL else 'restart_workflow'}],
        })
    return result


def load_module_objects(*, key: str | None = None) -> dict[str, dict]:
    """Read fresh modules, optionally normalizing only one key and its recognition binding."""
    snapshot = _module_snapshot.get()
    if snapshot is not None:
        return copy.deepcopy(snapshot)
    try:
        value, invalid = _read_module_repository()
    except OSError as exc:
        _logger.warning("无法读取模块仓库 %s，暂仅加载内置动作。%s", TEMPLATE_REGIONS_PATH, exc)
        value = {}
    else:
        if invalid is not None:
            _logger.warning("模块仓库 %s 已损坏，暂仅加载内置动作。", TEMPLATE_REGIONS_PATH)
    return _normalize_module_repository(value, key=key)


def remap_module_script_references(replacements: dict[Path, str]) -> int:
    """Change only script references in the latest on-disk module definitions."""
    with _module_repository_lock:
        raw, invalid = _read_module_repository()
        if invalid is not None:
            raise ValueError(f"模块仓库损坏，无法更新脚本引用：{TEMPLATE_REGIONS_PATH}")
        changed = remap_script_references(raw, replacements)
        if changed:
            _write_json(TEMPLATE_REGIONS_PATH, raw)
        return changed


def _archive_invalid_module_repository(data: bytes) -> Path:
    OVERWRITTEN_BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    digest = sha1(data).hexdigest()
    target = OVERWRITTEN_BACKUPS_DIR / f"{TEMPLATE_REGIONS_PATH.stem}.invalid-{digest}.json"
    try:
        existing = target.read_bytes()
    except FileNotFoundError:
        pass
    else:
        if existing == data:
            return target
        if not data.startswith(existing):
            raise FileExistsError(f"模块备份内容冲突：{target}")
    handle, temporary = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as output:
            output.write(data)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return target


_module_repository_lock = threading.RLock()


def _stamp_module(normalized: dict, old: dict, now: str) -> None:
    content = {key: value for key, value in normalized.items() if key != 'modified_at'}
    old_content = {key: value for key, value in old.items() if key != 'modified_at'}
    if content != old_content:
        normalized['modified_at'] = now
    elif 'modified_at' in old:
        normalized['modified_at'] = old['modified_at']


def save_module_objects(objects: dict[str, dict | list]) -> None:
    with _module_repository_lock:
        _save_module_objects(objects)


def _save_module_objects(objects: dict[str, dict | list]) -> None:
    payload: dict[str, dict] = {}
    value, invalid = _read_module_repository()
    if invalid is not None:
        backup = _archive_invalid_module_repository(invalid)
        _logger.warning("已备份损坏的模块仓库 %s 至 %s。", TEMPLATE_REGIONS_PATH, backup)
    previous = _normalize_module_repository(value)
    now = datetime.now().isoformat(timespec="microseconds")
    for key, raw in objects.items():
        normalized = _normalize_object(raw, key)
        if normalized is not None:
            _stamp_module(normalized, previous.get(key, {}), now)
            if isinstance(raw, dict) and "modified_at" in normalized:
                raw["modified_at"] = normalized["modified_at"]
            payload[key] = normalized
    _write_json(TEMPLATE_REGIONS_PATH, payload)


def registered_module_object(module_key: str | Path) -> dict | None:
    """Look up by independent module id, with legacy image-path fallback."""
    return load_module_objects().get(str(module_key).strip())


def module_objects_by_category(category: str) -> dict[str, dict]:
    """Return module objects belonging to one of the four module categories."""
    return {
        key: obj for key, obj in load_module_objects().items()
        if obj.get("category") == category
    }


def update_module_object(key: str, obj: dict, old_key: str = "") -> dict:
    """Persist one module object; 改名（更换图片）时移除旧条目。返回最新对象仓库。"""
    with _module_repository_lock:
        objects = load_module_objects()
        if old_key and old_key != key:
            objects.pop(old_key, None)
        objects[key] = obj
        _save_module_objects(objects)
        return objects


def put_module_object(key: str, obj: dict, *,
                      validate_action: Callable[[dict], list[str]]) -> dict:
    """Validate and atomically write one strict module, preserving all other records."""
    from macroflow.core.module_schema import RECOGNITION_DEFAULTS
    from macroflow.core.modules import validate_executable_module_references

    if not isinstance(key, str) or not re.fullmatch(r'(?:module:)?[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', key):
        raise ValueError('模块 ID 必须是字母或数字开头，可包含字母、数字、点、下划线、短横线及 module: 前缀。')
    if not isinstance(obj, dict) or obj.get('module_kind') not in ('action', 'recognition'):
        raise ValueError('模块定义必须是包含 module_kind 的 JSON 对象。')
    recognition = obj['module_kind'] == 'recognition'
    allowed = RECOGNITION_DEFAULTS if recognition else ACTION_DEFAULTS
    if unknown := obj.keys() - allowed.keys() - {'modified_at'}:
        raise ValueError('未知模块字段：' + '、'.join(sorted(unknown)))
    if not isinstance(obj.get('name'), str) or not obj['name'].strip():
        raise ValueError('请填写模块名称。')
    if type(obj.get('enabled', True)) is not bool:
        raise ValueError('enabled 必须是布尔值。')
    categories = ('recognition',) if recognition else ('switch', 'workflow_global', 'script_global', 'special')
    if obj.get('category', categories[0]) not in categories:
        raise ValueError('模块分类与模块类型不匹配。')
    normalized = normalize_module(obj, key)
    normalized.pop('modified_at', None)

    with _module_repository_lock:
        raw, invalid = _read_module_repository()
        if invalid is not None:
            raise ValueError(f'模块仓库损坏，无法写入：{TEMPLATE_REGIONS_PATH}')
        modules = _normalize_module_repository(raw)
        old = modules.get(key, {})
        modules[key] = normalized
        validate_module(normalized, modules, validate_action=validate_action)
        if normalized['category'] == 'special':
            actions = normalized['on_success_actions']
            if not isinstance(actions, list) or any(not isinstance(action, dict) for action in actions):
                raise ValueError('动作列表格式无效。')
            for action in actions:
                if action.get('type') == 'match_click':
                    raise ValueError('点击识别位置需要绑定识别模块。')
                if errors := validate_action(action):
                    raise ValueError(errors[0])
        validate_executable_module_references(normalized, modules)
        _stamp_module(normalized, old, datetime.now().isoformat(timespec='microseconds'))
        raw[key] = normalized
        _write_json(TEMPLATE_REGIONS_PATH, raw)
    return normalized


def load_template_regions() -> dict[str, list[int]]:
    """Return {display path -> [x, y, w, h]} derived from registered module objects.

    纯动作特殊模块（无图片，pure_action=True）不参与模板下拉。
    """
    return {
        str(obj.get("template") or key): obj["region"]
        for key, obj in load_module_objects().items()
        if not obj.get("pure_action")
        and obj.get("recognize") not in ("none", "number", "process")
        and str(obj.get("template", "")).strip()
    }


def save_template_regions(mapping: dict[str, list[int] | dict]) -> None:
    """Legacy save API：把区域（或对象）合并进对象仓库，不覆盖对象的行为字段。"""
    objects = load_module_objects()
    for key, raw in mapping.items():
        if isinstance(raw, dict):
            objects[key] = raw
        else:
            objects[key] = dict(objects.get(key, {}), category='switch',
                                template=key, region=raw, recognize='image')
    save_module_objects(objects)


def registered_template_region(file_path: str | Path) -> list[int] | None:
    """Look up the registered search region [x, y, w, h] for a template image."""
    return load_template_regions().get(display_path(file_path))


ensure_dirs()
