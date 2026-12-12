"""Fault injection for the driver only; no real benchmark subprocess is launched."""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import run_baseline as runner


class RunnerInputContract(unittest.TestCase):
    def setUp(self):
        parent = runner.ROOT / '.tmp' / 'macro-page-paths'
        parent.mkdir(parents=True, exist_ok=True)
        self.temporary = TemporaryDirectory(dir=parent)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.modules = self.root / 'template_regions.json'
        self.modules.write_text('{"module": "before"}', encoding='utf-8')
        self.out = self.root / '.tmp' / 'macro-page-paths'
        self.fixture = dict(library=258, modules=242, workflow_sources=1, workflow_json=3,
                            max_per_source=1000, library_sha256='library-original',
                            modules_sha256='modules-original')
        self.rounds = []
        stack = self.enterContext(ExitStack())
        for name, value in (('ROOT', self.root), ('HERE', self.root), ('OUT', self.out),
                            ('LOGS', self.root / '.tmp' / 'test-logs')):
            stack.enter_context(patch.object(runner, name, value))
        stack.enter_context(patch.object(runner.subprocess, 'check_output', return_value='fixture-head'))

    def child(self, command, *, env, **kwargs):
        number = env['PAGE_PATH_ROUND']
        self.rounds.append(number)
        data = dict(fixture=deepcopy(self.fixture), profiles={}, results=[dict(
            name='controlled-driver-fixture', wall_ms=1, cpu_ms=0, rss_delta=0, sha256='unchanged')])
        self.change(number, data)
        (self.out / f'raw-{number}.json').write_text(json.dumps(data), encoding='utf-8')
        return SimpleNamespace(returncode=0)

    def run_driver(self, change=lambda number, data: None):
        self.change = change
        with patch.object(runner.subprocess, 'run', side_effect=self.child), redirect_stdout(io.StringIO()):
            return runner.main()

    def test_snapshot_includes_real_module_repository(self):
        self.assertIn('template_regions.json', runner.snapshot())

    def test_module_input_change_rejects_batch(self):
        def mutate(number, data):
            self.modules.write_text('{"module": "after"}', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'Input changed'):
            self.run_driver(mutate)
        self.assertEqual(self.rounds, ['1'])
        self.assertFalse((self.out / 'evidence.json').exists())

    def test_module_fingerprint_change_rejects_batch(self):
        def mutate(number, data):
            if number == '2':
                data['fixture']['modules_sha256'] = 'same-row-count-different-content'
        with self.assertRaisesRegex(RuntimeError, 'Fixture changed'):
            self.run_driver(mutate)
        self.assertEqual(self.rounds, ['1', '2'])
        self.assertFalse((self.out / 'evidence.json').exists())

    def test_other_fixture_change_in_profile_rejects_batch(self):
        def mutate(number, data):
            if number == 'profile':
                data['fixture']['library_sha256'] = 'changed-profile-fixture'
        with self.assertRaisesRegex(RuntimeError, 'Fixture changed'):
            self.run_driver(mutate)
        self.assertEqual(self.rounds, ['1', '2', '3', '4', '5', 'profile'])
        self.assertFalse((self.out / 'evidence.json').exists())

    def test_unchanged_fixture_accepts_all_rounds(self):
        self.assertEqual(self.run_driver(), 0)
        data = json.loads((self.out / 'evidence.json').read_text(encoding='utf-8'))
        self.assertEqual(len(data['rounds']), 5)
        self.assertEqual(data['profile']['fixture'], self.fixture)
        self.assertEqual(data['aggregate']['controlled-driver-fixture']['samples'], 5)
