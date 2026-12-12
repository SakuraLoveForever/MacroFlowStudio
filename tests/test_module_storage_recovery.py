"""Recover module repository reads without destroying an invalid source."""

import tempfile
import unittest
from hashlib import sha1
from pathlib import Path
from unittest.mock import patch

from macroflow.core import storage
from macroflow.core.models import END_CURRENT_SCRIPT_LABEL


class ModuleStorageRecoveryTests(unittest.TestCase):
    def test_partial_backup_does_not_block_a_later_save(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'template_regions.json'
            backups = Path(folder) / 'backups'
            backups.mkdir()
            data = b'null'
            path.write_bytes(data)
            archive = backups / f'{path.stem}.invalid-{sha1(data).hexdigest()}.json'
            archive.write_bytes(data[:2])
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                    patch.object(storage, 'OVERWRITTEN_BACKUPS_DIR', backups), \
                    self.assertLogs(storage.__name__, level='WARNING'):
                storage.save_module_objects({})

            self.assertEqual(archive.read_bytes(), data)
            self.assertEqual(path.read_bytes(), b'{}')

    def test_corrupt_file_loads_builtins_and_is_preserved_on_first_save(self):
        for invalid in (b'[]', b'null', b'42', b'"wrong"', b'{', b'\xff'):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'template_regions.json'
                backups = Path(folder) / 'backups'
                path.write_bytes(invalid)
                with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                        patch.object(storage, 'OVERWRITTEN_BACKUPS_DIR', backups):
                    with self.assertLogs(storage.__name__, level='WARNING'):
                        loaded = storage.load_module_objects()
                    self.assertEqual(set(loaded), {'重新执行工作流', END_CURRENT_SCRIPT_LABEL})
                    self.assertEqual(path.read_bytes(), invalid)
                    self.assertFalse(backups.exists())

                    with self.assertLogs(storage.__name__, level='WARNING'):
                        storage.save_module_objects(loaded)
                    files = list(backups.iterdir())
                    self.assertEqual(len(files), 1)
                    self.assertEqual(files[0].read_bytes(), invalid)
                    self.assertEqual(set(storage.load_module_objects()), set(loaded))
                    storage.save_module_objects(loaded)
                    self.assertEqual(list(backups.iterdir()), files)

    def test_missing_or_empty_object_is_a_normal_repository(self):
        for initial in (None, b'{}'):
            with self.subTest(initial=initial), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'template_regions.json'
                backups = Path(folder) / 'backups'
                if initial is not None:
                    path.write_bytes(initial)
                with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                        patch.object(storage, 'OVERWRITTEN_BACKUPS_DIR', backups), \
                        self.assertNoLogs(storage.__name__, level='WARNING'):
                    loaded = storage.load_module_objects()
                    storage.save_module_objects(loaded)
                self.assertIn('重新执行工作流', loaded)
                self.assertFalse(backups.exists())

    def test_archive_failure_prevents_replacing_invalid_source(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'template_regions.json'
            unavailable = Path(folder) / 'backups'
            path.write_bytes(b'null')
            unavailable.write_bytes(b'not a directory')
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                    patch.object(storage, 'OVERWRITTEN_BACKUPS_DIR', unavailable):
                with self.assertRaises(OSError):
                    storage.save_module_objects({})
            self.assertEqual(path.read_bytes(), b'null')

    def test_save_retry_reuses_the_existing_corruption_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'template_regions.json'
            backups = Path(folder) / 'backups'
            path.write_bytes(b'null')
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                    patch.object(storage, 'OVERWRITTEN_BACKUPS_DIR', backups), \
                    self.assertLogs(storage.__name__, level='WARNING'):
                with patch.object(storage, '_write_json', side_effect=OSError('write unavailable')):
                    with self.assertRaises(OSError):
                        storage.save_module_objects({})
                self.assertEqual(path.read_bytes(), b'null')
                files = list(backups.iterdir())
                self.assertEqual(len(files), 1)
                storage.save_module_objects({})
                self.assertEqual(list(backups.iterdir()), files)
                self.assertEqual(files[0].read_bytes(), b'null')
