"""Dismiss the identified client-side pack reward panel without focus changes."""
from pathlib import Path
import threading
from contextlib import closing
import time

from .adventure_entry import AdventureEntry
from .adventure_recovery import AdventureRecovery

TITLE_PATH = Path(__file__).parents[1] / 'ui/assets/game/gift_title2.png'
COMMON_TITLE_PATH = TITLE_PATH.with_name('arsenal_allreward_title.png')
ITEM_TITLE_PATH = TITLE_PATH.with_name('icon_item.png')
EQUIP_TITLE_PATH = TITLE_PATH.with_name('equip_panel_title.png')
EQUIP_CANCEL_PATH = TITLE_PATH.with_name('equip_cancel.png')
_cleanup_lock = threading.Lock()


def gift_panel_visible(image):
    """Match the original GIFT_TITLE2 alpha pixels at its centered panel position."""
    return _title_visible(image, TITLE_PATH, (333, 224))


def common_panel_visible(image):
    return (_title_visible(image, COMMON_TITLE_PATH, (420, 199))
            or _title_visible(image, ITEM_TITLE_PATH, (420, 199)))


def equipment_panel_visible(image):
    return (_title_visible(image, EQUIP_TITLE_PATH, (463, 204))
            and _title_visible(image, EQUIP_CANCEL_PATH, (506, 415)))


def _title_visible(image, path, position):
    import cv2
    import numpy as np

    encoded = np.fromfile(str(path), dtype=np.uint8)
    title = cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED)
    if title is None or title.ndim != 3 or title.shape[2] != 4:
        raise RuntimeError('缺少奖励弹窗专用标题资源，未发送关闭按键')
    height, width = image.shape[:2]
    scale = min(width / 1024, height / 650)
    if scale <= 0:
        return False
    size = (max(1, round(title.shape[1] * scale)), max(1, round(title.shape[0] * scale)))
    title = cv2.resize(title, size, interpolation=cv2.INTER_LINEAR)
    # Stage is centered if the native content surface includes a small border.
    x = round((width - 1024 * scale) / 2 + position[0] * scale)
    y = round((height - 650 * scale) / 2 + position[1] * scale)
    margin = max(2, round(4 * scale))
    area = image[max(0, y - margin):min(height, y + size[1] + margin),
                 max(0, x - margin):min(width, x + size[0] + margin)]
    if area.shape[0] < size[1] or area.shape[1] < size[0]:
        return False
    # Antialiased transparent edges depend on the popup background; compare
    # only the original opaque glyph pixels, never transparent RGB padding.
    mask = np.where(title[:, :, 3] >= 250, 255, 0).astype(np.uint8)
    if not np.any(mask):
        raise RuntimeError('奖励弹窗标题资源无有效像素')
    scores = cv2.matchTemplate(area, title[:, :, :3], cv2.TM_SQDIFF_NORMED, mask=mask)
    valid = scores[np.isfinite(scores)]
    return bool(valid.size and valid.min() <= .05)


def _dismiss_common_panel(entry, frame, recovery, stopped, *, equipment=False):
    _validate_reward_window(frame, recovery, stopped)
    image, origin, _, _ = frame
    height, width = image.shape[:2]
    scale = min(width / 1024, height / 650)
    # CommonGainRewardPanel's mask handles clicks through onBtnSure. This point
    # is inside lb_close at panel +(265,216), after the dedicated title matched.
    # EquipWeaponPanel's “以后再说” cancels the recommendation; the adjacent
    # confirmation changes the loadout and must never be clicked here.
    x, y = (560, 431) if equipment else (512, 415)
    hit = {'center_x': round(origin[0] + (width - 1024 * scale) / 2 + x * scale),
           'center_y': round(origin[1] + (height - 650 * scale) / 2 + y * scale)}
    if not entry._click('奖励领取关闭', hit, frame, stopped):
        raise RuntimeError('奖励弹窗所在窗口已变化，未继续关闭')


def _validate_reward_window(frame, recovery, stopped):
    from macroflow.input.wininput import get_window_info
    from .adventure_recovery import _windows_for

    _, _, hwnd, rect = frame
    current = get_window_info(hwnd)
    if (hwnd not in _windows_for({recovery.lobby.pid}, recovery.desktop)
            or current is None or current.class_name != 'ApolloRuntimeContentWindow'
            or current.window_rect != rect):
        raise RuntimeError('奖励弹窗所在游戏窗口已变化，未发送关闭输入')
    if stopped.is_set():
        raise InterruptedError('已停止奖励弹窗清理')


