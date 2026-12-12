"""Open a recognized SSJJ lobby module using the native window's mouse messages."""

from threading import Event
from types import SimpleNamespace

import cv2
import psutil
import pywintypes
import win32gui
import win32process

from macroflow.core.ocr import recognize_image_with_boxes
from macroflow.input.wininput import get_window_info, user32

from .adventure_desktop import VK_F12, desktop_key_down
from .adventure_entry import AdventureEntry
from .adventure_recovery import _windows_for, game_processes
from .disconnect_monitor import TARGET_PROCESS
from .ssjj_pages import CAMP_TARGETS, BATTLE_TARGETS


LOBBY_PROCESSES = frozenset({"airlobbypreloader.exe"})
BATTLE_PROCESSES = frozenset({TARGET_PROCESS.casefold(), "ssjj_battleclient.exe"})
_WINDOW_CLASS = "ApolloRuntimeContentWindow"
_MIN_OCR_WIDTH = 1500
_MIN_SCORE = 0.85

# Regions use normalized capture coordinates, in left, top, right, bottom order.
_CARDS = {
    "entertainment": ("娱乐模式", (0.29, 0.24, 0.60, 0.55)),
    "ladder": ("天梯联赛", (0.29, 0.53, 0.60, 0.76)),
    "adventure": ("冒险模式", (0.58, 0.24, 0.88, 0.76)),
    "mojin": ("摸金战场", (0.29, 0.75, 0.60, 0.98)),
    "classic": ("经典娱乐频道", (0.58, 0.75, 0.88, 0.98)),
}
_TABS = {
    "profile": ("个性设置", (0.00, 0.00, 0.11, 0.10)),
    "clan": ("战队信息", (0.08, 0.00, 0.19, 0.10)),
    "leaderboard": ("排行总览", (0.16, 0.00, 0.27, 0.10)),
    "market": ("交易市场", (0.24, 0.00, 0.36, 0.10)),
    "autumn": ("盛世秋歌", (0.32, 0.00, 0.44, 0.10)),
    "lobby": ("游戏大厅", (0.41, 0.00, 0.57, 0.10)),
    "events": ("精彩活动", (0.52, 0.00, 0.64, 0.10)),
    "time_store": ("时空商城", (0.60, 0.00, 0.72, 0.10)),
    "workshop": ("武器工坊", (0.68, 0.00, 0.80, 0.10)),
    "store": ("游戏商城", (0.76, 0.00, 0.89, 0.10)),
    "warehouse": ("个人仓库", (0.84, 0.00, 1.00, 0.10)),
}
_OTHER_MODULES = {
    "legend_forge": ("传说铸造", (0.87, 0.060, 1.00, 0.14)),
    "jade_arsenal": ("玉石军备", (0.87, 0.12, 1.00, 0.20)),
    "enchant": ("附魔工厂", (0.87, 0.18, 1.00, 0.27)),
    "legacy": ("薪火相传", (0.87, 0.24, 1.00, 0.34)),
    "news": ("最新资讯", (0.86, 0.52, 1.00, 0.63)),
    "daily_perks": ("每日福利", (0.86, 0.60, 1.00, 0.72)),
    "bind_phone": ("绑定手机", (0.86, 0.69, 1.00, 0.80)),
    "super_user": ("超级用户", (0.86, 0.77, 1.00, 0.88)),
    "bean_medal": ("豆娃勋章", (0.86, 0.84, 1.00, 0.96)),
    "character": ("角色选择", (0.09, 0.55, 0.23, 0.68)),
    "loadout": ("背包配置", (0.02, 0.60, 0.15, 0.73)),
    "items": ("道具袋", (0.17, 0.60, 0.29, 0.73)),
    "mail": ("邮件", (0.050, 0.88, 0.120, 0.97)),
    "group_chat": ("群聊", (0.105, 0.88, 0.175, 0.97)),
    "friends": ("好友", (0.166, 0.88, 0.238, 0.97)),
}
_MODULES = {**_CARDS, **_TABS, **_OTHER_MODULES}
NATIVE_PAGE_ROUTES = {'adventure_battle': ('battle', '冒险 · 战场'),
                      'adventure_mainline': ('mainline', '冒险 · 战场 · 主线')}
NATIVE_PAGE_ROUTES['adventure_camp'] = ('camp','冒险 · 营地大厅')
NATIVE_PAGE_ROUTES.update({f'adventure_{key}':(key,f'冒险 · 营地 · {label}')
                          for key,(_id,label,_cls) in CAMP_TARGETS.items()})
NATIVE_PAGE_ROUTES.update({f'adventure_{key}':(key,f'冒险 · 战场 · {"极速模式" if key == "zoom" else label}')
                          for key,(_id,label) in BATTLE_TARGETS.items()})
LOBBY_MODULES = (tuple((key, label) for key, (label, _) in _MODULES.items())
                 + tuple((key, label) for key, (_target, label) in NATIVE_PAGE_ROUTES.items()))

# The low-resolution gold label can lose or misread its last glyph.
_CROP_ALIASES = {"jade_arsenal": {"玉石军", "玉石军都", "玉石军器"}}

def _matches(boxes, labels, region, width, height):
    left, top, right, bottom = region
    return [
        box for box in boxes
        if box["score"] >= _MIN_SCORE
        and "".join(box["text"].split()) in labels
        and left <= box["center_x"] / width < right
        and top <= box["center_y"] / height < bottom
    ]


