"""Inspect and update local modules and selected configuration from the CLI."""
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

from .core import storage
from .core.models import ACTION_ID_KEY
from .core.modules import recognition_module_for_key
from .services import app_preferences, plugin_settings


def _print(value):
    print(json.dumps(value, ensure_ascii=False))
    return 0


def _read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _list_modules(_args):
    return _print([
        {'key': key, 'name': obj.get('name') or key, 'kind': obj.get('module_kind'),
         'category': obj.get('category'), 'enabled': obj.get('enabled', True),
         **{field: obj[field] for field in ('recognize', 'recognition_key') if obj.get(field)}}
        for key, obj in storage.load_module_objects().items()
    ])


def _module_key_or_name(key):
    modules = storage.load_module_objects()
    if key in modules:
        return key, modules
    matches = [candidate for candidate, obj in modules.items() if obj.get('name') == key]
    if not matches:
        raise ValueError(f'模块不存在：{key}')
    if len(matches) != 1:
        raise ValueError(f'模块名称不唯一，请使用模块 ID：{key}')
    return matches[0], modules


def _show_module(args):
    key, modules = _module_key_or_name(args.key)
    return _print(modules[key])


def _probe_module(args):
    from cv2 import error as OpenCVError

    from .services.module_probe import recognize_module_once

    key, modules = _module_key_or_name(args.key)
    target = recognition_module_for_key(key, modules)
    try:
        with redirect_stdout(sys.stderr):
            matched, detail = recognize_module_once(target, image_path=args.image)
    except (OpenCVError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    _print({'matched': matched, 'detail': detail})
    return 0 if matched else 1


def _put_module(args):
    from .services.actions import validate_action

    return _print(storage.put_module_object(args.key, _read_json(args.path), validate_action=validate_action))


def _module_input_path(path: str) -> Path:
    # Explicit command paths must not use the recovery rules for saved references.
    return (storage.BASE_DIR / path).resolve()


def _module_references(args):
    from .services.module_library import configured_script_files, find_module_references

    key, _ = _module_key_or_name(args.key)
    paths = (list(dict.fromkeys(_module_input_path(path) for path in args.scripts))
             if args.scripts else configured_script_files())
    references = find_module_references(key, paths, strict=bool(args.scripts))
    rows = []
    for reference in references:
        action_id = reference['action'].get(ACTION_ID_KEY)
        rows.append({'path': str(reference['path']), 'row': reference['index'] + 1,
                     'action_id': action_id.strip() or None if isinstance(action_id, str) else None})
    return _print(rows)


def _module_images(args):
    from .services.module_library import image_inventory

    directory = _module_input_path(args.directory) if args.directory is not None else None
    if directory is not None and not directory.is_dir():
        raise ValueError(f'图片目录不存在：{args.directory}')
    return _print(image_inventory(storage.load_module_objects(), directory, args.status))


def _locked(handler, execution_lock):
    def call(args):
        with execution_lock(storage.BASE_DIR) as acquired:
            if not acquired:
                print('另一个命令行进程正在运行，暂不能写入配置。', file=sys.stderr)
                return 1
            return handler(args)
    return call


def _show_plugin_config(args):
    if args.plugin is None:
        from .services.workflow import PLUGIN_LABELS

        return _print([
            {'key': key, 'label': PLUGIN_LABELS.get(key, key),
             'fields': list(plugin_settings.get_plugin_settings(key))}
            for key in plugin_settings.PLUGIN_KEYS
        ])
    return _print(plugin_settings.get_plugin_settings(args.plugin))


def _write_plugin_config(args):
    current = plugin_settings.get_plugin_settings(args.plugin)
    if not current:
        raise ValueError(f'此插件的运行配置不由本命令管理：{args.plugin}')
    changes = _read_json(args.path)
    if not isinstance(changes, dict):
        raise ValueError('插件参数必须是 JSON 对象。')
    if unknown := changes.keys() - current.keys():
        raise ValueError('未知插件参数：' + '、'.join(sorted(unknown)))
    return _print(plugin_settings.save_plugin_settings(args.plugin, {**current, **changes}))


def _get_config(args):
    return _print(app_preferences.get_preference(args.key))


def _set_config(args):
    return _print(app_preferences.set_preference(args.key, _read_json(args.path)))


def add_settings_commands(commands, execution_lock):
    module = commands.add_parser('module', help='管理本地模块')
    modules = module.add_subparsers(dest='module_command', required=True)
    modules.add_parser('list', help='列出模块 ID、类型和状态').set_defaults(handler=_list_modules)
    show = modules.add_parser('show', help='读取模块 JSON 定义')
    show.add_argument('key', help='模块 ID 或唯一名称')
    show.set_defaults(handler=_show_module)
    put = modules.add_parser('put', help='以指定 ID 新建或更新模块')
    put.add_argument('key', help='模块 ID')
    put.add_argument('path', help='模块 JSON 文件')
    put.set_defaults(handler=_locked(_put_module, execution_lock))
    probe = modules.add_parser('probe', help='试验一次模块识别并输出 JSON')
    probe.add_argument('key', help='模块 ID 或唯一名称')
    probe.add_argument('--image', metavar='FILE', type=Path, help='用已保存的截图代替实时桌面')
    probe.set_defaults(handler=_probe_module)
    references = modules.add_parser('references', help='列出引用模块的脚本和行号')
    references.add_argument('key', help='模块 ID 或唯一名称')
    references.add_argument('scripts', metavar='SCRIPT', nargs='*', help='脚本路径，省略时扫描配置的脚本目录')
    references.set_defaults(handler=_module_references)
    images = modules.add_parser('images', help='列出模块图片及采用情况')
    images.add_argument('--directory', metavar='DIR', help='图片目录，省略时使用模块管理设置')
    images.add_argument('--status', choices=('all', 'adopted', 'unused'), default='all')
    images.set_defaults(handler=_module_images)

    config = commands.add_parser('config', help='管理工作流插件和应用设置')
    settings = config.add_subparsers(dest='config_command', required=True)
    plugin = settings.add_parser('plugin', help='列出插件或读写一个工作流插件的配置')
    plugin.add_argument('plugin', nargs='?', choices=plugin_settings.PLUGIN_KEYS)
    plugin.add_argument('path', nargs='?', help='覆盖指定字段的 JSON 文件')
    write_plugin = _locked(_write_plugin_config, execution_lock)
    plugin.set_defaults(handler=lambda args: write_plugin(args) if args.path else _show_plugin_config(args))
    get = settings.add_parser('get', help='读取一个应用设置或列出所有支持的设置')
    get.add_argument('key', nargs='?', choices=app_preferences.PREFERENCE_KEYS)
    get.set_defaults(handler=_get_config)
    set_config = settings.add_parser('set', help='写入一个应用设置')
    set_config.add_argument('key', choices=app_preferences.PREFERENCE_KEYS)
    set_config.add_argument('path', help='包含新值的 JSON 文件')
    set_config.set_defaults(handler=_locked(_set_config, execution_lock))
