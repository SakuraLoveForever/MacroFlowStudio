"""Explicitly calibrated native background routes; no capture or foreground input."""
import json
import math
from pathlib import Path

import win32gui
import win32process

from macroflow.input.wininput import get_window_info
from .adventure_recovery import game_processes


def _surface(pid, identity=None, hwnd=None, size=None):
    lobbies = game_processes({'airlobbypreloader.exe'})
    if len(lobbies) != 1 or lobbies[0].pid != pid:
        raise RuntimeError('需要且只能有一个指定的游戏大厅')
    process = lobbies[0]
    current = (pid, process.create_time())
    if identity is not None and current != identity:
        raise RuntimeError('大厅进程身份已变化')
    candidates = {}

    def visit(handle, _):
        if (win32gui.IsWindowVisible(handle)
                and win32gui.GetClassName(handle) == 'ApolloRuntimeContentWindow'
                and win32process.GetWindowThreadProcessId(handle)[1] == pid):
            surface = get_window_info(handle)
            if surface is not None and min(surface.client_size) > 0:
                candidates[handle] = surface

    def top(handle, _):
        visit(handle, None)
        win32gui.EnumChildWindows(handle, visit, None)

    win32gui.EnumWindows(top, None)
    if len(candidates) != 1:
        raise RuntimeError('未找到唯一可见的大厅内容窗口')
    surface = next(iter(candidates.values()))
    if hwnd is not None and surface.hwnd != hwnd:
        raise RuntimeError('大厅内容窗口已变化')
    if size is not None and tuple(surface.client_size) != tuple(size):
        raise RuntimeError('大厅客户区尺寸与标定不一致，请重新标定')
    return current, surface


def _check_stop(stopped):
    if stopped.is_set():
        raise InterruptedError('周成就路线已停止')


def _click(pid, identity, surface, x, y, stopped):
    """Same native messages as the existing background backend, with ownership checks."""
    position = y << 16 | x
    pressed = False

    def deliver(message, keys):
        nonlocal pressed
        _surface(pid, identity, surface.hwnd, surface.client_size)
        if message != 0x0202:
            _check_stop(stopped)
        if message == 0x0201:
            pressed = True
        # A zero LRESULT is a successful dispatch, not a failed click.
        win32gui.SendMessageTimeout(surface.hwnd, message, keys, position, 0x22, 400)

    deliver(0x0200, 0)
    try:
        _check_stop(stopped)
        # Delivery may succeed even when its response times out. Never repeat down.
        deliver(0x0201, 1)
        stopped.wait(.05)
    finally:
        if pressed:
            # Cancellation still releases an owned button, never a replacement window.
            deliver(0x0202, 0)
    _check_stop(stopped)


class WeeklyRoutes:
    def __init__(self, path):
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(data, dict) or set(data) != {'version', 'client_size', 'modes'}:
            raise ValueError('路线字段无效')
        if type(data['version']) is not int or data['version'] != 1:
            raise ValueError('路线版本无效')
        size = data['client_size']
        if not isinstance(size, list) or len(size) != 2 or any(type(v) is not int or not 0 < v < 32768 for v in size):
            raise ValueError('路线客户区尺寸无效')
        modes = data['modes']
        if not isinstance(modes, dict) or not modes:
            raise ValueError('路线没有模式')
        for key, steps in modes.items():
            if not key.isascii() or not key.isdigit() or str(int(key)) != key or int(key) <= 0:
                raise ValueError('路线模式 ID 无效')
            if not isinstance(steps, list) or not steps:
                raise ValueError('每个模式必须至少标定一个步骤')
            for step in steps:
                if not isinstance(step, dict) or set(step) != {'x', 'y', 'wait'}:
                    raise ValueError('路线步骤字段无效')
                if (type(step['x']) is not int or type(step['y']) is not int
                        or not 0 <= step['x'] < size[0] or not 0 <= step['y'] < size[1]):
                    raise ValueError('路线坐标不在客户区内')
                delay = step['wait']
                if type(delay) not in (int, float) or not math.isfinite(delay) or not 0 <= delay <= 300:
                    raise ValueError('路线等待时间必须在 0–300 秒内')
        self.size = tuple(size)
        self._routes = {int(k): tuple(dict(s) for s in v) for k, v in modes.items()}
        self.modes = frozenset(self._routes)

    def play(self, pid, mode_id, stopped):
        """Dispatch one route once; dispatch is not evidence of a successful join."""
        if type(mode_id) is not int or mode_id not in self.modes:
            raise ValueError('该模式尚未标定')
        _check_stop(stopped)
        identity, surface = _surface(pid, size=self.size)
        _check_stop(stopped)
        for step in self._routes[mode_id]:
            _check_stop(stopped)
            _, current = _surface(pid, identity, surface.hwnd, self.size)
            _check_stop(stopped)
            _click(pid, identity, current, step['x'], step['y'], stopped)
            if stopped.wait(step['wait']):
                raise InterruptedError('周成就路线已停止')
        _check_stop(stopped)


def calibrate(path, modes):
    """Record only cursor positions explicitly submitted at the console; never click."""
    path = Path(path)
    if path.exists():
        raise FileExistsError('路线文件已存在；请使用新的文件名')
    lobbies = game_processes({'airlobbypreloader.exe'})
    if len(lobbies) != 1:
        raise RuntimeError('请只保留一个已登录的游戏大厅')
    identity, surface = _surface(lobbies[0].pid)
    data = {'version': 1, 'client_size': list(surface.client_size), 'modes': {}}
    for mode, label in modes.items():
        if type(mode) is not int or mode <= 0:
            raise ValueError('模式 ID 无效')
        print(f'{label}（模式 {mode}）：从大厅开始，依次标定到参战的点击。手动操作推进页面。')
        steps = []
        while True:
            text = input('把鼠标放在下一控件上，回车记录（等待 1 秒）；输入秒数指定等待；done 结束此模式：').strip()
            if text == 'done':
                if not steps:
                    raise ValueError('模式没有标定步骤')
                break
            delay = float(text) if text else 1.
            if not math.isfinite(delay) or not 0 <= delay <= 300:
                raise ValueError('等待时间必须在 0–300 秒内')
            _, current = _surface(identity[0], identity, surface.hwnd, surface.client_size)
            x, y = win32gui.ScreenToClient(current.hwnd, win32gui.GetCursorPos())
            if not 0 <= x < surface.client_size[0] or not 0 <= y < surface.client_size[1]:
                raise ValueError('鼠标不在大厅客户区内')
            steps.append({'x': x, 'y': y, 'wait': delay})
            print(f'已记录步骤 {len(steps)}：({x}, {y})，等待 {delay:g} 秒；请自行推进页面。')
        data['modes'][str(mode)] = steps
    if not data['modes']:
        raise ValueError('没有需要标定的模式')
    with path.open('x', encoding='utf-8') as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write('\n')
    loaded = WeeklyRoutes(path)
    print(f'路线已保存：{path.resolve()}；{path.stat().st_size} 字节；模式 {sorted(loaded.modes)}；未发送任何输入。')
    return loaded