def _crop_match(image, key, label):
    height, width = image.shape[:2]
    _, (x1, y1, x2, y2) = _OTHER_MODULES[key]
    left, top, right, bottom = round(x1 * width), round(y1 * height), round(x2 * width), round(y2 * height)
    crop = image[top:bottom, left:right]
    zoomed = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    _, boxes = recognize_image_with_boxes(zoomed)
    zoom_height, zoom_width = zoomed.shape[:2]
    hits = _matches(
        boxes, {label, *_CROP_ALIASES.get(key, ())}, (0, 0, 1, 1),
        zoom_width, zoom_height,
    )
    if len(hits) == 1:
        hit = hits[0]
        return left + round(hit["center_x"] / 4), top + round(hit["center_y"] / 4)
    return None


def find_lobby_module(image, origin, key):
    """Recognize a single labeled entry on a supported AIR lobby frame."""
    if key not in _MODULES or image is None:
        return None
    height, width = image.shape[:2]
    if width < 640 or height < 400:
        return None
    frame = image
    if width < _MIN_OCR_WIDTH:
        frame = cv2.resize(
            image, (_MIN_OCR_WIDTH, round(height * _MIN_OCR_WIDTH / width)),
            interpolation=cv2.INTER_CUBIC,
        )
    frame_height, frame_width = frame.shape[:2]
    _, boxes = recognize_image_with_boxes(frame)

    def hits_for(module):
        native_label, region = _MODULES[module]
        return _matches(boxes, {native_label}, region, frame_width, frame_height)

    if len(hits_for("lobby")) != 1 or sum(len(hits_for(tab)) == 1 for tab in _TABS) < 3:
        return None
    if key not in _TABS and sum(len(hits_for(card)) == 1 for card in _CARDS) < 3:
        return None

    label, _ = _MODULES[key]
    hits = hits_for(key)
    if len(hits) == 1:
        hit = hits[0]
        position = (
            round(hit["center_x"] * width / frame_width),
            round(hit["center_y"] * height / frame_height),
        )
    elif not hits and key in _OTHER_MODULES:
        position = _crop_match(image, key, label)
    else:
        return None
    if position is None or not (0 <= position[0] < width and 0 <= position[1] < height):
        return None
    return {"text": label, "center_x": origin[0] + position[0], "center_y": origin[1] + position[1]}


class _Stop:
    def __init__(self, event: Event):
        self._event = event

    def is_set(self):
        return self._event.is_set() or desktop_key_down(VK_F12)

    def wait(self, seconds):
        return self._event.wait(seconds)


def _require_lobby():
    lobbies = game_processes(LOBBY_PROCESSES)
    if len(lobbies) != 1:
        raise RuntimeError("需要且只能有一个运行中的游戏大厅。")
    if game_processes(BATTLE_PROCESSES):
        raise RuntimeError("当前正在战斗，无法点击大厅模块。")
    return lobbies[0]


def _is_same_surface(frame, lobby_pid):
    image, origin, hwnd, rect = frame
    candidates = []
    for candidate in _windows_for({lobby_pid}):
        window = get_window_info(candidate)
        if (
            window is not None
            and window.class_name == _WINDOW_CLASS
            and user32.IsWindowVisible(candidate)
            and window.client_size[0] >= 640
            and window.client_size[1] >= 400
        ):
            candidates.append((candidate, window))
    if len(candidates) != 1:
        return False
    current_hwnd, current = candidates[0]
    return (
        current_hwnd == hwnd
        and current.window_rect == rect
        and current.client_size == image.shape[1::-1]
        and win32process.GetWindowThreadProcessId(hwnd)[1] == lobby_pid
        and win32gui.ClientToScreen(hwnd, (0, 0)) == origin
    )


def run_lobby_module_action(player, action):
    from .player.control import PlaybackStopped

    key = action.get("lobby_module", "entertainment")
    if isinstance(key, str) and key in NATIVE_PAGE_ROUTES:
        from .ssjj_page_navigation import run_page_action

        return run_page_action(player, NATIVE_PAGE_ROUTES[key][0])
    if not isinstance(key, str) or key not in _MODULES:
        raise RuntimeError("请选择有效的游戏大厅模块。")
    label, _ = _MODULES[key]
    stopped = _Stop(player.stop_event)
    entry = AdventureEntry(capture_timeout=0.5)
    try:
        while True:
            player.wait_while_paused()
            if stopped.is_set():
                raise PlaybackStopped()
            lobby = _require_lobby()
            identity = (lobby.pid, lobby.create_time())
            frame = entry._capture(SimpleNamespace(lobby=lobby, desktop=None), stopped)
            hit = find_lobby_module(frame[0], frame[1], key) if frame is not None else None
            was_paused = player.wait_while_paused()
            if stopped.is_set():
                raise PlaybackStopped()
            if not was_paused:
                break
        if hit is None:
            raise RuntimeError(f"无法从大厅后台画面唯一识别「{label}」。")
        current = _require_lobby()
        if (current.pid, current.create_time()) != identity or not _is_same_surface(frame, lobby.pid):
            raise RuntimeError("游戏大厅窗口已变化，点击终止。")
        if not entry._click(label, hit, frame, stopped):
            raise RuntimeError(f"未能向大厅模块「{label}」发送点击。")
    except InterruptedError as exc:
        if stopped.is_set():
            raise PlaybackStopped() from exc
        raise
    except (OSError, psutil.Error, pywintypes.error) as exc:
        raise RuntimeError(f"无法读取或操作游戏大厅窗口「{label}」。") from exc
    player._log_event(f"已向大厅模块「{label}」发送后台点击。")
