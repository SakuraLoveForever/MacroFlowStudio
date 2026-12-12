"""Static action ranges and local source replacement for the script editor."""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

from macroflow.core.models import ACTION_ID_KEY
from macroflow.script_code import _FACTORIES, _BUILTIN_LABELS
from macroflow.script_literals import literal_keyword_nodes
from macroflow.script_source import load_action_plan
from macroflow.script_metadata import _literal_value, plan_call, plan_entry


@dataclass(frozen=True)
class SourceAction:
    line: int
    end_line: int
    start: int
    end: int
    action: dict
    index: int
    source: str
    context: str | None = None


def _positions(text):
    lines = text.splitlines(keepends=True)
    offsets = list(accumulate(map(len, lines), initial=0))
    return lambda line, column: offsets[line - 1] + len(lines[line - 1].encode('utf-8')[:column].decode('utf-8'))


def _span(text, position, call, action, index, context=None):
    return SourceAction(call.lineno, call.end_lineno,
                        position(call.lineno, call.col_offset),
                        position(call.end_lineno, call.end_col_offset),
                        deepcopy(action), index, text, context)


def parse_source(text, path, *, metadata=None):
    _, script, spans = _parse_validated(text, path, metadata=metadata)
    return script, spans


def _parse_validated(text, path, *, metadata=None):
    tree = ast.parse(text, filename=str(path))
    compile(tree, str(path), 'exec')
    position = _positions(text)
    entry = plan_entry(tree)
    if entry is not None:
        script = load_action_plan(path, tree, entry, metadata=metadata)
        calls = plan_call(tree, entry)[1].args
        return tree, script, [_span(text, position, call, action, index)
                        for index, (call, action) in enumerate(zip(calls, script.actions, strict=True))]
    entry = next((item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == 'main'), None)
    if entry is None or not entry.args.args:
        return tree, None, []
    context = entry.args.args[0].arg
    spans = []
    for statement in ast.walk(entry):
        call = statement.value if isinstance(statement, ast.Expr) else None
        if (not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute)
                or not isinstance(call.func.value, ast.Name) or call.func.value.id != context):
            continue
        name = call.func.attr
        if name not in {'action', 'click', 'press', 'wait', 'account_login'}:
            continue
        try:
            args = [ast.literal_eval(value) for value in call.args]
            options = {key: ast.literal_eval(value) for key, value in literal_keyword_nodes(call).items()}
            if name == 'action' and args and isinstance(args[0], dict):
                action = {**args[0], **options}
            else:
                action = _FACTORIES[name](*args, **options)
        except (ValueError, TypeError):
            continue
        spans.append(_span(text, position, call, action, len(spans), context))
    return tree, None, sorted(spans, key=lambda span: span.start)


def replace_action(text, path, span, action, *, metadata=None):
    rewritten, metadata, _ = _replace_action(text, path, span, action, metadata=metadata)
    return rewritten, metadata


