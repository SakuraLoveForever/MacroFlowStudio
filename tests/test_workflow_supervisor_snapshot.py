"""Background regressions for transient workflow snapshot write failures."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import recovery


class WorkflowSupervisorSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "run.json"
        self.worker = Mock()
        self.stop = Mock()
        self.supervisor = recovery.WorkflowSupervisor(
            self.path, ["python"], worker=lambda: self.worker, detector=lambda: None,
            capture=lambda: None, paused=lambda: False, snapshot=lambda: {"steps": []},
            stop=self.stop, ready=Mock(),
        )
        with patch.object(recovery.time, "monotonic", return_value=100):
            self.supervisor.heartbeat()
            self.supervisor.ui_heartbeat()
            self.supervisor.checkpoint()

    def test_reader_lock_does_not_stop_snapshot_updates(self) -> None:
        write_snapshot = recovery.write_json
        write_attempts = 0

        def replace_snapshot(path, state):
            nonlocal write_attempts
            write_attempts += 1
            if write_attempts == 1:
                raise PermissionError("snapshot held open by reader")
            write_snapshot(path, state)

        with (patch.object(recovery, "write_json", side_effect=replace_snapshot),
              patch.object(recovery.time, "monotonic", return_value=102),
              patch.object(self.supervisor.cancelled, "wait", side_effect=[False, False, True])):
            self.supervisor.heartbeat()
            self.supervisor.ui_heartbeat()
            self.supervisor._run()

        self.assertEqual(write_attempts, 2)
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(state["updated_at"], 102)
        self.assertEqual(recovery.watchdog_action(state, 161, None), "wait")
        self.stop.assert_not_called()

    def test_diagnostics_failure_does_not_prevent_stopping_unhealthy_worker(self) -> None:
        with (patch.object(recovery, "write_json", side_effect=PermissionError("snapshot busy")),
              patch.object(Path, "write_text", side_effect=OSError("diagnostic log busy"))):
            self.supervisor.request("截图持续失败")

        self.stop.assert_called_once_with("截图持续失败")
        self.assertEqual(self.supervisor.phase, "recovering")
