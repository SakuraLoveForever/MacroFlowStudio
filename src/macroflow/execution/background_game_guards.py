"""A finite plugin's game-only screenshot and input source for inline guards."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from types import SimpleNamespace

from .adventure_entry import (AdventureEntry, BackgroundClickReceipt, BackgroundClickTimeout,
                              BackgroundClickUnconfirmed)

_current = ContextVar('background_game_guard', default=None)


def current_background_guard():
    return _current.get()


@dataclass(frozen=True)
class GuardFrame:
    pixels: object
    origin: tuple
    surface: object
    identity: object
    lobby: object
    desktop: object = None


class BackgroundGameGuard:
    def __init__(self):
        self.recovery = self.token = None
        self.foreground_mode = False
        self.entry = AdventureEntry(template_reference_width=1024, capture_timeout=2)

    def bind(self, recovery, token, *, foreground=False):
        self.recovery, self.token = recovery, token
        self.foreground_mode = bool(foreground)
        self.entry.capture_desktop = (recovery.desktop.name
                                     if recovery is not None and recovery.desktop is not None else None)

    def capture(self):
        from macroflow.input.game_window_focus import window_identity
        if self.recovery is None or self.token.is_set():
            return None
        recovery = self.recovery
        lobby, desktop = recovery.lobby, recovery.desktop
        if lobby is None:
            return None
        self.entry.capture_desktop = desktop.name if desktop is not None else None
        surface = self.entry.find_surface(SimpleNamespace(lobby=lobby, desktop=desktop))
        if surface is None:
            return None
        identity = window_identity(surface.hwnd)
        if identity is None or identity[1] != lobby.pid:
            return None
        frame = self.entry.capture_surface(surface)
        if (frame is None or self.token.is_set() or self.recovery is not recovery or recovery.lobby is not lobby
                or recovery.desktop is not desktop):
            return None
        return GuardFrame(frame[0], frame[1], surface, identity, lobby, desktop)

    def _source_current(self, frame):
        return (current_background_guard() is self and self.recovery is not None
                and self.recovery.lobby is frame.lobby and self.recovery.desktop is frame.desktop)

    def _current_surface(self, frame):
        from macroflow.input.game_window_focus import window_identity
        from macroflow.input.wininput import get_window_info
        if not self._source_current(frame) or not frame.lobby.is_running():
            return None
        current = get_window_info(frame.surface.hwnd)
        if (current is None or window_identity(current.hwnd) != frame.identity
                or current.window_rect != frame.surface.window_rect
                or current.client_size != frame.surface.client_size
                or current.process_path != frame.surface.process_path):
            return None
        return current if self._source_current(frame) else None

    def click(self, frame, x, y, button, count, *, hold_ms=30, interval_ms=50):
        import win32gui
        from .player.control import PlaybackStopped
        if button != 'left':
            raise RuntimeError('后台游戏全局模块只支持左键点击；未发送前台输入')
        token = self.token
        if token is None:
            return False
        completed = 0
        for index in range(count):
            if token.is_set():
                raise PlaybackStopped()
            if index and token.wait(max(0, interval_ms) / 1000):
                raise PlaybackStopped()
            if token.is_set():
                raise PlaybackStopped()
            try:
                current = self._current_surface(frame)
                if token.is_set():
                    raise PlaybackStopped()
                if current is None:
                    return (BackgroundClickReceipt(f'已投递 {completed} 次点击，游戏结果未确认；来源变化，剩余点击未发送')
                            if completed else False)
                left, top, width, height = current.window_rect
                if not (left <= x < left + width and top <= y < top + height):
                    raise RuntimeError('后台游戏全局模块点击区域不在绑定窗口内，未发送输入')
                if self.foreground_mode and self.entry.capture_desktop is None:
                    from .foreground_fallback import foreground_click_surface
                    sent = foreground_click_surface(
                        current.hwnd, win32gui.ScreenToClient(current.hwnd, (x, y)), token,
                        hold_ms=hold_ms, expected_identity=frame.identity,
                        valid_source=lambda: self._source_current(frame),
                        valid_release=lambda: frame.lobby.is_running())
                else:
                    sent = self.entry.click_surface(current, win32gui.ScreenToClient(current.hwnd, (x, y)), token,
                        valid_source=lambda: self._source_current(frame),
                        valid_release=lambda: frame.lobby.is_running(), expected_identity=frame.identity,
                        hold_ms=hold_ms)
            except (BackgroundClickTimeout, BackgroundClickUnconfirmed) as exc:
                if token.is_set():
                    raise PlaybackStopped() from None
                if (isinstance(exc, BackgroundClickTimeout) and not exc.press_attempted
                        and self.entry.capture_desktop is None and current is not None):
                    from .foreground_fallback import foreground_click_surface
                    if foreground_click_surface(
                            current.hwnd, win32gui.ScreenToClient(current.hwnd, (x, y)), token,
                            hold_ms=hold_ms, expected_identity=frame.identity,
                            valid_source=lambda: self._source_current(frame),
                            valid_release=lambda: frame.lobby.is_running()):
                        completed += 1
                        continue
                    if not completed:
                        return False
                if exc.press_attempted or completed:
                    return BackgroundClickReceipt(str(exc))
                raise
            except (OSError, RuntimeError) as exc:
                if token.is_set():
                    raise PlaybackStopped() from None
                if completed:
                    code = getattr(exc, 'winerror', getattr(exc, 'errno', None))
                    return BackgroundClickReceipt(f'已投递 {completed} 次点击，游戏结果未确认；'
                        f'后续输入发生 {type(exc).__name__}（错误码 {code}），已停止剩余点击')
                raise
            if not sent:
                if token.is_set():
                    raise PlaybackStopped()
                return (BackgroundClickReceipt(f'已投递 {completed} 次点击，游戏结果未确认；后续点击未发送，序列未完成')
                        if completed else False)
            completed += 1
        return True


@contextmanager
def background_game_guard_scope():
    source = BackgroundGameGuard()
    token = _current.set(source)
    try:
        yield source
    finally:
        source.recovery = source.token = None
        _current.reset(token)
