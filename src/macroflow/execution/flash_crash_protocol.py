"""Recognize the AIR crash state and use the 4399 microclient's relogin callback."""
import json
import re
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

import psutil


DEVTOOLS_HOST = "127.0.0.1"
DEVTOOLS_PORT = 2012
DEVTOOLS_TIMEOUT = 2
LOBBY_HOST = "cdn.4399ssjj.com"
LOBBY_PATH = r"/s[0-9]+/lobby_truly\.php"

# This is the state set by LobbyCrashCallBack. The stock air_relogin handler
# calls wdapp.backToLogin(). Keep the guard in the document so a lost reply,
# a second monitor or toggling the plugin cannot dispatch the same relogin again.
CRASH_CHECK = r"""(function (relogin) {
    if (location.protocol !== 'https:' || location.host !== 'cdn.4399ssjj.com' ||
            !/^\/s[0-9]+\/lobby_truly\.php$/.test(location.pathname)) return null;
    var panel = document.getElementById('airNotLoad');
    if (!panel || panel.style.display !== 'block') {
        if (relogin && panel) delete panel.__macroflowReloginSent;
        return null;
    }
    if (!relogin) return 'crashed';
    var control = document.getElementById('air_relogin');
    if (!control || !panel.contains(control) || !window.wdapp ||
            typeof window.wdapp.backToLogin !== 'function') return 'unavailable';
    if (panel.__macroflowReloginSent) return null;
    panel.__macroflowReloginSent = true;
    try {
        window.wdapp.backToLogin();
        return 'sent';
    } catch (error) {
        return 'failed';
    }
})"""


def _microclient_listener(game_directory, root=None):
    for conn in psutil.net_connections(kind="tcp4"):
        # The same CEF listener was reported as LISTEN, NONE and CLOSE on Windows.
        # Verify ownership of the connected socket before sending the command.
        if conn.raddr or not conn.pid or conn.laddr != (DEVTOOLS_HOST, DEVTOOLS_PORT):
            continue
        process = psutil.Process(conn.pid)
        exe = Path(process.exe())
        if (exe.name.casefold() == "microclient.exe"
                and exe.parent.name.casefold() == "microclient64"
                and (exe.parent.parent / "Lobby" / "AirLobbyPreloader.exe").is_file()):
            if game_directory is not None and exe.parent.parent.resolve() != game_directory:
                continue
            if root is not None and (not root.is_running()
                                     or process != root and root not in process.parents()):
                continue
            return process
    return None


def _lobby_socket_url():
    http = HTTPConnection(DEVTOOLS_HOST, DEVTOOLS_PORT, timeout=DEVTOOLS_TIMEOUT)
    try:
        http.request("GET", "/json/list")
        response = http.getresponse()
        if response.status != 200:
            return None
        targets = json.loads(response.read(65536))
    finally:
        http.close()
    if not isinstance(targets, list):
        return None
    urls = []
    for target in targets:
        if not isinstance(target, dict) or target.get("type") != "page":
            continue
        address, page_id = target.get("url"), target.get("id")
        if not isinstance(address, str) or not isinstance(page_id, str):
            continue
        url = urlsplit(address)
        if (url.scheme == "https" and url.netloc == LOBBY_HOST
                and re.fullmatch(LOBBY_PATH, url.path)
                and re.fullmatch(r"[\w-]+", page_id, flags=re.ASCII)):
            urls.append(f"ws://{DEVTOOLS_HOST}:{DEVTOOLS_PORT}/devtools/page/{page_id}")
    return urls[0] if len(urls) == 1 else None


def check_flash_crash(stop, *, relogin=False, game_directory=None, root=None, blocked=None):
    """Return a crash or dispatch status for the active client, if available."""
    if stop.is_set() or (blocked is not None and blocked()):
        return None
    try:
        from websocket import WebSocketException, create_connection
    except ImportError:
        return "missing_dependency"
    try:
        process = _microclient_listener(game_directory, root)
        if process is None:
            return None
        url = _lobby_socket_url()
        if url is None or stop.is_set() or not process.is_running():
            return None
        ws = create_connection(url, timeout=DEVTOOLS_TIMEOUT, suppress_origin=True,
                               http_no_proxy=[DEVTOOLS_HOST], redirect_limit=0)
        try:
            local, peer = ws.sock.getsockname(), ws.sock.getpeername()
            if peer != (DEVTOOLS_HOST, DEVTOOLS_PORT):
                return None
            owned = any(conn.pid == process.pid and conn.laddr == peer and conn.raddr == local
                        for conn in psutil.net_connections(kind="tcp4"))
            if (not owned or not process.is_running() or stop.is_set()
                    or (blocked is not None and blocked())):
                return None
            ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": f"{CRASH_CHECK}({json.dumps(relogin)})",
                "returnByValue": True,
            }}))
            deadline = time.monotonic() + DEVTOOLS_TIMEOUT
            while not stop.is_set() and (remaining := deadline - time.monotonic()) > 0:
                ws.settimeout(remaining)
                reply = json.loads(ws.recv())
                if isinstance(reply, dict) and reply.get("id") == 1:
                    result = reply.get("result")
                    value = result.get("result") if isinstance(result, dict) else None
                    return value.get("value") if isinstance(value, dict) else None
        finally:
            ws.close(timeout=0)
    except (psutil.Error, OSError, HTTPException, ValueError, WebSocketException):
        # CEF commonly closes or replaces targets during login/exit.
        return None
