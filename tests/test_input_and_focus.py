"""输入注入、按键捕获、强制专注模式、输入锁重启。"""
from __future__ import annotations

import sys
from pathlib import Path

# 允许直接运行本文件（python tests/test_input_and_focus.py）：先把项目根挂上，才能导入 tests.common。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ctypes
import queue
import threading
import time
import unittest
from unittest.mock import Mock, call, patch
from macroflow.execution.player import MacroPlayer
import macroflow.input.input_guard as input_guard_module
import macroflow.input.wininput as wininput_module
from macroflow.input.hotkey_bindings import VK_F7
from macroflow.input.input_guard import FocusInputGuard, InputCapturer, KBDLLHOOKSTRUCT, KeyCapturer, LLKHF_INJECTED, LLMHF_INJECTED, MSLLHOOKSTRUCT, MouseCapturer, RESERVED_HOTKEY_VKS, VK_ESCAPE, VK_F8, VK_F12, VK_F9, WH_KEYBOARD_LL, WH_MOUSE_LL, WM_KEYDOWN, WM_KEYUP, WM_LBUTTONDOWN, WM_RBUTTONDOWN, should_block_keyboard, should_block_mouse
from macroflow.input.wininput import DWMWA_WINDOW_CORNER_PREFERENCE, MACROFLOW_INPUT_TAG, WindowInfo, activate_window, force_english_input, is_cursor_near_window_center, resolve_window_signature, send_move_relative, set_dark_titlebar, set_input_dispatcher, show_window, show_window_no_activate
from macroflow.ui.app.main import MacroFlowApp
from macroflow.ui.app.runtime.hotkeys import keyboard
from macroflow.ui.dialogs.actions import KeyActionDialog
from macroflow.ui.dialogs.base import KEY_HINT_CAPTURING, key_to_vk, vk_to_key_name
from tests.helpers.patches import package_patch


