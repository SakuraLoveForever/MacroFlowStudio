"""One-shot row-list recognition diagnostics (never clicks).

The Tk client exposed a "test recognition" pass over every configured row of
a row-list action: it captures one frame, evaluates both conditions per row,
and opens a result window with the annotated screenshot.  Qt uses the player
method unchanged; this module owns the headless plumbing.
"""
from __future__ import annotations

import threading
from typing import Callable


def run_row_list_diagnostic(
    action: dict,
    *,
    hwnd: int | None = None,
    image_path: str | None = None,
    result_sink: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
) -> dict:
    """Scan every row once for the given action; returns the diagnostic dict."""
    from macroflow.execution.player import MacroPlayer

    player = MacroPlayer()
    original_wait = player.on_ocr_engine_wait

    def wait_for_engine() -> bool:
        if cancel is not None and cancel.is_set():
            return False
        return bool(original_wait()) if original_wait is not None else True

    player.on_ocr_engine_wait = wait_for_engine
    try:
        return player._diagnose_row_list_condition_click(
            action, hwnd, result_sink=result_sink,
            image_path=str(image_path or "") or None,
        )
    finally:
        player.on_ocr_engine_wait = original_wait
