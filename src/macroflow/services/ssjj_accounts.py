"""SSJJ multi-account DPAPI credential storage & 4399 MicroClient direct launch."""
from __future__ import annotations

import base64
import contextlib
import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
from urllib.parse import unquote
from uuid import uuid4

from macroflow.execution.adventure_recovery import (
    GAME_NAMES,
    SERVERS,
    microclient_launch_env,
    resume_url,
    server_id_value,
)
from macroflow.execution.cache_guard import clear_cache, process_running, profile_directory

COOKIE_FILES = ("Cookies", "Cookies-journal", "Cookies-wal", "Cookies-shm")
AUTH_NAMES = ("Pauth", "Uauth", "Xauth")
_DPAPI_PREFIX = "dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
_UID_RE = re.compile(r"^\d{5,20}$")


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _dpapi_libs():
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI 仅支持在 Windows 上加解密凭据。")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    return crypt32, kernel32


def protect_secret(plaintext: str) -> str:
    """Encrypt a secret string using Windows DPAPI bound to the current Windows user."""
    if not plaintext:
        return ""
    crypt32, kernel32 = _dpapi_libs()
    raw = plaintext.encode("utf-8")
    buf = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    in_blob = _DATA_BLOB(len(raw), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "MacroFlow-SSJJ-Account",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise OSError(ctypes.get_last_error(), "Windows DPAPI 加密失败")
    try:
        cipher = bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, wintypes.HLOCAL))
    return _DPAPI_PREFIX + base64.b64encode(cipher).decode("ascii")


def unprotect_secret(token: str) -> str:
    """Decrypt a Windows DPAPI protected secret on demand."""
    if not token:
        return ""
    if not token.startswith(_DPAPI_PREFIX):
        raise ValueError("密码密文格式无效或已被篡改")
    crypt32, kernel32 = _dpapi_libs()
    cipher = base64.b64decode(token[len(_DPAPI_PREFIX) :].encode("ascii"))
    if not cipher:
        return ""
    buf = (ctypes.c_ubyte * len(cipher)).from_buffer_copy(cipher)
    in_blob = _DATA_BLOB(len(cipher), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    ):
        raise OSError(ctypes.get_last_error(), "Windows DPAPI 解密失败")
    try:
        plain = ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, wintypes.HLOCAL))
    return plain.decode("utf-8")


def mask_uid(uid: str) -> str:
    uid = str(uid or "").strip()
    if len(uid) <= 7:
        return uid
    return uid[:3] + "*" * (len(uid) - 7) + uid[-4:]


def _no_links(path: Path, *, recursive: bool = False) -> None:
    for item in (path, *path.parents):
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise ValueError("路径包含符号链接或目录联接，已拒绝操作")
    if recursive and path.is_dir():
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                _no_links(Path(root) / name)


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _manifest(folder: Path) -> dict:
    _no_links(folder, recursive=True)
    files: dict[str, str] = {}
    directories: list[str] = []
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if rel == "metadata.json":
            continue
        if path.is_dir():
            directories.append(rel)
        elif path.is_file():
            with path.open("rb") as f:
                files[rel] = hashlib.file_digest(f, "sha256").hexdigest()
        else:
            raise ValueError("快照包含不支持的文件类型")
    return {"files": files, "directories": directories}


