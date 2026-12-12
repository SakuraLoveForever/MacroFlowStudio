"""Name-resolution contracts from c6d853e3; preserve selectors, errors and freshness.

The reference model retains name-group order independently of the optimized scan.
These are generated equivalence checks, not a claim of universal correctness.
"""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import given, settings, strategies as st

from macroflow.core import modules

CATEGORIES = {'switch': '切换模块', 'workflow_global': '工作流全局',
              'script_global': '脚本全局', 'special': '特殊动作'}


def qualified(obj):
    label = CATEGORIES.get(obj.get('category') or 'switch')
    return f'{obj["name"]}（{label}）' if label else ''


def model_key(name, objects):
    groups = {}
    for key, obj in objects.items():
        if obj.get('module_kind') == 'action' and obj.get('name'):
            groups.setdefault(obj['name'], []).append(key)
    direct = list(groups.get(name, ()))
    decorated = [key for group in groups.values() for key in group if qualified(objects[key]) == name]
    candidates = direct + decorated
    if not candidates:
        raise ValueError(f'找不到动作模块「{name}」。请检查模块库中的名称。')
    if len(candidates) > 1:
        suggestions = [qualified(objects[key]) for key in candidates]
        if not decorated and all(suggestions) and len(set(suggestions)) == len(candidates):
            raise ValueError(f'动作模块「{name}」重名，请使用：{"、".join(suggestions)}。')
        raise ValueError(f'动作模块「{name}」重名，请在模块库中改成不同名称。')
    return candidates[0]


def model_name(key, objects):
    obj = objects.get(key)
    if not obj or obj.get('module_kind') != 'action' or not obj.get('name'):
        raise ValueError(f'找不到已保存的动作模块：{key or "未选择"}。')
    name = obj['name']
    same = [item for item in objects.values() if item.get('module_kind') == 'action' and item.get('name') == name]
    selector = (qualified(obj) or name) if len(same) > 1 else name
    if model_key(selector, objects) != key:
        raise ValueError(f'动作模块「{selector}」重名，请在模块库中改成不同名称。')
    return selector


def outcome(function, *args):
    try:
        return ('ok', function(*args))
    except ValueError as error:
        return ('error', type(error), str(error))


NAMES = st.sampled_from(['', 'A', 'a', '重复', 'A（切换模块）', 'A（工作流全局）', None, 0])
OBJECTS = st.lists(st.fixed_dictionaries({}, optional={
    'module_kind': st.sampled_from(['action', 'recognition', '', None]),
    'name': NAMES,
    'category': st.sampled_from([None, '', 'switch', 'workflow_global', 'script_global', 'special', 'unknown']),
}), max_size=20).map(lambda items: {f'key-{index}': item for index, item in enumerate(items)})


class ModuleNameProperties(unittest.TestCase):
    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(objects=OBJECTS, arbitrary=st.text(max_size=25))
    def test_exact_keys_errors_and_exported_names_match_grouped_model(self, objects, arbitrary):
        before = deepcopy(objects)
        selectors = {'', arbitrary, 'missing', 'A', 'A（切换模块）'}
        for obj in objects.values():
            if obj.get('module_kind') == 'action' and obj.get('name'):
                selectors.add(obj['name'])
                selectors.add(qualified(obj))
        for selector in selectors:
            if isinstance(selector, str):
                self.assertEqual(outcome(modules.action_module_key_for_name, selector, objects),
                                 outcome(model_key, selector, objects))
        for key in [*objects, 'missing', '']:
            self.assertEqual(outcome(modules.action_module_name_for_key, key, objects),
                             outcome(model_name, key, objects))
        self.assertEqual(objects, before)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(name=st.text(min_size=1, max_size=25).filter(lambda name: not name.endswith('）')),
           category=st.sampled_from([None, '', *CATEGORIES]))
    def test_bare_unique_selector_does_not_format_unrelated_qualified_names(self, name, category):
        objects = {str(index): {'module_kind': 'action', 'name': name + f'/{index}', 'category': category}
                   for index in range(30)}
        objects['target'] = {'module_kind': 'action', 'name': name, 'category': category}
        with patch.object(modules, '_qualified_action_name', wraps=modules._qualified_action_name) as format_name:
            self.assertEqual(modules.action_module_key_for_name(name, objects), 'target')
        format_name.assert_not_called()

    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(name=st.text(min_size=1, max_size=25), category=st.sampled_from(list(CATEGORIES)))
    def test_lookup_observes_renames_and_category_changes_without_cache(self, name, category):
        objects = {'first': {'module_kind': 'action', 'name': name, 'category': category}}
        self.assertEqual(modules.action_module_key_for_name(name, objects), 'first')
        objects['second'] = dict(objects['first'])
        self.assertEqual(outcome(modules.action_module_key_for_name, name, objects), outcome(model_key, name, objects))
        objects['second']['name'] = name + ' changed'
        self.assertEqual(modules.action_module_key_for_name(name, objects), 'first')
        objects['first']['category'] = 'unknown'
        self.assertEqual(outcome(modules.action_module_key_for_name, qualified({'name': name, 'category': category}), objects),
                         outcome(model_key, qualified({'name': name, 'category': category}), objects))

    def test_benchmark_import_preserves_module_search_path(self):
        code = ("import importlib, sys; before = list(sys.path); "
                "importlib.import_module('tools.benchmark_module_lookup'); "
                "assert sys.path == before, (before, sys.path)")
        result = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))

    def test_benchmark_rejects_output_difference_before_reporting_speed(self):
        from tools import benchmark_module_lookup as benchmark

        objects = {'target': {'module_kind': 'action', 'name': 'A'}}
        wrong = SimpleNamespace(action_module_key_for_name=lambda name, objects: 'wrong',
                                action_module_name_for_key=modules.action_module_name_for_key)
        current = modules.action_module_key_for_name
        with (patch.object(benchmark, 'prepare', return_value=(objects, ['A'])),
              patch.object(benchmark, 'inputs', return_value={}),
              patch.object(benchmark, 'old_module', return_value=(wrong, 'test-mutant'))):
            with self.assertRaisesRegex(AssertionError, 'before/current complete output differs'):
                benchmark.pair('test-mutant', 0)
        self.assertIs(modules.action_module_key_for_name, current)

    def test_interleaved_name_groups_and_literal_qualified_collision(self):
        objects = {
            'a1': {'module_kind': 'action', 'name': 'A', 'category': 'switch'},
            'b1': {'module_kind': 'action', 'name': 'B', 'category': 'unknown'},
            'a2': {'module_kind': 'action', 'name': 'A', 'category': 'workflow_global'},
            'b2': {'module_kind': 'action', 'name': 'B', 'category': 'unknown'},
            'literal': {'module_kind': 'action', 'name': 'A（切换模块）', 'category': 'switch'},
        }
        for selector in ('', 'A', 'B', 'A（切换模块）', 'A（工作流全局）'):
            self.assertEqual(outcome(modules.action_module_key_for_name, selector, objects), outcome(model_key, selector, objects))


if __name__ == '__main__':
    unittest.main()
