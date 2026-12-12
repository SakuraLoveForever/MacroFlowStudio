"""Directory categories reuse one canonical root snapshot per library discovery."""
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from macroflow.core import storage
from macroflow.services import library


class LibraryCategoryIndexTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=storage.BASE_DIR / '.tmp')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.scripts, self.workflows = self.root / 'scripts', self.root / 'workflows'
        self.scripts.mkdir()
        self.workflows.mkdir()
        for name, value in (('BASE_DIR', self.root), ('SCRIPTS_DIR', self.scripts),
                            ('WORKFLOWS_DIR', self.workflows)):
            context = patch.object(storage, name, value)
            context.start()
            self.addCleanup(context.stop)

    def write(self, relative, text='{"actions":[]}'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_directory_roots_resolve_once_per_scan_not_once_per_file(self):
        for index in range(24):
            self.write(f'scripts/entry{index:02}.json', '{"settings":{"category":"event"},"actions":[]}')
        original, counts = Path.resolve, {}
        category_roots = {self.root / Path(default) for _, _, default in storage.SCRIPT_CATEGORY_DIRS}

        def resolve(path, *args, **kwargs):
            if path in category_roots:
                counts[path] = counts.get(path, 0) + 1
            return original(path, *args, **kwargs)

        with patch.object(Path, 'resolve', resolve):
            items = library.discover_library(studio_scripts=True)
        self.assertEqual(len(items), 24)
        self.assertTrue(all(item.category == 'event' for item in items))
        self.assertEqual(counts, {path: 1 for path in category_roots})

    def test_scan_preserves_deepest_category_and_next_scan_reads_new_settings(self):
        target = self.write('custom/parent/nested/one.json')
        sibling = self.write('custom/parent/two.json')
        settings = {'level_pack_scripts_dir': str(target.parent.parent),
                    'switch_scripts_dir': f'"{target.parent}"'}
        items = library.discover_library(settings, studio_scripts=True)
        self.assertEqual([(item.path, item.category) for item in items],
                         [(target, 'switch'), (sibling, 'level_pack')])
        settings['switch_scripts_dir'] = str(self.root / 'elsewhere')
        items = library.discover_library(settings, studio_scripts=True)
        self.assertEqual([(item.path, item.category) for item in items],
                         [(target, 'level_pack'), (sibling, 'level_pack')])

    def test_imported_category_and_source_metadata_do_not_execute_sources(self):
        imported = self.write('imports/demo/scripts/活动/bundle.json')
        python = self.write('scripts/native.py',
                            'MACROFLOW={"script_type":"mainline"}\ndef main(ctx):\n    raise AssertionError("not executed")\n')
        items = library.discover_library(studio_scripts=True)
        self.assertEqual([(item.path, item.category) for item in items],
                         [(python, 'mainline'), (imported, 'event')])

    def test_equal_depth_category_order_matches_the_existing_definition(self):
        target = self.write('scripts/shared/entry.json')
        settings = {'challenge_scripts_dir': str(target.parent),
                    'event_scripts_dir': str(target.parent)}
        self.assertEqual(storage.script_category_from_dir(target, settings), 'challenge')
        self.assertEqual(library.discover_library(settings, studio_scripts=True)[0].category, 'challenge')

    def test_storage_none_and_invalid_target_keep_existing_empty_category(self):
        self.assertEqual(storage.script_category_from_dir(None), '')
        with patch.object(Path, 'resolve', side_effect=OSError('missing drive')):
            self.assertEqual(storage.script_category_from_dir('scripts/x.json'), '')

    def test_broken_category_root_keeps_scan_fallback_and_valid_entries(self):
        target = self.write('scripts/a.json', '{"settings":{"category":"event"},"actions":[]}')
        original = Path.resolve
        bad = self.root / 'bad-category'

        def resolve(path, *args, **kwargs):
            if path == bad:
                raise OSError('unreachable category')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'resolve', resolve):
            result = library.discover_library({'challenge_scripts_dir': str(bad)}, studio_scripts=True)
        self.assertEqual([(item.path, item.category) for item in result], [(target, 'event')])

    def test_snapshot_classification_does_not_resolve_paths_again(self):
        from macroflow.core.script_paths import ScriptCategoryIndex
        index = ScriptCategoryIndex((('event', self.root / 'scripts'),), (('event', '活动'),))
        target = self.root / 'scripts' / 'one.json'
        with patch.object(Path, 'resolve', side_effect=AssertionError('already canonical')):
            self.assertEqual(index.category(target), 'event')
            self.assertEqual(index.imported_category(self.root / 'imports/x/scripts/活动/two.json',
                                                     self.root / 'imports'), 'event')
            self.assertEqual(index.category(self.root / 'unknown.json'), '')

    def test_no_documents_does_not_build_unused_category_roots(self):
        with patch.object(storage, 'script_category_index', side_effect=AssertionError('unused roots')):
            self.assertEqual(library.discover_library(studio_scripts=True), [])

    def test_alias_to_reserved_workflow_is_not_indexed_as_a_local_script(self):
        self.write('scripts/local.json')
        alias = self.write('scripts/disguised.json')
        target = self.write('workflows/actual.json')
        original = Path.resolve

        def resolve(path, *args, **kwargs):
            return target if path == alias else original(path, *args, **kwargs)

        with patch.object(Path, 'resolve', resolve):
            result = library.discover_library(studio_scripts=True)
        self.assertEqual([(item.kind, item.name) for item in result],
                         [('script', 'local'), ('workflow', 'actual')])

    def test_matching_directory_does_not_resolve_import_root_in_storage_adapter(self):
        path = self.write('scripts/活动/one.json')
        original = Path.resolve

        def resolve(item, *args, **kwargs):
            if item == self.root / 'imports':
                raise OSError('unavailable imports')
            return original(item, *args, **kwargs)

        with patch.object(Path, 'resolve', resolve):
            self.assertEqual(storage.script_category_from_dir(path), 'event')

    def test_failed_candidate_resolution_does_not_index_or_execute_source(self):
        self.write('scripts/one.json')
        blocked = self.write('scripts/blocked.py', 'raise AssertionError("not executed")')
        original = Path.resolve

        def resolve(path, *args, **kwargs):
            if path == blocked:
                raise RuntimeError('link loop')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'resolve', resolve):
            result = library.discover_library(studio_scripts=True)
        self.assertEqual([item.name for item in result], ['one'])
