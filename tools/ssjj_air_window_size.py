"""只读检查大厅 AIR 画面尺寸，并给出入口模板的匹配分数（判断要不要重录模板）。

用法：

    $env:PYTHONPATH = "$PWD/.deps;$PWD/src;$PWD"
    C:/Python313/python.exe -m tools.ssjj_air_window_size
"""
from __future__ import annotations

import ctypes


def main() -> int:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    from macroflow.core.storage import resolve_path
    from macroflow.execution.adventure_entry import AdventureEntry, background_frame, module
    from macroflow.execution.adventure_recovery import _windows_for
    from macroflow.execution.lobby_rewards import lobby_pid
    from macroflow.input.wininput import get_window_info, user32

    pid = lobby_pid()
    if pid is None:
        print("没有找到游戏大厅进程（先开游戏进大厅）")
        return 1
    windows = [w for w in (get_window_info(h) for h in _windows_for({pid}))
               if w and w.class_name == "ApolloRuntimeContentWindow" and user32.IsWindowVisible(w.hwnd)]
    if not windows:
        print("没有可见的 AIR 内容窗口")
        return 1
    surface = max(windows, key=lambda w: w.window_rect[2] * w.window_rect[3])
    width, height = surface.client_size
    print(f"AIR 客户区：{width}×{height}    窗口位置：{surface.window_rect}")
    ok = "2048 宽模板可用" if width >= 2000 else "画面偏小，2048 宽的模板会认不出"
    print(f"缩放判定：{ok}")

    image = background_frame(surface.hwnd, width, height)
    if image is None:
        print("抓帧失败：窗口可能还没画出来")
        return 1
    origin = (surface.window_rect[0], surface.window_rect[1])
    entry = AdventureEntry(template_reference_width=1024)
    trimmed = entry._trim_painted_area(image)
    if trimmed is not None:
        image, offset_x, offset_y = trimmed
        origin = (origin[0] + offset_x, origin[1] + offset_y)
        print(f"裁掉黑边后画面：{image.shape[1]}×{image.shape[0]}    偏移：({offset_x}, {offset_y})")
    frame = (image, origin, surface.hwnd, surface.window_rect)
    for name in ("主线关卡", "板块_冒险模式", "聊天"):
        hit = entry._match(name, frame)
        score = None if hit is None else round(hit["score"], 3)
        state = "命中" if hit else "未命中"
        print(f"{name}: {state} (score={score})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())