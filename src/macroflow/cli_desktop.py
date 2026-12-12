"""Record user input and manage the saved target without opening Studio."""
from dataclasses import asdict
import argparse
import json
import math
import ntpath
import os
from pathlib import Path
import signal
import struct
import sys
import tempfile
import threading
import time


def _json_output(value):
    print(json.dumps(value, ensure_ascii=False))
    return 0


def _error(message, status=2):
    print(str(message), file=sys.stderr)
    return status


def _hwnd(value):
    try:
        number = int(value, 16 if value.lower().startswith('0x') else 10)
    except ValueError:
        number = 0
    if not 0 < number < 1 << (8 * struct.calcsize('P')):
        raise argparse.ArgumentTypeError('窗口句柄必须是有效的十进制数或 0x 十六进制数')
    return number


def _seconds(value):
    try:
        seconds = float(value)
    except ValueError:
        seconds = 0
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError('录制时长必须是大于 0 的有限秒数')
    return seconds


def _list_windows(_args):
    from .core.display_dpi import enable_per_monitor_dpi_awareness
    from .input.wininput import enum_windows

    enable_per_monitor_dpi_awareness()
    return _json_output([asdict(window) for window in enum_windows()])


def _bind_window(args, execution_lock):
    from .input.wininput import enum_windows

    windows = enum_windows()
    selected = next((window for window in windows if window.hwnd == args.hwnd), None)
    if selected is None:
        return _error('未找到该窗口。请用 window list 查看当前句柄。')
    process_path = ntpath.normcase(selected.process_path)
    matches = [window for window in windows if window.title == selected.title
               and (not selected.class_name or window.class_name == selected.class_name)
               and (not process_path or ntpath.normcase(window.process_path) == process_path)]
    if len(matches) != 1:
        return _error('多个窗口的绑定签名相同，无法保存唯一目标。')
    signature = {'hwnd': selected.hwnd, 'title': selected.title,
                 'class_name': selected.class_name, 'process_path': selected.process_path}
    return _save_window_binding(signature, execution_lock)


def _save_window_binding(signature, execution_lock):
    from .core import storage

    with execution_lock(storage.BASE_DIR) as acquired:
        if not acquired:
            return _error('另一个命令行进程正在使用工作区。', 1)
        storage.patch_app_settings({'bound_window': signature})
    return _json_output(signature)


def _record_target(hwnd, binding):
    from .input import wininput

    if hwnd is not None:
        window = next((item for item in wininput.enum_windows() if item.hwnd == hwnd), None)
        if window is None:
            raise ValueError('未找到指定窗口。请用 window list 查看当前句柄。')
        return window
    if binding is not None:
        window = wininput.resolve_window_signature(binding) if isinstance(binding, dict) else None
        if window is None:
            raise ValueError('未找到已绑定的窗口。请指定 --window 或先取消绑定。')
        return window
    return wininput.get_foreground_window_info()


