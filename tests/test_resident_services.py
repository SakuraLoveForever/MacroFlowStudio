"""常驻插件服务：安装/解除持久化、启动恢复、状态文案，用假守护替换真线程。"""
import unittest
from unittest.mock import patch

from macroflow.services import resident_services


class FakeGuard:
    def __init__(self):
        self.start_calls = 0
        self.stop_calls = 0
        self.state = type("State", (), {"snapshot": lambda _self: dict(self.payload)})()

    payload = {"installed": False, "running": False, "cleaned_runs": 0,
               "removed_total": 0, "last_removed": [], "last_clean": 0.0, "last_error": ""}

    def start(self):
        self.start_calls += 1
        return self.start_calls == 1

    def stop(self):
        self.stop_calls += 1

    def folder(self):
        return "C:/fake/profile"

    def clean_once(self):
        return ["index"]


class SettingsTests(unittest.TestCase):
    def test_installed_flag_reads_from_settings(self):
        self.assertFalse(resident_services.cache_guard_installed({}))
        self.assertTrue(resident_services.cache_guard_installed({resident_services.CACHE_GUARD_KEY: True}))


class ServiceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.guard = FakeGuard()
        resident_services.reset_guard(self.guard)
        self.addCleanup(resident_services.reset_guard, None)
        self.saved = {}

    def save(self, settings):
        self.saved.clear()
        self.saved.update(settings)

    def test_install_persists_flag_and_starts_guard(self):
        result = resident_services.install_cache_guard({}, save=self.save)
        self.assertTrue(result["installed"])
        self.assertEqual(self.saved, {resident_services.CACHE_GUARD_KEY: True})
        self.assertEqual(self.guard.start_calls, 1)

    def test_uninstall_clears_flag_and_stops_guard(self):
        result = resident_services.uninstall_cache_guard({resident_services.CACHE_GUARD_KEY: True},
                                                         save=self.save)
        self.assertFalse(result["installed"])
        self.assertEqual(self.saved, {resident_services.CACHE_GUARD_KEY: False})
        self.assertEqual(self.guard.stop_calls, 1)

    def test_ensure_started_only_when_installed(self):
        self.assertFalse(resident_services.ensure_cache_guard_started({}))
        self.assertEqual(self.guard.start_calls, 0)
        self.assertTrue(resident_services.ensure_cache_guard_started({resident_services.CACHE_GUARD_KEY: True}))
        self.assertEqual(self.guard.start_calls, 1)

    def test_registry_exposes_the_cache_service(self):
        entry = resident_services.service("microclient_cache")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["title"], "微端缓存清理")
        self.assertIsNone(resident_services.service("nope"))

    def test_status_text_tracks_state(self):
        self.guard.payload = {**self.guard.payload, "installed": False}
        self.assertEqual(resident_services.status_text("microclient_cache"), "未安装")
        self.guard.payload = {**self.guard.payload, "installed": True}
        self.assertEqual(resident_services.status_text("microclient_cache"), "已安装 · 等待微端退出")
        self.guard.payload = {**self.guard.payload, "installed": True, "cleaned_runs": 2, "removed_total": 8}
        self.assertEqual(resident_services.status_text("microclient_cache"), "已安装 · 已清理 2 次（8 项）")
        self.guard.payload = {**self.guard.payload, "installed": True, "last_error": "拒绝访问"}
        self.assertIn("拒绝访问", resident_services.status_text("microclient_cache"))
        self.assertEqual(resident_services.status_text(""), "")


class ManifestTests(unittest.TestCase):
    def test_manifest_resident_block_is_parsed(self):
        import json
        import tempfile
        from pathlib import Path
        from macroflow.core.external_plugins import _package_plugin

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "resident_plugin"
            root.mkdir()
            (root / "main.py").write_text("def main(ctx):\n    pass\n", encoding="utf-8")
            (root / "plugin.json").write_text(json.dumps({
                "name": "常驻示例", "type": "script", "entry": "main.py",
                "resident": {"service": "microclient_cache"},
            }), encoding="utf-8")
            plugin = _package_plugin(root)
        self.assertEqual(plugin.resident_service, "microclient_cache")
        self.assertEqual(plugin.name, "常驻示例")

    def test_missing_or_broken_resident_block_is_ignored(self):
        import json
        import tempfile
        from pathlib import Path
        from macroflow.core.external_plugins import _package_plugin

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "plain_plugin"
            root.mkdir()
            (root / "main.py").write_text("def main(ctx):\n    pass\n", encoding="utf-8")
            (root / "plugin.json").write_text(json.dumps({
                "name": "普通示例", "type": "script", "entry": "main.py",
                "resident": {"service": "  "},
            }), encoding="utf-8")
            plugin = _package_plugin(root)
        self.assertEqual(plugin.resident_service, "")


