"""Tests ensuring the Settings '私有桌面' toggle routes execution onto the shared private desktop."""
from __future__ import annotations

import contextlib
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from tests.game_entry_fixture import game_dir as make_game_dir

from macroflow.core.models import MacroScript, Workflow
from macroflow.core.storage import save_script
from macroflow.execution import background_policy as policy
from macroflow.execution import private_execution, workspace_instance
from macroflow.execution.adventure_recovery import SERVERS
from macroflow.services.playback import PlaybackService
from macroflow.services.private_desktop import PrivateDesktop
from macroflow.services.ssjj_accounts import SSJJAccountVault
from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.ssjj_accounts import SSJJAccountsPage


def _create_cookie_db(path: Path, *, uid: str = "1001001", nick: str = "Alpha") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    chrome_exp = int((time.time() + 86400.0 + 11644473600) * 1000000)
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute(
            "CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, expires_utc INTEGER, persistent INTEGER)"
        )
        rows = [
            (".4399.com", "Pauth", f"{uid}|phone_shared|token", chrome_exp, 1),
            (".4399.com", "Uauth", f"u-{uid}", chrome_exp, 1),
            (".4399.com", "Xauth", f"x-{uid}", chrome_exp, 1),
            (".4399.com", "Puser", "18300001111", chrome_exp, 1),
            (".4399.com", "Pnick", nick, chrome_exp, 1),
        ]
        db.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?)", rows)
        db.commit()


def _make_fake_desktop():
    desktop = Mock()
    process = Mock()
    process.pid = 7788
    process.handle = Mock()
    desktop.start.return_value = process
    return desktop, process