class WinInputTests(unittest.TestCase):
    def test_overlay_operations_target_tk_wrapper_not_its_client(self):
        import ctypes
        for operation, args in (
            (wininput_module.make_window_no_activate, (123,)),
            (wininput_module.show_window_no_activate, (123,)),
            (wininput_module.move_window_no_activate, (123, 400, 700)),
        ):
            with self.subTest(operation=operation.__name__), \
                 patch.object(wininput_module, 'user32') as api, \
                 patch.object(wininput_module, 'is_window', return_value=True):
                api.GetAncestor.return_value = 456
                api.GetWindowLongW.return_value = 0
                api.SetWindowPos.return_value = True
                operation(*args)
                handle = api.SetWindowPos.call_args.args[0]
                self.assertEqual(ctypes.cast(handle, ctypes.c_void_p).value, 456)

    def test_set_dark_titlebar_requests_rounded_window_corners(self):
        with patch("macroflow.input.wininput.user32.GetAncestor", return_value=123), \
             patch("macroflow.input.wininput.dwmapi.DwmSetWindowAttribute", return_value=0) as set_attr:
            self.assertTrue(set_dark_titlebar(456))

        corner_calls = [
            item for item in set_attr.call_args_list
            if item.args[1] == DWMWA_WINDOW_CORNER_PREFERENCE
        ]
        self.assertEqual(len(corner_calls), 1)
        self.assertEqual(corner_calls[0].args[2]._obj.value, 2)

    def test_resolve_window_signature_matches_exact_signature(self):
        # 标题 + 类名 + 进程路径全匹配时命中对应窗口。
        windows = [
            WindowInfo(10, "大厅", "Launcher", "C:/Game/launcher.exe"),
            WindowInfo(20, "游戏", "GameWindow", "C:/Game/game.exe"),
        ]
        with patch("macroflow.input.wininput.enum_windows", return_value=windows):
            info = resolve_window_signature({
                "title": "游戏", "class_name": "GameWindow",
                "process_path": "C:/Game/game.exe",
            })
        self.assertIsNotNone(info)
        self.assertEqual(info.hwnd, 20)

    def test_resolve_window_signature_falls_back_to_class_and_process(self):
        # 标题带会话状态（"游戏 - 副本 1"）时退化为 类名+进程路径 匹配。
        windows = [
            WindowInfo(10, "游戏 - 副本 1", "GameWindow", "C:/Game/game.exe"),
        ]
        with patch("macroflow.input.wininput.enum_windows", return_value=windows):
            info = resolve_window_signature({
                "title": "游戏", "class_name": "GameWindow",
                "process_path": "C:/Game/game.exe",
            })
        self.assertIsNotNone(info)
        self.assertEqual(info.hwnd, 10)

    def test_resolve_window_signature_missing_window_returns_none(self):
        windows = [WindowInfo(10, "大厅", "Launcher", "C:/Game/launcher.exe")]
        with patch("macroflow.input.wininput.enum_windows", return_value=windows):
            self.assertIsNone(resolve_window_signature({"title": "游戏"}))
            self.assertIsNone(resolve_window_signature({}))
            self.assertIsNone(resolve_window_signature(None))

    def test_show_window_uses_show_without_resizing_normal_window(self):
        with patch("macroflow.input.wininput.is_window", return_value=True), \
             patch("macroflow.input.wininput.user32.IsIconic", return_value=False), \
             patch("macroflow.input.wininput.user32.ShowWindow") as show, \
             patch("macroflow.input.wininput.user32.IsWindowVisible", return_value=True):
            self.assertTrue(show_window(123))
        self.assertEqual(show.call_args.args[1], 5)

    def test_show_window_no_activate_preserves_geometry_and_focus(self):
        with patch("macroflow.input.wininput.is_window", return_value=True), \
             patch("macroflow.input.wininput.user32.ShowWindow") as show, \
             patch("macroflow.input.wininput.user32.SetWindowPos", return_value=True) as position:
            self.assertTrue(show_window_no_activate(123))
        self.assertEqual(show.call_args.args[1], 4)
        flags = position.call_args.args[-1]
        self.assertTrue(flags & 0x0001)  # SWP_NOSIZE
        self.assertTrue(flags & 0x0002)  # SWP_NOMOVE
        self.assertTrue(flags & 0x0004)  # SWP_NOZORDER
        self.assertTrue(flags & 0x0010)  # SWP_NOACTIVATE

    def test_move_window_no_activate_repositions_without_stealing_focus(self):
        with patch("macroflow.input.wininput.is_window", return_value=True), \
             patch("macroflow.input.wininput.user32.SetWindowPos", return_value=True) as position:
            self.assertTrue(wininput_module.move_window_no_activate(123, 400, 700))
        self.assertEqual(position.call_args.args[2:4], (400, 700))
        flags = position.call_args.args[-1]
        self.assertTrue(flags & 0x0001)  # SWP_NOSIZE
        self.assertTrue(flags & 0x0004)  # SWP_NOZORDER
        self.assertTrue(flags & 0x0010)  # SWP_NOACTIVATE

    def test_mouse_input_falls_back_when_sendinput_returns_zero_without_error(self):
        with patch("macroflow.input.wininput.user32.SendInput", return_value=0), \
             patch("macroflow.input.wininput.user32.mouse_event") as fallback, \
             patch("macroflow.input.wininput.time.sleep"):
            send_move_relative(12, -7)
        fallback.assert_called_once()
        self.assertEqual(fallback.call_args.args[-1], MACROFLOW_INPUT_TAG)

    def test_sendinput_uses_focus_guard_dispatcher_when_installed(self):
        dispatcher = Mock()
        set_input_dispatcher(dispatcher)
        try:
            with patch("macroflow.input.wininput.user32.SendInput") as send_input:
                send_move_relative(12, -7)
        finally:
            set_input_dispatcher(None)
        dispatcher.assert_called_once()
        packet = dispatcher.call_args.args[0]
        self.assertEqual((packet.mi.dx, packet.mi.dy), (12, -7))
        self.assertEqual(packet.mi.dwExtraInfo, MACROFLOW_INPUT_TAG)
        send_input.assert_not_called()

    def test_activate_window_does_not_restore_non_minimized_window(self):
        with patch("macroflow.input.wininput.is_window", return_value=True), \
             patch("macroflow.input.wininput.user32.IsIconic", return_value=False), \
             patch("macroflow.input.wininput.user32.ShowWindowAsync") as show, \
             patch("macroflow.input.wininput.kernel32.GetCurrentThreadId", return_value=1), \
             patch("macroflow.input.wininput.user32.GetWindowThreadProcessId", return_value=1), \
             patch("macroflow.input.wininput.user32.BringWindowToTop"), \
             patch("macroflow.input.wininput.user32.SetForegroundWindow"), \
             patch("macroflow.input.wininput.user32.SetFocus"), \
             patch("macroflow.input.wininput.user32.GetForegroundWindow", return_value=123), \
             patch("macroflow.input.wininput.time.sleep"):
            self.assertTrue(activate_window(123))
        show.assert_not_called()

    def test_activate_window_restores_only_minimized_window(self):
        with patch("macroflow.input.wininput.is_window", return_value=True), \
             patch("macroflow.input.wininput.user32.IsIconic", return_value=True), \
             patch("macroflow.input.wininput.user32.ShowWindowAsync") as show, \
             patch("macroflow.input.wininput.kernel32.GetCurrentThreadId", return_value=1), \
             patch("macroflow.input.wininput.user32.GetWindowThreadProcessId", return_value=1), \
             patch("macroflow.input.wininput.user32.BringWindowToTop"), \
             patch("macroflow.input.wininput.user32.SetForegroundWindow"), \
             patch("macroflow.input.wininput.user32.SetFocus"), \
             patch("macroflow.input.wininput.user32.GetForegroundWindow", return_value=123), \
             patch("macroflow.input.wininput.time.sleep"):
            self.assertTrue(activate_window(123))
        show.assert_called_once()

    def test_activate_window_skips_set_focus_when_already_foreground(self):
        # 窗口已在前台：不再 SetFocus，避免从窗口内的子渲染表面
        # （Flash/CEF 画布）夺走键盘焦点，游戏不会弹出“点击游戏画面继续操作”。
        with patch("macroflow.input.wininput.is_window", return_value=True), \
             patch("macroflow.input.wininput.user32.IsIconic", return_value=False), \
             patch("macroflow.input.wininput.kernel32.GetCurrentThreadId", return_value=1), \
             patch("macroflow.input.wininput.user32.GetWindowThreadProcessId", return_value=1), \
             patch("macroflow.input.wininput.user32.BringWindowToTop"), \
             patch("macroflow.input.wininput.user32.SetForegroundWindow"), \
             patch("macroflow.input.wininput.user32.SetFocus") as set_focus, \
             patch("macroflow.input.wininput.user32.GetForegroundWindow", return_value=123), \
             patch("macroflow.input.wininput.time.sleep"):
            self.assertTrue(activate_window(123))
        set_focus.assert_not_called()

    def test_activate_window_does_not_force_focus_when_activation_failed(self):
        with patch("macroflow.input.wininput.is_window", return_value=True), \
             patch("macroflow.input.wininput.user32.IsIconic", return_value=False), \
             patch("macroflow.input.wininput.kernel32.GetCurrentThreadId", return_value=1), \
             patch("macroflow.input.wininput.user32.GetWindowThreadProcessId", return_value=1), \
             patch("macroflow.input.wininput.user32.BringWindowToTop"), \
             patch("macroflow.input.wininput.user32.SetForegroundWindow"), \
             patch("macroflow.input.wininput.user32.SetFocus") as set_focus, \
             patch("macroflow.input.wininput.user32.GetForegroundWindow", return_value=999), \
             patch("macroflow.input.wininput.time.sleep"):
            self.assertFalse(activate_window(123))
        set_focus.assert_not_called()

    def test_activation_never_shares_input_queue_with_unresponsive_game(self):
        with patch.object(wininput_module, "is_window", return_value=True), \
             patch.object(wininput_module.user32, "IsIconic", return_value=True), \
             patch.object(wininput_module.user32, "ShowWindowAsync", return_value=True) as restore, \
             patch.object(wininput_module.user32, "ShowWindow") as synchronous_show, \
             patch.object(wininput_module.kernel32, "GetCurrentThreadId", return_value=1), \
             patch.object(wininput_module.user32, "GetWindowThreadProcessId", return_value=2), \
             patch.object(wininput_module.user32, "AttachThreadInput") as attach, \
             patch.object(wininput_module.user32, "BringWindowToTop") as bring, \
             patch.object(wininput_module.user32, "SetFocus") as focus, \
             patch.object(wininput_module.user32, "SetForegroundWindow"), \
             patch.object(wininput_module.user32, "GetForegroundWindow", return_value=None), \
             patch.object(wininput_module.time, "sleep"):
            self.assertFalse(activate_window(123))
        restore.assert_called_once()
        synchronous_show.assert_not_called()
        attach.assert_not_called()
        bring.assert_not_called()
        focus.assert_not_called()

    def test_force_english_input_changes_layout_and_closes_ime(self):
        layout = 0x04090409
        with patch("macroflow.input.wininput.user32.LoadKeyboardLayoutW", return_value=layout) as load, \
             patch("macroflow.input.wininput.user32.ActivateKeyboardLayout") as activate, \
             patch("macroflow.input.wininput.user32.PostMessageW", return_value=True) as post, \
             patch("macroflow.input.wininput.user32.GetWindowThreadProcessId", return_value=77), \
             patch("macroflow.input.wininput.user32.GetKeyboardLayout",
                   side_effect=[0x08040804, layout]), \
             patch("macroflow.input.wininput.imm32.ImmGetContext", return_value=88), \
             patch("macroflow.input.wininput.imm32.ImmSetOpenStatus") as close_ime, \
             patch("macroflow.input.wininput.imm32.ImmReleaseContext"), \
             patch("macroflow.input.wininput.time.sleep"):
            self.assertTrue(force_english_input(123))
        load.assert_called_once_with("00000409", 1)
        activate.assert_called_once_with(layout, 0)
        post.assert_called_once()
        close_ime.assert_called_once()

    def test_force_english_input_skips_switch_when_already_english(self):
        with patch("macroflow.input.wininput.user32.LoadKeyboardLayoutW") as load, \
             patch("macroflow.input.wininput.user32.GetWindowThreadProcessId", return_value=77), \
             patch("macroflow.input.wininput.user32.GetKeyboardLayout", return_value=0x04090409):
            self.assertTrue(force_english_input(123))
        load.assert_not_called()

    def test_center_lock_uses_window_position_plus_size(self):
        with patch("macroflow.input.wininput.user32.GetForegroundWindow", return_value=0), \
             patch("macroflow.input.wininput.get_window_rect", return_value=(100, 50, 800, 600)), \
             patch("macroflow.input.wininput.get_cursor_pos", return_value=(500, 350)):
            self.assertTrue(is_cursor_near_window_center(123))


