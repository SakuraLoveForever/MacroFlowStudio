"""Rem-themed Qt client for MacroFlow (native widgets, no webview)."""
from __future__ import annotations

__all__ = ["run"]


def run(argv=None) -> int:
    from .app import run as run_app

    return run_app(argv)