class FakeToolsGuard:
    def __init__(self):
        self.started = 0
        self.stopped = 0
        self.configured = None
        self.applied_result = {"client_dir": "C:/client", "installed_proxy": True, "guard_ini": True}
        self.undone_result = {"removed_proxy": True, "restored": True}
        self.state = type("S", (), {"snapshot": lambda _s: {
            "installed": False, "running": False, "ticks": 0, "hidden_total": 0,
            "locked_total": 0, "keepalive_total": 0, "closed_total": 0,
            "last_error": "", "last_tick": 0.0}})()
        self.applied = {}
        self.scaling = type("Sc", (), {"snapshot": lambda _s: {"running": False}})()
        self.values = {}

    def start(self):
        self.started += 1
        return self.started == 1

    def stop(self):
        self.stopped += 1

    def configure(self, values):
        self.configured = dict(values or {})
        self.values = self.configured
        return self.configured

    def apply_install(self):
        self.applied = dict(self.applied_result)
        return self.applied

    def undo_install(self):
        return dict(self.undone_result)

    def client_dir(self):
        return "C:/client"


class ToolsServiceTests(unittest.TestCase):
    def setUp(self):
        self.tools = FakeToolsGuard()
        resident_services.reset_tools_guard(self.tools)
        self.addCleanup(resident_services.reset_tools_guard, None)
        self.saved = {}

    def save(self, settings):
        self.saved.clear()
        self.saved.update(settings)

    def test_install_persists_starts_and_applies(self):
        from unittest import mock

        with mock.patch.object(resident_services, "_force_close_client", return_value=0) as closer:
            result = resident_services.install_tools_plugin(None, {}, save=self.save)
        self.assertEqual(closer.call_count, 1)
        self.assertTrue(result["installed"])
        self.assertEqual(self.saved, {resident_services.TOOLS_KEY: True})
        self.assertEqual(self.tools.started, 1)
        self.assertTrue(result["applied"]["installed_proxy"])

    def test_uninstall_stops_and_restores(self):
        from unittest import mock

        with mock.patch.object(resident_services, "_force_close_client", return_value=2):
            result = resident_services.uninstall_tools_plugin(None, {resident_services.TOOLS_KEY: True},
                                                              save=self.save)
        self.assertEqual(result["closed"], 2)
        self.assertFalse(result["installed"])
        self.assertEqual(self.tools.stopped, 1)
        self.assertTrue(result["undone"]["restored"])
        self.assertEqual(self.saved, {resident_services.TOOLS_KEY: False})

    def test_ensure_only_when_installed(self):
        self.assertFalse(resident_services.ensure_tools_started(None, {}))
        self.assertEqual(self.tools.started, 0)
        self.assertTrue(resident_services.ensure_tools_started(None, {resident_services.TOOLS_KEY: True}))
        self.assertEqual(self.tools.started, 1)

    def test_status_merges_guard_state_and_plugin_flag(self):
        status = resident_services.tools_status({})
        self.assertIn("closed_total", status)
        self.assertIn("applied", status)
        self.assertFalse(status["plugin_installed"])

    def test_status_text_reports_scaling_and_window_counts(self):
        class State:
            def snapshot(self):
                return {"installed": True, "running": True, "ticks": 3, "hidden_total": 2,
                        "locked_total": 1, "keepalive_total": 4, "closed_total": 5,
                        "last_error": "", "last_tick": 0.0}

        self.tools.state = State()
        text = resident_services.status_text("microclient_tools", status={
            "installed": True, "closed_total": 5, "hidden_total": 2, "locked_total": 1})
        self.assertIn("已拦下 5 个缩放提示", text)
        self.assertIn("隐藏窗口 2 次", text)
        self.assertIn("纠正尺寸 1 次", text)


class EnsureAllTests(unittest.TestCase):
    def test_ensure_all_passes_the_plugin_to_matching_services(self):
        tools = FakeToolsGuard()
        resident_services.reset_tools_guard(tools)
        self.addCleanup(resident_services.reset_tools_guard, None)
        from types import SimpleNamespace

        plugin = SimpleNamespace(resident_service="microclient_tools", path="C:/plugin", settings=None)
        unknown = SimpleNamespace(resident_service="nope", path="C:/other", settings=None)
        resident_services.ensure_all_started([plugin, unknown], {})
        self.assertEqual(tools.started, 0)  # 未安装时不应启动


