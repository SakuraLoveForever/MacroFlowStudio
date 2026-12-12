"""Read MacroFlow session logs and save opt-in command-line playback logs."""
from __future__ import annotations

import argparse
from collections import deque
from datetime import date, datetime, timedelta
import json
import re
import sys
import threading

from .core import storage
from .services.log_store import SessionLogStore


_DAY = r'[0-9]{4}-[0-9]{2}-[0-9]{2}'
_STAMP = r'(?:[01][0-9]|2[0-3])-[0-5][0-9]-[0-5][0-9]-[0-9]{3}_[0-9]+'
_SESSION = re.compile(rf'{_DAY}_{_STAMP}')
_FILE = re.compile(rf'MacroFlow_(?:(?P<stream>trace|global)_)?(?P<stamp>{_STAMP})\.log')
_STREAMS = ('event', 'trace', 'global')
_stamp_lock = threading.Lock()
_last_stamp: datetime | None = None


def _is_link(path) -> bool:
    return path.is_symlink() or path.is_junction()


class _CliLogStore(SessionLogStore):
    def _append(self, path, header, text) -> None:
        if not any(_is_link(candidate) for candidate in (self.root, self.directory, path)):
            super()._append(path, header, text)


def _new_store() -> SessionLogStore:
    global _last_stamp

    with _stamp_lock:
        stamp = datetime.now()
        if _last_stamp is not None and stamp - _last_stamp < timedelta(milliseconds=1):
            stamp = _last_stamp + timedelta(milliseconds=1)
        while True:
            store = _CliLogStore(now=stamp)
            if _is_link(store.root) or _is_link(store.directory):
                raise ValueError('会话日志目录不能使用符号链接或目录联接。')
            if not any(path.exists(follow_symlinks=False)
                       for path in (store.event_path, store.trace_path, store.global_path)):
                _last_stamp = stamp
                return store
            stamp += timedelta(milliseconds=1)


def action_trace_message(event: dict) -> str:
    if 'index' not in event:
        return ''
    action = event.get('action') or {}
    return (f"行 {event['index'] + 1}/{event['total']} · {action.get('type', '未知')} · "
            f"等待 {event.get('waited_ms', 0):g}ms · 执行 {event.get('elapsed_ms', 0):g}ms")


class CliSessionLog:
    """Reuse Studio's session files while keeping CLI action traces redacted."""

    def __init__(self, enabled: bool):
        self._store = _new_store() if enabled else None

    def __enter__(self) -> CliSessionLog:
        return self

    def __exit__(self, *_exc) -> None:
        if self._store is not None:
            self._store.flush()

    def event(self, message: str) -> None:
        if self._store is not None:
            self._store.event(message)

    def handle(self, event: dict) -> None:
        if self._store is None:
            return
        kind = event.get('kind')
        text = str(event.get('text') or '')
        if kind == 'action_trace':
            self._store.trace(action_trace_message(event))
        elif kind == 'log' and event.get('key'):
            scope = 'script' if str(event['key']).startswith('script') else 'workflow'
            if text:
                self._store.global_event(scope, text)
        elif kind == 'started':
            self.event(f'[开始] {text}')
        elif kind == 'finished':
            detail = event.get('detail') or ('执行完成' if event.get('ok') else '执行失败')
            self.event(f'[结束] {detail}')
        elif kind in ('workflow_recovery', 'workflow_restarted'):
            self.event(str(event.get('detail') or text))
        elif kind in ('log', 'workflow_step', 'progress', 'busy', 'notice'):
            self.event(text)


def _is_log_directory(path) -> bool:
    return not _is_link(path) and path.is_dir()


def _sessions():
    root = storage.BASE_DIR / 'logs'
    sessions = {}
    if not _is_log_directory(root):
        return sessions
    try:
        folders = list(root.iterdir())
    except FileNotFoundError:
        return sessions
    for folder in folders:
        if not re.fullmatch(_DAY, folder.name) or not _is_log_directory(folder):
            continue
        try:
            date.fromisoformat(folder.name)
            files = list(folder.iterdir())
        except (ValueError, FileNotFoundError):
            continue
        for path in files:
            match = _FILE.fullmatch(path.name)
            if match is None or path.is_symlink() or not path.is_file():
                continue
            session = f"{folder.name}_{match['stamp']}"
            sessions.setdefault(session, {})[match['stream'] or 'event'] = path
    return sessions


def _list_logs(_args) -> int:
    sessions = _sessions()
    print(json.dumps([{'id': key, 'streams': [stream for stream in _STREAMS if stream in sessions[key]]}
                      for key in sorted(sessions, reverse=True)], ensure_ascii=False))
    return 0


def _tail_logs(args) -> int:
    if args.session is not None and not _SESSION.fullmatch(args.session):
        raise ValueError('请使用 logs list 中显示的日志会话 ID。')
    sessions = _sessions()
    session = args.session or max((key for key, streams in sessions.items() if args.stream in streams),
                                  default='')
    path = sessions.get(session, {}).get(args.stream)
    if path is None or _is_link(path) or not all(_is_log_directory(folder) for folder in path.parents[:2]):
        raise ValueError(f'找不到 {args.stream} 日志。请用 logs list 查看可用会话。')
    with path.open(encoding='utf-8', errors='replace') as log:
        lines = deque(log, maxlen=args.lines)
    sys.stdout.writelines(lines)
    return 0


def _line_count(value: str) -> int:
    try:
        count = int(value)
    except ValueError:
        count = 0
    if not 0 < count <= sys.maxsize:
        raise argparse.ArgumentTypeError('行数必须是正整数。')
    return count


def add_log_commands(commands) -> None:
    logs = commands.add_parser('logs', help='查看已保存的运行日志')
    actions = logs.add_subparsers(dest='logs_command', required=True)
    actions.add_parser('list', help='以 JSON 列出日志会话及已有日志类型').set_defaults(handler=_list_logs)
    tail = actions.add_parser('tail', help='读取日志末尾的文本')
    tail.add_argument('--stream', choices=_STREAMS, default='event', help='日志类型，默认 event')
    tail.add_argument('--session', metavar='ID', help='日志会话 ID，默认最近包含所选类型的会话')
    tail.add_argument('--lines', type=_line_count, metavar='N', default=50, help='末尾行数，默认 50')
    tail.set_defaults(handler=_tail_logs)
