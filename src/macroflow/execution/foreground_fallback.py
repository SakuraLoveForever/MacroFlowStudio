"""Foreground fallback for an unpressed background click that timed out."""
from __future__ import annotations


def foreground_click_surface(hwnd, local, stopped, *, hold_ms=50, expected_identity=None,
                             valid_source=None, valid_release=None) -> bool:
    """Bring the target window forward and send a real left click.

    Only call this when no button press was attempted in the background path,
    so retrying in the foreground cannot duplicate a click. Returns True when
    the foreground press/release was dispatched; callers still confirm the UI.
    """
    from macroflow.input import wininput
    from macroflow.input.game_window_focus import window_identity
    from macroflow.input.wininput import get_window_info
    import win32gui

    def still_ours(*, release=False):
        if stopped.is_set() or not wininput.is_window(hwnd):
            return False
        if valid_release is not None and not valid_release():
            return False
        if expected_identity is not None and window_identity(hwnd) != expected_identity:
            return False
        if get_window_info(hwnd) is None:
            return False
        return bool(release or valid_source is None or valid_source())

    if not still_ours():
        return False
    pressed = False
    try:
        root = int(win32gui.GetAncestor(hwnd, 2) or hwnd)
        activated = wininput.activate_window(root) or wininput.activate_window(hwnd)
        if not activated and not wininput.is_window_process_foreground(hwnd):
            return False
        if not still_ours():
            return False
        x, y = win32gui.ClientToScreen(hwnd, (int(local[0]), int(local[1])))
        wininput.set_cursor_pos(int(x), int(y))
        wininput.send_move_absolute(int(x), int(y))
        stopped.wait(0.03)
        if not still_ours():
            return False
        wininput.send_button("left", True)
        pressed = True
        stopped.wait(max(0.0, int(hold_ms) / 1000.0))
        wininput.send_button("left", False)
        pressed = False
        return not stopped.is_set()
    except Exception:
        return False
    finally:
        if pressed:
            try:
                wininput.send_button("left", False)
            except Exception:
                pass
