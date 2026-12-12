"""Exercise the runner against fake OS process backends, never a real game."""
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
import subprocess
import sys
import unittest
from unittest.mock import patch

import psutil
import win32process

from tests import run_headless


class HeadlessProcessBoundaryTests(unittest.TestCase):
    def run_guarded(self, action):
        native_calls = []
        output = StringIO()
        suite = unittest.TestSuite([unittest.FunctionTestCase(action)])
        with (patch.object(run_headless, 'os', SimpleNamespace(environ=dict(run_headless.os.environ))),
              patch.object(subprocess, "Popen", side_effect=lambda *a, **k: native_calls.append("popen")),
              patch.object(win32process, "CreateProcess", side_effect=lambda *a, **k: native_calls.append("create")),
              patch.object(psutil.Process, "terminate", lambda _process: native_calls.append("terminate")),
              patch.object(psutil.Process, "kill", lambda _process: native_calls.append("kill")),
              patch.object(sys, "argv", ["run_headless.py", "fake_process_boundary_case"]),
              patch.object(unittest.defaultTestLoader, "loadTestsFromNames", return_value=suite),
              redirect_stderr(output)):
            result = run_headless.main()
        return result, native_calls, output.getvalue()

    def test_taskkill_fails_before_reaching_the_os(self):
        for command in (["taskkill", "/PID", "123"], '"C:\\Windows\\System32\\taskkill.exe" /PID 123'):
            with self.subTest(command=command):
                result, native_calls, output = self.run_guarded(lambda: subprocess.Popen(command))
                self.assertEqual(result, 1)
                self.assertEqual(native_calls, [])
                self.assertIn("FAIL:", output)

    def test_game_subprocesses_fail_before_reaching_the_os(self):
        for image in ("MicroClient.exe", "AirLobbyPreloader.exe", "WDlauncher.exe"):
            with self.subTest(image=image):
                result, native_calls, output = self.run_guarded(lambda: subprocess.Popen([image]))
                self.assertEqual(result, 1)
                self.assertEqual(native_calls, [])
                self.assertIn("FAIL:", output)

    def test_popen_executable_override_cannot_start_a_game(self):
        result, native_calls, output = self.run_guarded(
            lambda: subprocess.Popen(["placeholder"], executable="MicroClient.exe"))
        self.assertEqual(result, 1)
        self.assertEqual(native_calls, [])
        self.assertIn("FAIL:", output)

    def test_win32_game_creation_fails_with_application_or_command_line(self):
        for app, command in ((r"E:\game folder\MicroClient.exe", None),
                             (None, '"E:\\game folder\\AirLobbyPreloader.exe"')):
            with self.subTest(app=app, command=command):
                result, native_calls, output = self.run_guarded(
                    lambda: win32process.CreateProcess(app, command, None, None, False, 0, None, None, None))
                self.assertEqual(result, 1)
                self.assertEqual(native_calls, [])
                self.assertIn("FAIL:", output)

    def test_psutil_game_termination_fails_before_reaching_the_os(self):
        process = SimpleNamespace(name=lambda: "MicroClient.exe")
        for method in ("terminate", "kill"):
            with self.subTest(method=method):
                result, native_calls, output = self.run_guarded(lambda: getattr(psutil.Process, method)(process))
                self.assertEqual(result, 1)
                self.assertEqual(native_calls, [])
                self.assertIn("FAIL:", output)

    def test_python_subprocess_and_cleanup_keep_their_native_backends(self):
        process = SimpleNamespace(name=lambda: "python.exe")
        def action():
            subprocess.Popen([sys.executable, "-c", "pass"])
            psutil.Process.terminate(process)
            psutil.Process.kill(process)
        result, native_calls, _output = self.run_guarded(action)
        self.assertEqual(result, 0)
        self.assertEqual(native_calls, ["popen", "terminate", "kill"])

    def test_caught_process_violation_still_fails_the_runner(self):
        def action():
            try:
                subprocess.Popen(["taskkill", "/PID", "123"])
            except AssertionError:
                pass
        result, native_calls, _output = self.run_guarded(action)
        self.assertEqual(result, 1)
        self.assertEqual(native_calls, [])

    def test_application_module_and_main_file_are_gui_subprocesses(self):
        commands = ([sys.executable, "-m", "macroflow.ui.app", "--watchdog"],
                    [sys.executable, "src/macroflow/ui/app/__main__.py", "--watchdog"],
                    [sys.executable, r"E:\Macro\src\macroflow\ui\app\__main__.py", "--watchdog"])
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(run_headless.gui_subprocess_requested(command))
                result, native_calls, output = self.run_guarded(lambda: subprocess.Popen(command))
                self.assertEqual(result, 0)
                self.assertEqual(native_calls, [])
                self.assertIn("skipped", output)


if __name__ == "__main__":
    unittest.main()
