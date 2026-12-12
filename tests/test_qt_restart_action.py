import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.ui.qt.context import AppContext


def make_context():
    """只装配重启回调用到的那几个字段，不构造整个 Qt 上下文。"""
    ctx = AppContext.__new__(AppContext)
    ctx._adventure_start_lock = threading.Lock()
    ctx._pending_workflow_restart = 0
    ctx._workflow_restart_generation = 0
    ctx._user_stopped = False
    ctx._plugin_round = False
    ctx.interval_plugins = Mock()
    ctx._workflow_run_options = {"start_index": 0, "test_mode": False}
    ctx.playback = SimpleNamespace(
        player=SimpleNamespace(stop_event=threading.Event()),
        running=False,
        stop_generation=0,
        workflow_run=3,
        _label="",
    )
    ctx.playbackEvent = Mock()
    ctx.workflow_session = SimpleNamespace(workflow=Workflow(name='重跑工作流'))
    ctx.logs = []
    ctx._append_log = ctx.logs.append
    ctx.start_workflow = Mock(return_value=True)
    return ctx


class RestartFromActionTests(unittest.TestCase):
    def test_request_stops_the_current_round_and_remembers_the_target_row(self):
        ctx = make_context()
        self.assertTrue(ctx._restart_workflow_from_action({"restart_workflow_target_row": 3}))
        self.assertEqual(ctx._pending_workflow_restart, 1)
        self.assertTrue(ctx.playback.player.stop_event.is_set())
        # 真正重跑要等这一轮收尾，回调里不能直接起新任务。
        ctx.start_workflow.assert_not_called()

    def test_bad_target_row_falls_back_to_the_first_row(self):
        ctx = make_context()
        ctx._restart_workflow_from_action({"restart_workflow_target_row": "abc"})
        self.assertEqual(ctx._pending_workflow_restart, 1)

    def test_action_outside_a_workflow_is_reported_and_ignored(self):
        ctx = make_context()
        ctx.workflow_session = None
        self.assertFalse(ctx._restart_workflow_from_action({"restart_workflow_target_row": 2}))
        self.assertEqual(ctx._pending_workflow_restart, 0)
        self.assertFalse(ctx.playback.player.stop_event.is_set())

    def test_finishing_the_round_reruns_from_the_target_row(self):
        ctx = make_context()
        ctx._restart_workflow_from_action({"restart_workflow_target_row": 3,
                                           "trigger_reason": "目标进程退出"})
        ctx._resume_workflow_restart()
        ctx.start_workflow.assert_called_once()
        self.assertEqual(ctx.start_workflow.call_args.kwargs["start_index"], 0)
        self.assertEqual(ctx.start_workflow.call_args.kwargs["restart_reason"], "目标进程退出")
        self.assertEqual(ctx._pending_workflow_restart, 0)

    def test_rejected_restart_finishes_the_pending_recovery_state(self):
        ctx = make_context()
        ctx.start_workflow.return_value = False
        ctx._restart_workflow_from_action({})
        ctx._resume_workflow_restart()
        event = ctx.playbackEvent.emit.call_args.args[0]
        self.assertEqual(event["kind"], "workflow_recovery")
        self.assertEqual(event["phase"], "failed")
        self.assertEqual(event["workflow_id"], id(ctx.workflow_session.workflow))
        self.assertEqual(event["workflow_run"], 3)

    def test_restart_handoff_waits_for_the_worker_and_retains_the_stop_generation(self):
        ctx = make_context()
        ctx._workflow_restart_generation = 7
        ctx._restart_workflow_from_action({})
        ctx.playback.running = True
        with patch('macroflow.ui.qt.context.QTimer.singleShot') as single_shot:
            ctx._resume_workflow_restart()
        single_shot.assert_not_called()
        ctx.start_workflow.assert_not_called()

        ctx.playback.running = False
        ctx._resume_workflow_restart()
        self.assertEqual(ctx.start_workflow.call_args.kwargs['restart_generation'], 7)

    def test_restart_handoff_keeps_the_request_until_the_adventure_owner_releases(self):
        ctx = make_context()
        owner = SimpleNamespace(thread=Mock(), cleanup_pending=False, retry_cleanup=Mock())
        owner.thread.is_alive.return_value = True
        ctx.playback._adventure_plugin = owner
        ctx._restart_workflow_from_action({})

        ctx._resume_workflow_restart()
        self.assertEqual(ctx._pending_workflow_restart, 1)
        ctx.start_workflow.assert_not_called()
        owner.retry_cleanup.assert_not_called()

        owner.thread.is_alive.return_value = False
        owner.cleanup_pending = True
        ctx._resume_workflow_restart()
        self.assertEqual(ctx._pending_workflow_restart, 1)
        ctx.start_workflow.assert_not_called()
        owner.retry_cleanup.assert_called_once_with()

        owner.cleanup_pending = False
        ctx._resume_workflow_restart()
        self.assertEqual(ctx._pending_workflow_restart, 0)
        ctx.start_workflow.assert_called_once()

    def test_a_swapped_document_drops_the_pending_restart(self):
        # 打开别的工作流会清掉执行选项；待重跑标记若留着，下次收尾就会把
        # 新打开的那份从半截拉起来。
        ctx = make_context()
        ctx._restart_workflow_from_action({"restart_workflow_target_row": 3})
        ctx._workflow_run_options = {}
        ctx._resume_workflow_restart()
        ctx.start_workflow.assert_not_called()
        self.assertEqual(ctx._pending_workflow_restart, 0)

    def test_no_restart_happens_without_a_request(self):
        ctx = make_context()
        ctx._resume_workflow_restart()
        ctx.start_workflow.assert_not_called()

    def test_user_stop_drops_the_pending_restart(self):
        ctx = make_context()
        ctx._restart_workflow_from_action({"restart_workflow_target_row": 2})
        ctx.recovery = Mock()
        ctx.interval_plugins = Mock()
        ctx.playback.stop = Mock()
        AppContext.stop(ctx)
        self.assertEqual(ctx._pending_workflow_restart, 0)

    def test_stop_during_restored_wait_has_no_run_serial(self):
        ctx = make_context()
        ctx.recovery = Mock(phase="waiting_screen", workflow_run=None)
        ctx.playback.stop = Mock()
        AppContext.stop(ctx)
        self.assertEqual(ctx.playbackEvent.emit.call_args_list[0].args[0], {
            "kind": "workflow_stopping", "workflow_id": id(ctx.workflow_session.workflow),
            "workflow_run": None,
        })

    def test_finishing_a_round_unhooks_the_restart_callback(self):
        ctx = make_context()
        ctx.playback.set_script_scope = Mock()
        ctx.playback.set_script_guards = Mock()
        ctx.playback.set_guard_poll = Mock()
        ctx.playback.set_restart_handler = Mock()
        ctx.guard_service = Mock()
        ctx.recovery = Mock()
        ctx._sound = Mock()
        ctx.statusChanged = Mock()
        ctx.playbackEvent = Mock()
        AppContext._on_playback_event(ctx, {"kind": "finished", "ok": True, "detail": "完成"})
        ctx.playback.set_restart_handler.assert_called_once_with(None)

    def test_user_stop_cancels_pending_process_relaunch_without_scheduling_replay(self):
        ctx = make_context()
        ctx.playback.workflow_id = id(ctx.workflow_session.workflow)
        ctx.playback.stop = Mock()
        ctx.recovery = Mock(phase='relaunching')
        ctx.recovery.cancel.side_effect = lambda **_: setattr(ctx.recovery, 'phase', 'idle')

        AppContext.stop(ctx)
        ctx.recovery.cancel.assert_called_once_with()
        ctx.playback.stop.assert_called_once_with()
        self.assertEqual(ctx.playbackEvent.emit.call_args_list[0].args[0], {
            'kind': 'workflow_stopping', 'workflow_id': id(ctx.workflow_session.workflow), 'workflow_run': 3,
        })
        ctx._resume_workflow_restart()
        ctx.start_workflow.assert_not_called()

    def test_the_final_status_waits_for_the_playback_thread_to_exit(self):
        # 收尾动作会把标题栏再写一次；线程还活着时不能先落「就绪」，
        # 否则最终状态被后来的写完。
        ctx = make_context()
        ctx.playback.running = True
        ctx.recording = Mock(running=False)
        ctx.statusChanged = Mock()
        ctx._last_status = "正在执行"
        AppContext._settle_status_after_run(ctx, {"ok": True, "label": ""})
        ctx.statusChanged.emit.assert_not_called()

    def test_the_final_status_lands_once_the_thread_is_gone(self):
        ctx = make_context()
        ctx.playback._label = "脚本 甲"
        ctx.playback.running = False
        ctx.recording = Mock(running=False)
        ctx.statusChanged = Mock()
        ctx._last_status = "正在执行"
        AppContext._settle_status_after_run(ctx, {"ok": False, "detail": "执行已停止", "label": "脚本 甲"})
        ctx.statusChanged.emit.assert_called_once_with("执行已停止")


