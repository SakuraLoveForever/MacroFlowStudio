"""Generated action ownership, historical jump-remapping and duplicate budgets.

ID factories are injective and fresh relative to every input ID. Identity scopes
are sibling lists; nested recorded-step IDs are not promised globally fresh.
"""
from copy import deepcopy
from itertools import count
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from hypothesis import given, settings, strategies as st

from macroflow.core import models, modules
from macroflow.services import session as sessions


JSON = st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=12),
                    lambda child: st.lists(child, max_size=3) | st.dictionaries(st.text(max_size=8), child, max_size=3),
                    max_leaves=12)


def fresh_factory():
    identifiers = count()
    return lambda: f'new-{next(identifiers)}'


def session_for(rows):
    return sessions.ScriptSession(models.MacroScript.from_dict({'actions': deepcopy(rows), 'settings': {'trigger': {}}}))


def mutable_ids(value):
    found = set()
    def visit(item):
        if isinstance(item, (dict, list)):
            if id(item) in found:
                return
            found.add(id(item))
            for child in item.values() if isinstance(item, dict) else item:
                visit(child)
    visit(value)
    return found


@st.composite
def documents(draw):
    size = draw(st.integers(min_value=1, max_value=8))
    ids = [f'old-{index}' for index in range(size)]
    targets = [*ids, 'outside', models.SCRIPT_START_TARGET_ID, models.NEXT_WORKFLOW_STEP_TARGET_ID, '']
    rows = []
    for index in range(size):
        row = {'type': 'comment', 'text': str(index), 'action_id': ids[index],
               'meta': {'payload': draw(JSON), 'literal_id_text': 'new-0'}}
        for field in models.JUMP_TARGET_KEYS:
            row[field] = draw(st.sampled_from(targets))
        rows.append(row)
    indices = draw(st.lists(st.one_of(st.integers(-3, size + 3), st.integers(-3, size + 3).map(str)), max_size=12))
    return rows, indices


