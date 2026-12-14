"""常驻缩放提示守卫与工具守护：假窗口、假关闭动作，不开真窗口。"""
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st

from macroflow.execution import microclient_tools_guard as tools_guard
from macroflow.execution import scaling_warning_guard as scaling
from macroflow.execution.microclient_window_tools import WindowSnapshot
from tests.test_dpi_compat import FakeRegistry


HOST_FIXTURES = {}


def setUpModule():
    # Keep the real guard/DPI algorithms, supplying only fake host data and storage.
    fixtures = (
        ("process_iter", patch("psutil.process_iter", return_value=[])),
        ("client_dir_candidates", patch.object(tools_guard, "client_dir_candidates", return_value=[])),
        ("registry", patch.object(tools_guard.dpi_compat, "RegistryAdapter", return_value=FakeRegistry())),
    )
    for name, fixture in fixtures:
        HOST_FIXTURES[name] = fixture.start()
        unittest.addModuleCleanup(fixture.stop)


def window(hwnd, title="Warning", class_name="#32770", process="MicroClient.exe", visible=True,
           rect=(0, 0, 400, 200), client=(400, 200)):
    return WindowSnapshot(hwnd=hwnd, title=title, class_name=class_name, process_name=process,
                          visible=visible, minimized=False, rect=tuple(rect), client_size=tuple(client))


class FakeTools:
    def __init__(self, windows=()):
        self._folder = tempfile.TemporaryDirectory()
        unittest.addModuleCleanup(self._folder.cleanup)
        client = Path(self._folder.name) / "client"
        client.mkdir()
        self.windows = list(windows)
        self.hidden = []
        self.lock_calls = []
        self.keepalive_calls = 0
        self.target_size = None
        self.restore_minimized = False
        self.interval_ms = 2000
        self.hidden_store = []

        class Source:
            def process_path(self, _hwnd):
                return str(client / "MicroClient.exe")

        class _SourceWithExtras(Source):
            def maximize(self, _hwnd):
                return True

            def move(self, _hwnd, _rect):
                return True

        self.source = _SourceWithExtras()

    def snapshot(self):
        return list(self.windows)

    def main(self):
        return self.windows[0] if self.windows else None

    def hide_auxiliary(self, windows=None):
        self.hidden.append(len(windows or ()))
        return []

    def lock_client_size(self, size=None):
        self.lock_calls.append(size)
        return {"changed": False}

    def keepalive_tick(self, **_kwargs):
        self.keepalive_calls += 1
        return None


class FakeScaling:
    def __init__(self, closed=()):
        self.closed = list(closed)
        self.start_count = 0
        self.stop_count = 0

    def start(self):
        self.start_count += 1
        return True

    def stop(self):
        self.stop_count += 1
        return True

    def step_once(self):
        result = list(self.closed)
        self.closed = []
        return result

    def snapshot(self):
        return {"running": True, "closed": 0, "last_closed": 0.0, "last_error": ""}


class FakePatcher:
    def __init__(self):
        self.installed = None
        self.removed = 0
        self.ini = None

    def install_proxy(self, folder, dll):
        self.installed = (str(folder), str(dll))
        return {"ok": True}

    def uninstall_proxy(self, folder):
        self.removed += 1
        return {"ok": True, "restored": True}

    def write_guard_ini(self, folder, settings):
        self.ini = (str(folder), dict(settings))
        return "guard.ini"


class CandidateTests(unittest.TestCase):
    def test_dialog_like_windows_become_candidates_regardless_of_owner(self):
        windows = [
            window(1),
            window(2, title="资讯问题", class_name="CAnnoinceDialog"),
            window(3, process="notepad.exe"),
            window(4, title="登录窗口", class_name="Chrome_WidgetWin_1"),
        ]
        picked = [item.hwnd for item in scaling.dialog_candidates(windows)]
        # 提示框可能由启动器/盒子弹出，所以候选不按进程过滤；归属留给 match_reason。
        self.assertEqual(picked, [1, 2, 3])

    def test_client_ownership_is_reported_separately(self):
        self.assertTrue(scaling.is_client_window(window(1)))
        self.assertFalse(scaling.is_client_window(window(3, process="notepad.exe")))

    def test_hidden_windows_are_ignored_by_the_lister_path(self):
        # dialog_candidates 本身不筛可见性（enum_windows 只返回可见窗口），这里锁定契约：
        # 通过假 lister 直接喂隐藏窗口时，仍由 matcher 决定是否关闭。
        guard = scaling.ScalingWarningGuard(lister=lambda: [window(9, visible=False)],
                                            matcher=lambda _w: True, closer=lambda _h: True)
        self.assertEqual(guard.step_once(), [9])


