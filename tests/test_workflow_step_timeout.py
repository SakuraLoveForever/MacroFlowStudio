import io
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from macroflow import cli
from macroflow.core.models import Workflow
from macroflow.services.playback import PlaybackService


def delay(ms, **step):
    return {"action": {"type": "delay", "ms": ms}, "repeats": 1, **step}


class WorkflowStepTimeoutTests(unittest.TestCase):
    def setUp(self):
        root = Path(".tmp/workflow-step-timeout-tests")
        root.mkdir(parents=True, exist_ok=True)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=root))).resolve()
        self.path = self.directory / "workflow.json"
        self.enterContext(patch("macroflow.core.storage.BASE_DIR", self.directory))
        self.enterContext(patch("macroflow.core.storage.ensure_dirs"))
        self.enterContext(patch("macroflow.core.storage.load_app_settings", return_value={}))
        self.enterContext(patch("macroflow.execution.adventure_desktop.desktop_key_down", return_value=False))
        self.enterContext(patch.dict(sys.modules, {"macroflow.ui.qt.cli_execution_mini": None}))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))
        self.events = []
        self.playback = PlaybackService(on_event=self.events.append)
        self.addCleanup(self.playback.shutdown)

    def start(self, workflow, **kw):
        self.assertTrue(self.playback.start_workflow(
            workflow, activate_target=False, include_global_modules=False,
            include_script_globals=False, **kw,
        ))

    def finished(self):
        self.assertTrue(self.playback.wait(7), self.events)
        return next(event for event in reversed(self.events) if event["kind"] == "finished")

    def test_timed_out_python_action_is_reaped_and_following_row_runs(self):
        slow = self.directory / "slow.py"
        following = self.directory / "following.py"
        child_pid = self.directory / "pid.txt"
        continuation = self.directory / "continuation.txt"
        unexpected = self.directory / "unexpected.txt"
        slow.write_text(
            "import os\nfrom pathlib import Path\n"
            "def main(ctx):\n"
            f"    pid = Path({str(child_pid)!r})\n"
            "    if not pid.exists():\n"
            "        pid.write_text('first repeat done')\n"
            "        return\n"
            "    pid.write_text(str(os.getpid()))\n"
            "    try:\n"
            "        ctx.wait(seconds=30)\n"
            "    except Exception:\n"
            f"        Path({str(unexpected)!r}).write_text('timeout reached the script')\n"
            "    else:\n"
            f"        Path({str(unexpected)!r}).write_text('long wait finished')\n",
            encoding="utf-8",
        )
        following.write_text(
            "from pathlib import Path\nfrom psutil import pid_exists\n"
            "def main(ctx):\n"
            f"    pid = int(Path({str(child_pid)!r}).read_text())\n"
            f"    Path({str(continuation)!r}).write_text(str(pid_exists(pid)))\n",
            encoding="utf-8",
        )
        self.path.write_text(json.dumps({"steps": [
            {"script": str(slow), "repeats": 3, "repeat_interval_ms": 0, "timeout_seconds": 4},
            {"script": str(following), "repeats": 1},
        ]}), encoding="utf-8")

        code = cli.main(["workflow", "run", str(self.path), "--headless", "--no-globals", "--timeout", "9"])
        self.assertEqual(code, 1, (self.stdout.getvalue(), self.stderr.getvalue()))
        self.assertEqual(continuation.read_text(), "False")
        self.assertFalse(unexpected.exists())
        saved = json.loads(self.path.read_text(encoding="utf-8"))["steps"]
        self.assertEqual([row["repeats"] for row in saved], [2, 0])
        self.assertEqual(saved[0]["timeout_seconds"], 4)
        logs = self.stdout.getvalue()
        self.assertIn("第 1 行", logs)
        self.assertIn("slow", logs)
        self.assertIn("4 秒", logs)
        self.assertIn("[结束]", logs)
        self.assertIn("超时", logs.split("[结束]")[-1])

    def test_repeat_interval_uses_the_same_module_step_budget(self):
        workflow = Workflow.from_dict({"steps": [
            delay(1, kind="module", repeats=2, repeat_interval_ms=2000, timeout_seconds=.35),
            delay(1),
        ]})
        checks = []

        def checkpoint():
            checks.append(self.playback.current_workflow_row)

        self.playback.player.on_execution_check = checkpoint
        self.start(workflow)
        self.assertFalse(self.finished()["ok"])
        self.assertEqual([row["repeats"] for row in workflow.steps], [1, 0])
        self.assertIn(1, checks)
        self.assertIn(2, checks)
        self.assertIs(self.playback.player.on_execution_check, checkpoint)

    def test_due_interval_action_finishes_before_the_row_is_skipped(self):
        plugin_finished = threading.Event()

        def perform():
            if not plugin_finished.is_set():
                self.playback.player._wait(650)
                plugin_finished.set()

        self.playback.set_scheduled_sweep(perform)
        workflow = Workflow.from_dict({"steps": [delay(1000, timeout_seconds=.35), delay(1)]})
        self.start(workflow)
        self.assertFalse(self.finished()["ok"])
        self.assertTrue(plugin_finished.is_set())
        self.assertEqual([row["repeats"] for row in workflow.steps], [1, 0])

    def test_pause_and_pre_step_wait_do_not_use_the_budget(self):
        paused = threading.Event()

        def pause(_event):
            self.playback.pause()
            paused.set()

        self.playback.player.on_action_start = pause
        workflow = Workflow.from_dict({"steps": [
            delay(20, before_ms=400, timeout_seconds=.3),
        ]})
        self.start(workflow)
        self.assertTrue(paused.wait(5), self.events)
        self.assertFalse(self.playback.wait(.4))
        self.playback.resume()
        self.assertTrue(self.finished()["ok"])
        self.assertEqual(workflow.steps[0]["repeats"], 0)

    def test_slow_final_action_cannot_consume_a_repeat_after_deadline(self):
        ran_slow = threading.Event()
        execute = self.playback.player._execute_action

        def block(action, *args, **kw):
            if action.get("ms") == 17:
                ran_slow.set()
                time.sleep(.5)
                return None
            return execute(action, *args, **kw)

        workflow = Workflow.from_dict({"steps": [delay(17, timeout_seconds=.35), delay(1)]})
        with patch.object(self.playback.player, "_execute_action", side_effect=block):
            self.start(workflow)
            self.assertFalse(self.finished()["ok"])
        self.assertTrue(ran_slow.is_set())
        self.assertEqual([row["repeats"] for row in workflow.steps], [1, 0])

    def test_stop_wins_over_a_due_step_timeout(self):
        entered = threading.Event()
        release = threading.Event()

        def block(_event):
            entered.set()
            release.wait(5)

        self.playback.player.on_action_start = block
        workflow = Workflow.from_dict({"steps": [delay(1000, timeout_seconds=.35), delay(1)]})
        self.start(workflow)
        try:
            self.assertTrue(entered.wait(5), self.events)
            self.assertFalse(self.playback.wait(.5))
            self.playback.stop()
        finally:
            release.set()
        self.assertTrue(self.finished()["stopped"])
        self.assertEqual([row["repeats"] for row in workflow.steps], [1, 1])
        self.assertFalse(any("超时" in event.get("text", "") for event in self.events))

    def test_invalid_timeout_rejected_on_document_load(self):
        for raw in (True, None, "3", -1, float("inf"), float("nan"), 10 ** 1000):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, r"第 1 行.*timeout_seconds"):
                    Workflow.from_dict({"steps": [delay(1, timeout_seconds=raw)]})
        for kind in ("plugin", "global_module"):
            with self.subTest(kind=kind):
                with self.assertRaisesRegex(ValueError, r"第 1 行.*timeout_seconds"):
                    Workflow.from_dict({"steps": [dict(kind=kind, timeout_seconds=1)]})
        Workflow.from_dict({"steps": [dict(kind="plugin", timeout_seconds=0)]})

    def test_runtime_rejects_invalid_timeout_before_any_row_executes(self):
        workflow = Workflow(steps=[delay(1), delay(1, timeout_seconds=-1)])
        self.start(workflow)
        result = self.finished()
        self.assertFalse(result["ok"])
        self.assertIn("timeout_seconds", result["detail"])
        self.assertFalse(any(event["kind"] == "workflow_step" for event in self.events))

    def test_editor_preserves_timeout_until_the_row_becomes_a_plugin(self):
        from macroflow.ui.qt.workflow_editor import WorkflowStepDialog

        row = {"kind": "script", "script": "fixture.py", "timeout_seconds": 15}
        editor = SimpleNamespace(
            _step=row, kind_combo=SimpleNamespace(currentData=lambda: "script"),
            script_combo=SimpleNamespace(currentData=lambda: "fixture.py"),
            plugin_combo=SimpleNamespace(currentData=lambda: "game_server"),
            repeat_start_combo=SimpleNamespace(currentData=lambda: None),
            before_spin=SimpleNamespace(value=lambda: 0),
            interval_spin=SimpleNamespace(value=lambda: 0),
            timeout_spin=SimpleNamespace(value=lambda: 15),
            enabled_check=SimpleNamespace(isChecked=lambda: True),
            unlimited_check=SimpleNamespace(isChecked=lambda: False),
            repeats_spin=SimpleNamespace(value=lambda: 1),
        )
        self.assertEqual(WorkflowStepDialog.step(editor)["timeout_seconds"], 15)
        editor.kind_combo.currentData = lambda: "plugin"
        converted = WorkflowStepDialog.step(editor)
        self.assertNotIn("timeout_seconds", converted)
        self.assertEqual(Workflow.from_dict({"steps": [converted]}).steps[0]["plugin"], "game_server")

    def test_timeout_compiles_from_python_workflow(self):
        source = self.directory / "source.py"
        source.write_text(
            "from macroflow.workflow_code import action, workflow\n"
            "def build_workflow():\n"
            "    return workflow(action('delay', ms=20, step_options={'timeout_seconds': 1.5}))\n",
            encoding="utf-8",
        )
        code = cli.main(["workflow", "compile", str(source), str(self.path)])
        self.assertEqual(code, 0, self.stderr.getvalue())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["steps"][0]["timeout_seconds"], 1.5)
