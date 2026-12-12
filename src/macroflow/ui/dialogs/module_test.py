"""Read-only, one-shot module recognition with a short result notice."""
from copy import deepcopy
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk

from macroflow.services.module_probe import recognize_module_once
from .base import app_windows, show_floating_notice


def start_module_recognition_test(parent, obj: dict) -> None:
    """Hide application windows while probing; keep recognition off the Tk thread."""
    if getattr(parent, "_recognition_test_running", False):
        return
    parent._recognition_test_running = True
    obj = deepcopy(obj)
    name = str(obj.get("name") or "当前模块")
    windows = []
    grab = parent.grab_current()
    results = SimpleQueue()

    def finish(success, detail):
        for window, state in windows:
            try:
                if window.winfo_exists():
                    window.state(state)
            except tk.TclError:
                pass
        if grab is not None:
            try:
                if grab.winfo_exists():
                    grab.grab_set()
            except tk.TclError:
                pass
        parent._recognition_test_running = False
        if parent.winfo_exists():
            show_floating_notice(parent, "识别测试成功" if success else "识别测试失败",
                                 f"{name}：{detail}", duration_ms=5000)

    def recognize():
        try:
            results.put(recognize_module_once(obj))
        except Exception as exc:
            results.put((False, str(exc)))

    def poll():
        try:
            result = results.get_nowait()
        except Empty:
            parent.after(20, poll)
        else:
            finish(*result)

    def start():
        try:
            Thread(target=recognize, daemon=True, name="ModuleRecognitionTest").start()
        except Exception as exc:
            finish(False, str(exc))
        else:
            poll()

    try:
        if grab is not None:
            grab.grab_release()
        for window in app_windows(parent):
            state = str(window.state())
            if state in ("normal", "zoomed"):
                windows.append((window, state))
                window.withdraw()
        parent.after(100, start)
    except Exception as exc:
        finish(False, str(exc))
