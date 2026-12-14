"""反检测层：version.dll 代理的安装/解除/校验，以及输入节奏抖动。

样本 傻傻居居老棉裤 1.16 的 过检测 做法是：把一个伪装成 version.dll 的代理 DLL 放进微端
目录，宿主加载后在本进程里拦截退出与看门狗、补发激活消息（详见
docs/ssjj-laomianku-analysis-2026-11-21.md）。本模块负责这套东西在本仓库侧的**可断言部分**：

* verify_proxy_dll  —— 只用文件字节判断代理是否 x64、是否导出完整 17 个 version.dll 符号；
* install_proxy / uninstall_proxy / proxy_status —— 备份、安装、还原，全部可逆；
* write_guard_ini —— 写代理的守卫配置（拦截退出、丢弃 6 秒定时器、保活间隔、隐藏聊天框、
  PEB 模块摘链 hide_module、日志落盘 verbose 默认关闭）；
* jitter_ms —— 为固定间隔的动作加随机抖动，避免被固定周期特征识别。

代理本体源码在 tools/version_proxy/（C，MinGW 构建），这里不做编译。
"""
from __future__ import annotations

import hashlib
import random
import shutil
import time
from pathlib import Path


VERSION_DLL_EXPORTS = (
    "GetFileVersionInfoA",
    "GetFileVersionInfoByHandle",
    "GetFileVersionInfoExA",
    "GetFileVersionInfoExW",
    "GetFileVersionInfoSizeA",
    "GetFileVersionInfoSizeExA",
    "GetFileVersionInfoSizeExW",
    "GetFileVersionInfoSizeW",
    "GetFileVersionInfoW",
    "VerFindFileA",
    "VerFindFileW",
    "VerInstallFileA",
    "VerInstallFileW",
    "VerLanguageNameA",
    "VerLanguageNameW",
    "VerQueryValueA",
    "VerQueryValueW",
)

PROXY_NAME = "version.dll"
BACKUP_NAME = "version.dll.orig"
GUARD_INI_NAME = "guard.ini"

