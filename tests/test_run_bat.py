"""Exercise the real BAT parser against a harmless module in an isolated folder."""
import os
import json
import time
from pathlib import Path
import subprocess
import tempfile
import unittest


@unittest.skipUnless(os.name == 'nt', 'Windows batch launcher')
class RunBatTests(unittest.TestCase):
    def test_mojin_run_dispatches_to_current_script_and_returns_its_status(self):
        launcher = (Path(__file__).resolve().parents[1] / 'run.bat').read_bytes()
        with tempfile.TemporaryDirectory(prefix='macro launcher ') as folder:
            root = Path(folder)
            package = root / 'src' / 'macroflow'
            package.mkdir(parents=True)
            (package / '__init__.py').write_text('', encoding='ascii')
            (package / 'cli.py').write_text(
                'import json, sys\nfrom pathlib import Path\n'
                'print(json.dumps([str(Path.cwd()), *sys.argv[1:]]))\n'
                'sys.exit(17)\n',
                encoding='ascii',
            )
            (root / 'run.bat').write_bytes(launcher)
            cases = (
                ('mojin run', ['script', 'run', r'scripts\python\摸金战场.py',
                               '--no-window-binding', '--save-logs']),
                ('mojin position', ['mojin', 'position']),
                ('mojin run --trace', None),
                ('mojin run "extra & option"', None),
                ('mojin run ""', None),
            )
            for command, args in cases:
                with self.subTest(command=command):
                    harness = root / 'test.bat'
                    harness.write_bytes(f'@echo off\r\ncall "%~dp0run.bat" {command}\r\n'.encode('ascii'))
                    result = subprocess.run(['cmd', '/d', '/c', str(harness)], cwd=root.parent,
                                            stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
                                            creationflags=subprocess.CREATE_NO_WINDOW)
                    if args is None:
                        self.assertEqual(result.returncode, 2, result)
                        self.assertIn(b'Usage: run.bat mojin run', result.stderr)
                        self.assertEqual(result.stdout, b'')
                    else:
                        self.assertEqual(result.returncode, 17, result)
                        self.assertEqual(result.stderr, b'')
                        self.assertEqual(json.loads(result.stdout), [str(root), *args])

    def test_launcher_runs_cleanly_under_windows_codepages(self):
        launcher = (Path(__file__).resolve().parents[1] / 'run.bat').read_bytes()
        with tempfile.TemporaryDirectory(prefix='macro launcher ') as folder:
            root = Path(folder)
            package = root / 'src' / 'macroflow' / 'ui' / 'app'
            package.mkdir(parents=True)
            for directory in (package, package.parent, package.parent.parent):
                (directory / '__init__.py').write_text('', encoding='utf-8')
            (package / '__main__.py').write_text(
                'import ctypes,json,sys,time\n'
                'from pathlib import Path\n'
                'time.sleep(0.1)\n'
                'Path("started.json").write_text(json.dumps({"exe":sys.executable,"console":ctypes.windll.kernel32.GetConsoleWindow()}))\n',
                encoding='utf-8')
            (root / 'run.bat').write_bytes(launcher)
            for codepage in (936, 65001):
                with self.subTest(codepage=codepage):
                    marker = root / 'started.json'
                    marker.unlink(missing_ok=True)
                    harness = root / 'test.bat'
                    harness.write_bytes(f'@echo off\r\nchcp {codepage} >nul\r\ncall "%~dp0run.bat"\r\n'.encode('ascii'))
                    result = subprocess.run(['cmd', '/d', '/c', str(harness)], cwd=Path(folder).parent,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, timeout=20,
                                            creationflags=subprocess.CREATE_NO_WINDOW)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stderr, b'')
                    self.assertEqual(result.stdout, b'')
                    deadline = time.monotonic() + 5
                    while not marker.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(marker.exists(), 'Windowless Python did not start the stub')
                    started = json.loads(marker.read_text())
                    self.assertEqual(Path(started['exe']).name.lower(), 'pythonw.exe')
                    self.assertEqual(started['console'], 0)
