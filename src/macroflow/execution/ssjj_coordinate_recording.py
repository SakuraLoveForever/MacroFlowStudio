"""Sample a foreground SSJJ battle and save copyable Python waypoints."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import tempfile

from macroflow.execution.disconnect_monitor import TARGET_PROCESS
from macroflow.execution.memory_plugin import import_plugin
from macroflow.input.wininput import get_process_image_path


class CoordinateRecordingError(RuntimeError):
    """A foreground coordinate request could not be saved."""


def _foreground_battle_pid():
    import win32gui
    import win32process

    foreground = win32gui.GetForegroundWindow()
    if not foreground or not win32gui.IsWindowVisible(foreground) or win32gui.IsIconic(foreground):
        return None
    _, pid = win32process.GetWindowThreadProcessId(foreground)
    if Path(get_process_image_path(pid)).name.casefold() == TARGET_PROCESS.casefold():
        return pid

    # The microclient can host Unity in a visible child of its top-level window.
    child_pids = set()

    def collect(child, _):
        if win32gui.IsWindowVisible(child):
            child_pids.add(win32process.GetWindowThreadProcessId(child)[1])
        return True

    win32gui.EnumChildWindows(foreground, collect, None)
    child_pids.discard(pid)
    matches = [child for child in child_pids
               if Path(get_process_image_path(child)).name.casefold() == TARGET_PROCESS.casefold()]
    if len(matches) > 1:
        raise CoordinateRecordingError('前台包含多个战斗端，无法确认要记录的对局。')
    return matches[0] if matches else None


def read_foreground_position():
    """Return a stable sample or None when another application has focus."""
    try:
        foreground_pid = _foreground_battle_pid()
        if foreground_pid is None:
            return None
        with import_plugin().SSJJReader() as reader:
            if reader.pid != foreground_pid or _foreground_battle_pid() != foreground_pid:
                raise CoordinateRecordingError('当前战斗端已失去前台焦点。')
            state = reader.snapshot_stable(attempts=2, pause=.05)
            if _foreground_battle_pid() != foreground_pid:
                raise CoordinateRecordingError('读取期间战斗端失去前台焦点。')
            return state
    except CoordinateRecordingError:
        raise
    except Exception as exc:
        raise CoordinateRecordingError(f'无法读取对局坐标：{exc}') from exc


class CoordinateRecorder:
    """One waypoint document per explicitly armed recording session."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.active = False
        self.path: Path | None = None
        self._map_id: int | None = None
        self._points: list[tuple[int, int, int]] = []

    @property
    def count(self) -> int:
        return len(self._points)

    @property
    def last_position(self):
        return self._points[-1] if self._points else None

    def toggle(self) -> None:
        self.active = not self.active
        if self.active:
            self.path = None
            self._map_id = None
            self._points.clear()

    def open_directory(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self.directory))

    def capture(self) -> bool:
        if not self.active:
            return False
        state = read_foreground_position()
        if state is None:
            return False
        if state.dead or not state.on_ground:
            raise CoordinateRecordingError('请在角色存活并落地后按 F8。')
        map_id, position = state.map_id, state.position
        if (type(map_id) is not int or map_id <= 0 or not isinstance(position, (tuple, list))
                or len(position) != 3
                or any(type(value) not in (float, int) or not -1e8 < value < 1e8 for value in position)):
            raise CoordinateRecordingError('对局地图或角色坐标无效。')
        if self._map_id is not None and map_id != self._map_id:
            raise CoordinateRecordingError('当前地图与 TXT 不同，请停止记录后重新开始。')
        x, y, z = position
        point = (round(x), round(y), round(z))

        self.directory.mkdir(parents=True, exist_ok=True)
        handle, filename = tempfile.mkstemp(dir=self.directory, suffix='.tmp')
        temporary = Path(filename)
        try:
            with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as output:
                output.write('WAYPOINTS = [\n')
                for saved_point in self._points:
                    output.write(f'    {saved_point},\n')
                output.write(f'    {point},\n]\n')
            if self.path is None:
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                stem = f'{map_id}_{timestamp}'
                path = self.directory / f'{stem}.txt'
                suffix = 2
                while True:
                    try:
                        temporary.rename(path)  # Windows rename preserves a competing file.
                        break
                    except FileExistsError:
                        path = self.directory / f'{stem}_{suffix}.txt'
                        suffix += 1
            else:
                path = self.path
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        self.path = path
        self._map_id = map_id
        self._points.append(point)
        return True