def _dismiss_gift_panel(frame, recovery, stopped):
    from macroflow.input.wininput import user32

    _validate_reward_window(frame, recovery, stopped)
    hwnd = frame[2]
    # ActiveGiftMediator.onKeyHandler handles Enter by calling onCancel.
    # This is a client keyboard message, never an invented server RPC.
    if not user32.PostMessageW(hwnd, 0x0100, 13, 1 | (0x1C << 16)):
        raise RuntimeError('无法发送奖励弹窗后台关闭按键')
    if not user32.PostMessageW(hwnd, 0x0101, 13, 1 | (0x1C << 16) | (3 << 30)):
        raise RuntimeError('无法释放奖励弹窗后台关闭按键')


def _panel_fingerprint(image, kind):
    height, width = image.shape[:2]
    scale = min(width / 1024, height / 650)
    x0, y0 = (width - 1024 * scale) / 2, (height - 650 * scale) / 2
    # Item/weapon content excludes the animated title and hovered buttons.
    crop = image[round(y0 + 245 * scale):round(y0 + 395 * scale),
                 round(x0 + 320 * scale):round(x0 + 704 * scale)]
    return kind, crop.shape, crop.tobytes()


def close_reward_popups(pid, stopped, *, progress=lambda message: None):
    """Serialize confirmed background dismissal for the bound game client."""
    # Warehouse and reward services run independently but share one game UI.
    with _cleanup_lock:
        if stopped.is_set():
            raise InterruptedError('已停止奖励弹窗清理')
        return _close_reward_popups(pid, stopped, progress=progress)


def _close_reward_popups(pid, stopped, *, progress):
    """Return the number dismissed only after two subsequent clear frames.

    Unavailable rendering is a failure, never evidence that a reward panel has
    disappeared. The caller keeps its reward batch busy through this step.
    """
    with closing(AdventureRecovery()) as recovery:
        recovery.bind(pid)
        if not recovery.platform_supported:
            raise RuntimeError('未确认 4399 大厅，未执行奖励弹窗清理')
        entry = AdventureEntry()
        started = time.monotonic()
        absolute_deadline = started + 60
        deadline = started + 12
        clear_frames = sent = 0
        previous = None
        attempts = 0
        # CommonGainRewardPanel enters through a one-second scale animation. A
        # pair of immediate empty frames could precede the modal's appearance.
        if stopped.wait(1.2):
            raise InterruptedError('已停止奖励弹窗清理')
        while time.monotonic() < deadline:
            if stopped.is_set():
                raise InterruptedError('已停止奖励弹窗清理')
            frame = entry._capture(recovery, stopped)
            if stopped.is_set():
                raise InterruptedError('已停止奖励弹窗清理')
            if frame is None:
                clear_frames = 0
            elif (kind := ('equipment' if equipment_panel_visible(frame[0]) else
                           'common' if common_panel_visible(frame[0]) else
                           'gift' if gift_panel_visible(frame[0]) else '')):
                clear_frames = 0
                fingerprint = _panel_fingerprint(frame[0], kind)
                if fingerprint != previous:
                    previous, attempts = fingerprint, 0
                    deadline = min(absolute_deadline, time.monotonic() + 12)
                if attempts >= 2 or sent >= 200:
                    raise RuntimeError('奖励弹窗后台关闭后仍存在，已停止后续执行')
                if kind == 'equipment':
                    _dismiss_common_panel(entry, frame, recovery, stopped, equipment=True)
                elif kind == 'common':
                    _dismiss_common_panel(entry, frame, recovery, stopped)
                else:
                    _dismiss_gift_panel(frame, recovery, stopped)
                attempts += 1
                sent += 1
                progress('已识别奖励弹窗并发送后台关闭消息，等待消失')
                if stopped.wait(1.2):
                    raise InterruptedError('已停止奖励弹窗清理')
            else:
                clear_frames += 1
                if clear_frames >= 2:
                    progress('已连续确认奖励弹窗不再显示')
                    return sent
            if stopped.wait(.4):
                raise InterruptedError('已停止奖励弹窗清理')
        raise RuntimeError(f'无法确认奖励弹窗已关闭：{entry.status}；未切前台')
