"""Within-call action editing retains source, route and session semantics."""
import ast
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.services import source_actions
from macroflow.services.session import ScriptSession


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / '.tmp/source-edit-reuse'
PLAN = ('from macroflow.script_code import sequence, wait, click\n'
        '# 保留注释\ndef build_script():\n'
        '    return sequence(wait(10, action_id="pause"), click(20, 30, action_id="click"), settings={})\n')


class SourceActionEditReuseTests(unittest.TestCase):
    def setUp(self):
        FIXTURES.mkdir(parents=True, exist_ok=True)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=FIXTURES)))
        self.path = self.folder / 'script.py'

    def load(self, text=PLAN):
        self.path.write_text(text, encoding='utf8')
        session = ScriptSession.load(self.path)
        session.source_buffer
        return session

    def test_edit_validates_original_and_rewrite_once_without_parsing_again_for_sync(self):
        session = self.load()
        span = session.source_actions()[0]
        with patch.object(source_actions, '_parse_validated', wraps=source_actions._parse_validated) as parse:
            session.replace_source_action(span, dict(span.action, ms=25))
        self.assertEqual(parse.call_count, 2)
        self.assertEqual(session.actions[0]['ms'], 25)
        self.assertEqual(session._source_snapshot, session.snapshot())

    def test_name_ids_comments_snapshot_dirty_and_history_match_sequential_edits(self):
        session = self.load()
        session.script.name = '编辑中的名称'
        session.source_buffer  # Reconcile the pending model/name change first.
        self.assertFalse(session.dirty)
        history = copy.deepcopy(session.history.__dict__)
        untouched = copy.deepcopy(session.actions[1])
        for ms in (25, 60):
            span = session.source_actions()[0]
            session.replace_source_action(span, dict(span.action, ms=ms))
            self.assertEqual(session.script.name, '编辑中的名称')
            self.assertEqual([row['action_id'] for row in session.actions], ['pause', 'click'])
            self.assertEqual(session.actions[1], untouched)
            self.assertEqual(session.actions[0]['ms'], ms)
            self.assertEqual(session._source_snapshot, session.snapshot())
            self.assertEqual(session.history.__dict__, history)
            self.assertTrue(session.dirty)
            self.assertIn('# 保留注释\n', session.source_buffer.text)
        session.save()
        self.assertFalse(session.dirty)
        self.assertEqual(storage.load_script(self.path, strict=True).actions, session.actions)

    def test_public_replace_action_keeps_two_value_result(self):
        session = self.load()
        span = session.source_actions()[0]
        text, metadata = source_actions.replace_action(PLAN, self.path, span, dict(span.action, ms=25))
        plan, _ = source_actions.parse_source(text, self.path, metadata=metadata)
        self.assertEqual(plan.actions[0]['ms'], 25)

    def test_stale_span_rejects_without_mutating_source_model_or_history(self):
        session = self.load()
        span = session.source_actions()[0]
        session.source_buffer.text += '# 手动更改\n'
        before = (session.source_buffer.text, session.snapshot(), copy.deepcopy(session.history.__dict__))
        with self.assertRaisesRegex(ValueError, '代码已变化'):
            session.replace_source_action(span, dict(span.action, ms=25))
        self.assertEqual((session.source_buffer.text, session.snapshot(), session.history.__dict__), before)

    def test_invalid_module_reference_rejects_before_source_rewrite(self):
        session = self.load()
        span = session.source_actions()[0]
        before = (session.source_buffer.text, session.snapshot(), session.dirty)
        with patch('macroflow.core.modules.load_module_objects', return_value={}), \
                self.assertRaisesRegex(ValueError, '模块不存在'):
            session.replace_source_action(span, {'type': 'image_match', 'module_ref': True, 'module_key': 'missing'})
        self.assertEqual((session.source_buffer.text, session.snapshot(), session.dirty), before)

    def test_invalid_rewritten_plan_rejects_before_mutating_source_or_model(self):
        session = self.load()
        span = session.source_actions()[0]
        before = (session.source_buffer.text, session.snapshot(), session.dirty)
        with self.assertRaises(ValueError):
            session.replace_source_action(span, dict(span.action, action_id='click'))
        self.assertEqual((session.source_buffer.text, session.snapshot(), session.dirty), before)

    def test_legacy_metadata_hidden_values_and_ids_survive_adoption_and_save(self):
        from macroflow.script_sidecar import save_legacy_plan
        from macroflow.script_metadata import script_metadata_path
        plan = MacroScript(name='legacy', actions=[
            {'type': 'ssjj_create_and_join_room', 'channel': 'challenge', 'mode': 'zombie_siege',
             'difficulty': 1, 'room_password': 'abc12', 'action_id': 'room'},
            {'type': 'delay', 'ms': 10, 'action_id': 'pause'}], settings={'category': 'challenge'})
        save_legacy_plan(plan, self.path)
        session = ScriptSession.load(self.path)
        span = session.source_actions()[0]
        before_metadata = copy.deepcopy(session.source_buffer.metadata)
        session.replace_source_action(span, dict(span.action, room_password='def34'))
        self.assertNotEqual(session.source_buffer.metadata, before_metadata)
        self.assertNotIn('def34', session.source_buffer.text)
        self.assertEqual(session.actions[0]['room_password'], 'def34')
        self.assertEqual(session._source_snapshot, session.snapshot())
        self.assertTrue(session.dirty)
        session.save()
        self.assertFalse(session.dirty)
        self.assertTrue(script_metadata_path(self.path).is_file())
        self.assertEqual([row['action_id'] for row in session.actions], ['room', 'pause'])
        self.assertEqual(storage.load_script(self.path).actions, session.actions)

    def test_main_ctx_without_validated_plan_still_reparses_and_compiles(self):
        session = self.load('def main(ctx):\n    ctx.wait(10)\n    dynamic()\n')
        span = session.source_actions()[0]
        original_model = session.snapshot()
        with patch.object(source_actions, '_parse_validated', wraps=source_actions._parse_validated) as parse:
            session.replace_source_action(span, dict(span.action, ms=25))
        self.assertEqual(parse.call_count, 1)
        tree = ast.parse(session.source_buffer.text)
        self.assertEqual(ast.literal_eval(tree.body[0].body[0].value.args[0])['ms'], 25)
        self.assertIn('dynamic()', session.source_buffer.text)
        self.assertEqual(session.snapshot(), original_model)
        self.assertTrue(session.dirty)

    def test_main_ctx_invalid_rewrite_keeps_existing_syntax_error_boundary(self):
        class InvalidLiteral:
            def __repr__(self):
                return '???'
        session = self.load('def main(ctx):\n    ctx.wait(10)\n')
        span = session.source_actions()[0]
        original_model = session.snapshot()
        with self.assertRaises(SyntaxError):
            session.replace_source_action(span, dict(span.action, ms=InvalidLiteral()))
        # The original main(ctx) path writes the buffer before its syntax check.
        self.assertIn('???', session.source_buffer.text)
        self.assertEqual(session.snapshot(), original_model)
        self.assertTrue(session.dirty)

    def test_resource_changes_between_edits_are_not_hidden_by_result_reuse(self):
        from macroflow.execution.ssjj_navigation_resources import MAP_EXPORTS, RESOURCE_INDEX, file_hash
        version = 'a' * 32
        spec = {'map_version': version, 'graph_file': '.deps/ssjj-navgraphs/100001.json'}
        geometry = MAP_EXPORTS / 'maps_map100001' / version / 'geometry.json'
        mesh = Path('.deps/ssjj-navmesh/100001.navmesh')
        graph = Path(spec['graph_file'])
        source = ('from macroflow.script_code import sequence, 寻路到, 原地自瞄, 红门攻击, Boss战\n'
                  'def build_script():\n    return sequence(\n'
                  '        寻路到(2), 原地自瞄(无目标秒数=2), 红门攻击(3, 抬高=80),\n'
                  '        寻路到(4), Boss战(加成=(), 超时秒数=600),\n'
                  '        map_id=100001, route_slot=1)\n')
        resource_root = self.folder / 'resources'
        for relative in (geometry, mesh, graph):
            (resource_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (resource_root / mesh).write_bytes(b'mesh fixture')
        (resource_root / geometry).write_bytes(b'geometry fixture')
        envelope = {'map_id': 100001, 'map_version': version,
                    'resource_hashes': [file_hash(resource_root / mesh), file_hash(resource_root / geometry)],
                    'graph': {'version': 2, 'upAxis': 'z', 'map': 100001, 'zones': [],
                              'nodes': [{'id': n, 'x': n * 100, 'y': 0, 'z': 20} for n in range(4)],
                              'edges': [{'a': n, 'b': n + 1, 'dir': 1, 'act': 0, 'cost': -1} for n in range(3)]}}
        original_graph = json.dumps(envelope).encode()
        index_path = resource_root / RESOURCE_INDEX
        original_index = json.dumps({'version': 1, 'maps': {'100001': spec}}).encode()
        for changed in ('mesh', 'geometry', 'index', 'graph'):
            with self.subTest(changed=changed):
                (resource_root / mesh).write_bytes(b'mesh fixture')
                (resource_root / geometry).write_bytes(b'geometry fixture')
                (resource_root / graph).write_bytes(original_graph)
                index_path.write_bytes(original_index)
                with patch.object(storage, 'BASE_DIR', resource_root):
                    session = self.load(source)
                    span = session.source_actions()[-1]
                    session.replace_source_action(span, dict(span.action, timeout_seconds=601))
                    span = session.source_actions()[-1]
                    if changed in ('mesh', 'geometry'):
                        path = resource_root / (mesh if changed == 'mesh' else geometry)
                        path.write_bytes(path.read_bytes() + b' ')
                    elif changed == 'index':
                        data = json.loads(original_index)
                        data['maps']['100001']['map_version'] = '0' * 32
                        index_path.write_text(json.dumps(data), encoding='utf8')
                    else:
                        data = json.loads((resource_root / graph).read_text(encoding='utf8'))
                        data['map_id'] = 123
                        (resource_root / graph).write_text(json.dumps(data), encoding='utf8')
                    before = (session.source_buffer.text, session.snapshot())
                    with self.assertRaisesRegex(ValueError, '不匹配'):
                        session.replace_source_action(span, dict(span.action, timeout_seconds=602))
                    self.assertEqual((session.source_buffer.text, session.snapshot()), before)