def inspect_cookie_db(cookies_path: Path, *, now: float | None = None) -> dict:
    """Inspect a Chromium Cookies SQLite DB for valid, non-expired 4399 session tokens."""
    path = Path(cookies_path)
    if not path.is_file():
        return {"valid": False, "uid": "", "nick": "", "login_account": "", "fingerprint": "", "reason": "未找到 Cookies 文件"}
    try:
        _no_links(path)
        uri = path.resolve().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                return {"valid": False, "uid": "", "nick": "", "login_account": "", "fingerprint": "", "reason": "Cookies 数据库损坏"}
            rows = db.execute(
                "SELECT host_key,name,value,expires_utc,persistent FROM cookies "
                "WHERE name IN ('Pauth','Uauth','Xauth') AND host_key IN ('.4399.com','4399.com') "
                "ORDER BY host_key,name"
            ).fetchall()
            info_rows = db.execute(
                "SELECT name,value FROM cookies WHERE name IN ('Puser','Pnick') "
                "AND host_key IN ('.4399.com','4399.com')"
            ).fetchall()
    except (OSError, ValueError, sqlite3.Error):
        return {"valid": False, "uid": "", "nick": "", "login_account": "", "fingerprint": "", "reason": "Cookies 无法读取或格式不兼容"}

    ts = time.time() if now is None else float(now)
    chrome_now = int((ts + 11644473600) * 1000000)
    valid_names = {r[1] for r in rows if r[2] and int(r[3] or 0) > chrome_now and int(r[4] or 0) == 1}
    info = dict(info_rows)
    puser = (info.get("Puser") or "").strip()
    pauth_raw = unquote(next((r[2] for r in rows if r[1] == "Pauth"), "") or "").strip()
    pauth_uid = pauth_raw.split("|", 1)[0].strip() if "|" in pauth_raw else ""
    uid = pauth_uid if _UID_RE.fullmatch(pauth_uid) else (puser if _UID_RE.fullmatch(puser) else "")
    nick = unquote(info.get("Pnick") or "").strip()
    if valid_names != set(AUTH_NAMES):
        return {"valid": False, "uid": uid, "nick": nick, "login_account": puser, "fingerprint": "", "reason": "4399 登录凭证缺失或已过期"}
    if not uid:
        return {"valid": False, "uid": "", "nick": nick, "login_account": puser, "fingerprint": "", "reason": "未识别到 4399 账号标识"}
    fingerprint = hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()
    return {
        "valid": True,
        "uid": uid,
        "nick": nick or f"4399_{mask_uid(uid)}",
        "login_account": puser,
        "fingerprint": fingerprint,
        "reason": "会话有效",
    }


def _snapshot_sqlite(src: Path, dst: Path) -> None:
    _no_links(src)
    uri = src.resolve().as_uri() + "?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=3)) as source, \
            contextlib.closing(sqlite3.connect(dst)) as target:
        source.backup(target, pages=128)


def _copy_storage_tree(src: Path, dst: Path) -> None:
    if src.exists():
        _no_links(src, recursive=True)
        if not src.is_dir():
            raise ValueError("Local Storage 不是有效目录")
        shutil.copytree(src, dst)


def _default_running_probe() -> bool:
    return any(process_running(name) for name in ("MicroClient.exe", "WDlauncher.exe", "HD_WDlauncher.exe", "AirLobbyPreloader.exe"))