class DiagnoseReportTests(unittest.TestCase):
    def setUp(self):
        self.tools = FakeToolsGuard()
        resident_services.reset_tools_guard(self.tools)
        self.addCleanup(resident_services.reset_tools_guard, None)

    def test_report_has_every_section_without_a_running_client(self):
        lines = resident_services.diagnose_tools()
        text = "\n".join(lines)
        self.assertEqual(lines[0], "微端窗口助手诊断")
        for section in ("目录：", "代理：", "guard.ini：", "进程：", "窗口：", "开关：", "守护："):
            self.assertIn(section, text)

    def test_report_reads_guard_ini_from_the_client_dir(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "MicroClient64.exe").write_bytes(b"MZ")
            (root / "guard.ini").write_text("[guard]\nhide_chat=1\nhide_scaling=0\n", encoding="utf-8")
            self.tools.client_dir = lambda: str(root)
            text = "\n".join(resident_services.diagnose_tools())
        self.assertIn("MicroClient.exe 在", text)
        self.assertIn("hide_chat=1", text)
        self.assertIn("hide_scaling=0", text)

    def test_structured_report_has_categories_and_colored_toggle_states(self):
        report = resident_services.diagnose_tools_report()
        self.assertEqual(report["title"], "微端窗口助手诊断")
        self.assertIn(report["summary"]["tone"], {"on", "off", "info", "warn", "danger"})
        titles = [section["title"] for section in report["sections"]]
        self.assertEqual(titles, ["安装与代理", "功能开关", "进程与窗口", "守护状态"])
        toggles = next(section for section in report["sections"] if section["title"] == "功能开关")["items"]
        self.assertEqual(len(toggles), 6)
        for item in toggles:
            self.assertIn(item["value"], ("开", "关"))
            self.assertEqual(item["tone"], "on" if item["value"] == "开" else "off")
            self.assertTrue(item["detail"])
        for section in report["sections"]:
            for item in section["items"]:
                self.assertIn(item["tone"], {"on", "off", "info", "warn", "danger"})
                self.assertTrue(item["label"] and item["value"])
        self.assertEqual(report["lines"][0], "微端窗口助手诊断")


class ForceCloseBeforeProxyTests(unittest.TestCase):
    """装/卸代理前必须先结束微端，否则 version.dll 被占用，写盘/删除都会失败。"""

    def setUp(self):
        self.tools = FakeToolsGuard()
        resident_services.reset_tools_guard(self.tools)
        self.addCleanup(resident_services.reset_tools_guard, None)

    def test_install_forces_the_client_closed_before_writing(self):
        from unittest import mock

        order = []
        original = self.tools.apply_install

        def apply_install():
            order.append("apply")
            return original()

        self.tools.apply_install = apply_install
        with mock.patch.object(resident_services, "_force_close_client",
                               side_effect=lambda values=None: order.append("close") or 3):
            result = resident_services.install_tools_plugin(None, {}, save=lambda _s: None)
        self.assertEqual(order, ["close", "apply"])
        self.assertEqual(result["closed"], 3)

    def test_uninstall_forces_the_client_closed_before_removing(self):
        from unittest import mock

        order = []
        original = self.tools.undo_install

        def undo_install():
            order.append("undo")
            return original()

        self.tools.undo_install = undo_install
        with mock.patch.object(resident_services, "_force_close_client",
                               side_effect=lambda values=None: order.append("close") or 1):
            resident_services.uninstall_tools_plugin(None, {resident_services.TOOLS_KEY: True},
                                                     save=lambda _s: None)
        self.assertEqual(order, ["close", "undo"])


class CloseClientTests(unittest.TestCase):
    def test_service_exposes_close_client(self):
        entry = resident_services.service("microclient_tools")
        self.assertIn("close_client", entry)

    def test_close_client_counts_each_name_and_ignores_errors(self):
        from unittest import mock

        calls = []

        def fake(name):
            calls.append(name)
            if name == "WDlauncher.exe":
                raise RuntimeError("没有权限")
            return 1

        with mock.patch("macroflow.execution.process_close.terminate_named_processes", side_effect=fake):
            closed = resident_services.close_client()
        # 微端自己 + AIR 子进程都要结束，WDlauncher 那一条抛错被吞掉。
        self.assertEqual(calls, list(resident_services.CLOSE_PROCESS_NAMES))
        self.assertEqual(closed, len(resident_services.CLOSE_PROCESS_NAMES) - 1)