class PrivateDesktopExecutionSettingTests(unittest.TestCase):
    def setUp(self):
        Path(".tmp/private-desktop-setting-tests").mkdir(parents=True, exist_ok=True)
        self.temp = self.enterContext(TemporaryDirectory(dir=".tmp/private-desktop-setting-tests"))
        self.addCleanup(workspace_instance.release_workspace)

    def test_execution_workspace_binds_and_restores_on_exit_and_exception(self):
        desktop_a = Mock(name="desktop_a")
        desktop_b = Mock(name="desktop_b")
        self.assertIsNone(workspace_instance.current_workspace())

        with self.assertRaisesRegex(RuntimeError, "私有桌面尚未就绪"):
            with workspace_instance.execution_workspace(None):
                pass

        with workspace_instance.execution_workspace(desktop_a):
            self.assertIs(workspace_instance.current_workspace().desktop, desktop_a)
            with self.assertRaisesRegex(ValueError, "boom"):
                with workspace_instance.execution_workspace(desktop_b):
                    self.assertIs(workspace_instance.current_workspace().desktop, desktop_b)
                    raise ValueError("boom")
            self.assertIs(workspace_instance.current_workspace().desktop, desktop_a)

        self.assertIsNone(workspace_instance.current_workspace())
        desktop_a.close.assert_not_called()
        desktop_b.close.assert_not_called()

    def test_playback_script_and_workflow_launch_on_shared_private_desktop_when_checked(self):
        desktop, process = _make_fake_desktop()
        shared = Mock(spec=PrivateDesktop)
        shared.ensure_desktop = Mock(return_value=desktop)

        exe_path = Path(self.temp) / "demo_tool.exe"
        exe_path.write_bytes(b"MZ")

        service = PlaybackService()
        service.player.execution_display = None
        service.set_private_desktop_provider(shared.ensure_desktop)
        policy.apply_policy(service.player, {policy.PRIVATE_DESKTOP_KEY: True})

        script = MacroScript(name="private-open", actions=[{"type": "open_app", "path": str(exe_path)}], settings={})
        with patch("os.startfile", side_effect=AssertionError("should not launch on native desktop")):
            self.assertTrue(service.start_script(script))
            self.assertTrue(service.wait(10))
        self.assertTrue(service.last_ok, service.last_error)
        shared.ensure_desktop.assert_called_once()
        desktop.start.assert_called_once_with([str(exe_path)], cwd=str(exe_path.parent), env=None)
        process.handle.Close.assert_called_once()
        desktop.close.assert_not_called()
        self.assertIsNone(workspace_instance.current_workspace())
        self.assertFalse(private_execution.is_private_execution(service.player))

        # Now run a workflow step referencing ssjj_account_login with the same setting.
        desktop.start.reset_mock()
        process.handle.Close.reset_mock()
        game_dir = Path(self.temp) / "game"
        (game_dir / "MicroClient64").mkdir(parents=True, exist_ok=True)
        make_game_dir(game_dir)
        vault = SSJJAccountVault(
            vault_dir=Path(self.temp) / "vault",
            cache_dir=Path(self.temp) / "cache",
            handytools_dir=Path(self.temp) / "ht",
            running_probe=lambda: False,
        )
        _create_cookie_db(Path(self.temp) / "cache" / "Cookies")
        acc = vault.capture_current_session(default_server_id=1)

        script_path = Path(self.temp) / "login_step.json"
        save_script(
            MacroScript(
                name="login-step",
                actions=[{
                    "type": "ssjj_account_login",
                    "account_id": acc["id"],
                    "server_id": 5,
                    "game_dir": str(game_dir),
                    "close_existing": True,
                    "wait_for_lobby": True,
                }],
                settings={},
            ),
            script_path,
        )
        workflow = Workflow(name="private-workflow", steps=[{"script": str(script_path), "repeats": 1}])

        observed_desktops = []

        def fake_enter_server(*_args, **_kwargs):
            observed_desktops.append(workspace_instance.current_workspace().desktop)
            return SimpleNamespace(hwnd=909, pid=process.pid, server_id=5, server_name=SERVERS[5])

        with (
            patch("macroflow.services.ssjj_accounts.SSJJAccountVault", return_value=vault),
            patch("macroflow.execution.player.apps.close_targets", return_value=[]),
            patch("macroflow.execution.game_server.enter_game_server", side_effect=fake_enter_server),
        ):
            self.assertTrue(service.start_workflow(workflow, test_mode=True))
            self.assertTrue(service.wait(10))
        self.assertTrue(service.last_ok, service.last_error)
        self.assertEqual(observed_desktops, [desktop])
        desktop.start.assert_called_once()
        self.assertIn(str(game_dir / "MicroClient64" / "MicroClient.exe"), desktop.start.call_args.args[0][0])
        self.assertIsNone(workspace_instance.current_workspace())

    def test_playback_unchecked_does_not_open_private_desktop(self):
        provider = Mock(side_effect=AssertionError("should not initialize private desktop"))
        service = PlaybackService()
        service.player.execution_display = None
        service.set_private_desktop_provider(provider)
        policy.apply_policy(service.player, {policy.PRIVATE_DESKTOP_KEY: False})

        observed = []

        def check_script(_ctx):
            observed.append(workspace_instance.current_workspace())

        script = MacroScript(name="native-run", actions=[{"type": "delay", "ms": 1}], settings={})
        with patch.object(service.player, "_wait", side_effect=lambda *_a, **_k: observed.append(workspace_instance.current_workspace())):
            self.assertTrue(service.start_script(script))
            self.assertTrue(service.wait(10))
        self.assertTrue(service.last_ok, service.last_error)
        provider.assert_not_called()
        self.assertTrue(observed)
        self.assertEqual(set(observed), {None})

    def test_context_skips_native_resolution_and_logs_private_desktop_mode(self):
        logs = []
        player = SimpleNamespace()
        hotkey_player = SimpleNamespace()
        context = SimpleNamespace(
            settings={
                "execution_resolution": "Test display mode",
                policy.PRIVATE_DESKTOP_KEY: True,
                policy.NO_FOCUS_KEY: True,
            },
            playback=SimpleNamespace(player=player, set_private_desktop_provider=Mock()),
            hotkey_playback=SimpleNamespace(player=hotkey_player, set_private_desktop_provider=Mock()),
            bound_hwnd=None,
            _fit_windows_to_screen=Mock(),
            _append_log=logs.append,
        )
        with (
            patch("macroflow.execution.workspace_instance.current_workspace", return_value=None),
            patch("macroflow.core.resolution.build_resolution_action") as build,
            patch("macroflow.services.workflow._apply_resolution") as apply_res,
        ):
            AppContext._apply_execution_resolution(context)
        build.assert_not_called()
        apply_res.assert_not_called()

        AppContext._apply_background_policy(context)
        self.assertTrue(policy.player_private_desktop(player))
        self.assertTrue(policy.player_private_desktop(hotkey_player))
        self.assertFalse(any("回退" in line or "不在私有桌面" in line for line in logs), logs)
        self.assertTrue(any("全部操作在私有桌面执行" in line for line in logs), logs)

    def test_main_window_wires_shared_private_desktop_provider(self):
        provider = Mock()
        window = Mock()
        window.settings_page.private_desktop.ensure_desktop = provider
        with patch("macroflow.ui.qt.app.current_workspace", return_value=None):
            MainWindow._wire(window)
        window.context.set_private_desktop_provider.assert_called_once_with(provider)

    def test_account_page_direct_login_uses_shared_private_desktop_when_checked(self):
        desktop, process = _make_fake_desktop()
        game_dir = Path(self.temp) / "game"
        (game_dir / "MicroClient64").mkdir(parents=True, exist_ok=True)
        make_game_dir(game_dir)

        vault = SSJJAccountVault(
            vault_dir=Path(self.temp) / "vault",
            cache_dir=Path(self.temp) / "cache",
            handytools_dir=Path(self.temp) / "ht",
            running_probe=lambda: False,
        )
        _create_cookie_db(Path(self.temp) / "cache" / "Cookies")
        acc = vault.capture_current_session(default_server_id=1)

        banners = []
        fake_page = SimpleNamespace(
            vault=vault,
            _popen=subprocess.Popen,
            context=SimpleNamespace(
                settings={policy.PRIVATE_DESKTOP_KEY: True},
                ensure_private_desktop=Mock(return_value=desktop),
            ),
            clear_cache_check=SimpleNamespace(isChecked=lambda: False),
            _game_dir=lambda: game_dir,
            refresh_accounts=Mock(),
            _set_banner=banners.append,
        )
        SSJJAccountsPage._launch_account(fake_page, acc["id"])
        desktop.start.assert_called_once()
        process.handle.Close.assert_called_once()
        self.assertEqual(len(banners), 1)
        self.assertIn("已在私有桌面启动", banners[0])

    def test_account_login_fails_fast_in_companion_when_game_is_only_running_on_native_desktop(self):
        desktop, _ = _make_fake_desktop()
        game_dir = Path(self.temp) / "game"
        (game_dir / "MicroClient64").mkdir(parents=True, exist_ok=True)
        make_game_dir(game_dir)

        vault = SSJJAccountVault(
            vault_dir=Path(self.temp) / "vault",
            cache_dir=Path(self.temp) / "cache",
            handytools_dir=Path(self.temp) / "ht",
            running_probe=lambda: False,
        )
        _create_cookie_db(Path(self.temp) / "cache" / "Cookies")
        acc = vault.capture_current_session(default_server_id=1)
        vault._running_probe = lambda: True

        service = PlaybackService()
        service.player.execution_display = None
        policy.apply_policy(service.player, {policy.PRIVATE_DESKTOP_KEY: True})

        script = MacroScript(
            name="native-conflict",
            actions=[{
                "type": "ssjj_account_login",
                "account_id": acc["id"],
                "game_dir": str(game_dir),
                "close_existing": True,
            }],
            settings={},
        )
        with (
            patch.object(workspace_instance, "_session", SimpleNamespace(desktop=desktop)),
            patch("macroflow.services.ssjj_accounts.SSJJAccountVault", return_value=vault),
            patch("macroflow.execution.player.apps.close_targets", return_value=[]),
        ):
            self.assertTrue(service.start_script(script))
            self.assertTrue(service.wait(10))
        self.assertFalse(service.last_ok)
        self.assertIn("原生桌面仍有生死狙击微端运行", service.last_error)
        desktop.start.assert_not_called()

    def test_execution_workspace_closes_orphaned_game_processes_when_switching_accounts(self):
        desktop, process = _make_fake_desktop()
        desktop.owns_process.return_value = False
        game_dir = Path(self.temp) / "game"
        (game_dir / "MicroClient64").mkdir(parents=True, exist_ok=True)
        make_game_dir(game_dir)

        running = [False]
        vault = SSJJAccountVault(
            vault_dir=Path(self.temp) / "vault",
            cache_dir=Path(self.temp) / "cache",
            handytools_dir=Path(self.temp) / "ht",
            running_probe=lambda: running[0],
        )
        _create_cookie_db(Path(self.temp) / "cache" / "Cookies")
        acc = vault.capture_current_session(default_server_id=1)
        running[0] = True

        service = PlaybackService()
        service.player.execution_display = None
        service.set_private_desktop_provider(lambda: desktop)
        policy.apply_policy(service.player, {policy.PRIVATE_DESKTOP_KEY: True})

        script = MacroScript(
            name="orphan-close-and-login",
            actions=[{
                "type": "ssjj_account_login",
                "account_id": acc["id"],
                "game_dir": str(game_dir),
                "close_existing": True,
                "wait_for_lobby": False,
            }],
            settings={},
        )
        closed_calls = []

        def fake_close(action):
            closed_calls.append(action)
            running[0] = False

        with (
            patch("macroflow.services.ssjj_accounts.SSJJAccountVault", return_value=vault),
            patch("macroflow.execution.player.apps.close_targets", return_value=[]),
            patch.object(service.player, "_execute_close_app", side_effect=fake_close),
        ):
            self.assertTrue(service.start_script(script))
            self.assertTrue(service.wait(10))
        self.assertTrue(service.last_ok, service.last_error)
        self.assertEqual(len(closed_calls), 1)
        self.assertEqual(closed_calls[0]["name"], "MicroClient.exe")
        desktop.start.assert_called_once()
        process.handle.Close.assert_called_once()