class KeyCaptureTests(unittest.TestCase):
    """KeyCapturer hook + KeyActionDialog capture flow."""

    def test_mouse_capturer_is_available(self):
        self.assertTrue(hasattr(input_guard_module, "MouseCapturer"))

    def test_input_capturer_registers_keyboard_and_mouse_hooks(self):
        events, release, captured = [], threading.Event(), {}

        def fake_set_hook(kind, proc, _inst, _tid):
            captured[kind] = proc
            return ctypes.c_void_p(kind)

        def fake_get_message(*_):
            release.wait(3)
            return 0

        patches = [
            patch("macroflow.input.input_guard.user32.SetWindowsHookExW", side_effect=fake_set_hook),
            patch("macroflow.input.input_guard.user32.GetMessageW", side_effect=fake_get_message),
            patch("macroflow.input.input_guard.user32.PostThreadMessageW"),
            patch("macroflow.input.input_guard.user32.CallNextHookEx", return_value=0),
            patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx"),
        ]
        for patch_ in patches:
            patch_.start()
        capturer = InputCapturer(on_input=lambda kind, value: events.append((kind, value)))
        self.assertTrue(capturer.start(timeout=1.0))
        try:
            self.assertEqual(set(captured), {WH_KEYBOARD_LL, WH_MOUSE_LL})
            data = MSLLHOOKSTRUCT()
            result = captured[WH_MOUSE_LL](0, WM_RBUTTONDOWN, ctypes.addressof(data))
        finally:
            release.set()
            capturer.stop()
            for patch_ in patches:
                patch_.stop()

        self.assertEqual(result, 1)
        self.assertEqual(events, [("mouse", "right")])

    def test_input_capturer_reports_keyboard_input_from_same_capture(self):
        events, release, captured = [], threading.Event(), {}

        def fake_set_hook(kind, proc, _inst, _tid):
            captured[kind] = proc
            return ctypes.c_void_p(kind)

        def fake_get_message(*_):
            release.wait(3)
            return 0

        patches = [
            patch("macroflow.input.input_guard.user32.SetWindowsHookExW", side_effect=fake_set_hook),
            patch("macroflow.input.input_guard.user32.GetMessageW", side_effect=fake_get_message),
            patch("macroflow.input.input_guard.user32.PostThreadMessageW"),
            patch("macroflow.input.input_guard.user32.CallNextHookEx", return_value=0),
            patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx"),
        ]
        for patch_ in patches:
            patch_.start()
        capturer = InputCapturer(on_input=lambda kind, value: events.append((kind, value)))
        self.assertTrue(capturer.start(timeout=1.0))
        try:
            data = KBDLLHOOKSTRUCT()
            data.vkCode = 0x41
            result = captured[WH_KEYBOARD_LL](0, WM_KEYDOWN, ctypes.addressof(data))
        finally:
            release.set()
            capturer.stop()
            for patch_ in patches:
                patch_.stop()

        self.assertEqual(result, 1)
        self.assertEqual(events, [("key", 0x41)])

    def test_search_input_capture_sets_mouse_name_and_searches(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.root = Mock()
        app.root.after.side_effect = lambda _delay, callback, *args: callback(*args)
        app.key_search_var = Mock()
        app.key_search_match_var = Mock()
        app.input_search_capture_button = Mock()
        app._input_search_capturer = None
        app._search_key_actions = Mock()

        with package_patch('app', 'InputCapturer') as capturer_class:
            capturer_class.return_value.start.return_value = True
            app.start_input_search_capture()
            on_input = capturer_class.call_args.args[0]
            on_input("mouse", "right")

        app.key_search_var.set.assert_called_once_with("右键")
        app._search_key_actions.assert_called_once_with(1)
        app.input_search_capture_button.configure.assert_any_call(state="disabled")
        app.input_search_capture_button.configure.assert_any_call(state="normal")
        capturer_class.return_value.stop.assert_called_once()

    def test_search_input_capture_sets_key_name_and_searches(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.root = Mock()
        app.root.after.side_effect = lambda _delay, callback, *args: callback(*args)
        app.key_search_var = Mock()
        app.key_search_match_var = Mock()
        app.input_search_capture_button = Mock()
        app._input_search_capturer = None
        app._search_key_actions = Mock()

        with package_patch('app', 'InputCapturer') as capturer_class:
            capturer_class.return_value.start.return_value = True
            app.start_input_search_capture()
            on_input = capturer_class.call_args.args[0]
            on_input("key", 0x41)

        app.key_search_var.set.assert_called_once_with("A")
        app._search_key_actions.assert_called_once_with(1)
        app.input_search_capture_button.configure.assert_any_call(state="disabled")
        app.input_search_capture_button.configure.assert_any_call(state="normal")
        capturer_class.return_value.stop.assert_called_once()

    def test_mouse_capturer_captures_next_left_button_down(self):
        events, release, captured = [], threading.Event(), {}

        def fake_set_hook(kind, proc, _inst, _tid):
            captured[kind] = proc
            return ctypes.c_void_p(kind)

        def fake_get_message(*_):
            release.wait(3)
            return 0

        patches = [
            patch("macroflow.input.input_guard.user32.SetWindowsHookExW", side_effect=fake_set_hook),
            patch("macroflow.input.input_guard.user32.GetMessageW", side_effect=fake_get_message),
            patch("macroflow.input.input_guard.user32.PostThreadMessageW"),
            patch("macroflow.input.input_guard.user32.CallNextHookEx", return_value=0),
            patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx"),
        ]
        for patch_ in patches:
            patch_.start()
        capturer = MouseCapturer(on_button=events.append)
        self.assertTrue(capturer.start(timeout=1.0))
        try:
            data = MSLLHOOKSTRUCT()
            result = captured[WH_MOUSE_LL](0, WM_LBUTTONDOWN, ctypes.addressof(data))
        finally:
            release.set()
            capturer.stop()
            for patch_ in patches:
                patch_.stop()

        self.assertEqual(result, 1)
        self.assertEqual(events, ["left"])

    def test_search_input_capture_cancel_stops_without_search(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.root = Mock()
        app.root.after.side_effect = lambda _delay, callback, *args: callback(*args)
        app.key_search_var = Mock()
        app.key_search_match_var = Mock()
        app.input_search_capture_button = Mock()
        app._input_search_capturer = None
        app._search_key_actions = Mock()

        with package_patch('app', 'InputCapturer') as capturer_class:
            capturer_class.return_value.start.return_value = True
            app.start_input_search_capture()
            on_cancel = capturer_class.call_args.args[1]
            on_cancel()

        app._search_key_actions.assert_not_called()
        app.key_search_match_var.set.assert_called_with("已取消键鼠检测")
        capturer_class.return_value.stop.assert_called_once()

    def test_key_dialog_can_open_for_new_action_without_existing_action(self):
        widgets = ("Frame", "Label", "Entry", "Button", "Combobox")
        with patch("macroflow.ui.dialogs.actions.ModalDialog.__init__", return_value=None), \
             patch("macroflow.ui.dialogs.actions.compact_combobox"), \
             patch("tkinter.StringVar", side_effect=lambda **_: Mock()), \
             package_patch('dialogs', 'duration_var', return_value=Mock()), \
             patch.multiple("macroflow.ui.dialogs.base.ttk", **{
                 name: Mock(return_value=Mock()) for name in widgets
             }):
            dialog = KeyActionDialog(object())

        self.assertIsNone(dialog.capturer)

    def _install_capturer(self, events, release, allow_escape=False):
        captured = {}

        def fake_set_hook(_kind, proc, _inst, _tid):
            captured["proc"] = proc
            return ctypes.c_void_p(1)

        def fake_get_message(*_):
            release.wait(3)
            return 0

        patch_set = patch("macroflow.input.input_guard.user32.SetWindowsHookExW", side_effect=fake_set_hook)
        patch_get = patch("macroflow.input.input_guard.user32.GetMessageW", side_effect=fake_get_message)
        patch_post = patch("macroflow.input.input_guard.user32.PostThreadMessageW")
        patch_next = patch("macroflow.input.input_guard.user32.CallNextHookEx", return_value=0)
        patch_unhook = patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx")
        patch_set.start()
        patch_get.start()
        post = patch_post.start()
        patch_next.start()
        patch_unhook.start()
        capturer = KeyCapturer(
            on_key=events.append,
            on_cancel=lambda: events.append("cancel"),
            allow_escape=allow_escape,
        )
        self.assertTrue(capturer.start(timeout=1.0))
        return capturer, captured, post, (patch_set, patch_get, patch_post, patch_next, patch_unhook)

    def _press(self, proc, vk, flags=0):
        data = KBDLLHOOKSTRUCT()
        data.vkCode = vk
        data.flags = flags
        return proc(0, WM_KEYDOWN, ctypes.addressof(data))

    def _finish(self, capturer, patches, release):
        release.set()
        capturer.stop()
        for patch_ in patches:
            patch_.stop()

    def test_key_capturer_captures_next_keydown(self):
        events, release = [], threading.Event()
        capturer, captured, post, patches = self._install_capturer(events, release)
        try:
            self.assertEqual(self._press(captured["proc"], 0x41), 1)
            post.assert_called_once()
        finally:
            self._finish(capturer, patches, release)
        self.assertEqual(events, [0x41])

    def test_key_capturer_esc_cancels(self):
        events, release = [], threading.Event()
        capturer, captured, post, patches = self._install_capturer(events, release)
        try:
            self.assertEqual(self._press(captured["proc"], VK_ESCAPE), 1)
            post.assert_called_once()
        finally:
            self._finish(capturer, patches, release)
        self.assertEqual(events, ["cancel"])

    def test_key_capturer_can_capture_esc_when_allowed(self):
        events, release = [], threading.Event()
        capturer, captured, post, patches = self._install_capturer(
            events, release, allow_escape=True,
        )
        try:
            self.assertEqual(self._press(captured["proc"], VK_ESCAPE), 1)
            post.assert_called_once()
        finally:
            self._finish(capturer, patches, release)
        self.assertEqual(events, [VK_ESCAPE])

    def test_key_capturer_lets_reserved_hotkeys_pass(self):
        events, release = [], threading.Event()
        capturer, captured, post, patches = self._install_capturer(events, release)
        try:
            self.assertEqual(self._press(captured["proc"], VK_F9), 0)
            self.assertEqual(self._press(captured["proc"], 0x79), 0)  # F10
            self.assertEqual(self._press(captured["proc"], 0x7B), 0)  # F12
            post.assert_not_called()
        finally:
            self._finish(capturer, patches, release)
        self.assertEqual(events, [])

    def test_key_capturer_ignores_injected_keys(self):
        events, release = [], threading.Event()
        capturer, captured, post, patches = self._install_capturer(events, release)
        try:
            self.assertEqual(self._press(captured["proc"], 0x41, flags=LLKHF_INJECTED), 0)
            post.assert_not_called()
        finally:
            self._finish(capturer, patches, release)
        self.assertEqual(events, [])

    def test_key_capturer_start_failure_reports_false(self):
        with patch("macroflow.input.input_guard.user32.SetWindowsHookExW", return_value=0) as set_hook, \
             patch("macroflow.input.input_guard.user32.GetMessageW") as get_msg, \
             patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx"):
            capturer = KeyCapturer(on_key=Mock())
            self.assertFalse(capturer.start(timeout=1.0))
        set_hook.assert_called_once()
        get_msg.assert_not_called()

    def test_vk_to_key_name_round_trips_through_key_to_vk(self):
        for name in ("A", "0", "ENTER", "SPACE", "CTRL", "F5", "LEFT", "DELETE", "NUMLOCK"):
            vk, parsed = key_to_vk(name)
            self.assertEqual(parsed, name)
            self.assertEqual(vk_to_key_name(vk), name)
            self.assertEqual(key_to_vk(vk_to_key_name(vk))[0], vk)

    def test_vk_to_key_name_falls_back_to_vk_prefix(self):
        self.assertEqual(vk_to_key_name(0x5D), "VK_0x5d")  # 菜单键不在 VK_NAMES
        self.assertEqual(key_to_vk("VK_0x5d")[0], 0x5D)
        self.assertIn(VK_F9, RESERVED_HOTKEY_VKS)

    def test_key_dialog_start_capture_starts_capturer(self):
        dialog = KeyActionDialog.__new__(KeyActionDialog)
        dialog.after = lambda delay, callback, *args: None
        dialog.capture_button = Mock()
        dialog.capture_hint = Mock()
        dialog.capturer = None
        with package_patch('dialogs', 'KeyCapturer') as capturer_class:
            capturer_class.return_value.start.return_value = True
            dialog.start_capture()
        capturer_class.assert_called_once()
        self.assertTrue(capturer_class.call_args.kwargs["allow_escape"])
        dialog.capture_button.configure.assert_called_with(state="disabled")
        dialog.capture_hint.set.assert_called_with(KEY_HINT_CAPTURING)
        dialog.capturer.start.assert_called_once()

    def test_key_dialog_capture_failure_shows_notice(self):
        dialog = KeyActionDialog.__new__(KeyActionDialog)
        dialog.after = lambda delay, callback, *args: None
        dialog.capture_button = Mock()
        dialog.capture_hint = Mock()
        dialog.capturer = None
        with package_patch('dialogs', 'KeyCapturer') as capturer_class, \
             package_patch('dialogs', 'show_floating_notice') as notice:
            capturer_class.return_value.start.return_value = False
            dialog.start_capture()
        notice.assert_called_once()
        self.assertIsNone(dialog.capturer)
        dialog.capture_button.configure.assert_called_with(state="normal")

    def test_key_dialog_apply_captured_key_sets_key_and_ends_capture(self):
        dialog = KeyActionDialog.__new__(KeyActionDialog)
        dialog.key = Mock()
        dialog.capture_button = Mock()
        dialog.capture_hint = Mock()
        capturer = Mock()
        dialog.capturer = capturer
        dialog._apply_captured_key(0x41)
        dialog.key.set.assert_called_with("A")
        capturer.stop.assert_called_once()
        self.assertIsNone(dialog.capturer)
        dialog.capture_button.configure.assert_called_with(state="normal")

    def test_key_dialog_cancel_capture_ends_capture(self):
        dialog = KeyActionDialog.__new__(KeyActionDialog)
        dialog.capture_button = Mock()
        dialog.capture_hint = Mock()
        capturer = Mock()
        dialog.capturer = capturer
        dialog._cancel_capture()
        capturer.stop.assert_called_once()
        self.assertIsNone(dialog.capturer)

    def test_key_dialog_destroy_stops_capturer(self):
        dialog = KeyActionDialog.__new__(KeyActionDialog)
        capturer = Mock()
        dialog.capturer = capturer
        with patch("macroflow.ui.dialogs.actions.ModalDialog.destroy", create=True) as base_destroy:
            dialog.destroy()
        capturer.stop.assert_called_once()
        self.assertIsNone(dialog.capturer)
        base_destroy.assert_called_once()


class FocusModeTests(unittest.TestCase):
    def test_f10_runs_current_workflow_once_per_physical_press(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.input_guard = Mock(active=False)
        app._hotkey_pressed = set()
        app._hotkey_vk_map = {}
        app._ui = lambda callback, *args: callback(*args)
        app.run_workflow = Mock()
        app._log = Mock()
        with patch("macroflow.ui.app.runtime.hotkeys.keyboard.Listener", return_value=Mock(running=True)) as factory:
            app._start_hotkeys()
        press = factory.call_args.kwargs["on_press"]
        release = factory.call_args.kwargs["on_release"]
        press(keyboard.Key.f10, injected=True)
        app.run_workflow.assert_not_called()
        press(keyboard.Key.f10)
        press(keyboard.Key.f10)
        app.run_workflow.assert_called_once_with()
        release(keyboard.Key.f10)
        press(keyboard.Key.f10)
        self.assertEqual(app.run_workflow.call_count, 2)

    def test_focus_pause_releases_input_and_relocks_before_resuming(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.worker = Mock()
        app.worker.is_alive.return_value = True
        app.workflow_stop = threading.Event()
        app.player = MacroPlayer()
        app.execution_focus_requested = True
        app._focus_state_lock = threading.RLock()
        app.input_guard = Mock(active=True)
        app.input_guard.set_paused.side_effect = lambda _paused: self.assertTrue(app.player.paused) or True
        app._set_status = Mock()
        app._log = Mock()
        app._append_mini_step = Mock()
        app._refresh_execution_pause_controls = Mock()

        app.toggle_execution_pause()
        self.assertTrue(app.player.paused)
        app.input_guard.set_paused.assert_called_once_with(True)
        app.toggle_execution_pause()
        self.assertEqual([call.args[0] for call in app.input_guard.set_paused.call_args_list], [True, False])
        self.assertFalse(app.player.paused)

    def test_failed_focus_relock_keeps_execution_paused(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.worker = Mock()
        app.worker.is_alive.return_value = True
        app.workflow_stop = threading.Event()
        app.player = MacroPlayer()
        app.player.pause()
        app.execution_focus_requested = True
        app._focus_state_lock = threading.RLock()
        app.input_guard = Mock(active=True)
        app.input_guard.set_paused.return_value = False
        app._set_status = Mock()
        app._log = Mock()
        app._append_mini_step = Mock()
        app._refresh_execution_pause_controls = Mock()

        app.toggle_execution_pause()
        self.assertTrue(app.player.paused)
        app._log.assert_called_once()

    def test_f8_pauses_during_normal_execution_and_records_when_idle(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.input_guard = Mock(active=False)
        app.worker = Mock()
        app.worker.is_alive.return_value = True
        app._hotkey_pressed = set()
        app._ui = lambda callback, *args: callback(*args)
        app.toggle_execution_pause = Mock()
        app.toggle_record = Mock()
        listener = Mock(running=True)

        with patch("macroflow.ui.app.runtime.hotkeys.keyboard.Listener", return_value=listener) as factory:
            app._start_hotkeys()
        on_press = factory.call_args.kwargs["on_press"]
        on_release = factory.call_args.kwargs["on_release"]
        on_press(keyboard.Key.f8)
        on_press(keyboard.Key.f8)
        app.toggle_execution_pause.assert_called_once_with()
        app.toggle_record.assert_not_called()
        on_release(keyboard.Key.f8)
        app.worker.is_alive.return_value = False
        on_press(keyboard.Key.f8)
        app.toggle_record.assert_called_once_with(False)

    def test_focus_f8_pauses_and_resumes_without_repeating_while_held(self):
        release = threading.Event()
        captured = {}
        toggles = []
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._hotkey_vk_map = {}
        app._ui = lambda callback, *args: callback(*args)
        app.toggle_execution_pause = lambda: toggles.append("toggle")
        guard = FocusInputGuard(on_hotkey=app._on_hotkey_vk)
        guard.set_hotkeys({VK_F8})

        def install_hook(_kind, proc, *_args):
            if _kind == WH_KEYBOARD_LL:
                captured["keyboard"] = proc
            return 1

        def press(message, flags=0):
            data = KBDLLHOOKSTRUCT(vkCode=VK_F8, flags=flags)
            return captured["keyboard"](0, message, ctypes.addressof(data))

        def wait_for_stop(*_args):
            release.wait(2)
            return 0

        with patch("macroflow.input.input_guard.user32.SetWindowsHookExW", side_effect=install_hook), \
             patch("macroflow.input.input_guard.user32.GetMessageW", side_effect=wait_for_stop), \
             patch("macroflow.input.input_guard.user32.PostThreadMessageW", side_effect=lambda *_: release.set() or True), \
             patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx"), \
             patch("macroflow.input.input_guard.user32.CallNextHookEx", return_value=0), \
             patch("macroflow.input.input_guard.user32.BlockInput", return_value=True):
            self.assertTrue(guard.start(timeout=1))
            try:
                self.assertEqual(press(WM_KEYDOWN), 1)
                self.assertEqual(press(WM_KEYDOWN), 1)
                self.assertEqual(press(WM_KEYDOWN, LLKHF_INJECTED), 1)
                self.assertEqual(toggles, ["toggle"])
                self.assertEqual(press(WM_KEYUP), 1)
                self.assertEqual(press(WM_KEYDOWN), 1)
                self.assertEqual(toggles, ["toggle", "toggle"])
            finally:
                guard.stop()

    def test_focus_guard_registers_f8_even_without_script_bindings(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.hotkey_scripts = []
        app.input_guard = Mock()
        app.recorder = None
        app._apply_hotkey_bindings()
        app.input_guard.set_hotkeys.assert_called_once_with({VK_F8})

    def test_disabled_focus_switches_english_when_checked(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.switch_english_input_enabled = True
        app._focus_state_lock = threading.RLock()
        app.input_guard = Mock()
        app._ui = lambda callback, *args: callback(*args)
        app._log = Mock()
        with package_patch('app', 'force_english_input', return_value=True):
            self.assertFalse(app._enter_focus_mode(123, enabled=False))
        app.input_guard.start.assert_not_called()
        self.assertEqual(app._log.call_count, 2)

    def test_focus_guard_blocks_game_input_and_releases_on_owner_thread(self):
        release = threading.Event()

        def fake_get_message(*_args):
            release.wait(2)
            return 0

        def fake_post(_thread_id, message, *_args):
            if message == 0x0012:  # WM_QUIT
                release.set()
            return True

        guard = FocusInputGuard()
        with patch("macroflow.input.input_guard.user32.SetWindowsHookExW", return_value=1), \
             patch("macroflow.input.input_guard.user32.GetMessageW", side_effect=fake_get_message), \
             patch("macroflow.input.input_guard.user32.PostThreadMessageW", side_effect=fake_post), \
             patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx"), \
             patch("macroflow.input.input_guard.user32.BlockInput", return_value=True) as block_input:
            self.assertTrue(guard.start(timeout=1.0))
            self.assertTrue(guard.block())
            guard.stop()
        self.assertEqual(
            [call.args[0] for call in block_input.call_args_list], [True, False],
        )

    def test_focus_pause_unlocks_mouse_and_relocks_on_guard_thread(self):
        messages = queue.Queue()
        captured = {}
        calls = []
        stops = []
        hotkeys = []
        guard = FocusInputGuard(on_f12=lambda: stops.append("stop"),
                                on_hotkey=hotkeys.append)
        guard.set_hotkeys({VK_F8, VK_F7}, on_release={VK_F7})

        def install_hook(kind, proc, *_args):
            captured[kind] = proc
            return 1

        def get_message(ptr, *_args):
            message = messages.get(timeout=2)
            if message == input_guard_module.WM_QUIT:
                return 0
            ctypes.cast(ptr, ctypes.POINTER(input_guard_module.wintypes.MSG)).contents.message = message
            return 1

        def block_input(blocked):
            calls.append((bool(blocked), threading.current_thread()))
            return True

        mouse = MSLLHOOKSTRUCT(flags=0)
        key = KBDLLHOOKSTRUCT(vkCode=0x41, flags=0)
        f8 = KBDLLHOOKSTRUCT(vkCode=VK_F8, flags=0)
        f11 = KBDLLHOOKSTRUCT(vkCode=VK_F7, flags=0)
        f12 = KBDLLHOOKSTRUCT(vkCode=VK_F12, flags=0)
        with patch("macroflow.input.input_guard.user32.SetWindowsHookExW", side_effect=install_hook), \
             patch("macroflow.input.input_guard.user32.GetMessageW", side_effect=get_message), \
             patch("macroflow.input.input_guard.user32.PostThreadMessageW", side_effect=lambda _id, message, *_: messages.put(message) or True), \
             patch("macroflow.input.input_guard.user32.UnhookWindowsHookEx"), \
             patch("macroflow.input.input_guard.user32.CallNextHookEx", return_value=0), \
             patch("macroflow.input.input_guard.user32.BlockInput", side_effect=block_input):
            self.assertTrue(guard.start(timeout=1))
            try:
                self.assertEqual(captured[WH_MOUSE_LL](0, 0x0200, ctypes.addressof(mouse)), 1)  # WM_MOUSEMOVE
                self.assertTrue(guard.set_paused(True))
                self.assertTrue(guard.active)
                self.assertEqual(captured[WH_MOUSE_LL](0, 0x0200, ctypes.addressof(mouse)), 0)
                self.assertEqual(captured[WH_KEYBOARD_LL](0, WM_KEYDOWN, ctypes.addressof(key)), 0)
                self.assertEqual(captured[WH_KEYBOARD_LL](0, WM_KEYDOWN, ctypes.addressof(f8)), 1)
                self.assertEqual(hotkeys, [VK_F8])
                for message in (WM_KEYUP, WM_KEYDOWN, WM_KEYDOWN):
                    self.assertEqual(captured[WH_KEYBOARD_LL](0, message, ctypes.addressof(f11)), 1)
                self.assertEqual(hotkeys, [VK_F8])
                for _ in range(2):
                    self.assertEqual(captured[WH_KEYBOARD_LL](0, WM_KEYUP, ctypes.addressof(f11)), 1)
                self.assertEqual(hotkeys, [VK_F8, VK_F7])
                self.assertEqual(captured[WH_KEYBOARD_LL](0, WM_KEYDOWN, ctypes.addressof(f12)), 0)
                self.assertEqual(stops, ["stop"])
                self.assertTrue(guard.set_paused(False))
                self.assertTrue(guard.active)
                self.assertEqual(captured[WH_MOUSE_LL](0, 0x0200, ctypes.addressof(mouse)), 1)
            finally:
                guard.stop()
        self.assertEqual([blocked for blocked, _thread in calls], [True, False, True, False])
        self.assertTrue(all(thread.name == "MacroFlowFocusGuard" for _blocked, thread in calls))

    def test_only_f12_and_injected_keyboard_are_allowed(self):
        self.assertTrue(should_block_keyboard(0x41, 0))
        self.assertFalse(should_block_keyboard(VK_F12, 0))
        self.assertTrue(should_block_keyboard(0x41, LLKHF_INJECTED))
        self.assertFalse(should_block_keyboard(
            0x41, LLKHF_INJECTED, MACROFLOW_INPUT_TAG,
        ))

    def test_only_macroflow_injected_mouse_is_allowed(self):
        self.assertTrue(should_block_mouse(0))
        self.assertTrue(should_block_mouse(LLMHF_INJECTED))
        self.assertFalse(should_block_mouse(
            LLMHF_INJECTED, MACROFLOW_INPUT_TAG,
        ))

    def test_focus_mode_switches_english_before_locking_input(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.switch_english_input_enabled = True
        app._focus_state_lock = threading.RLock()
        app.player = Mock(paused=False)
        order = []
        app.hotkey_scripts = []
        app.input_guard = Mock()
        app.input_guard.start.side_effect = lambda: order.append("guard") or True
        app.input_guard.block.side_effect = lambda: order.append("block") or True
        app._ui = Mock()
        app._log = Mock()
        with package_patch('app', 'force_english_input', side_effect=lambda _hwnd: order.append('english') or True):
            app._enter_focus_mode(123)
        self.assertEqual(order, ["english", "guard", "block"])

    def test_focus_mode_entered_after_pause_releases_input(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._focus_state_lock = threading.RLock()
        app.player = Mock(paused=True)
        app.hotkey_scripts = []
        app.input_guard = Mock()
        app.input_guard.start.return_value = True
        app.input_guard.block.return_value = True
        app.input_guard.set_paused.return_value = True
        app._apply_hotkey_bindings = Mock()
        app._ui = Mock()
        with package_patch('app', 'force_english_input', return_value=True):
            app._enter_focus_mode(123)
        app.input_guard.set_paused.assert_called_once_with(True)

    def test_focus_mode_failure_stops_hook(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._focus_state_lock = threading.RLock()
        app.hotkey_scripts = []
        app.input_guard = Mock()
        app.input_guard.start.return_value = True
        app.input_guard.block.return_value = False
        with package_patch('app', 'force_english_input', return_value=True):
            with self.assertRaisesRegex(RuntimeError, "管理员身份"):
                app._enter_focus_mode(123)
        app.input_guard.stop.assert_called_once()

    def test_script_worker_activates_prewindow_before_ocr_wait(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.player = Mock()
        app.player.stop_event = threading.Event()
        app._ui = lambda callback, *args: callback(*args)
        app._set_status = Mock()
        app._log = Mock()
        app._enter_focus_mode = Mock()
        app._leave_focus_mode = Mock()
        app._clear_global_guards = Mock()
        app._finish_execution_visibility = Mock()
        app._handle_worker_error = Mock()
        app._script_needs_ocr = Mock(return_value=True)
        order = []
        app._activate_execution_window_before_ocr = Mock(
            side_effect=lambda hwnd: order.append(("activate", hwnd)) or True,
        )
        app._activation_prepared_at = 50.0
        app._ensure_ocr_ready = Mock(
            side_effect=lambda: order.append("ocr") or True,
        )
        app.player.play.side_effect = lambda *args, **kwargs: order.append(
            ("play", kwargs["activation_prepared"]),
        )

        app._run_script_worker(
            [{"type": "text_ocr"}], 1, 123, 456, None, False, True,
            activation_interval_ms=250,
        )

        self.assertEqual(order, [("activate", 456), "ocr", ("play", True)])
        self.assertEqual(app.player.play.call_args.kwargs["activation_interval_ms"], 250)
        self.assertEqual(app.player.play.call_args.kwargs["activation_prepared_at"], 50.0)


class StaleBeforeInputTests(unittest.TestCase):
    """共用分发器上的「注入前确认目标窗口」回调属于上一轮。"""

    def test_reset_drops_the_previous_rounds_callback(self):
        from macroflow.input import wininput
        from macroflow.execution.player import MacroPlayer

        dispatcher = Mock()
        seen = []
        dispatcher.set_before_input.side_effect = seen.append
        with patch.object(wininput, "_input_dispatcher", dispatcher):
            MacroPlayer().reset()
        self.assertEqual(seen, [None])


class InputGuardRestartTests(unittest.TestCase):
    def test_input_owner_does_not_run_window_focus_callback(self):
        guard = FocusInputGuard()
        callback = Mock()
        guard.set_before_input(callback)
        with patch.object(wininput_module, "_send_input_direct") as send:
            guard._send_input_here("packet")
        callback.assert_not_called()
        send.assert_called_once_with("packet")

    def test_focus_callback_runs_on_sender_before_queueing_packet(self):
        guard = FocusInputGuard()
        guard.active = True
        guard._thread_id = 123
        sender = threading.current_thread()
        observed = []
        guard.set_before_input(lambda: observed.append(threading.current_thread()))

        def post(*_args):
            request = guard._input_requests.get_nowait()
            request["done"].set()
            return True

        with patch.object(input_guard_module.user32, "PostThreadMessageW", side_effect=post):
            guard._dispatch_input("packet")
        self.assertEqual(observed, [sender])

    def test_a_stopped_guard_does_not_switch_the_window_before_failing(self):
        guard = FocusInputGuard()
        callback = Mock()
        guard.set_before_input(callback)
        with self.assertRaises(RuntimeError):
            guard._dispatch_input("packet")
        callback.assert_not_called()

    def test_f12_unlocks_before_ui_callback_is_processed(self):
        guard = FocusInputGuard()
        queued = []
        guard._on_f12 = lambda: queued.append("UI stop queued")
        f12 = KBDLLHOOKSTRUCT(vkCode=VK_F12, flags=0)

        def get_message(*_args):
            guard._keyboard_proc(0, WM_KEYDOWN, ctypes.addressof(f12))
            self.assertFalse(guard._system_blocked)
            return 0

        with patch.object(input_guard_module.user32, "SetWindowsHookExW", return_value=1), \
             patch.object(input_guard_module.user32, "GetMessageW", side_effect=get_message), \
             patch.object(input_guard_module.user32, "UnhookWindowsHookEx"), \
             patch.object(input_guard_module.user32, "CallNextHookEx", return_value=0), \
             patch.object(input_guard_module.user32, "BlockInput", return_value=True) as block:
            guard._run()
        self.assertIsNone(guard._error)
        self.assertEqual(queued, ["UI stop queued"])
        self.assertEqual(block.call_args_list, [call(True), call(False)])

    """专注模式守卫的启动/退出竞态：连续两次执行不能被“上一次还没退完”否掉。"""

    def test_start_waits_for_previous_hook_thread_instead_of_failing(self):
        # 上一次执行的钩子线程还在收尾时再执行一次：必须等它退完再启动新会话，
        # 不能直接判失败（否则这次执行被整个取消＝按了执行没反应）。
        guard = FocusInputGuard()

        def fake_run() -> None:
            # 模拟新会话启动成功（不真的装钩子/锁输入）。
            guard.active = True
            guard._ready.set()

        dying = threading.Thread(target=lambda: time.sleep(0.2), daemon=True)
        dying.start()
        guard._thread = dying  # 上一次会话的钩子线程：还没退完
        self.addCleanup(guard.release)
        with patch.object(guard, "_run", fake_run):
            started = time.perf_counter()
            self.assertTrue(guard.start(timeout=2.0))
        elapsed = time.perf_counter() - started
        self.assertFalse(dying.is_alive(), "应该等上一个钩子线程退出后再启动")
        self.assertGreater(elapsed, 0.1, "应当等待上一个钩子线程收尾，而不是立刻启动")
        self.assertIsNot(guard._thread, dying)

    def test_previous_session_teardown_does_not_clear_new_dispatcher(self):
        import macroflow.input.input_guard as guard_module

        guard = FocusInputGuard()
        seen = []
        with patch.object(guard_module.wininput, "set_input_dispatcher",
                          side_effect=seen.append):
            guard._session = 1
            # 上一次会话（启动时 session=0）这时候才跑完收尾。
            guard._release_dispatcher(0)
            self.assertEqual(seen, [])
            # 自己这一会话退出时才撤销分发器。
            guard._release_dispatcher(1)
        self.assertEqual(seen, [None])

    def test_guard_sends_input_only_after_focus_callback(self):
        import macroflow.input.input_guard as guard_module

        order = []
        guard = FocusInputGuard()
        guard._before_input = lambda: order.append("focus")
        guard._thread = threading.current_thread()
        with patch.object(guard_module.wininput, "_send_input_direct",
                          side_effect=lambda _input: order.append("send")):
            guard._dispatch_input(object())
        # 先抢回目标窗口前台，再发这一包输入；顺序反了这一包就发给了别的前台窗口。
        self.assertEqual(order, ["focus", "send"])

    def test_input_actions_restore_target_foreground_first(self):
        # 焦点被抢后，下一个输入动作要先把目标窗口抢回前台：按键发给别的前台
        # 窗口就是“这一次按键没反应”。
        player = MacroPlayer()
        player._ensure_foreground_for_input = Mock()
        with package_patch('player', 'send_key') as send_key:
            player._execute_action({"type": "key", "vk": 69, "down": True}, 100)
        player._ensure_foreground_for_input.assert_called_once_with(100)
        send_key.assert_called_once_with(69, True)

    def test_delay_actions_do_not_touch_foreground(self):
        player = MacroPlayer()
        player._ensure_foreground_for_input = Mock()
        player._wait = Mock()
        player._execute_action({"type": "delay", "ms": 0}, 100)
        player._ensure_foreground_for_input.assert_not_called()


class ShutdownLifecycleTests(unittest.TestCase):
    def test_close_always_quits_instead_of_hiding(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._quit_app = Mock()
        app._hide_main_to_tray = Mock()
        app.on_close()
        app._quit_app.assert_called_once()
        app._hide_main_to_tray.assert_not_called()

    def test_packaged_exit_terminates_with_background_thread_alive(self):
        import subprocess
        import sys
        root = str(Path(__file__).resolve().parent.parent)
        code = "\n".join([
            f"import sys; sys.path[:0] = [{root!r} + '/src', {root!r}]",
            "from macroflow.ui.app.main import MacroFlowApp",
            "import sys, threading",
            "from unittest.mock import Mock",
            "app = MacroFlowApp.__new__(MacroFlowApp)",
            "app.root = Mock()",
            "app.exiting = True",
            "sys.frozen = True",
            "threading.Thread(target=threading.Event().wait, daemon=False).start()",
            "app.run()",
            "raise RuntimeError('packaged process did not exit')",
        ])
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True,
            timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_stop_tray_waits_for_detached_tray_thread(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.tray_icon = Mock()
        app.tray_icon._thread = Mock()
        app.tray_icon._thread.is_alive.return_value = True
        icon = app.tray_icon

        app._stop_tray()

        icon.stop.assert_called_once()
        icon._thread.join.assert_called_once()

    def test_tray_creation_is_skipped_after_shutdown_begins(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.tray_icon = None
        app.exiting = True
        app._tray_restore = Mock()
        app._tray_exit = Mock()
        app._ui = Mock()

        with patch("pystray.Icon") as icon:
            self.assertFalse(app._ensure_tray())

        icon.assert_not_called()

if __name__ == '__main__':
    unittest.main()
