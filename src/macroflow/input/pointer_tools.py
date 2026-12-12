"""Read-only desktop inspection and coordinate capture state."""
from dataclasses import dataclass

from macroflow.input.wininput import user32, window_from_point


@dataclass
class CoordinateRead:
    active: bool = True
    position: tuple[int, int] = (0, 0)

    def update(self, point, *, copy=False, cancel=False) -> str | None:
        if not self.active:
            return None
        self.position = tuple(map(int, point))
        if copy or cancel:
            self.active = False
        return f'{self.position[0]}, {self.position[1]}' if copy and not cancel else None


def capture_shortcuts() -> tuple[bool, bool]:
    down = lambda vk: bool(user32.GetAsyncKeyState(vk) & 0x8000)
    return down(0x11) and down(0x43), down(0x1B)


def inspect_pointer_window(x: int, y: int) -> str:
    info = window_from_point(int(x), int(y))
    if info is None:
        return '此位置没有可读取的窗口。'
    name = info.process_path.replace('\\', '/').rsplit('/', 1)[-1]
    return '\n'.join((f'进程：{name or "不可读取"}', f'标题：{info.title}',
                      f'路径：{info.process_path or "不可读取"}',
                      f'窗口类：{info.class_name}   HWND：{info.hwnd}'))
