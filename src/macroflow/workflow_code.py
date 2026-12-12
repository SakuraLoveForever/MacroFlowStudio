"""Author an ordinary MacroFlow workflow in a local Python file."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Mapping
from contextlib import redirect_stdout
from hashlib import sha256
import json
from keyword import iskeyword
import multiprocessing
import os
from pathlib import Path
import runpy
import sys
import tempfile
import time
from uuid import NAMESPACE_URL, uuid5

from .core.models import DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS, JUMP_TARGET_KEYS, Workflow
from .core.python_source import prepare_python_source
from .core.workflow_plugins import PROCESS_ABSENCE_RESTART, process_absence_config
from .core.library_model import is_script_name
from .services.library import ScriptReferences


DEFAULT_WORKFLOW_BUILD_TIMEOUT = 30.0


def workflow(*steps: dict, name: str | None = None, use_saved_metadata: bool = True, **options) -> dict:
    """Build a workflow definition with ordered steps and optional Workflow fields."""
    definition = {**options, 'steps': list(steps)}
    if name is not None:
        definition['name'] = name
    if not use_saved_metadata:
        definition['_ignore_saved_metadata'] = True
    return definition


def _step_defaults(kind: str, repeats: int = 1) -> dict:
    defaults = {
        'repeats': 1, 'original_repeats': repeats, 'enabled': True,
        'repeat_interval_ms': DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS,
        'unlimited': kind == 'global_module',
    }
    if kind != 'plugin':
        defaults['before_ms'] = 0
    if kind == 'global_module':
        defaults['script'] = ''
    return defaults


def _step(kind: str, options: dict, **payload) -> dict:
    return {**_step_defaults(kind, options.get('repeats', 1)), **options, **payload, 'kind': kind}


def script(path: str | Path, **step) -> dict:
    """Add a library script by name, or by an explicit file path."""
    return _step('script', step, script=str(path))


def action(kind: str, *, step_id: str | None = None, step_options: dict | None = None, **fields) -> dict:
    from .core.action_catalog import action_spec

    item = {**action_spec(kind).factory(), **fields, 'type': kind}
    step = _step('script', step_options or {}, action=item)
    if step_id is not None:
        step['step_id'] = step_id
    return step


def account_login(account: str = "", *, server_id: int = 0, clear_page_cache: bool = True,
                  close_existing: bool = True, wait_for_lobby: bool = True, game_dir: str = "", **step) -> dict:
    """多账号直登步骤：account 可填账号 ID / UID / 备注名，留空使用默认账号。"""
    return action("ssjj_account_login", step_options=step, account_id=str(account or "").strip(),
                  server_id=int(server_id or 0), clear_page_cache=bool(clear_page_cache),
                  close_existing=bool(close_existing), wait_for_lobby=bool(wait_for_lobby),
                  game_dir=str(game_dir or "").strip())


def module(name: str, **step) -> dict:
    """Add a saved action module by its display name."""
    return _step('module', step, action=_module_binding(name, 'switch'))


def global_module(name: str, **step) -> dict:
    """Register a workflow-wide guard by its display name."""
    return _step('global_module', step, config=_module_binding(name, 'workflow_global'))


def _module_binding(name: str, category: str, modules: dict | None = None) -> dict:
    from .core.modules import action_module_key_for_name, module_action_for_key
    from .core.storage import load_module_objects, resolve_path

    if modules is None:
        modules = load_module_objects()
    key = action_module_key_for_name(name, modules)
    item = module_action_for_key(key, category, modules=modules)
    if item['template']:
        item['template'] = str(resolve_path(item['template']))
    item['module_name'] = modules[key]['name']
    return item


def watch_process(process_name: str, *, duration_ms: int = 60000, **step) -> dict:
    """Restart the workflow after a process has been missing for the given duration."""
    return _step('global_module', step, config=process_absence_config(process_name, duration_ms))


def plugin(key: str, **step) -> dict:
    return _step('plugin', step, plugin=key)


def _map_paths(value, transform):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            is_path = ((key == 'script' and ((value.get('kind') or 'script') == 'script'
                                             or value.get('type') == 'script_ref'))
                       or key in {'template', 'second_match_template', 'fallback_template', 'image_path'}
                       or (key == 'path' and value.get('type') == 'python_script'))
            if is_path and isinstance(item, (str, Path)) and str(item).strip():
                result[key] = transform(str(item).strip())
            else:
                result[key] = _map_paths(item, transform)
        return result
    if isinstance(value, (list, tuple)):
        return [_map_paths(item, transform) for item in value]
    return value


def _anchor_paths(value, folder: Path):
    return _map_paths(value, lambda path: str((folder / path).resolve()))


def _relative_path(path: Path, folder: Path) -> str:
    try:
        return Path(os.path.relpath(path, folder)).as_posix()
    except ValueError:  # Windows paths on separate volumes.
        return path.as_posix()


def workflow_metadata_path(source: Path) -> Path:
    """Companion data is not itself a workflow library entry."""
    return source.with_name(source.name + '.meta')


def _read_workflow_metadata(path: Path) -> dict:
    companion = workflow_metadata_path(path)
    if not companion.is_file():
        return {}
    try:
        data = json.loads(companion.read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get('rows'), list):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError(f'工作流配套数据格式无效：{companion.name}') from None
    return data


def save_workflow_source(destination: Path, source: bytes, metadata: bytes | None = None) -> None:
    """Create a source file and its optional companion without overwriting either."""
    files = [(destination, source)]
    if metadata is not None:
        files.insert(0, (workflow_metadata_path(destination), metadata))
    elif workflow_metadata_path(destination).exists():
        raise FileExistsError(workflow_metadata_path(destination))
    created = []
    try:
        for path, content in files:
            with path.open('xb') as handle:
                created.append(path)
                handle.write(content)
    except OSError:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise


def copy_workflow_source(source: Path, destination: Path) -> None:
    """Copy Python source bytes and retain the base for its managed file references."""
    source = source.resolve()
    destination = destination.absolute()
    content = source.read_bytes()
    data = _read_workflow_metadata(source)
    if data:
        folder = (source.parent / data.get('reference_base', '.')).resolve()
        base = _relative_path(folder, destination.parent.resolve())
        if base != '.':
            data['reference_base'] = base
        else:
            data.pop('reference_base', None)
        metadata = (_json_values(data) + '\n').encode('utf-8')
    else:
        metadata = None
    save_workflow_source(destination, content, metadata)


def _selector(step: dict, folder: Path) -> tuple[str, ...]:
    kind = step.get('kind') or 'script'
    if kind == 'module' or kind == 'global_module':
        item = step.get('config' if kind == 'global_module' else 'action') or {}
        if item.get('plugin') == PROCESS_ABSENCE_RESTART:
            return kind, PROCESS_ABSENCE_RESTART, item.get('process_name', '')
        return kind, item.get('module_name', ''), item.get('module_category', '')
    if kind == 'plugin':
        return kind, str(step.get('plugin', ''))
    if step.get('script'):
        return 'script', _relative_path((folder / str(step['script'])).resolve(), folder)
    return 'action', str((step.get('action') or {}).get('type', ''))


_ROW_METADATA_KEYS = {'step_id', 'original_repeats', 'repeat_start_action_id'}
_ACTION_METADATA_KEYS = {'action_id', *JUMP_TARGET_KEYS}


def _row_options(step: dict, folder: Path) -> dict:
    options = {key: value for key, value in step.items() if key not in _ROW_METADATA_KEYS}
    kind = options.pop('kind', 'script')
    options.pop('script', None)
    options.pop('plugin', None)
    if kind == 'module':
        options.pop('action', None)
    elif kind == 'global_module':
        config = options.pop('config', {})
        if config.get('plugin') == PROCESS_ABSENCE_RESTART:
            options['duration_ms'] = config.get('duration_ms', 60000)
    elif 'action' in options:
        options['action'] = {key: value for key, value in options['action'].items()
                             if key not in _ACTION_METADATA_KEYS}
        options['action'] = _map_paths(options['action'], lambda path: _relative_path(
            (folder / path).resolve(), folder))
    return options


def _json_values(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _fingerprint(step: dict, folder: Path) -> str:
    return sha256(_json_values(_row_options(step, folder)).encode('utf-8')).hexdigest()


def _same(left, right) -> bool:
    return type(left) is type(right) and left == right


def _kwargs(options: dict) -> str:
    if not options:
        return ''
    if any(not key.isidentifier() or iskeyword(key) for key in options):
        return f', **{options!r}'
    return ''.join(f', {key}={value!r}' for key, value in options.items())


def _render_step(saved: dict, kind: str, modules: dict | None, folder: Path,
                 script_reference: str | None) -> tuple[str, str, dict]:
    from .core.modules import action_module_name_for_key
    from .core.action_catalog import action_spec

    defaults = _step_defaults(kind, saved.get('repeats', 1))
    payload_keys = {'kind', 'script', 'plugin', 'action', 'config'}
    options = {key: value for key, value in saved.items()
               if key not in payload_keys | _ROW_METADATA_KEYS and not _same(value, defaults.get(key))}
    slot = 'config' if kind == 'global_module' else 'action'
    item = saved.get(slot)
    if kind in ('module', 'global_module'):
        item = item if isinstance(item, dict) else {}
        if kind == 'global_module' and item.get('plugin') == PROCESS_ABSENCE_RESTART:
            process = item.get('process_name', '')
            duration = item.get('duration_ms', 60000)
            baseline = watch_process(process, duration_ms=duration, **options)
            extra = f', duration_ms={duration!r}' if duration != 60000 else ''
            return 'watch_process', f'{process!r}{extra}{_kwargs(options)}', baseline
        key = str(item.get('module_key') or saved.get('script') or item.get('template') or '')
        name = action_module_name_for_key(key, modules)
        binding = _module_binding(name, 'workflow_global' if kind == 'global_module' else 'switch', modules)
        binding = _map_paths(binding, lambda path: _relative_path(Path(path), folder))
        return kind, f'{name!r}{_kwargs(options)}', _step(kind, options, **{slot: binding})
    if kind == 'plugin':
        key = saved['plugin']
        return 'plugin', f'{key!r}{_kwargs(options)}', plugin(key, **options)
    if saved.get('script'):
        path = saved['script']
        return 'script', f'{script_reference!r}{_kwargs(options)}', script(path, **options)
    action_type = item['type']
    base_fields = action_spec(action_type).factory()
    fields = {key: value for key, value in item.items() if key not in _ACTION_METADATA_KEYS | {'type'}
              and not _same(value, base_fields.get(key))}
    extra = f', step_options={options!r}' if options else ''
    return 'action', f'{action_type!r}{extra}{_kwargs(fields)}', action(action_type, step_options=options, **fields)


def _row_metadata(saved: dict, authored: dict, folder: Path) -> dict:
    metadata = {
        'selector': _selector(authored, folder), 'fingerprint': _fingerprint(authored, folder),
        'repeats': authored.get('repeats'),
    }
    slot = 'config' if authored['kind'] == 'global_module' else 'action'
    archived = saved.get(slot)
    current = authored.get(slot)
    payload = {key: value for key, value in saved.items()
               if key != slot and (key not in authored or not _same(value, authored[key]))}
    missing = {key: value for key, value in authored.items() if key not in saved}
    if payload:
        metadata['fields'] = payload
    if missing:
        metadata['omit'] = missing
    if isinstance(current, dict):
        if current.get('module_key'):
            metadata['module_key'] = current['module_key']
        if isinstance(archived, dict):
            if current.get('module_key'):
                if {key: value for key, value in archived.items() if key != 'action_id'} != current:
                    metadata['binding'] = archived
                elif 'action_id' in archived:
                    metadata['action_fields'] = {'action_id': archived['action_id']}
            else:
                metadata['action_fields'] = {key: value for key, value in archived.items()
                                             if key not in current or not _same(value, current[key])}
                metadata['action_defaults'] = {key: current[key] for key in metadata['action_fields'] if key in current}
                metadata['omit_action_fields'] = {key: value for key, value in current.items() if key not in archived}
    return metadata


def render_workflow_source(document: Workflow, destination: Path) -> tuple[bytes, bytes | None]:
    """Render editable Python and its separate execution metadata from a saved workflow."""
    from .core.storage import load_module_objects, resolve_path

    folder = destination.resolve().parent
    definition = document.to_dict()
    steps = definition.pop('steps')
    version = definition.pop('version')
    modules = load_module_objects() if any(step.get('kind') in ('module', 'global_module') for step in steps) else None
    imports = {'workflow'}
    lines = []
    metadata = []
    references = ScriptReferences()
    for number, source in enumerate(steps, 1):
        kind = source.get('kind') or 'script'
        if kind not in ('script', 'module', 'global_module', 'plugin'):
            raise ValueError(f'工作流第 {number} 行类型无效。')
        saved = _map_paths(source, lambda path: _relative_path(resolve_path(path).resolve(), folder))
        script_reference = None
        if kind == 'script' and saved.get('script'):
            script_reference = references.shorten(folder / saved['script'], folder)
        try:
            function, arguments, authored = _render_step(saved, kind, modules, folder, script_reference)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f'无法转换工作流第 {number} 行：{exc}') from exc
        imports.add(function)
        lines.append(f'        {function}({arguments}),')
        row = _row_metadata(saved, authored, folder)
        if script_reference is not None and is_script_name(script_reference):
            row['script_name'] = script_reference
        metadata.append(row)
    defaults = Workflow(name=destination.stem).to_dict()
    lines.extend(f'        {key}={value!r},' for key, value in definition.items() if not _same(value, defaults[key]))
    source = '\n'.join((f'from macroflow.workflow_code import {", ".join(sorted(imports))}', '', '',
                        'def build_workflow():', '    return workflow(', *lines, '    )', ''))
    return source.encode('utf-8'), (_json_values({'version': version, 'rows': metadata}) + '\n').encode('utf-8')


def _restore_fields(target: dict, fields: dict, omitted: dict) -> None:
    for key, value in omitted.items():
        if key in target and _same(target[key], value):
            del target[key]
    for key, value in fields.items():
        target.setdefault(key, value)


def _apply_metadata(step: dict, saved: dict) -> None:
    fields = dict(saved.get('fields', {}))
    if 'original_repeats' in fields:
        if (step.get('repeats') == saved.get('repeats')
                and step.get('original_repeats') == step.get('repeats')):
            step['original_repeats'] = fields['original_repeats']
        del fields['original_repeats']
    _restore_fields(step, fields, saved.get('omit', {}))
    slot = 'config' if step.get('kind') == 'global_module' else 'action'
    binding = step.get(slot)
    if saved.get('module_key') and binding.get('module_key') != saved['module_key']:
        raise ValueError('同名动作模块的定义已更换，无法匹配已保存的工作流绑定。')
    if 'binding' in saved:
        step[slot] = saved['binding']
    elif isinstance(binding, dict):
        _restore_fields(binding, {}, saved.get('action_defaults', {}))
        _restore_fields(binding, saved.get('action_fields', {}), saved.get('omit_action_fields', {}))


def _restore_workflow_metadata(raw: dict, path: Path, *, references: ScriptReferences | None = None) -> Path:
    previous = defaultdict(list)
    expected_scripts = {}
    data = {} if raw.pop('_ignore_saved_metadata', False) else _read_workflow_metadata(path)
    folder = (path.parent / data.get('reference_base', '.')).resolve()
    if data:
        raw.setdefault('version', data['version'])
        for row in data['rows']:
            selector = tuple(row['selector'])
            previous[selector].append(row)
            if 'script_name' in row:
                expected_scripts[row['script_name'].casefold()] = selector

    current = defaultdict(list)
    if references is None:
        references = ScriptReferences()
    for number, step in enumerate(raw['steps'], 1):
        if not isinstance(step, dict):
            raise ValueError(f'工作流第 {number} 行必须是字典。')
        reference = step.get('script')
        saved_selector = None
        if (step.get('kind') or 'script') == 'script' and isinstance(reference, str) and is_script_name(reference):
            saved_selector = expected_scripts.get(reference.casefold())
            expected = folder / saved_selector[1] if saved_selector else None
            try:
                step['script'] = str(references.resolve(reference, folder, expected=expected))
            except ValueError as exc:
                raise ValueError(f'工作流第 {number} 行：{exc}') from None
        current[saved_selector or _selector(step, folder)].append(step)
    for selector, rows in current.items():
        saved_rows = previous.get(selector)
        if not saved_rows:
            for occurrence, step in enumerate(rows, 1):
                identity = uuid5(NAMESPACE_URL, _json_values([*selector, occurrence])).hex
                step.setdefault('step_id', identity)
                item = step.get('config') if step.get('kind') == 'global_module' else step.get('action')
                if isinstance(item, dict) and item.get('type'):
                    item.setdefault('action_id', uuid5(NAMESPACE_URL, identity + ':action').hex)
            continue
        if len(rows) == len(saved_rows) == 1:
            _apply_metadata(rows[0], saved_rows[0])
            continue
        fingerprints = [_fingerprint(row, folder) for row in rows]
        if Counter(fingerprints) != Counter(row['fingerprint'] for row in saved_rows):
            raise ValueError('重复工作流步骤已更改，无法匹配已保存的参数。'
                             '确认可以使用模块库的现有参数后，可设置 use_saved_metadata=False。')
        by_fingerprint = defaultdict(deque)
        for row in saved_rows:
            by_fingerprint[row['fingerprint']].append(row)
        for step, fingerprint in zip(rows, fingerprints):
            _apply_metadata(step, by_fingerprint[fingerprint].popleft())
    return folder


def _build(path: Path) -> Workflow:
    from .services.actions import validate_action

    prepare_python_source(path.parent)
    namespace = runpy.run_path(str(path))
    build = namespace.get('build_workflow')
    if not callable(build):
        raise ValueError('工作流必须定义 build_workflow()。')
    definition = build()
    if isinstance(definition, Workflow):
        definition = definition.to_dict()
    if not isinstance(definition, Mapping):
        raise ValueError('build_workflow() 必须返回 Workflow 或包含 steps 的字典。')
    raw = dict(definition)
    raw.setdefault('name', path.stem)
    if not isinstance(raw.get('steps'), list) or not raw['steps']:
        raise ValueError('工作流必须包含至少一个步骤。')
    folder = _restore_workflow_metadata(raw, path)
    raw = _anchor_paths(raw, folder)
    for row, step in enumerate(raw['steps'], 1):
        if not isinstance(step, dict):
            raise ValueError(f'工作流第 {row} 行必须是字典。')
        kind = step.get('kind') or 'script'
        if kind not in ('script', 'module', 'global_module', 'plugin'):
            raise ValueError(f'工作流第 {row} 行类型无效。')
        if kind == 'script':
            raw_path = step.get('script')
            if raw_path and step.get('enabled', True):
                if not isinstance(raw_path, str) or not Path(raw_path).is_file():
                    raise ValueError(f'工作流第 {row} 行脚本不存在：{raw_path}')
            elif not raw_path:
                item = step.get('action')
                errors = validate_action(item, require_targets=True) if isinstance(item, dict) else ['请选择脚本或动作。']
                if errors:
                    raise ValueError(f'工作流第 {row} 行：{errors[0]}')
                reference = {'python_script': 'path', 'script_ref': 'script'}.get(item['type'])
                if reference and not Path(item[reference]).is_file():
                    raise ValueError(f'工作流第 {row} 行脚本不存在：{item[reference]}')
        if kind == 'plugin' and not step.get('plugin'):
            raise ValueError(f'工作流第 {row} 行没有插件名。')
    return Workflow.from_dict(raw)


def _build_worker(source: str, result) -> None:
    try:
        with redirect_stdout(sys.stderr):
            workflow = _build(Path(source))
        payload = json.dumps({'workflow': workflow.to_dict()}, ensure_ascii=False, allow_nan=False)
    except BaseException as exc:
        payload = json.dumps({'error': f'{type(exc).__name__}: {exc}'}, ensure_ascii=False)
    with result:
        result.send_bytes(payload.encode('utf-8'))


def load_python_workflow(source: Path, *, timeout: float, stopped) -> Workflow:
    """Evaluate an explicitly selected, trusted source in a cancellable child."""
    source = source.expanduser().resolve()
    if source.suffix.lower() != '.py' or not source.is_file():
        raise ValueError(f'请选择存在的 工作流文件：{source}')
    if stopped():
        raise KeyboardInterrupt
    deadline = time.monotonic() + timeout
    spawn = multiprocessing.get_context('spawn')
    read, write = spawn.Pipe(duplex=False)
    process = spawn.Process(target=_build_worker, args=(str(source), write), daemon=True)
    try:
        process.start()
        write.close()
        while True:
            if stopped():
                raise KeyboardInterrupt
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('生成 工作流超时。')
            if read.poll(min(.05, remaining)):
                try:
                    payload = json.loads(read.recv_bytes())
                except EOFError as exc:
                    raise ValueError('工作流进程未返回结果。') from exc
                if 'error' in payload:
                    raise ValueError(payload['error'])
                if stopped():
                    raise KeyboardInterrupt
                return Workflow.from_dict(payload['workflow'])
            if not process.is_alive():
                raise ValueError(f'工作流进程异常退出（{process.exitcode}）。')
    finally:
        read.close()
        write.close()
        if process.pid is not None:
            while True:
                try:
                    if process.is_alive():
                        process.terminate()
                    process.join(.25)
                    if not process.is_alive():
                        process.close()
                        break
                except KeyboardInterrupt:
                    continue


def save_compiled_workflow(workflow: Workflow, destination: Path) -> None:
    """Publish a complete JSON file while preserving any existing destination."""
    payload = json.dumps(workflow.to_dict(), ensure_ascii=False, allow_nan=False, indent=2)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, suffix='.json', mode='w',
                                     encoding='utf-8', delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(payload)
            output.close()
            # On Windows, rename fails if another process has already created the target.
            temporary.rename(destination)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)
