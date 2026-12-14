"""Background execution policy shared by settings, execution start and navigation."""
from contextlib import contextmanager
from pathlib import Path

from psutil import Error as ProcessError
from pywintypes import error as WindowsError
from macroflow.input.game_window_focus import (
    GAME_FOCUS_KEY, is_game_window, set_game_focus_protection,
)


PRIVATE_DESKTOP_KEY = 'background_private_desktop'
NO_FOCUS_KEY = 'background_no_focus'
DEFAULT_PRIVATE_DESKTOP = False
DEFAULT_NO_FOCUS = True


class NoFocusError(Exception):
    """Stop when the selected input channel or target cannot be safely confirmed."""


@contextmanager
def background_binding(player, operation):
    try:
        yield
    except Exception as exc:
        # Frida native and script RPC exceptions share the module, not a base class.
        binding_failure = (isinstance(exc, (RuntimeError, OSError, ImportError, ProcessError, WindowsError))
                           or type(exc).__module__ == 'frida')
        if not binding_failure or not player_no_focus(player):
            raise
        raise NoFocusError(f'「后台优先」已停止：{operation}后台绑定失败：{exc}') from exc


def private_desktop_enabled(settings):
    return bool(settings.get(PRIVATE_DESKTOP_KEY, DEFAULT_PRIVATE_DESKTOP))


def no_focus_enabled(settings):
    return bool(settings.get(NO_FOCUS_KEY, DEFAULT_NO_FOCUS))


def apply_policy(player, settings):
    """Pin the two background choices on one playback player."""
    player._background_private_desktop = private_desktop_enabled(settings)
    player._background_no_focus = no_focus_enabled(settings)
    player._game_windows_no_focus = bool(settings.get(GAME_FOCUS_KEY, False))
    player._game_no_focus_target = game_input_requires_background(
        player, vars(player).get('_runtime_target_hwnd'))
    requested_activation = vars(player).get('_foreground_activation_requested')
    if vars(player).get('running') is True and requested_activation is not None:
        player._activate_target = requested_activation and not player_no_focus(player)
    set_game_focus_protection(player._game_windows_no_focus)


def player_private_desktop(player):
    return vars(player).get('_background_private_desktop') is True


def player_no_focus(player):
    """True only when this exact run was started with the toggle enabled."""
    return player is not None and (
        vars(player).get('_background_no_focus') is True
        or (vars(player).get('_game_windows_no_focus') is True
            and vars(player).get('_game_no_focus_target') is True)
    )


def game_input_requires_background(player, hwnd):
    return vars(player).get('_game_windows_no_focus') is True and (
        hwnd is None or is_game_window(hwnd)
    )


def minimize_native_game_windows():
    """Fold native-desktop game windows into the background without touching focus."""
    from .adventure_recovery import GAME_NAMES, game_processes, minimize_game_windows

    try:
        processes = game_processes(GAME_NAMES)
    except (ProcessError, OSError):
        return 0
    folded = 0
    for process in processes:
        try:
            exe = process.exe()
            if not isinstance(exe, str) or not exe:
                continue  # 进程身份尚未就绪，下一轮再收起。
            directory = Path(exe).resolve().parent
            minimize_game_windows(process, directory)
            folded += 1
        except (ProcessError, OSError, RuntimeError, TypeError):
            continue
    return folded