class ScalingGuardTests(unittest.TestCase):
    def test_step_closes_matching_dialogs_and_counts(self):
        closed = []
        guard = scaling.ScalingWarningGuard(lister=lambda: [window(10), window(11)],
                                            matcher=lambda w: w.hwnd == 11,
                                            closer=lambda hwnd: closed.append(hwnd) or True)
        self.assertEqual(guard.step_once(), [11])
        self.assertEqual(closed, [11])
        self.assertEqual(guard.closed, 1)

    def test_matcher_errors_do_not_stop_the_scan(self):
        def matcher(item):
            if item.hwnd == 1:
                raise OSError("gone")
            return True

        guard = scaling.ScalingWarningGuard(lister=lambda: [window(1), window(2)],
                                            matcher=matcher, closer=lambda _h: True)
        self.assertEqual(guard.step_once(), [2])

    def test_thread_runs_and_stops(self):
        calls = []
        guard = scaling.ScalingWarningGuard(lister=lambda: calls.append(1) or [],
                                            matcher=lambda _w: False, closer=lambda _h: True,
                                            poll_seconds=0.01)
        guard.start()
        deadline = time.monotonic() + 2
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        guard.stop()
        self.assertGreaterEqual(len(calls), 2)
        self.assertFalse(guard.running)


class ToolsGuardTests(unittest.TestCase):
    def build(self, values=None, tools=None, patcher=None):
        fx = tools_guard.ToolsGuard(values or {}, tools=tools or FakeTools([window(1)]),
                                    scaling=FakeScaling([5]), patcher=patcher or FakePatcher(),
                                    poll_seconds=0.01)
        return fx

    def test_step_applies_window_work_and_closes_dialogs(self):
        tools = FakeTools([window(1)])
        guard = self.build({"hide_auxiliary": True, "lock_size": True, "target_size": [1280, 720],
                            "keepalive": True}, tools=tools)
        result = guard.step_once()
        self.assertEqual(result["hidden"], 0)
        self.assertTrue(result["locked"] is False)
        self.assertEqual(tools.lock_calls, [(1280, 720)])
        self.assertEqual(tools.keepalive_calls, 1)
        self.assertEqual(result["closed"], 1)
        self.assertEqual(guard.state.ticks, 1)

    def test_disabled_switches_do_nothing(self):
        tools = FakeTools([window(1)])
        guard = self.build({"hide_auxiliary": False, "lock_size": False, "keepalive": False}, tools=tools)
        guard.step_once()
        self.assertEqual(tools.hidden, [])
        self.assertEqual(tools.lock_calls, [])
        self.assertEqual(tools.keepalive_calls, 0)

    def test_install_applies_proxy_and_guard_ini(self):
        patcher = FakePatcher()
        with tempfile.TemporaryDirectory() as folder:
            guard = self.build({"proxy_install": True, "guard_ini": True,
                                "client_dir": folder, "proxy_dll": "C:/build/version.dll",
                                "guard_skip_timer_ms": 6000, "guard_block_exit": True}, patcher=patcher)
            applied = guard.apply_install()
        self.assertTrue(applied["installed_proxy"])
        self.assertEqual(patcher.installed, (str(Path(folder)), "C:\\build\\version.dll"))
        self.assertEqual(patcher.ini[1]["skip_timer_ms"], 6000)
        self.assertEqual(patcher.ini[1]["hide_scaling"], 1)
        self.assertEqual(patcher.ini[1]["dpi"], 96)
        self.assertTrue(applied["guard_ini"])

    def test_install_without_client_dir_skips_patching(self):
        from unittest import mock

        patcher = FakePatcher()
        guard = self.build({}, tools=FakeTools([]), patcher=patcher)
        with mock.patch.object(tools_guard, "locate_client_dir", return_value=None):
            applied = guard.apply_install()
        self.assertFalse(applied["installed_proxy"])
        self.assertIn("微端目录未知", applied["note"])

    def test_uninstall_restores_the_original_dll(self):
        patcher = FakePatcher()
        with tempfile.TemporaryDirectory() as folder:
            guard = self.build({"client_dir": folder}, patcher=patcher)
            undone = guard.undo_install()
        self.assertTrue(undone["restored"])
        self.assertEqual(patcher.removed, 1)

    def test_start_starts_scaling_and_stop_ends_both(self):
        guard = self.build({})
        self.assertTrue(guard.start())
        self.assertFalse(guard.start())
        self.assertEqual(guard.scaling.start_count, 1)
        guard.stop()
        self.assertEqual(guard.scaling.stop_count, 1)
        self.assertFalse(guard.running)
        self.assertFalse(guard.state.installed)


class ScalingSwitchTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock

        patcher = mock.patch.object(tools_guard, "client_executables_from_processes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, values=None, tools=None, patcher=None, dpi_apply=None, dpi_remove=None):
        return tools_guard.ToolsGuard(values or {}, tools=tools or FakeTools([window(1)]),
                                      scaling=FakeScaling([5]), patcher=patcher or FakePatcher(),
                                      poll_seconds=0.01, dpi_apply=dpi_apply, dpi_remove=dpi_remove)

    def test_scaling_off_skips_the_dialog_scan(self):
        guard = self.build({"scaling_guard": False})
        result = guard.step_once()
        self.assertEqual(result["closed"], 0)

    def test_dpi_compat_is_applied_per_client_executable(self):
        import tempfile
        from pathlib import Path

        calls = []
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "MicroClient.exe").write_bytes(b"MZ")
            (Path(folder) / "WDlauncher.exe").write_bytes(b"MZ")
            guard = self.build({"client_dir": folder, "guard_ini": False},
                               dpi_apply=lambda exe: calls.append(str(exe)) or {"ok": True, "changed": True})
            applied = guard.apply_install()
        self.assertTrue(applied["dpi_compat"]["entries"])
        self.assertEqual([Path(call).name for call in calls], ["MicroClient.exe", "WDlauncher.exe"])

    def test_dpi_compat_without_client_executables_reports_a_reason(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            guard = self.build({"client_dir": folder, "guard_ini": False},
                               dpi_apply=lambda exe: {"ok": True, "changed": True})
            applied = guard.apply_install()
        self.assertFalse(applied["dpi_compat"].get("entries"))
        self.assertIn("没有客户端可执行文件", applied["dpi_compat"]["reason"])

    def test_uninstall_removes_the_dpi_layer(self):
        import tempfile
        from pathlib import Path

        removed = []
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "MicroClient.exe").write_bytes(b"MZ")
            guard = self.build({"client_dir": folder},
                               dpi_remove=lambda exe: removed.append(str(exe))
                               or {"changed": Path(exe).name == "MicroClient.exe"})
            undone = guard.undo_install()
        self.assertEqual(undone["dpi_removed"], 1)   # 只有实际存在的那条被改
        self.assertEqual(len(removed), 1)            # 只对目录里真实存在的 exe 清一次


