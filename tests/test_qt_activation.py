"""Pure background contracts for the script pre-window (activation) helper."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from macroflow.core.models import MacroScript
from macroflow.input.wininput import WindowInfo
from macroflow.services.activation import (
    activation_settings,
    find_activation_window,
    prepare_activation,
    resolve_activation_hwnd,
)


SIGNATURE = {"title": "游戏客户端", "class_name": "GameClass", "process_path": "C:\\game\\client.exe"}


class ActivationSettingsTests(unittest.TestCase):
    def test_reads_enabled_signature_and_interval(self):
        enabled, signature, interval = activation_settings({
            "activation_window_enabled": True,
            "activation_window": {"title": "游戏客户端", "class_name": "GameClass",
                                  "process_path": "C:\\game\\client.exe", "window_rect": [1]},
            "activation_window_interval_ms": 1500,
        })
        self.assertTrue(enabled)
        self.assertEqual(signature, SIGNATURE)
        self.assertEqual(interval, 1500)

    def test_missing_signature_is_none_and_bad_interval_clamped(self):
        enabled, signature, interval = activation_settings({
            "activation_window_enabled": True,
            "activation_window": {"class_name": "NoTitle"},
            "activation_window_interval_ms": "oops",
        })
        self.assertTrue(enabled)
        self.assertIsNone(signature)
        self.assertEqual(interval, 0)

    def test_non_dict_settings_are_tolerated(self):
        self.assertEqual(activation_settings(None), (False, None, 0))

    def test_saved_process_name_roundtrips_without_a_window_handle(self):
        script = MacroScript(settings={
            "activation_window_enabled": True,
            "activation_window": {"process_name": "Game.EXE"},
        })
        restored = MacroScript.from_dict(script.to_dict())
        self.assertEqual(activation_settings(restored.settings), (True, {"process_name": "Game.EXE"}, 0))

    def test_invalid_process_name_cannot_fall_through_to_a_window_title(self):
        settings = {"activation_window_enabled": True, "activation_window": {
            "process_name": "C:\\game\\client.exe", "title": "Any Window",
        }}
        self.assertIsNone(activation_settings(settings)[1])


class ActivationWindowTests(unittest.TestCase):
    def test_find_prefers_exact_match(self):
        other = WindowInfo(hwnd=2, title="游戏客户端", class_name="Other")
        exact = WindowInfo(hwnd=3, title="游戏客户端", class_name="GameClass",
                           process_path="C:\\game\\client.exe")
        with patch("macroflow.services.activation.enum_windows", return_value=[other, exact]), \
                patch("macroflow.services.activation.get_foreground_window_info", return_value=None):
            self.assertIs(find_activation_window(SIGNATURE), exact)

    def test_find_returns_single_compatible_title_mismatch(self):
        compatible = WindowInfo(hwnd=5, title="游戏客户端 - 新标题", class_name="GameClass",
                                process_path="C:\\game\\client.exe")
        with patch("macroflow.services.activation.enum_windows", return_value=[compatible]), \
                patch("macroflow.services.activation.get_foreground_window_info", return_value=None):
            self.assertIs(find_activation_window(SIGNATURE), compatible)

    def test_find_returns_none_when_ambiguous(self):
        first = WindowInfo(hwnd=6, title="A", class_name="GameClass")
        second = WindowInfo(hwnd=7, title="B", class_name="GameClass")
        with patch("macroflow.services.activation.enum_windows", return_value=[first, second]), \
                patch("macroflow.services.activation.get_foreground_window_info", return_value=None):
            self.assertIsNone(find_activation_window(SIGNATURE))

    def test_resolve_raises_when_window_is_missing(self):
        with patch("macroflow.services.activation.enum_windows", return_value=[]), \
                patch("macroflow.services.activation.get_foreground_window_info", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "前置窗口"):
                resolve_activation_hwnd({"activation_window_enabled": True,
                                         "activation_window": SIGNATURE})

    def test_resolve_returns_none_when_disabled(self):
        self.assertIsNone(resolve_activation_hwnd({"activation_window": SIGNATURE}))

    def test_saved_process_requires_unique_case_insensitive_executable_match(self):
        signature = {"process_name": "GAME.exe"}
        other = WindowInfo(2, "GAME.exe", "Other", "D:\\Other\\not-game.exe")
        exact = WindowInfo(3, "Client", "Main", "C:\\Game\\game.EXE")
        same_name = WindowInfo(4, "Another Client", "Main", "D:\\Another\\game.exe")
        with patch("macroflow.services.activation.enum_windows", return_value=[other, exact]) as windows, \
                patch("macroflow.services.activation.get_foreground_window_info", return_value=exact):
            self.assertIs(find_activation_window(signature), exact)
            windows.return_value.append(same_name)
            self.assertIsNone(find_activation_window(signature))
            windows.return_value = [other]
            self.assertIsNone(find_activation_window(signature))

    def test_preparation_does_not_activate_a_reused_process_window_handle(self):
        other = WindowInfo(99, "Client", "Main", "C:\\Other\\other.exe")
        with patch("macroflow.services.activation.enum_windows", return_value=[other]), \
                patch("macroflow.services.activation.activate_window") as activate:
            activated, notice = prepare_activation(99, "game.exe")
        self.assertFalse(activated)
        self.assertIn("跳过", notice)
        activate.assert_not_called()

    def test_prepare_activation_reports_missing_window(self):
        with patch("macroflow.services.activation.is_window", return_value=False):
            activated, notice = prepare_activation(99)
        self.assertFalse(activated)
        self.assertIn("已关闭", notice)

    def test_prepare_activation_activates_window(self):
        with patch("macroflow.services.activation.is_window", return_value=True), \
                patch("macroflow.services.activation.activate_window", return_value=True):
            activated, notice = prepare_activation(99)
        self.assertTrue(activated)
        self.assertIn("激活", notice)

    def test_prepare_activation_without_hwnd_is_noop(self):
        self.assertEqual(prepare_activation(None), (False, ""))


if __name__ == "__main__":
    unittest.main()