class PrivateDesktopFloatingUITests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(workspace_instance.release_workspace)

    def test_main_window_routes_mini_to_private_desktop_and_hides_native_mini(self):
        from macroflow.ui.qt import app as app_module

        desktop, process = _make_fake_desktop()
        process.poll.return_value = None
        existing_native_mini = Mock()
        window = SimpleNamespace()
        window.context = SimpleNamespace(
            settings={policy.PRIVATE_DESKTOP_KEY: True, "execution_mini_enabled": True},
            recording=SimpleNamespace(running=False),
            playback=SimpleNamespace(running=True, stop=Mock()),
            toggle_pause=Mock(),
            ensure_private_desktop=Mock(return_value=desktop),
        )
        window._scheduled_session = None
        window._execution_window = Mock()
        window.navigation_minimap = Mock()
        window.mini = existing_native_mini
        window._private_mini = None
        window._ensure_mini = Mock(side_effect=AssertionError("native mini must not be created"))
        window._update_controls = Mock()

        with (
            patch.object(app_module, "companion_workspace", return_value=None),
            patch.object(app_module.QTimer, "singleShot"),
        ):
            app_module.MainWindow._on_playback_event(window, {"kind": "started", "text": "工作流 · 测试"})
            app_module.MainWindow._on_playback_event(window, {"kind": "progress", "text": "步骤 1"})
            app_module.MainWindow._on_playback_event(window, {"kind": "finished", "ok": True})

        existing_native_mini.hide.assert_called()
        window._ensure_mini.assert_not_called()
        desktop.start.assert_called_once()
        launch_args = desktop.start.call_args.args[0]
        self.assertIn("--private-mini", launch_args)
        self.assertEqual([call.args[0] for call in window.navigation_minimap.handle_event.call_args_list], [
            {"kind": "started", "text": "工作流 · 测试"},
            {"kind": "progress", "text": "步骤 1"},
            {"kind": "finished", "ok": True},
        ])
        window.navigation_minimap.shutdown.assert_not_called()
        window._shutdown_done = False
        window._delay_timer = Mock()
        window.tray = None
        window.context.shutdown = Mock()
        app_module.MainWindow._shutdown(window)
        window.navigation_minimap.shutdown.assert_called_once_with()
        existing_native_mini.shutdown.assert_called_once_with()
        window.context.shutdown.assert_called_once_with()

    def test_companion_main_window_keeps_local_mini_inside_private_desktop(self):
        from macroflow.ui.qt import app as app_module

        local_mini = Mock()
        window = SimpleNamespace()
        window.context = SimpleNamespace(
            settings={policy.PRIVATE_DESKTOP_KEY: True, "execution_mini_enabled": True},
            recording=SimpleNamespace(running=False),
            playback=SimpleNamespace(running=True, stop=Mock()),
        )
        window._scheduled_session = None
        window._execution_window = Mock()
        window.navigation_minimap = Mock()
        window.mini = local_mini
        window._private_mini = None
        window._ensure_mini = Mock(return_value=local_mini)
        window._update_controls = Mock()

        with (
            patch.object(app_module, "companion_workspace", return_value=object()),
            patch.object(app_module.QTimer, "singleShot"),
        ):
            app_module.MainWindow._on_playback_event(window, {"kind": "started", "text": "私有伴随"})

        local_mini.show_for.assert_called_once()
        self.assertIsNone(window._private_mini)
        window.navigation_minimap.handle_event.assert_called_once_with({"kind": "started", "text": "私有伴随"})
        window.navigation_minimap.shutdown.assert_not_called()
        window._shutdown_done = False
        window._delay_timer = Mock()
        window.tray = None
        window.context.shutdown = Mock()
        app_module.MainWindow._shutdown(window)
        window.navigation_minimap.shutdown.assert_called_once_with()
        local_mini.shutdown.assert_called_once_with()
        window.context.shutdown.assert_called_once_with()

    def test_private_mini_bridge_streams_events_and_dispatches_pause_and_stop(self):
        from macroflow.ui.qt.private_mini import PRIVATE_MINI_ARGUMENT, PrivateMiniBridge

        desktop = Mock()
        context = SimpleNamespace(
            settings={policy.PRIVATE_DESKTOP_KEY: True, "execution_mini_enabled": True},
            toggle_pause=Mock(),
            stop_execution=Mock(),
            playback=SimpleNamespace(stop=Mock()),
            ensure_private_desktop=Mock(return_value=desktop),
        )
        bridge = PrivateMiniBridge(context)
        self.addCleanup(bridge.shutdown)

        peer_state: dict[str, object] = {}

        def spawn_fake_child(args, cwd=None, env=None):
            idx = args.index(PRIVATE_MINI_ARGUMENT)
            port = int(args[idx + 1])
            token = args[idx + 2]
            conn = socket.create_connection(("127.0.0.1", port), timeout=5.0)
            conn.sendall((json.dumps({"token": token}) + "\n").encode("utf-8"))
            peer_state["conn"] = conn
            proc = Mock()
            proc.handle = Mock()
            proc.poll.return_value = None
            return proc

        desktop.start.side_effect = spawn_fake_child
        bridge.handle_event({"kind": "started", "text": "工作流 · 冒险"})
        bridge.handle_event({"kind": "workflow_step", "row": 1, "total": 2, "text": "1/2 · 登录"})

        conn: socket.socket = peer_state["conn"]
        self.addCleanup(conn.close)
        reader = conn.makefile("r", encoding="utf-8", errors="replace")
        received = [json.loads(reader.readline()), json.loads(reader.readline())]
        self.assertEqual(received[0]["event"]["kind"], "started")
        self.assertEqual(received[1]["event"]["row"], 1)

        conn.sendall((json.dumps({"command": "toggle_pause"}) + "\n").encode("utf-8"))
        conn.sendall((json.dumps({"command": "stop"}) + "\n").encode("utf-8"))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (
            not context.toggle_pause.called or not context.stop_execution.called
        ):
            time.sleep(0.02)
        context.toggle_pause.assert_called_once_with()
        context.stop_execution.assert_called_once_with()

    def test_execution_window_policy_does_not_steal_topmost_when_private_desktop_checked(self):
        from macroflow.ui.qt.execution_window import ExecutionWindowPolicy

        policy_obj = ExecutionWindowPolicy.__new__(ExecutionWindowPolicy)
        policy_obj.window = Mock()
        policy_obj.context = SimpleNamespace(settings={
            policy.PRIVATE_DESKTOP_KEY: True,
            "main_window_always_on_top": False,
            "execution_main_window_topmost": True,
        })
        policy_obj.persistent = True
        policy_obj.original = None
        policy_obj.timer = Mock()

        with (
            patch("macroflow.ui.qt.execution_window.companion_workspace", return_value=None),
            patch("macroflow.ui.qt.execution_window.set_window_topmost") as topmost,
        ):
            ExecutionWindowPolicy.handle(policy_obj, {"kind": "started"})

        self.assertIsNone(policy_obj.original)
        topmost.assert_not_called()
        policy_obj.window.showMinimized.assert_not_called()

    def test_detect_overlay_routes_to_private_desktop_and_never_falls_back_to_native(self):
        from macroflow.ui import detect_overlay as overlay

        fake_desktop = Mock(handle=0x1234)
        with workspace_instance.execution_workspace(fake_desktop):
            handle = overlay._active_private_desktop_handle()
            self.assertEqual(handle, 0x1234)

            with (
                patch.object(overlay, "_ensure_window", return_value=999) as ensure_win,
                patch.object(overlay._user32, "PostMessageW", return_value=1),
                patch.dict(overlay._pending_by_hwnd, {}, clear=True),
            ):
                self.assertTrue(overlay.show_overlay(10, 20, 100, 50, label="红门"))
                ensure_win.assert_called_once_with(None, desktop_handle=0x1234)
                self.assertIn(999, overlay._pending_by_hwnd)

            ready = threading.Event()
            key = (0x1234, "fail_key")
            with (
                patch.object(overlay._user32, "SetThreadDesktop", return_value=0) as set_desktop,
                patch.object(overlay._user32, "CreateWindowExW") as create_win,
                patch.dict(overlay._key_threads, {key: threading.current_thread()}, clear=False),
                patch.dict(overlay._key_ready, {key: ready}, clear=False),
                self.assertLogs(overlay.__name__, level="WARNING"),
            ):
                overlay._window_loop(key, ready, 0x1234)
            set_desktop.assert_called_once()
            create_win.assert_not_called()
            self.assertTrue(ready.is_set())


