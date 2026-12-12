"""Non-activating edge tab for the execution overlay, driven by Tk's event loop."""
from __future__ import annotations

import time
import tkinter as tk

from macroflow.input.wininput import get_cursor_pos, move_window_no_activate
from macroflow.input.wininput import set_rounded_window
from macroflow.ui.edge_geometry import hidden_rect  # noqa: F401 - re-exported for Tk callers


def _near(pointer: tuple, rect: tuple, margin: int = 0) -> bool:
    px, py = pointer
    x, y, w, h = rect
    return x - margin <= px < x + w + margin and y - margin <= py < y + h + margin


class EdgeHide:
    def __init__(self, window, body):
        self.window, self.body = window, body
        self.badge = tk.Label(window, text='●', bg='#278569', fg='white',
                              borderwidth=0, padx=0, pady=0, font=('Segoe UI', -10))
        self.anchor = self.tab = self.current = None
        self.hidden = self.dragging = self.closed = False
        self.transition = None
        self.away_since = None
        self.after_id = window.after(50, self._tick)

    def set_anchor(self, rect, area):
        tab = hidden_rect(rect, area)
        if (rect, tab) == (self.anchor, self.tab):
            return
        self.anchor, self.tab = rect, tab
        self.hidden = False
        self.transition = None
        self.away_since = time.perf_counter()
        self._content(True)
        self._place(rect)
        set_rounded_window(self.window.winfo_id(), 10)

    def _content(self, expanded):
        if expanded:
            self.badge.place_forget()
            self.body.pack(fill='both', expand=True)
        else:
            self.body.pack_forget()
            self.badge.place(x=0, y=0, relwidth=1, relheight=1)

    def _place(self, rect):
        self.current = rect
        move_window_no_activate(self.window.winfo_id(), rect[0], rect[1], size=rect[2:])

    def _animate(self, hidden, now):
        self.hidden = hidden
        if not hidden:
            self._content(True)
        self.transition = (now, self.current, self.tab if hidden else self.anchor)

    def _tick(self):
        self.after_id = None
        if self.closed or not self.window.winfo_exists():
            return
        now = time.perf_counter()
        if self.anchor is not None and not self.dragging:
            pointer = get_cursor_pos()
            if self.tab is not None:
                if self.hidden:
                    if _near(pointer, self.tab, 12) or _near(pointer, self.current):
                        self.away_since = None
                        self._animate(False, now)
                elif _near(pointer, self.anchor, 12) or _near(pointer, self.tab, 12):
                    self.away_since = None
                elif self.away_since is None:
                    self.away_since = now
                elif now - self.away_since >= .65:
                    self._animate(True, now)
            if self.transition:
                started, source, target = self.transition
                progress = min(1.0, (now - started) / .22)
                eased = 1 - (1 - progress) ** 3
                self._place(tuple(round(a + (b - a) * eased) for a, b in zip(source, target)))
                if progress >= 1:
                    self.transition = None
                    self._content(not self.hidden)
        self.after_id = self.window.after(16 if self.transition else 50, self._tick)

    def begin_drag(self):
        self.dragging = True
        self.transition = None
        self.hidden = False
        self._content(True)
        if self.anchor:
            self._place(self.anchor)

    def end_drag(self):
        self.dragging = False
        self.away_since = None

    def close(self):
        self.closed = True
        if self.after_id is not None:
            self.window.after_cancel(self.after_id)
            self.after_id = None
