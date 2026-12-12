"""Offline Lua AST to ordinary Python compiler for the archived autoroute corpus.

luaparser is a development tool only. Generated programs use Python functions,
branches and loops; neither this module nor a Lua VM is imported during playback.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re


API_METHODS = {
    'sleep': 'sleep', 'mi_start': 'start', 'mi_shutdown': 'shutdown',
    'mi_getPos': 'position', 'mi_isRunning': 'is_running',
    'mi_clearPath': 'path_clear', 'mi_addPoint': 'path_add',
    'mi_startPath': 'path_start', 'mi_stopPath': 'path_stop', 'mi_getPathIdx': 'path_index',
    'mi_goto': 'goto', 'mi_loadGraphStr': 'graph_load',
    'mi_setGraphGoalNode': 'graph_goal', 'mi_graphIsArrived': 'graph_arrived',
    **{f'mi_{name}': re.sub(r'(?<!^)([A-Z])', r'_\1', name).lower() for name in (
        'keyDown', 'keyUp', 'mouseDown', 'mouseUp', 'isEnemyClear', 'targetCount',
        'targetType', 'getTarget', 'targetDist', 'setAutoAttack', 'setEnemyDist',
        'attackTo', 'setGraphMode', 'stopAttack', 'setCombatEnabled',
        'setStuckEnabled', 'getExitNode', 'targetBegin', 'setEnemyClearWait',
        'hasEnemy', 'hasExit', 'getSecondTarget', 'setAutoFire', 'showAim',
        'forceKeySeq', 'getMoveObjectCount', 'targetDetectPwd', 'dropCounts',
        'keySeqCooldown', 'bossKeySeqCooldown', 'keySeqClear', 'bossKeySeqClear',
        'keySeqAdd', 'keySeqMouse', 'bossKeySeqAdd', 'bossKeySeqMouse', 'getBossNode',
        'bossKeySeqCount', 'forceBossKeySeq', 'hasBoss', 'stopGraphGoal',
        'keySeqReady', 'isDead',
    )},
}


_HELPERS = '''def _truth(value):
    return value is not None and value is not False


def _one(value):
    return (value[0] if value else None) if isinstance(value, tuple) else value


def _values(count, *values):
    items = list(values[:-1])
    if values:
        last = values[-1]
        items.extend(last if isinstance(last, tuple) else (last,))
    if count is None:
        return tuple(items)
    return tuple((items + [None] * count)[:count])


def _equal(left, right):
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def _field(table, key):
    return table.get(key)


def _lua_range(start, stop, step=1):
    if step == 0:
        raise ValueError('numeric for step is zero')
    value = start
    while value <= stop if step > 0 else value >= stop:
        yield value
        value += step


def _host(runtime, method, source, line, *args):
    try:
        return getattr(runtime, method)(*args)
    except Exception as error:
        error.add_note(f'{source}:{line}: {method}')
        raise


'''


@dataclass(frozen=True)
class CompiledProgram:
    code: str
    runtime_calls: tuple[str, ...]
    sites: tuple[dict, ...]


@dataclass(frozen=True)
class _Binding:
    name: str
    owner: int


class _Compiler:
    def __init__(self, dependencies):
        self.dependencies = dependencies
        self.scopes = [{}]
        self.globals = {}
        self.serial = 0
        self.function = 0
        self.loop_depth = 0
        self.chunk_function = 0
        self.writes = set()
        self.calls = set()
        self.sites = []
        self.source = ''
        self.include_stack = []

    def fresh(self, name):
        self.serial += 1
        return f'_v{self.serial}_{name}'

    def fail(self, node, detail):
        line = getattr(getattr(node, '_first_token', None), 'line', 1)
        raise ValueError(f'{self.source}:{line}: {detail}')

    def binding(self, name, *, local=False):
        if local:
            result = _Binding(self.fresh(name), self.function)
            self.scopes[-1][name] = result
            return result
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        if name not in self.globals:
            self.globals[name] = _Binding(self.fresh(name), 0)
        return self.globals[name]

    def target(self, node, *, local=False, context=None):
        if type(node).__name__ != 'Name':
            self.fail(node, 'assignment target is not an observed name')
        if node.id in API_METHODS or node.id == 'mi_run':
            self.fail(context or node, f'unsupported host API binding {node.id}')
        binding = self.binding(node.id, local=local)
        if binding.owner != self.function:
            self.writes.add(binding.name)
        return binding.name

    def value_list(self, nodes, count=None):
        values = [self.expr(node, raw=index == len(nodes) - 1 and not node.wrapped)
                  for index, node in enumerate(nodes)]
        return f'_values({count!r}' + (', ' + ', '.join(values) if values else '') + ')'

    def expr(self, node, *, raw=False):
        kind = type(node).__name__
        if kind == 'Name':
            if node.id in API_METHODS:
                method = API_METHODS[node.id]
                self.calls.add(method)
                line = node._first_token.line
                self.sites.append({'source': self.source, 'line': line, 'api': node.id, 'method': method})
                host = f'(lambda *args: _host(runtime, {method!r}, {self.source!r}, {line}, *args))'
                return f'(None if getattr(runtime, {method!r}, None) is None else {host})'
            if node.id.startswith('mi_'):
                self.fail(node, f'unsupported source API {node.id}')
            return self.binding(node.id).name
        if kind == 'Index':
            if type(node.idx).__name__ != 'Name':
                self.fail(node, 'unsupported nonliteral table field')
            return f'_field({self.expr(node.value)}, {node.idx.id!r})'
        if kind == 'Number':
            return repr(node.n)
        if kind == 'String':
            return repr(node.s.decode('utf-8'))
        if kind == 'Nil':
            return 'None'
        if kind in ('TrueExpr', 'FalseExpr'):
            return repr(node.value)
        if kind in ('UMinusOp', 'ULNotOp'):
            operand = self.expr(node.operand)
            return f'(-{operand})' if kind == 'UMinusOp' else f'(not _truth({operand}))'
        binary = {'AddOp': '+', 'SubOp': '-', 'MultOp': '*', 'FloatDivOp': '/',
                  'FloorDivOp': '//', 'ModOp': '%', 'ExpoOp': '**',
                  'LessThanOp': '<', 'GreaterThanOp': '>',
                  'LessOrEqThanOp': '<=', 'GreaterOrEqThanOp': '>='}
        if kind in binary:
            return f'({self.expr(node.left)} {binary[kind]} {self.expr(node.right)})'
        if kind in ('EqToOp', 'NotEqToOp'):
            value = f'_equal({self.expr(node.left)}, {self.expr(node.right)})'
            return f'(not {value})' if kind == 'NotEqToOp' else value
        if kind in ('AndLoOp', 'OrLoOp'):
            temporary = self.fresh('short')
            left, right = self.expr(node.left), self.expr(node.right)
            yes, no = (right, temporary) if kind == 'AndLoOp' else (temporary, right)
            return f'({yes} if _truth({temporary} := {left}) else {no})'
        if kind == 'Call':
            return self.call(node, raw=raw)
        self.fail(node, f'unsupported expression {kind}')

    def call(self, node, *, raw=False):
        kind = type(node.func).__name__
        args = [('*' + self.value_list([arg])
                 if index == len(node.args) - 1 and type(arg).__name__ == 'Call' and not arg.wrapped
                 else self.expr(arg)) for index, arg in enumerate(node.args)]
        if kind == 'Index':
            library, member = node.func.value, node.func.idx
            if type(library).__name__ != 'Name' or type(member).__name__ != 'Name':
                self.fail(node, 'unsupported library access')
            if (library.id, member.id) == ('string', 'byte') and len(args) == 1:
                result = f'ord({args[0]})'
            elif (library.id, member.id) == ('math', 'sqrt') and len(args) == 1:
                result = f'({args[0]} ** 0.5)'
            else:
                self.fail(node, f'unsupported library call {library.id}.{member.id}')
            return result
        if kind != 'Name':
            self.fail(node, f'unsupported call target {kind}')
        name = node.func.id
        if name in API_METHODS:
            method = API_METHODS[name]
            line = node._first_token.line
            self.calls.add(method)
            self.sites.append({'source': self.source, 'line': line, 'api': name, 'method': method})
            if name == 'mi_loadGraphStr':
                from macroflow.execution.zeustool_routes import _decode_graph, _validate_graph
                if len(node.args) != 1 or type(node.args[0]).__name__ != 'String':
                    self.fail(node, 'graph source is not a literal')
                graph = _decode_graph([f'mi_loadGraphStr({self.expr(node.args[0])})'], 1)
                _validate_graph(graph)
                args = [repr(graph)]
            result = f'_host(runtime, {method!r}, {self.source!r}, {line}'
            result += (', ' + ', '.join(args) if args else '') + ')'
        elif name.startswith('mi_') or name in ('require', 'sleep'):
            self.fail(node, f'unsupported source API {name}')
        else:
            result = f'{self.binding(name).name}(' + ', '.join(args) + ')'
        return result if raw else f'_one({result})'

    def block(self, block, *, scope=True):
        if scope:
            self.scopes.append({})
        result = []
        for node in block.body:
            result.extend(self.statement(node))
        if scope:
            self.scopes.pop()
        return result or ['pass']

    @staticmethod
    def indent(lines):
        return ['    ' + line for line in lines]

    def statement(self, node):
        kind = type(node).__name__
        if kind == 'SemiColon':
            return []
        if kind in ('Assign', 'LocalAssign'):
            values = self.value_list(node.values, len(node.targets))
            targets = [self.target(target, local=kind == 'LocalAssign', context=node) for target in node.targets]
            return [', '.join(targets) + (',' if len(targets) == 1 else '') + ' = ' + values]
        if kind == 'Call':
            if type(node.func).__name__ == 'Name' and node.func.id == 'mi_run':
                if len(node.args) != 1 or type(node.args[0]).__name__ != 'String':
                    self.fail(node, 'mi_run requires an observed literal dependency')
                name = node.args[0].s.decode('utf8')
                if name not in self.dependencies:
                    self.fail(node, f'unresolved source dependency {name}')
                source, text = self.dependencies[name]
                if source in self.include_stack:
                    self.fail(node, f'recursive dependency {source}')
                from luaparser import ast
                previous, caller_scopes, caller_chunk = self.source, self.scopes, self.chunk_function
                self.source = source
                self.chunk_function = self.function
                # mi_run executes a separate chunk: its locals never see the
                # caller's lexical locals, while global helper names are shared.
                self.scopes = [{}]
                self.include_stack.append(source)
                result = [f'# Included {source} at {previous}:{node._first_token.line}']
                result.extend(self.block(ast.parse(text).body, scope=False))
                self.include_stack.pop()
                self.source, self.scopes, self.chunk_function = previous, caller_scopes, caller_chunk
                return result
            return [self.call(node, raw=True)]
        if kind == 'If':
            result = [f'if _truth({self.expr(node.test)}):', *self.indent(self.block(node.body))]
            if node.orelse is not None:
                if type(node.orelse).__name__ != 'Block':
                    self.fail(node.orelse, 'unsupported else form')
                result += ['else:', *self.indent(self.block(node.orelse))]
            return result
        if kind == 'While':
            test = self.expr(node.test)
            self.calls.add('checkpoint')
            self.loop_depth += 1
            body = self.block(node.body)
            self.loop_depth -= 1
            return [f'while _truth({test}):', '    runtime.checkpoint()', *self.indent(body)]
        if kind == 'Fornum':
            start, stop = self.expr(node.start), self.expr(node.stop)
            step = self.expr(node.step) if not isinstance(node.step, (int, float)) else repr(node.step)
            self.scopes.append({})
            target = self.target(node.target, local=True, context=node)
            self.loop_depth += 1
            body = self.block(node.body, scope=False)
            self.loop_depth -= 1
            self.scopes.pop()
            self.calls.add('checkpoint')
            return [f'for {target} in _lua_range({start}, {stop}, {step}):',
                    '    runtime.checkpoint()', *self.indent(body)]
        if kind == 'Function':
            if self.loop_depth:
                self.fail(node, 'unsupported function declaration inside loop')
            target = self.target(node.name, context=node)
            function = self.fresh('function')
            owner, writes = self.function, self.writes
            self.function = self.serial
            self.writes = set()
            self.scopes.append({})
            args = [self.target(arg, local=True, context=node) for arg in node.args]
            body = self.block(node.body, scope=False)
            declarations = ['nonlocal ' + ', '.join(sorted(self.writes))] if self.writes else []
            self.scopes.pop()
            self.function, self.writes = owner, writes
            signature = ', '.join([*(arg + '=None' for arg in args), '*_extra'])
            return [f'def {function}({signature}):', *self.indent(declarations + body + ['return ()']),
                    f'{target} = {function}']
        if kind == 'Return':
            if len(self.include_stack) > 1 and self.function == self.chunk_function:
                self.fail(node, 'unsupported dependency chunk return')
            return ['return ' + self.value_list(node.values)]
        if kind == 'Break':
            return ['break']
        self.fail(node, f'unsupported statement {kind}')

    def compile(self, text, source):
        from luaparser import ast
        self.source = source
        self.include_stack = [source]
        try:
            tree = ast.parse(text)
        except Exception as error:
            raise ValueError(f'{source}: Lua parse error: {error}') from error
        body = self.block(tree.body, scope=False)
        initial = [binding.name + (' = None if source_globals is None else source_globals.get(\'GameConfig\')'
                                  if name == 'GameConfig' else ' = None')
                   for name, binding in self.globals.items()]
        code = _HELPERS + 'def program(runtime, *, source_globals=None):\n' + '\n'.join(self.indent(initial + body)) + '\n'
        compile(code, source + '.py', 'exec')
        return CompiledProgram(code, tuple(sorted(self.calls)), tuple(self.sites))


def compile_source(text, *, source, dependencies=None):
    return _Compiler(dependencies or {}).compile(text, source)


def _bindings(root):
    """Join archive aliases to explicit current room records, never numeric map arithmetic."""
    from macroflow.execution.ssjj_room_catalog import room_entries
    entries = room_entries('adventure')
    chapters = {'工业': '工业区', '城市': '城市突袭', '玛雅': '玛雅迷踪',
                '沙漠': '沙漠奇兵', '地狱': '地狱之城', '海岛': '海岛魅影',
                '霓幻': '霓幻城寨', '玩具': '玩具世界', '深海': '深海遗珠', '荒漠': '荒漠边城'}
    result = {}
    for chapter, group in chapters.items():
        for entry in entries:
            if entry.group_label != group:
                continue
            match = re.search(r'^(\d+)-|(\d+)$', entry.choice_label)
            if match:
                number = next(value for value in match.groups() if value is not None)
                stage = chapter + str(int(number)) + ('[主线]' if chapter == '霓幻' else '')
                result[chapter, stage] = [entry.map_id]
    snow = {'村庄': '村庄', '村侧门': '村庄侧门', '教堂': '教堂', '采石场': '采石场',
            '城堡前': '城堡前门', '城地牢': '城堡地牢', '古堡': '古堡'}
    for alias, label in snow.items():
        result['雪山', '北域-' + alias] = [next(e.map_id for e in entries
                                                    if e.group_label == '北域雪国' and e.choice_label == label)]
    for entry in entries:
        if entry.group_label in ('星际漫游', '铁城幽影'):
            prefix = '星际漫游-' if entry.group_label == '星际漫游' else '铁城-'
            result['裂隙', prefix + entry.choice_label] = [entry.map_id]
        elif entry.group_label == '龙岭迷窟':
            result['裂隙', entry.choice_label] = [entry.map_id]
    for entry in room_entries('challenge'):
        result['挑战', entry.choice_label or entry.label] = [entry.map_id]
    for entry in room_entries('activity'):
        if entry.group_label == '摸金战场2026':
            result['摸金', '摸金选挑战'] = [entry.map_id]
    # This table records the legacy mission selectors joined by the coordinator
    # to current official room records, including historical trial/raid aliases.
    bindings = root / 'tools/zeustool_autoroute_bindings.json'
    for row in json.loads(bindings.read_text('utf8'))['bindings']:
        result[row['chapter'], row['stage']] = row['map_ids']
    result['通用', '通用加成'] = []
    result['裂隙', '星际漫游通用'] = []
    return result


def compile_archive(root, destination, *, only_sources=None):
    from macroflow.execution.zeustool_routes import _source_text
    root, destination = Path(root), Path(destination)
    archive = root / 'scripts/自动跑图'
    records = [json.loads(line) for line in (archive / '关卡索引.jsonl').read_text('utf8').splitlines()][1:]
    common = next(row for row in records if row['stage'] == '通用加成')
    common_path = archive / common['archive']
    common_source = common_path.relative_to(root).as_posix()
    dependencies = {'jiacheng.txt': (common_source, _source_text(common_path))}
    bindings = _bindings(root)
    aliases = {(row['chapter'], row['stage']): row['evidence'] for row in
               json.loads((root / 'tools/zeustool_autoroute_bindings.json').read_text('utf8'))['bindings']}
    scripts = []
    for record in records:
        if only_sources is not None and record['archive'] not in only_sources:
            continue
        path = archive / record['archive']
        data = path.read_bytes()
        digest = sha256(data).hexdigest()
        if len(data) != record['bytes'] or digest != record['sha256']:
            raise ValueError(f'{path}: archived bytes differ from source index')
        key = record['chapter'], record['stage']
        if key not in bindings:
            raise ValueError(f'{record["archive"]}: no authoritative map binding for {key}')
        source = path.relative_to(root).as_posix()
        compiled = compile_source(_source_text(path), source=source, dependencies=dependencies)
        metadata = dict(format='macroflow-native-autoroute-v1', source=source, source_sha256=digest,
                        chapter=key[0], stage=key[1], map_ids=bindings[key], runtime_calls=list(compiled.runtime_calls))
        text = f'"""Native Python translation of {source}; generated offline."""\n\n'
        text += 'AUTOROUTE = ' + repr(metadata) + '\n\n\n' + compiled.code
        text += '\n\ndef main(ctx):\n    return ctx.run_native_autoroute(__file__)\n'
        target = destination / record['chapter'] / record['stage'] / (path.stem + '.py')
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not target.read_text('utf8').startswith('"""Native Python translation of '):
            raise ValueError(f'{target}: refusing to overwrite an existing non-generated script')
        target.write_text(text, encoding='utf8', newline='\n')
        scripts.append({'source': source, 'source_sha256': digest,
                        'output': target.relative_to(destination).as_posix(),
                        'output_sha256': sha256(text.encode('utf8')).hexdigest(),
                        'map_ids': bindings[key], 'runtime_calls': list(compiled.runtime_calls),
                        'map_binding': aliases.get(key, {'catalog': 'src/macroflow/execution/ssjj_quick_room_catalog.json',
                                                       'chapter': key[0], 'stage': key[1]}),
                        'source_sites': list(compiled.sites),
                        'dependencies': ([{'source': common_source, 'sha256': common['sha256']}]
                                         if any(site['source'] == common_source for site in compiled.sites)
                                         and record is not common else [])})
    return {'format': 'macroflow-native-autoroute-manifest-v1', 'scripts': scripts}
