"""Resolve callbacks without constructing widgets or starting the application."""
import ast
import importlib
import inspect
from copy import deepcopy
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hypothesis import given, settings, strategies as st

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QKeySequence
from macroflow.services.session import ScriptSession
from macroflow.core.models import RECORDED_INPUT_STEPS_KEY, RECORDED_INPUT_TYPE
from macroflow.ui.qt.pages import scripts


def unresolved_self_members(records):
    """Resolve source assignments through MRO and each concrete Qt consumer."""
    assigned = {cls: {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
                     and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name)
                     and n.value.id == 'self'} for _path, cls, node in records}
    missing = []
    for path, cls, node in records:
        consumers = ([cls] if issubclass(cls, QObject) else
                     [candidate for _p, candidate, _n in records
                      if candidate is not cls and issubclass(candidate, cls)
                      and issubclass(candidate, QObject)] or [cls])
        for call in (n for n in ast.walk(node) if isinstance(n, ast.Call)):
            for value in [call.func, *call.args, *(k.value for k in call.keywords)]:
                if not (isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
                        and value.value.id == 'self'):
                    continue
                for consumer in consumers:
                    fields = set().union(*(assigned.get(base, set()) for base in consumer.__mro__))
                    if value.attr not in fields and not hasattr(consumer, value.attr):
                        missing.append(f'{path.name}:{value.lineno}: {node.name}.{value.attr}'
                                       f' on {consumer.__name__}')
    return missing