class InstallWiringTests(unittest.TestCase):
    def test_install_resolves_the_proxy_path_through_the_module(self):
        """回归：曾经把模块当函数调用（tools_guard.resolve_proxy_dll），安装按钮静默失败。"""
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        from macroflow.core import plugin_config
        from macroflow.execution import microclient_tools_guard as tools_module

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plugin_dir = root / "plugin"
            plugin_dir.mkdir()
            (plugin_dir / "version.dll").write_bytes(b"proxy")
            fields = plugin_config.normalize_schema({"fields": [
                {"key": "scaling_guard", "type": "bool", "default": True},
                {"key": "client_dir", "type": "text", "default": str(root / "client")},
            ]})
            (root / "client").mkdir()
            plugin = SimpleNamespace(path=str(plugin_dir), settings={"fields": fields},
                                     resident_service="microclient_tools", name="微端窗口助手")

            class FakeGuard:
                def __init__(self):
                    self.values = {}
                    self.applied = {}
                    self.state = type("S", (), {"snapshot": lambda _s: {
                        "installed": False, "running": False, "ticks": 0, "hidden_total": 0,
                        "locked_total": 0, "keepalive_total": 0, "closed_total": 0,
                        "last_error": "", "last_tick": 0.0, "repaired_total": 0}})()

                def configure(self, values):
                    self.values = dict(values)

                scaling = type("Sc", (), {"snapshot": lambda _s: {}})()

                def apply_install(self):
                    self.applied = {"client_dir": self.values.get("client_dir", ""),
                                    "actions": ["代理 " + Path(self.values.get("proxy_dll", "")).name]}
                    return self.applied

                def start(self):
                    return True

                def client_dir(self):
                    return Path(self.values.get("client_dir") or "")

                def stop(self):
                    return True

                def undo_install(self):
                    return {"actions": []}

            fake = FakeGuard()
            resident_services.reset_tools_guard(fake)
            self.addCleanup(resident_services.reset_tools_guard, None)
            with patch.object(resident_services, "_force_close_client", return_value=0):
                result = resident_services.install_tools_plugin(plugin, {}, save=lambda _s: None)
        self.assertTrue(result["installed"])
        self.assertTrue(fake.values["proxy_dll"].endswith("version.dll"), fake.values)
        self.assertEqual(tools_module.resolve_proxy_dll({"proxy_dll": "C:/a/b.dll"}, None).as_posix(),
                         "C:/a/b.dll")


class UninstallHonestyTests(unittest.TestCase):
    def test_uninstall_reports_a_locked_proxy_and_keeps_the_flag(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        from macroflow.execution import microclient_tools_guard as tg

        class LockedGuard:
            values = {}
            applied = {}

            def stop(self):
                return True

            def undo_install(self):
                return {"removed_proxy": False, "restored": False, "proxy_present": True,
                        "reason": "version.dll 仍被占用", "actions": []}

            def client_dir(self):
                return None

            def state(self):
                return SimpleNamespace(snapshot=lambda: {})

        resident_services.reset_tools_guard(LockedGuard())
        self.addCleanup(resident_services.reset_tools_guard, None)
        saved = {}
        with self.assertRaises(RuntimeError) as caught, \
                patch.object(resident_services, "_force_close_client", return_value=0):
            resident_services.uninstall_tools_plugin(None, {resident_services.TOOLS_KEY: True},
                                                     save=lambda s: saved.update(s))
        self.assertIn("占用", str(caught.exception))
        self.assertEqual(saved, {})          # 没删干净就不清标记

    def test_undo_removes_launcher_dpi_and_guard_ini(self):
        import tempfile
        from unittest import mock
        from pathlib import Path
        from macroflow.execution import microclient_tools_guard as tools_guard
        from tests.test_scaling_and_tools_guard import FakePatcher, FakeScaling, FakeTools

        calls = []
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "client"
            root.mkdir()
            (root / "MicroClient.exe").write_bytes(b"MZ")
            (root / "guard.ini").write_text("[guard]\n", encoding="utf-8")
            launcher = root.parent / "WDlauncher.exe"
            launcher.write_bytes(b"MZ")
            restored = {}
            guard = tools_guard.ToolsGuard({"client_dir": str(root), "dpi_compat": True},
                                           tools=FakeTools([]), scaling=FakeScaling(),
                                           patcher=FakePatcher(),
                                           dpi_remove=lambda exe: {"changed": False},
                                           dpi_restore=lambda exe, value: restored.update(
                                               {Path(exe).name: value}) or {"ok": True})
            guard.applied = {"dpi_compat": {"entries": [
                {"exe": str(launcher), "before": "~ PERPROCESSSYSTEMDPIFORCEOFF"},
                {"exe": str(root / "MicroClient.exe"), "before": ""}]}}
            with mock.patch.object(tools_guard, "client_executables_from_processes", return_value=[]):
                undone = guard.undo_install()
            self.assertFalse((root / "guard.ini").exists())
            launcher.unlink()
        # 安装前就有系统标记的，解除时还原成原值；本来就是空的重置为空。
        self.assertEqual(restored.get("WDlauncher.exe"), "~ PERPROCESSSYSTEMDPIFORCEOFF")
        self.assertEqual(restored.get("MicroClient.exe"), "")
        self.assertGreaterEqual(undone["dpi_removed"], 1)


if __name__ == "__main__":
    unittest.main()
