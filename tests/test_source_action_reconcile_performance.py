"""Public reconciliation contracts and complete-parse work budgets."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow.core.models import MacroScript
from macroflow.services import library, source_actions
from macroflow.services.session import ScriptSession
from macroflow.services.source_buffer import PythonSourceBuffer
from macroflow.script_sidecar import render_legacy_source


class SourceActionReconcilePerformanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.path = self.root / 'plan.py'

    def plan_text(self, count=3):
        return ('"""保留 😀"""\nfrom macroflow.script_code import sequence as seq, wait as w\n'
                'def build_script():\n    return seq(\n'
                + ''.join(f'        w({index}, action_id="id_{index}"), # note {index} 😀\n'
                          for index in range(count))
                + '        settings={},\n    )\n')

    def session(self, text=None, metadata=None):
        text = self.plan_text() if text is None else text
        plan, _ = source_actions.parse_source(text, self.path, metadata=metadata)
        buffer = PythonSourceBuffer(text, 'utf-8', '\n', 'original-digest', text,
                                    metadata=deepcopy(metadata), saved_metadata=deepcopy(metadata))
        session = ScriptSession(plan, path=self.path, _source_buffer=buffer)
        session._source_snapshot = session.snapshot()
        return session

    def test_full_session_one_action_edit_uses_four_complete_plan_loads(self):
        session = self.session(self.plan_text(100))
        session.script.actions[0]['ms'] = 101
        original = source_actions.load_action_plan
        with (patch.object(source_actions, 'load_action_plan', wraps=original) as loads,
              patch.object(session, 'snapshot', wraps=session.snapshot) as snapshots):
            spans = session.source_actions()
            # Count complete existing plan loading, not private wrapper entries.
            self.assertEqual(loads.call_count, 4)
            self.assertEqual(snapshots.call_count, 3)
        self.assertEqual(len(spans), 100)
        self.assertEqual(spans[0].action['ms'], 101)
        self.assertEqual(spans, source_actions.parse_source(session._source_buffer.text, self.path)[1])

    def test_multiple_model_edits_merge_with_independent_unsaved_source_delta(self):
        session = self.session()
        session._source_buffer.text = session._source_buffer.text.replace('w(2,', 'w(22,')
        session.script.actions[0]['ms'] = 10
        session.script.actions[1]['ms'] = 11
        spans = session.source_actions()
        self.assertEqual([span.action['ms'] for span in spans], [10, 11, 22])
        self.assertIn('# note 2 😀', session._source_buffer.text)
        self.assertEqual([row['ms'] for row in session.script.actions], [10, 11, 2])

    def test_insert_new_factory_remove_and_reorder_keep_comments_and_identity(self):
        session = self.session()
        original = deepcopy(session.script.actions)
        added = {'type': 'click', 'x': 20, 'y': 30, 'button': 'left', 'action_id': 'added'}
        session.script.actions = [original[2], added, original[0]]
        spans = session.source_actions()
        self.assertEqual([span.action['action_id'] for span in spans], ['id_2', 'added', 'id_0'])
        self.assertEqual(spans[1].action['type'], 'click')
        self.assertIn('import click', session._source_buffer.text)
        self.assertIn('# note 2 😀', session._source_buffer.text)
        self.assertIn('# note 0 😀', session._source_buffer.text)
        self.assertIn('# note 1 😀', session._source_buffer.text)
        self.assertEqual(source_actions.parse_source(session._source_buffer.text, self.path)[1], spans)

    def test_inline_and_legacy_metadata_single_multi_insert_delete_reorder(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                text, metadata = self.plan_text(), None
                if legacy:
                    plan = MacroScript(name='legacy', actions=[
                        {'type': 'delay', 'ms': index, 'action_id': f'id_{index}'} for index in range(3)])
                    raw, companion = render_legacy_source(plan, self.path)
                    text, metadata = raw.decode('utf-8'), json.loads(companion)
                metadata_before = deepcopy(metadata)
                session = self.session(text, metadata)
                session.script.actions[0]['ms'] = 10
                session.script.actions[2]['ms'] = 12
                session.script.actions.insert(1, {'type': 'delay', 'ms': 20, 'action_id': 'new'})
                session.script.actions.pop(2)
                session.script.actions.reverse()
                spans = session.source_actions()
                self.assertEqual([(s.action['ms'], s.action['action_id']) for s in spans],
                                 [(12, 'id_2'), (20, 'new'), (10, 'id_0')])
                self.assertEqual(metadata, metadata_before)
                if legacy:
                    self.assertEqual([row['action_id'] for row in session._source_buffer.metadata['rows']],
                                     ['id_2', 'new', 'id_0'])
                    self.assertIsNot(session._source_buffer.metadata, metadata)
                else:
                    self.assertIsNone(session._source_buffer.metadata)

    def test_hidden_only_legacy_metadata_edit_gets_new_validated_values(self):
        plan = MacroScript(name='legacy', actions=[{
            'type': 'ssjj_create_and_join_room', 'channel': 'challenge', 'mode': 'zombie_siege',
            'difficulty': 1, 'room_password': 'abc12', 'action_id': 'room'}])
        raw, companion = render_legacy_source(plan, self.path)
        text, metadata = raw.decode('utf-8'), json.loads(companion)
        session = self.session(text, metadata)
        old_metadata = deepcopy(metadata)
        session.script.actions[0]['room_password'] = 'def34'
        spans = session.source_actions()
        self.assertEqual(session._source_buffer.text, text)
        self.assertEqual(spans[0].action['room_password'], 'def34')
        self.assertEqual(metadata, old_metadata)
        self.assertNotEqual(session._source_buffer.metadata, metadata)
        self.assertTrue(session._source_buffer.dirty)

    def test_labels_and_import_alias_survive_unicode_parameter_replacement(self):
        text = ('"""😀 中文"""\nfrom macroflow.script_code import sequence as seq, wait as pause, jump\n'
                'N = 7\ndef build_script():\n    return seq(\n'
                '        pause(N, label="入口 😀", action_id="first"), # retain\n'
                '        jump("入口 😀", action_id="jump"), settings={})\n')
        session = self.session(text)
        session.script.actions[0]['ms'] = 17
        spans = session.source_actions()
        self.assertEqual(spans[0].action['ms'], 17)
        self.assertEqual(spans[1].action['jump_action_id'], 'first')
        self.assertIn('pause(', session._source_buffer.text)
        self.assertIn("label='入口 😀'", session._source_buffer.text)
        self.assertIn('# retain', session._source_buffer.text)
        for span in spans:
            self.assertIs(span.source, session._source_buffer.text)
            self.assertTrue(span.source[span.start:span.end].startswith(('pause(', 'jump(')))

    def test_old_and_new_span_actions_models_buffer_and_history_stay_isolated(self):
        text = ('from macroflow.script_code import sequence, action\ndef build_script():\n'
                '    return sequence(action("delay", ms=1, nested={"items": [1]}, action_id="a"), settings={})\n')
        session = self.session(text)
        old = session.source_actions()
        old_values = deepcopy(old[0].action)
        session.script.actions[0]['ms'] = 2
        spans = session.source_actions()
        before_buffer = deepcopy(vars(session._source_buffer))
        before_history = deepcopy(vars(session.history))
        before_model = session.snapshot()
        spans[0].action['nested']['items'].append(99)
        self.assertEqual(old[0].action, old_values)
        self.assertEqual(session.snapshot(), before_model)
        fresh = session.source_actions()
        self.assertEqual(fresh[0].action['nested']['items'], [1])
        self.assertIsNot(fresh[0].action, spans[0].action)
        self.assertEqual(vars(session._source_buffer), before_buffer)
        self.assertEqual(vars(session.history), before_history)
        self.assertEqual(session._source_buffer.digest, 'original-digest')
        self.assertEqual(session._source_buffer.saved_text, text)

    def test_each_independent_call_reads_latest_buffer_model_and_reference_library(self):
        first, second = self.root / 'first.py', self.root / 'second.py'
        for path in (first, second):
            path.write_text('raise RuntimeError("never execute")\ndef main(ctx): pass\n', encoding='utf-8')
        text = ('from macroflow.script_code import sequence, run_script\ndef build_script():\n'
                '    return sequence(run_script("target", action_id="a"), settings={})\n')
        def items(target):
            return [library.LibraryItem('script', target, 'target', '', str(self.root))]
        with (patch('macroflow.core.storage.load_app_settings', return_value={}),
              patch.object(library, 'discover_library', return_value=items(first)) as discover):
            session = self.session(text)
            before = session.source_actions()
            self.assertEqual(Path(before[0].action['script']), first)
            discover.return_value = items(second)
            fresh = session.source_actions()
            self.assertEqual(Path(fresh[0].action['script']), second)
            self.assertEqual(Path(before[0].action['script']), first)
        session = self.session()
        session._source_buffer.text = session._source_buffer.text.replace('w(0,', 'w(50,')
        self.assertEqual(session.source_actions()[0].action['ms'], 50)
        session.script.actions[1]['ms'] = 60
        self.assertEqual([s.action['ms'] for s in session.source_actions()], [50, 60, 2])

    def test_ast_compilation_and_strict_span_count_validation_are_not_omitted(self):
        with patch.object(source_actions, 'load_action_plan', wraps=source_actions.load_action_plan) as load:
            with self.assertRaises(SyntaxError):
                source_actions.parse_source('def main(ctx):\n    ctx.wait(1)\nbreak\n', self.path)
            load.assert_not_called()
        for count in (0, 4):
            with self.subTest(count=count), patch.object(source_actions, 'load_action_plan',
                    return_value=MacroScript(actions=[{} for _ in range(count)])):
                with self.assertRaisesRegex(ValueError, 'zip'):
                    source_actions.parse_source(self.plan_text(), self.path)

    def test_public_invalid_type_unsupported_call_and_stale_errors_remain(self):
        for expression in ('wait(dynamic())', '42', 'wait(1, **dynamic())'):
            text = ('from macroflow.script_code import sequence, wait\ndef build_script():\n'
                    f'    return sequence({expression}, settings={{}})\n')
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                source_actions.parse_source(text, self.path)
        for option in ('settings=[]', 'is_global=1', 'version=True'):
            text = ('from macroflow.script_code import sequence, wait\ndef build_script():\n'
                    f'    return sequence(wait(1), {option})\n')
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, '类型无效'):
                source_actions.parse_source(text, self.path)
        text = self.plan_text()
        _, spans = source_actions.parse_source(text, self.path)
        with self.assertRaisesRegex(ValueError, '代码已变化'):
            source_actions.replace_action(text + '# changed\n', self.path, spans[0], spans[0].action)

    def test_logic_replacement_preserves_original_no_final_validation_contract(self):
        text = 'def main(ctx):\n    "😀"; ctx.wait(1)\n    ctx.wait(dynamic())\n'
        plan, spans = source_actions.parse_source(text, self.path)
        self.assertIsNone(plan)
        self.assertEqual(len(spans), 1)
        with patch.object(source_actions.ast, 'parse', wraps=source_actions.ast.parse) as parses:
            replacement, metadata = source_actions.replace_action(text, self.path, spans[0], {'ms': float('nan')})
            self.assertEqual(parses.call_count, 1)
        self.assertIsNone(metadata)
        self.assertIn("ctx.action({'ms': nan})", replacement)
        self.assertIn('ctx.wait(dynamic())', replacement)
        self.assertEqual(text[spans[0].start:spans[0].end], 'ctx.wait(1)')

    def test_terminal_fresh_validation_still_rejects_bad_reconciled_fields(self):
        text = self.plan_text()
        plan, _ = source_actions.parse_source(text, self.path)
        previous = plan.to_dict()
        updated = deepcopy(previous)
        updated['is_global'] = 1
        with self.assertRaisesRegex(ValueError, '类型无效'):
            source_actions.reconcile_model(text, self.path, None, previous, updated)
        self.assertIs(type(previous['is_global']), bool)

    def test_symbolic_scoped_route_edit_does_not_change_other_actions(self):
        text = ('from macroflow.script_code import sequence, navigate_to, wait\ndef build_script():\n'
                '    return sequence(navigate_to((1, 2, 3), map_id=1, action_id="route"), '
                'wait(9, action_id="untouched"), settings={})\n')
        _, spans = source_actions.parse_source(text, self.path)
        result, metadata = source_actions.replace_action(text, self.path, spans[0], dict(spans[0].action, algorithm='direct'))
        self.assertIsNone(metadata)
        self.assertIn('navigate_to((1, 2, 3)', result)
        self.assertEqual(source_actions.parse_source(result, self.path)[1][0].action['algorithm'], 'direct')
        self.assertEqual(source_actions.parse_source(result, self.path)[1][1].action, spans[1].action)


if __name__ == '__main__':
    unittest.main()
