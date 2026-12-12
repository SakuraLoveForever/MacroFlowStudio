"""Workflow status and control wiring without creating or showing Qt widgets."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hypothesis import given, settings, strategies as st

from PySide6.QtCore import Qt

from macroflow.core.models import Workflow
from macroflow.services.playback import PlaybackService
from macroflow.services.session import WorkflowSession
from macroflow.services.workflow import _run_adventure_rooms, run_workflow
from macroflow.ui.qt.pages.workflows import WorkflowsPage
from macroflow.ui.qt.workflow_run_state import WorkflowRunState


class WorkflowRunStateTests(unittest.TestCase):
    def setUp(self):
        self.state = WorkflowRunState()

    def apply(self, kind, run=1, **event):
        return self.state.apply({"kind": kind, "workflow_id": 5, "workflow_run": run, **event}, 5)

    def test_pending_recovery_keeps_old_step_until_replacement_starts(self):
        self.apply("started")
        self.apply("workflow_step", source_index=3, row=2, total=4, name="冒险自动进房")
        self.apply("workflow_recovery", detail="等待旧线程退出", handoff=True)
        self.assertFalse(self.apply("workflow_recovery", detail="旧步骤正在关闭战斗窗口"))
        self.assertFalse(self.apply("finished", ok=False, detail="执行已停止"))
        self.assertEqual((self.state.phase, self.state.source_index), ("recovering", 3))
        self.assertEqual(self.state.position, "第 2 步 / 共 4 步 · 冒险自动进房")
        self.assertTrue(self.apply("started", run=2))
        self.assertFalse(self.apply("workflow_recovery", detail="旧事件", handoff=True))
        self.assertFalse(self.apply("finished", ok=False))
        self.assertEqual((self.state.phase, self.state.position), ("running", ""))

    def test_unrelated_or_stale_playback_cannot_replace_status(self):
        self.apply("started", run=2)
        self.apply("progress", run=2, text="当前步骤的信息")
        for event in ({"kind": "finished", "ok": False, "detail": "脚本失败"},
                      {"kind": "started", "workflow_id": 9, "workflow_run": 3},
                      {"kind": "workflow_recovery", "workflow_id": 5, "handoff": True}):
            self.assertFalse(self.state.apply(event, 5))
        self.assertFalse(self.apply("started", run=1))
        self.assertEqual(self.state.detail, "当前步骤的信息")

    def test_successful_finish_wins_over_late_or_pending_recovery(self):
        for recovering_first in (False, True):
            with self.subTest(recovering_first=recovering_first):
                self.state = WorkflowRunState()
                self.apply("started")
                if recovering_first:
                    self.apply("workflow_recovery", detail="等待旧线程", handoff=True)
                self.assertTrue(self.apply("finished", ok=True))
                self.assertFalse(self.apply("workflow_recovery", detail="旧事件", handoff=True))
                self.assertEqual(self.state.phase, "completed")

    def test_restored_waiting_workflow_can_be_cancelled_without_a_worker(self):
        self.apply("workflow_recovery", run=None, detail="等待屏幕恢复", handoff=True)
        self.assertTrue(self.apply("workflow_stopping", run=None))
        self.assertFalse(self.state.settle(worker_running=True))
        self.assertTrue(self.state.settle(worker_running=False))
        self.assertEqual(self.state.phase, "stopped")
        self.assertFalse(self.state.active)

    def test_in_step_recovery_preserves_pause_and_does_not_hide_failure(self):
        self.apply("started")
        self.apply("paused", paused=True)
        self.apply("workflow_recovery", detail="正在关闭本局战斗窗口")
        self.assertEqual(self.state.phase, "recovering")
        self.assertTrue(self.state.paused)
        self.apply("workflow_recovery", phase="running", detail="大厅已恢复")
        self.assertEqual(self.state.phase, "paused")
        self.apply("paused", paused=False)
        self.apply("workflow_recovery", detail="等待战斗端退出")
        self.apply("finished", ok=False, detail="登录已失效")
        self.assertEqual((self.state.phase, self.state.detail), ("failed", "登录已失效"))

    def test_following_step_clears_in_step_recovery_after_a_guard_jump(self):
        self.apply("started")
        self.apply("workflow_recovery", detail="等待退出", hint="继续本步骤")
        self.apply("workflow_step", source_index=4, row=3, total=4, name="收尾检查")
        self.assertEqual((self.state.phase, self.state.hint), ("running", ""))
        self.assertTrue(self.apply("progress", text="收尾检查"))
        self.assertEqual(self.state.detail, "收尾检查")


class WorkflowRunPageWiringTests(unittest.TestCase):
    def test_script_steps_can_select_python_entries_from_the_library(self):
        items = [SimpleNamespace(kind='script', path='scripts/task.py'),
                 SimpleNamespace(kind='workflow', path='workflows/daily.json'),
                 SimpleNamespace(kind='script', path='scripts/prepare.json')]
        page = SimpleNamespace(context=SimpleNamespace(library=items))
        self.assertEqual(WorkflowsPage._script_paths(page), ['scripts/task.py', 'scripts/prepare.json'])

    def test_status_uses_selectable_plain_text_and_wraps(self):
        with patch("macroflow.ui.qt.pages.workflows.QLabel") as label_type:
            label = WorkflowsPage._run_label("Hint", Mock())
        self.assertIs(label, label_type.return_value)
        label.setWordWrap.assert_called_once_with(True)
        label.setTextFormat.assert_called_once_with(Qt.PlainText)
        label.setTextInteractionFlags.assert_called_once_with(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(phase=st.sampled_from(('idle', 'running', 'paused', 'recovering', 'stopping',
                                'stopped', 'completed', 'failed')),
           cleanup=st.booleans(), running=st.booleans(), recording=st.booleans(),
           building=st.booleans())
    def test_edit_gate_blocks_each_busy_state_and_an_active_save(self, phase, cleanup, running,
                                                               recording, building):
        page = SimpleNamespace(context=SimpleNamespace(script_save_running=False,
            playback=SimpleNamespace(running=running), recording=SimpleNamespace(running=recording),
            python_workflow_building=building), _run_state=WorkflowRunState(phase=phase),
            _cleanup_blocked=cleanup, session=WorkflowSession.new())
        state = page._run_state
        self.assertEqual(WorkflowsPage._can_edit(page),
                         not (phase in {'running', 'paused', 'recovering', 'stopping'}
                              or cleanup or running or recording or building))
        page.context.script_save_running = True
        self.assertFalse(WorkflowsPage._can_edit(page))
        self.assertIs(page._run_state, state)
        self.assertEqual(state.phase, phase)

    def test_finished_worker_does_not_allow_restart_while_adventure_cleanup_is_pending(self):
        adventure = SimpleNamespace(thread=None, cleanup_pending=True, retry_cleanup=Mock())
        playback = SimpleNamespace(running=False, _adventure_plugin=adventure)
        page = SimpleNamespace(
            _run_state=WorkflowRunState(phase="stopping"), _cleanup_retry_at=0.0,
            context=SimpleNamespace(playback=playback, recording=SimpleNamespace(running=False),
                                    python_workflow_building=False, script_save_running=False),
            _run_timer=Mock(),
            session=WorkflowSession.new(), steps_proxy=Mock(rowCount=lambda: 4), _selected_row=lambda: 2,
            run_button=Mock(), run_from_button=Mock(), pause_button=Mock(), stop_button=Mock(),
            steps_toolbar=Mock(count=lambda: 0), globals_toolbar=Mock(count=lambda: 0),
            view=Mock(), _render_run_state=Mock(), _sync_global_selection=Mock(), embedded=False,
            can_run=True, can_pause=False, can_stop=True, run_paused=False,
            file_menu=Mock(), settings_button=Mock(), model=Mock(), runAvailabilityChanged=Mock(),
        )
        page._can_edit = lambda: WorkflowsPage._can_edit(page)
        page._sync_standalone_buttons = lambda can_start: WorkflowsPage._sync_standalone_buttons(page, can_start)
        WorkflowsPage._sync_run_controls(page)
        self.assertEqual(page._run_state.phase, "stopping")
        page.run_button.setEnabled.assert_called_once_with(False)
        adventure.retry_cleanup.assert_called_once()
        adventure.cleanup_pending = False
        WorkflowsPage._sync_run_controls(page)
        self.assertEqual(page._run_state.phase, "stopped")
        page.run_button.setEnabled.assert_called_with(True)
        page.run_from_button.setEnabled.assert_called_with(True)


class WorkflowPlaybackEventTests(unittest.TestCase):
    def test_workflow_events_are_scoped_and_interleaved_step_reports_source_index(self):
        events = []
        playback = PlaybackService(events.append)
        workflow = Workflow(steps=[
            {"kind": "plugin", "plugin": "lobby_chat_collapse", "repeats": 1},
            {"kind": "global_module", "enabled": False},
            {"kind": "plugin", "plugin": "lobby_chat_collapse", "repeats": 1},
        ])
        with patch("macroflow.services.workflow._run_plugin_step"):
            self.assertTrue(playback.start_workflow(workflow, include_global_modules=False))
            self.assertTrue(playback.wait(3))
        steps = [event for event in events if event["kind"] == "workflow_step"]
        self.assertEqual([(event["row"], event["source_index"]) for event in steps], [(1, 0), (2, 2)])
        self.assertEqual({event["workflow_id"] for event in events}, {id(workflow)})
        self.assertEqual({event["workflow_run"] for event in events}, {playback.workflow_run})
        self.assertIsNone(playback.workflow_id)
        events.clear()
        self.assertTrue(playback.start_background_job(lambda: None, label="工作流 · 同名任务"))
        self.assertTrue(playback.wait(3))
        self.assertTrue(events)
        self.assertTrue(all("workflow_id" not in event for event in events))

    def test_battle_return_status_uses_typed_snapshot_and_clears_after_recovery(self):
        events = []
        playback = PlaybackService(events.append)
        plugin = Mock(thread=None)

        def snapshots():
            yield {"running": True, "recovering_battle_return": True, "status": "正在关闭战斗窗口"}
            yield {"running": True, "recovering_battle_return": False, "status": "已返回大厅"}
            playback.player.stop_event.set()
            yield {"running": True}

        plugin.snapshot.side_effect = snapshots()
        with (patch("macroflow.execution.adventure_plugin.AdventureRoomPlugin", return_value=plugin),
              patch("macroflow.execution.adventure_plugin.current_adventure_config", return_value={
                  "chapters": [1], "stall_seconds": 20, "server_id": 1}),
              patch.object(playback.player.stop_event, "wait", return_value=False)):
            _run_adventure_rooms(playback, {}, Mock())
        recovery = [event for event in events if event["kind"] == "workflow_recovery"]
        self.assertEqual([(event.get("phase", "recovering"), event["detail"]) for event in recovery],
                         [("recovering", "正在关闭战斗窗口"), ("running", "已返回大厅")])