def _replace_action(text, path, span, action, *, metadata=None, validated=None):
    if text != span.source:
        raise ValueError('代码已变化，请重新打开这个动作。')
    tree = ast.parse(text, filename=str(path)) if validated is None else validated[0]
    if span.context is not None:
        code = f'{span.context}.action({action!r})'
        return text[:span.start] + code + text[span.end:], metadata, None
    entry = plan_entry(tree)
    imports, call, constants = plan_call(tree, entry)
    _, script, _ = (_parse_validated(text, path, metadata=metadata)
                    if validated is None else validated)
    labels = {identifier: name for name, identifier in _BUILTIN_LABELS.items()}
    # Retain the existing source labels so other action expressions keep resolving.
    for node, value in zip(call.args, script.actions, strict=True):
        label = literal_keyword_nodes(node).get('label')
        if label is not None:
            literal = _literal_value(label, constants)
            if isinstance(literal, str):
                labels[value.get(ACTION_ID_KEY)] = literal
    original = call.args[span.index]
    factory = imports.get(original.func.id)
    scoped = {'navigate_to', '寻路到', 'clear_enemies', 'attack_point', '原地清怪', '原地自瞄', '定点攻击',
              '红门攻击', 'Boss战'}
    if factory in scoped:
        # Keep symbolic route points and inferred stands in their original form.
        aliases = {'map_id': '地图', 'required_origin': '站位', 'clear_ms': '无目标秒数',
                   'use_weapon_skill': '自动E', 'seconds': '持续秒数'}
        if factory in {'navigate_to', 'clear_enemies', 'attack_point'}:
            aliases = {'required_origin': 'stand', 'clear_ms': 'no_target_seconds'}
        elif factory != '原地自瞄':
            aliases.pop('use_weapon_skill')
            aliases.pop('seconds')
        if factory in {'红门攻击', 'Boss战'}:
            aliases['timeout_seconds'] = '超时秒数'
        if factory == 'Boss战':
            aliases.update(use_weapon_skill='自动E', boss_combo='加成', boss_combo_cooldown_ms='加成冷却秒数')
        nodes = literal_keyword_nodes(original)
        changes = {}
        additions = []
        if action.get(ACTION_ID_KEY) and ACTION_ID_KEY not in nodes:
            additions.append(f'action_id={action[ACTION_ID_KEY]!r}')
        position = _positions(text)
        for field, value in action.items():
            if field in span.action and type(value) is type(span.action[field]) and value == span.action[field]:
                continue
            key = aliases.get(field, field)
            value = value / 1000 if field in ('clear_ms', 'boss_combo_cooldown_ms') else value
            if key in nodes:
                node = nodes[key]
                changes[(position(node.lineno, node.col_offset), position(node.end_lineno, node.end_col_offset))] = repr(value)
            else:
                additions.append(f'{key}={value!r}')
        if additions:
            end = span.end - 1
            prefix = text[span.start:end].rstrip()
            separator = '' if prefix.endswith(('(', ',')) else ', '
            changes[(end, end)] = separator + ', '.join(additions)
        rewritten = text
        for (start, end), value in sorted(changes.items(), reverse=True):
            rewritten = rewritten[:start] + value + rewritten[end:]
        validated = _parse_validated(rewritten, path, metadata=metadata)
        result = validated[1]
        for index, previous in enumerate(script.actions):
            if index != span.index and result.actions[index] != previous:
                raise ValueError('这次修改改变了后续路线，请直接调整对应代码。')
        return rewritten, metadata, validated
    replacement_metadata = deepcopy(metadata)
    if metadata:
        from macroflow.core import storage
        from macroflow.script_sidecar import _assign_saved_rows, _render_action
        from macroflow.script_source import _parse_rows
        from macroflow.script_metadata import _sequence_fields
        from macroflow.services.library import ScriptReferences

        modules = storage.load_module_objects() if action.get('module_ref') else {}
        name, code, row = _render_action(action, labels, Path(path), modules, ScriptReferences())
        fields = _sequence_fields(call, constants)
        route_options = {key: fields.pop(key, None) for key in ('map_id', 'route', 'route_slot')}
        parsed = list(_parse_rows(imports, call, constants, **route_options))
        _, assigned = _assign_saved_rows(parsed, metadata.get('rows', []))
        previous = assigned.get(span.index)
        if previous is None:
            replacement_metadata['rows'].append(row)
        else:
            replacement_metadata['rows'][previous] = row
    else:
        from macroflow.script_render import _render_action

        name, code = _render_action(action, labels, Path(path).parent)
    alias = next((alias for alias, function in imports.items() if function == name), None)
    suffix = ''
    if alias is None:
        alias = name
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | set(imports)
        while alias in names:
            alias = '_' + alias
        suffix = f'from macroflow.script_code import {name}' + (f' as {alias}' if alias != name else '') + '\n'
    code = alias + code[len(name):]
    rewritten = text[:span.start] + code + text[span.end:]
    if suffix:
        import_node = next(node for node in tree.body if isinstance(node, ast.ImportFrom))
        location = _positions(text)(import_node.end_lineno, import_node.end_col_offset)
        location = rewritten.find('\n', location)
        location = len(rewritten) if location < 0 else location + 1
        rewritten = rewritten[:location] + suffix + rewritten[location:]
    validated = _parse_validated(rewritten, path, metadata=replacement_metadata)
    return rewritten, replacement_metadata, validated


