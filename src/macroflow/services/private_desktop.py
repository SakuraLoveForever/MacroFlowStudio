"""Manage the Settings workspace and route display to the active game desktop."""

from pathlib import Path
from threading import RLock

from macroflow.execution.adventure_desktop import BackgroundDesktop
from macroflow.execution.workspace_instance import WorkspaceCompanion, current_workspace


def _is_local(path: Path) -> bool:
    import win32con
    import win32file

    drive = path.drive.removeprefix('\\\\?\\')
    return (path.is_absolute() and len(drive) == 2 and drive.endswith(':')
            and win32file.GetDriveType(path.anchor) != win32con.DRIVE_REMOTE)


def _selected_executable(executable: str | Path) -> Path:
    path = Path(executable)
    message = '请选择本机现有的 .exe 文件'
    if path.suffix.lower() != '.exe' or not _is_local(path):
        raise ValueError(message)
    try:
        resolved = path.resolve(strict=True)
        if not _is_local(resolved) or not resolved.is_file():
            raise ValueError(message)
    except OSError as exc:
        raise ValueError(message) from exc
    return path


class PrivateDesktop:
    def __init__(self, game_desktop_target=None):
        self._game_desktop_target = game_desktop_target
        session = current_workspace()
        self._desktop: BackgroundDesktop | None = session.desktop if session is not None else None
        self._child = session is not None
        self._companion: WorkspaceCompanion | None = None
        self._lock = RLock()

    def _workspace_visible(self) -> bool:
        return self._desktop is not None and self._desktop.workspace_visible()

    def _game_target(self):
        return self._game_desktop_target() if self._game_desktop_target is not None else (None, None)

    @property
    def visible(self) -> bool:
        with self._lock:
            if self._workspace_visible():
                return True
            _, desktop = self._game_target()
            return desktop is not None and bool(desktop.visible)

    def _ensure_desktop(self) -> BackgroundDesktop:
        if self._desktop is None:
            self._desktop = BackgroundDesktop(workspace=True)
        return self._desktop

    def ensure_desktop(self) -> BackgroundDesktop:
        with self._lock:
            return self._ensure_desktop()

    def show(self) -> bool:
        with self._lock:
            desktop = self._ensure_desktop()
            if not self._child:
                if self._companion is None:
                    self._companion = WorkspaceCompanion(desktop, desktop.prepare_workspace_home())
                self._companion.ensure_ready()
            desktop.show()
            return self._workspace_visible()

    def hide(self) -> bool:
        with self._lock:
            if self._desktop is not None:
                self._desktop.hide()
            return self._workspace_visible()

    def toggle(self) -> bool:
        with self._lock:
            if self._workspace_visible():
                return self.hide()
            plugin, desktop = self._game_target()
            if desktop is not None:
                target_visible = not desktop.visible
                message = plugin.toggle_game_desktop(expected_desktop=desktop, target_visible=target_visible)
                if bool(desktop.visible) != target_visible:
                    raise RuntimeError(message or "冒险私有桌面已变更，请重试。")
                return target_visible
            if getattr(plugin, "private_desktop", False) is True and getattr(plugin, "running", False) is True:
                raise RuntimeError("冒险私有桌面尚未就绪，请等待战斗端就绪后重试。")
            return self.show()

    def launch_program(self, executable: str | Path) -> int:
        import pywintypes

        path = _selected_executable(executable)
        with self._lock:
            desktop = self._ensure_desktop()
            try:
                process = desktop.start([str(path)], cwd=str(path.parent), env=None)
            except pywintypes.error as exc:
                raise RuntimeError(f'无法启动所选程序：{exc.strerror}') from exc
            try:
                process.handle.Close()
            except pywintypes.error as exc:
                raise RuntimeError(f'程序已启动（PID {process.pid}），但释放进程句柄失败') from exc
            return process.pid

    def close(self) -> None:
        with self._lock:
            if self._desktop is not None:
                self._desktop.hide()
                if self._companion is not None:
                    self._companion.close()
                    self._companion = None
                self._desktop.close()
                self._desktop = None
