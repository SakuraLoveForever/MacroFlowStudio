"""Fast document-save checks; no Qt context or widgets are imported."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import subprocess
import sys

from macroflow.core import storage
from macroflow.services.session import ScriptSession
from macroflow.services.script_document_save import save_script_document, finish_script_move, remap_document_references


class ScriptDocumentSaveTests(TestCase):
    def test_module_import_does_not_load_qt(self):
        result = subprocess.run([sys.executable, '-c',
            'import sys; import macroflow.services.script_document_save; '
            'assert not any(k.startswith("PySide6") for k in sys.modules)'],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_save_persists_current_document_before_refresh(self):
        with TemporaryDirectory() as raw:
            root = Path(raw)
            session = ScriptSession.new('document')
            events, settings = [], {'editor_draft': {'old': True}}
            target = root / 'document.json'
            with patch.object(storage, 'BASE_DIR', root), patch.object(storage, 'ensure_dirs'):
                saved = save_script_document(session, target, current_document=True,
                    separate_document=False, settings=settings, library=[], source_changed=Mock(),
                    persist_settings=lambda: events.append(('persist', target.is_file())),
                    refresh_library=lambda: events.append(('refresh', target.is_file())),
                    finish_move=Mock())
            self.assertEqual(saved, target)
            self.assertEqual(events, [('persist', True), ('refresh', True)])
            self.assertNotIn('editor_draft', settings)
            self.assertEqual(settings['last_script_path'], 'document.json')

    def test_save_other_document_retains_active_draft(self):
        with TemporaryDirectory() as raw:
            root = Path(raw)
            session = ScriptSession.new('document')
            settings = {'editor_draft': {'old': True}, 'last_script_path': 'active.json'}
            with patch.object(storage, 'BASE_DIR', root), patch.object(storage, 'ensure_dirs'):
                save_script_document(session, root / 'other.json', current_document=False,
                    separate_document=True, settings=settings, library=[], source_changed=Mock(),
                    persist_settings=Mock(), refresh_library=Mock(), finish_move=Mock())
            self.assertEqual(settings, {'editor_draft': {'old': True}, 'last_script_path': 'active.json'})

    def test_move_keeps_source_until_reference_and_settings_are_saved(self):
        with TemporaryDirectory() as raw:
            source, target = Path(raw) / 'old.json', Path(raw) / 'new.json'
            source.write_text('old'); target.write_text('new')
            session = SimpleNamespace(pending_move=(source, target))
            events = []
            finish_script_move(session,
                remap=lambda a, b: events.append(('remap', a.exists(), b.exists())),
                persist_settings=lambda: events.append(('persist', source.exists())),
                refresh_library=Mock())
            self.assertEqual(events, [('remap', True, True), ('persist', True)])
            self.assertFalse(source.exists())
            self.assertIsNone(session.pending_move)

    def test_failed_move_can_retry_without_losing_either_copy(self):
        with TemporaryDirectory() as raw:
            source, target = Path(raw) / 'old.json', Path(raw) / 'new.json'
            source.write_text('old'); target.write_text('new')
            session = SimpleNamespace(pending_move=(source, target))
            refresh, persist = Mock(), Mock()
            with self.assertRaisesRegex(ValueError, '保留旧脚本'):
                finish_script_move(session, remap=Mock(side_effect=PermissionError('locked')),
                    persist_settings=persist, refresh_library=refresh)
            self.assertEqual(session.pending_move, (source, target))
            self.assertTrue(source.exists() and target.exists())
            persist.assert_not_called(); refresh.assert_called_once()
            finish_script_move(session, remap=Mock(), persist_settings=persist, refresh_library=refresh)
            self.assertIsNone(session.pending_move)
            self.assertFalse(source.exists())

    def test_remap_updates_open_histories_once_and_keeps_notification_order(self):
        with TemporaryDirectory() as raw:
            root = Path(raw)
            source, target = root / 'old.json', root / 'new.json'
            session = ScriptSession.new('reference')
            session.add_action({'type': 'script_ref', 'script': str(source)})
            session.checkpoint()
            modules = {'on_success_actions': [{'type': 'script_ref', 'script': str(source)}]}
            workflow = SimpleNamespace(path=None, is_python_source=False, history=Mock(),
                steps=[{'kind': 'script', 'script': str(source)}], dirty=True,
                to_draft=Mock(return_value={'draft': True}))
            events, settings = [], {}
            bindings = [{'script': str(source)}]
            with patch.object(storage, 'BASE_DIR', root), patch(
                'macroflow.services.script_document_save.script_references.remap_references_on_disk',
                return_value={source.resolve(): 'new.json'}), patch.object(
                session.history, 'remap_script_references', wraps=session.history.remap_script_references
            ) as remap_history:
                remap_document_references(source, target, workflow=workflow, library=[], modules=modules,
                    sessions=[session, None, session], hotkey_bindings=bindings, settings=settings,
                    modules_changed=lambda: events.append('modules'),
                    hotkeys_updated=lambda n: events.append(('hotkeys', n)),
                    workflow_changed=lambda: events.append('workflow'))
            self.assertEqual(events, ['modules', ('hotkeys', 1), 'workflow'])
            remap_history.assert_called_once()
            self.assertEqual(session.actions[0]['script'], 'new.json')
            self.assertEqual(workflow.steps[0]['script'], 'new.json')
            self.assertEqual(settings['workflow_draft'], {'draft': True})
            self.assertEqual(bindings[0]['script'], 'new.json')
