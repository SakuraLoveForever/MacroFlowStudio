"""Workflow save ordering checks without a Qt shell."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import subprocess
import sys

from macroflow.core import storage
from macroflow.core.models import Workflow
from macroflow.services.session import WorkflowSession
from macroflow.services.library import LibraryItem
from macroflow.services.workflow_document_save import save_workflow_document


class WorkflowDocumentSaveTests(TestCase):
    def save(self, session, target, **overrides):
        args = dict(settings={}, library=[], persist_settings=Mock(), workflow_changed=Mock(),
                    refresh_library=Mock(), log=Mock())
        args.update(overrides)
        return save_workflow_document(session, target, **args)

    def test_import_does_not_load_qt(self):
        result = subprocess.run([sys.executable, '-c',
            'import sys; import macroflow.services.workflow_document_save; '
            'assert not any(k.startswith("PySide6") for k in sys.modules)'],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_existing_entry_emits_change_only_after_settings_saved(self):
        with TemporaryDirectory() as raw:
            root = Path(raw)
            target = root / 'flow.json'
            session = WorkflowSession(Workflow(name='flow'))
            settings = {'workflow_draft': {'unsaved': True}}
            events = []
            entry = LibraryItem(kind='workflow', path=target, name='flow', category='common', detail='.')
            with patch.object(storage, 'BASE_DIR', root), patch.object(storage, 'ensure_dirs'), patch.object(
                    storage, 'script_category_from_dir', return_value='common'):
                saved = self.save(session, target, settings=settings, library=[entry],
                    persist_settings=lambda: events.append(('persist', target.exists(), dict(settings))),
                    workflow_changed=lambda: events.append(('changed',)),
                    refresh_library=lambda: events.append(('refresh',)))
            self.assertEqual(saved, target)
            self.assertEqual(events, [('persist', True, {'workflow_path': 'flow.json'}), ('changed',)])

    def test_new_entry_refreshes_after_save_without_workflow_signal(self):
        with TemporaryDirectory() as raw:
            target = Path(raw) / 'new.json'
            refresh, changed = Mock(), Mock()
            with patch.object(storage, 'ensure_dirs'):
                self.save(WorkflowSession(Workflow(name='new')), target,
                          workflow_changed=changed, refresh_library=refresh)
            self.assertTrue(target.exists())
            changed.assert_not_called()
            refresh.assert_called_once_with()

    def test_rename_writes_new_file_before_removing_old(self):
        with TemporaryDirectory() as raw:
            root = Path(raw)
            source, target = root / 'old.json', root / 'new.json'
            source.write_text('old')
            session = WorkflowSession(Workflow(name='new'), path=source)
            events = []
            with patch('macroflow.services.workflow_document_save.workflow_save_target',
                       return_value=(target, source)), patch.object(storage, 'ensure_dirs'):
                self.save(session, None,
                    persist_settings=lambda: events.append((source.exists(), target.exists())))
            self.assertEqual(events, [(False, True)])

    def test_failed_save_keeps_old_file_settings_and_notifications(self):
        with TemporaryDirectory() as raw:
            source, target = Path(raw) / 'old.json', Path(raw) / 'new.json'
            source.write_text('old')
            session = WorkflowSession(Workflow(name='new'), path=source)
            settings = {'workflow_draft': {'keep': True}}
            persist, refresh, changed = Mock(), Mock(), Mock()
            with patch('macroflow.services.workflow_document_save.workflow_save_target',
                       return_value=(target, source)), patch.object(
                       session, 'save', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    self.save(session, None, settings=settings, persist_settings=persist,
                              refresh_library=refresh, workflow_changed=changed)
            self.assertEqual(source.read_text(), 'old')
            self.assertEqual(settings, {'workflow_draft': {'keep': True}})
            persist.assert_not_called(); refresh.assert_not_called(); changed.assert_not_called()

    def test_failed_old_file_cleanup_logs_and_keeps_saved_document(self):
        with TemporaryDirectory() as raw:
            source, target = Path(raw) / 'old.json', Path(raw) / 'new.json'
            source.write_text('old')
            session = WorkflowSession(Workflow(name='new'), path=source)
            log, persist = Mock(), Mock()
            unlink = Path.unlink
            def blocked(path, *args, **kwargs):
                if path == source:
                    raise PermissionError('locked')
                return unlink(path, *args, **kwargs)
            with patch('macroflow.services.workflow_document_save.workflow_save_target',
                       return_value=(target, source)), patch.object(storage, 'ensure_dirs'), patch.object(
                       Path, 'unlink', blocked):
                self.save(session, None, log=log, persist_settings=persist)
            self.assertTrue(source.exists() and target.exists())
            log.assert_called_once_with(f'删除旧工作流文件失败：{source}')
            persist.assert_called_once_with()

    def test_settings_failure_does_not_publish_library_notification(self):
        with TemporaryDirectory() as raw:
            target = Path(raw) / 'flow.json'
            refresh, changed = Mock(), Mock()
            with patch.object(storage, 'ensure_dirs'), self.assertRaisesRegex(OSError, 'settings locked'):
                self.save(WorkflowSession(Workflow(name='flow')), target,
                    persist_settings=Mock(side_effect=OSError('settings locked')),
                    workflow_changed=changed, refresh_library=refresh)
            self.assertTrue(target.exists())
            refresh.assert_not_called(); changed.assert_not_called()
