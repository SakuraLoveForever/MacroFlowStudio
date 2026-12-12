"""执行端也要武装定时插件：漏了这一步，执行端里插件永不被检查。"""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt

from macroflow.services.library import LibraryItem
from macroflow.ui.qt.runner import RunnerWindow


def make_window():
    window = RunnerWindow.__new__(RunnerWindow)
    window.context = Mock()
    return window


class RunnerIntervalPluginTests(unittest.TestCase):
    def test_starting_a_run_arms_the_interval_plugins(self):
        window = make_window()
        window._sync_interval_plugins({"kind": "started", "text": "正在执行"})
        window.context.interval_plugins.arm_all.assert_called_once_with()

    def test_finishing_a_run_disarms_them(self):
        window = make_window()
        window.context._plugin_round = False
        window._sync_interval_plugins({"kind": "finished", "ok": True})
        window.context.interval_plugins.disarm_all.assert_called_once_with()

    def test_a_plugin_round_finish_keeps_them_armed(self):
        window = make_window()
        window.context._plugin_round = True
        window._sync_interval_plugins({"kind": "finished", "ok": True})
        window.context.interval_plugins.disarm_all.assert_not_called()

    def test_an_intermediate_run_keeps_them_armed(self):
        window = make_window()
        window.context._plugin_round = False
        window._sync_interval_plugins({"kind": "finished", "ok": True, "last_run": False})
        window.context.interval_plugins.disarm_all.assert_not_called()

    def test_other_events_leave_them_alone(self):
        window = make_window()
        for kind in ("log", "status", "trace", "paused"):
            window._sync_interval_plugins({"kind": kind})
        window.context.interval_plugins.arm_all.assert_not_called()
        window.context.interval_plugins.disarm_all.assert_not_called()


class RunnerLibraryTests(unittest.TestCase):
    def test_discovered_python_script_is_selectable_alongside_json(self):
        python = LibraryItem("script", Path("scripts/run.py"), "run")
        json = LibraryItem("workflow", Path("workflows/daily.json"), "daily")
        window = SimpleNamespace(
            selected_entry=Mock(return_value=("script", str(python.path))),
            library=Mock(count=Mock(return_value=2)),
            context=SimpleNamespace(library=[python, json]),
            _refresh_preview=Mock(),
        )
        with patch("macroflow.ui.qt.runner.QListWidgetItem", side_effect=lambda _: Mock()) as item:
            RunnerWindow.refresh_library(window)
        self.assertEqual(item.call_count, 2)
        python_entry = window.library.addItem.call_args_list[0].args[0]
        python_entry.setData.assert_called_once_with(Qt.UserRole, ("script", str(python.path)))
        window.library.setCurrentItem.assert_called_once_with(python_entry)
        window._refresh_preview.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
