"""Saving, renaming and moving documents retain embedded action-id guards."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.services.guards import GuardService
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.services.session import ScriptSession
from macroflow.ui.qt.context import AppContext


class SaveGuardIdentityTests(unittest.TestCase):
    def test_rename_move_and_save_as_keep_guard_ids_and_saved_configuration(self):
        for operation in ('rename', 'move', 'save_as'):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                old = root / 'old' / '原脚本.json'
                old.parent.mkdir()
                folder = old.parent if operation == 'rename' else root / 'new'
                folder.mkdir(exist_ok=True)
                session = ScriptSession.new('原脚本')
                session.add_action({'type': 'global_detect', 'template': 'guard.png',
                                    'region': [0, 0, 10, 10], 'threshold': 0.85, 'jump_row': 1})
                with patch.object(storage, 'ensure_dirs'):
                    session.save(old)
                service = GuardService()
                service.register_actions(session.actions)
                self.assertEqual(len(service.guards), 1)
                original_guard = service.guards[0]
                original_key = original_guard.key
                ctx = SimpleNamespace(script_session=session, recording=SimpleNamespace(running=False),
                                      _library_refresh=LibraryRefresh(Mock()),
                                      _library_needs_scan=False, _library_workflow_updates={},
                                      workflow_session=None, library=[], module_objects={}, settings={},
                                      hotkey_bindings=[], save_settings=Mock(), refresh_library=Mock(),
                                      _append_log=Mock(), set_hotkey_bindings=Mock())
                ctx._finish_script_move = AppContext._finish_script_move.__get__(ctx)
                ctx._remap_moved_script = AppContext._remap_moved_script.__get__(ctx)
                if operation == 'rename':
                    session.script.name = '改名脚本'
                explicit = folder / '另存脚本.json' if operation == 'save_as' else None
                with (patch('macroflow.services.script_document_save.script_category_directory', return_value=folder),
                      patch.object(storage, 'ensure_dirs'),
                      patch.object(storage, 'TEMPLATE_REGIONS_PATH', root / 'template_regions.json')):
                    saved = AppContext.save_script(ctx, explicit)
                loaded = ScriptSession.load(saved)
                reloaded = GuardService()
                reloaded.register_actions(loaded.actions)
                self.assertEqual(reloaded.guards[0].key, original_key)
                self.assertEqual(reloaded.guards[0].obj, original_guard.obj)
                self.assertIs(service.guards[0], original_guard)
                self.assertEqual(session.path, saved)
                self.assertTrue(saved.is_file())
                self.assertEqual(old.exists(), operation == 'save_as')
