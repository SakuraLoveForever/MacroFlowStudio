"""Local plugins discovered on disk and kept out of the repository.

插件统一放在项目根目录的 ``plugins`` 目录，支持两种格式：

1. 单文件脚本插件：``plugins/<名称>.py``，文件里定义

       PLUGIN = {"name": "显示名称", "description": "一句话说明"}

       def main(ctx):
           ctx.log("hello")

2. 目录插件：``plugins/<目录>/plugin.json``，用清单描述类型和入口：

       {"name": "显示名称", "description": "说明", "type": "memory"}

   ``type`` 目前支持 ``script``（Python 入口，默认 ``main.py``）和
   ``memory``（本机内存读取插件，目录内需要 ``__init__.py``）。

单文件插件的元数据用 :mod:`ast` 读取，目录插件只读 JSON 清单；坏插件会被
跳过而不会拖垮插件页。脚本插件复用现有 脚本运行器，执行时拿到
``ctx``（press/click/log/run_module...）。
"""
import ast
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from .plugin_config import normalize_schema, schema_title
from .storage import BASE_DIR


PLUGIN_SUFFIX = ".py"
PLUGIN_MANIFEST = "plugin.json"
PLUGIN_TYPES = ("script", "memory")
PLUGINS_DIR = BASE_DIR / "plugins"
# 随软件发布的内置插件模板；首次运行复制到 plugins/ 后与本地插件同等待遇。
BUILTIN_PLUGINS_DIR = Path(__file__).resolve().parent.parent / "builtin_plugins"


@dataclass(frozen=True)
class ExternalPlugin:
    path: Path
    name: str
    description: str
    kind: str = "script"
    entry: Path | None = None
    settings: dict | None = None
    resident: dict | None = None

    @property
    def has_settings(self) -> bool:
        return bool(self.settings and self.settings.get("fields"))

    @property
    def resident_service(self) -> str:
        return str((self.resident or {}).get("service") or "").strip()


def plugins_dir(folder=None):
    directory = Path(folder) if folder is not None else PLUGINS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _clean(text):
    return " ".join(str(text or "").split())


def _metadata(path):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        raise ValueError(f"插件语法错误：第 {exc.lineno} 行 {exc.msg}") from None
    if not any(isinstance(node, ast.FunctionDef) and node.name == "main" for node in tree.body):
        raise ValueError("插件需要定义 main(ctx) 入口。")
    name, description = path.stem, ast.get_docstring(tree) or ""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "PLUGIN" for target in node.targets):
            try:
                data = ast.literal_eval(node.value)
            except (SyntaxError, ValueError):
                raise ValueError("PLUGIN 元数据必须是字典字面量。") from None
            if not isinstance(data, dict):
                raise ValueError("PLUGIN 元数据必须是字典字面量。")
            name = str(data.get("name") or name).strip() or name
            description = str(data.get("description") or description)
    return name, _clean(description)


def _package_plugin(path):
    """读取目录插件的 plugin.json；没有清单或清单无效时返回 None。"""
    manifest_path = path / PLUGIN_MANIFEST
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("plugin.json 不是有效的 JSON。") from None
    if not isinstance(data, dict):
        raise ValueError("plugin.json 必须是对象。")
    kind = str(data.get("type") or "script").strip().lower()
    if kind not in PLUGIN_TYPES:
        raise ValueError(f"不支持的插件类型：{kind}")
    name = str(data.get("name") or path.name).strip() or path.name
    description = _clean(data.get("description"))
    if kind == "memory":
        if not (path / "__init__.py").is_file():
            raise ValueError("内存插件目录需要 __init__.py。")
        return ExternalPlugin(path, name, description, kind, None)
    entry = path / (str(data.get("entry") or "main.py").strip() or "main.py")
    if not entry.is_file():
        raise ValueError("脚本插件缺少入口文件。")
    fields = normalize_schema(data.get("settings"))
    settings = {"title": schema_title(data.get("settings"), name), "fields": fields} if fields else None
    resident = data.get("resident")
    if not isinstance(resident, dict) or not str(resident.get("service") or "").strip():
        resident = None
    return ExternalPlugin(path, name, description, kind, entry, settings, resident)


def _builtin_revision(path):
    try:
        data = json.loads((path / PLUGIN_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    return str(data.get("version") or "").strip(), str(data.get("entry") or "main.py")


def _manifest_name(path):
    try:
        data = json.loads((path / PLUGIN_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("name") or "").strip()


def seed_builtin_plugins(folder=None):
    """Copy shipped plugin templates into the writable plugin dir.

    按 manifest 里的插件**名字**找已有目录：老用户可能把目录改成中文名，不能因此
    再复制一份（会出现两张同名卡片）。缺目录就整份复制；版本或入口格式变化时
    刷新清单与入口（*.py / *.pyc），保留用户的 config.json。
    """
    directory = plugins_dir(folder)
    seeded = []
    if not BUILTIN_PLUGINS_DIR.is_dir():
        return seeded
    existing = {}
    for entry in directory.iterdir():
        if entry.is_dir():
            name = _manifest_name(entry)
            if name:
                existing[name] = entry
    for source in sorted(BUILTIN_PLUGINS_DIR.iterdir()):
        if not source.is_dir() or not (source / PLUGIN_MANIFEST).is_file():
            continue
        builtin_name = _manifest_name(source) or source.name
        target = existing.get(builtin_name) or (directory / source.name)
        builtin_version = _builtin_revision(source)
        if not target.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
            seeded.append((source.name, "installed"))
            continue
        if builtin_version[0] and builtin_version != _builtin_revision(target):
            for item in source.iterdir():
                if item.is_dir() or item.name == "config.json":
                    continue
                shutil.copy2(item, target / item.name)
            seeded.append((source.name, "updated"))
    return seeded


def discover_plugins(folder=None):
    """List usable plugins; invalid files or packages are skipped."""
    if folder is None:
        seed_builtin_plugins()
    plugins = []
    directory = plugins_dir(folder)
    for path in sorted(directory.iterdir()):
        try:
            if path.is_dir():
                plugin = _package_plugin(path)
            elif path.suffix.lower() == PLUGIN_SUFFIX:
                name, description = _metadata(path)
                plugin = ExternalPlugin(path, name, description, "script", path)
            else:
                plugin = None
        except (OSError, ValueError):
            continue
        if plugin is not None:
            plugins.append(plugin)
    return plugins


def remove_plugin(plugin, folder=None):
    """Delete one plugin file or directory inside the local plugin directory."""
    directory = plugins_dir(folder).resolve()
    path = Path(plugin.path).resolve()
    if path.parent != directory or path == directory:
        raise ValueError("只能移除本机插件目录中的插件。")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
