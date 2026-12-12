"""Recognize only the supplied native Flash crash page, offscreen."""
from pathlib import Path

from macroflow.core.image_match import find_template_in_image

ASSETS = Path(__file__).parents[1] / 'ui/assets/game'


def flash_crash_visible(image):
    if image is None or not getattr(image, 'size', 0):
        return False
    # Fixed crops from the user-supplied 2516x1608 screenshot. The visible
    # game content is 2090 pixels wide; capture can include or exclude its host.
    scales = dict.fromkeys((image.shape[1] / 2516, image.shape[1] / 2090,
                           image.shape[0] / 1608, 1.0))
    for scale in scales:
        header = find_template_in_image(ASSETS / 'flash_crash_header.png', image, .88, scale=scale)
        if header is None:
            continue
        # The retry button is 292px right and 948px below this header crop.
        # Restrict the second match to that geometry; either feature alone is
        # insufficient, including an ordinary "重新登陆" button elsewhere.
        margin = max(4, round(18 * scale))
        x, y = header['x'] + round(292 * scale), header['y'] + round(948 * scale)
        left, top = max(0, x - margin), max(0, y - margin)
        right = min(image.shape[1], x + round(438 * scale) + margin)
        bottom = min(image.shape[0], y + round(118 * scale) + margin)
        if right <= left or bottom <= top:
            continue
        retry = find_template_in_image(ASSETS / 'flash_crash_retry.png', image[top:bottom, left:right],
                                       .9, scale=scale)
        if retry is not None:
            return True
    return False
