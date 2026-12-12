import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


_ENTRY_PROBE = """
import ctypes
import faulthandler
from pathlib import Path
import runpy
import sys
import threading
from types import ModuleType

from macroflow.core import storage

storage.BASE_DIR = Path(sys.argv[1])
mode = sys.argv[2]
if sys.platform == 'win32':
    # Deliberate crashes in this child must not open a Windows error dialog.
    ctypes.WinDLL('kernel32').SetErrorMode(0x0003)

def native_fault(*args):
    ready = threading.Event()
    def waiting_thread():
        ready.set()
        threading.Event().wait()
    threading.Thread(target=waiting_thread, daemon=True).start()
    ready.wait()
    if sys.platform == 'win32':
        faulthandler._read_null()
    else:
        faulthandler._sigsegv()

def stub(module_name, **attrs):
    module = ModuleType(module_name)
    module.__dict__.update(attrs)
    sys.modules[module_name] = module

if mode == 'cli-fault':
    def add_probe(commands, positive_int):
        commands.add_parser('fault-probe').set_defaults(handler=native_fault)
    stub('macroflow.cli_diagnostics', add_action_diagnostics=add_probe)
    sys.argv = ['run.bat', 'action', 'fault-probe']
    runpy.run_module('macroflow.cli', run_name='__main__')
elif mode == 'cli-clean':
    sys.argv = ['run.bat', 'action', 'list', '--json']
    runpy.run_module('macroflow.cli', run_name='__main__')
elif mode == 'standalone-runner':
    stub('macroflow.ui.app.runner', MacroFlowRunner=object)
    stub('macroflow.ui.app.startup', run_application=native_fault)
    sys.argv = ['MacroFlowRunner.exe']
    runpy.run_module('macroflow.ui.app.runner_main', run_name='__main__')
else:
    stub('macroflow.execution.workspace_instance', prepare_workspace=native_fault,
         release_workspace=lambda: None)
    sys.argv = ['MacroFlow.exe'] + (['--runner'] if mode == 'runner' else [])
    runpy.run_module('macroflow.ui.app', run_name='__main__')
"""


class NativeCrashReportTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        self.source = root / 'src'
        scratch = root / '.tmp' / 'native-crash-report'
        scratch.mkdir(parents=True, exist_ok=True)
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scratch)))

    def run_probe(self, mode):
        env = {**os.environ, 'PYTHONPATH': os.pathsep.join(filter(None, (
            str(self.source), os.environ.get('PYTHONPATH'),
        ))), 'PYTHONIOENCODING': 'utf-8'}
        return subprocess.run(
            [sys.executable, '-c', _ENTRY_PROBE, str(self.base), mode],
            capture_output=True, encoding='utf-8', errors='replace', timeout=10,
            env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

    def test_real_native_fault_writes_all_python_threads_for_each_entry(self):
        for mode, client in (('studio', 'studio'), ('runner', 'runner'),
                             ('standalone-runner', 'runner'), ('cli-fault', 'cli')):
            with self.subTest(mode=mode):
                report_dir = self.base / 'logs' / 'crash'
                before = set(report_dir.glob('*.log'))
                result = self.run_probe(mode)
                if sys.platform == 'win32':
                    self.assertEqual(result.returncode & 0xFFFFFFFF, 0xC0000005, result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                new = set(report_dir.glob('*.log')) - before
                self.assertEqual(len(new), 1, result.stderr)
                report = new.pop()
                self.assertTrue(report.name.startswith(client + '-'), report.name)
                diagnostic = report.read_text(encoding='utf-8', errors='replace')
                error = 'Windows fatal exception: access violation' if sys.platform == 'win32' else 'Segmentation fault'
                self.assertIn(error, diagnostic)
                self.assertIn('native_fault', diagnostic)
                self.assertIn('waiting_thread', diagnostic)

    def test_success_leaves_valid_json_and_no_empty_crash_log(self):
        result = self.run_probe('cli-clean')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout))
        self.assertEqual(list((self.base / 'logs' / 'crash').glob('*.log')), [])

    def test_cli_still_runs_when_report_location_is_unavailable(self):
        (self.base / 'logs').write_text('not a directory', encoding='utf-8')
        result = self.run_probe('cli-clean')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout))