GUARD_DEFAULTS = {
    "verbose": 0,
    "hide_module": 1,
    "block_exit": 0,
    "keepalive": 1,
    "keepalive_ms": 2000,
    "skip_timer_ms": 6000,
    "hide_scaling": 1,
    "hide_chat": 1,
    "dpi": 96,
    "host_module": "MicroClient.exe",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pe_headers(data: bytes) -> dict:
    """Minimal PE header read: enough to tell x64/x86 from other machines."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        return {"valid": False, "reason": "不是 MZ 文件"}
    offset = int.from_bytes(data[0x3C:0x40], "little")
    if offset <= 0 or offset + 24 > len(data) or data[offset:offset + 4] != b"PE\0\0":
        return {"valid": False, "reason": "PE 头无效"}
    machine = int.from_bytes(data[offset + 4:offset + 6], "little")
    characteristics = int.from_bytes(data[offset + 22:offset + 24], "little")
    return {
        "valid": True,
        "machine": machine,
        "x64": machine == 0x8664,
        "x86": machine == 0x14C,
        "arch": {0x8664: "x64", 0x14C: "x86"}.get(machine, ""),
        "dll": bool(characteristics & 0x2000),
    }


def verify_proxy_dll(path) -> dict:
    """Check a candidate proxy DLL without loading it.

    导出名以 NUL 结尾的 ASCII 存放在导出名表里，所以直接扫描字节就能确认 17 个符号都在，
    不需要 pefile；同时也避免把来路不明的 DLL 载入本进程。
    """
    target = Path(path) if path else None
    if target is None or not target.is_file():
        return {"ok": False, "reason": "文件不存在", "path": str(target) if target else ""}
    try:
        data = target.read_bytes()
    except OSError as exc:
        return {"ok": False, "reason": f"读取失败：{exc}", "path": str(target)}
    headers = _pe_headers(data)
    if not headers.get("valid"):
        return {"ok": False, "reason": headers.get("reason", "PE 头无效"), "path": str(target)}
    missing = [name for name in VERSION_DLL_EXPORTS if name.encode() + b"\x00" not in data]
    return {
        "ok": not missing and headers["dll"] and (headers["x64"] or headers["x86"]),
        "path": str(target),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "x64": headers["x64"],
        "x86": headers["x86"],
        "arch": headers["arch"],
        "dll": headers["dll"],
        "missing_exports": missing,
    }


def proxy_status(client_dir) -> dict:
    """Report the proxy/backup situation in one directory."""
    folder = Path(client_dir) if client_dir else None
    if folder is None or not folder.is_dir():
        return {"directory": str(folder) if folder else "", "installed": False, "present": False}
    proxy = folder / PROXY_NAME
    backup = folder / BACKUP_NAME
    status = {
        "directory": str(folder),
        "present": proxy.is_file(),
        "installed": False,
        "backup": str(backup) if backup.is_file() else "",
        "guard_ini": str(folder / GUARD_INI_NAME) if (folder / GUARD_INI_NAME).is_file() else "",
    }
    if proxy.is_file():
        status.update(verify_proxy_dll(proxy))
        status["installed"] = bool(status.get("ok"))
        status["sha256"] = status.get("sha256", "")
    return status


def install_proxy(client_dir, dll_path, *, backup: bool = True) -> dict:
    """Copy a verified proxy in as version.dll, backing up any existing file once."""
    folder = Path(client_dir) if client_dir else None
    if folder is None:
        return {"ok": False, "reason": "未指定微端目录"}
    folder.mkdir(parents=True, exist_ok=True)
    source = Path(dll_path) if dll_path else None
    verified = verify_proxy_dll(source)
    if not verified.get("ok"):
        reason = verified.get("reason") or "代理 DLL 校验未通过：" + "、".join(
            verified.get("missing_exports") or ["架构不是 x64 或不是 DLL"])
        return {"ok": False, "reason": reason, "verify": verified}
    proxy = folder / PROXY_NAME
    backup_path = folder / BACKUP_NAME
    backed_up = ""
    # 只有「真正的原版」才值得备份：如果那里已经是我们的代理（重复安装），
    # 再备份只会把旧代理存成 .orig，解除时又把它还原回去。
    if backup and proxy.is_file() and not backup_path.is_file() \
            and not verify_proxy_dll(proxy).get("ok"):
        try:
            shutil.copy2(proxy, backup_path)
            backed_up = str(backup_path)
        except OSError as exc:
            return {"ok": False, "reason": f"备份原 version.dll 失败：{exc}"}
    try:
        shutil.copy2(source, proxy)
    except OSError as exc:
        return {"ok": False, "reason": f"写入 version.dll 失败：{exc}"}
    return {
        "ok": True,
        "target": str(proxy),
        "backup": backed_up,
        "sha256": verified.get("sha256", ""),
        "status": proxy_status(folder),
    }


def uninstall_proxy(client_dir) -> dict:
    """Remove the proxy and restore the original version.dll when a backup exists."""
    folder = Path(client_dir) if client_dir else None
    if folder is None or not folder.is_dir():
        return {"ok": False, "reason": "微端目录不存在"}
    proxy = folder / PROXY_NAME
    backup_path = folder / BACKUP_NAME
    removed = False
    restored = False
    try:
        present = proxy.is_file()
        if present:
            proxy.unlink()
            removed = True
        if backup_path.is_file():
            if verify_proxy_dll(backup_path).get("ok"):
                # .orig 本身就是旧代理（历史误备份），直接丢掉，别还原成代理。
                backup_path.unlink()
            else:
                shutil.copy2(backup_path, proxy)
                backup_path.unlink()
                restored = True
    except OSError as exc:
        return {"ok": False, "reason": f"解除补丁失败：{exc}"}
    return {"ok": True, "removed": removed, "restored": restored, "status": proxy_status(folder)}


def normalize_guard_settings(raw=None) -> dict:
    settings = dict(GUARD_DEFAULTS)
    if isinstance(raw, dict):
        for key, default in GUARD_DEFAULTS.items():
            if key not in raw:
                continue
            value = raw[key]
            if isinstance(default, str):
                text = str(value or "").strip()
                if text:
                    settings[key] = text
                continue
            try:
                settings[key] = int(value)
            except (TypeError, ValueError):
                continue
    settings["skip_timer_ms"] = max(0, settings["skip_timer_ms"])
    settings["keepalive_ms"] = max(200, settings["keepalive_ms"])
    settings["hide_scaling"] = 1 if settings["hide_scaling"] else 0
    settings["hide_chat"] = 1 if settings["hide_chat"] else 0
    settings["dpi"] = min(480, max(48, settings["dpi"]))
    return settings


def write_guard_ini(client_dir, settings=None) -> Path:
    """Write guard.ini next to the proxy; returns the path written."""
    folder = Path(client_dir) if client_dir else None
    if folder is None:
        raise ValueError("未指定微端目录")
    folder.mkdir(parents=True, exist_ok=True)
    values = normalize_guard_settings(settings)
    body = "[guard]\n" + "".join(f"{key}={values[key]}\n" for key in GUARD_DEFAULTS)
    path = folder / GUARD_INI_NAME
    path.write_text(body, encoding="utf-8")
    return path


def jitter_ms(base_ms: float, ratio: float = 0.25, rng: random.Random | None = None) -> float:
    """Return a randomized delay around base_ms: base * (1 ± ratio), never negative."""
    try:
        base = float(base_ms)
    except (TypeError, ValueError):
        raise ValueError("base_ms 必须是数字") from None
    if base < 0:
        raise ValueError("base_ms 不能为负")
    spread = max(0.0, min(1.0, float(ratio)))
    if spread == 0.0 or base == 0.0:
        return base
    randomizer = rng if rng is not None else random
    return round(base * (1.0 + randomizer.uniform(-spread, spread)), 3)


def jitter_sleep(base_ms: float, ratio: float = 0.25, rng: random.Random | None = None) -> float:
    """Sleep a jittered interval and return the actual slept milliseconds."""
    delay = jitter_ms(base_ms, ratio, rng)
    time.sleep(max(0.0, delay) / 1000.0)
    return delay