class MatchTests(unittest.TestCase):
    @settings(max_examples=100, deadline=None, derandomize=True)
    @example(percent=150, suffix='UNRELATED EXIT CONFIRMATION')
    @given(percent=st.integers(100, 500),
           suffix=st.text(min_size=1, max_size=24).filter(lambda value: bool(''.join(value.split()))))
    def test_954ad304_complete_warning_with_nonempty_unrelated_suffix_never_matches(self, percent, suffix):
        body = (f'经检测您的操作系统显示比例被放大到{percent}%,请修改操作系统显示比例为100%或者125%后,'
                '注销或重启电脑,如仍有问题请联系4399咨询解决.')
        texts = [('Static', body + suffix)]
        # Independent oracle: a completed sentence followed by non-whitespace text is not exact.
        self.assertTrue(scaling.text_matches([('Static', body)]))
        self.assertFalse(scaling.text_matches(texts))
        self.assertEqual(scaling.match_reason(window(70), reader=lambda hwnd: texts), '')

    @settings(max_examples=120, deadline=None, derandomize=True)
    @example(percent=150, comma=',', mark='%', full_stop='.', please=True, whitespace='',
             shape='empty', split=1, title='Warning', process='MicroClient.exe')
    @example(percent=150, comma=',', mark='%', full_stop='.', please=True, whitespace='',
             shape='keyword', split=1, title='Warning', process='MicroClient.exe')
    @given(percent=st.integers(0, 9999), comma=st.sampled_from([',', '，']),
           mark=st.sampled_from(['%', '％']), full_stop=st.sampled_from(['.', '。']),
           please=st.booleans(), whitespace=st.sampled_from(['', ' ', '\t', '\n']),
           shape=st.sampled_from(['complete', 'keyword', 'empty', 'near_miss', 'split', 'reader_error']),
           split=st.integers(1, 1000), title=st.sampled_from(['Warning', 'login', '提示']),
           process=st.sampled_from(['MicroClient.exe', 'notepad.exe']))
    def test_954ad304_only_a_complete_single_control_body_matches(
            self, percent, comma, mark, full_stop, please, whitespace, shape, split, title, process):
        body = (f'经检测您的操作系统显示比例被放大到{percent}{mark}{comma}'
                f'请修改操作系统显示比例为100{mark}或者125{mark}后{comma}'
                f'注销或重启电脑{comma}如仍有问题{"请" if please else ""}联系4399咨询解决{full_stop}')
        if shape == 'complete':
            texts = [('Button', 'OK'), ('Static', whitespace.join(body))]
        elif shape == 'keyword':
            texts = [('Static', '请联系4399客服')]
        elif shape == 'near_miss':
            texts = [('Static', 'login:' + body)]
        elif shape == 'split':
            cut = 1 + split % (len(body) - 1)
            texts = [('Static', body[:cut]), ('Static', body[cut:])]
        else:
            texts = []
        def read(hwnd):
            self.assertEqual(hwnd, 70)
            if shape == 'reader_error':
                raise OSError('gone')
            return texts
        self.assertIs(scaling.text_matches(texts), shape == 'complete')
        self.assertEqual(scaling.match_reason(window(70, title=title, process=process), reader=read),
                         'text' if shape == 'complete' else '')

    def test_only_the_exact_scaling_warning_matches(self):
        self.assertTrue(scaling.text_matches([("Static", "经检测您的操作系统显示比例被放大到150%，"
                                                          "请修改操作系统显示比例为100%或者125%后，注销或重启电脑，"
                                                          "如仍有问题请联系4399咨询解决。")]))
        self.assertFalse(scaling.text_matches([("Static", "显示比例被放大到175%")]))
        self.assertFalse(scaling.text_matches([("Static", "是否退出游戏？")]))
        self.assertFalse(scaling.text_matches([]))

    def test_match_reason_requires_the_scaling_warning_body(self):
        window_text = window(21, title="Warning")
        body = ("经检测您的操作系统显示比例被放大到150%，"
                "请修改操作系统显示比例为100%或者125%后，注销或重启电脑，"
                "如仍有问题请联系4399咨询解决。")
        self.assertEqual(scaling.match_reason(window_text, reader=lambda _h: [("Static", body)]),
                         "text")
        self.assertEqual(scaling.match_reason(window_text, reader=lambda _h: []), "")
        other = window(22, title="资讯", class_name="CAnnoinceDialog")
        self.assertEqual(scaling.match_reason(other, reader=lambda _h: []), "")

    def test_client_window_accepts_path_hints(self):
        self.assertTrue(scaling.is_client_window(
            type("W", (), {"process_path": r"D:\4399\WDGame\MicroClient64\MicroClient.exe"})()))
        self.assertTrue(scaling.is_client_window(
            type("W", (), {"process_name": "MicroClient.exe"})()))
        self.assertFalse(scaling.is_client_window(
            type("W", (), {"process_path": r"C:\Windows\notepad.exe"})()))