class QtCallbackIntegrityTests(unittest.TestCase):
    def test_every_direct_self_call_and_callback_resolves(self):
        root = Path(__file__).resolve().parents[1] / 'src/macroflow/ui/qt'
        records = []
        for path in root.rglob('*.py'):
            module = importlib.import_module('macroflow.ui.qt.' + '.'.join(path.relative_to(root).with_suffix('').parts))
            for node in ast.parse(path.read_text(encoding='utf-8')).body:
                if not isinstance(node, ast.ClassDef):
                    continue
                cls = getattr(module, node.name)
                records.append((path, cls, node))
        self.assertEqual(unresolved_self_members(records), [])

    def test_audit_resolves_parent_fields_but_reports_a_misspelled_callback(self):
        source = '''
class Parent:
    def __init__(self): self.chart = lambda: None
class Child(Parent):
    def draw(self):
        self.chart()
        self.chrat()
'''
        namespace = {}
        exec(source, namespace)
        records = [(Path('fixture.py'), namespace[node.name], node)
                   for node in ast.parse(source).body if isinstance(node, ast.ClassDef)]
        missing = unresolved_self_members(records)
        self.assertEqual(len(missing), 1)
        self.assertIn('Child.chrat on Child', missing[0])

    def test_audit_checks_every_concrete_mixin_consumer(self):
        source = '''
class Needs:
    def bind(self): self.required()
class Good(Needs, QObject):
    def required(self): pass
class Missing(Needs, QObject): pass
'''
        namespace = {'QObject': QObject}
        exec(source, namespace)
        records = [(Path('fixture.py'), namespace[node.name], node)
                   for node in ast.parse(source).body if isinstance(node, ast.ClassDef)]
        missing = unresolved_self_members(records)
        self.assertEqual(len(missing), 1)
        self.assertIn('Needs.required on Missing', missing[0])

    def test_script_page_constructor_wires_callbacks_with_only_mock_controls(self):
        page = SimpleNamespace(openScriptRequested=Mock(), width=lambda: 820)
        for name, method in inspect.getmembers(scripts.ScriptsPage, inspect.isfunction):
            if name != '__init__':
                descriptor = inspect.getattr_static(scripts.ScriptsPage, name)
                setattr(page, name, method if isinstance(descriptor, staticmethod) else method.__get__(page))
        context = Mock(settings={}, library=[], module_objects={}, script_session=None)
        with ExitStack() as stack:
            for name, value in list(vars(scripts).items()):
                if isinstance(value, type) and issubclass(value, QObject) and name != 'ScriptsPage':
                    stack.enter_context(patch.object(scripts, name))
            for name in ('standard_button', 'primary_button', 'ghost_button', 'muted', 'set_record_hook', 'hbox',
                         'numeric_field', 'script_type_combo'):
                stack.enter_context(patch.object(scripts, name))
            file_menu, more_menu = Mock(), Mock()
            scripts.QMenu.side_effect = [file_menu, more_menu]
            stack.enter_context(patch.object(scripts, 'super', return_value=Mock(), create=True))
            scripts.QComboBox.return_value.findData.return_value = 0
            scripts.ActionListEditor.return_value.model.actions.return_value = []
            scripts.ScriptsPage.__init__(page, context)
            keys = [call.args[0] for call in scripts.QShortcut.call_args_list]
            self.assertEqual(keys, [QKeySequence.StandardKey.Copy, QKeySequence.StandardKey.Paste,
                                    QKeySequence("Ctrl+D")])
            for call in scripts.QShortcut.call_args_list:
                self.assertIs(call.args[1], page.editor.view)
            shortcut = scripts.QShortcut.return_value
            self.assertEqual(shortcut.setContext.call_count, 3)
            shortcut.setContext.assert_called_with(Qt.ShortcutContext.WidgetShortcut)
            for command in (page.copy_selected, page.paste_actions, page.duplicate_selected):
                shortcut.activated.connect.assert_any_call(command)
            self.assertTrue(all(callable(call.args[0]) for call in shortcut.activated.connect.call_args_list))
            for factory in (scripts.standard_button, scripts.primary_button):
                self.assertTrue(all(callable(call.args[1]) for call in factory.call_args_list
                                    if len(call.args) > 1))
        context.scriptChanged.connect.assert_called_once_with(page._sync_from_context)
        menu_entries = [call.args[0] for call in page.file_menu.addAction.call_args_list]
        self.assertIn('打开脚本', menu_entries)
        self.assertIn('开始 / 结束录制', menu_entries)
        self.assertIn('新建脚本', menu_entries)
        self.assertEqual(menu_entries[menu_entries.index('新建脚本') + 1], '新开窗口')
        page.file_menu.addAction.assert_any_call('新开窗口', context.open_new_window)
        more_menu.addAction.assert_any_call('复制', page.copy_selected)
        for menu in (page.file_menu, more_menu):
            self.assertTrue(all(callable(call.args[1]) for call in menu.addAction.call_args_list
                                if len(call.args) > 1))
        self.assertIn('另存为', menu_entries)
        self.assertNotIn('动作编辑', menu_entries)
        self.assertFalse(hasattr(page, '_recording_timer'))

    def test_record_action_finishes_fold_and_inserts_into_original_session(self):
        session = ScriptSession.new()
        page = SimpleNamespace(_session=lambda: session, context=Mock(),
                               _source_document=scripts.ScriptsPage._source_document,
                               _current_source_row=lambda: -1, _record_into_action=Mock(),
                               _refresh_editor=Mock(), banner=Mock())
        page.context.recording.running = False
        page.context.playback.running = False
        scripts.ScriptsPage.record_action(page)
        done = page._record_into_action.call_args.args[0]
        steps = [{'type': 'click', 'x': 20, 'y': 30}]
        done(steps)
        self.assertEqual(len(session.actions), 1)
        self.assertEqual(session.actions[0]['type'], RECORDED_INPUT_TYPE)
        self.assertEqual(session.actions[0][RECORDED_INPUT_STEPS_KEY], steps)
        page._refresh_editor.assert_called_once()

    def test_recording_updates_refresh_same_session(self):
        session = ScriptSession.new()
        page = SimpleNamespace(context=SimpleNamespace(script_session=session),
                               _shown_session=session, _show_session=Mock(), _refresh_editor=Mock(),
                               _sync_document_controls=Mock())
        scripts.ScriptsPage._sync_from_context(page)
        page._refresh_editor.assert_called_once()
        page._sync_document_controls.assert_called_once_with(session)
        page._show_session.assert_not_called()

    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(changed=st.booleans(), steps=st.lists(st.fixed_dictionaries({
        'type': st.just('click'), 'x': st.integers(0, 1000), 'y': st.integers(0, 1000),
    }), min_size=1, max_size=5))
    def test_recording_callback_only_mutates_its_original_still_current_session(self, changed, steps):
        original, replacement = ScriptSession.new('original'), ScriptSession.new('replacement')
        original.add_action({'type': 'delay', 'ms': 1})
        active = [original]
        page = SimpleNamespace(_session=lambda: active[0],
                               _source_document=scripts.ScriptsPage._source_document,
                               context=SimpleNamespace(recording=SimpleNamespace(running=False),
                                                       playback=SimpleNamespace(running=False)),
                               _current_source_row=lambda: -1, _record_into_action=Mock(),
                               _refresh_editor=Mock(), banner=Mock())
        scripts.ScriptsPage.record_action(page)
        done = page._record_into_action.call_args.args[0]
        before_original, before_replacement = original.to_draft(), replacement.to_draft()
        before_steps = deepcopy(steps)
        if changed:
            active[0] = replacement
            with self.assertRaisesRegex(RuntimeError, '切换'):
                done(steps)
            self.assertEqual(original.to_draft(), before_original)
            page._refresh_editor.assert_not_called()
        else:
            done(steps)
            self.assertEqual(len(original.actions), 2)
            self.assertEqual(original.actions[-1]['type'], RECORDED_INPUT_TYPE)
            self.assertEqual(original.actions[-1][RECORDED_INPUT_STEPS_KEY], steps)
            page._refresh_editor.assert_called_once_with()
        self.assertEqual(replacement.to_draft(), before_replacement)
        self.assertEqual(steps, before_steps)

    def test_captured_key_filter_excludes_other_input_types_and_states(self):
        from macroflow.ui.qt.models import ActionTableModel, ActionFilterProxy
        actions = [{'type': 'key', 'name': 'A', 'vk': 65, 'down': True},
                   {'type': 'key', 'name': 'A', 'vk': 65, 'down': False},
                   {'type': 'click', 'button': 'left'}]
        model = ActionTableModel(actions=actions)
        proxy = ActionFilterProxy()
        proxy.setSourceModel(model)
        proxy.set_text('A')
        proxy.set_input_filter('key', 'down')
        self.assertEqual(proxy.rowCount(), 1)
        self.assertTrue(proxy.index(0, 0).data(Qt.UserRole)['down'])