class SSJJAccountVault:
    """Multi-account store with DPAPI-encrypted credentials and 4399 session snapshots."""

    def __init__(
        self,
        vault_dir: Path | str | None = None,
        cache_dir: Path | str | None = None,
        handytools_dir: Path | str | None = None,
        running_probe=None,
    ) -> None:
        local = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        self.vault_dir = Path(vault_dir) if vault_dir is not None else local / "MacroFlow" / "ssjj_accounts"
        self.cache_dir = Path(cache_dir) if cache_dir is not None else profile_directory()
        self.handytools_dir = Path(handytools_dir) if handytools_dir is not None else local / "HandyTools"
        self._running_probe = running_probe or _default_running_probe

    @property
    def index_path(self) -> Path:
        return self.vault_dir / "accounts.json"

    @property
    def sessions_dir(self) -> Path:
        return self.vault_dir / "sessions"

    @property
    def rollback_dir(self) -> Path:
        return self.vault_dir / "rollback"

    def detect_game_dir(self, configured: str | Path | None = None) -> Path | None:
        """Locate SSJJ client directory containing MicroClient64/MicroClient.exe."""
        candidates: list[Path] = []
        if configured:
            try:
                candidate = Path(configured).resolve()
                return candidate if (candidate / 'MicroClient64' / 'MicroClient.exe').is_file() else None
            except OSError:
                return None
        else:
            try:
                from macroflow.core import storage

                if storage.SETTINGS_PATH.is_file():
                    saved_dir = storage.load_app_settings().get("ssjj_game_dir")
                    if saved_dir:
                        candidates.append(Path(saved_dir))
            except Exception:
                pass
        ht_cfg = self.handytools_dir / "config.json"
        if ht_cfg.is_file():
            try:
                obj = json.loads(ht_cfg.read_text(encoding="utf-8"))
                if obj.get("game_dir"):
                    candidates.append(Path(obj["game_dir"]))
            except (OSError, ValueError, TypeError):
                pass
        for drive in ("E", "D", "C", "F"):
            candidates.append(Path(f"{drive}:/SSJJ-4399"))
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if (resolved / "MicroClient64" / "MicroClient.exe").is_file():
                return resolved
        return None

    def _load_raw(self) -> dict:
        if not self.index_path.is_file():
            return {"version": 1, "default_account_id": "", "accounts": []}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("accounts"), list):
                return {
                    "version": 1,
                    "default_account_id": str(data.get("default_account_id") or ""),
                    "accounts": list(data["accounts"]),
                }
        except (OSError, ValueError, TypeError):
            pass
        return {"version": 1, "default_account_id": "", "accounts": []}

    def _save_raw(self, raw: dict) -> None:
        _atomic_write_json(self.index_path, raw)

    def get_default_account_id(self) -> str:
        return self._load_raw().get("default_account_id", "")

    def set_default_account_id(self, account_id: str) -> str:
        raw = self._load_raw()
        target = str(account_id or "").strip()
        if target and not any(item.get("id") == target for item in raw["accounts"]):
            raise KeyError(f"账号不存在：{target}")
        raw["default_account_id"] = target
        self._save_raw(raw)
        return target

    def _session_dir(self, account_id: str) -> Path:
        if not _SAFE_ID_RE.fullmatch(account_id):
            raise ValueError("账号标识无效")
        return self.sessions_dir / account_id

    def _verify_session_folder(self, folder: Path, *, now: float | None = None) -> dict:
        if not folder.is_dir():
            return {"valid": False, "uid": "", "nick": "", "fingerprint": "", "created": "", "reason": "尚未采集登录缓存"}
        try:
            _no_links(folder, recursive=True)
            meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
            if meta.get("format") != 2 or meta.get("manifest") != _manifest(folder):
                return {"valid": False, "uid": "", "nick": "", "fingerprint": "", "created": "", "reason": "会话快照文件不完整"}
            info = inspect_cookie_db(folder / "Cookies", now=now)
            if not info["valid"] or info["fingerprint"] != meta.get("fingerprint"):
                return {**info, "valid": False, "created": str(meta.get("created") or ""), "reason": info["reason"] or "凭证已过期"}
            return {**info, "created": str(meta.get("created") or "")}
        except (OSError, ValueError, KeyError, TypeError):
            return {"valid": False, "uid": "", "nick": "", "fingerprint": "", "created": "", "reason": "会话快照无法校验"}

    def list_accounts(self, *, now: float | None = None) -> list[dict]:
        """Return safe account views (no raw passwords) paired with live session verification."""
        raw = self._load_raw()
        default_id = str(raw.get("default_account_id") or "")
        items = []
        for entry in raw["accounts"]:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            aid = str(entry["id"])
            server_id = int(entry.get("server_id") or 1)
            if server_id not in SERVERS:
                server_id = 1
            try:
                session = self._verify_session_folder(self._session_dir(aid), now=now)
            except ValueError:
                session = {"valid": False, "uid": "", "nick": "", "fingerprint": "", "created": "", "reason": "标识无效"}
            items.append({
                "id": aid,
                "alias": str(entry.get("alias") or ""),
                "username": str(entry.get("username") or ""),
                "has_password": bool(entry.get("password_dpapi")),
                "server_id": server_id,
                "server_name": SERVERS[server_id],
                "uid": str(entry.get("uid") or session.get("uid") or ""),
                "nick": str(entry.get("nick") or session.get("nick") or ""),
                "created_at": str(entry.get("created_at") or ""),
                "last_login_at": str(entry.get("last_login_at") or ""),
                "is_default": aid == default_id,
                "session": session,
            })
        return items

    def resolve_account(self, selector: str = "", *, now: float | None = None) -> dict:
        """Resolve an account by ID, UID, alias, nick, or username; empty selects default/first valid."""
        accounts = self.list_accounts(now=now)
        token = str(selector or "").strip()
        if not token:
            if not accounts:
                raise KeyError("多账号库中尚未添加任何账号，请先在「管理 → 生死狙击多账号直登」中新增或采集账号")
            default_id = self.get_default_account_id()
            target = next((a for a in accounts if a["id"] == default_id), None)
            if target is None:
                target = next((a for a in accounts if a["session"].get("valid")), accounts[0])
            return target

        for field in ("id", "uid"):
            match = next((a for a in accounts if str(a.get(field) or "").strip() == token), None)
            if match is not None:
                return match
        folded = token.casefold()
        for field in ("alias", "nick", "username"):
            match = next((a for a in accounts if str(a.get(field) or "").strip().casefold() == folded), None)
            if match is not None:
                return match
        raise KeyError(f"未找到生死狙击账号：{token}")

    def upsert_account(
        self,
        *,
        account_id: str | None = None,
        alias: str,
        username: str = "",
        password: str | None = None,
        server_id: int = 1,
        uid: str = "",
        nick: str = "",
        keep_existing_password: bool = True,
    ) -> dict:
        clean_alias = str(alias or "").strip()
        clean_user = str(username or "").strip()
        if not clean_alias and not clean_user:
            raise ValueError("请填写账号备注名或 4399 账号")
        server_id = server_id_value(int(server_id))
        raw = self._load_raw()
        accounts = raw["accounts"]
        target = None
        if account_id:
            target = next((item for item in accounts if item.get("id") == account_id), None)
            if target is None:
                raise KeyError(f"账号不存在：{account_id}")
        else:
            aid = f"acc_{uuid4().hex[:10]}"
            target = {
                "id": aid,
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "password_dpapi": "",
            }
            accounts.append(target)
        target["alias"] = clean_alias or clean_user
        target["username"] = clean_user
        target["server_id"] = server_id
        if uid:
            target["uid"] = str(uid).strip()
        if nick:
            target["nick"] = str(nick).strip()
        if password is not None:
            if password:
                target["password_dpapi"] = protect_secret(password)
            elif not keep_existing_password:
                target["password_dpapi"] = ""
        self._save_raw(raw)
        return next(item for item in self.list_accounts() if item["id"] == target["id"])

    def delete_account(self, account_id: str) -> bool:
        raw = self._load_raw()
        before = len(raw["accounts"])
        raw["accounts"] = [item for item in raw["accounts"] if item.get("id") != account_id]
        if len(raw["accounts"]) == before:
            return False
        if raw.get("default_account_id") == account_id:
            raw["default_account_id"] = ""
        self._save_raw(raw)
        folder = self._session_dir(account_id)
        if folder.exists():
            _no_links(folder, recursive=True)
            shutil.rmtree(folder)
        return True

    def decrypt_password(self, account_id: str) -> str:
        raw = self._load_raw()
        entry = next((item for item in raw["accounts"] if item.get("id") == account_id), None)
        if entry is None:
            raise KeyError(f"账号不存在：{account_id}")
        token = str(entry.get("password_dpapi") or "")
        return unprotect_secret(token) if token else ""

    def _snapshot_dir_to_session(
        self, account_id: str, source_cookies: Path, source_storage: Path | None, info: dict, *, now: float | None = None,
    ) -> None:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        dest = self._session_dir(account_id)
        stage = self.sessions_dir / f".stage-{uuid4().hex[:8]}"
        stage.mkdir(parents=True, exist_ok=True)
        try:
            _snapshot_sqlite(source_cookies, stage / "Cookies")
            if source_storage is not None and source_storage.exists():
                _copy_storage_tree(source_storage, stage / "Local Storage")
            verified = inspect_cookie_db(stage / "Cookies", now=now)
            if not verified["valid"]:
                raise ValueError(verified["reason"])
            _atomic_write_json(
                stage / "metadata.json",
                {
                    "format": 2,
                    "created": datetime.now().astimezone().isoformat(),
                    "uid": verified["uid"],
                    "nick": verified["nick"],
                    "fingerprint": verified["fingerprint"],
                    "manifest": _manifest(stage),
                },
            )
            check = self._verify_session_folder(stage, now=now)
            if not check["valid"]:
                raise ValueError(check["reason"])
            if dest.exists():
                _no_links(dest, recursive=True)
                shutil.rmtree(dest)
            stage.replace(dest)
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def capture_current_session(self, account_id: str | None = None, *, default_server_id: int = 1, now: float | None = None) -> dict:
        """Capture valid 4399 session from current MicroClient cache and bind to an account."""
        if self._running_probe():
            raise RuntimeError("请先关闭生死狙击微端后，再采集当前登录态（避免 SQLite 文件锁冲突）")
        cookies_src = self.cache_dir / "Cookies"
        info = inspect_cookie_db(cookies_src, now=now)
        if not info["valid"]:
            raise ValueError(f"当前微端缓存不可用：{info['reason']}。请先在微端成功登录一次 4399 账号。")

        raw = self._load_raw()
        target_id = account_id
        if target_id is None:
            match = next((item for item in raw["accounts"] if item.get("uid") == info["uid"]), None)
            if match is not None:
                target_id = str(match["id"])
        if target_id is None:
            created = self.upsert_account(
                alias=info["nick"] or f"4399_{mask_uid(info['uid'])}",
                username=info.get("login_account") or "",
                server_id=server_id_value(int(default_server_id)),
                uid=info["uid"],
                nick=info["nick"],
            )
            target_id = created["id"]
        else:
            raw = self._load_raw()
            entry = next((item for item in raw["accounts"] if item.get("id") == target_id), None)
            if entry is None:
                raise KeyError(f"账号不存在：{target_id}")
            entry["uid"] = info["uid"]
            entry["nick"] = info["nick"]
            if not entry.get("username") and info.get("login_account"):
                entry["username"] = info["login_account"]
            self._save_raw(raw)

        storage_src = self.cache_dir / "Local Storage"
        self._snapshot_dir_to_session(target_id, cookies_src, storage_src, info, now=now)
        return next(item for item in self.list_accounts(now=now) if item["id"] == target_id)

    def import_handytools_backups(self, *, now: float | None = None) -> dict:
        """Read-only scan HandyTools/backups and import newest valid sessions per 4399 UID."""
        backups_root = self.handytools_dir / "backups"
        if not backups_root.is_dir():
            return {"imported": 0, "updated": 0, "skipped": 0, "accounts": []}
        _no_links(backups_root)
        newest_by_uid: dict[str, tuple[Path, dict]] = {}
        skipped = 0
        for folder in sorted(backups_root.iterdir(), reverse=True):
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            status = self._verify_session_folder(folder, now=now)
            if not status["valid"]:
                skipped += 1
                continue
            if status["uid"] not in newest_by_uid:
                newest_by_uid[status["uid"]] = (folder, status)

        raw = self._load_raw()
        imported = 0
        updated = 0
        for uid, (folder, info) in newest_by_uid.items():
            existing = next((item for item in raw["accounts"] if item.get("uid") == uid), None)
            if existing is None:
                acc = self.upsert_account(
                    alias=info["nick"] or f"4399_{mask_uid(uid)}",
                    username="",
                    server_id=1,
                    uid=uid,
                    nick=info["nick"],
                )
                target_id = acc["id"]
                imported += 1
            else:
                target_id = str(existing["id"])
                existing["nick"] = info["nick"]
                self._save_raw(raw)
                updated += 1
            self._snapshot_dir_to_session(target_id, folder / "Cookies", folder / "Local Storage", info)
            raw = self._load_raw()
        return {"imported": imported, "updated": updated, "skipped": skipped, "accounts": self.list_accounts(now=now)}

    def _backup_active_cache_before_switch(self, *, now: float | None = None) -> None:
        info = inspect_cookie_db(self.cache_dir / "Cookies", now=now)
        if not info["valid"]:
            return
        raw = self._load_raw()
        match = next((item for item in raw["accounts"] if item.get("uid") == info["uid"]), None)
        if match is not None:
            self._snapshot_dir_to_session(
                str(match["id"]),
                self.cache_dir / "Cookies",
                self.cache_dir / "Local Storage",
                info,
            )

    def _make_rollback(self) -> Path | None:
        if not (self.cache_dir / "Cookies").exists() and not (self.cache_dir / "Local Storage").exists():
            return None
        self.rollback_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:6]
        dst = self.rollback_dir / stamp
        dst.mkdir(parents=True, exist_ok=True)
        for name in COOKIE_FILES:
            src = self.cache_dir / name
            if src.exists():
                _no_links(src)
                shutil.copy2(src, dst / name)
        _copy_storage_tree(self.cache_dir / "Local Storage", dst / "Local Storage")
        return dst

    def _clear_active_session_files(self) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        _no_links(self.cache_dir, recursive=True)
        for name in COOKIE_FILES:
            p = self.cache_dir / name
            if p.exists():
                p.unlink()
        storage = self.cache_dir / "Local Storage"
        if storage.exists():
            shutil.rmtree(storage)

    def _apply_session_folder(self, folder: Path) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        _no_links(self.cache_dir, recursive=True)
        rollback = self._make_rollback()
        try:
            self._clear_active_session_files()
            for name in COOKIE_FILES:
                src = folder / name
                if src.exists():
                    shutil.copy2(src, self.cache_dir / name)
            _copy_storage_tree(folder / "Local Storage", self.cache_dir / "Local Storage")
            applied = inspect_cookie_db(self.cache_dir / "Cookies")
            if not applied["valid"]:
                raise ValueError(applied["reason"])
        except Exception:
            if rollback is not None and rollback.exists():
                try:
                    self._clear_active_session_files()
                    for name in COOKIE_FILES:
                        src = rollback / name
                        if src.exists():
                            shutil.copy2(src, self.cache_dir / name)
                    _copy_storage_tree(rollback / "Local Storage", self.cache_dir / "Local Storage")
                except Exception:
                    pass
            raise

    def launch_account(
        self,
        account_id: str,
        game_dir: str | Path,
        *,
        server_id: int | None = None,
        clear_page_cache: bool = True,
        popen=subprocess.Popen,
        now: float | None = None,
    ) -> dict:
        """Switch MicroClient login cache (or prepare clean manual login) and launch direct to server."""
        from .game_entry import inspect_game_entry

        checked = inspect_game_entry(game_dir, running_probe=self._running_probe)
        if not checked.ok:
            raise RuntimeError(checked.error)
        resolved_dir, client_exe = checked.root, checked.component

        accounts = self.list_accounts(now=now)
        account = next((item for item in accounts if item["id"] == account_id), None)
        if account is None:
            raise KeyError(f"账号不存在：{account_id}")
        resolved_server_id = server_id_value(int(server_id if server_id else account["server_id"]))

        self._backup_active_cache_before_switch(now=now)

        session_folder = self._session_dir(account_id)
        session = self._verify_session_folder(session_folder, now=now)
        if session["valid"]:
            self._apply_session_folder(session_folder)
            mode = "direct_session"
            msg = f"已切换为「{account['alias']}」会话，正在免密直登「{SERVERS[resolved_server_id]}」"
        else:
            self._make_rollback()
            self._clear_active_session_files()
            mode = "manual_login"
            msg = f"该账号暂无有效会话缓存，已清空旧缓存并启动微端（可在右侧一键复制账密完成首登）"

        if clear_page_cache:
            clear_cache(self.cache_dir)

        args = [str(client_exe), resume_url(resolved_server_id)]
        env = microclient_launch_env(resolved_dir)
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = popen(args, cwd=str(client_exe.parent), env=env, creationflags=creationflags)

        raw = self._load_raw()
        for entry in raw["accounts"]:
            if entry.get("id") == account_id:
                entry["last_login_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
                break
        self._save_raw(raw)
        return {
            "mode": mode,
            "pid": getattr(proc, "pid", None),
            "account_id": account_id,
            "server_id": resolved_server_id,
            "server_name": SERVERS[resolved_server_id],
            "url": args[1],
            "message": msg,
        }

    def archive_corrupt_debug_log(self, game_dir: str | Path | None = None) -> bool:
        """Archive MicroClient64/debug.log when CEF reports Corrupt Index file."""
        try:
            resolved = self.detect_game_dir(game_dir)
            if resolved is None or self._running_probe():
                return False
            log = resolved / "MicroClient64" / "debug.log"
            _no_links(log)
            if not log.is_file():
                return False
            with log.open("r", encoding="utf-8", errors="replace") as f:
                if not any("Corrupt Index file" in line for line in f):
                    return False
            dest_dir = self.vault_dir / "archived-logs"
            _no_links(dest_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:6]
            shutil.move(str(log), str(dest_dir / f"{stamp}.log"))
            return True
        except Exception:
            return False

    def backup_current_if_changed(self, *, now: float | None = None) -> dict:
        """Best-effort snapshot of active MicroClient cache; safe for background CacheGuard."""
        try:
            if self._running_probe():
                return {"status": "skipped_running", "message": "游戏或登录器仍在运行，本次未改动登录缓存。"}
            info = inspect_cookie_db(self.cache_dir / "Cookies", now=now)
            if not info["valid"]:
                return {"status": "skipped_invalid", "message": "当前微端缓存没有有效 4399 登录态。"}
            accounts = self.list_accounts(now=now)
            match = next((a for a in accounts if a.get("uid") == info["uid"]), None)
            if match and match["session"]["valid"] and match["session"]["fingerprint"] == info["fingerprint"]:
                return {
                    "status": "unchanged",
                    "id": match["id"],
                    "uid": info["uid"],
                    "nick": match["alias"] or info["nick"],
                    "message": f"「{match['alias'] or info['nick']}」登录缓存未变化，无需重复保存。",
                }
            saved = self.capture_current_session(account_id=match["id"] if match else None, now=now)
            return {
                "status": "created",
                "id": saved["id"],
                "uid": saved["uid"],
                "nick": saved["alias"] or saved["nick"],
                "message": f"已保存「{saved['alias'] or saved['nick']}」的最新登录缓存。",
            }
        except Exception:
            return {"status": "failed", "message": "登录缓存备份失败，保留历史快照。"}

    def prepare_login(self, game_dir: str | Path | None = None, *, now: float | None = None) -> dict:
        """Non-blocking pre-launch handler: save active login & apply default/latest account."""
        try:
            if self._running_probe():
                return {
                    "status": "game_running",
                    "message": "游戏或登录器仍在运行，本次未改动登录缓存。",
                    "uid": "",
                    "nick": "",
                    "saved": "skipped_running",
                }
            self.archive_corrupt_debug_log(game_dir)
            saved = self.backup_current_if_changed(now=now)
            accounts = self.list_accounts(now=now)
            valid_accounts = [a for a in accounts if a["session"].get("valid")]
            if not valid_accounts:
                return {
                    "status": "empty",
                    "message": "尚无可用登录缓存，本次沿用当前缓存。",
                    "uid": "",
                    "nick": "",
                    "saved": saved["status"],
                }
            default_id = self.get_default_account_id()
            target = next((a for a in valid_accounts if a["id"] == default_id), None)
            if target is None and saved.get("id"):
                target = next((a for a in valid_accounts if a["id"] == saved["id"]), None)
            if target is None:
                target = max(valid_accounts, key=lambda a: str(a["session"].get("created") or ""))
            label = target["alias"] or target["nick"]
            current = inspect_cookie_db(self.cache_dir / "Cookies", now=now)
            if current.get("valid") and current.get("fingerprint") == target["session"]["fingerprint"]:
                return {
                    "status": "ready",
                    "uid": target["uid"],
                    "nick": label,
                    "saved": saved["status"],
                    "message": f"下次登录使用「{label}」，当前缓存已是该账户。",
                }
            self._apply_session_folder(self._session_dir(target["id"]))
            return {
                "status": "switched",
                "uid": target["uid"],
                "nick": label,
                "saved": saved["status"],
                "message": f"已切换到「{label}」的登录缓存，下次登录使用该账户。",
            }
        except Exception:
            return {
                "status": "failed",
                "uid": "",
                "nick": "",
                "saved": "",
                "message": "登录缓存未更新，本次沿用当前缓存继续启动。",
            }
