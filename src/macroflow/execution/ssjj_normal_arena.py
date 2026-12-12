"""Use the visible Normal Arena sweep control; never start a battle or reset a floor."""
from dataclasses import dataclass
import re
from threading import Event
from types import SimpleNamespace
import unicodedata

import cv2
import numpy as np


_FLOOR = re.compile(r'第([1-9][0-9]?)层')
_LABEL = '无尽角斗场·普通模式'


@dataclass(frozen=True)
class ArenaReading:
    floor: int
    sweep_button: tuple[int, int] | None


def _text(box):
    return ''.join(unicodedata.normalize('NFKC', box['text']).split())


def _unique(boxes, names):
    matches = [box for box in boxes if box['score'] >= .85 and _text(box) in names]
    return matches[0] if len(matches) == 1 else None


def _crop(image, x, y, span, half_width, half_height):
    left, top = round(x - half_width * span), round(y - half_height * span)
    right, bottom = round(x + half_width * span), round(y + half_height * span)
    if 0 <= left < right <= image.shape[1] and 0 <= top < bottom <= image.shape[0]:
        return image[top:bottom, left:right]
    return None


def _local_ocr(image, ocr, x, y, span, half_width, half_height):
    tile = _crop(image, x, y, span, half_width, half_height)
    if tile is None:
        return []
    enlarged = cv2.resize(tile, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    return ocr(enlarged)[1]


def _color(image, x, y, span):
    tile = _crop(image, x, y, span, .015, .010)
    return (0, 0, 0) if tile is None else np.median(tile[:, :, :3], axis=(0, 1))


def read_arena_frame(image, ocr):
    """Require the active blue Normal tab and the centered current-floor label."""
    if image is None or image.ndim != 3 or image.shape[2] < 3:
        return None
    height, width = image.shape[:2]
    if width < 640 or height < 400:
        return None
    # Windows can return an unpainted right/bottom border around the AIR content.
    painted = np.any(image[:, :, :3], axis=2)
    rows = np.flatnonzero(painted.any(axis=1))
    columns = np.flatnonzero(painted.any(axis=0))
    if not len(rows) or not len(columns):
        return None
    bottom, right_edge = int(rows[-1]) + 1, int(columns[-1]) + 1
    height = bottom if 400 <= bottom <= height - 16 else height
    width = right_edge if 640 <= right_edge <= width - 16 else width
    image = image[:height, :width]
    headers = [box for box in ocr(image)[1] if box['center_y'] < .35 * height]
    normal = _unique(headers, {'普通模式'})
    hard = _unique(headers, {'高难模式'})
    if normal is None or hard is None:
        return None
    x, y, right = normal['center_x'], normal['center_y'], hard['center_x']
    span = right - x
    if not 90 <= span <= .6 * width or abs(y - hard['center_y']) > .05 * span:
        return None
    blue, _, red = _color(image, x - .28 * span, y, span)
    hard_blue, _, hard_red = _color(image, right - .28 * span, hard['center_y'], span)
    if blue < 145 or blue - red < 60 or hard_blue - hard_red > 35:
        return None

    floor_boxes = _local_ocr(image, ocr, x + .48 * span, y + 1.066 * span, span, .125, .050)
    floors = [match for box in floor_boxes if box['score'] >= .90 and (match := _FLOOR.fullmatch(_text(box)))]
    if len(floors) != 1:
        return None
    floor = int(floors[0][1])

    sx, sy = right + .375 * span, y + 1.437 * span
    for dx in (-.125, .115):
        b, g, r = _color(image, sx + dx * span, sy, span)
        if r < 116 or r - b < 25 or r <= g:
            return ArenaReading(floor, None)
    sweep = _local_ocr(image, ocr, sx, sy, span, .175, .052)
    start = _local_ocr(image, ocr, sx, sy + .125 * span, span, .175, .052)
    # A verified OCR variant belongs to the neighboring button; it is never clicked.
    target = (round(sx), round(sy)) if (_unique(sweep, {'扫荡'}) and
                                        _unique(start, {'开始挑战', '开始桃战'})) else None
    return ArenaReading(floor, target)


def sweep_once(observe, click, wait, log):
    """Send exactly one click, and only report progress after two matching fresh reads."""
    first = observe()
    wait(.4)
    before = observe()
    if first is None or before is None or first[0] != before[0] or first[1][1:] != before[1][1:]:
        raise RuntimeError(f'{_LABEL}：请先在大厅打开普通模式，等页面稳定后重试。')
    reading, frame = before
    if reading.sweep_button is None:
        raise RuntimeError(f'{_LABEL}：第 {reading.floor} 层未识别到可操作的扫荡按钮，未点击。')
    log(f'{_LABEL}：请求扫荡第 {reading.floor} 层。')
    click(reading.sweep_button, frame)
    log(f'{_LABEL}：大厅窗口已响应点击，等待楼层进度更新。')
    previous = None
    for _ in range(8):
        wait(.8)
        current = observe()
        if current is None or current[1][1:] != frame[1:] or current[0].floor <= reading.floor:
            previous = None
            continue
        floor = current[0].floor
        if floor == previous:
            log(f'{_LABEL}：界面已从第 {reading.floor} 层推进到第 {floor} 层。')
            return
        previous = floor
    raise RuntimeError(f'{_LABEL}：未确认楼层推进，未重复点击；请查看客户端是否显示确认或结果。')


def run_normal_arena_sweep(ctx, log):
    from macroflow.core.ocr import recognize_image_with_boxes
    from .adventure_entry import AdventureEntry
    from .ssjj_lobby_modules import _is_same_surface, _require_lobby

    lobby = _require_lobby()
    identity = lobby.pid, lobby.create_time()
    entry = AdventureEntry(capture_timeout=.6)
    stopped = Event()

    def target():
        ctx.checkpoint()
        current = _require_lobby()
        if (current.pid, current.create_time()) != identity:
            raise RuntimeError(f'{_LABEL}：大厅已更换，已停止。')
        return current

    def observe():
        frame = entry._capture(SimpleNamespace(lobby=target(), desktop=None), stopped)
        if frame is None:
            return None
        reading = read_arena_frame(frame[0], recognize_image_with_boxes)
        return (reading, frame) if reading is not None else None

    def click(button, frame):
        import pywintypes

        current = target()
        if not _is_same_surface(frame, current.pid):
            raise RuntimeError(f'{_LABEL}：大厅窗口已变化，未点击。')
        x, y = button
        left, top = frame[1]
        hit = {'center_x': left + x, 'center_y': top + y}
        try:
            dispatched = entry._click('扫荡', hit, frame, stopped, wait_for_dispatch=True)
        except pywintypes.error as exc:
            raise RuntimeError(f'{_LABEL}：大厅窗口消息结果未确认，未重复点击。') from exc
        if not dispatched:
            raise RuntimeError(f'{_LABEL}：扫荡点击未完成：{entry.status}')

    sweep_once(observe, click, lambda seconds: ctx.wait(seconds=seconds), log)
