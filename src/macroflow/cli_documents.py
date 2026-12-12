"""Manage local documents and script plugins without starting Studio."""
import json
from pathlib import Path


def _print(value):
    print(json.dumps(value, ensure_ascii=False))
    return 0


def _plugin_info(plugin):
    return {"name": plugin.name, "kind": plugin.kind, "description": plugin.description,
            "path": str(plugin.path), "entry": str(plugin.entry) if plugin.entry else None}


def _list_plugins(_args):
    from .core.external_plugins import discover_plugins

    return _print([_plugin_info(plugin) for plugin in discover_plugins()])


def _run_plugin(args, run_script):
    from .core.external_plugins import discover_plugins

    matches = [plugin for plugin in discover_plugins()
               if args.plugin in (plugin.name, plugin.path.name, str(plugin.path))]
    if len(matches) != 1:
        raise ValueError('请用插件的唯一名称或文件名指定一个本地插件。')
    if matches[0].kind != 'script' or matches[0].entry is None:
        raise ValueError('只有脚本插件可单独运行。')
    args.path = str(matches[0].entry)
    return run_script(args)


def _import_bundle(args):
    from .core.bundles import import_bundle

    kind, path = import_bundle(Path(args.path))
    return _print({"kind": kind, "path": str(path)})


def _export_bundle(args):
    from .core import storage
    from .core.bundles import export_bundle

    source = storage.resolve_path(args.path)
    destination = Path(args.destination)
    if args.kind == 'script':
        path = export_bundle(destination, script=storage.load_script(source), script_path=source)
    else:
        path = export_bundle(destination, workflow=storage.load_workflow(source))
    return _print({"kind": args.kind, "path": str(path)})


def _list_library(args):
    from .core import storage
    from .services.library import discover_library

    items = discover_library(storage.load_app_settings())
    return _print([
        {'kind': item.kind, 'path': str(item.path), 'name': item.name,
         'category': item.category, 'detail': item.detail}
        for item in items if args.kind is None or item.kind == args.kind
    ])


def _preview_library(args):
    from .core import storage
    from .services.execution_preview import execution_preview

    path = storage.resolve_path(args.path)
    if args.kind == 'workflow' and path.suffix.lower() == '.py':
        raise ValueError('请先用 workflow compile 将 工作流导出为 JSON，再预览。')
    modules = storage.load_module_objects() if args.kind == 'workflow' else None
    try:
        rows = execution_preview(args.kind, path, modules)
    except SyntaxError as exc:
        raise ValueError(f'脚本语法错误：第 {exc.lineno} 行 {exc.msg}') from None
    except (TypeError, AttributeError, OverflowError) as exc:
        raise ValueError(f'文档格式无效：{path}。{exc}') from None
    return _print([
        {'row': int(row), 'type': label, 'content': content, 'delay': delay}
        for row, label, content, delay in rows
    ])


def add_document_commands(commands, run_script, script_run_options):
    plugin = commands.add_parser('plugin', help='本地插件命令')
    plugins = plugin.add_subparsers(dest='plugin_command', required=True)
    plugins.add_parser('list', help='列出本地插件').set_defaults(handler=_list_plugins)
    run_plugin = plugins.add_parser('run', help='按名称运行本地脚本插件')
    run_plugin.add_argument('plugin')
    script_run_options(run_plugin)
    run_plugin.set_defaults(handler=lambda args: _run_plugin(args, run_script))

    bundle = commands.add_parser('bundle', help='脚本和工作流包命令')
    bundles = bundle.add_subparsers(dest='bundle_command', required=True)
    bundle_import = bundles.add_parser('import', help='导入脚本或工作流包')
    bundle_import.add_argument('path')
    bundle_import.set_defaults(handler=_import_bundle)
    bundle_export = bundles.add_parser('export', help='导出脚本或工作流包')
    bundle_export.add_argument('kind', choices=('script', 'workflow'))
    bundle_export.add_argument('path')
    bundle_export.add_argument('destination')
    bundle_export.set_defaults(handler=_export_bundle)

    library = commands.add_parser('library', help='查看脚本和工作流库')
    libraries = library.add_subparsers(dest='library_command', required=True)
    library_list = libraries.add_parser('list', help='列出文档并输出 JSON')
    library_list.add_argument('--kind', choices=('script', 'workflow'), help='只列出指定类型的文档')
    library_list.set_defaults(handler=_list_library)
    preview = libraries.add_parser('preview', help='预览文档的行号、类型、内容和等待时间')
    preview.add_argument('kind', choices=('script', 'workflow'))
    preview.add_argument('path')
    preview.set_defaults(handler=_preview_library)
