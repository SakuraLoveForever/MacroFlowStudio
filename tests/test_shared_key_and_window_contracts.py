"""Pure differential contracts for shared key names and Tk HWND callbacks."""
import ast
import ctypes
from pathlib import Path
from types import SimpleNamespace
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from hypothesis import given, settings, strategies as st
from macroflow.input import hotkey_bindings
from macroflow.ui.dialogs import base
from macroflow.ui.app.runtime import helpers

ROOT = Path(__file__).resolve().parents[1]
# Exact minimal owner snapshots from the pre-change source, not a full module copy.
LEGACY_DIALOG_SOURCE = '''VK_NAMES = {
    "BACKSPACE": 0x08, "TAB": 0x09, "ENTER": 0x0D, "SHIFT": 0x10,
    "CTRL": 0x11, "ALT": 0x12, "PAUSE": 0x13, "CAPSLOCK": 0x14,
    "ESC": 0x1B, "SPACE": 0x20, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "END": 0x23, "HOME": 0x24, "LEFT": 0x25, "UP": 0x26,
    "RIGHT": 0x27, "DOWN": 0x28, "INSERT": 0x2D, "DELETE": 0x2E,
    "LWIN": 0x5B, "RWIN": 0x5C, "NUMLOCK": 0x90, "SCROLLLOCK": 0x91,
}

for _i in range(1, 25):
    VK_NAMES[f"F{_i}"] = 0x6F + _i

def key_to_vk(text: str) -> tuple[int, str]:
    value = text.strip().upper()
    if not value:
        raise ValueError("请输入按键")
    if value in VK_NAMES:
        return VK_NAMES[value], value
    if value.startswith("VK_"):
        return int(value[3:], 0), value
    # 单个字符优先于纯数字：按键捕获得到的数字键（如 "0" = VK 0x30）
    # 必须按字符解析，而不是当作十进制虚键码 0-9（VK 0 是空键）。
    if len(value) == 1:
        vk = ctypes.windll.user32.VkKeyScanW(ctypes.c_wchar(value)) & 0xFF
        if vk == 0xFF:
            raise ValueError(f"无法识别按键：{text}")
        return vk, value
    if value.startswith("0X") or value.isdigit():
        return int(value, 0), f"VK_{int(value, 0):#x}"
    raise ValueError("请使用单个字符、F1、ENTER、SPACE、CTRL、方向键或 VK_0xNN")

def vk_to_key_name(vk: int) -> str:
    """Inverse of key_to_vk: turn a virtual key code back into a name."""
    vk = int(vk) & 0xFF
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    for name, code in VK_NAMES.items():
        if code == vk:
            return name
    return f"VK_0x{vk:x}"'''
LEGACY_HWND_SOURCE = '''def _resolution_monitor_hwnd(self) -> int | None:
    """分辨率动作未设参照窗口时改哪块屏：软件自己所在显示器。"""
    root = getattr(self, "root", None)
    if root is None:
        return None
    try:
        hwnd = int(root.winfo_id())
    except (tk.TclError, ValueError):
        return None
    return hwnd if hwnd and is_window(hwnd) else None'''
LEGACY = {"ctypes": ctypes}
exec(compile(LEGACY_DIALOG_SOURCE, "prechange-dialog-key-contract", "exec"), LEGACY)
LEGACY_HWND = {"tk": tk}
exec(compile(LEGACY_HWND_SOURCE, "prechange-monitor-contract", "exec"), LEGACY_HWND)


def outcome(call):
    try:
        return "value", call()
    except Exception as error:
        return "error", type(error), error.args


def scan_character(character):
    return -1 if character.value == "?" else ord(character.value) & 0xFF


class CapturedText:
    def strip(self):
        return "enter"


