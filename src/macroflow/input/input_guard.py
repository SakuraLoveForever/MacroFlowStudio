from __future__ import annotations

import ctypes
import queue
import threading
import time
from ctypes import wintypes
from typing import Callable

from macroflow.input import wininput
from macroflow.input.wininput import MACROFLOW_INPUT_TAG


user32 = ctypes.windll.user32

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0
WM_QUIT = 0x0012
WM_MACROFLOW_INPUT = 0x8001
WM_MACROFLOW_BLOCK = 0x8002
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
VK_XBUTTON1 = 0x05
VK_XBUTTON2 = 0x06
VK_ESCAPE = 0x1B
VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79
VK_F12 = 0x7B
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x00000001

# Software hotkeys that keyboard capture must never claim.
RESERVED_HOTKEY_VKS = {VK_F6, VK_F7, VK_F8, VK_F9, VK_F10, VK_F12}


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", wintypes.WPARAM),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HANDLE
user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.BlockInput.argtypes = [wintypes.BOOL]
user32.BlockInput.restype = wintypes.BOOL


def should_block_keyboard(vk_code: int, flags: int, extra_info: int = 0) -> bool:
    """Allow physical F12 and MacroFlow packets; block every other source."""
    if int(vk_code) == VK_F12 and not (int(flags) & LLKHF_INJECTED):
        return False
    return not (
        int(flags) & LLKHF_INJECTED
        and int(extra_info) == MACROFLOW_INPUT_TAG
    )


def should_block_mouse(flags: int, extra_info: int = 0) -> bool:
    """Only allow mouse packets explicitly tagged by MacroFlow playback."""
    return not (
        int(flags) & LLMHF_INJECTED
        and int(extra_info) == MACROFLOW_INPUT_TAG
    )


