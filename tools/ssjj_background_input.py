r"""Exercise the background input hook channel on a running SSJJ battle.

Run with the project path (same as other tools):

    $env:PYTHONPATH = "$PWD/.deps;$PWD/src"
    C:\Python313\python.exe tools/ssjj_background_input.py status
    C:\Python313\python.exe tools/ssjj_background_input.py hold --keys W,Space --ms 800
    C:\Python313\python.exe tools/ssjj_background_input.py release

The tool never starts the game and never touches the UI. It only attaches to one
verified battle instance, so `status` also proves whether the battle polls the
hooked keyboard queries at all.
"""

import argparse
import json
import sys
import time

import psutil

from macroflow.execution.ssjj_input_hooks import (
    DEFAULT_LEASE_MS, KEYS, InputHookUnavailable, battle_pids, desktop_battle, open_input_hooks,
)


def _pid(value):
    try:
        pid = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('PID 必须是整数') from exc
    if pid <= 0:
        raise argparse.ArgumentTypeError('PID 必须为正数')
    return pid


def _target(args):
    if args.pid is not None:
        return args.pid
    pids = battle_pids()
    if len(pids) != 1:
        raise InputHookUnavailable('需要恰好一个战斗进程（当前 %d 个），可用 --pid 明确指定' % len(pids))
    return pids[0]


def _names(value):
    names = [name.strip() for name in value.split(',') if name.strip()]
    if not names or any(name not in KEYS for name in names):
        raise argparse.ArgumentTypeError('可用按键：' + ', '.join(sorted(KEYS)))
    if len(set(names)) != len(names):
        raise argparse.ArgumentTypeError('按键不能重复')
    return names


def _open(args):
    process, hwnd = desktop_battle(_target(args))
    return process, hwnd, open_input_hooks(process, hwnd)


def _dump(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)


def command_status(args):
    process, hwnd, session = _open(args)
    try:
        status = session.status()
        _dump({'pid': process.pid, 'hwnd': hwnd, 'armed': status.get('armed'),
               'hooks': status.get('hooks'), 'calls': status.get('calls'),
               'keys': status.get('keys'), 'failure': status.get('failure')})
    finally:
        session.close()


def command_hold(args):
    process, hwnd, session = _open(args)
    try:
        deadline = time.monotonic() + args.ms / 1000
        while time.monotonic() < deadline:
            session.set_keys(args.keys, lease_ms=min(DEFAULT_LEASE_MS, max(20, int((deadline - time.monotonic()) * 1000) + 100)))
            time.sleep(min(.2, max(0.0, deadline - time.monotonic())))
        session.release_all()
        _dump({'pid': process.pid, 'hwnd': hwnd, 'held': args.keys, 'ms': args.ms,
               'released': session.status().get('keys')})
    finally:
        session.close()


def command_release(args):
    process, hwnd, session = _open(args)
    try:
        session.release_all()
        _dump({'pid': process.pid, 'hwnd': hwnd, 'released': session.status().get('keys')})
    finally:
        session.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description='SSJJ 后台输入钩子诊断（只附加已验证的战斗进程）')
    parser.add_argument('--pid', type=_pid, help='战斗进程 PID；省略时要求恰好一个战斗实例')
    subparsers = parser.add_subparsers(dest='command', required=True)
    status = subparsers.add_parser('status', help='附加、确认钩子并打印状态')
    status.set_defaults(handler=command_status)
    hold = subparsers.add_parser('hold', help='按住按键指定毫秒后释放')
    hold.add_argument('--keys', type=_names, default=['W'], help='逗号分隔，如 W,Space')
    hold.add_argument('--ms', type=int, default=800, help='按住时长（20-10000 毫秒）')
    hold.set_defaults(handler=command_hold)
    release = subparsers.add_parser('release', help='释放后台按键')
    release.set_defaults(handler=command_release)
    args = parser.parse_args(argv)
    if getattr(args, 'ms', 20) < 20 or getattr(args, 'ms', 20) > 10000:
        parser.error('--ms 必须在 20 到 10000 之间')
    try:
        args.handler(args)
    except (InputHookUnavailable, RuntimeError, OSError, ValueError, psutil.Error) as exc:
        print(f'后台输入钩子不可用：{exc}', file=sys.stderr, flush=True)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
