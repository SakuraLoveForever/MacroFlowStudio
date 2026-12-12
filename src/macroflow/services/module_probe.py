"""One-shot, read-only module recognition from the desktop or a saved image."""
from __future__ import annotations

from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event

from macroflow.core.storage import resolve_path


def normalize_region(raw: object) -> tuple[int, int, int, int] | None:
    if not raw:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise ValueError("识别区域需要 x,y,w,h 四个整数。")
    try:
        region = tuple(int(value) for value in raw)
    except (OverflowError, TypeError, ValueError):
        raise ValueError("识别区域需要 x,y,w,h 四个整数。") from None
    if region[2] <= 0 or region[3] <= 0:
        raise ValueError("识别区域的宽高必须大于 0。")
    return region  # type: ignore[return-value]


def recognize_module_once(obj: dict, *, image_path: str | Path | None = None,
                          cancel: Event | None = None) -> tuple[bool, str]:
    """Observe the primary target, using image-local coordinates for a saved screenshot."""
    if cancel is not None and cancel.is_set():
        raise CancelledError
    mode = obj.get("recognize") or "image"
    if obj.get("module_kind") == "action" or obj.get("category") == "special" or obj.get("pure_action") or mode == "none":
        return False, "该模块无需识别，仅包含动作。"
    if mode == "process":
        if image_path is not None:
            raise ValueError("进程识别不支持已保存的截图。")
        name = str(obj.get("process_name", "")).strip().lower()
        if not name:
            raise ValueError("请先设置进程名。")
        from macroflow.execution.player import running_process_names

        present = name in running_process_names()
        return present, f"进程 {name} {'存在' if present else '不存在'}。"
    region = normalize_region(obj.get("region") or [])
    if mode == "number" and region is None:
        raise ValueError("读取数字需要指定识别区域。")
    if mode not in ("image", "text", "number"):
        raise ValueError(f"未知识别方式：{mode}")
    crop = None
    if image_path is not None:
        from macroflow.core.image_match import crop_image_region, load_image

        screen = load_image(image_path)
        if screen is None:
            raise ValueError(f"无法读取截图：{image_path}")
        crop = crop_image_region(screen, (0, 0), region)
        if crop is None:
            raise ValueError("识别区域不在当前截图内。")
    capture_options = {'cancel': cancel} if cancel is not None else {}
    if mode in {"text", "number"}:
        from macroflow.core.ocr import (
            extract_ocr_integer, find_expected_match, matches_expected,
            recognize_image_with_boxes, recognize_region_with_boxes,
        )

        text, boxes = (recognize_region_with_boxes(region, **capture_options) if crop is None
                       else recognize_image_with_boxes(*crop))
        if mode == "number":
            number, _ = extract_ocr_integer(text, boxes)
            return number is not None, f"读取数字：{number}" if number is not None else "未识别到数字。"
        expected, match_mode = str(obj.get("expected_text", "")), obj.get("match_mode", "contains")
        present = matches_expected(text, expected, match_mode) or find_expected_match(boxes, expected, match_mode) is not None
        return present, f"识别文字：{text or '（空）'}"
    template = str(obj.get("template", "")).strip()
    if not template:
        raise ValueError("请先选择模板图片。")
    try:
        threshold = float(obj.get("threshold", 0.85))
    except (OverflowError, TypeError, ValueError):
        raise ValueError("相似度必须是 0.1 到 1.0 之间的数字。") from None
    if not 0.1 <= threshold <= 1:
        raise ValueError("相似度必须在 0.1 到 1.0 之间。")
    path = resolve_path(template)
    if crop is None:
        from macroflow.core.image_match import find_template

        match = find_template(path, threshold, region, **capture_options)
    else:
        from macroflow.core.image_match import find_template_in_image

        screen, origin = crop
        match = find_template_in_image(path, screen, threshold, origin)
    return match is not None, "已识别到模板图片。" if match is not None else "未识别到模板图片。"