class FocusInputGuard:
    """Block physical input globally while keeping an F12 emergency callback."""

    def __init__(self, on_f12: Callable[[], None] | None = None,
                 on_hotkey: Callable[[int], None] | None = None):
        self._on_f12 = on_f12
        # 快捷键回调（虚键码）：专注模式下实体输入被整体锁定，普通监听器
        # 可能收不到被拦截的按键，这里在钩子线程里识别 F8 和绑定键。
        self._on_hotkey = on_hotkey
        self._hotkey_vks: frozenset[int] = frozenset()
        self._hotkeys_on_release: frozenset[int] = frozenset()
        self._hotkey_down: set[int] = set()
        self.active = False
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._keyboard_hook = None
        self._mouse_hook = None
        self._keyboard_proc = None
        self._mouse_proc = None
        self._error: Exception | None = None
        self._f12_down = False
        self._system_blocked = False
        self._input_requests: queue.Queue = queue.Queue()
        self._block_requests: queue.Queue = queue.Queue()
        # 发送方入队前执行的回调；窗口操作不能阻塞持有输入锁的钩子线程。
        self._before_input: Callable[[], None] | None = None
        # 会话号：每次 start() 递增。正在退出的旧线程据此判断自己是否还是
        # “当前会话”，避免它的 finally 拆掉新会话刚装好的输入分发器。
        self._session = 0

    def start(self, timeout: float = 2.0) -> bool:
        if self.active:
            return True
        deadline = time.monotonic() + max(0.5, float(timeout))
        while self._thread is not None and self._thread.is_alive():
            # 上一次会话的钩子线程可能还在退出（解钩 + BlockInput(False)）。
            # 不能并行启动第二个线程（旧线程的 finally 会拆掉新会话的状态），
            # 但也不能直接判失败：上一次执行刚结束就再执行一次是常规操作，
            # 直接返回 False 会让这次执行被整个取消（日志里是「无法启动专注
            # 模式，已取消执行以避免误触」，表现就是按了执行/快捷键没反应）。
            if threading.current_thread() is not self._thread:
                self._thread.join(0.05)
            if time.monotonic() >= deadline:
                return False
            if not self._thread.is_alive():
                break
        self._ready.clear()
        self._error = None
        self._session += 1
        self._thread = threading.Thread(target=self._run, name="MacroFlowFocusGuard", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            return False
        return self.active and self._error is None

    def block(self) -> bool:
        return self.active and self._system_blocked

    def unblock(self) -> bool:
        self._stop_hooks()
        return not self._system_blocked

    def set_paused(self, paused: bool) -> bool:
        """Toggle BlockInput on its owner thread, keeping F8/F12 hooks alive."""
        if not self.active or not self._thread_id:
            return False
        request = {"blocked": not paused, "done": threading.Event(), "ok": False}
        self._block_requests.put(request)
        if not user32.PostThreadMessageW(self._thread_id, WM_MACROFLOW_BLOCK, 0, 0):
            request["done"].set()
            return False
        if not request["done"].wait(2.0):
            request["done"].set()
            return False
        return bool(request["ok"])

    def stop(self) -> None:
        self._stop_hooks()

    def set_hotkeys(self, vks: set[int], *, on_release=()) -> None:
        """Update the observed hotkeys, optionally firing selected keys on release."""
        self._hotkeys_on_release = frozenset(on_release)
        self._hotkey_vks = frozenset(int(vk) for vk in vks if int(vk) > 0)
        # 绑定集合变化时清空按下状态：上次会话若漏收 keyup（如专注模式在
        # 按键按住期间结束），残留状态会让该键此后一直被视为"按住"而不触发。
        self._hotkey_down.clear()

    def _fire_hotkey(self, vk: int) -> None:
        if self._on_hotkey is None:
            return
        try:
            self._on_hotkey(int(vk))
        except Exception:
            pass

    def release(self) -> None:
        """Stop the hooks from any thread."""
        self._stop_hooks()

    def _stop_hooks(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(1.0)
        self.active = False
        if thread is not None and thread.is_alive():
            # 钩子线程没在超时内退出（可能仍卡在 SetWindowsHookExW / BlockInput）：
            # 保留线程与消息队列标识，让后续 stop()/release() 仍能再发 WM_QUIT
            # 解锁；否则唯一的解锁入口会随 _thread_id 一起丢掉，只能杀进程。
            return
        self._thread = None
        self._thread_id = 0
        # 线程确实已经退出：它的 finally 已经跑完（钩子已解、BlockInput 已
        # 解除），此时清掉分发器不会和新会话抢。
        wininput.set_input_dispatcher(None)

    def _before_input_here(self) -> None:
        """Run the registered focus check; its failure never blocks the packet."""
        callback = self._before_input
        if callback is None:
            return
        try:
            callback()
        except Exception:
            pass

    def set_before_input(self, callback: Callable[[], None] | None) -> None:
        """Register a focus check executed by the sender before queueing input."""
        self._before_input = callback

    def _dispatch_input(self, input_obj) -> None:
        """Execute an input packet on the thread that owns BlockInput."""
        # 先把「这一包能不能发」判掉再切前台：守卫已经停了还先跑回调，会把
        # 用户当前的前台窗口抢走，随后才抛错。
        if threading.current_thread() is self._thread:
            self._before_input_here()
            self._send_input_here(input_obj)
            return
        if not self.active or not self._thread_id:
            raise RuntimeError("强制专注输入线程未运行。")
        self._before_input_here()
        done = threading.Event()
        request = {"input": input_obj, "done": done, "error": None}
        self._input_requests.put(request)
        if not user32.PostThreadMessageW(self._thread_id, WM_MACROFLOW_INPUT, 0, 0):
            request["error"] = RuntimeError("无法向专注模式输入线程发送回放动作。")
            done.set()
        while not done.wait(0.1):
            if not self.active:
                raise RuntimeError("强制专注模式已停止，回放动作未发送。")
        if request["error"] is not None:
            raise request["error"]

    def _drain_input_requests(self) -> None:
        while True:
            try:
                request = self._input_requests.get_nowait()
            except queue.Empty:
                return
            if request["done"].is_set():
                # PostThreadMessageW 失败时已把错误交给调用方，这一包不能再注入。
                continue
            try:
                self._send_input_here(request["input"])
            except Exception as exc:
                request["error"] = exc
            finally:
                request["done"].set()

    def _send_input_here(self, input_obj) -> None:
        """Only inject input here; never run game/window callbacks on the owner."""
        wininput._send_input_direct(input_obj)

    def _release_dispatcher(self, session: int) -> None:
        """退出时撤销输入分发器——只撤自己这一会话装的那个。

        本线程退出期间新会话可能已经启动并装好了自己的分发器，这里再清一次
        会让新会话的输入全部走直发（BlockInput 仍由本线程持有 → 游戏收不到）。
        """
        if self._session == session:
            wininput.set_input_dispatcher(None)

    def _fail_input_requests(self) -> None:
        while True:
            try:
                request = self._input_requests.get_nowait()
            except queue.Empty:
                return
            request["error"] = RuntimeError("强制专注模式已停止，回放动作未发送。")
            request["done"].set()

    def _drain_block_requests(self) -> None:
        while True:
            try:
                request = self._block_requests.get_nowait()
            except queue.Empty:
                return
            if request["done"].is_set():
                continue
            blocked = bool(request["blocked"])
            if blocked == self._system_blocked or user32.BlockInput(blocked):
                self._system_blocked = blocked
                request["ok"] = True
            request["done"].set()

    def _run(self) -> None:
        session = self._session
        self._hotkey_down.clear()
        self._thread_id = int(ctypes.windll.kernel32.GetCurrentThreadId())

        @HOOKPROC
        def keyboard_proc(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                message = int(wparam)
                vk = int(data.vkCode)
                if not (int(data.flags) & LLKHF_INJECTED) \
                        and vk in self._hotkey_vks:
                    # 快捷键只触发一次：按住自动重复的 keydown 不再触发。
                    if message in (WM_KEYDOWN, WM_SYSKEYDOWN) and vk not in self._hotkey_down:
                        self._hotkey_down.add(vk)
                        if vk not in self._hotkeys_on_release:
                            self._fire_hotkey(vk)
                    elif message in (WM_KEYUP, WM_SYSKEYUP) and vk in self._hotkey_down:
                        self._hotkey_down.discard(vk)
                        if vk in self._hotkeys_on_release:
                            self._fire_hotkey(vk)
                if vk == VK_F12 and not (int(data.flags) & LLKHF_INJECTED):
                    if message in (WM_KEYDOWN, WM_SYSKEYDOWN) and not self._f12_down:
                        self._f12_down = True
                        # The UI stop callback is queued and may be delayed by a
                        # hung window operation. Unlock on the owner immediately.
                        if self._system_blocked and user32.BlockInput(False):
                            self._system_blocked = False
                        if self._on_f12:
                            try:
                                self._on_f12()
                            except Exception:
                                pass
                    elif message in (WM_KEYUP, WM_SYSKEYUP):
                        self._f12_down = False
                if self._system_blocked and should_block_keyboard(data.vkCode, data.flags, data.dwExtraInfo):
                    return 1
                if not self._system_blocked and vk in self._hotkey_vks \
                        and not (int(data.flags) & LLKHF_INJECTED):
                    return 1
            return user32.CallNextHookEx(self._keyboard_hook, code, wparam, lparam)

        @HOOKPROC
        def mouse_proc(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                button = int(data.mouseData) >> 16
                vk = {1: VK_XBUTTON1, 2: VK_XBUTTON2}.get(button)
                if vk in self._hotkey_vks and not (int(data.flags) & LLMHF_INJECTED):
                    message = int(wparam)
                    if message == WM_XBUTTONDOWN and vk not in self._hotkey_down:
                        self._hotkey_down.add(vk)
                        self._fire_hotkey(vk)
                    elif message == WM_XBUTTONUP:
                        self._hotkey_down.discard(vk)
                    if message in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                        return 1
                if self._system_blocked and should_block_mouse(data.flags, data.dwExtraInfo):
                    return 1
            return user32.CallNextHookEx(self._mouse_hook, code, wparam, lparam)

        self._keyboard_proc = keyboard_proc
        self._mouse_proc = mouse_proc
        try:
            self._keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, keyboard_proc, None, 0)
            self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_proc, None, 0)
            if not self._keyboard_hook or not self._mouse_hook:
                raise ctypes.WinError()
            # Low-level hooks can lock ordinary desktop input, but games may
            # read Raw Input/DirectInput directly. BlockInput is required to
            # suppress those physical device events as well. It only permits
            # SendInput from its owner thread, so all MacroFlow packets are
            # dispatched back to this same message-pump thread.
            if not user32.BlockInput(True):
                raise ctypes.WinError()
            self._system_blocked = True
            wininput.set_input_dispatcher(self._dispatch_input)
            self.active = True
            self._ready.set()
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if int(message.message) == WM_MACROFLOW_INPUT:
                    self._drain_input_requests()
                elif int(message.message) == WM_MACROFLOW_BLOCK:
                    self._drain_block_requests()
        except Exception as exc:
            self._error = exc
            self._ready.set()
        finally:
            self._release_dispatcher(session)
            self._fail_input_requests()
            while not self._block_requests.empty():
                request = self._block_requests.get_nowait()
                request["done"].set()
            if self._system_blocked:
                user32.BlockInput(False)
                self._system_blocked = False
            if self._keyboard_hook:
                user32.UnhookWindowsHookEx(self._keyboard_hook)
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
            self._keyboard_hook = self._mouse_hook = None
            self.active = False


class KeyCapturer:
    """Capture the next physical key press via a low-level keyboard hook.

    The hook consumes the key-down event so it never reaches other windows.
    Esc cancels by default, or is captured when ``allow_escape`` is true.
    F8 / F9 / F10 / F12 (software hotkeys) and injected keys pass through untouched.
    Callbacks fire on the hook thread; callers marshal them back to the UI
    thread (e.g. widget.after).
    """

    def __init__(
        self,
        on_key: Callable[[int], None],
        on_cancel: Callable[[], None] | None = None,
        allow_escape: bool = False,
        allow_reserved: bool = False,
    ):
        self._on_key = on_key
        self._on_cancel = on_cancel
        self._allow_escape = bool(allow_escape)
        self._allow_reserved = bool(allow_reserved)
        self.active = False
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._keyboard_hook = None
        self._keyboard_proc = None
        self._error: Exception | None = None

    def start(self, timeout: float = 2.0) -> bool:
        if self.active:
            return True
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, name="MacroFlowKeyCapturer", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            return False
        return self.active and self._error is None

    def stop(self) -> None:
        """Stop the hook from any thread."""
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(1.0)
        self.active = False
        self._thread = None
        self._thread_id = 0

    def _run(self) -> None:
        self._thread_id = int(ctypes.windll.kernel32.GetCurrentThreadId())

        @HOOKPROC
        def keyboard_proc(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(data.vkCode)
                if int(wparam) in (WM_KEYDOWN, WM_SYSKEYDOWN) and not (int(data.flags) & LLKHF_INJECTED):
                    if vk == VK_ESCAPE and not self._allow_escape:
                        if self._on_cancel:
                            try:
                                self._on_cancel()
                            except Exception:
                                pass
                        user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                        return 1
                    if vk != VK_F12 and (self._allow_reserved or vk not in RESERVED_HOTKEY_VKS):
                        if self._on_key:
                            try:
                                self._on_key(vk)
                            except Exception:
                                pass
                        user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                        return 1
                # Reserved hotkeys / injected keys: let them through.
            return user32.CallNextHookEx(self._keyboard_hook, code, wparam, lparam)

        self._keyboard_proc = keyboard_proc
        try:
            self._keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, keyboard_proc, None, 0)
            if not self._keyboard_hook:
                raise ctypes.WinError()
            self.active = True
            self._ready.set()
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                pass
        except Exception as exc:
            self._error = exc
            self._ready.set()
        finally:
            if self._keyboard_hook:
                user32.UnhookWindowsHookEx(self._keyboard_hook)
            self._keyboard_hook = None
            self.active = False


class MouseCapturer:
    """Capture the next physical left, right, or middle mouse button press.

    The mouse button-down event is consumed so it cannot click the underlying
    window. Esc cancels through a companion low-level keyboard hook; injected
    mouse and keyboard events pass through untouched.
    """

    _BUTTON_MESSAGES = {
        WM_LBUTTONDOWN: "left",
        WM_RBUTTONDOWN: "right",
        WM_MBUTTONDOWN: "middle",
    }

    def __init__(self, on_button: Callable[[str], None], on_cancel: Callable[[], None] | None = None):
        self._on_button = on_button
        self._on_cancel = on_cancel
        self.active = False
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._mouse_hook = None
        self._keyboard_hook = None
        self._mouse_proc = None
        self._keyboard_proc = None
        self._error: Exception | None = None

    def start(self, timeout: float = 2.0) -> bool:
        if self.active:
            return True
        self._ready.clear()
        self._error = None
        self._thread = threading.Thread(
            target=self._run, name="MacroFlowMouseCapturer", daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout):
            return False
        return self.active and self._error is None

    def stop(self) -> None:
        """Stop both low-level hooks from any thread."""
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(1.0)
        self.active = False
        self._thread = None
        self._thread_id = 0

    def _run(self) -> None:
        self._thread_id = int(ctypes.windll.kernel32.GetCurrentThreadId())

        @HOOKPROC
        def keyboard_proc(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if (
                    int(wparam) in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    and int(data.vkCode) == VK_ESCAPE
                    and not (int(data.flags) & LLKHF_INJECTED)
                ):
                    if self._on_cancel:
                        try:
                            self._on_cancel()
                        except Exception:
                            pass
                    user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                    return 1
            return user32.CallNextHookEx(self._keyboard_hook, code, wparam, lparam)

        @HOOKPROC
        def mouse_proc(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (int(data.flags) & LLMHF_INJECTED):
                    button = self._BUTTON_MESSAGES.get(int(wparam))
                    if button:
                        if self._on_button:
                            try:
                                self._on_button(button)
                            except Exception:
                                pass
                        user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                        return 1
            return user32.CallNextHookEx(self._mouse_hook, code, wparam, lparam)

        self._keyboard_proc = keyboard_proc
        self._mouse_proc = mouse_proc
        try:
            self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, mouse_proc, None, 0)
            self._keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, keyboard_proc, None, 0)
            if not self._mouse_hook or not self._keyboard_hook:
                raise ctypes.WinError()
            self.active = True
            self._ready.set()
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                pass
        except Exception as exc:
            self._error = exc
            self._ready.set()
        finally:
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
            if self._keyboard_hook:
                user32.UnhookWindowsHookEx(self._keyboard_hook)
            self._mouse_hook = self._keyboard_hook = None
            self.active = False


class InputCapturer:
    """Capture the next physical keyboard key or mouse button press.

    Keyboard and mouse hooks share one message-loop thread so a single
    capture session can accept either kind of input. The first non-injected
    supported event wins and is reported as ``(kind, value)`` where kind is
    ``"key"`` or ``"mouse"``.
    """

    _BUTTON_MESSAGES = MouseCapturer._BUTTON_MESSAGES

    def __init__(
        self,
        on_input: Callable[[str, int | str], None],
        on_cancel: Callable[[], None] | None = None,
    ):
        self._on_input = on_input
        self._on_cancel = on_cancel
        self.active = False
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._keyboard_hook = None
        self._mouse_hook = None
        self._keyboard_proc = None
        self._mouse_proc = None
        self._error: Exception | None = None
        self._event_lock = threading.Lock()
        self._event_claimed = False

    def start(self, timeout: float = 2.0) -> bool:
        if self.active:
            return True
        self._ready.clear()
        self._error = None
        self._event_claimed = False
        self._thread = threading.Thread(
            target=self._run, name="MacroFlowInputCapturer", daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(timeout):
            return False
        return self.active and self._error is None

    def stop(self) -> None:
        """Stop both low-level hooks from any thread."""
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(1.0)
        self.active = False
        self._thread = None
        self._thread_id = 0

    def _claim_event(self) -> bool:
        with self._event_lock:
            if self._event_claimed:
                return False
            self._event_claimed = True
            return True

    def _run(self) -> None:
        self._thread_id = int(ctypes.windll.kernel32.GetCurrentThreadId())

        @HOOKPROC
        def keyboard_proc(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(data.vkCode)
                if int(wparam) in (WM_KEYDOWN, WM_SYSKEYDOWN) and not (
                    int(data.flags) & LLKHF_INJECTED
                ):
                    if vk == VK_ESCAPE:
                        if self._claim_event():
                            if self._on_cancel:
                                try:
                                    self._on_cancel()
                                except Exception:
                                    pass
                            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                            return 1
                    elif vk not in RESERVED_HOTKEY_VKS and self._claim_event():
                        try:
                            self._on_input("key", vk)
                        except Exception:
                            pass
                        user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                        return 1
            return user32.CallNextHookEx(self._keyboard_hook, code, wparam, lparam)

        @HOOKPROC
        def mouse_proc(code, wparam, lparam):
            if code == HC_ACTION:
                data = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (int(data.flags) & LLMHF_INJECTED):
                    button = self._BUTTON_MESSAGES.get(int(wparam))
                    if button and self._claim_event():
                        try:
                            self._on_input("mouse", button)
                        except Exception:
                            pass
                        user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                        return 1
            return user32.CallNextHookEx(self._mouse_hook, code, wparam, lparam)

        self._keyboard_proc = keyboard_proc
        self._mouse_proc = mouse_proc
        try:
            self._keyboard_hook = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, keyboard_proc, None, 0,
            )
            self._mouse_hook = user32.SetWindowsHookExW(
                WH_MOUSE_LL, mouse_proc, None, 0,
            )
            if not self._keyboard_hook or not self._mouse_hook:
                raise ctypes.WinError()
            self.active = True
            self._ready.set()
            message = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                pass
        except Exception as exc:
            self._error = exc
            self._ready.set()
        finally:
            if self._keyboard_hook:
                user32.UnhookWindowsHookEx(self._keyboard_hook)
            if self._mouse_hook:
                user32.UnhookWindowsHookEx(self._mouse_hook)
            self._keyboard_hook = self._mouse_hook = None
            self.active = False