class TargetWindowWiringTests(unittest.TestCase):
    def test_main_playback_can_reask_for_the_bound_window(self):
        # rebind_window 动作和焦点回退都读这个回调；只有快捷键播放器设过时，
        # 脚本里的重绑永远报「未找到已保存的目标窗口」。
        import inspect
        from macroflow.ui.qt import context as context_module
        source = inspect.getsource(context_module.AppContext.__init__)
        self.assertIn("self.playback.set_target_window(", source)


class ShutdownFocusTests(unittest.TestCase):
    def test_shutdown_releases_the_focus_lock(self):
        # 关窗即退出：本轮在跑时 BlockInput 还锁着，不释放就留成一把死锁。
        ctx = AppContext.__new__(AppContext)
        ctx.log_store = Mock()
        ctx._persist_drafts = Mock()
        ctx._draft_timer = None
        ctx.close_warehouse = Mock()
        ctx.close_adventure = Mock()
        ctx.close_lobby_rewards = Mock()
        ctx.recovery = Mock()
        ctx._recovery_timer = Mock()
        ctx.interval_plugins = Mock()
        ctx.disconnect_monitor = Mock()
        ctx.stop_hotkeys = Mock()
        ctx._stop_hotkey_script = Mock()
        ctx._recording_timer = Mock()
        ctx.recording = Mock()
        ctx.hotkey_playback = Mock()
        ctx.playback = Mock()
        ctx.focus_guard = Mock()
        AppContext.shutdown(ctx)
        ctx.focus_guard.release.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