class PrivateDesktopWin32OwnershipTests(unittest.TestCase):
    def test_closing_group_pending_skips_unrelated_processes_when_scanning_for_descendants(self):
        import psutil
        from macroflow.execution import process_close

        def make_proc(pid, ppid, name, created=100.0):
            proc = Mock(pid=pid)
            proc.is_running.return_value = True
            proc.create_time.return_value = created
            proc.ppid.return_value = ppid
            proc.name.return_value = name
            return proc

        root = make_proc(10, 1, "MicroClient.exe", 10.0)
        late_child = make_proc(11, 10, "AirLobbyPreloader.exe", 20.0)
        unrelated_elevated = make_proc(2708, 4, "SecurityHealthService.exe", 5.0)

        desktop = Mock()

        def owns(proc):
            if proc.pid == 2708:
                raise RuntimeError("无法确认后台进程的桌面归属（PID 2708，TID 37028，GetThreadDesktop，Win32 5）；未关闭该进程")
            return proc.pid in (10, 11)

        desktop.owns_process.side_effect = owns
        with (
            patch.object(workspace_instance, "current_workspace", return_value=SimpleNamespace(desktop=desktop)),
            patch.object(psutil, "process_iter", return_value=[root, late_child, unrelated_elevated]),
        ):
            group = process_close.ClosingProcessGroup([root])
            pending = group.pending()
        self.assertEqual(pending, [root, late_child])

    def test_owns_process_tolerates_partial_win32_5_and_treats_fully_denied_as_not_owned(self):
        import pywintypes
        from macroflow.execution.adventure_desktop import BackgroundDesktop

        desktop = object.__new__(BackgroundDesktop)
        desktop.name = "MacroFlowWorkspace-test"
        desktop._lock = threading.RLock()
        desktop._launched_roots = {}

        mixed_proc = Mock(pid=500)
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1, 2)))
        borrowed = Mock()
        with (
            patch("win32service.GetThreadDesktop", side_effect=[
                pywintypes.error(5, "GetThreadDesktop", "Access is denied"),
                borrowed,
            ]),
            patch("win32service.GetUserObjectInformation", return_value="MacroFlowWorkspace-test"),
        ):
            self.assertTrue(desktop.owns_process(mixed_proc))
        borrowed.Detach.assert_called_once()

        denied_proc = Mock(pid=2708)
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(37028,)))
        with patch("win32service.GetThreadDesktop", side_effect=pywintypes.error(5, "GetThreadDesktop", "Access is denied")):
            self.assertFalse(desktop.owns_process(denied_proc))
            with self.assertRaisesRegex(RuntimeError, "Win32 5"):
                BackgroundDesktop.open_for_process(denied_proc)

    def test_execution_workspace_close_targets_includes_orphaned_processes(self):
        import psutil
        from macroflow.execution import process_close

        orphan = Mock(pid=2708)
        orphan.name.return_value = "MicroClient.exe"
        orphan.is_running.return_value = True
        orphan.children.return_value = []
        desktop = Mock(**{"owns_process.return_value": False})

        with (
            workspace_instance.execution_workspace(desktop),
            patch.object(psutil, "process_iter", return_value=[orphan]),
            patch.object(psutil, "wait_procs", return_value=([orphan], [])),
        ):
            self.assertEqual(process_close.close_targets(["MicroClient.exe"]), [orphan])
            self.assertEqual(process_close.terminate_named_processes("MicroClient.exe"), 1)
        orphan.terminate.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