def _record_keys(settings):
    from .input.recorder import SKIP_VKS

    keys = set(SKIP_VKS)
    bindings = settings.get('hotkey_scripts')
    if isinstance(bindings, list):
        for binding in bindings:
            if not isinstance(binding, dict) or not binding.get('enabled', True):
                continue
            try:
                vk = int(binding.get('vk') or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if 0 < vk < 256:
                keys.add(vk)
    return keys


def _save_recording(output, mode, screen, actions):
    from .core import storage
    from .core.models import MacroScript, ensure_action_ids

    ensure_action_ids(actions)
    script = MacroScript(name=output.stem, actions=actions,
                         settings={'record_mode': mode, 'recorded_screen': screen})
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / output.name
        storage.save_script(script, staged)
        # On Windows rename fails if the destination appeared after recording started.
        staged.rename(output)


def _capture(args, settings, hwnd):
    from .input.input_guard import VK_F8, VK_F12
    from .services.recording import RecordingService

    service = RecordingService()
    stopped = threading.Event()
    reason = 'elapsed'
    interrupted = False

    def interrupt(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    def on_key(vk, pressed, injected, _at):
        nonlocal reason
        if not pressed or injected:
            return
        if vk == VK_F12:
            reason = 'f12'
            stopped.set()
        elif vk == VK_F8 and reason != 'f12':
            reason = 'f8'
            stopped.set()

    service.recorder.on_key = on_key
    # Defer console interrupts until the existing recorder releases its hooks.
    previous_sigint = None
    if threading.current_thread() is threading.main_thread():
        previous_sigint = signal.signal(signal.SIGINT, interrupt)
    try:
        try:
            service.start(mode=args.mode, target_hwnd=hwnd, relative_requires_center_lock=bool(hwnd),
                          filter_vks=_record_keys(settings))
            print(f'录制全局键鼠输入，最长 {args.seconds:g} 秒。F8 保存，F12 或 Ctrl+C 取消。',
                  file=sys.stderr, flush=True)
            deadline = time.monotonic() + args.seconds
            while service.running and not stopped.is_set() and not interrupted:
                if service.recorder.limit_reached:
                    reason = 'limit'
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                stopped.wait(min(left, .1))
        except KeyboardInterrupt:
            interrupted = True
        finally:
            result = service.stop()
    finally:
        if previous_sigint is not None:
            signal.signal(signal.SIGINT, previous_sigint)
    return ('ctrl-c' if interrupted else reason), result


def _start_recording(args, execution_lock):
    from .core import storage
    from .core.display_dpi import enable_per_monitor_dpi_awareness
    from .input import wininput

    output = Path(args.output).expanduser().absolute()
    if output.suffix.casefold() not in {'.py', '.json'}:
        return _error('录制输出必须使用 .py 或 .json 扩展名。')
    try:
        with execution_lock(storage.BASE_DIR) as acquired:
            if not acquired:
                return _error('另一个命令行进程正在录制或执行脚本。', 1)
            if os.path.lexists(output):
                return _error(f'录制输出已存在：{output}')
            settings = storage.load_app_settings()
            enable_per_monitor_dpi_awareness()
            window = _record_target(args.window, settings.get('bound_window'))
            hwnd = window.hwnd if window is not None else None
            screen = wininput.get_monitor_rect_for_window(hwnd) or wininput.get_primary_screen_rect()
            reason, result = _capture(args, settings, hwnd)
            if reason in ('f12', 'ctrl-c'):
                return _error('已取消录制。', 130)
            actions = result['actions']
            if not actions:
                return _error('本次未录到可回放的键鼠动作。', 1)
            _save_recording(output, args.mode, screen, actions)
    except KeyboardInterrupt:
        return _error('已取消录制。', 130)
    except (OSError, RuntimeError, ValueError) as exc:
        return _error(exc, 1)
    return _json_output({'path': str(output), 'action_count': len(actions), 'reason': reason,
                         'limit_reached': result['limit_reached'],
                         'unsupported_buttons': result['unsupported_buttons']})


def add_desktop_commands(commands, execution_lock):
    """Attach CLI-only recording and window commands to the application parser."""
    record = commands.add_parser('record', help='录制键鼠动作到脚本文件')
    records = record.add_subparsers(dest='record_command', required=True)
    start = records.add_parser('start', help='开始录制，F8 保存，F12 取消',
                               description='录制全局键鼠输入。目标窗口用于坐标和模式参考。')
    start.add_argument('output', metavar='OUTPUT.py|.json')
    start.add_argument('--seconds', type=_seconds, required=True, metavar='N', help='最长录制时间（秒）')
    start.add_argument('--mode', choices=('auto', 'absolute', 'relative'), default='auto')
    start.add_argument('--window', type=_hwnd, metavar='HWND', help='本次录制的参考窗口句柄')
    start.set_defaults(handler=lambda args: _start_recording(args, execution_lock))

    window = commands.add_parser('window', help='查看窗口和管理目标绑定')
    windows = window.add_subparsers(dest='window_command', required=True)
    windows.add_parser('list', help='列出当前可见窗口并输出 JSON').set_defaults(handler=_list_windows)
    bind = windows.add_parser('bind', help='保存指定窗口的绑定签名')
    bind.add_argument('hwnd', type=_hwnd, metavar='HWND')
    bind.set_defaults(handler=lambda args: _bind_window(args, execution_lock))
    windows.add_parser('unbind', help='清除保存的窗口绑定').set_defaults(
        handler=lambda _args: _save_window_binding(None, execution_lock))
