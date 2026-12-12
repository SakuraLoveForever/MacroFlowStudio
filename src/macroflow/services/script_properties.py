"""Read declared Python script properties and replace only their literal values."""
from __future__ import annotations

import ast
import math
from dataclasses import dataclass
from itertools import accumulate


@dataclass
class ScriptProperty:
    name: str
    label: str
    value: str | int | float | bool | dict
    choices: dict[str, object] | None = None
    editor: str | None = None


def _literal(node, name):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError) as error:
        raise ValueError(f'{name} 必须使用字面量。') from error


def _check_value(name, value, expected_type, choices):
    # bool 是 int 的子类；属性需要精确类型，避免把开关写成整数。
    if type(value) is not expected_type:
        raise ValueError(f'{name} 的值必须是 {expected_type.__name__} 类型。')
    if type(value) is float and not math.isfinite(value):
        raise ValueError(f'{name} 必须是有限浮点数。')
    if type(value) is dict:
        # 导航字段复用现有动作校验；这里只保证字典能安全写成 Python 字面量。
        _literal(repr(value), name)
    if choices is not None and not any(type(value) is type(option) and value == option
                                       for option in choices.values()):
        raise ValueError(f'{name} 的值必须属于 choices 选项。')


def _properties(text):
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        raise ValueError(f'脚本第 {error.lineno} 行语法错误：{error.msg}') from error
    assignments = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets = statement.targets
        elif isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
            targets = [statement.target]
        else:
            continue
        simple = len(targets) == 1 and isinstance(targets[0], ast.Name)
        for target in targets:
            for name in (node.id for node in ast.walk(target) if isinstance(node, ast.Name)):
                assignments.setdefault(name, []).append(
                    statement.value if simple and not isinstance(statement, ast.AugAssign) else None)

    def constant(name):
        nodes = assignments.get(name, [])
        if len(nodes) != 1 or nodes[0] is None:
            raise ValueError(f'{name} 必须对应唯一的顶层字面常量赋值。')
        return nodes[0]

    if 'SCRIPT_PROPERTIES' not in assignments:
        return []
    declaration = _literal(constant('SCRIPT_PROPERTIES'), 'SCRIPT_PROPERTIES')
    if not isinstance(declaration, dict):
        raise ValueError('SCRIPT_PROPERTIES 必须是属性定义字典。')
    result = []
    for name, definition in declaration.items():
        if not isinstance(name, str) or not isinstance(definition, dict):
            raise ValueError('SCRIPT_PROPERTIES 必须以常量名称映射属性定义字典。')
        label = definition.get('label')
        if not isinstance(label, str):
            raise ValueError(f'{name} 的 label 必须是文字。')
        editor = definition.get('editor')
        if editor not in (None, 'navigation'):
            raise ValueError(f'{name} 的 editor 只支持 navigation。')
        choices = definition.get('choices')
        if 'choices_from' in definition:
            if definition['choices_from'] != 'adventure_difficulties' or choices is not None:
                raise ValueError(f'{name} 的 choices_from 只支持独立的 adventure_difficulties 来源。')
            from macroflow.execution.ssjj_room_catalog import adventure_difficulty_choices

            choices = adventure_difficulty_choices(definition.get('mode'))
        if choices is not None and (not isinstance(choices, dict)
                                    or any(not isinstance(label, str) for label in choices)):
            raise ValueError(f'{name} 的 choices 必须是文字标签到属性值的字典。')
        node = constant(name)
        value = _literal(node, name)
        if editor == 'navigation' and type(value) is not dict:
            raise ValueError(f'{name} 的导航属性必须是字面字典。')
        if editor != 'navigation' and type(value) not in (str, int, float, bool):
            raise ValueError(f'{name} 只支持 str、int、float、bool 字面量。')
        if choices is not None and any(type(option) is not type(value) for option in choices.values()):
            raise ValueError(f'{name} 的 choices 值必须是 {type(value).__name__} 类型。')
        _check_value(name, value, type(value), choices)
        result.append((ScriptProperty(name, label, value, choices, editor), node))
    return result


def read_script_properties(text: str) -> list[ScriptProperty]:
    """静态读取 SCRIPT_PROPERTIES；不导入或执行用户脚本。"""
    return [property_ for property_, _ in _properties(text)]


def update_script_properties(text: str, values: dict) -> str:
    """修改已声明常量的值，保留其他源码、注释及换行。"""
    properties = {property_.name: (property_, node) for property_, node in _properties(text)}
    source = text.encode('utf-8')
    # AST 列号使用 UTF-8 字节偏移；直接在字节串中替换，中文不会错位。
    offsets = list(accumulate((len(line) + 1 for line in source.split(b'\n')), initial=0))
    replacements = []
    for name, value in values.items():
        if name not in properties:
            raise ValueError(f'{name} 未在 SCRIPT_PROPERTIES 中声明。')
        property_, node = properties[name]
        _check_value(name, value, type(property_.value), property_.choices)
        if value == property_.value:
            continue
        start = offsets[node.lineno - 1] + node.col_offset
        end = offsets[node.end_lineno - 1] + node.end_col_offset
        replacements.append((start, end, repr(value).encode('utf-8')))
    for start, end, replacement in sorted(replacements, reverse=True):
        source = source[:start] + replacement + source[end:]
    return source.decode('utf-8')
