"""Exercise the project-wide offline diagnostic entry."""

import builtins
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import resolve_name
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from macroflow import cli
from macroflow.core import ocr, storage
from macroflow.execution.ssjj_battle_replay import save_battle_replay


class ProjectDiagnosticCliTests(unittest.TestCase):
    def setUp(self):
        scratch = Path('.tmp/project-diagnostics')
        scratch.mkdir(parents=True, exist_ok=True)
        directory = TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.enterContext(patch.object(storage, 'BASE_DIR', self.root))

    def command(self, *args):
        output, trace = io.StringIO(), io.StringIO()
        original_import = builtins.__import__

        def import_offline(name, globals=None, locals=None, fromlist=(), level=0):
            module = resolve_name('.' * level + name, globals['__package__']) if level else name
            if module.startswith(('macroflow.ui', 'macroflow.input.wininput', 'macroflow.services.playback',
                                  'macroflow.execution.player', 'macroflow.execution.lobby_rewards')):
                self.fail(f'diagnose imported a live component: {module}')
            return original_import(name, globals, locals, fromlist, level)

        with (redirect_stdout(output), redirect_stderr(trace),
              patch.object(builtins, '__import__', import_offline),
              patch('socket.create_connection', side_effect=AssertionError('network access')),
              patch('multiprocessing.get_context', side_effect=AssertionError('child process'))):
            code = cli.main(['diagnose', *args])
        return code, json.loads(output.getvalue()) if output.getvalue() else None, [
            json.loads(line) for line in trace.getvalue().splitlines()
        ]

    def write_failure(self, directory_name, artifact, mtime):
        path = self.root / 'logs' / directory_name / (artifact['run_id'] + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(artifact), encoding='utf-8')
        os.utime(path, (mtime, mtime))
        return path

    def records(self):
        execution = {'format': 'execution-failure', 'run_id': 'a' * 32, 'execution_kind': 'workflow',
                     'events': [{'kind': 'workflow_step', 'row': 2}], 'failure': {'error_type': 'ValueError'}}
        daily = {'format': 'daily-reward-failure', 'run_id': 'b' * 32, 'reward': 'sign-in',
                 'steps': [], 'failure': {'step': 'sign_status'}, 'records': [], 'replayable': False}
        return execution, daily

    def test_latest_checks_both_runtime_domains_and_skips_temporary_files(self):
        execution, daily = self.records()
        execution_path = self.write_failure('execution-failures', execution, 1_700_000_000)
        daily_path = self.write_failure('daily-reward-failures', daily, 1_700_000_005)
        partial = execution_path.with_name('partial.json')
        partial.write_text('unfinished', encoding='utf-8')
        os.utime(partial, (1_700_000_100, 1_700_000_100))

        code, result, _trace = self.command('latest')
        self.assertEqual((code, result), (0, daily | {'path': str(daily_path)}))
        os.utime(execution_path, (1_700_000_010, 1_700_000_010))
        code, result, _trace = self.command('latest')
        self.assertEqual((code, result), (0, execution | {'path': str(execution_path)}))

    def test_inspect_accepts_exact_run_id_and_explicit_local_path(self):
        execution, daily = self.records()
        self.write_failure('execution-failures', execution, 1_700_000_000)
        self.write_failure('daily-reward-failures', daily, 1_700_000_005)
        external = self.root / '独立 保存.json'
        external.write_text(json.dumps(daily), encoding='utf-8')

        for source, expected in ((execution['run_id'], execution), (daily['run_id'], daily), (str(external), daily)):
            with self.subTest(source=source):
                code, result, _trace = self.command('inspect', source)
                self.assertEqual((code, result), (0, expected))

    def test_invalid_record_returns_source_attributed_failure(self):
        path = self.root / 'wrong.json'
        path.write_text('{}', encoding='utf-8')
        for args in (('inspect', str(path)), ('latest',)):
            with self.subTest(args=args):
                code, result, trace = self.command(*args)
                self.assertEqual((code, result), (1, None))
                self.assertFalse(trace[-1]['ok'])
                self.assertEqual(Path(trace[-1]['file']).name, 'cli_project_diagnostics.py')

    def test_ocr_saves_run_id_and_structured_step_output(self):
        path = self.root / 'image.png'
        Image.new('RGB', (20, 30)).save(path)
        model_output = SimpleNamespace(txts=('文本',), boxes=None, scores=None)
        with patch.object(ocr, '_get_engine', return_value=lambda _image: model_output):
            code, result, trace = self.command('ocr', str(path), '--region', '0', '0', '4', '5',
                                               '--expected', '文本', '--save-logs')

        self.assertEqual((code, result), (0, {'text': '文本', 'matched': True, 'boxes': []}))
        run_id = trace[0]['run_id']
        self.assertTrue(all(event['run_id'] == run_id and event['ok'] for event in trace))
        paths = list((self.root / 'logs').rglob(f'{run_id}.jsonl'))
        self.assertEqual(len(paths), 1)
        self.assertEqual([json.loads(line) for line in paths[0].read_text(encoding='utf-8').splitlines()], trace)

    def test_navigation_and_aim_use_existing_offline_replay(self):
        battle = self.root / 'battle.json'
        save_battle_replay(battle, {'map_id': 47, 'battle_id': 'c' * 32,
                                    'replay': [[0, [0, 0, 0], 90, False]]})
        code, result, _trace = self.command('navigation', str(battle), '--target', '20', '0', '0',
                                             '--algorithm', 'dijkstra')
        self.assertEqual(code, 0)
        self.assertEqual(result['samples'][0]['yaw_error'], -90)
        self.assertEqual(result['algorithm'], 'dijkstra')

        aim = self.root / 'aim.json'
        aim.write_text(json.dumps({'frames': [{'camera': [0, 0, 0], 'angles': [90, 0],
                                              'candidates': [{'identity': 1, 'boss': False, 'feet': [2, 0, 0]}]}]}),
                       encoding='utf-8')
        code, result, _trace = self.command('aim', str(aim))
        self.assertEqual((code, result), (0, {'target_point': 'feet',
                                             'frames': [{'identity': 1, 'angular_error': [-90, 0]}]}))

    def test_root_help_lists_diagnose(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as halted:
            cli.main(['--help'])
        self.assertEqual(halted.exception.code, 0)
        self.assertIn('diagnose', output.getvalue())
