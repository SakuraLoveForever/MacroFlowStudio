"""Run the live OCR matcher against an explicitly supplied local image."""
from __future__ import annotations

from macroflow.core import image_match, ocr
from macroflow.core.run_diagnostics import run_step


def _validate_match_mode(match_mode):
    if match_mode not in ('contains', 'equals'):
        raise ValueError('文字匹配方式必须是 contains 或 equals。')


def _load_image(image_path):
    frame = image_match.load_image(image_path)
    if frame is None:
        raise FileNotFoundError(f'无法读取图片：{image_path}')
    return frame


def _crop_region(frame, region):
    if (not isinstance(region, (list, tuple)) or len(region) != 4
            or any(type(value) is not int for value in region)
            or region[2] <= 0 or region[3] <= 0):
        raise ValueError('识别区域需要四个整数，宽度和高度必须大于 0。')

    crop = image_match.crop_image_region(frame, (0, 0), region)
    if crop is None or crop[0].shape[:2] != (region[3], region[2]):
        raise ValueError('识别区域必须完整位于图片内。')
    return crop


def replay_ocr(image_path, *, region=None, expected='', match_mode='contains', on_step=None):
    """Return text, boxes in image coordinates, and the live match decision."""
    run_step(on_step, 'validate_options', _validate_match_mode, match_mode)
    frame = run_step(on_step, 'load_image', _load_image, image_path)
    origin = (0, 0)
    if region is not None:
        frame, origin = run_step(on_step, 'crop_region', _crop_region, frame, region)
    text, boxes = run_step(on_step, 'recognize', ocr.recognize_image_with_boxes, frame, origin)
    matched = run_step(on_step, 'match_text', ocr.matches_expected, text, expected, match_mode)
    return {'text': text, 'matched': matched, 'boxes': boxes}
