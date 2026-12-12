"""Bridge ExecutionMiniWindow onto the shared private desktop over local loopback."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import secrets
import socket
import sys
import threading
from types import SimpleNamespace
from typing import Any

PRIVATE_MINI_ARGUMENT = '--private-mini'
_LOG = logging.getLogger(__name__)
_HUD_EVENTS = frozenset({'started', 'workflow_step', 'progress', 'status', 'action_started',
                         'paused', 'workflow_recovery', 'finished', 'stopped'})
_HUD_UPDATES = frozenset({'workflow_step', 'progress', 'status', 'action_started'})
_MAX_PENDING = 64
_MINI_SETTING_KEYS = (
    'execution_mini_enabled',
    'execution_mini_corner',
    'execution_mini_edge_hide',
    'font_scale',
)


def private_mini_command(port: int, token: str, owner_pid: int) -> tuple[list[str], str, dict[str, str]]:
    """Build the command launching the private-desktop ExecutionMiniWindow host."""
    root = Path(__file__).resolve().parents[4]
    executable = Path(sys.executable)
    if getattr(sys, 'frozen', False):
        args = [str(executable)]
        root = executable.parent
    else:
        windowless = executable.with_name('pythonw.exe')
        if windowless.is_file():
            executable = windowless
        args = [str(executable), '-m', 'macroflow.ui.app']
    args.extend([PRIVATE_MINI_ARGUMENT, str(int(port)), token, str(int(owner_pid))])
    env = os.environ.copy()
    if not getattr(sys, 'frozen', False):
        env['PYTHONPATH'] = os.pathsep.join([
            str(root / '.deps'), str(root / 'src'), env.get('PYTHONPATH', ''),
        ])
    return args, str(root), env


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _mini_settings_snapshot(settings: dict[str, Any] | None) -> dict[str, Any]:
    raw = settings if isinstance(settings, dict) else {}
    return {
        key: _json_safe(raw[key])
        for key in _MINI_SETTING_KEYS
        if key in raw
    }


class PrivateMiniBridge:
    """Native-side IPC bridge streaming playback events to a mini HUD on the private desktop."""

    def __init__(self, context) -> None:
        self.context = context
        self._lock = threading.RLock()
        self._server: socket.socket | None = None
        self._port = 0
        self._token = secrets.token_hex(16)
        self._client: socket.socket | None = None
        self._process = None
        self._pending: list[dict[str, Any]] = []
        self._closed = False
        self._accept_thread: threading.Thread | None = None
        self._send_thread: threading.Thread | None = None
        self._send_ready = threading.Event()

    def _ensure_server_locked(self) -> int:
        if self._server is not None:
            return self._port
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(('127.0.0.1', 0))
        server.listen(2)
        self._server = server
        self._port = int(server.getsockname()[1])
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()
        return self._port

    def _accept_loop(self) -> None:
        while not self._closed:
            server = self._server
            if server is None:
                return
            try:
                conn, _addr = server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve_client, args=(conn,), daemon=True).start()

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(5.0)
            lines = self._read_lines(conn)
            hello = json.loads(next(lines))
            if not isinstance(hello, dict) or hello.get('token') != self._token:
                return
            conn.settimeout(.5)
            with self._lock:
                old = self._client
                self._client = conn
                if old is not None and old is not conn:
                    try:
                        old.shutdown(socket.SHUT_RDWR)
                        old.close()
                    except OSError:
                        pass
                self._send_ready.set()
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    cmd = json.loads(line)
                except ValueError:
                    continue
                if isinstance(cmd, dict):
                    self._dispatch_command(cmd.get('command'))
        except (OSError, ValueError, StopIteration):
            pass
        finally:
            with self._lock:
                if self._client is conn:
                    self._client = None
            try:
                conn.close()
            except OSError:
                pass

    def _read_lines(self, conn):
        # A timed-out makefile reader cannot safely be reused. recv preserves
        # partial commands while the shared socket deadline bounds slow sends.
        pending = b''
        authenticated = False
        while not self._closed:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                if not authenticated:
                    return
                continue
            if not chunk:
                return
            pending += chunk
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                yield line.decode('utf-8', errors='replace')
                authenticated = True

    def _dispatch_command(self, command: Any) -> None:
        try:
            if command == 'toggle_pause':
                toggle = getattr(self.context, 'toggle_pause', None)
                if callable(toggle):
                    toggle()
            elif command == 'stop':
                stop = getattr(self.context, 'stop_execution', None)
                if callable(stop):
                    stop()
                else:
                    playback = getattr(self.context, 'playback', None)
                    if playback is not None:
                        playback.stop()
        except Exception:
            _LOG.debug('处理私有桌面小窗指令失败', exc_info=True)

    def _write_line(self, client, payload: dict[str, Any]) -> bool:
        data = (json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8')
        try:
            client.sendall(data)
            return True
        except OSError:
            _LOG.warning('私有桌面小窗发送超时或连接中断，已断开显示通道')
            with self._lock:
                if self._client is client:
                    self._client = None
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass
            return False

    def _send_or_queue_locked(self, payload: dict[str, Any]) -> None:
        event = payload.get('event', {})
        kind = event.get('kind')
        if kind in _HUD_UPDATES:
            # Replace only superseded HUD state in the same lifecycle segment.
            for index in range(len(self._pending) - 1, -1, -1):
                previous = self._pending[index].get('event', {})
                if previous.get('kind') not in _HUD_UPDATES:
                    break
                if (previous.get('kind'), previous.get('workflow_id'), previous.get('workflow_run')) == (
                        kind, event.get('workflow_id'), event.get('workflow_run')):
                    del self._pending[index]
                    break
        if len(self._pending) >= _MAX_PENDING:
            discard = next((i for i, item in enumerate(self._pending)
                            if item.get('event', {}).get('kind') in _HUD_UPDATES), None)
            if discard is None:
                # An unreadable HUD must disconnect, not retain unlimited history
                # or hold up execution. Logs and execution control stay independent.
                _LOG.warning('私有桌面小窗发送队列已满，已断开慢显示通道')
                client, self._client = self._client, None
                self._pending.clear()
                if client is not None:
                    try:
                        client.shutdown(socket.SHUT_RDWR)
                        client.close()
                    except OSError:
                        pass
                return
            del self._pending[discard]
        self._pending.append(payload)
        if self._send_thread is None:
            self._send_thread = threading.Thread(target=self._send_loop,
                                                 name='MacroFlowPrivateMiniSender', daemon=True)
            self._send_thread.start()
        self._send_ready.set()

    def _send_loop(self):
        while self._send_ready.wait():
            with self._lock:
                if self._closed:
                    return
                if self._client is None or not self._pending:
                    self._send_ready.clear()
                    continue
                client = self._client
                payload = self._pending.pop(0)
            # Socket waits must never hold the lock needed by the GUI event caller.
            self._write_line(client, payload)

    def _child_running_locked(self) -> bool:
        proc = self._process
        if proc is None:
            return False
        try:
            if proc.poll() is None:
                return True
        except Exception:
            pass
        self._close_process_locked()
        return False

    def _close_process_locked(self) -> None:
        proc = self._process
        self._process = None
        if proc is not None and getattr(proc, 'handle', None) is not None:
            try:
                proc.handle.Close()
            except Exception:
                pass

    def _ensure_started_locked(self) -> bool:
        if self._closed:
            return False
        if self._child_running_locked():
            return True
        port = self._ensure_server_locked()
        ensure_desktop = getattr(self.context, 'ensure_private_desktop', None)
        desktop = ensure_desktop() if callable(ensure_desktop) else None
        if desktop is None:
            from macroflow.execution.workspace_instance import current_workspace

            workspace = current_workspace()
            desktop = getattr(workspace, 'desktop', None)
        if desktop is None:
            return False
        args, cwd, env = private_mini_command(port, self._token, os.getpid())
        self._process = desktop.start(args, cwd=cwd, env=env)
        return True

    def handle_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get('kind') or '')
        if kind not in _HUD_EVENTS:
            return  # Ignored by ExecutionMiniWindow; logs retain their original sink.
        payload = {'event': _json_safe(event)}
        if kind == 'started':
            payload['settings'] = _mini_settings_snapshot(getattr(self.context, 'settings', None))
        try:
            with self._lock:
                if self._closed:
                    return
                if kind == 'started':
                    enabled = bool(getattr(self.context, 'settings', {}).get('execution_mini_enabled', True))
                    if not enabled:
                        if self._child_running_locked():
                            self._send_or_queue_locked({'event': {'kind': 'stopped'}})
                        return
                    if not self._ensure_started_locked():
                        return
                    self._pending.clear()
                    self._send_or_queue_locked(payload)
                    return
                if not self._child_running_locked():
                    return
                self._send_or_queue_locked(payload)
        except Exception:
            _LOG.warning('转发执行事件到私有桌面小窗失败', exc_info=True)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._pending.clear()
            self._send_ready.set()
            client, self._client = self._client, None
            server, self._server = self._server, None
            self._close_process_locked()
        for sock in (client, server):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass


def _owner_alive(owner_handle) -> bool:
    if owner_handle is None:
        return True
    try:
        import win32event

        return win32event.WaitForSingleObject(owner_handle, 0) == win32event.WAIT_TIMEOUT
    except Exception:
        return True


def run_private_mini(port: int, token: str, owner_pid: int) -> int:
    """Entry point running inside the private desktop to display ExecutionMiniWindow."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from macroflow.core import storage
    from macroflow.core.display_dpi import enable_per_monitor_dpi_awareness
    from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
    from macroflow.ui.qt.theme import FONT_SCALE_KEY, apply_theme

    enable_per_monitor_dpi_awareness()
    owner_handle = None
    try:
        import win32api
        import win32con

        owner_handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(owner_pid))
    except Exception:
        owner_handle = None

    try:
        conn = socket.create_connection(('127.0.0.1', int(port)), timeout=10.0)
        conn.settimeout(None)
        conn.sendall((json.dumps({'token': token}) + '\n').encode('utf-8'))
    except OSError:
        if owner_handle is not None:
            owner_handle.Close()
        return 1

    settings = dict(storage.load_app_settings())
    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0]])
    apply_theme(app, settings.get(FONT_SCALE_KEY))
    app.setQuitOnLastWindowClosed(False)

    send_lock = threading.Lock()

    def send_command(command: str) -> None:
        data = (json.dumps({'command': command}) + '\n').encode('utf-8')
        with send_lock:
            try:
                conn.sendall(data)
            except OSError:
                pass

    playback = SimpleNamespace(paused=False, running=False, stop=lambda: send_command('stop'))
    proxy_context = SimpleNamespace(
        settings=settings,
        playback=playback,
        toggle_pause=lambda: send_command('toggle_pause'),
    )
    mini = ExecutionMiniWindow(proxy_context)
    mini.set_recording(False)

    messages: SimpleQueue[dict[str, Any] | None] = SimpleQueue()

    def read_loop() -> None:
        try:
            reader = conn.makefile('r', encoding='utf-8', errors='replace')
            for line in reader:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    messages.put(msg)
        except OSError:
            pass
        finally:
            messages.put(None)

    threading.Thread(target=read_loop, daemon=True).start()

    def finish() -> None:
        timer.stop()
        try:
            mini.shutdown()
        finally:
            try:
                conn.close()
            except OSError:
                pass
            if owner_handle is not None:
                try:
                    owner_handle.Close()
                except Exception:
                    pass
            app.quit()

    def pump() -> None:
        if not _owner_alive(owner_handle):
            finish()
            return
        while True:
            try:
                msg = messages.get_nowait()
            except Empty:
                break
            if msg is None or msg.get('command') == 'shutdown':
                finish()
                return
            incoming_settings = msg.get('settings')
            if isinstance(incoming_settings, dict):
                settings.update(incoming_settings)
            event = msg.get('event')
            if not isinstance(event, dict):
                continue
            kind = str(event.get('kind') or '')
            if kind == 'started':
                playback.running = True
                playback.paused = False
                if bool(settings.get('execution_mini_enabled', True)):
                    mini.set_recording(False)
                    mini.show_for(
                        str(event.get('text') or event.get('label') or '正在执行'),
                        '准备目标窗口',
                        workflow_id=event.get('workflow_id'),
                        workflow_run=event.get('workflow_run'),
                    )
                else:
                    mini.hide()
            elif kind in ('finished', 'stopped'):
                playback.running = False
                playback.paused = False
                mini.hide()
            else:
                if kind == 'paused':
                    playback.paused = bool(event.get('paused'))
                if mini.isVisible():
                    mini.update_playback(event)

    timer = QTimer()
    timer.setInterval(30)
    timer.timeout.connect(pump)
    timer.start()
    return int(app.exec())
