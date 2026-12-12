"""Stage metadata links archive variants to existing native library documents."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow.services.autoroute_catalog import autoroute_catalog
from macroflow.services.library import LibraryItem


class AutorouteCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = Path('.tmp/autoroute-catalog-tests')
        temporary.mkdir(parents=True, exist_ok=True)
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=temporary))).resolve()
        self.root = self.folder / '自动跑图'

    def original(self, chapter, stage, name):
        path = self.root / '原件' / chapter / stage / (name + '.lua')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'original data; not a native script')
        return path

    def native(self, name, category='mainline', *, kind='script', folder=None, suffix='.py'):
        path = (folder or self.folder / 'native') / (name + suffix)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('raise RuntimeError("metadata only")\n\ndef main(ctx):\n    raise RuntimeError("execution forbidden")\n',
                        encoding='utf8')
        return LibraryItem(kind, path, name, category)

    def test_keeps_every_variant_and_unported_stage_in_natural_order(self):
        later = self.original('工业', '工业10', '工业10')
        second = self.original('工业', '工业2', '工业2')
        variants = [self.original('工业', '工业1', name)
                    for name in ('工业1_改10', '工业1', '工业1_改2')]
        stages = autoroute_catalog([], self.root)
        self.assertEqual([stage.name for stage in stages], ['工业1', '工业2', '工业10'])
        self.assertEqual(stages[0].originals, (variants[1], variants[2], variants[0]))
        self.assertEqual(stages[1].originals, (second,))
        self.assertEqual(stages[2].originals, (later,))
        self.assertEqual([stage.native_choices for stage in stages], [(), (), ()])

    def test_links_only_installed_stage_documents_and_excludes_name_matches(self):
        self.original('工业', '工业1', '工业1')
        installed = self.root / '原生' / '工业' / '工业1'
        good = [self.native(name, folder=installed)
                for name in ('工业1', '工业1跑图', '工业1跑图（ZeusTool路线）')]
        excluded = [self.native(name) for name in ('工业1', '工业1跑图', '工业1跑图（ZeusTool路线）')]
        excluded += [self.native('工业10'), self.native('工业1', category='challenge'),
                    self.native('工业1（定点段）'), self.native('扫荡工业1'),
                    self.native('workflow', kind='workflow', folder=installed),
                    self.native('lua', suffix='.lua', folder=installed),
                    self.native('工业1', folder=self.root / '原生' / '工业' / '工业10')]
        missing = LibraryItem('script', self.folder / 'missing.py', '工业1', 'mainline')
        stage, = autoroute_catalog([*excluded, missing, *good, good[0]], self.root)
        self.assertEqual(set(stage.native_choices), set(good))
        self.assertEqual(len(stage.native_choices), 3)

    def test_challenge_and_mainline_aliases_do_not_import_ordinary_scripts(self):
        self.original('禁区', '禁区1-丛林蜘蛛', '禁区1')
        self.original('挑战', '泰坦实验室', '泰坦实验室（内有备注）')
        self.original('摸金', '摸金选挑战', '摸金1_1116优化')
        self.original('通用', '通用加成', 'jiacheng')
        blocked = [self.native('泰坦实验室', 'challenge'),
                   self.native('摸金战场', 'event'), self.native('摸金挑战（ZeusTool路线）', 'event')]
        matches = [self.native('禁区1'), self.native('泰坦实验室（ZeusTool）', 'challenge')]
        common = self.native('通用开局', 'level', folder=self.root / '原生' / '通用' / '通用加成')
        sibling = self.native('通用开局', 'level', folder=self.root / '原生' / '通用' / '其它')
        stages = {stage.name: stage for stage in autoroute_catalog([*blocked, *matches, common, sibling], self.root)}
        self.assertEqual(stages['禁区1-丛林蜘蛛'].native_choices, ())
        self.assertEqual(stages['泰坦实验室'].native_choices, ())
        self.assertEqual(stages['摸金选挑战'].native_choices, ())
        self.assertEqual(stages['通用加成'].native_choices, (common,))

    def test_stage_directory_link_does_not_import_scripts_outside_native_root(self):
        original = self.original('工业', '工业1', '工业1')
        ordinary = self.native('工业1跑图')
        installed = self.root / '原生' / '工业' / '工业1'
        installed.parent.mkdir(parents=True)
        try:
            installed.symlink_to(ordinary.path.parent, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f'Directory symlinks unavailable: {exc}')
        linked = LibraryItem('script', installed / ordinary.path.name, ordinary.name, ordinary.category)
        stage, = autoroute_catalog([ordinary, linked], self.root)
        self.assertEqual(stage.originals, (original,))
        self.assertEqual(stage.native_choices, ())

    def test_empty_action_plan_is_excluded_without_losing_its_stage_or_sibling(self):
        original = self.original('玛雅', '玛雅8', '玛雅8')
        installed = self.root / '原生' / '玛雅' / '玛雅8'
        draft = self.native('玛雅8', folder=installed)
        draft.path.write_text(
            'from macroflow.script_code import sequence\n\ndef build_script():\n'
            '    return sequence(settings={"category": "mainline"})\n', encoding='utf8',
        )
        runnable = self.native('玛雅8跑图', folder=installed)
        with patch('macroflow.services.autoroute_catalog.storage.load_script',
                   side_effect=AssertionError('Python candidates must only be parsed')):
            stage, = autoroute_catalog([draft, runnable], self.root)
            empty_stage, = autoroute_catalog([draft], self.root)
        self.assertEqual(stage.originals, (original,))
        self.assertEqual(stage.native_choices, (runnable,))
        self.assertEqual(empty_stage.native_choices, ())
        self.assertTrue(draft.path.is_file())

    def test_nonempty_action_plan_is_parsed_without_loading_references(self):
        self.original('工业', '工业1', '工业1')
        native = self.native('工业1跑图', folder=self.root / '原生' / '工业' / '工业1')
        native.path.write_text(
            'from macroflow.script_code import sequence as steps, run_script as use\n\n'
            'def build_script():\n    return steps(use("not installed"))\n', encoding='utf8',
        )
        with patch('macroflow.services.autoroute_catalog.storage.load_script',
                   side_effect=AssertionError('Python candidates must only be parsed')):
            stage, = autoroute_catalog([native], self.root)
        self.assertEqual(stage.native_choices, (native,))

    def test_json_action_presence_and_native_text_are_checked_without_execution(self):
        self.original('工业', '工业1', '工业1')
        installed = self.root / '原生' / '工业' / '工业1'
        empty = self.native('工业1', suffix='.json', folder=installed)
        empty.path.write_text('{"name": "draft", "actions": []}', encoding='utf8')
        json_script = self.native('工业1跑图', suffix='.json', folder=installed)
        json_script.path.write_text('{"actions": [{"type": "delay", "ms": 0}]}', encoding='utf8')
        text_script = self.native('工业1跑图（ZeusTool路线）', suffix='.txt', folder=installed)
        text_script.path.write_text('建房()\n', encoding='utf8')
        stage, = autoroute_catalog([empty, json_script, text_script], self.root)
        self.assertEqual(set(stage.native_choices), {json_script, text_script})

    def test_invalid_native_drafts_keep_the_archive_and_valid_sibling_available(self):
        original = self.original('工业', '工业1', '工业1')
        folder = self.root / '原生' / '工业' / '工业1'
        drafts = []
        for name, suffix, content in (
            ('syntax', '.py', 'def build_script(:'),
            ('entry', '.py', 'settings = {}'),
            ('plan', '.py', 'def build_script():\n    return []\n'),
            ('json', '.json', '{'),
            ('shape', '.json', '{"actions": "draft"}'),
            ('settings', '.json', '{"actions": [], "settings": null}'),
            ('version', '.json', '{"actions": [], "version": null}'),
        ):
            draft = self.native(name, folder=folder, suffix=suffix)
            draft.path.write_text(content, encoding='utf8')
            drafts.append(draft)
        sibling = self.native('工业1跑图', folder=folder)
        stage, = autoroute_catalog([*drafts, sibling], self.root)
        self.assertEqual(stage.originals, (original,))
        self.assertEqual(stage.native_choices, (sibling,))
        self.assertTrue(all(draft.path.is_file() for draft in drafts))

    def test_uses_default_local_data_root_and_empty_archive_is_empty(self):
        self.assertEqual(autoroute_catalog([], self.root), ())
        original = self.original('城市', '城市1', '城市1')
        with patch('macroflow.services.autoroute_catalog.storage.SCRIPTS_DIR', self.folder):
            stage, = autoroute_catalog([])
        self.assertEqual((stage.chapter, stage.name, stage.originals), ('城市', '城市1', (original,)))

    def test_indexes_native_paths_once_across_stages(self):
        for index in range(12):
            self.original('工业', f'工业{index}', f'工业{index}')
        unrelated = [self.native(f'ordinary{index}') for index in range(8)]
        installed = self.native('route', folder=self.root / '原生' / '工业' / '工业2' / 'variants')
        original = Path.is_relative_to
        checks = []

        def counted(path, root):
            checks.append((path, root))
            return original(path, root)

        with patch.object(Path, 'is_relative_to', counted):
            stages = autoroute_catalog([*unrelated, installed], self.root)
        self.assertEqual(stages[2].native_choices, (installed,))
        self.assertLessEqual(len(checks), 2 * (len(unrelated) + 1))

    def test_each_refresh_reads_file_and_library_changes(self):
        self.original('工业', '工业1', '工业1')
        installed = self.root / '原生' / '工业' / '工业1'
        first = self.native('route', folder=installed)
        self.assertEqual(autoroute_catalog([first], self.root)[0].native_choices, (first,))
        first.path.write_text('def build_script():\n    return []\n', encoding='utf8')
        self.assertEqual(autoroute_catalog([first], self.root)[0].native_choices, ())
        second = self.native('route2', folder=installed)
        self.assertEqual(autoroute_catalog([first, second], self.root)[0].native_choices, (second,))
        renamed_path = second.path.with_name('route3.py')
        second.path.rename(renamed_path)
        renamed = LibraryItem('script', renamed_path, renamed_path.stem, second.category)
        self.assertEqual(autoroute_catalog([first, renamed], self.root)[0].native_choices, (renamed,))
        outside_path = self.folder / renamed.path.name
        renamed.path.rename(outside_path)
        outside = LibraryItem('script', outside_path, renamed.name, renamed.category)
        self.assertEqual(autoroute_catalog([first, outside], self.root)[0].native_choices, ())
        outside.path.rename(second.path)
        second.path.unlink()
        self.assertEqual(autoroute_catalog([first, second], self.root)[0].native_choices, ())

    def test_cooperative_cancel_checks_archive_candidates_and_before_and_after_parse(self):
        from threading import Event
        from macroflow.core import storage
        original = self.original('chapter', 'stage', 'original')
        item = self.native('route', folder=self.root / '原生' / 'chapter' / 'stage')
        stop = Event()
        for boundary in ('entry', 'archive', 'candidate', 'before_parse', 'after_parse'):
            with self.subTest(boundary=boundary):
                stop.clear()
                real_is_file, real_read = Path.is_file, storage.read_python_entry
                reads = []
                def is_file(path):
                    value = real_is_file(path)
                    if path == (original if boundary == 'archive' else item.path) and boundary in ('archive', 'candidate'):
                        stop.set()
                    return value
                def read(path):
                    reads.append(path)
                    value = real_read(path)
                    if boundary == 'after_parse':
                        stop.set()
                    return value
                def items():
                    yield item
                    if boundary == 'before_parse':
                        stop.set()
                if boundary == 'entry':
                    stop.set()
                with patch.object(Path, 'is_file', is_file), \
                        patch('macroflow.services.autoroute_catalog.storage.read_python_entry', read):
                    with self.assertRaises(InterruptedError):
                        autoroute_catalog(items(), self.root, cancelled=stop.is_set)
                self.assertEqual(reads, [item.path.resolve()] if boundary == 'after_parse' else [])

    def test_interrupted_error_from_parser_propagates_but_invalid_document_stays_excluded(self):
        self.original('chapter', 'stage', 'original')
        native = self.native('route', folder=self.root / '原生' / 'chapter' / 'stage')
        for error in (InterruptedError('stop'), OSError('bad file'), SyntaxError('bad syntax')):
            with self.subTest(error=type(error).__name__), \
                    patch('macroflow.services.autoroute_catalog.storage.read_python_entry', side_effect=error):
                if isinstance(error, InterruptedError):
                    with self.assertRaises(InterruptedError):
                        autoroute_catalog([native], self.root)
                else:
                    self.assertEqual(autoroute_catalog([native], self.root)[0].native_choices, ())

    def test_false_cancellation_callback_preserves_every_catalog_field(self):
        self.original('chapter', 'stage2', 'original10')
        self.original('chapter', 'stage2', 'original2')
        native = self.native('route', folder=self.root / '原生' / 'chapter' / 'stage2')
        self.assertEqual(autoroute_catalog([native, native], self.root, cancelled=lambda: False),
                         autoroute_catalog([native, native], self.root))

    @unittest.skipUnless(Path('Stage') == Path('stage'), 'Requires case-insensitive path comparison')
    def test_stage_index_preserves_windows_case_insensitive_matching(self):
        self.original('Chapter', 'Stage', 'original')
        native = self.native('route', folder=self.root / '原生' / 'chapter' / 'stage')
        stage, = autoroute_catalog([native], self.root)
        self.assertEqual(stage.native_choices, (native,))


if __name__ == '__main__':
    unittest.main()
