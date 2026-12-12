"""Discovery path-cost budget and filesystem changes, without creating UI."""
from pathlib import Path, PurePosixPath, PureWindowsPath
import tempfile
from unittest import TestCase
from unittest.mock import patch

from macroflow.core import storage
from macroflow.core.script_paths import ScriptCategoryIndex
from macroflow.services import library


class CategoryPathSemanticsTests(TestCase):
    def test_category_path_boundaries_match_pathlib(self):
        cases = (
            (PureWindowsPath, 'C:/Scripts', 'c:/SCRIPTS/nested/a.py', 'event'),
            (PureWindowsPath, 'C:/Scripts', 'C:/Scripts2/a.py', ''),
            (PureWindowsPath, 'C:/Scripts', 'D:/Scripts/a.py', ''),
            (PureWindowsPath, '//Server/Share/Scripts', '//SERVER/SHARE/scripts/a.py', 'event'),
            (PureWindowsPath, '//Server/Share/Scripts', '//Server/Other/Scripts/a.py', ''),
            (PureWindowsPath, 'C:/Straße', 'C:/STRASSE/a.py', ''),
            (PureWindowsPath, 'C:/Scripts', 'C:/Scripts/../outside/a.py', 'event'),
            (PurePosixPath, '/Scripts', '/scripts/a.py', ''),
            (PurePosixPath, '/Scripts', '/Scripts/a.py', 'event'),
            (PurePosixPath, 'scripts', 'scripts/a.py', 'event'),
        )
        for flavour, root, target, expected in cases:
            with self.subTest(root=root, target=target):
                index = ScriptCategoryIndex((('event', flavour(root)),), ())
                self.assertEqual(index.category(flavour(target)), expected)

    def test_import_labels_remain_case_sensitive_after_root_matching(self):
        index = ScriptCategoryIndex((), (('event', '活动'),))
        root = PureWindowsPath('//Server/Share/imports')
        for path, expected in (
            ('//SERVER/SHARE/IMPORTS/demo/scripts/活动/a.py', 'event'),
            ('//Server/Share/imports/demo/SCRIPTS/活动/a.py', ''),
            ('//Server/Share/imports2/demo/scripts/活动/a.py', ''),
            ('//Server/Other/imports/demo/scripts/活动/a.py', ''),
        ):
            with self.subTest(path=path):
                self.assertEqual(index.imported_category(PureWindowsPath(path), root), expected)


class LibraryDiscoveryPerformanceTests(TestCase):
    def setUp(self):
        folder = storage.BASE_DIR / '.tmp' / 'macro-upgrade-20261202' / 'library-opt'
        folder.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.scripts = self.root / 'scripts'
        self.workflows = self.root / 'workflows'
        self.scripts.mkdir()
        self.workflows.mkdir()
        for name, value in (('BASE_DIR', self.root), ('SCRIPTS_DIR', self.scripts),
                            ('WORKFLOWS_DIR', self.workflows)):
            context = patch.object(storage, name, value)
            context.start()
            self.addCleanup(context.stop)

    def write(self, relative, source='{"actions":[]}'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding='utf-8')
        return path

    def test_discovery_avoids_per_root_pathlib_ancestry_walks(self):
        for row in range(24):
            self.write(f'scripts/活动/nested/entry{row:02}.json')
        original = Path.is_relative_to
        calls = []

        def is_relative_to(path, root):
            calls.append((path, root))
            return original(path, root)

        with patch.object(Path, 'is_relative_to', is_relative_to):
            items = library.discover_library(studio_scripts=True)
        self.assertEqual([(item.name, item.category) for item in items],
                         [(f'entry{row:02}', 'event') for row in range(24)])
        # One detail-formatting relation per item is permitted. Reserved roots
        # and category roots must not walk parents for every candidate/root pair.
        self.assertLessEqual(len(calls), len(items))

    def test_next_scan_reads_edits_renames_additions_deletions_and_settings(self):
        source = self.write('scripts/native.py', 'MACROFLOW={"script_type":"event"}\ndef main(ctx): pass\n')
        removed = self.write('scripts/remove.json')
        self.assertEqual([(item.name, item.category) for item in library.discover_library(studio_scripts=True)],
                         [('remove', 'level'), ('native', 'event')])
        removed.unlink()
        renamed = source.rename(source.with_name('renamed.py'))
        renamed.write_text('MACROFLOW={"script_type":"challenge"}\ndef main(ctx): pass\n', encoding='utf-8')
        self.write('scripts/new.json')
        self.assertEqual([(item.name, item.category) for item in library.discover_library(studio_scripts=True)],
                         [('new', 'level'), ('renamed', 'challenge')])
        self.assertEqual([item.category for item in library.discover_library(
            {'event_scripts_dir': str(self.scripts)}, studio_scripts=True)], ['event', 'event'])
        renamed.write_text('def main(:\n', encoding='utf-8')
        self.assertEqual([item.name for item in library.discover_library(studio_scripts=True)], ['new'])

    def test_reserved_directory_alias_is_pruned_but_sibling_is_retained(self):
        self.write('scripts/local.json')
        self.write('workflows/actual.json')
        self.write('workflows2/sibling.json')
        alias = self.scripts / 'alias'
        alias.mkdir()
        self.write('scripts/alias/hidden.json')
        original = Path.resolve

        def resolve(path, *args, **kwargs):
            return self.workflows if path == alias else original(path, *args, **kwargs)

        with patch.object(Path, 'resolve', resolve):
            result = library.discover_library(
                {'challenge_scripts_dir': str(self.root / 'workflows2')}, studio_scripts=True)
        self.assertEqual([(item.kind, item.name, item.category) for item in result],
                         [('script', 'local', 'level'), ('script', 'sibling', 'challenge'),
                          ('workflow', 'actual', '')])

    def test_each_scan_parses_every_python_candidate_and_never_executes(self):
        self.write('scripts/python/valid.py', 'def main(ctx):\n    raise AssertionError("not executed")\n')
        self.write('scripts/python/broken.py', 'def main(:\n')
        with patch.object(storage, 'read_python_entry', wraps=storage.read_python_entry) as read:
            for _ in range(2):
                self.assertEqual([item.name for item in library.discover_library(studio_scripts=True)], ['valid'])
        self.assertEqual(read.call_count, 4)

    def test_deleted_during_scan_is_skipped_and_duplicate_roots_keep_order(self):
        deleted = self.write('scripts/a.json')
        retained = self.write('scripts/b.json')
        original = Path.is_file

        def is_file(path):
            if path == deleted:
                deleted.unlink(missing_ok=True)
            return original(path)

        with patch.object(Path, 'is_file', is_file):
            result = library.discover_library({'event_scripts_dir': str(self.scripts)}, studio_scripts=True)
        self.assertEqual([(item.path, item.category, item.detail) for item in result],
                         [(retained, 'event', 'scripts')])
