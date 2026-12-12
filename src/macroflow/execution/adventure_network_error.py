"""Recognize game error and loading messages in offscreen frames."""
from functools import lru_cache
from pathlib import Path
import re

import cv2

from macroflow.core.image_match import find_template_in_image, load_image
from macroflow.core.ocr import recognize_image

PROMPT = Path(__file__).parents[1] / 'ui/assets/game/adventure_network_prompt.png'
RESOURCE_LOADING_LABEL = PROMPT.with_name('resource_loading_label.png')
NETWORK_ERROR_SECONDS = 3


def network_popup_visible(image):
    # The header locates the dialog independently of the focus/click overlay.
    # OCR only the message line, so the overlay's instruction cannot trigger it.
    for scale in dict.fromkeys((1.0, image.shape[1] / 1920)):
        hit = find_template_in_image(PROMPT, image, .75, scale=scale)
        if hit is None:
            continue
        x, y = hit['x'], hit['y']
        left, top = x + round(18 * scale), y + round(74 * scale)
        right, bottom = left + round(362 * scale), top + round(24 * scale)
        if right > image.shape[1] or bottom > image.shape[0]:
            continue
        line = image[top:bottom, left:right]
        line = cv2.resize(line, (round(line.shape[1] * 32 / line.shape[0]), 32),
                          interpolation=cv2.INTER_CUBIC)
        text = ''.join(recognize_image(line).split())
        # At small scales OCR can omit/misread 连 under the game's focus overlay.
        if re.search(r'网络.{0,3}不稳定', text):
            return True
    return False


def loading_shell_visible(image):
    """Read the fixed status line in the AIR loading banner."""
    height, width = image.shape[:2]
    # The notice below the black status line can overlap OCR if the crop is taller.
    top, bottom = round(613 * height / 650), round(628 * height / 650)
    left, right = round(469 * width / 1024), round(560 * width / 1024)
    line = image[top:bottom, left:right]
    if not line.size:
        return False
    scaled = cv2.resize(line, (round(line.shape[1] * 30 / line.shape[0]), 30),
                        interpolation=cv2.INTER_CUBIC)
    return '玩命加载中' in ''.join(recognize_image(scaled).split())


@lru_cache(maxsize=16)
def _resource_loading_template(scale):
    label = load_image(RESOURCE_LOADING_LABEL)
    if label is None:
        return None
    gray = cv2.cvtColor(label, cv2.COLOR_BGR2GRAY)
    interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    scaled = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=interpolation)
    return cv2.GaussianBlur(scaled, (0, 0), .9)


def resource_loading_visible(image):
    """Match the fixed text of 正在加载资源, excluding its animated dots."""
    if image is None or not getattr(image, 'size', 0):
        return False
    height, width = image.shape[:2]
    crop = image[height // 5:height * 3 // 5, width // 3:width * 2 // 3]
    if not crop.size:
        return False
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    # A subpixel shift in the 12px glyphs can dominate at small viewport scales.
    search = cv2.GaussianBlur(gray, (0, 0), .9)
    for scale in dict.fromkeys((1.0, width / 1920, height / 1080, .5, 2 / 3, .75, 1.25, 1.5, 2.0)):
        if scale < .5:
            continue
        template = _resource_loading_template(scale)
        if template is None:
            return False
        if template.shape[0] <= search.shape[0] and template.shape[1] <= search.shape[1]:
            match = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
            if cv2.minMaxLoc(match)[1] >= .84:
                return True
    return False
