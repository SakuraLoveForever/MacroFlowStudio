"""Reader/document contracts retain real validation, storage and session owners."""
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st

from macroflow.core import storage
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.core.workflow_plugins import process_absence_guard_config
from macroflow.execution.python_script import _request
from tests import test_qt_script_close as close


names = st.text(alphabet='abcXYZ汉字怪物Ωé123', min_size=1, max_size=12)


class RemainingReaderProperties(unittest.TestCase):
    @settings(max_examples=24, deadline=None)
    @given(name=names, duration=st.integers(1, 86400000))
    def test_process_absence_timeout_keeps_restart_recovery_contract(self, name, duration):
        config = {'process_name': ' ' + name + ' ', 'duration_ms': duration}
        before = copy.deepcopy(config)
        self.assertEqual(process_absence_guard_config(config), {
            'name': '进程缺失重启', 'recognize': 'process', 'process_name': name,
            'interval_ms': 500, 'run_code_on_timeout': True,
            'not_found_timeout_ms': duration, 'plugin': 'process_absence_restart',
            'on_timeout_actions': [{'type': 'restart_workflow', 'restart_workflow_target_row': 1,
                                    'restart_workflow_restore_repeats': True}]})
        self.assertEqual(config, before)

    @settings(max_examples=15, deadline=None)
    @example(delays=list(range(14)))
    @given(delays=st.lists(st.integers(0, 1000), min_size=1, max_size=14))
    def test_close_stack_preserves_lifo_session_history_and_source_owner(self, delays):
        page, owners = close._FakePage(), []
        for delay in delays:
            session = close._session()
            session.add_action({'type': 'delay', 'ms': delay})
            owners.append((session, session.history, session.source_buffer, session.snapshot()['actions']))
            page.context.script_session = session
            page.close_script()
            self.assertIsNone(page.context.script_session)
            self.assertNotIn('editor_draft', page.context.settings)
        self.assertEqual(len(page._closed_stack), min(10, len(owners)))
        for session, history, buffer, actions in reversed(owners[-10:]):
            page.undo_open_script()
            self.assertIs(page.context.script_session, session)
            self.assertIs(session.history, history)
            self.assertIs(session.source_buffer, buffer)
            self.assertTrue(session.dirty)
            self.assertEqual(session.actions, actions)
            self.assertTrue(session.undo())
            self.assertEqual(session.actions, [])
            self.assertTrue(session.redo())
            self.assertEqual(session.actions, actions)
        self.assertFalse(page.undo_open_button.enabled)
        self.assertEqual(page.context.saved, len(delays) + min(10, len(delays)))
        self.assertEqual(page.context.scriptChanged.emitted, page.context.saved)

    @settings(max_examples=18, deadline=None)
    @example(operations=['undo', 'new', 'cancel', 'close', 'cancel', 'undo', 'clear', 'undo'])
    @given(operations=st.lists(st.sampled_from(['new', 'close', 'undo', 'cancel', 'clear']),
                               min_size=1, max_size=25))
    def test_close_restore_cancellation_and_empty_stack_trace(self, operations):
        page, current, stack, saved = close._FakePage(), None, [], 0
        for operation in operations:
            if operation == 'new':
                current = close._session()
                page.context.script_session = current
            elif operation == 'close':
                page.close_script()
                if current is not None:
                    stack = (stack + [current])[-10:]
                    current = None
                    saved += 1
            elif operation == 'undo':
                page.undo_open_script()
                if stack:
                    current = stack.pop()
                    saved += 1
            elif operation == 'clear':
                page._clear_closed_stack()
                stack.clear()
            else:
                page._confirm_discard = lambda: False
                page.close_script()
                page.undo_open_script()
                page._confirm_discard = lambda: True
            self.assertIs(page.context.script_session, current)
            self.assertEqual([id(owner) for owner in page._closed_stack], [id(owner) for owner in stack])
            self.assertEqual(page.context.saved, saved)
            self.assertEqual(page.context.scriptChanged.emitted, saved)

    @settings(max_examples=15, deadline=None)
    @given(name=st.sampled_from(['图像', 'nested Ω', 'é']), count=st.integers(1, 4),
           absolute=st.booleans())
    def test_inventory_counts_only_image_recognition_owners(self, name, count, absolute):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            image = base / 'images' / name / 'target.PNG'
            image.parent.mkdir(parents=True)
            image.write_bytes(b'not decoded')
            (image.parent / 'unused.jpg').write_bytes(b'not decoded either')
            (image.parent / 'ignore.txt').write_text('ignored', encoding='utf-8')
            template = str(image) if absolute else image.relative_to(base).as_posix()
            objects = {f'r{i}': new_recognition_module(name=f'识别{i}', template=template)
                       for i in range(count)}
            objects['action'] = {**new_action_module(name='动作', recognition_key='r0'),
                                 'template': template}
            objects['untyped'] = {'template': template}
            objects['text'] = {**objects['r0'], 'recognize': 'text'}
            before = copy.deepcopy(objects)
            with patch.object(storage, 'BASE_DIR', base):
                rows = storage.module_image_inventory(image.parent, objects)
            self.assertEqual(len(rows), 2)
            self.assertEqual([row['path'].replace('\\', '/') for row in rows],
                             [path.relative_to(base).as_posix()
                              for path in [image, image.parent / 'unused.jpg']])
            adopted = next(row for row in rows if row['module_keys'])
            self.assertEqual(adopted['module_keys'], [f'r{i}' for i in range(count)])
            self.assertEqual(adopted['module_key'], 'r0')
            self.assertEqual(adopted['status'], f'已采用（{count} 个）')
            self.assertEqual(adopted['path'].replace('\\', '/'), image.relative_to(base).as_posix())
            self.assertEqual(next(row for row in rows if not row['module_keys'])['status'], '未采用')
            self.assertEqual(objects, before)

    @settings(max_examples=20, deadline=None)
    @given(name=names, distinct_categories=st.booleans())
    def test_python_module_name_resolution_rejects_before_execution(self, name, distinct_categories):
        recognition = new_recognition_module(name=name, template='images/fake.png')
        first = new_action_module(name=name, recognition_key='r', category='switch')
        objects = {'r': recognition, 'a': first}
        player = SimpleNamespace(_execute_action=Mock(return_value='executed'))
        with patch.object(storage, 'load_module_objects', side_effect=lambda **kwargs: objects):
            self.assertEqual(_request('module', {'key': name}, player, None, set(), 0, {}), 'executed')
            self.assertEqual(player._execute_action.call_args.args[0]['module_key'], 'a')
            player._execute_action.reset_mock()
            with self.assertRaisesRegex(ValueError, '找不到动作模块「r」'):
                _request('module', {'key': 'r'}, player, None, set(), 0, {})
            objects['b'] = new_action_module(name=name, recognition_key='r',
                category='workflow_global' if distinct_categories else 'switch')
            expected = (f'动作模块「{name}」重名，请使用：{name}（切换模块）、{name}（工作流全局）。'
                        if distinct_categories else f'动作模块「{name}」重名，请在模块库中改成不同名称。')
            with self.assertRaises(ValueError) as error:
                _request('module', {'key': name}, player, None, set(), 0, {})
            self.assertEqual(str(error.exception), expected)
            player._execute_action.assert_not_called()
            if distinct_categories:
                for selector, key in [(name + '（切换模块）', 'a'), (name + '（工作流全局）', 'b')]:
                    player._execute_action.reset_mock()
                    _request('module', {'key': selector}, player, None, set(), 0, {})
                    player._execute_action.assert_called_once()
                    self.assertEqual(player._execute_action.call_args.args[0]['module_key'], key)