class EscalateTests(unittest.TestCase):
    def test_close_succeeds_first_try(self):
        methods = scaling.escalate_close(1, post=lambda *a: True, wait_gone=lambda *_a: True,
                                         find_confirm_button=lambda _h: 0)
        self.assertEqual(methods, "close")

    def test_falls_back_to_clicking_confirm(self):
        state = {"gone": False, "posts": []}

        def post(hwnd, message, wparam, lparam):
            state["posts"].append((hwnd, message))
            if message == scaling.BM_CLICK:
                state["gone"] = True
            return True

        method = scaling.escalate_close(
            7, post=post, wait_gone=lambda *_a: state["gone"],
            find_confirm_button=lambda _h: 99)
        self.assertEqual(method, "click")
        self.assertIn((99, scaling.BM_CLICK), state["posts"])

    def test_last_resort_is_command_idcancel(self):
        posts = []
        method = scaling.escalate_close(
            7, post=lambda h, m, w, l: posts.append((h, m, w)) or True,
            wait_gone=lambda *_a: False, find_confirm_button=lambda _h: 0)
        self.assertEqual(method, "command-cancel")
        self.assertEqual([entry[1] for entry in posts],
                         [scaling.WM_CLOSE, scaling.WM_COMMAND, scaling.WM_COMMAND])
        self.assertEqual([entry[2] for entry in posts][1:], [scaling.IDOK, scaling.IDCANCEL])


class ForeignProcessTests(unittest.TestCase):
    def test_scaling_text_from_unknown_process_is_still_matched(self):
        foreign = window(41, process="WDGameBox.exe")
        body = ("经检测您的操作系统显示比例被放大到150%，"
                "请修改操作系统显示比例为100%或者125%后，注销或重启电脑，"
                "如仍有问题请联系4399咨询解决。")
        self.assertEqual(scaling.match_reason(foreign, reader=lambda _h: [("Static", body)]),
                         "text")
        self.assertFalse(scaling.is_client_window(foreign))

    def test_unknown_process_without_text_is_left_alone(self):
        foreign = window(42, process="WDGameBox.exe")
        self.assertEqual(scaling.match_reason(foreign, reader=lambda _h: []), "")


class GuardStepTests(unittest.TestCase):
    def test_step_reports_reason_and_method(self):
        guard = scaling.ScalingWarningGuard(lister=lambda: [window(31)],
                                            matcher=lambda _w: "text",
                                            closer=lambda _h: "click")
        self.assertEqual(guard.step_once(), [31])
        self.assertEqual(guard.last_reason, "text/click")
        self.assertEqual(guard.closed, 1)

    def test_no_match_means_no_close(self):
        closed = []
        guard = scaling.ScalingWarningGuard(lister=lambda: [window(31)],
                                            matcher=lambda _w: "",
                                            closer=lambda h: closed.append(h) or "close")
        self.assertEqual(guard.step_once(), [])
        self.assertEqual(closed, [])


class DeferredDpiTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock

        patcher = mock.patch.object(tools_guard, "client_executables_from_processes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_dpi_layer_is_applied_once_when_the_client_appears_later(self):
        import tempfile
        from pathlib import Path

        calls = []
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "MicroClient.exe").write_bytes(b"MZ")
            guard = tools_guard.ToolsGuard({"dpi_compat": True, "guard_ini": False},
                                           tools=FakeTools([]), scaling=FakeScaling(),
                                           patcher=FakePatcher(), poll_seconds=0.01,
                                           dpi_apply=lambda exe: calls.append(str(exe)) or {"ok": True, "changed": True})
            guard.client_dir = lambda: Path(folder)
            guard.step_once()
            guard.step_once()
        self.assertEqual(len(calls), 1)                 # 只写一次
        self.assertTrue(guard._dpi_done)
        self.assertTrue(guard.applied.get("dpi_deferred"))


class ScalingGuardIniTests(unittest.TestCase):
    def test_dpi_compat_switch_controls_in_process_hiding(self):
        self.assertEqual(tools_guard.guard_settings({"dpi_compat": True})["hide_scaling"], 1)
        self.assertEqual(tools_guard.guard_settings({"dpi_compat": False})["hide_scaling"], 0)
        self.assertEqual(tools_guard.guard_settings({"dpi": 120})["dpi"], 120)

    def test_chat_switch_goes_into_the_proxy_config(self):
        # 聊天框由代理在游戏进程外每秒藏一次，软件不运行也要生效。
        self.assertEqual(tools_guard.guard_settings({"hide_auxiliary": True})["hide_chat"], 1)
        self.assertEqual(tools_guard.guard_settings({"hide_auxiliary": False})["hide_chat"], 0)


class InstallReportingTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock

        patcher = mock.patch.object(tools_guard, "client_executables_from_processes", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, values, patcher=None, dpi_apply=None):
        return tools_guard.ToolsGuard(values, tools=FakeTools([]), scaling=FakeScaling(),
                                      patcher=patcher or FakePatcher(), poll_seconds=0.01,
                                      dpi_apply=dpi_apply or (lambda _exe: {"ok": True, "changed": True}))

    def test_actions_explain_every_step(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "MicroClient.exe").write_bytes(b"MZ")
            guard = self.build({"client_dir": folder, "proxy_install": True,
                                "proxy_dll": str(Path(folder) / "version.dll")})
            actions = guard.apply_install()["actions"]
        text = " | ".join(actions)
        self.assertIn("代理 version.dll 已装入", text)
        self.assertIn("DPI 兼容层 1 个 exe", text)
        self.assertIn("进程内缩放屏蔽 开", text)
        self.assertIn("guard.ini 已写", text)

    def test_disabled_scaling_skips_the_proxy(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            guard = self.build({"client_dir": folder, "scaling_guard": False,
                                "block_exit": False, "auto_repair": False})
            actions = guard.apply_install()["actions"]
        self.assertTrue(any("代理未启用" in action for action in actions), actions)

    def test_unknown_directory_is_reported(self):
        guard = self.build({})
        guard.client_dir = lambda: None
        applied = guard.apply_install()
        self.assertIn("微端目录未知", " ".join(applied["actions"]))

    def test_client_architecture_reads_pe_machine_and_defaults_to_x64(self):
        import struct
        import tempfile
        from pathlib import Path

        def pe(machine):
            data = bytearray(0x100)
            data[:2] = b"MZ"
            struct.pack_into("<I", data, 0x3C, 0x80)
            data[0x80:0x84] = b"PE\0\0"
            struct.pack_into("<H", data, 0x84, machine)
            return bytes(data)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "MicroClient.exe").write_bytes(pe(0x14C))
            self.assertEqual(tools_guard.client_architecture(root), "x86")
            (root / "MicroClient.exe").write_bytes(pe(0x8664))
            self.assertEqual(tools_guard.client_architecture(root), "x64")
            (root / "MicroClient.exe").write_bytes(b"MZ broken")
            self.assertEqual(tools_guard.client_architecture(root), "x64")
        self.assertEqual(tools_guard.client_architecture(root / "missing"), "x64")

    def test_proxy_resolution_uses_the_x86_asset_for_x86_clients(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            chosen = tools_guard.resolve_proxy_dll({}, None, arch="x86")
        self.assertEqual(Path(chosen).name, "version_proxy_x86.dll")
        self.assertEqual(tools_guard.guard_settings({})["verbose"], 0)
        self.assertEqual(tools_guard.guard_settings({})["hide_module"], 1)

    def test_proxy_candidates_prefer_the_plugin_directory(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / "version.dll"
            local.write_bytes(b"x")
            self.assertEqual(tools_guard.resolve_proxy_dll({}, folder), local)
        self.assertTrue(tools_guard.resolve_proxy_dll({"proxy_dll": "C:/x/version.dll"})
                        .as_posix().endswith("C:/x/version.dll"))


class LobbyRailMatchTests(unittest.TestCase):
    """右侧按钮条：模板匹配到「聊天」那一格才投递点击，匹配不到就不点。"""

    def build(self, *, foreground=True, air_x=-126, matched=True):
        main = window(100, title="4399 生死狙击", class_name="SSJJ_MainWnd",
                      rect=(0, 0, 400, 200), client=(400, 200))
        air = window(200, title="SSJJ_FlashAir_Battle1", class_name="ApolloRuntimeContentWindow",
                     process="AirLobbyPreloader.exe", rect=(air_x, 0, 200, 200), client=(200, 200))
        tools = FakeTools([main, air])
        clicks, matches = [], []
        source = tools.source

        class Source(type(source)):
            def foreground(self, _hwnd):
                return foreground

            def post_click(self, hwnd, x, y):
                clicks.append((int(hwnd), int(x), int(y)))
                return True

        tools.source = Source()
        guard = tools_guard.ToolsGuard(values={"hide_auxiliary": True}, tools=tools,
                                       scaling=FakeScaling(closed=[]), patcher=FakePatcher())

        def fake_match(region):
            matches.append(tuple(region))
            return {"center_x": 150, "center_y": 120} if matched else None

        guard._rail_match = fake_match
        return guard, clicks, matches

    def test_matched_button_is_clicked_at_its_centre(self):
        guard, clicks, matches = self.build()
        guard.step_once()
        self.assertEqual(len(matches), 1)
        # 匹配中心是屏幕坐标，窗口在 x=-126，换算成客户区就是 150+126
        self.assertEqual(clicks, [(200, 276, 120)])

    def test_no_match_posts_nothing(self):
        guard, clicks, matches = self.build(matched=False)
        guard.step_once()
        self.assertEqual(len(matches), 1)
        self.assertEqual(clicks, [])

    def test_centred_lobby_does_not_even_match(self):
        guard, clicks, matches = self.build(air_x=100)
        guard.step_once()
        self.assertEqual(matches, [])
        self.assertEqual(clicks, [])

    def test_background_client_does_not_match(self):
        guard, clicks, matches = self.build(foreground=False)
        guard.step_once()
        self.assertEqual(matches, [])
        self.assertEqual(clicks, [])


class ChatProcessCloseTests(unittest.TestCase):
    """外置聊天框进程活着会把大厅往左挤；结束它游戏自己会把画面居中。"""

    def build(self, *, values=None, killed=1):
        calls = []

        def fake_kill():
            calls.append(1)
            return killed

        main = window(100, title="4399 生死狙击", class_name="SSJJ_MainWnd",
                      rect=(0, 0, 400, 200), client=(400, 200))
        guard = tools_guard.ToolsGuard(values=values or {"hide_auxiliary": True},
                                       tools=FakeTools([main]), scaling=FakeScaling(closed=[]),
                                       patcher=FakePatcher(), kill_chat=fake_kill)
        return guard, calls

    def test_chat_process_is_closed_when_the_switch_is_on(self):
        guard, calls = self.build()
        guard.step_once()
        self.assertEqual(len(calls), 1)
        self.assertEqual(guard.state.chat_kills, 1)

    def test_switch_off_keeps_the_chat_process(self):
        guard, calls = self.build(values={"hide_auxiliary": False})
        guard.step_once()
        self.assertEqual(calls, [])

    def test_kills_are_rate_limited(self):
        guard, calls = self.build()
        guard.step_once()
        guard.step_once()
        self.assertEqual(len(calls), 1)


class ClientDirDetectionTests(unittest.TestCase):
    """分享给别人以后，客户端装在别的盘、别的目录名也要能自己找到。"""

    def test_nested_install_inside_a_keyword_folder_is_found(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as folder:
            client = Path(folder) / "SSJJ-4399" / "MicroClient64"
            client.mkdir(parents=True)
            (client / "MicroClient.exe").write_bytes(b"MZ")
            with mock.patch.object(tools_guard, "client_dir_candidates",
                                   return_value=[Path(folder) / "SSJJ-4399"]):
                self.assertEqual(tools_guard.locate_client_dir(), client)

    def test_saved_dir_is_preferred_when_it_has_the_client_exe(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            client = Path(folder)
            (client / "MicroClient64.exe").write_bytes(b"MZ")
            guard = tools_guard.ToolsGuard(values={"client_dir": str(client)}, tools=FakeTools([]))
            self.assertEqual(guard.client_dir(), client)

    def test_drive_roots_cover_more_than_cdefg(self):
        roots = tools_guard._drive_roots()
        self.assertTrue(all(str(root).endswith(":\\") or str(root).endswith(":/") for root in roots))

class DefaultExitGatingTests(unittest.TestCase):
    def test_blocking_exit_is_off_by_default(self):
        self.assertEqual(tools_guard.guard_settings({})["block_exit"], 0)
        self.assertEqual(tools_guard.guard_settings({"guard_block_exit": True})["block_exit"], 1)
        self.assertEqual(anti_detect_default_block(), 0)


def anti_detect_default_block():
    from macroflow.execution import anti_detect
    from macroflow.execution.anti_detect import normalize_guard_settings

    return normalize_guard_settings({})["block_exit"]


class ConsolidatedFlagTests(unittest.TestCase):
    def test_hiding_and_locking_are_independent(self):
        flags = tools_guard.feature_flags({})
        self.assertTrue(flags["window_ops"])          # 隐藏聊天框默认开
        self.assertFalse(flags["lock_size"])          # 锁分辨率默认关
        self.assertFalse(tools_guard.feature_flags({"window_ops": False})["window_ops"])
        self.assertTrue(tools_guard.feature_flags({"hide_auxiliary": True})["window_ops"])
        self.assertTrue(tools_guard.feature_flags({"lock_size": True})["lock_size"])
        self.assertTrue(tools_guard.feature_flags({"lock_size": True})["window_ops"])

    def test_resolution_lock_needs_its_own_switch(self):
        tools = FakeTools([window(1)])
        guard = tools_guard.ToolsGuard({"target_size": [1920, 1080]}, tools=tools,
                                       scaling=FakeScaling(), patcher=FakePatcher(),
                                       dpi_apply=lambda _e: {"ok": True, "changed": True})
        guard.step_once()
        self.assertEqual(tools.lock_calls, [])       # 默认不锁
        guard.values["lock_size"] = True
        guard.step_once()
        self.assertEqual(tools.lock_calls, [(1920, 1080)])

    def test_scaling_switch_drives_hiding_and_ini(self):
        self.assertEqual(tools_guard.feature_flags({"scaling_guard": False})["scaling"], False)
        self.assertEqual(tools_guard.guard_settings({"scaling_guard": False})["hide_scaling"], 0)
        self.assertEqual(tools_guard.guard_settings({"scaling_guard": True})["hide_scaling"], 1)

    def test_block_exit_defaults_off_even_with_old_key(self):
        self.assertEqual(tools_guard.guard_settings({})["block_exit"], 0)
        self.assertEqual(tools_guard.guard_settings({"guard_block_exit": True})["block_exit"], 1)
        self.assertEqual(tools_guard.guard_settings({"block_exit": True})["block_exit"], 1)


class AutoRepairTests(unittest.TestCase):
    def test_repair_reinstalls_when_target_hash_differs(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "built" / "version.dll"
            source.parent.mkdir()
            source.write_bytes(b"new proxy bytes")
            client = root / "client"
            client.mkdir()
            (client / "version.dll").write_bytes(b"restored by launcher")
            patcher = FakePatcher()
            guard = tools_guard.ToolsGuard({"client_dir": str(client), "proxy_dll": str(source),
                                            "auto_repair": True},
                                           tools=FakeTools([]), scaling=FakeScaling(), patcher=patcher,
                                           dpi_apply=lambda _e: {"ok": True, "changed": True})
            guard._last_repair = 0
            guard.step_once()
        self.assertTrue(patcher.installed is not None)

    def test_repair_is_skipped_when_hash_matches(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "built" / "version.dll"
            source.parent.mkdir()
            source.write_bytes(b"same bytes")
            client = root / "client"
            client.mkdir()
            (client / "version.dll").write_bytes(b"same bytes")
            patcher = FakePatcher()
            guard = tools_guard.ToolsGuard({"client_dir": str(client), "proxy_dll": str(source),
                                            "auto_repair": True},
                                           tools=FakeTools([]), scaling=FakeScaling(), patcher=patcher,
                                           dpi_apply=lambda _e: {"ok": True, "changed": True})
            guard._last_repair = 0
            guard.step_once()
        self.assertIsNone(patcher.installed)


class WindowRestoreTests(unittest.TestCase):
    def test_lock_remembers_the_original_rect_and_uninstall_restores_it(self):
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            client = root / "MicroClient64"
            client.mkdir()
            (client / "MicroClient.exe").write_bytes(b"MZ")
            original = window(1, rect=(100, 50, 2600, 1700), client=(2560, 1600))

            class Tools(FakeTools):
                def __init__(self):
                    super().__init__([original])
                    self.moved = []

                def main(self, windows=None):
                    return original

                def lock_client_size(self, size=None):
                    return {"changed": True}

                def move_to(self, rect):
                    self.moved.append(rect)

            tools = Tools()
            tools.source.move = lambda hwnd, rect: tools.moved.append(rect) or True
            guard = tools_guard.ToolsGuard({"client_dir": str(client), "lock_size": True,
                                            "target_size": [1920, 1080],
                                            "_plugin_dir": str(root)},
                                           tools=tools, scaling=FakeScaling(), patcher=FakePatcher(),
                                           dpi_apply=lambda _e: {"ok": True, "changed": True},
                                           dpi_remove=lambda _e: {"changed": False})
            guard.step_once()
            saved = json.loads((root / "window_rect.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["rect"], [100, 50, 2600, 1700])

            undone = guard.undo_install()
        self.assertIn("窗口大小已还原", undone["actions"])
        self.assertEqual(tools.moved[-1], (100, 50, 2600, 1700))

    def test_restore_without_a_record_explains_itself(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            guard = tools_guard.ToolsGuard({"client_dir": folder, "_plugin_dir": folder},
                                           tools=FakeTools([]), scaling=FakeScaling(),
                                           patcher=FakePatcher())
            result = guard.restore_window()
        self.assertFalse(result["restored"])
        self.assertIn("微端未运行", result["reason"])


    def test_restore_without_a_record_maximizes_the_window(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            tools = FakeTools([window(1)])
            tools.source = type("S", (), {"maximize": lambda _s, hwnd: True,
                                          "process_path": staticmethod(lambda hwnd: "C:/x/MicroClient.exe")})()
            guard = tools_guard.ToolsGuard({"client_dir": folder, "_plugin_dir": folder},
                                           tools=tools, scaling=FakeScaling(), patcher=FakePatcher())
            result = guard.restore_window()
        self.assertTrue(result["restored"])
        self.assertTrue(result["fallback"])
        self.assertEqual(result["mode"], "maximize")


class HiddenWindowRestoreTests(unittest.TestCase):
    def test_hidden_chat_window_is_shown_and_system_windows_ignored(self):
        shown = []

        class Source:
            def show(self, hwnd):
                shown.append(hwnd)
                return True

            def process_path(self, _hwnd):
                return "C:/x/MicroClient.exe"

        tools = FakeTools([])
        tools.source = Source()
        tools.snapshot = lambda: [
            window(1, title="", class_name="Chrome_WidgetWin_0", visible=False, client=(929, 554)),
            window(2, title="Default IME", class_name="IME", visible=False, client=(0, 0)),
            window(3, title="TRAY", class_name="TRAY_ICON_MESSAGE_PROCESSOR_WND_CLASS",
                   visible=False, client=(0, 0)),
            window(4, title="聊天", class_name="ChatWnd", visible=True, client=(320, 600)),
            window(5, title="", class_name="Chrome_SystemMessageWindow", visible=False, client=(130, 10)),
        ]
        guard = tools_guard.ToolsGuard({}, tools=tools, scaling=FakeScaling(), patcher=FakePatcher())
        labels = guard.show_hidden_windows()
        self.assertEqual(shown, [1])
        self.assertEqual(len(labels), 1)
        self.assertEqual(guard.state.shown_total, 1)


class RepairGuardIniTests(unittest.TestCase):
    def test_repair_rewrites_a_missing_guard_ini(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            client = root / "client"
            client.mkdir()
            source = root / "built" / "version.dll"
            source.parent.mkdir()
            source.write_bytes(b"same bytes")
            (client / "version.dll").write_bytes(b"same bytes")     # 代理一致
            patcher = FakePatcher()
            guard = tools_guard.ToolsGuard({"client_dir": str(client), "proxy_dll": str(source),
                                            "auto_repair": True},
                                           tools=FakeTools([]), scaling=FakeScaling(), patcher=patcher,
                                           dpi_apply=lambda _e: {"ok": True, "changed": True})
            guard._last_repair = 0
            result = guard.step_once()
            self.assertEqual(result.get("repaired"), "已补写 guard.ini")
            self.assertIsNotNone(patcher.ini)          # 写入了 guard.ini
            self.assertIsNone(patcher.installed)       # 但没有重装 DLL


class DisplayModeInstallTests(unittest.TestCase):
    def test_install_applies_and_uninstall_restores_the_screen_mode(self):
        import tempfile
        from pathlib import Path

        calls = {}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            client = root / "client"
            client.mkdir()
            (client / "MicroClient.exe").write_bytes(b"MZ")

            def fake_apply(mode, *, exes=()):
                calls["apply"] = (mode, [Path(e).name for e in exes])
                return {"mode": mode, "screen_before": {"k": {"v": 0}}, "changed": ["k"], "dpi": []}

            def fake_restore(before):
                calls["restore"] = before
                return 3

            guard = tools_guard.ToolsGuard({"client_dir": str(client), "display_mode": "stretch",
                                            "proxy_install": False, "guard_ini": False},
                                           tools=FakeTools([]), scaling=FakeScaling(), patcher=FakePatcher(),
                                           dpi_apply=lambda _e: {"ok": True, "changed": True},
                                           screen_apply=fake_apply, screen_restore=fake_restore)
            applied = guard.apply_install()
            self.assertEqual(calls["apply"][0], "stretch")
            self.assertIn("MicroClient.exe", calls["apply"][1])
            self.assertEqual(applied["display"]["mode"], "stretch")
            undone = guard.undo_install()
        self.assertEqual(calls["restore"], {"k": {"v": 0}})
        self.assertTrue(any("画面设置已还原" in action for action in undone["actions"]))

    def test_keep_mode_leaves_the_screen_untouched(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            guard = tools_guard.ToolsGuard({"client_dir": folder, "display_mode": "keep",
                                            "proxy_install": False, "guard_ini": False},
                                           tools=FakeTools([]), scaling=FakeScaling(), patcher=FakePatcher(),
                                           dpi_apply=lambda _e: {"ok": True, "changed": True},
                                           screen_apply=lambda *a, **k: self.fail("不应调用"),
                                           screen_restore=lambda before: 0)
            applied = guard.apply_install()
        self.assertNotIn("display", applied)


class LoginDialogGuardTests(unittest.TestCase):
    def test_non_scaling_login_dialogs_remain_open(self):
        bodies = ("当前账号登录失败，请重新登录。", "服务器繁忙，请稍后重试。",
                  "是否退出游戏？", "登录遇到问题请联系4399客服。",
                  "领取125%经验奖励", "显示比例设置已保存。", "")
        for title in ("Warning", "提示", "警告"):
            for body in bodies:
                with self.subTest(title=title, body=body):
                    closed = []
                    guard = scaling.ScalingWarningGuard(
                        lister=lambda: [window(41, title=title)],
                        closer=lambda hwnd: closed.append(hwnd) or "close")
                    with patch.object(scaling, "read_window_texts", return_value=[("Static", body)]):
                        self.assertEqual(guard.step_once(), [])
                    self.assertEqual(closed, [])
                    self.assertEqual(guard.closed, 0)

    def test_unreadable_login_dialog_remains_open(self):
        closed = []
        guard = scaling.ScalingWarningGuard(lister=lambda: [window(41, title="提示")],
                                            closer=lambda hwnd: closed.append(hwnd) or "close")
        with patch.object(scaling, "read_window_texts", side_effect=OSError("gone")):
            self.assertEqual(guard.step_once(), [])
        self.assertEqual(closed, [])

    def test_exact_scaling_warning_closes_with_a_confirm_button(self):
        body = ("经检测您的操作系统显示比例被放大到175%，请修改操作系\r\n"
                "统显示比例为100%或者125%后，注销或重启电脑，"
                "如仍有问题请联系4399咨询解决。")
        closed = []
        guard = scaling.ScalingWarningGuard(lister=lambda: [window(41)],
                                            closer=lambda hwnd: closed.append(hwnd) or "close")
        with patch.object(scaling, "read_window_texts", return_value=[("Static", body), ("Button", "确定")]):
            self.assertEqual(guard.step_once(), [41])
        self.assertEqual(closed, [41])
        self.assertEqual(guard.last_reason, "text/close")


if __name__ == "__main__":
    unittest.main()
