"""Pure edge-tab geometry shared by the Tk overlay and the Qt mini window."""
from __future__ import annotations


def hidden_rect(rect: tuple[int, int, int, int], area: dict) -> tuple | None:
    x, y, width, height = rect
    left, top = area['left'], area['top']
    right, bottom = left + area['width'], top + area['height']
    horizontal = -1 if x <= left + 16 else (1 if x + width >= right - 16 else 0)
    vertical = -1 if y <= top + 16 else (1 if y + height >= bottom - 16 else 0)
    if not horizontal and not vertical:
        return None
    w, h = (18, 18) if horizontal and vertical else ((8, 32) if horizontal else (32, 8))
    tx = left if horizontal < 0 else (right - w if horizontal else x + (width - w) // 2)
    ty = top if vertical < 0 else (bottom - h if vertical else y + (height - h) // 2)
    return tx, ty, w, h