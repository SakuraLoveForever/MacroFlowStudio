"""Stored interface font-size choices shared by Studio and code clients."""

FONT_SCALE_KEY = "ui_font_scale"
DEFAULT_FONT_SCALE = 100
FONT_SCALES = range(90, 111, 5)


def normalize_font_scale(percent) -> int:
    return percent if type(percent) is int and percent in FONT_SCALES else DEFAULT_FONT_SCALE
