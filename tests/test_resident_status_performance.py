"""Resident card text stays live without discovering client directories or windows."""
import itertools
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import microclient_tools_guard
from macroflow.services import resident_services


class ResidentStatusPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.settings = {}
        self.tools = SimpleNamespace(main=Mock(return_value=None))
        self.scaling = SimpleNamespace(snapshot=Mock(return_value={"running": True}))
        self.guard = microclient_tools_guard.ToolsGuard(tools=self.tools, scaling=self.scaling)
        guard_patch = patch.object(resident_services, "_tools", self.guard)
        guard_patch.start()
        self.addCleanup(guard_patch.stop)
        settings_patch = patch.object(resident_services.storage, "load_app_settings", return_value=self.settings)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)
        locate_patch = patch.object(microclient_tools_guard, "locate_client_dir", return_value=None)
        self.locate = locate_patch.start()
        self.addCleanup(locate_patch.stop)
        directory_patch = patch.object(self.guard, "client_dir", wraps=self.guard.client_dir)
        self.client_dir = directory_patch.start()
        self.addCleanup(directory_patch.stop)

    def assert_no_discovery(self):
        self.client_dir.assert_not_called()
        self.tools.main.assert_not_called()
        self.locate.assert_not_called()
        self.scaling.snapshot.assert_not_called()

    def test_default_tools_text_never_discovers_for_installed_or_uninstalled(self):
        for installed in (False, True):
            with self.subTest(installed=installed):
                self.settings[resident_services.TOOLS_KEY] = installed
                self.guard.state.installed = installed
                expected = ("已安装 · 守护中 · 缩放屏蔽 开 · 已拦下 0 个缩放提示"
                            if installed else "未安装")
                self.assertEqual(resident_services.status_text("microclient_tools"), expected)
                self.assert_no_discovery()

    def test_default_text_matches_full_status_formatting_matrix(self):
        missing = object()
        cases = itertools.product((missing, False, True), (False, True), ("", "fixture error"),
                                  (0, 5), (0, 2), (0, 3), (missing, False, True))
        for installed, plugin_installed, error, closed, hidden, locked, dpi in cases:
            state = {"last_error": error, "closed_total": closed,
                     "hidden_total": hidden, "locked_total": locked}
            if installed is not missing:
                state["installed"] = installed
            self.settings[resident_services.TOOLS_KEY] = plugin_installed
            self.guard.values = {} if dpi is missing else {"dpi_compat": dpi}
            full_status = {**state, "plugin_installed": plugin_installed,
                           "hide_scaling": True if dpi is missing else dpi,
                           "client_dir": "C:/client", "applied": {}, "scaling": {}}
            with self.subTest(status=full_status), patch.object(self.guard.state, "snapshot", return_value=state.copy()):
                self.assertEqual(resident_services.status_text("microclient_tools"),
                                 resident_services.status_text("microclient_tools", status=full_status))

    def test_explicit_status_never_creates_or_discovers_guards(self):
        with patch.object(resident_services, "tools_guard", side_effect=AssertionError("tools guard")), \
                patch.object(resident_services, "guard", side_effect=AssertionError("cache guard")):
            self.assertEqual(resident_services.status_text("microclient_tools", status={}), "未安装")
            self.assertEqual(resident_services.status_text("microclient_tools", status={
                "plugin_installed": True, "hide_scaling": False, "closed_total": 5,
                "hidden_total": 2, "locked_total": 3}),
                "已安装 · 守护中 · 缩放屏蔽 关 · 已拦下 5 个缩放提示 · 隐藏窗口 2 次 · 纠正尺寸 3 次")
            self.assertEqual(resident_services.status_text("microclient_cache", status={
                "installed": True, "last_error": "fixture error"}), "已安装 · 上次出错：fixture error")
            self.assertEqual(resident_services.status_text("unknown"), "")
        self.assert_no_discovery()

    def test_full_status_and_registry_callback_keep_discovery_and_detail(self):
        self.guard.applied = {"client_dir": "C:/client", "actions": ["fixture"]}
        self.settings[resident_services.TOOLS_KEY] = True
        self.guard.values["dpi_compat"] = False
        self.locate.return_value = Path("C:/client")
        for callback in (resident_services.tools_status,
                         resident_services.service("microclient_tools")["status"]):
            with self.subTest(callback=callback):
                status = callback()
                self.assertEqual(status, {**self.guard.state.snapshot(), "plugin_installed": True,
                    "client_dir": str(Path("C:/client")), "applied": self.guard.applied,
                    "scaling": {"running": True}, "hide_scaling": False})
                self.assertIsNot(status["applied"], self.guard.applied)
        for probe in (self.client_dir, self.tools.main, self.locate, self.scaling.snapshot):
            self.assertEqual(probe.call_count, 2)

    def test_cache_text_still_uses_full_status_and_profile(self):
        folder = Mock(return_value=Path("C:/profile"))
        cache = SimpleNamespace(state=SimpleNamespace(snapshot=lambda: {
            "installed": True, "cleaned_runs": 2, "removed_total": 8}), folder=folder)
        with patch.object(resident_services, "guard", return_value=cache):
            self.assertEqual(resident_services.status_text("microclient_cache"),
                             "已安装 · 已清理 2 次（8 项）")
        folder.assert_called_once_with()
        self.assert_no_discovery()

    def test_exact_resident_slot_observes_each_state_update_without_discovery(self):
        # Invoke the production slot on plain controls: no QApplication or visible widget.
        from macroflow.ui.qt.pages.plugins import PluginsPage

        details, buttons = [], []
        button = SimpleNamespace(setText=buttons.append)
        entry = SimpleNamespace(detail=SimpleNamespace(setText=details.append),
                                action_box=SimpleNamespace(findChild=lambda *_args: button))
        plugin = SimpleNamespace(resident_service="microclient_tools")
        page = SimpleNamespace(_resident_rows={"fixture": (entry, plugin)})
        PluginsPage._refresh_resident_services(page)
        self.assertEqual((details[-1], buttons[-1]), ("未安装", "安装"))
        self.settings[resident_services.TOOLS_KEY] = True
        self.guard.state.installed = True
        self.guard.state.closed_total = 5
        self.guard.state.hidden_total = 2
        self.guard.state.locked_total = 3
        self.guard.values["dpi_compat"] = False
        PluginsPage._refresh_resident_services(page)
        self.assertEqual(details[-1],
                         "已安装 · 守护中 · 缩放屏蔽 关 · 已拦下 5 个缩放提示 · 隐藏窗口 2 次 · 纠正尺寸 3 次")
        self.assertEqual(buttons[-1], "解除安装")
        self.guard.state.last_error = "fresh error"
        PluginsPage._refresh_resident_services(page)
        self.assertEqual(details[-1], "已安装 · 守护中 · 上次出错：fresh error")
        self.guard.state.last_error = ""
        self.guard.state.closed_total = 8
        self.guard.state.hidden_total = self.guard.state.locked_total = 0
        self.guard.values["dpi_compat"] = True
        PluginsPage._refresh_resident_services(page)
        self.assertEqual(details[-1], "已安装 · 守护中 · 缩放屏蔽 开 · 已拦下 8 个缩放提示")
        self.guard.state.installed = False
        PluginsPage._refresh_resident_services(page)
        self.assertEqual((details[-1], buttons[-1]), ("未安装", "解除安装"))
        self.assert_no_discovery()


if __name__ == "__main__":
    unittest.main()