class ActionIdentityProperties(unittest.TestCase):
    def assert_owners_disjoint(self, session):
        owners = [mutable_ids(item) for item in (vars(session.script), *session.history._undo, *session.history._redo)]
        for index, first in enumerate(owners):
            for second in owners[index + 1:]:
                self.assertFalse(first.intersection(second))

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(document=documents())
    def test_duplicate_once_preserves_selection_targets_payload_and_undo_redo(self, document):
        rows, requested = document
        input_before = deepcopy(rows)
        session = session_for(rows)
        before = session.snapshot()
        originals = list(session.actions)
        selected = sorted({int(index) for index in requested if 0 <= int(index) < len(rows)})
        original_clone = sessions.clone_actions_with_new_ids
        with (patch.object(models, 'new_action_id', fresh_factory()),
              patch.object(sessions, 'clone_actions_with_new_ids', wraps=original_clone) as clone):
            inserted = session.duplicate_indices(requested)
        self.assertEqual(clone.call_count, int(bool(selected)))
        self.assertEqual(rows, input_before)
        if not selected:
            self.assertEqual(inserted, [])
            self.assertEqual(session.snapshot(), before)
            self.assertFalse(session.history.can_undo)
            self.assertFalse(session.dirty)
            return
        position = selected[-1] + 1
        self.assertEqual(inserted, list(range(position, position + len(selected))))
        copies = session.actions[position:position + len(selected)]
        mapping = {rows[index]['action_id']: copied['action_id'] for index, copied in zip(selected, copies)}
        self.assertEqual(len(set(mapping.values())), len(selected))
        self.assertTrue(set(mapping.values()).isdisjoint(row['action_id'] for row in rows))
        for index, copied in zip(selected, copies):
            expected = deepcopy(rows[index])
            expected['action_id'] = mapping[rows[index]['action_id']]
            for field in models.JUMP_TARGET_KEYS:
                if expected[field] in mapping:
                    expected[field] = mapping[expected[field]]
            self.assertEqual(copied, expected)
            self.assertFalse(mutable_ids(copied).intersection(mutable_ids(originals[index])))
        remaining = session.actions[:position] + session.actions[position + len(selected):]
        self.assertEqual(remaining, before['actions'])
        self.assertTrue(all(first is second for first, second in zip(remaining, originals)))
        self.assertEqual(len(session.history._undo), 1)
        self.assert_owners_disjoint(session)
        duplicated = session.snapshot()
        self.assertTrue(session.undo())
        self.assertEqual(session.snapshot(), before)
        self.assert_owners_disjoint(session)
        self.assertTrue(session.redo())
        self.assertEqual(session.snapshot(), duplicated)
        self.assert_owners_disjoint(session)

    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(field=st.sampled_from(models.JUMP_TARGET_KEYS), target_self=st.booleans(), payload=JSON)
    def test_a09ddb97_all_five_clone_jump_fields_remap_without_mutating_source(self, field, target_self, payload):
        kind = 'ocr_compare' if field in ('equal_jump_action_id', 'not_equal_jump_action_id') else 'jump'
        rows = [{'type': 'comment', 'action_id': 'old-target', 'meta': payload},
                {'type': kind, 'action_id': 'old-jump', field: 'old-jump' if target_self else 'old-target'}]
        before = deepcopy(rows)
        with patch.object(models, 'new_action_id', fresh_factory()):
            copies = models.clone_actions_with_new_ids(rows)
        self.assertEqual(copies[1][field], copies[1 if target_self else 0]['action_id'])
        self.assertEqual(rows, before)
        self.assertFalse(mutable_ids(copies).intersection(mutable_ids(rows)))

    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(children=st.lists(st.lists(st.sampled_from(['', 'a', 'b']), max_size=8), max_size=5))
    def test_dfd93d33_recorded_ids_are_sibling_unique_and_normalization_is_idempotent(self, children):
        rows = [{'type': 'recorded_input', 'action_id': f'outer-{index}',
                 'steps': [{'type': 'key', 'vk': 65, 'down': True, 'action_id': identifier} for identifier in ids]}
                for index, ids in enumerate(children)]
        with patch.object(models, 'new_action_id', fresh_factory()):
            models.ensure_action_ids(rows)
            stable = deepcopy(rows)
            self.assertFalse(models.ensure_action_ids(rows))
        self.assertEqual(rows, stable)
        for row in rows:
            ids = [step['action_id'] for step in row['steps']]
            self.assertTrue(all(ids))
            self.assertEqual(len(ids), len(set(ids)))

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(invalid=st.sampled_from(['invalid', '', '1.5', None]))
    def test_invalid_indices_leave_model_history_and_clone_path_untouched(self, invalid):
        session = session_for([{'type': 'comment', 'action_id': 'old-0'}])
        before = session.snapshot()
        with patch.object(sessions, 'clone_actions_with_new_ids') as clone:
            with self.assertRaises((TypeError, ValueError)):
                session.duplicate_indices([0, invalid])
        self.assertEqual(session.snapshot(), before)
        clone.assert_not_called()
        self.assertFalse(session.history.can_undo)
        self.assertFalse(session.dirty)

    def test_invalid_module_binding_does_not_create_history_or_mutate_original(self):
        session = session_for([{'type': 'image_match', 'action_id': 'old-0',
                                'module_ref': True, 'module_key': 'missing'}])
        before = session.snapshot()
        with patch.object(modules, 'load_module_objects', return_value={}):
            with self.assertRaisesRegex(ValueError, '模块不存在'):
                session.duplicate_indices([0])
        self.assertEqual(session.snapshot(), before)
        self.assertFalse(session.history.can_undo)
        self.assertFalse(session.dirty)

    def test_benchmark_import_preserves_search_path(self):
        code = ("import importlib, sys; before = list(sys.path); "
                "importlib.import_module('tools.benchmark_duplicate_actions'); "
                "assert sys.path == before, (before, sys.path)")
        result = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))

    def test_benchmark_identity_bijection_does_not_hide_payload_or_external_reference_changes(self):
        from tools.benchmark_duplicate_actions import canonical_duplicate

        first = {'type': 'comment', 'action_id': 'old-a', 'meta': {'literal': 'new-0'},
                 'jump_action_id': 'old-b', 'timeout_jump_action_id': 'old-a',
                 'found_jump_action_id': models.SCRIPT_START_TARGET_ID}
        second = {'type': 'comment', 'action_id': 'old-b'}
        before = {'actions': [first, second], 'name': 'test'}
        copied = {**deepcopy(first), 'action_id': 'new-0', 'timeout_jump_action_id': 'new-0'}
        after = {'actions': [deepcopy(first), copied, deepcopy(second)], 'name': 'test'}
        canonical = canonical_duplicate(before, after, [0], [1])
        self.assertEqual(canonical['actions'][1]['action_id'], 'copy-0')
        self.assertEqual(canonical['actions'][1]['timeout_jump_action_id'], 'copy-0')
        self.assertEqual(canonical['actions'][1]['jump_action_id'], 'old-b')
        self.assertEqual(canonical['actions'][1]['found_jump_action_id'], models.SCRIPT_START_TARGET_ID)
        self.assertEqual(canonical['actions'][1]['meta']['literal'], 'new-0')
        for field in ('payload', 'external'):
            invalid = deepcopy(after)
            if field == 'payload':
                invalid['actions'][1]['meta']['literal'] = 'copy-0'
            else:
                invalid['actions'][1]['jump_action_id'] = 'copy-0'
            with self.assertRaisesRegex(AssertionError, 'complete duplicate output differs'):
                canonical_duplicate(before, invalid, [0], [1])

    def test_top_level_clone_detaches_nested_recordings_without_claiming_global_fresh_ids(self):
        source = [{'type': 'recorded_input', 'action_id': 'old-outer',
                   'steps': [{'type': 'key', 'action_id': 'inner', 'vk': 65, 'down': True}]}]
        with patch.object(models, 'new_action_id', fresh_factory()):
            copied = models.clone_actions_with_new_ids(source)
        self.assertNotEqual(copied[0]['action_id'], source[0]['action_id'])
        self.assertEqual(copied[0]['steps'][0]['action_id'], 'inner')
        self.assertFalse(mutable_ids(copied).intersection(mutable_ids(source)))


if __name__ == '__main__':
    unittest.main()
