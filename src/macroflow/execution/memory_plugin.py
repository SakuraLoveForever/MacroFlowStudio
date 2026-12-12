"""机器本地的 SSJJ 内存插件桥。

仓库里不包含任何读取游戏内存的实现。读取代码放在本机的插件包里：

    plugins\\ssjj_memory_plugin\\

插件目录里的 ``plugin.json`` 用 ``"type": "memory"`` 标记，本模块只负责
按需导入，缺少插件时抛出 :class:`MemoryPluginUnavailable`，由界面显示为
“未安装本地内存插件”。
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import threading
from pathlib import Path

from macroflow.core.external_plugins import PLUGIN_MANIFEST, PLUGINS_DIR


PLUGIN_MODULE = "ssjj_memory_plugin"
PLUGIN_HINT = "未安装本地 SSJJ 内存插件：请把 ssjj_memory_plugin 目录放到 plugins 目录。"


class MemoryPluginUnavailable(RuntimeError):
    """本机没有可用的 SSJJ 内存插件。"""


def _manifest_module(folder):
    if not (folder / '__init__.py').is_file():
        return None
    try:
        data = json.loads((folder / PLUGIN_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or str(data.get("type") or "script").strip().lower() != "memory":
        return None
    return str(data.get("module") or folder.name).strip() or folder.name


def memory_plugins():
    """按优先级返回 (插件目录, 模块名)；只认插件清单里 type=memory 的目录。"""
    override = os.environ.get("MACROFLOW_MEMORY_PLUGIN")
    if override:
        folder = Path(override).expanduser()
        module = _manifest_module(folder)
        if module:
            yield folder, module
        return
    if not PLUGINS_DIR.is_dir():
        return
    for folder in sorted(PLUGINS_DIR.iterdir()):
        if not folder.is_dir():
            continue
        module = _manifest_module(folder)
        if module:
            yield folder, module


def import_plugin():
    """导入本机内存插件；找不到或导入失败时抛出可读错误。"""
    for folder, module in memory_plugins():
        if not (folder / "__init__.py").is_file():
            continue
        parent = str(folder.parent)
        if parent not in sys.path:
            sys.path.insert(0, parent)
        try:
            return importlib.import_module(module)
        except Exception as exc:  # noqa: BLE001 - 插件第三方代码，错误统一转译
            raise MemoryPluginUnavailable(f"本地 SSJJ 内存插件加载失败：{exc}") from exc
    raise MemoryPluginUnavailable(PLUGIN_HINT)


class _PluginProxy:
    """延迟加载的插件代理，供公共代码以 ``plugin.SSJJReader`` 方式使用。"""

    def __init__(self):
        self._module = None
        self._lock = threading.RLock()

    def _load(self):
        with self._lock:
            module = self._module
            if module is None:
                module = self._module = import_plugin()
            return module

    def __getattr__(self, name):
        try:
            return getattr(self._load(), name)
        except AttributeError:
            raise AttributeError(f"{PLUGIN_MODULE} 未提供 {name}") from None

    def is_available(self):
        try:
            self._load()
        except MemoryPluginUnavailable:
            return False
        return True

    def reload(self):
        """忘掉已导入的插件，下次访问时重新读取磁盘内容。"""
        with self._lock:
            module_name = self._module.__name__ if self._module is not None else PLUGIN_MODULE
            self._module = None
            for name in list(sys.modules):
                if name == module_name or name.startswith(f"{module_name}."):
                    sys.modules.pop(name, None)
            importlib.invalidate_caches()


plugin = _PluginProxy()
