"""Configure and run the local timed condition plugins from a terminal."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

from .core import storage
from .core.models import ensure_action_ids
from .core.modules import recognition_module_for_key, validate_executable_module_references


class _MissingWindow(Exception):
    pass


def _load_configs(settings):
    from .services.interval_plugins import SETTINGS_KEY

    configs = settings.get(SETTINGS_KEY, [])
    if not isinstance(configs, list):
        raise ValueError('定时插件设置必须是 JSON 数组。')
    return configs


def _print_json(value):
    print(json.dumps(value, ensure_ascii=False))
    return 0


def _list_plugins(_args):
    return _print_json(_load_configs(storage.load_app_settings()))


def _config_id(config):
    return str(config.get('id') or '') if isinstance(config, dict) else ''


def _check_unique_ids(configs):
    seen = set()
    for config in configs:
        key = _config_id(config)
        if key and key in seen:
            raise ValueError(f'定时插件 ID 重复：{key}')
        seen.add(key)


def _saved_configs():
    # Writers need the raw array. The general settings loader intentionally
    # falls back to defaults for unreadable settings, which is fine for reads.
    try:
        settings = json.loads(storage.SETTINGS_PATH.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    if not isinstance(settings, dict):
        raise ValueError('应用设置文件必须是 JSON 对象。')
    return _load_configs(settings)


def _validate_actions(actions, modules):
    from .services.actions import validate_action

    if not isinstance(actions, list) or any(not isinstance(row, dict) for row in actions):
        raise ValueError('定时插件动作必须是 JSON 对象数组。')
    ensure_action_ids(actions)
    ids = {row['action_id'] for row in actions}
    for row, action in enumerate(actions, 1):
        errors = validate_action(action, require_targets=True, action_ids=ids)
        if errors:
            raise ValueError(f'第 {row} 行：{errors[0]}')
        validate_executable_module_references(action, modules)


def _put_plugin(args):
    from .services.interval_plugins import SETTINGS_KEY, IntervalPluginService, recognition_condition

    data = json.loads(Path(args.path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('定时插件配置必须是 JSON 对象。')
    if 'id' in data and (not isinstance(data['id'], str) or not data['id'].strip()):
        raise ValueError('定时插件 ID 必须是非空字符串。')
    if not isinstance(data.get('name'), str) or not data['name'].strip():
        raise ValueError('请填写插件名称。')
    configs = _saved_configs()
    modules = storage.load_module_objects()
    editor = IntervalPluginService({}, save_settings=lambda: None, recognize=lambda _: False,
                                   perform=lambda _actions, _label: False, busy=lambda: False)
    editor.module_keys = set(modules)
    draft = {**editor.new_config(), **data}
    if draft['condition'] is not None:
        if not isinstance(draft['condition'], dict):
            raise ValueError('定时插件条件必须是 JSON 对象或 null。')
        draft['condition'] = recognition_condition(draft['condition'], modules)
    _validate_actions(draft['actions'], modules)
    saved = editor.save(draft).config
    key = saved['id']
    existing = [index for index, entry in enumerate(configs) if _config_id(entry) == key]
    if len(existing) > 1:
        raise ValueError(f'定时插件 ID 重复：{key}')
    updated = list(configs)
    if existing:
        updated[existing[0]] = saved
    else:
        updated.append(saved)
    storage.patch_app_settings({SETTINGS_KEY: updated})
    return _print_json(saved)


def _delete_plugin(args):
    from .services.interval_plugins import SETTINGS_KEY

    configs = _saved_configs()
    remaining = [entry for entry in configs if _config_id(entry) != args.id]
    if len(remaining) == len(configs):
        print(f'未找到定时插件：{args.id}', file=sys.stderr)
        return 1
    storage.patch_app_settings({SETTINGS_KEY: remaining})
    return _print_json({'id': args.id, 'deleted': True})


def _stop_status(stopped, deadline):
    if stopped():
        return 130
    if deadline is not None and time.monotonic() >= deadline:
        return 124
    return 0


def _run_interval(args, play_command, print_event):
    from .cli_logs import CliSessionLog
    from .core.display_dpi import enable_per_monitor_dpi_awareness
    from .execution.adventure_desktop import VK_F12, desktop_key_down
    from .execution.background_policy import apply_policy
    from .input.wininput import resolve_window_signature
    from .services.interval_plugins import SETTINGS_KEY, IntervalPluginService, module_condition_matches
    from .services.playback import PlaybackService

    deadline = time.monotonic() + args.timeout if args.timeout is not None else None
    settings = storage.load_app_settings()
    binding = settings.get('bound_window')

    def bound_hwnd():
        if binding is None:
            return None
        window = resolve_window_signature(binding) if isinstance(binding, dict) else None
        if window is None:
            raise _MissingWindow('未找到设置中绑定的窗口。')
        return window.hwnd

    enable_per_monitor_dpi_awareness()
    try:
        bound_hwnd()
    except _MissingWindow as exc:
        print(str(exc), file=sys.stderr)
        return 1
    configs = _load_configs(settings)
    if args.id is not None:
        configs = [config for config in configs if _config_id(config) == args.id]
    _check_unique_ids(configs)
    modules = storage.load_module_objects()

    def stopped():
        return desktop_key_down(VK_F12)

    def recognize(condition):
        if _stop_status(stopped, deadline):
            return False
        return module_condition_matches(recognition_module_for_key(str(condition.get('module_key') or ''), modules))

    with CliSessionLog(args.save_logs) as session_log:
        def on_event(event):
            session_log.handle(event)
            print_event(event, trace=args.trace)

        def on_log(message):
            on_event({'kind': 'log', 'text': message})

        playback = PlaybackService(on_event=on_event)
        apply_policy(playback.player, settings)
        playback.player.park_cursor_after_click = bool(settings.get('park_cursor_after_click', True))
        # Use only inline claims. The foreground command owns playback and never
        # starts the service's monitor or detached action workers.
        plugins = IntervalPluginService({SETTINGS_KEY: configs}, save_settings=lambda: None,
                                        recognize=recognize, perform=lambda _actions, _label: False,
                                        busy=lambda: playback.running, on_log=on_log,
                                        clock=time.monotonic)
        jobs = [config for config in plugins.configs()
                if config['enabled'] and config['condition'] and config['actions']]
        if not jobs:
            print('没有已启用且配置了条件和动作的定时插件。', file=sys.stderr)
            return 1
        try:
            on_log(f'定时插件已启动（{len(jobs)} 个）。按 F12 或 Ctrl+C 停止。')
            return _poll_jobs(plugins, playback, play_command, bound_hwnd, stopped, args.timeout, deadline)
        except KeyboardInterrupt:
            return 130
        except _MissingWindow as exc:
            print(str(exc), file=sys.stderr)
            return 1
        finally:
            plugins.disarm_all()


def _poll_jobs(plugins, playback, play_command, bound_hwnd, stopped, timeout, deadline):
    while True:
        if status := _stop_status(stopped, deadline):
            return status
        hit = plugins.claim_hit()
        status = 1
        if hit is not None:
            try:
                # Native recognition can take time. Recheck the stop key and
                # session deadline after the condition has returned.
                if status := _stop_status(stopped, deadline):
                    return status
                hwnd = bound_hwnd()
                if status := _stop_status(stopped, deadline):
                    return status
                label = hit['log_subject']
                status = play_command(
                    playback,
                    lambda: playback.play_actions(hit['actions'], label=label, hwnd=hwnd, script_name=label),
                    timeout=timeout, label=label, deadline=deadline,
                )
                if status in (124, 130) or playback.last_no_focus_blocked:
                    return status
            finally:
                hit['_plugin_complete'](status == 0)
        if status := _stop_status(stopped, deadline):
            return status
        remaining = 0.1 if deadline is None else min(0.1, max(0.0, deadline - time.monotonic()))
        time.sleep(remaining)


def _with_lock(handler, execution_lock):
    def run(args):
        with execution_lock(storage.BASE_DIR) as acquired:
            if not acquired:
                print('另一个命令行进程正在使用工作区。', file=sys.stderr)
                return 1
            return handler(args)
    return run


def add_interval_commands(commands, execution_lock, seconds_type, play_command, print_event):
    interval = commands.add_parser('interval', help='配置或运行定时条件插件')
    jobs = interval.add_subparsers(dest='interval_command', required=True)
    jobs.add_parser('list', help='输出定时插件的 JSON 配置').set_defaults(handler=_list_plugins)
    put = jobs.add_parser('put', help='从 JSON 创建或替换一个定时插件')
    put.add_argument('path', metavar='FILE')
    put.set_defaults(handler=_with_lock(_put_plugin, execution_lock))
    delete = jobs.add_parser('delete', help='按 ID 删除定时插件')
    delete.add_argument('id', metavar='ID')
    delete.set_defaults(handler=_with_lock(_delete_plugin, execution_lock))
    run = jobs.add_parser('run', help='在当前终端运行已启用的定时插件')
    run.add_argument('id', nargs='?', metavar='ID', help='只运行指定 ID，默认运行全部已启用项')
    run.add_argument('--timeout', type=seconds_type, metavar='SECONDS', help='运行时限')
    run.add_argument('--trace', action='store_true', help='输出动作行号、类型和耗时')
    run.add_argument('--save-logs', action='store_true', help='将本次执行写入会话日志')
    run.set_defaults(handler=_with_lock(lambda args: _run_interval(args, play_command, print_event),
                                        execution_lock))
