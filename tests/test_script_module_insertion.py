"""Reject non-executable module references before mutating script data."""
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.services.session import ScriptSession


class ScriptModuleInsertionTests(unittest.TestCase):
    def setUp(self):
        self.modules = {
            'recognition': new_recognition_module(name='识别', template='target.png'),
            'action': new_action_module(name='动作', recognition_key='recognition'),
            'special': new_action_module(name='特殊', category='special'),
        }
        self.registry = patch('macroflow.core.modules.load_module_objects',
                              side_effect=lambda: self.modules)
        self.registry.start()
        self.addCleanup(self.registry.stop)

    def reference(self, key, kind='image_match'):
        return {'type': kind, 'module_ref': True, 'module_key': key}

    def test_all_write_paths_reject_recognition_without_changing_history(self):
        for method in ('add_action', 'add_actions', 'replace_actions', 'update_action'):
            with self.subTest(method=method):
                session = ScriptSession.new()
                session.script.actions = [{'type': 'delay', 'ms': 1}]
                before = copy.deepcopy(session.actions)
                bad = self.reference('recognition')
                with self.assertRaisesRegex(ValueError, '动作模块'):
                    if method == 'update_action':
                        session.update_action(0, bad)
                    elif method == 'add_action':
                        session.add_action(bad)
                    else:
                        getattr(session, method)([{'type': 'delay', 'ms': 2}, bad])
                self.assertEqual(session.actions, before)
                self.assertFalse(session.dirty)
                self.assertFalse(session.history.can_undo)

    def test_missing_disabled_and_broken_bindings_are_rejected(self):
        for key, change, message in (
            ('missing', {}, '不存在'),
            ('action', {'enabled': False}, '禁用'),
            ('action', {'recognition_key': 'missing'}, '识别模块'),
        ):
            with self.subTest(key=key, change=change):
                original = copy.deepcopy(self.modules)
                self.modules['action'].update(change)
                with self.assertRaisesRegex(ValueError, message):
                    ScriptSession.new().add_action(self.reference(key))
                self.modules = original
        self.modules['recognition']['enabled'] = False
        with self.assertRaisesRegex(ValueError, '禁用'):
            ScriptSession.new().add_action(self.reference('action'))

    def test_nested_executable_references_are_rejected(self):
        for field in ('failure_actions', 'on_success_actions', 'on_timeout_actions'):
            with self.subTest(field=field):
                row = {'type': 'delay', 'ms': 1, field: [self.reference('recognition')]}
                with self.assertRaisesRegex(ValueError, '动作模块'):
                    ScriptSession.new().add_action(row)

    def test_action_special_and_recognition_conditions_remain_allowed(self):
        session = ScriptSession.new()
        session.add_actions([
            self.reference('action'), self.reference('special'),
            self.reference('action', 'global_detect'),
            {'type': 'multi_condition_click', 'conditions': [
                {'type': 'image', 'module_ref': True, 'module_key': 'recognition'}]},
            {'type': 'image_match', 'module_ref': False, 'template': 'target.png'},
        ])
        self.assertEqual(len(session.actions), 5)

    def test_existing_bad_reference_is_reported_on_save(self):
        session = ScriptSession.new()
        session.script.actions = [self.reference('recognition')]
        self.assertTrue(any('第 1 行' in e and '动作模块' in e
                            for e in session.validation_errors()))
        with patch('macroflow.services.session.storage.save_script') as save:
            with self.assertRaisesRegex(ValueError, '动作模块'):
                session.save('unused.json')
            save.assert_not_called()

    def test_editor_commit_rejects_bad_reference_before_changing_model(self):
        from macroflow.ui.qt.action_editor import ActionListEditor
        editor = SimpleNamespace(module_objects=self.modules, model=Mock(), _on_changed=Mock())
        with patch('macroflow.ui.qt.action_editor.QMessageBox.warning') as warning:
            ActionListEditor._commit(editor, [self.reference('recognition')])
        warning.assert_called_once()
        editor.model.set_actions.assert_not_called()
        editor._on_changed.assert_not_called()

    def test_range_insertion_reports_error_without_changing_script(self):
        from macroflow.ui.qt.pages.scripts import ScriptsPage
        session = ScriptSession.new()
        page = SimpleNamespace(_session=lambda: session, banner=Mock(),
                               _current_source_row=lambda: -1, _refresh_editor=Mock())
        source = SimpleNamespace(actions=[self.reference('recognition')])
        dialog = Mock()
        dialog.exec.return_value = 1
        dialog.selection.return_value = (1, 1)
        with patch('macroflow.ui.qt.pages.scripts.QFileDialog.getOpenFileName',
                   return_value=('bad.json', '')), \
             patch('macroflow.ui.qt.pages.scripts.storage.load_script', return_value=source), \
             patch('macroflow.ui.qt.pages.scripts.ScriptRangeDialog', return_value=dialog):
            ScriptsPage.insert_range(page)
        self.assertEqual(session.actions, [])
        self.assertFalse(session.dirty)
        page._refresh_editor.assert_not_called()
        self.assertIn('动作模块', page.banner.show_message.call_args.args[0])

    def test_duplicate_invalid_rows_reports_error_without_changing_history(self):
        from macroflow.ui.qt.pages.scripts import ScriptsPage
        session = ScriptSession.new()
        session.script.actions = [self.reference('recognition')]
        page = SimpleNamespace(_session=lambda: session, banner=Mock(),
                               _selected_source_rows=lambda: [0], _refresh_editor=Mock())
        ScriptsPage.duplicate_selected(page)
        self.assertEqual(len(session.actions), 1)
        self.assertFalse(session.dirty)
        self.assertIn('动作模块', page.banner.show_message.call_args.args[0])

    def test_batch_delay_rejects_entire_batch_before_any_change(self):
        from macroflow.ui.qt.pages.scripts import ScriptsPage
        session = ScriptSession.new()
        session.script.actions = [{'type': 'delay', 'ms': 1}, self.reference('recognition')]
        before = copy.deepcopy(session.actions)
        page = SimpleNamespace(_session=lambda: session, banner=Mock(),
                               _selected_source_rows=lambda: [0, 1],
                               context=SimpleNamespace(module_objects=self.modules))
        with patch('macroflow.ui.qt.pages.scripts.ask_integer', return_value=(100, True)):
            ScriptsPage.batch_delay(page)
        self.assertEqual(session.actions, before)
        self.assertFalse(session.dirty)
        self.assertFalse(session.history.can_undo)
        self.assertIn('动作模块', page.banner.show_message.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
