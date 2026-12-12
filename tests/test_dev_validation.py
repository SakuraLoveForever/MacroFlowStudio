"""Checks for the local development verification entry point."""
from pathlib import Path
from tempfile import TemporaryDirectory
from io import StringIO
import json
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hypothesis import given, settings, strategies as st

from tools import dev_check


class DevValidationTests(unittest.TestCase):
    def test_related_appends_requested_modules_without_replacing_base_checks(self):
        command = dict(dev_check.commands("related", ("tests.test_dev_validation", "tests.test_player")))["tests"]
        self.assertEqual(command[2:], [*dev_check.RELATED_MODULES, "tests.test_player"])

    def test_only_related_accepts_explicit_modules(self):
        for mode in ("quick", "full"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                dev_check.commands(mode, ("tests.test_player",))

    def test_cli_passes_requested_modules_to_related_checks(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            with (patch.object(dev_check, "ROOT", Path(folder)),
                  patch.object(dev_check, "run_stage", return_value={"exit_code": 0}),
                  patch.object(dev_check, "commands", return_value=[("tests", ["python", "tests/run_headless.py"])]) as commands):
                self.assertEqual(dev_check.main(["related", "tests.test_player", "--timeout", "5"]), 0)
            commands.assert_called_once_with("related", ("tests.test_player",))

    def test_tests_timeout_reports_last_case_and_thread_stack(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            script = Path(folder) / "stuck.py"
            script.write_text("import time\nprint('test_stuck (suite.Case.test_stuck) ... ', end='')\ntime.sleep(10)\n")
            log = Path(folder) / "stage.log"
            result = dev_check.run_stage("tests", [sys.executable, str(script)], log, 1)
            output = log.read_text(encoding="utf-8")
            self.assertEqual(result["exit_code"], 124)
            self.assertIn("LAST TEST: test_stuck (suite.Case.test_stuck)", output)
            self.assertIn("Timeout (", output)
            self.assertIn('in <module>', output)
            self.assertIn("stuck.py", output)

    def test_startup_delay_counts_toward_thread_dump_deadline(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            script = Path(folder) / "delayed_stuck.py"
            script.write_text("import time\nprint('test_stuck (suite.Case.test_stuck) ... ', end='')\ntime.sleep(10)\n")
            log = Path(folder) / "stage.log"
            run = dev_check.subprocess.run

            def delayed_start(command, **kwargs):
                command = list(command)
                command[command.index("-c") + 1] = "import time; time.sleep(.25); " + command[command.index("-c") + 1]
                return run(command, **kwargs)

            with patch.object(dev_check.subprocess, "run", side_effect=delayed_start):
                result = dev_check.run_stage("tests", [sys.executable, str(script)], log, 1)
            output = log.read_text(encoding="utf-8")
            self.assertEqual(result["exit_code"], 124)
            self.assertIn("LAST TEST: test_stuck (suite.Case.test_stuck)", output)
            self.assertIn("Timeout (", output)
            self.assertIn("delayed_stuck.py", output)

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(startup_fraction=st.floats(min_value=0, max_value=2, allow_nan=False),
           timeout=st.sampled_from([1, 5, 180]))
    def test_thread_dump_deadline_includes_arbitrary_startup(self, startup_fraction, timeout):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            with (patch.object(dev_check.time, "monotonic", return_value=100),
                  patch.object(dev_check.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run):
                dev_check.run_stage("tests", [sys.executable, "runner.py", "tests.sample"],
                                    Path(folder) / "stage.log", timeout)
            command = run.call_args.args[0]
            wrapper = command[command.index("-c") + 1]
            elapsed = startup_fraction * timeout
            with (patch.object(dev_check.time, "monotonic", return_value=100 + elapsed),
                  patch("faulthandler.dump_traceback_later") as later,
                  patch("faulthandler.dump_traceback") as immediate,
                  patch("runpy.run_path") as run_path,
                  patch.object(sys, "argv", ["-c", "runner.py", "tests.sample"])):
                exec(wrapper, {})
                remaining = (100 + timeout * .9) - (100 + elapsed)
                if remaining > 0:
                    self.assertEqual(later.call_count, 1)
                    self.assertEqual(later.call_args.args[0], remaining)
                    immediate.assert_not_called()
                else:
                    immediate.assert_called_once_with()
                    later.assert_not_called()
                run_path.assert_called_once_with("runner.py", run_name="__main__")
                self.assertEqual(sys.argv, ["runner.py", "tests.sample"])
            self.assertEqual(run.call_args.kwargs["timeout"], timeout)

    def test_tests_timeout_before_runner_start_does_not_invent_a_case(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            log = Path(folder) / "stage.log"
            with patch.object(dev_check.subprocess, "run", side_effect=dev_check.subprocess.TimeoutExpired("sample", 1)):
                result = dev_check.run_stage("tests", [sys.executable, "runner.py"], log, 1)
            output = log.read_text(encoding="utf-8")
            self.assertEqual(result["exit_code"], 124)
            self.assertIn("TIMEOUT after 1 seconds", output)
            self.assertNotIn("LAST TEST:", output)
            self.assertNotIn("Timeout (", output)

    def test_tests_wrapper_preserves_arguments_and_failure_status(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            script = Path(folder) / "runner.py"
            script.write_text("import sys\nassert sys.argv[1:] == ['tests.sample.Case']\nraise SystemExit(7)\n")
            result = dev_check.run_stage("tests", [sys.executable, str(script), "tests.sample.Case"],
                                         Path(folder) / "stage.log", 5)
            self.assertEqual(result["exit_code"], 7)

    def _timeout_after_started_cases(self, names, description):
        methods = {name: lambda self: None for name in names}
        methods[names[-1]].__doc__ = description
        case_type = type("Case", (unittest.TestCase,), {"__module__": "__main__", **methods})
        output = StringIO()
        runner = unittest.TextTestRunner(stream=output, verbosity=2)
        result = runner.resultclass(runner.stream, runner.descriptions, runner.verbosity)
        for index, name in enumerate(names):
            case = case_type(name)
            result.startTest(case)
            if index < len(names) - 1:
                result.addSuccess(case)
                result.stopTest(case)

        def timeout(command, **kwargs):
            kwargs["stdout"].write(output.getvalue())
            kwargs["stdout"].flush()
            raise dev_check.subprocess.TimeoutExpired(command, kwargs["timeout"])

        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            log = Path(folder) / "stage.log"
            with patch.object(dev_check.subprocess, "run", side_effect=timeout):
                status = dev_check.run_stage("tests", [sys.executable, "runner.py"], log, 1)
            self.assertEqual(status["exit_code"], 124)
            return log.read_text(encoding="utf-8")

    def test_timeout_names_the_current_docstring_test_not_the_previous_case(self):
        output = self._timeout_after_started_cases(
            ["test_a_control", "test_b_hang"], "Hanging test description.")
        self.assertIn("Hanging test description.", output)
        self.assertIn("LAST TEST: test_b_hang (__main__.Case.test_b_hang)", output)
        self.assertNotIn("LAST TEST: test_a_control", output)

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(names=st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=12)
                         .map(lambda suffix: "test_" + suffix), min_size=2, max_size=5, unique=True),
           description=st.text(alphabet="描述 abcdefghijklmnopqrstuvwxyz()\n", min_size=1, max_size=80))
    def test_timeout_selects_last_started_case_with_generated_descriptions(self, names, description):
        output = self._timeout_after_started_cases(names, description)
        self.assertIn(f"LAST TEST: {names[-1]} (__main__.Case.{names[-1]})", output)
        for previous in names[:-1]:
            self.assertNotIn(f"LAST TEST: {previous} (", output)
        self.assertIn("TIMEOUT after 1 seconds", output)

    def test_invalid_child_output_preserves_timeout_status_and_raw_log(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            script = Path(folder) / "binary.py"
            script.write_text("import os, time\nos.write(1, b'\\xff\\xfe invalid utf8\\n')\ntime.sleep(10)\n")
            log = Path(folder) / "stage.log"
            result = dev_check.run_stage("tests", [sys.executable, str(script)], log, 1)
            self.assertEqual(result["exit_code"], 124)
            self.assertIn(b"\xff\xfe invalid utf8", log.read_bytes())
            self.assertIn(b"TIMEOUT after 1 seconds", log.read_bytes())

    def test_cli_rejects_modules_for_full_discovery(self):
        with patch.object(dev_check, "run_stage") as run:
            with self.assertRaises(SystemExit) as error:
                dev_check.main(["full", "tests.test_player"])
        self.assertEqual(error.exception.code, 2)
        run.assert_not_called()

    def test_quick_and_related_use_existing_headless_runner(self):
        for mode in ("quick", "related"):
            with self.subTest(mode=mode):
                commands = dict(dev_check.commands(mode))
                self.assertEqual(Path(commands["tests"][1]), dev_check.ROOT / "tests/run_headless.py")
                self.assertIn("tests.test_workflow_stateful", commands["tests"])
                self.assertNotIn("pytest", commands["tests"])
        self.assertIn("tests.test_workflow_run_state.WorkflowRunStateTests",
                      dict(dev_check.commands("related"))["tests"])

    def test_import_check_uses_cli_exit_status(self):
        command = dict(dev_check.commands("quick"))["imports"]
        self.assertIn("lint_imports_command()", command[2])
        self.assertNotIn("--config", command)

    def test_full_does_not_limit_unittest_discovery(self):
        self.assertEqual(len(dict(dev_check.commands("full"))["tests"]), 2)

    def test_environment_keeps_development_dependencies_local(self):
        with patch.object(dev_check, "os", SimpleNamespace(
                environ={"PYTHONPATH": "existing"}, pathsep=os.pathsep)):
            env = dev_check.environment()
        self.assertEqual(env["PYTHONPATH"].split(os.pathsep)[0], str(dev_check.ROOT / ".tmp/dev-deps"))
        self.assertTrue(env["PYTHONPATH"].endswith("existing"))
        self.assertEqual(env["MACROFLOW_DISABLE_FEISHU"], "1")
        self.assertEqual(env["HYPOTHESIS_STORAGE_DIRECTORY"], str(dev_check.ROOT / ".tmp/hypothesis"))

    def test_stage_preserves_nonzero_exit_and_writes_log(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            log = Path(folder) / "stage.log"
            with patch.object(dev_check.subprocess, "run", return_value=SimpleNamespace(returncode=7)) as run:
                result = dev_check.run_stage("sample", ["python", "sample.py"], log, 5)
            self.assertEqual(result["exit_code"], 7)
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            self.assertIn("COMMAND: python sample.py", log.read_text())

    def test_stage_timeout_is_failure(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            log = Path(folder) / "stage.log"
            with patch.object(dev_check.subprocess, "run", side_effect=dev_check.subprocess.TimeoutExpired("sample", 5)):
                result = dev_check.run_stage("sample", ["sample"], log, 5)
            self.assertEqual(result["exit_code"], 124)
            self.assertIn("TIMEOUT after 5 seconds", log.read_text())

    def test_failed_stage_stops_pipeline_and_reports_failure(self):
        with TemporaryDirectory(dir=dev_check.ROOT / ".tmp") as folder:
            with (patch.object(dev_check, "ROOT", Path(folder)),
                  patch.object(dev_check, "run_stage", return_value={"stage": "imports", "exit_code": 4}) as run):
                self.assertEqual(dev_check.main(["quick"]), 4)
            self.assertEqual(run.call_count, 1)
            report = next((Path(folder) / ".tmp/test-logs").glob("*.json"))
            self.assertEqual(json.loads(report.read_text())["results"][0]["exit_code"], 4)


if __name__ == "__main__":
    unittest.main()