def rebase_references(text, source, target, *, metadata=None):
    """Relocate only explicit referenced-script literals when saving a plan copy."""
    from macroflow.script_files import _constant_node, _script_reference_nodes
    from macroflow.script_render import relative_script_path

    tree = ast.parse(text)
    entry = plan_entry(tree)
    imports, call, constants = plan_call(tree, entry)
    position = _positions(text)
    replacements = {}
    for node, relative in _script_reference_nodes(imports, call, constants):
        value = _constant_node(node, constants)
        if relative and isinstance(value, ast.Constant) and isinstance(value.value, str):
            replacement = relative_script_path((source.parent / value.value).resolve(), target.parent)
            replacements[(position(node.lineno, node.col_offset), position(node.end_lineno, node.end_col_offset))] = repr(replacement)
    if metadata is None:
        script, _ = parse_source(text, source, metadata={})
        for node, action in zip(call.args, script.actions, strict=True):
            if ACTION_ID_KEY not in literal_keyword_nodes(node) and action.get(ACTION_ID_KEY):
                end = position(node.end_lineno, node.end_col_offset) - 1
                prefix = text[position(node.lineno, node.col_offset):end].rstrip()
                separator = '' if prefix.endswith(('(', ',')) else ', '
                replacements[(end, end)] = f'{separator}action_id={action[ACTION_ID_KEY]!r}'
    for (start, end), replacement in sorted(replacements.items(), reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _merge_delta(current, previous, updated):
    if isinstance(previous, dict) and isinstance(updated, dict):
        merged = deepcopy(current) if isinstance(current, dict) else {}
        for key in previous.keys() - updated.keys():
            merged.pop(key, None)
        for key, value in updated.items():
            if key not in previous:
                merged[key] = deepcopy(value)
            elif value != previous[key] or type(value) is not type(previous[key]):
                merged[key] = _merge_delta(merged.get(key), previous[key], value)
        return merged
    return deepcopy(updated)


def reconcile_model(text, path, metadata, previous, updated):
    """Apply model edits to the current draft while retaining authored source."""
    validated = _parse_validated(text, path, metadata=metadata)
    tree, plan, spans = validated
    before, after = previous.get('actions', []), updated.get('actions', [])
    if before != after:
        by_id = {span.action.get(ACTION_ID_KEY): index for index, span in enumerate(spans)
                 if span.action.get(ACTION_ID_KEY)}
        old_positions = {}
        for index, action in enumerate(before):
            position = by_id.get(action.get(ACTION_ID_KEY))
            if position is None and len(before) == len(spans) and action.get('type') == spans[index].action.get('type'):
                position = index
            if position is not None:
                old_positions[index] = position
        remaining = set(range(len(before)))
        order = []
        additions = []
        for index, action in enumerate(after):
            old = next((number for number in remaining
                        if action.get(ACTION_ID_KEY) and before[number].get(ACTION_ID_KEY) == action[ACTION_ID_KEY]), None)
            if old is None:
                old = next((number for number in remaining
                            if {key: value for key, value in before[number].items() if key != ACTION_ID_KEY}
                            == {key: value for key, value in action.items() if key != ACTION_ID_KEY}), None)
            if old is None and len(before) == len(after) and index in remaining:
                old = index
            if old is not None:
                remaining.remove(old)
            position = old_positions.get(old)
            if position is None:
                additions.append((len(order), action))
                order.append(None)
                continue
            current = spans[position]
            desired = _merge_delta(current.action, before[old], action)
            if desired != current.action:
                text, metadata, validated = _replace_action(
                    text, path, current, desired, metadata=metadata, validated=validated)
                if validated is None:
                    validated = _parse_validated(text, path, metadata=metadata)
                tree, plan, spans = validated
            order.append(position)

        validated_text = text
        rendered = {}
        added_rows = {}
        for destination, action in additions:
            from macroflow.core.models import MacroScript
            from macroflow.script_render import render_action_plan
            from macroflow.script_sidecar import render_legacy_source

            single = MacroScript(name=plan.name, actions=[action])
            if metadata is not None:
                raw, companion = render_legacy_source(single, path)
                import json

                row = json.loads(companion)['rows'][0]
                added_rows[destination] = row
            else:
                raw = render_action_plan(single, path)
            generated = raw.decode('utf-8')
            tree = ast.parse(generated)
            imports, call, _ = plan_call(tree, plan_entry(tree))
            node = call.args[0]
            code = ast.get_source_segment(generated, node)
            name = imports[node.func.id]
            original_tree = ast.parse(text)
            existing, _, _ = plan_call(original_tree, plan_entry(original_tree))
            alias = next((key for key, value in existing.items() if value == name), None)
            if alias is None:
                alias = name
                while alias in existing:
                    alias = '_' + alias
                import_node = next(value for value in original_tree.body if isinstance(value, ast.ImportFrom))
                location = _positions(text)(import_node.end_lineno, import_node.end_col_offset)
                location = text.find('\n', location) + 1
                statement = f'from macroflow.script_code import {name}' + (f' as {alias}' if alias != name else '') + '\n'
                text = text[:location] + statement + text[location:]
            rendered[destination] = alias + code[len(node.func.id):]

        if text != validated_text:
            validated = _parse_validated(text, path, metadata=metadata)
        tree, _, spans = validated
        imports, call, constants = plan_call(tree, plan_entry(tree))
        position = _positions(text)
        boundary = (position(call.keywords[0].lineno, call.keywords[0].col_offset) if call.keywords
                    else position(call.end_lineno, call.end_col_offset) - 1)
        start = spans[0].start if spans else boundary
        chunks = []
        for number, span in enumerate(spans):
            end = spans[number + 1].start if number + 1 < len(spans) else boundary
            chunk = text[span.start:end]
            tail = text[span.end:end]
            if not tail.lstrip().startswith(','):
                chunk = text[span.start:span.end] + ',' + tail
            chunks.append(chunk)
        multiline = '\n' in text[position(call.lineno, call.col_offset):boundary]
        indent = text[text.rfind('\n', 0, start) + 1:start]
        separator = ',\n' + indent if multiline else ', '
        replacement = ''.join(rendered[index] + separator if number is None else chunks[number]
                              for index, number in enumerate(order))
        if metadata is not None:
            from macroflow.script_sidecar import _assign_saved_rows
            from macroflow.script_source import _parse_rows
            from macroflow.script_metadata import _sequence_fields

            fields = _sequence_fields(call, constants)
            route_options = {key: fields.pop(key, None) for key in ('map_id', 'route', 'route_slot')}
            parsed = list(_parse_rows(imports, call, constants, **route_options))
            _, assigned = _assign_saved_rows(parsed, metadata['rows'])
            metadata = deepcopy(metadata)
            metadata['rows'] = [added_rows[index] if number is None else metadata['rows'][assigned[number]]
                                for index, number in enumerate(order) if number is None or number in assigned]
        text = text[:start] + replacement + text[boundary:]

    fields = {key: value for key, value in updated.items() if key not in {'actions', 'name'}}
    old_fields = {key: value for key, value in previous.items() if key not in {'actions', 'name'}}
    current_fields = {key: value for key, value in plan.to_dict().items() if key != 'actions'}
    desired_fields = _merge_delta(current_fields, old_fields, fields)
    if metadata is not None:
        metadata = deepcopy(metadata)
        metadata['script'] = desired_fields
        if updated.get('name') != previous.get('name'):
            metadata['script']['name'] = updated['name']
    else:
        tree = ast.parse(text)
        _, call, _ = plan_call(tree, plan_entry(tree))
        position = _positions(text)
        nodes = literal_keyword_nodes(call)
        edits, additions = {}, []
        for key in ('settings', 'description', 'is_global', 'version'):
            if desired_fields.get(key) == current_fields.get(key):
                continue
            if key in nodes:
                node = nodes[key]
                edits[(position(node.lineno, node.col_offset), position(node.end_lineno, node.end_col_offset))] = repr(desired_fields[key])
            else:
                additions.append(f'{key}={desired_fields[key]!r}')
        if additions:
            end = position(call.end_lineno, call.end_col_offset) - 1
            separator = '' if text[:end].rstrip().endswith(('(', ',')) else ', '
            edits[(end, end)] = separator + ', '.join(additions)
        for (start, end), value in sorted(edits.items(), reverse=True):
            text = text[:start] + value + text[end:]
    parse_source(text, path, metadata=metadata)
    return text, metadata