class SharedKeyContracts(unittest.TestCase):
    def test_dialog_reuses_existing_owner_without_wrapper(self):
        self.assertIs(base.VK_NAMES, hotkey_bindings.VK_NAMES)
        self.assertIs(base.vk_to_key_name, hotkey_bindings.vk_to_key_name)

    def test_mapping_order_and_every_named_key_keep_old_parser_results(self):
        self.assertEqual(list(base.VK_NAMES.items()), list(LEGACY["VK_NAMES"].items()))
        for name, vk in LEGACY["VK_NAMES"].items():
            with self.subTest(name=name):
                self.assertEqual(base.key_to_vk(" " + name.lower() + " "), (vk, name))
                self.assertEqual(base.vk_to_key_name(vk), LEGACY["vk_to_key_name"](vk))

    def test_all_256_codes_and_conversion_errors_match_actual_old_function(self):
        values = [*range(256), -1, -257, 2**128 + 65, "65", b"65", 65.9,
                  None, "", "VK_0x10", [], {}, float("nan"), float("inf")]
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(outcome(lambda: base.vk_to_key_name(value)),
                                 outcome(lambda: LEGACY["vk_to_key_name"](value)))

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(st.integers(min_value=-(2**128), max_value=2**128))
    def test_generated_inverse_matches_old_mask_and_mapping_order(self, value):
        self.assertEqual(base.vk_to_key_name(value), LEGACY["vk_to_key_name"](value))
        self.assertEqual(base.vk_to_key_name(value), base.vk_to_key_name(value & 255))

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(st.one_of(st.sampled_from(["ENTER", "F24", "vk_0x41", "VK_-1", "0x41", "65", "070", "?", ""]),
                     st.text(alphabet="ABCxyz019VK_F-+0xé? ", max_size=15)))
    def test_generated_dialog_parser_is_unchanged_at_mocked_os_boundary(self, text):
        with patch.object(ctypes.windll.user32, "VkKeyScanW", side_effect=scan_character):
            self.assertEqual(outcome(lambda: base.key_to_vk(text)),
                             outcome(lambda: LEGACY["key_to_vk"](text)))

    def test_dialog_parser_retains_non_string_and_original_source_contract(self):
        for value in [None, 0, False, [], {}, b"ENTER", CapturedText()]:
            with self.subTest(value=value):
                self.assertEqual(outcome(lambda: base.key_to_vk(value)),
                                 outcome(lambda: LEGACY["key_to_vk"](value)))
        self.assertIsNot(base.key_to_vk, hotkey_bindings.key_to_vk)
        self.assertEqual(outcome(lambda: base.key_to_vk(None))[1], AttributeError)
        self.assertEqual(outcome(lambda: hotkey_bindings.key_to_vk(None))[1], ValueError)
        current = ast.parse(Path(base.__file__).read_text(encoding="utf-8"))
        old = ast.parse(LEGACY_DIALOG_SOURCE)
        find = lambda tree: next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "key_to_vk")
        self.assertEqual(ast.dump(find(current)), ast.dump(find(old)))


class SharedWindowContracts(unittest.TestCase):
    def compare_monitor(self, value, valid, *, root_error=None, predicate_error=None, root_mode="present"):
        def run(function):
            root = Mock()
            root.winfo_id = Mock(side_effect=root_error, return_value=value)
            context = SimpleNamespace() if root_mode == "missing" else SimpleNamespace(root=None if root_mode == "none" else root)
            predicate = Mock(side_effect=predicate_error, return_value=valid)
            LEGACY_HWND["is_window"] = predicate
            with patch.object(helpers, "is_window", predicate):
                result = outcome(lambda: function(context))
            return result, root.winfo_id.call_args_list, predicate.call_args_list
        self.assertEqual(run(helpers.RuntimeHelpersMixin._app_window_hwnd),
                         run(LEGACY_HWND["_resolution_monitor_hwnd"]))

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(st.one_of(st.integers(min_value=-(2**63), max_value=2**63),
                     st.sampled_from(["0", "123", "bad", "", None, False, True])), st.booleans())
    def test_generated_hwnd_result_and_boundary_calls_match_old(self, value, valid):
        self.compare_monitor(value, valid)

    def test_hwnd_absence_and_exact_exception_policy_are_unchanged(self):
        for mode in ["missing", "none"]:
            self.compare_monitor(123, True, root_mode=mode)
        for error in [tk.TclError("destroyed"), ValueError("bad handle"),
                      TypeError("wrong root"), RuntimeError("owner failed")]:
            self.compare_monitor(123, True, root_error=error)
        for error in [ValueError("native failure"), RuntimeError("native failure")]:
            self.compare_monitor(123, True, predicate_error=error)

    def test_shell_resolution_callback_binds_canonical_app_helper(self):
        source = ast.parse((ROOT / "src/macroflow/ui/app/runtime/shell.py").read_text(encoding="utf-8"))
        callbacks = [kw.value for call in ast.walk(source) if isinstance(call, ast.Call)
                     and isinstance(call.func, ast.Name) and call.func.id == "MacroPlayer"
                     for kw in call.keywords if kw.arg == "on_resolution_monitor_request"]
        self.assertEqual(len(callbacks), 1)
        context = object.__new__(helpers.RuntimeHelpersMixin)
        context.root = SimpleNamespace(winfo_id=lambda: "123")
        callback = eval(compile(ast.Expression(callbacks[0]), "real-shell-callback-expression", "eval"), {"self": context})
        self.assertIs(callback.__self__, context)
        self.assertIs(callback.__func__, helpers.RuntimeHelpersMixin._app_window_hwnd)
        with patch.object(helpers, "is_window", return_value=True) as is_window:
            self.assertEqual(callback(), 123)
        is_window.assert_called_once_with(123)

    def test_duplicate_monitor_method_has_no_alias(self):
        self.assertNotIn("_resolution_monitor_hwnd", vars(helpers.RuntimeHelpersMixin))
