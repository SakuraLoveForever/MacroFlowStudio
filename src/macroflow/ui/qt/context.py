"""Application state and Qt signal bridge for the Rem shell.

It loads the settings/module repository, tracks document sessions and source
editor windows, and forwards worker-thread service events through Qt signals.
"""
from __future__ import annotations

from macroflow.execution.background_policy import (
    apply_policy as apply_background_policy, no_focus_enabled, player_no_focus, player_private_desktop,
    private_desktop_enabled,
)
from macroflow.execution.private_execution import is_private_execution

import os
import subprocess
import sys
import threading
import traceback
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from macroflow.core import execution_resolution, storage
from macroflow.core.modules import recognition_module_for_key
from macroflow.core.special_actions import special_action_log, workflow_restart_reason
from macroflow.core.alerts import play_alert, prewarm_alert
from macroflow.core.display_power import allow_display_sleep, keep_display_awake
from macroflow.core.models import (
    MacroScript, Workflow, ensure_action_ids, ensure_workflow_step_ids,
)
from macroflow.input.input_guard import FocusInputGuard
from macroflow.input.game_window_focus import GAME_FOCUS_KEY, GameWindowFocusGuard
from macroflow.input.wininput import (
    force_english_input, get_foreground_window_info, get_monitor_rect_for_window,
    get_primary_screen_rect, is_current_process_window, is_window,
    is_window_process_foreground,
)
from macroflow.execution.disconnect_monitor import CONSECUTIVE_FAILURES, DisconnectMonitor
from macroflow.execution.recovery import RECOVERY_MANUAL_ONLY_KEY, recovery_replay_checkpoint
from macroflow.execution.lobby_rewards import LobbyRewards
from macroflow.execution.ssjj_coordinate_recording import CoordinateRecorder, CoordinateRecordingError
from macroflow.services import document_drafts
from macroflow.services.workflow_document_save import save_workflow_document
from macroflow.services.script_document_save import (
    save_script_document, finish_script_move, remap_document_references, script_document_target, script_save_steps,
)
from macroflow.services.activation import (
    activation_settings,
    prepare_activation,
    resolve_activation_hwnd,
)
from macroflow.services.guards import GuardService
from macroflow.services.feishu_notifications import notify_workflow_failure
from macroflow.services.interval_plugins import (
    IntervalPluginService, module_condition_matches,
)
from macroflow.services.library import LibraryItem, SCRIPT_TYPE_LABELS, discover_library
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.services.autoroute_catalog import autoroute_catalog
from macroflow.core.log_cleanup import LogCleanupService
from macroflow.services.log_store import SessionLogStore
from macroflow.core.log_preferences import LOG_LINE_LIMITS, LOG_CLEANUP_DAYS
from macroflow.services.playback import PlaybackService
from macroflow.services.recording import RecordingService
from macroflow.services.recovery import RECOVERY_OPTIONS_KEY, RecoveryService, recovery_guard_options
from macroflow.services.session import (
    ScriptSession,
    WorkflowSession,
    script_session_category,
)
from macroflow.services.workflow import adventure_cleanup_blocker
from macroflow.core.python_workflow_build import PythonWorkflowBuild
from macroflow.workflow_code import DEFAULT_WORKFLOW_BUILD_TIMEOUT, load_python_workflow
from macroflow.ui.qt.hotkeys import (
    HotkeyService, binding_map, normalize_bindings, VK_F10, VK_F7, VK_F12, VK_F8, VK_F9,
)

RECORDING_MODES = ("auto", "absolute", "relative")

# F7 dispatch result: let a user binding handle the key, swallow key auto-repeat,
# or toggle the hidden adventure game desktop now.
GAME_DESKTOP_FALLTHROUGH = 0
GAME_DESKTOP_CONSUME = 1
GAME_DESKTOP_TOGGLE = 2
GAME_DESKTOP_DEBOUNCE_SECONDS = 0.6


def game_desktop_key_action(desktop, last_toggle_at: float, now: float) -> int:
    """Decide what F7 means while an adventure session owns a hidden desktop."""
    if desktop is None:
        return GAME_DESKTOP_FALLTHROUGH
    if now - last_toggle_at < GAME_DESKTOP_DEBOUNCE_SECONDS:
        return GAME_DESKTOP_CONSUME
    return GAME_DESKTOP_TOGGLE


_RECOVERY_PENDING_PHASES = {"recovering", "waiting_screen", "ready", "relaunching"}


class AppContext(QObject):
    playbackEvent = Signal(dict)
    recordingEvent = Signal(dict)
    coordinateRecordingChanged = Signal()
    logAppended = Signal(str)
    traceAppended = Signal(str)
    globalAppended = Signal(str, str)
    logPreferencesChanged = Signal()
    logCleanupFinished = Signal(float, str)
    statusChanged = Signal(str)
    noticeRequested = Signal(str, str, int)
    dockNoticeRequested = Signal(str, str, int)
    overlayRequested = Signal(int, int, int, int, str, str)
    libraryChanged = Signal()
    libraryRefreshChanged = Signal()
    scriptSaveFinished = Signal(bool, str, str)
    _referenceCommitStep = Signal()
    _fitWindowsToScreenRequested = Signal()
    _referencePrepared = Signal(object, object, object)
    _libraryRefreshed = Signal(object, object, str)
    _libraryRefreshStartFailed = Signal(str)
    modulesChanged = Signal()
    scriptChanged = Signal()
    workflowChanged = Signal()
    pythonWorkflowBuildChanged = Signal()
    _pythonWorkflowBuilt = Signal(object, object, int, dict, object, str)
    hotkeysChanged = Signal()
    pluginsChanged = Signal()
    bindingChanged = Signal()
    desktopToggleRequested = Signal()
    gameDesktopToggleRequested = Signal(object, object, bool)
    # 脚本借用的后台大厅通道。类属性兜住「没有全部 __init__ 的实例」：
    # 没起过领取插件的上下文里 _ensure_lobby_rewards 读到 None 就自己挂一条。
    lobby_rewards: "LobbyRewards | None" = None
    reward_service = None
    warehouse_service = None
    homeland_service = None
    adventure_plugin = None

    def __init__(self, parent: QObject | None = None, *, startup=None) -> None:
        super().__init__(parent)
        self._fitWindowsToScreenRequested.connect(
            self._fit_windows_to_screen, Qt.ConnectionType.QueuedConnection,
        )
        storage.ensure_dirs()
        if startup is not None:
            startup.complete('directories')
        self.settings: dict[str, Any] = storage.load_app_settings()
        if startup is not None:
            startup.complete('settings_data')
        self.module_objects: dict[str, dict] = storage.load_module_objects()
        if startup is not None:
            startup.complete('module_data')
        self.library: list[LibraryItem] = discover_library(self.settings, studio_scripts=True)
        self.autoroute_catalog = autoroute_catalog(self.library)
        self._setup_library_refresh()
        if startup is not None:
            startup.complete('library')
        self.log_store = SessionLogStore()
        prewarm_alert("run_start")
        prewarm_alert("emergency_stop")
        if startup is not None:
            startup.complete('alerts')
        self.log_lines: deque[str] = deque(maxlen=max(LOG_LINE_LIMITS))
        self.trace_lines: deque[str] = deque(maxlen=max(LOG_LINE_LIMITS))
        self.global_lines: dict[str, deque[str]] = {
            "workflow": deque(maxlen=max(LOG_LINE_LIMITS)),
            "script": deque(maxlen=max(LOG_LINE_LIMITS)),
        }
        self._log_cleanup = LogCleanupService(
            self.settings, self.log_store, finished=self.logCleanupFinished.emit,
            save_settings=self.save_settings, report_error=self._append_log,
        )
        self.logCleanupFinished.connect(self._finish_log_cleanup)
        self._log_cleanup_timer = QTimer(self)
        self._log_cleanup_timer.setInterval(3_600_000)
        self._log_cleanup_timer.timeout.connect(self._check_log_cleanup)
        self._log_cleanup_timer.start()
        QTimer.singleShot(0, self._check_log_cleanup)
        self.script_session: ScriptSession | None = None
        self.workflow_session: WorkflowSession | None = None
        self._python_workflow_build = PythonWorkflowBuild(
            self._pythonWorkflowBuilt.emit, loader=load_python_workflow, timeout=DEFAULT_WORKFLOW_BUILD_TIMEOUT,
        )
        self._pythonWorkflowBuilt.connect(self._finish_python_workflow)
        self.bound_window: dict[str, Any] | None = (
            dict(self.settings["bound_window"])
            if isinstance(self.settings.get("bound_window"), dict) else None
        )
        self._last_status = ""
        self.script_globals_enabled = True
        self._user_stopped = False
        # 这一轮（脚本/工作流/预览）结束后是否把定时插件撤下来。定时插件自己
        # 跑的那一轮也会发 finished，不能见结束就撤，否则只触发一次。
        self._plugin_round = False
        # 动作「重新执行工作流」请求的目标行（1 基，0 表示没有请求）。
        self._pending_workflow_restart = 0
        self._pending_workflow_restart_action = {}
        self._workflow_restart_generation = 0
        # 本次录制发生时目标窗口所在的屏幕尺寸；停止录制时写进脚本设置。
        self._recording_screen: dict[str, int] | None = None
        self.playback = PlaybackService(
            on_event=self._on_playback_event,
            on_overlay=self._on_overlay,
        )
        self.playback.player.park_cursor_after_click = bool(self.settings.get('park_cursor_after_click', True))
        self.guard_service = GuardService(
            hwnd_provider=lambda: self.bound_hwnd,
            screen_provider=self.playback.player.execution_screen_rect,
            emit=self._on_guard_event,
            overlay=self._on_overlay,
        )
        self.recording = RecordingService(on_event=self._on_recording_event)
        self.coordinate_recorder = CoordinateRecorder(storage.SCRIPTS_DIR / '坐标记录')
        from .action_editor import set_preview_handler

        set_preview_handler(self.preview_action)
        self._recording_mode = "auto"
        self._record_replace = True
        self._pending_recorded: Any = None
        self._recording_session: Any = None
        self._pending_recovery_workflow: Any = None
        self._pending_recorded_label = "已插入录制动作"
        self._recording_timer = QTimer(self)
        self._recording_timer.setInterval(250)
        self._recording_timer.timeout.connect(self._tick_recording)
        self.hotkey_bindings = normalize_bindings(self.settings.get("hotkey_scripts"))
        self.hotkey_map = binding_map(self.hotkey_bindings)
        self._hotkey_pressed: set[int] = set()
        self._hotkey_thread: threading.Thread | None = None
        self._hotkey_cancel = threading.Event()
        self._hotkey_active: dict | None = None
        self._hotkey_lock = threading.RLock()
        self.hotkey_service = HotkeyService(on_log=self._append_log, parent=self)
        self.hotkey_service.pressed.connect(self._on_hotkey_pressed)
        self.hotkey_service.released.connect(self._on_hotkey_released)
        self.recording.set_filter_vks(self.hotkey_map)
        self.hotkey_playback = PlaybackService(
            on_event=self._on_hotkey_event, on_overlay=self._on_overlay,
        )
        self.hotkey_playback.player.park_cursor_after_click = bool(self.settings.get("park_cursor_after_click", True))
        self.hotkey_playback.set_target_window(lambda: self.bound_hwnd)
        self.focus_guard = FocusInputGuard(
            on_f12=lambda: self._on_focus_hotkey(VK_F12), on_hotkey=self._on_focus_hotkey,
        )
        # 快捷键脚本也要挂上同一个专注开关：设置里勾了「执行时锁定键鼠」，
        # 按快捷键回放时用户已经在操作别的窗口，不锁就会把注入的键鼠送到前台
        # 窗口上。
        self.hotkey_playback.set_focus_guard(
            self.focus_guard,
            before_input=self._ensure_input_focus,
            prepare=self._prepare_focus,
        )
        self.adventure_plugin = None
        self._adventure_start_lock = threading.Lock()
        self.adventure_window = None
        self.participation_weekly_window = None
        from macroflow.services.weekly_session import WeeklySession
        self.weekly_session = WeeklySession(busy_provider=lambda: AppContext._weekly_other_busy(self))
        self.playback.player.on_background_query = self._background_query
        self.hotkey_playback.player.on_background_query = self._background_query
        # 「重新绑定窗口」动作和焦点回退都靠这个回调重新取当前绑定窗口。快捷键
        # 播放器早就设了，主播放器一直漏着：脚本里的重绑动作永远报「未找到已保存
        # 的目标窗口」。
        self.playback.set_target_window(lambda: self.bound_hwnd)
        self.warehouse_service = None
        self._game_desktop_toggle_at = 0.0
        self.gameDesktopToggleRequested.connect(self._perform_game_desktop_toggle)
        self.playback.set_focus_guard(
            self.focus_guard,
            before_input=self._ensure_input_focus,
            prepare=self._prepare_focus,
        )
        self._private_desktop_provider = None
        self._sync_focus_hotkeys()
        self._close_action = str(self.settings.get("close_action") or "exit")
        self._workflow_run_options: dict[str, Any] = {}
        self.recovery = RecoveryService(
            self.playback,
            command=self._instance_command,
            restart=self._recovery_restart,
            log=self._append_log,
            status=self.statusChanged.emit,
            on_event=self._on_workflow_recovery_event,
            spawn=self._spawn_watchdog,
            can_restart=lambda: not self._adventure_start_lock.locked(),
            capture_suspended=self._game_desktop_visible,
        )
        self.playback.set_heartbeat(self.recovery.heartbeat)
        self.playback.on_adventure_attach_relaunch = self.recovery.relaunch_after_adventure_attach_failure
        self._recovery_timer = QTimer(self)
        self._recovery_timer.setInterval(1000)
        self._recovery_timer.timeout.connect(self.recovery.tick)
        self._recovery_timer.timeout.connect(self._resume_workflow_restart)
        self._recovery_timer.start()
        self.interval_plugins = IntervalPluginService(
            self.settings,
            save_settings=self.save_settings,
            recognize=self._recognize_plugin_condition,
            perform=self._perform_plugin_actions,
            busy=self._plugins_busy,
            on_log=self._append_log,
            on_state=self.pluginsChanged.emit,
        )
        self.interval_plugins.module_keys = set(self.module_objects)
        # 暂停中不许插件抢播放器：它那一块会把暂停 resume 掉。
        self.interval_plugins._paused = lambda: bool(
            self.playback.paused or self.hotkey_playback.paused
            or (self.adventure_plugin is not None and self.adventure_plugin.paused))
        self.interval_plugins.start()
        # 脚本跑长延时/重复间隔时，播放器会在边界停一下让定时插件插进来。
        self.playback.set_between_actions(self._sweep_interval_plugins)
        # 插件线程起来后要通知边界：播放器在这儿等它跑完，否则它被「本轮还在跑」
        # 挡住，只能等整轮结束才补跑。
        # 暂停期间墙钟还在走：让插件的倒计时跟着冻住，恢复后接着算。
        self.playback.on_paused = self._on_playback_paused
        self.playback.on_resumed = self._sync_plugin_pause
        self.playback.on_workflow_restart = self._reset_workflow_runtime
        self.hotkey_playback.on_paused = self._sync_plugin_pause
        self.hotkey_playback.on_resumed = self._sync_plugin_pause
        self.disconnect_monitor = DisconnectMonitor(
            self._append_log, playback_busy=self._flash_relogin_blocked,
            on_confirmed_disconnect=self._on_confirmed_disconnect)
        if self.disconnect_enabled:
            self.disconnect_monitor.start()
        self._restore_documents()
        self._draft_timer = QTimer(self)
        self._draft_timer.setInterval(3000)
        self._draft_timer.timeout.connect(self._persist_drafts)
        self._draft_timer.start()
        from macroflow.services.warehouse import WarehouseService
        # 服务在窗口建好之前就挂上大厅：之后登录即在后台领取，不需要面板。
        self.warehouse_service = WarehouseService(
            busy_provider=self._plugins_busy,
            on_message=lambda text: self.noticeRequested.emit(text, "奖励一键领取", 6000),
            enable_outfit=True,
        )
        self.role_outfit_window = None
        # 恢复自动领取开关；用户显式停止和业务失败均持久保存。
        from macroflow.services.rewards import RewardService
        self.reward_service = RewardService(
            warehouse=self.warehouse_service,
            selection=self.settings.get('reward_selection'),
            auto_claim=self.settings.get('reward_loop_enabled', True) is True,
            on_loop_changed=self._persist_reward_loop,
            busy_provider=self._plugins_busy,
            on_message=lambda text: self.noticeRequested.emit(text, "奖励一键领取", 6000),
        )
        from macroflow.services.homeland import HomelandService
        workbench_recipes = [self.settings.get(key) for key in ('homeland_recipe_id', 'homeland_recipe_id_2')]
        self.homeland_service = HomelandService(
            warehouse=self.warehouse_service,
            resume_state=self.settings.get('homeland_resume'),
            selected_recipe_ids=[recipe_id if type(recipe_id) is int else None for recipe_id in workbench_recipes],
            chest_slots=self.settings.get('homeland_chest_slots'),
            persist_state=self._persist_homeland_state,
            autostart=True,
        )
        self.homeland_window = None
        self.homeland_service.resume()
        from macroflow.services.forever_land import ForeverLandService
        self.forever_land_service = ForeverLandService(
            category_key=self.settings.get('forever_land_category'),
            fallback_keys=self.settings.get('forever_land_fallbacks'),
            saved_snapshot=self.settings.get('forever_land_snapshot'),
            persist_state=self._persist_forever_land_state,
            autostart=True,
        )
        self.forever_land_window = None

        from macroflow.services.normal_arena import NormalArenaService
        self.normal_arena_window = None
        self.normal_arena_service = NormalArenaService(on_log=self.log)

        from macroflow.services.adventure_sweep import AdventureSweepService
        self.adventure_sweep_window = None
        self.adventure_sweep_service = AdventureSweepService(
            warehouse=self.warehouse_service, state=self.settings.get('adventure_sweep'),
            persist_state=self._persist_adventure_sweep_state,
            busy_provider=lambda: self._plugins_busy() or self._adventure_active() or self._adventure_start_lock.locked(),
            on_log=self.log)

        from macroflow.services.unified_adventure_sweep import UnifiedAdventureSweep
        self.adventure_sweep_service = UnifiedAdventureSweep(
            self.adventure_sweep_service, self.normal_arena_service,
            selection=self.settings.get('adventure_sweep_scope'),
            busy_provider=lambda: self._plugins_busy() or self._adventure_active() or self._adventure_start_lock.locked(),
            persist_selection=lambda scope: storage.update_app_settings(
                self.settings, {'adventure_sweep_scope': scope}))

        from macroflow.services.collection_vouchers import CollectionVouchersService
        self.collection_vouchers_window = None
        self.collection_vouchers_service = CollectionVouchersService(
            warehouse=self.warehouse_service,
            busy_provider=lambda: self._plugins_busy() or self._adventure_active(),
            on_log=self.log)

        from macroflow.services.rift_dispatch import RiftDispatchService
        self.rift_dispatch_window = None
        self.rift_dispatch_service = RiftDispatchService(
            warehouse=self.warehouse_service, state=self.settings.get('rift_dispatch'),
            persist_state=self._persist_rift_dispatch_state)
        self.rift_dispatch_service.start_listening()
        self._start_workshop()
        self._battle_map_stop = threading.Event()
        self.destroyed.connect(self._battle_map_stop.set)
        threading.Thread(target=self._run_battle_map_monitor, name='MacroFlowBattleMap', daemon=True).start()
        self._game_focus_guard = GameWindowFocusGuard(suspended=self._game_desktop_visible)
        try:
            self._game_focus_guard.set_enabled(bool(self.settings.get(GAME_FOCUS_KEY, False)))
        except OSError as exc:
            self._append_log(f'游戏窗口焦点保护启动失败：{exc}')
        for player in (self.playback.player, self.hotkey_playback.player):
            apply_background_policy(player, self.settings)

    def set_game_window_focus(self, enabled: bool) -> bool:
        try:
            self._game_focus_guard.set_enabled(enabled)
        except OSError as exc:
            self.noticeRequested.emit(f'游戏窗口焦点保护启动失败：{exc}', '执行行为', 6000)
            return False
        self.settings[GAME_FOCUS_KEY] = bool(enabled)
        for player in (self.playback.player, self.hotkey_playback.player):
            apply_background_policy(player, self.settings)
        self.save_settings()
        return True

    def _run_battle_map_monitor(self) -> None:
        from macroflow.execution.ssjj_battle_map import battle_map

        stop = self._battle_map_stop
        try:
            while not stop.is_set():
                client_present = battle_map.poll()
                if stop.wait(.25 if client_present else 1):
                    break
        finally:
            battle_map.close_reader()

    # ---- log display and retention ------------------------------------
    def set_log_preferences(self, *, limit=None, cleanup_days=None, autoscroll=None) -> None:
        updates = {}
        if limit is not None:
            if type(limit) is not int or limit not in LOG_LINE_LIMITS:
                raise ValueError('请选择最近 100、500 或 1000 条日志')
            updates['log_display_limit'] = limit
        if cleanup_days is not None:
            if type(cleanup_days) is not int or cleanup_days not in LOG_CLEANUP_DAYS:
                raise ValueError('请选择 1、3 或 7 天清理周期')
            updates['log_cleanup_days'] = cleanup_days
        if autoscroll is not None:
            updates['log_auto_scroll'] = bool(autoscroll)
        self.settings.update(updates)
        self.save_settings()
        self.logPreferencesChanged.emit()
        if cleanup_days is not None:
            self._check_log_cleanup()

    def _check_log_cleanup(self) -> None:
        self._log_cleanup.check()

    def _stop_log_cleanup(self) -> None:
        self._log_cleanup_timer.stop()
        self._log_cleanup.stop()

    def _finish_log_cleanup(self, finished_at: float, error: str) -> None:
        self._log_cleanup.finish(finished_at, error)

    # ---- documents survive restarts -----------------------------------
    def _restore_documents(self) -> None:
        self.script_session = document_drafts.restore_script(
            self.settings, self.script_session, self._set_loaded_script_category,
        )
        self.workflow_session = document_drafts.restore_workflow(self.settings, self.workflow_session)

    def _persist_drafts(self) -> None:
        if AppContext.script_save_committing.fget(self):
            return
        if document_drafts.update_drafts(
            self.settings,
            self.script_session,
            self.workflow_session,
            recovery_pending=self._pending_recovery_workflow is not None,
        ):
            self.save_settings()

    # ---- recovery -----------------------------------------------------
    def _instance_command(self) -> list[str]:
        """Command the independent watchdog uses to relaunch this Qt client."""
        command = [str(Path(sys.executable).resolve())]
        if not getattr(sys, "frozen", False):
            entry = Path(__file__).resolve().parent.parent / "app" / "__main__.py"
            command.append(str(entry))
        # 即使当前是执行端也要回到工作台：看门狗重启/新窗口打开拿的是编辑器要
        # 用的参数（--recover-workflow 只由 MainWindow 接手，执行端直接丢掉）。
        return command

    @staticmethod
    def _child_env() -> dict[str, str]:
        env = {key: value for key, value in os.environ.items()
               if key not in {"_MEIPASS", "_MEIPASS2"}}
        if getattr(sys, "frozen", False):
            env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        return env

    def _spawn_watchdog(self, args: list[str]):
        from subprocess import CREATE_NO_WINDOW, Popen

        return Popen(args, cwd=str(storage.BASE_DIR), env=self._child_env(),
                     creationflags=CREATE_NO_WINDOW)

    def open_new_window(self) -> None:
        """Start another MacroFlow instance that opens a fresh script editor."""
        from subprocess import Popen

        args = self._instance_command()
        args.append("--new-script")
        Popen(args, cwd=str(storage.BASE_DIR), env=self._child_env())
        self._append_log("已新开一个 MacroFlow 窗口（新建脚本）。")

    def _recovery_restart(self, workflow: Workflow | None = None, reason: str = '工作流自动恢复') -> bool:
        session = self.workflow_session
        options = dict(self._workflow_run_options)
        if not options or session is None:
            return False
        if workflow is not None and session.workflow is not workflow:
            self._workflow_run_options = {}
            self.statusChanged.emit("已切换工作流，取消自动恢复")
            return False
        generation = self._workflow_restart_generation
        if adventure_cleanup_blocker(self.playback, retry_cleanup=True):
            return False
        if not self.playback.prepare_workflow_restart(generation):
            return False
        self.playback.reset_workflow_runtime()
        if self.playback.player.stop_event.is_set():
            return False
        for step in session.workflow.steps:
            if step.get('kind') != 'global_module':
                step['repeats'] = step.get('original_repeats', step.get('repeats', 1))
        self.workflowChanged.emit()
        if self.workflow_session is not session:
            return False
        self._append_log("自动恢复：重新从工作流第 1 步开始。")
        options.update(start_index=0, segment=None, segment_repeats=1,
                       restart_generation=generation, restart_reason=reason)
        # 走的是正常起跑路径：start_workflow 里会重新 arm 定时插件，也会重新挂
        # restart handler；finished 那边的 disarm 只在用户手停（stop）时才发生。
        return self.start_workflow(**options)

    # ---- event bridge -------------------------------------------------
    def _append_log(self, text: str) -> None:
        line = self.log_store.event(str(text).rstrip())
        if not line:
            return
        for part in line.rstrip("\n").splitlines():
            self.log_lines.append(part)
            self.logAppended.emit(part)

    def _append_trace(self, text: str, module_detail: bool = False) -> None:
        line = self.log_store.trace(str(text).rstrip(), module_detail=module_detail)
        if not line:
            return
        self.trace_lines.append(line)
        self.traceAppended.emit(line)

    def _append_action_trace(self, event: dict[str, Any]) -> None:
        from macroflow.services.actions import action_summary

        line = self.log_store.action_trace(event, action_summary)
        if not line:
            return
        self.trace_lines.append(line)
        self.traceAppended.emit(line)

    def _append_global(self, scope: str, text: str) -> None:
        name = "workflow" if scope == "workflow" else "script"
        line = self.log_store.global_event(name, text)
        if not line:
            return
        self.global_lines[name].append(line)
        self.globalAppended.emit(name, line)

    def _sound(self, name: str, enabled: bool | None = None) -> None:
        if enabled is None:
            enabled = bool(self.settings.get("sound_enabled", True))
        play_alert(name, enabled)

    def log(self, message: str) -> None:
        """Public log sink for pages that do not own the playback events."""
        self._append_log(str(message))

    def report_notice(self, text: str, tone: str = 'info', duration_ms: int = 5000) -> None:
        from .widgets.dock_notice import NOTICE_TONES, notice_tone

        tone = notice_tone(tone)
        self.log(f'[{NOTICE_TONES[tone]}] {text}')
        self.dockNoticeRequested.emit(text, tone, duration_ms)

    def _on_playback_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        if kind == "log":
            self._on_guard_event(event)
        elif kind == "trace":
            self._append_trace(str(event.get("text") or ""), bool(event.get("module_detail")))
        elif kind == "action_trace":
            self._append_action_trace(dict(event))
        elif kind == "notice":
            self.noticeRequested.emit(
                str(event.get("text") or ""), str(event.get("title") or "MacroFlow"),
                int(event.get("duration_ms") or 4500),
            )
        elif kind == "status":
            text = str(event.get("text") or "")
            self._last_status = text
            self.statusChanged.emit(text)
        elif kind == "started":
            self._append_log(f"[开始] {event.get('text') or ''}")
            self.statusChanged.emit(str(event.get("text") or "正在执行"))
        elif kind == "step_changed":
            self.recovery.checkpoint(event.get("workflow_id"))
        elif kind == "finished":
            detail = str(event.get("detail") or "")
            workflow_finished = event.get("workflow_id") is not None
            recovering = (workflow_finished and not event.get("ok") and not event.get("no_focus_blocked")
                          and not self._pending_workflow_restart
                          and self.recovery.phase in _RECOVERY_PENDING_PHASES)
            # 只有脚本/工作流/预览这一轮结束才停插件。定时插件自己那一轮也发
            # finished，见结束就撤会让它触发一次就再也不检查。
            # 一次脚本跑多遍（重复次数 / 分段圈数）时中间几遍也会发 finished；
            # 只有最后一遍才算这一轮结束。
            if not self._plugin_round and event.get("last_run", True):
                self.interval_plugins.disarm_all()
            # 这一轮的事件是播放线程在它自己收尾时发的，那时线程还没退出：
            # 收尾动作（恢复脚本字体等）会把标题栏再写一次，等线程真退出
            # 之后补一次最终状态，免得「已结束」被后面的写完。
            if self.playback.running and not recovering:
                QTimer.singleShot(150, lambda: self._settle_status_after_run(event))
            if event.get("last_run", True):
                self._restore_execution_resolution()
            prefix = "[完成]" if event.get("ok") else "[结束]"
            self._append_log(f"{prefix} {detail or event.get('label') or ''}")
            if (workflow_finished and not recovering and not self._pending_workflow_restart
                    and not self._user_stopped and not event.get("ok")):
                notify_workflow_failure(event, log=self._append_log, background=True)
            if not recovering:
                self.statusChanged.emit("就绪" if event.get("ok") else detail or "执行已停止")
            self.playback.set_script_scope(None, None)
            self.playback.set_script_guards(None, None)
            self.playback.set_guard_poll(None)
            # 这一轮的接管者随本轮结束一起撤掉；下一次运行由 start_workflow /
            # _play_script 按自己的类型重新挂。
            self.playback.set_restart_handler(None)
            self.guard_service.clear()
            # 暂停中结束的一轮：守卫的暂停标记没人再复位，会跟着共享的 service
            # 留到下一次运行。
            self.guard_service.paused = False
            # The old worker stopping is part of recovery. Keep the supervisor
            # and its run options until the screen is ready or F12 cancels them.
            if workflow_finished and not recovering:
                self.recovery.finish()
                if not self._pending_workflow_restart:
                    self._workflow_run_options = {}
            if self._user_stopped:
                self._user_stopped = False
            elif event.get("ok"):
                self._sound("run_done")
            elif not recovering:
                self._sound("error")
        self.playbackEvent.emit(dict(event))

    def _on_workflow_recovery_event(self, event: dict[str, Any]) -> None:
        self.playbackEvent.emit(event)
        session = self.workflow_session
        if (event.get("phase") == "failed" and session is not None
                and event.get("workflow_id") == id(session.workflow)):
            notify_workflow_failure({**event, "label": session.workflow.name},
                                    log=self._append_log, background=True)

    def _on_recording_event(self, event: dict[str, Any]) -> None:
        self.recordingEvent.emit(dict(event))

    def _settle_status_after_run(self, event: dict) -> None:
        """播放线程真退出后再落最终状态；已被别的任务接管就不动。"""
        if self.playback.running or self.recording.running:
            return
        if str(event.get("label") or "") != self.playback._label:
            return
        status = "就绪" if event.get("ok") else (str(event.get("detail") or "") or "执行已停止")
        if status != self._last_status:
            self.statusChanged.emit(status)

    def _on_hotkey_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        if kind == "log":
            self._on_guard_event(event)
        elif kind == "trace":
            self._append_trace(str(event.get("text") or ""), bool(event.get("module_detail")))
        elif kind == "action_trace":
            self._append_action_trace(dict(event))
        elif kind == "notice":
            self.noticeRequested.emit(
                str(event.get("text") or ""), str(event.get("title") or "MacroFlow"),
                int(event.get("duration_ms") or 4500),
            )
        elif kind == "status":
            self.statusChanged.emit(str(event.get("text") or ""))
        elif kind == "finished":
            detail = str(event.get("detail") or "")
            if detail:
                self._append_log(("[完成] " if event.get("ok") else "[结束] ") + detail)
            # 快捷键那一轮是独立播放器，但脚本作用域的注册/注销回调是 play() 从
            # 播放服务上读的；不撤的话，它手里的 GuardService 会带着上一轮注册
            # 过的动作，之后按脚本里的行号去匹配全局检测超时段。
            self.hotkey_playback.set_script_scope(None, None)
            self.hotkey_playback.set_script_guards(None, None)

    def _on_overlay(self, x, y, width, height, label=None, key=None) -> None:
        # key 要一路带到界面：带 key 的高亮块由发起方自己 hide_overlay(key) 收掉
        # （例如全局模块的倒计时高亮），丢掉 key 就只能等它自然过期。
        self.overlayRequested.emit(
            int(x), int(y), int(width), int(height), str(label or ""), str(key or ""),
        )

    def _on_guard_event(self, event: Any) -> None:
        if not isinstance(event, dict):
            return
        text = str(event.get("text") or "")
        kind = str(event.get("kind") or "")
        if not text:
            return
        if kind == "status":
            self.statusChanged.emit(text)
        elif kind == "log":
            key = str(event.get("key") or "")
            self._append_global("script" if key.startswith("script") else "workflow", text) if key else self._append_log(text)
        elif kind in ("trace", "notice"):
            self._append_log(text)

    # ---- hotkeys ------------------------------------------------------
    def start_hotkeys(self) -> bool:
        if not self.hotkey_service.running and not self.hotkey_service.start():
            return False
        return True

    def stop_hotkeys(self) -> None:
        self.hotkey_service.stop()

    def set_hotkey_bindings(self, bindings: list[dict]) -> None:
        self.hotkey_bindings = normalize_bindings(bindings)
        self.hotkey_map = binding_map(self.hotkey_bindings)
        self.settings["hotkey_scripts"] = [dict(item) for item in self.hotkey_bindings]
        self.save_settings()
        active = self._hotkey_active
        if active is not None and int(active.get("vk") or 0) not in self.hotkey_map:
            self._stop_hotkey_script()
        # 录制中改绑定要立刻生效：recorder 持有的是 start() 时的拷贝，
        # 不刷新就会继续按旧集合吞键（或把新解绑的键录进脚本）。
        self.recording.set_filter_vks(self.hotkey_map)
        self._sync_focus_hotkeys()
        self.hotkeysChanged.emit()

    @property
    def hotkey_filter_vks(self) -> set[int]:
        return set(self.hotkey_map)

    # ---- focus mode ---------------------------------------------------
    def _sync_focus_hotkeys(self) -> None:
        guard = getattr(self, "focus_guard", None)
        if guard is not None:
            # F9/F10 也要挂上：专注模式里实体键全被 BlockInput 挡住，普通热键
            # 服务收不到，只有钩子线程能转发，漏挂就等于执行时按了没反应。
            # F12 has its own immediate-unlock callback in FocusInputGuard.
            guard.set_hotkeys({VK_F8, VK_F9, VK_F10, VK_F7} | set(self.hotkey_map), on_release={VK_F7})

    def _on_focus_hotkey(self, vk: int) -> None:
        """Hotkeys observed by the input lock hook while focus mode is active."""
        vk = int(vk)
        if vk == VK_F12:
            self._on_hotkey_pressed(vk)
            return
        if vk == VK_F8:
            # 按住 F8 时钩子会因为自动重复连发 keydown，这里自己按下去重，
            # 否则会一路暂停/继续来回跳。
            if vk in self._hotkey_pressed:
                return
            self._hotkey_pressed.add(vk)
            # 不按「点一次开始/暂停一次」处理：专注模式下实体输入全被锁住，
            # 这里挂了录制开关的话，录制会被这段吃掉按键的钩子启动/却没被
            # 后面的钩子拦住，录出来一半的脚本。和普通路径一致：在跑就暂停，
            # 否则才开始/停止录制。
            if (self.playback.running or self.hotkey_playback.running
                    or (getattr(self, 'adventure_plugin', None) is not None and self.adventure_plugin.running)):
                self.toggle_pause()
            else:
                self.toggle_recording()
            return
        if vk == VK_F7:
            self.desktopToggleRequested.emit()
            return
        if vk in self._hotkey_pressed:
            return
        if vk == VK_F9:
            self._hotkey_pressed.add(vk)
            self._hotkey_run_script()
            return
        if vk == VK_F10:
            self._hotkey_pressed.add(vk)
            self._hotkey_run_workflow()
            return
        binding = self.hotkey_map.get(vk)
        if binding is not None:
            self._hotkey_pressed.add(vk)
            self._trigger_hotkey_script(binding)

    def _apply_execution_resolution(self) -> None:
        """执行前切到设置页配置的「执行前分辨率」样式；没配置就什么都不做。"""
        from macroflow.execution.workspace_instance import current_workspace

        if (current_workspace() is not None or private_desktop_enabled(self.settings)
                or no_focus_enabled(self.settings)):
            return  # 后台执行/私有桌面不改前台显示分辨率

        from macroflow.services.workflow import _apply_resolution

        applied, saved = execution_resolution.apply_execution_resolution(
            self.settings,
            capture=lambda action: self.playback.player._capture_display_style(action),
            apply=lambda action: _apply_resolution(self.playback, action, "启动"),
            fit=self._fit_windows_to_screen, log=self._append_log,
        )
        if applied:
            self._execution_restore = saved

    @Slot()
    def _fit_windows_to_screen(self) -> None:
        """显示模式变了以后，把超出屏幕的窗口收回可视范围（否则界面显示不全）。"""
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is None:
            return
        for widget in app.topLevelWidgets():
            if not widget.isVisible() or widget.isMaximized() or widget.isFullScreen():
                continue
            screen = widget.screen() or app.primaryScreen()
            if screen is None:
                continue
            area = screen.availableGeometry()
            geometry = widget.geometry()
            original = geometry.x(), geometry.y(), geometry.width(), geometry.height()
            fitted = execution_resolution.fit_geometry(
                original, (area.x(), area.y(), area.width(), area.height()),
            )
            if fitted != original:
                widget.setGeometry(*fitted)

    def _restore_execution_resolution(self) -> None:
        """执行结束后按设置切回执行前的显示状态。"""
        saved, self._execution_restore = getattr(self, "_execution_restore", None), None
        execution_resolution.restore_execution_resolution(
            saved,
            restore=lambda device, action: self.playback.player._set_display_resolution(
                device, action, interruptible=False,
            ),
            fit=self._fitWindowsToScreenRequested.emit, log=self._append_log,
        )

    def set_private_desktop_provider(self, provider) -> None:
        self._private_desktop_provider = provider
        self.playback.set_private_desktop_provider(provider)
        hotkey = getattr(self, 'hotkey_playback', None)
        if hotkey is not None:
            hotkey.set_private_desktop_provider(provider)

    def ensure_private_desktop(self):
        provider = getattr(self, '_private_desktop_provider', None)
        return provider() if provider is not None else None

    def _apply_background_policy(self) -> None:
        players = [self.playback.player]
        hotkey = getattr(self, 'hotkey_playback', None)
        if hotkey is not None:
            players.append(hotkey.player)
        for player in players:
            apply_background_policy(player, self.settings)
        if self.settings.get(GAME_FOCUS_KEY, False):
            mode = '游戏窗口不抢焦点（使用后台动作；需要前台输入时停止该次执行）'
        elif player_private_desktop(self.playback.player):
            mode = '私有桌面（全部操作在私有桌面执行，按 F7 可切换查看）'
        elif player_no_focus(self.playback.player):
            mode = '后台执行（原生桌面后台运行并自动隐藏游戏窗口）'
        else:
            mode = '允许前台（必要时会激活游戏窗口）'
        self._append_log(f'本次执行输入方式：{mode}')

    def _prepare_focus(self) -> None:
        if is_private_execution(hwnd=self.bound_hwnd):
            return
        if not bool(self.settings.get("switch_english_input_enabled", False)):
            return
        if not force_english_input(self.bound_hwnd):
            raise RuntimeError("无法切换到英语输入法，已取消执行。")
        self._append_log("已按勾选设置切换英语输入法。")

    def _ensure_input_focus(self, player=None) -> None:
        """Bring the bound window forward before injected input in focus mode.

        快捷键脚本走的是另一个播放器，2026-10 起两个播放器都会把这里当
        before_input 回调，所以用调用方传进来的那个，默认才是主播放器。
        """
        hwnd = self.bound_hwnd
        player = player if player is not None else self.playback.player
        if is_private_execution(player, hwnd):
            return
        if not hwnd or not getattr(player, "_activate_target", False):
            return
        try:
            if not is_window(hwnd) or is_window_process_foreground(hwnd):
                return
            player._ensure_foreground_for_input(hwnd)
        except Exception:
            pass

    # ---- adventure rooms ----------------------------------------------
    def game_desktop_target(self):
        """Return the display owner and target for Settings and the adventure hotkey."""
        plugin = getattr(self.playback, '_adventure_plugin', None)
        if plugin is None:
            plugin = self.adventure_plugin
        return plugin, getattr(plugin, 'display_desktop', None)

    def _game_desktop_visible(self) -> bool:
        _, desktop = self.game_desktop_target()
        return desktop is not None and desktop.visible

    def request_game_desktop_toggle(self) -> bool:
        """F7: True when the hidden adventure game desktop consumed the key."""
        try:
            now = time.monotonic()
            plugin, desktop = AppContext.game_desktop_target(self)
            action = game_desktop_key_action(desktop, self._game_desktop_toggle_at, now)
            if action == GAME_DESKTOP_FALLTHROUGH:
                return False
            if action == GAME_DESKTOP_TOGGLE:
                self._game_desktop_toggle_at = now
                self.gameDesktopToggleRequested.emit(plugin, desktop, not bool(getattr(desktop, 'visible', False)))
            return True
        except Exception:
            self._append_log("切换游戏桌面失败：" + traceback.format_exc())
            return False

    def _perform_game_desktop_toggle(self, plugin, desktop, target_visible: bool) -> None:
        try:
            owner, current_desktop = AppContext.game_desktop_target(self)
            if owner is not plugin or current_desktop is not desktop:
                return
            message = plugin.toggle_game_desktop(expected_desktop=desktop, target_visible=target_visible)
            if message:
                self._append_log(message)
        except Exception as exc:
            self._append_log(f"切换游戏桌面失败：{exc}")

    def start_standalone_adventure(self, chapters, **settings) -> None:
        AppContext._start_standalone_room_job(self, lambda plugin: plugin.start(chapters, **settings))

    def query_adventure_quotas(self, stopped):
        from macroflow.services.adventure_quotas import query_level_quotas

        if not self._adventure_start_lock.acquire(blocking=False):
            raise RuntimeError('另一个任务正在启动，请稍后查询')
        try:
            owners = (self.adventure_plugin, getattr(self.playback, '_adventure_plugin', None))
            sweep = self.adventure_sweep_service
            if (self._plugins_busy() or self._adventure_active() or self._pending_workflow_restart
                    or self.recovery.phase in _RECOVERY_PENDING_PHASES
                    or any(plugin is not None and plugin.owns_game_resources for plugin in owners)
                    or sweep is not None and (sweep.running or sweep.busy)):
                raise RuntimeError('请等待当前游戏任务结束后查询剩余关卡')
            return query_level_quotas(stopped)
        finally:
            self._adventure_start_lock.release()

    @property
    def rift_plugin(self):
        plugin = self.adventure_plugin
        return plugin if getattr(plugin, 'current_lobby_only', False) is True else None

    def _rift_owners(self):
        standalone = getattr(self, 'rift_plugin', None)
        workflow = getattr(getattr(self, 'playback', None), '_adventure_plugin', None)
        if getattr(workflow, 'current_lobby_only', False) is not True or workflow is standalone:
            workflow = None
        return tuple(plugin for plugin in (standalone, workflow) if plugin is not None)

    def _rift_owns_input(self) -> bool:
        owners = AppContext._rift_owners(self) + getattr(self, '_private_rift_quit_owners', ())
        return any(plugin.running or plugin.navigation_active or plugin.restore_pending
                   or getattr(plugin, 'owns_game_resources', False) for plugin in owners)

    def start_standalone_rift(self, difficulty_ids, *, chapter_minutes=None, test_chapter=None) -> None:
        options = {'chapter_minutes': chapter_minutes}
        if test_chapter is not None:
            options['test_chapter'] = test_chapter
        AppContext._start_standalone_room_job(
            self, lambda plugin: plugin.start_rift(difficulty_ids, **options), rift=True)

    def _start_standalone_room_job(self, start, *, rift=False) -> None:

        if not self._adventure_start_lock.acquire(blocking=False):
            raise RuntimeError("另一个任务正在启动，请稍后再试。")
        try:
            if AppContext._weekly_active(self):
                raise RuntimeError('请先停止周成就挂机。')
            if (self.playback.running or self._pending_workflow_restart
                    or self.recovery.phase in _RECOVERY_PENDING_PHASES):
                raise RuntimeError("播放器正在执行或恢复任务，请先停止当前任务。")
            hotkey = getattr(self, '_hotkey_thread', None)
            if rift and (getattr(getattr(self, 'recording', None), 'running', False)
                         or hotkey is not None and hotkey.is_alive()
                         or getattr(self, '_plugin_round', False)):
                raise RuntimeError('请先停止正在执行的插件、快捷键脚本或录制。')
            workflow_owner = getattr(self.playback, "_adventure_plugin", None)
            if workflow_owner is not None and workflow_owner.owns_game_resources:
                workflow_owner.retry_cleanup()
                raise RuntimeError("工作流的冒险会话正在收尾，请等待资源释放后再启动。")
            if workflow_owner is not None:
                self.playback._adventure_plugin = None

            plugin = self.adventure_plugin
            is_rift = getattr(plugin, 'current_lobby_only', False) is True
            if plugin is not None and (plugin.closed.is_set() or is_rift != rift):
                if not plugin.retire_if_idle():
                    raise RuntimeError("另一个自动进房任务正在运行或收尾，请先停止并等待资源释放。")
                plugin = None
            if plugin is None:
                # Give up the script's private lobby connection before taking over.
                self.close_lobby_rewards()
                if rift:
                    from macroflow.execution.ssjj_private_rift_plugin import PrivateRiftRoomPlugin
                    plugin = PrivateRiftRoomPlugin(SimpleNamespace(), on_message=self.log)
                else:
                    from macroflow.execution.adventure_plugin import AdventureRoomPlugin
                    plugin = AdventureRoomPlugin(SimpleNamespace(), on_message=self.log)
                self.adventure_plugin = plugin
            start(plugin)
        finally:
            self._adventure_start_lock.release()

    def close_adventure(self, *, wait: bool = True) -> None:
        plugin = self.adventure_plugin
        if plugin is None:
            return
        try:
            if not plugin.closed.is_set():
                plugin.close(wait=wait)
        except Exception:
            self._append_log("关闭冒险自动进房失败：" + traceback.format_exc())
            return
        if self.adventure_plugin is plugin and not plugin.owns_game_resources:
            self.adventure_plugin = None

    def _ensure_lobby_rewards(self) -> "LobbyRewards | None":
        """脚本借用大厅挂接：已经有接驳就不重复挂，返回持有者。

        只读请求，不点界面、不领东西；没有游戏大厅进程时后台会一直等。
        """
        rewards = getattr(self, "lobby_rewards", None)
        if rewards is not None:
            return rewards
        # 领取插件已经挂了一条常驻通道，脚本直接借它，别再挂第二条。
        service = getattr(self, "reward_service", None)
        if service is not None:
            return service.rewards
        # 冒险控制期间不另开主动查询通道；仓库只读监听与此通道并存。
        busy_adventure = getattr(self, "adventure_plugin", None)
        closed = getattr(busy_adventure, "closed", None)
        if busy_adventure is not None and not (closed is not None and closed.is_set()):
            return None
        try:
            rewards = LobbyRewards()
        except Exception:
            self._append_log("后台大厅通道启动失败：" + traceback.format_exc())
            return None
        self.lobby_rewards = rewards
        threading.Thread(target=rewards.watch_lobby, name="MacroFlowLobbyRelay",
                         daemon=True).start()
        return rewards

    def _background_query(self, name: str, args: list):
        """把脚本/动作发来的后台请求交给大厅挂接，返回结果对象或 None。"""
        rewards = self._ensure_lobby_rewards()
        if rewards is None:
            raise RuntimeError("冒险自动进房正在占用大厅挂接，停掉后再用后台查询")
        writer = rewards.write
        if str(name) == "claimMonthlyCardPack":
            # 月卡领取要等服务器确认：writer.send 只看有没有发出去，把回包当成
            # 已到会让脚本以为领到了。同一把 send_lock 由 claim_* 自己持有。
            rewards.claim_month_card()
            return {"functionName": "claimMonthlyCardPack", "sent": True, "ready": bool(rewards.ready)}
        if str(name) == "fetchRpgAdventureReward":
            rewards.claim_free_event()
            return {"functionName": "fetchRpgAdventureReward", "sent": True, "ready": bool(rewards.ready)}
        writer.send({"functionName": str(name), "parameters": list(args)})
        return {"functionName": str(name), "sent": True, "ready": bool(writer.ready)}

    def close_lobby_rewards(self) -> None:
        rewards = getattr(self, "lobby_rewards", None)
        self.lobby_rewards = None
        if rewards is None:
            return
        # 领取插件的通道是常驻的：冒险面板只是还回借用权，不能顺带关掉它。
        service = getattr(self, "reward_service", None)
        if service is not None and rewards is service.rewards:
            return
        try:
            rewards.close()
        except Exception:
            self._append_log("关闭后台大厅通道失败：" + traceback.format_exc())

    def close_warehouse(self) -> None:
        service = self.warehouse_service
        self.warehouse_service = None
        window = getattr(self, 'role_outfit_window', None)
        self.role_outfit_window = None
        if window is not None:
            self._shutdown_step('关闭角色一键换装窗口', window.close)
        if service is None:
            return
        try:
            service.close()
        except Exception:
            self._append_log("关闭仓库插件失败：" + traceback.format_exc())

    def close_homeland(self) -> None:
        service = getattr(self, 'homeland_service', None)
        self.homeland_service = None
        self.homeland_window = None
        if service is not None:
            try:
                service.close()
            except Exception:
                self._append_log('关闭荣光号插件失败：' + traceback.format_exc())

    def _persist_homeland_state(self, state: dict) -> None:
        first, second = (state['recipe_ids'] + [None, None])[:2]
        storage.update_app_settings(self.settings, {
            'homeland_resume': dict(state),
            'homeland_recipe_id': first,
            'homeland_recipe_id_2': second,
        })

    def _persist_forever_land_state(self, state: dict) -> None:
        self.settings['forever_land_category'] = state['category_key']
        self.settings['forever_land_fallbacks'] = state['fallback_keys']
        self.settings['forever_land_snapshot'] = state['snapshot']
        storage.save_app_settings(self.settings)

    def close_normal_arena(self) -> None:
        service = getattr(self, 'normal_arena_service', None)
        self.normal_arena_service = None
        self.normal_arena_window = None
        if service is not None:
            service.close()

    def _persist_adventure_sweep_state(self, state: dict) -> None:
        self.settings['adventure_sweep'] = dict(state)
        storage.save_app_settings(self.settings)

    def close_adventure_sweep(self) -> None:
        service = getattr(self, 'adventure_sweep_service', None)
        self.adventure_sweep_service = None
        self.adventure_sweep_window = None
        if service is not None:
            service.close()

    def close_collection_vouchers(self) -> None:
        service = getattr(self, 'collection_vouchers_service', None)
        self.collection_vouchers_service = None
        self.collection_vouchers_window = None
        if service is not None:
            service.close()

    def _persist_rift_dispatch_state(self, state: dict) -> None:
        storage.update_app_settings(self.settings, {'rift_dispatch': dict(state)})

    def close_rift_dispatch(self) -> None:
        service = getattr(self, 'rift_dispatch_service', None)
        self.rift_dispatch_service = None
        self.rift_dispatch_window = None
        if service is not None:
            service.close()

    def _start_workshop(self) -> None:
        from macroflow.services.workshop import WorkshopService

        self.workshop_window = None
        self.workshop_service = WorkshopService(
            self.warehouse_service,
            on_power_status=lambda text: self._append_log(f'超能强化：{text}'),
        )
        self.workshop_service.start_power()

    def close_workshop(self) -> None:
        service = getattr(self, 'workshop_service', None)
        self.workshop_service = None
        self.workshop_window = None
        if service is not None:
            service.close()

    def _adventure_active(self) -> bool:
        plugins = (getattr(self, 'adventure_plugin', None),
                   getattr(getattr(self, 'playback', None), '_adventure_plugin', None))
        return any(plugin is not None and plugin.session.running
                   and not plugin.stop_event.is_set() for plugin in plugins)

    def close_forever_land(self) -> None:
        service = getattr(self, 'forever_land_service', None)
        self.forever_land_service = None
        self.forever_land_window = None
        if service is not None:
            service.close()

    def close_reward_service(self) -> None:
        service = getattr(self, "reward_service", None)
        self.reward_service = None
        self.reward_window = None
        if service is None:
            return
        try:
            service.close()
        except Exception:
            self._append_log("关闭冒险日志与月卡领取失败：" + traceback.format_exc())

    def _on_hotkey_pressed(self, vk: int) -> None:
        vk = int(vk)
        try:
            if vk == VK_F12:
                if vk in self._hotkey_pressed:
                    return
                self._hotkey_pressed.add(vk)
                self.emergency_stop()
                return
            if vk == VK_F8:
                if vk in self._hotkey_pressed:
                    return
                self._hotkey_pressed.add(vk)
                if AppContext.python_workflow_building.fget(self):
                    return
                # 暂停/继续也要管快捷键脚本那一轮：它跑在另一个播放器上，
                # 只看 self.playback 的话，快捷键脚本执行期间按 F8 毫无反应。
                if (self.playback.running or self.hotkey_playback.running
                        or (getattr(self, 'adventure_plugin', None) is not None and self.adventure_plugin.running)):
                    self.toggle_pause()
                elif not self._capture_coordinate_hotkey():
                    self.toggle_recording()
                return
            if vk == VK_F9:
                # 和 F10/F7/绑定键一样先记一次：按住 F9 时钩子按自动重复连发
                # keydown，不去重就会一轮接一轮地重开脚本。
                if vk in self._hotkey_pressed:
                    return
                self._hotkey_pressed.add(vk)
                self._hotkey_run_script()
                return
            if vk == VK_F10:
                if vk in self._hotkey_pressed:
                    return
                self._hotkey_pressed.add(vk)
                self._hotkey_run_workflow()
                return
            if vk == VK_F7:
                # Switch on key-up so auto-repeat never follows us to the other desktop.
                self._hotkey_pressed.add(vk)
                return
            binding = self.hotkey_map.get(vk)
            if binding is None:
                return
            if vk in self._hotkey_pressed:
                return
            self._hotkey_pressed.add(vk)
            self._trigger_hotkey_script(binding)
        except Exception:
            self._append_log("热键回调异常：" + traceback.format_exc())

    @Slot(int)
    def _on_hotkey_released(self, vk: int) -> None:
        was_pressed = vk in self._hotkey_pressed
        self._hotkey_pressed.discard(vk)
        if vk == VK_F7 and was_pressed:
            self.desktopToggleRequested.emit()

    def toggle_coordinate_recording(self) -> None:
        self.coordinate_recorder.toggle()
        self.coordinateRecordingChanged.emit()

    def _capture_coordinate_hotkey(self) -> bool:
        recorder = self.coordinate_recorder
        if (not recorder.active or self.focus_guard.active or self._plugins_busy()
                or self._flash_relogin_blocked()):
            return False
        try:
            if not recorder.capture():
                return False
        except (CoordinateRecordingError, OSError) as exc:
            message = f'坐标记录失败：{exc}'
        else:
            self.coordinateRecordingChanged.emit()
            message = f'已保存第 {recorder.count} 个坐标到 {recorder.path.name}'
        self._append_log(message)
        self.statusChanged.emit(message)
        return True

    def _hotkey_run_script(self) -> None:
        self._save_current_script_for_run()
        if not self.start_script():
            self._append_log("F9：当前脚本没有可执行的内容。")

    def _hotkey_run_workflow(self) -> None:
        self._save_current_workflow_for_run()
        if not self.start_workflow(
            test_mode=False,
            include_global_modules=True,
            include_script_globals=bool(self.settings.get("partial_script_globals", True)),
        ):
            self._append_log("F10：当前工作流没有可执行的内容。")

    def _save_current_script_for_run(self) -> Path | None:
        session = self.script_session
        if session is None or session.path is None or session.uses_source_editor or not session.dirty:
            return None
        try:
            return self.save_script(session.path)
        except Exception as exc:
            self._append_log(f"保存脚本失败：{exc}")
            return None

    def _save_current_workflow_for_run(self) -> Path | None:
        session = self.workflow_session
        if session is None or session.path is None or session.is_python_source or not session.dirty:
            return None
        try:
            return self.save_workflow(session.path)
        except Exception as exc:
            self._append_log(f"保存工作流失败：{exc}")
            return None

    def _trigger_hotkey_script(self, binding: dict) -> None:
        if not binding.get("enabled", True):
            return
        if AppContext._weekly_active(self):
            self.statusChanged.emit('请先停止周成就挂机。')
            return
        if AppContext._rift_owns_input(self):
            self._append_log('次元裂隙正在运行，快捷键脚本未启动。')
            return
        with self._hotkey_lock:
            # 线程已经退出（刚跑完、还没走到收尾那段锁）时，_hotkey_active 里
            # 仍是上一轮的键；按它判「同一个键再按一次 = 取消」会对着一个已
            # 经不在跑的线程发停止，真正的这一轮反而不起。只看还活着的线程。
            alive = self._hotkey_thread is not None and self._hotkey_thread.is_alive()
            active = (self._hotkey_active or {}) if alive else {}
            if alive:
                if int(binding.get("vk") or 0) == int(active.get("vk") or 0):
                    self._stop_hotkey_script()
                else:
                    self._append_log(
                        f"快捷键 {binding.get('key', '?')} 触发被忽略：上一个快捷键脚本仍在执行。"
                    )
                return
            self._hotkey_active = dict(binding)
            self._hotkey_cancel.clear()
            self._hotkey_thread = threading.Thread(
                target=self._hotkey_script_worker, args=(dict(binding),),
                name="MacroFlowHotkeyScript", daemon=True,
            )
            self._hotkey_thread.start()

    def _hotkey_script_worker(self, binding: dict) -> None:
        key_name = str(binding.get("key", "?"))
        try:
            # 专注模式：主播放器那一轮在跑时锁已经在手上，这里再锁一次
            # 会在它收尾时把整个锁放掉（守卫是共享的），脚本剩下的步骤就
            # 裸奔了。只在这一轮由快捷键自己起的时候才接管输入锁。必须在
            # start_script 之前定：_run_job 在别的线程里马上进焦点。
            self.hotkey_playback.focus_enabled = (
                bool(self.settings.get("focus_mode_enabled", False))
                and not self.focus_guard.active
            )
            self._apply_background_policy()
            keep_display_awake()
            path = storage.resolve_path(str(binding.get("script", "")))
            if not path.is_file():
                self._append_log(f"快捷键 {key_name}：脚本文件不存在：{binding.get('script')}")
                return
            script = storage.load_script(path)
            if not script.actions:
                self._append_log(f"快捷键 {key_name}：脚本 {script.name} 没有动作，已跳过。")
                return
            self._append_log(
                f"快捷键 {key_name} 触发脚本：{script.name}（{len(script.actions)} 个动作，F12 可停止）"
            )
            # 录制时按到绑定键：输入锁钩子会把这次按键吞掉、不传给脚本
            # （filter_vks 里有它），脚本这边就该直接说明原因，别报「播放器忙」。
            if self.recording.running:
                self._append_log(f"快捷键 {key_name}：正在录制，本次未执行。")
                return
            # 上一次按同一个键取消、这次又按下去重新触发时，取消标记可能还
            # 停在置位状态：起跑前再看一眼，被取消过就不再开新一轮。
            if self._hotkey_cancel.is_set():
                self._append_log(f"快捷键脚本已取消：{key_name}")
                return
            if not self.hotkey_playback.start_script(
                script, repeats=1, hwnd=self.bound_hwnd,
                activate_target=bool(self.bound_hwnd), script_name=script.name,
            ):
                self._append_log(f"快捷键 {key_name}：播放器正忙，本次未执行。")
                return
            # succeeded() 会把「被 F12 停掉 / 被别的任务接管」也算成没跑完；
            # 只看 last_error 的话，按 F12 停止会打出「执行完成」。
            if self.hotkey_playback.succeeded():
                self._append_log(f"快捷键脚本执行完成：{script.name}")
            elif self.hotkey_playback.last_error:
                self._append_log(f"快捷键脚本执行失败：{key_name}：{self.hotkey_playback.last_error}")
            elif self._hotkey_cancel.is_set():
                self._append_log(f"快捷键脚本已停止：{key_name}")
            else:
                self._append_log(f"快捷键脚本未执行完：{key_name}：被其他任务接管。")
        except Exception as exc:
            self._append_log(f"快捷键脚本执行失败：{key_name}：{exc}")
        finally:
            allow_display_sleep()
            with self._hotkey_lock:
                # 只清自己这一轮留下的活动项：线程已在跑下一轮时，别把它的
                # 活动项一起抹掉（否则下一次按键既停不了也判不了重复）。
                if self._hotkey_thread is threading.current_thread():
                    self._hotkey_active = None
                    self._hotkey_thread = None
                # 取消标记只在起跑时清。这一轮是自己跑完的，标记还留着的
                # 话，别的任务收尾时读到的就是上一轮留下的「已取消」。
                if not self.hotkey_playback.running:
                    self._hotkey_cancel.clear()

    def _stop_hotkey_script(self) -> None:
        self._hotkey_cancel.set()
        self.hotkey_playback.stop(wait=False)
        self.hotkey_playback.set_script_scope(None, None)
        self.hotkey_playback.set_script_guards(None, None)

    def emergency_stop(self) -> None:
        from .module_recognition import cancel_recognition_test

        cancel_recognition_test()
        # 先停主播放器：两个播放器共用一份输入锁，主播放器收尾正在
        # _leave_focus 时，快捷键那一轮若先跑完，它的 _focus_holds_lock()
        # 会读到锁仍在手上，于是解掉主播放器的锁、再由主播放器收尾时
        # 找不到锁——脚本剩下的步骤在锁已经失效的状态下继续。
        self.stop(stop_rift_dispatch=True)
        self._stop_hotkey_script()
        if self.recording.running:
            self.stop_recording(discard_recent=False)
        self.statusChanged.emit("已发送停止指令")
        self._append_log("用户触发紧急停止。")

    # ---- interval plugins / disconnect monitor ------------------------
    @property
    def disconnect_enabled(self) -> bool:
        return bool(self.settings.get("disconnect_monitor_enabled", True))

    def set_disconnect_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.settings["disconnect_monitor_enabled"] = enabled
        self.save_settings()
        if enabled:
            self.disconnect_monitor.start()
            self._append_log(
                "战斗端断线检测已开启：每 5 秒检查战斗端，启动宽限 60 秒，"
                f"连续 {CONSECUTIVE_FAILURES} 次连接异常才结束战斗端。"
            )
        else:
            self.disconnect_monitor.stop()
            self._append_log("战斗端断线检测已关闭。")
        self.pluginsChanged.emit()

    def _recognize_plugin_condition(self, condition: dict) -> bool:
        # 定时插件的看护线程调用这里；读 happens-before 不了的界面字典不能裸取，
        # 否则换工作流的瞬间（字典正在被替换）会把整个看护线程带走。
        objects = getattr(self, "module_objects", None) or {}
        key = str(condition.get("module_key") or "")
        module = recognition_module_for_key(key, objects)
        player = getattr(self.playback, "player", None)
        return module_condition_matches(
            module,
            getattr(player, "_source_screen", None),
            getattr(player, "_target_screen", None),
        )

    def _on_confirmed_disconnect(self, reason: str) -> None:
        """战斗端确认断线：正在跑工作流时直接请求从第 1 行重跑。"""
        playback = getattr(self, "playback", None)
        if playback is None or playback.player.stop_event.is_set():
            return
        if getattr(playback, "workflow_id", None) is None:
            return
        if playback.request_workflow_replay(reason):
            self._append_log(f"断线检测：已请求从第 1 行重跑工作流（{reason}）")

    def _flash_relogin_blocked(self) -> bool:
        if (self.playback.running or self._pending_workflow_restart or self._adventure_start_lock.locked()
                or self.recovery.phase in _RECOVERY_PENDING_PHASES):
            return True
        owners = (self.adventure_plugin, getattr(self.playback, '_adventure_plugin', None))
        return any(plugin is not None and (plugin.running or plugin.owns_game_resources) for plugin in owners)

    def _weekly_other_busy(self) -> bool:
        """Read execution state only; called by the weekly background worker."""
        playback = getattr(self, 'playback', None)
        hotkey = getattr(self, '_hotkey_thread', None)
        if (AppContext._rift_owns_input(self)
                or getattr(playback, 'running', False) or getattr(playback, 'paused', False)
                or getattr(self, '_pending_workflow_restart', False)
                or getattr(getattr(self, 'recording', None), 'running', False)
                or getattr(self, '_plugin_round', False)
                or (getattr(self, '_adventure_start_lock', None) is not None
                    and self._adventure_start_lock.locked())
                or hotkey is not None and hotkey.is_alive()
                or getattr(getattr(self, 'recovery', None), 'phase', None) in _RECOVERY_PENDING_PHASES):
            return True
        owners = (getattr(self, 'adventure_plugin', None),
                  getattr(playback, '_adventure_plugin', None))
        return any(owner is not None and (owner.running or owner.owns_game_resources)
                   for owner in owners)

    def _weekly_active(self) -> bool:
        return bool(getattr(getattr(self, 'weekly_session', None), 'busy', False))

    def close_weekly_session(self) -> None:
        service = getattr(self, 'weekly_session', None)
        if service is not None:
            service.close()

    def _plugins_busy(self) -> bool:
        if AppContext._weekly_active(self):
            return True
        if self.playback.paused or self.recording.running or AppContext._rift_owns_input(self):
            return True
        # 独立插件轮次同样独占播放器；宿主边界通过 claim_hit 内联认领。
        if self.playback.running or self._plugin_round:
            return True
        thread = self._hotkey_thread
        return thread is not None and thread.is_alive()

    def _sweep_interval_plugins(self) -> None:
        """动作边界上的唤醒；定时插件自己那一轮不设边界停顿。

        重入时 _between_actions 会直接返回，这样插件动作里的每个边界都不会再
        白跑一遍识别。
        """
        if self._plugin_round:
            return
        playback = self.playback
        if (playback._between_actions_running
                and threading.current_thread() is playback._thread):
            hit = self.interval_plugins.claim_hit(hwnd=self.bound_hwnd)
            if hit is not None:
                playback.player.handle_guard_hit(hit)
        else:
            self.interval_plugins.wake()

    def _perform_plugin_actions(self, actions: list[dict], label: str) -> bool:
        payload = [dict(action) for action in actions if isinstance(action, dict)]
        if not payload:
            return False
        with self.playback._lock:
            if self.playback.running or self._plugin_round:
                return False
            # 插件这一轮不是工作流，但接管者可能还挂着上一轮工作流的回调（脚本或
            # 恢复跑完后、用户没再跑工作流）：不清掉的话，插件动作里的「重新执行
            # 工作流」会被当成已执行而把插件自己的这轮停掉。_workflow_run_options
            # 只在工作流真正起跑时写，用它判断这一轮到底是不是工作流。
            if not getattr(self, "_workflow_run_options", None):
                self.playback.set_restart_handler(None)
            # 插件动作一律不收专注锁：锁归这一轮脚本自己管，插件收尾时把锁放开，
            # 脚本剩下的延时/移动就裸奔到结束。
            # 插件自己那一轮跑完会影响这个开关（play_actions 会关掉它，收尾的
            # _leave_focus 也可能把它清掉），跑完要还原成用户真正的设置。
            focus_setting = bool(self.settings.get("focus_mode_enabled", False))
            self.playback.focus_enabled = False
            # 脚本作用域回调是 _play_script 挂的，属于宿主那一轮：插件块 play()
            # 时会重新进入它，把宿主的工作流行作用域注销掉，之后宿主脚本的全局
            # 模块就再也不会触发。插件块自己也要收掉它身上可能残留的旧回调。
            saved_scope = (getattr(self.playback, "_script_scope_enter", None),
                           getattr(self.playback, "_script_scope_exit", None))
            saved_guards = (getattr(self.playback, "_script_guard_service", None),
                            getattr(self.playback, "_script_trigger", None))
            self.playback.set_script_scope(None, None)
            self.playback.set_script_guards(None, None)
            self._plugin_round = True
            self._apply_background_policy()
            started = self.playback.play_actions(
                payload, label=label, hwnd=self.bound_hwnd, script_name=label,
            )
            if not started:
                self._plugin_round = False
                self.playback.focus_enabled = focus_setting
                self.playback.set_script_scope(*saved_scope)
                self.playback.set_script_guards(*saved_guards)
                return False
            worker = self.playback._thread
        # succeeded() 等收尾并看本轮自己的结果：wait() 返回 False（被杀掉/被
        # 别的任务接管）或本轮以「执行已停止」收尾都不能算成功，否则插件会按
        # 「成功」排到一整个间隔之后才再检查。
        try:
            return self.playback.succeeded()
        finally:
            with self.playback._lock:
                self._plugin_round = False
                if self.playback._thread is worker:
                    self.playback.focus_enabled = focus_setting
                    self.playback.set_script_scope(*saved_scope)
                    self.playback.set_script_guards(*saved_guards)

    # ---- recording ----------------------------------------------------
    @property
    def recording_mode(self) -> str:
        return self._recording_mode

    def start_recording(self, mode: str | None = None, *, insert: bool = False,
                        from_ui: bool = True, on_recorded: Any = None,
                        log_label: str = "已插入录制动作") -> bool:
        """Start recording; ``on_recorded`` folds the segment instead of replacing."""
        if AppContext._rift_owns_input(self):
            self.statusChanged.emit('请先停止次元裂隙自动跑图。')
            return False
        if self.recording.running:
            return True
        if AppContext.reject_pending_script_save(self):
            return False
        session = self.script_session
        if session is not None and session.uses_source_editor and on_recorded is None:
            self.statusChanged.emit("请先打开或新建动作脚本。")
            return False
        if (session is not None and session._source_buffer is not None and session._source_buffer.dirty
                and not session.is_python_logic_source):
            try:
                session.synchronize_source()
            except (OSError, SyntaxError, TypeError, ValueError) as exc:
                self.statusChanged.emit(f'请先修正脚本代码：{exc}')
                return False
        if self.playback.running:
            self.noticeRequested.emit("正在运行", "请先停止当前脚本或工作流。", 5000)
            return False
        if bool(self.settings.get("focus_mode_enabled", False)):
            # 专注模式只在执行时锁键鼠，录制期间没有任何地方会去锁；可「执行时
            # 锁定键鼠」勾着，用户多半以为编辑期也被锁住了，录出来的脚本就把
            # 切出去的那几下也记进去了。宁可拒绝，也不要录出废脚本。
            self.noticeRequested.emit(
                "专注模式已开启", "录制前请先在设置里取消「执行时锁定键鼠」。", 5000,
            )
            self._append_log("正在录制被拦下：专注模式（执行时锁定键鼠）已开启。")
            return False
        selected = str(mode or self._recording_mode)
        self._recording_mode = selected if selected in RECORDING_MODES else "auto"
        hwnd = self.bound_hwnd
        relative_requires_center_lock = bool(hwnd)
        if not hwnd and not from_ui:
            foreground = get_foreground_window_info()
            if foreground and not is_current_process_window(foreground.hwnd):
                hwnd = foreground.hwnd
                relative_requires_center_lock = True
        # 记下这次录制发生在哪块屏：执行时按它把坐标换算到当前屏幕，不记就
        # 永远按 1920×1080 缩放，换了分辨率或录在副屏上会整体偏位。
        self._recording_screen = get_monitor_rect_for_window(hwnd) or get_primary_screen_rect()
        try:
            if not force_english_input(hwnd):
                raise RuntimeError("无法切换到英语输入法，请确认系统已安装英语（美国）键盘。")
            self.recording.start(
                mode=self._recording_mode,
                target_hwnd=hwnd,
                target_relative_enabled=True,
                relative_requires_center_lock=relative_requires_center_lock,
                filter_vks=self.hotkey_filter_vks,
            )
        except Exception as exc:
            self.noticeRequested.emit("无法录制", str(exc), 5000)
            self._append_log(f"启动录制失败：{exc}")
            return False
        session = self.script_session
        self._recording_session = session
        self._pending_recorded = on_recorded
        self._pending_recorded_label = log_label
        self._record_replace = not insert
        if session is not None and not insert and on_recorded is None:
            # 只打检查点，不清空：整份录制在 stop_recording 里用录到的动作整体
            # 替换。清空后会立刻写回，一旦停止时一个动作都没录到（只按了 F8、
            # 输入法切换失败、原始输入注册失败），这里就是撤销不回来的丢失。
            session.checkpoint()
        self._recording_timer.start()
        self._sound("record_start")
        self._append_log(f"开始智能录制（{self._recording_mode}）；F8 停止。")
        self.statusChanged.emit("正在录制输入…")
        return True

    def _apply_recorded_screen(self) -> None:
        """把这次录制的屏幕尺寸写进脚本，执行时据此换算坐标。"""
        screen = self._recording_screen
        self._recording_screen = None
        session = self.script_session
        if screen is None or session is None or session.uses_source_editor:
            return
        session.script.settings = {**(session.script.settings or {}), "recorded_screen": dict(screen)}

    def stop_recording(self, *, discard_recent: bool = False,
                       sound: bool = True) -> dict[str, Any]:
        self._recording_timer.stop()
        self._sound("record_stop", sound)
        result = self.recording.stop()
        actions = [dict(action) for action in result.get("actions") or [] if isinstance(action, dict)]
        handler = self._pending_recorded
        self._pending_recorded = None
        recorded_session = self._recording_session
        self._recording_session = None
        label = self._pending_recorded_label or "已插入录制动作"
        # 屏幕尺寸在两条路径上都要落：折录的片段同样带着这次录制时的坐标。
        self._apply_recorded_screen()
        if handler is not None:
            if actions:
                ensure_action_ids(actions)
                try:
                    handler(actions)
                except Exception as exc:  # noqa: BLE001 - callback is UI code
                    self._append_log(f"{label}失败：{exc}")
                    self.noticeRequested.emit("录制结果处理失败", str(exc), 5000)
            else:
                self.noticeRequested.emit("没有录到内容", "本次录制没有录到任何键鼠操作。", 5000)
            self._append_log(f"{label}：共 {len(actions)} 步。")
            self.statusChanged.emit("就绪")
            return result
        session = self.script_session
        if session is not None and actions:
            # 录制中新建/打开了别的脚本，录到的按键属于上一个脚本，别写进这一份。
            if session is not recorded_session:
                self._append_log(f"录制期间切换了脚本，本次录到的 {len(actions)} 个动作已丢弃。")
                self.noticeRequested.emit(
                    "录制期间切换了脚本", "本次录制结果没有写入任何脚本。", 5000,
                )
            elif self._record_replace:
                session.replace_actions(actions)
            else:
                session.add_actions(actions)
            self.scriptChanged.emit()
        unsupported = list(result.get("unsupported_buttons") or [])
        if unsupported:
            self._append_log("已跳过无法回放的鼠标按键：" + "、".join(str(x) for x in unsupported))
        if actions:
            self._append_log(f"录制完成：{len(actions)} 个动作。")
        self.statusChanged.emit("就绪")
        return result

    def toggle_recording(self) -> bool:
        if self.recording.running:
            self.stop_recording(discard_recent=False)
            return False
        return self.start_recording(from_ui=False)

    def _tick_recording(self) -> None:
        if not self.recording.running:
            self._recording_timer.stop()
            return
        self.recording.tick()

    # ---- persistence --------------------------------------------------
    def _persist_reward_loop(self, enabled: bool) -> None:
        self.settings['reward_loop_enabled'] = bool(enabled)
        self.save_settings()

    def set_reward_selection(self, selection) -> None:
        self.reward_service.set_selection(selection)
        self.settings['reward_selection'] = self.reward_service.selection.copy()
        self.save_settings()

    def save_settings(self) -> None:
        self.playback.player.park_cursor_after_click = bool(self.settings.get('park_cursor_after_click', True))
        self.hotkey_playback.player.park_cursor_after_click = bool(self.settings.get('park_cursor_after_click', True))
        self.settings["bound_window"] = self.bound_window
        storage.save_app_settings(self.settings)

    def save_edited_modules(self, modules: dict) -> dict:
        self.module_objects = dict(modules)
        self.save_modules()
        return self.module_objects

    def save_modules(self) -> None:
        storage.save_module_objects(self.module_objects)
        self.module_objects = storage.load_module_objects()
        self._sync_module_keys()
        self.modulesChanged.emit()

    def reload_modules(self) -> None:
        self.module_objects = storage.load_module_objects()
        self._sync_module_keys()
        self.modulesChanged.emit()

    def _sync_module_keys(self) -> None:
        """把当前的模块键交给定时插件：条件模块被删掉后保存插件要报错。"""
        self.interval_plugins.module_keys = set(self.module_objects)
        # 模块刚改过：之前识别失败的插件下一拍就重试，不用空等一个间隔。
        self.interval_plugins.retry_after_errors()

    def _setup_library_refresh(self) -> None:
        self._library_workflow_updates = {}
        self._library_needs_scan = False
        self._library_refresh = LibraryRefresh(self._libraryRefreshed.emit, loader=discover_library,
                                               catalog_builder=autoroute_catalog)
        self._libraryRefreshed.connect(self._finish_library_refresh, Qt.ConnectionType.QueuedConnection)
        self._libraryRefreshStartFailed.connect(self._report_library_refresh_start_error,
                                               Qt.ConnectionType.QueuedConnection)
        self.destroyed.connect(self._library_refresh.close)

    @property
    def library_refresh_running(self) -> bool:
        return self._library_refresh.running or AppContext.script_save_running.fget(self)

    @property
    def library_refresh_cancelling(self) -> bool:
        preparation = getattr(self, '_reference_preparation', None)
        if preparation is not None and preparation.committing:
            return True
        if preparation is not None and preparation.running:
            return preparation.active.is_set() and (
                not self._library_refresh.running or self._library_refresh.cancelling)
        return self._library_refresh.cancelling

    def start_library_refresh(self) -> bool:
        if AppContext.script_save_running.fget(self):
            self.noticeRequested.emit('正在保存脚本，请等待或取消准备后刷新。', '脚本', 4500)
            return False
        try:
            started = self._library_refresh.start(AppContext._library_scan_settings(self))
        except Exception as exc:
            self.libraryRefreshChanged.emit()
            self.noticeRequested.emit(f'资料库刷新失败：{exc}', '资料库', 4500)
            return False
        if started:
            self._library_workflow_updates.clear()
            self.libraryRefreshChanged.emit()
        return started

    def cancel_library_refresh(self) -> bool:
        preparation = getattr(self, "_reference_preparation", None)
        cancelled_save = preparation.cancel() if preparation is not None else False
        cancelled = self._library_refresh.cancel() or cancelled_save
        if cancelled:
            self.libraryRefreshChanged.emit()
        return cancelled

    @Slot(object, object, str)
    def _finish_library_refresh(self, token, snapshot, error) -> None:
        refresh = self._library_refresh
        if refresh.active is not token:
            return
        settings = AppContext._library_scan_settings(self)
        if refresh.needs_settings(settings):
            self._library_workflow_updates.clear()
            self._library_needs_scan = True
            refresh.request(settings)
        result = refresh.finish(token, snapshot, error)
        if result is None:
            return
        if (not AppContext.script_save_committing.fget(self)
                and not result.discarded and not result.cancelled and not result.error):
            items = result.snapshot.items
            updates = self._library_workflow_updates
            if updates:
                items = [item for item in items if item.path not in updates] + list(updates.values())
            if result.full_scan:
                self._library_needs_scan = False
            self.library, self.autoroute_catalog = items, result.snapshot.catalog
            self.libraryChanged.emit()
        if not refresh.running and not self._library_needs_scan:
            self._library_workflow_updates.clear()
        self.libraryRefreshChanged.emit()
        if result.discarded:
            return
        if result.cancelled or result.error or not result.required:
            message = ('资料库刷新已取消。' if result.cancelled else
                       f'资料库索引刷新失败：{result.error}；已保存的文件不受影响。' if result.error else '脚本库刷新完成。')
            self.noticeRequested.emit(message, '资料库', 4500)

    def _invalidate_library_refresh(self) -> None:
        if (preparation := getattr(self, "_reference_preparation", None)) is not None:
            preparation.invalidate()
        self._library_refresh.invalidate()
        if self._library_refresh.running:
            self.libraryRefreshChanged.emit()

    def _library_scan_settings(self) -> dict:
        # These are the only settings read by discovery/category classification.
        # Opening a saved document changes last paths, not scan identity.
        return {key: self.settings.get(key) for _, key, _ in storage.SCRIPT_CATEGORY_DIRS}

    def _request_library_rebuild(self, *, catalog_only=False) -> None:
        if not catalog_only:
            self._library_workflow_updates.clear()
        catalog_only = catalog_only and not self._library_needs_scan
        if not catalog_only:
            self._library_needs_scan = True
        try:
            self._library_refresh.request(AppContext._library_scan_settings(self),
                                          items=self.library if catalog_only else None)
        except Exception as exc:
            # Save handlers report their real persistence success before this
            # queued error is shown; an immediate error would be overwritten.
            self._libraryRefreshStartFailed.emit(str(exc) or type(exc).__name__)
        self.libraryRefreshChanged.emit()

    @Slot(str)
    def _report_library_refresh_start_error(self, error: str) -> None:
        if not self._library_refresh.closed:
            self.noticeRequested.emit(
                f'资料库索引启动失败：{error}；已保存的文件不受影响。', '资料库', 4500)

    def refresh_library(self, *, workflow_path: Path | None = None) -> None:
        if (preparation := getattr(self, "_reference_preparation", None)) is not None and preparation.active is not None:
            preparation.invalidate()
        if workflow_path is None:
            AppContext._request_library_rebuild(self)
        else:
            path = storage.resolve_path(workflow_path)
            entry = LibraryItem(
                kind="workflow", path=path, name=path.stem,
                category=storage.script_category_from_dir(path, self.settings),
                detail=str(path.parent.relative_to(storage.BASE_DIR))
                if path.is_relative_to(storage.BASE_DIR) else str(path.parent),
            )
            # Autoroute catalogs index scripts only. Workflow metadata can be
            # updated exactly without any source parsing or background scan.
            self.library = [item for item in self.library if item.path != path] + [entry]
            if self._library_refresh.running or self._library_needs_scan:
                self._library_workflow_updates[path] = entry
            self.libraryChanged.emit()

    # ---- window -------------------------------------------------------
    @property
    def bound_hwnd(self) -> int | None:
        if not isinstance(self.bound_window, dict):
            return None
        try:
            value = int(self.bound_window.get("hwnd") or 0)
        except (TypeError, ValueError):
            return None
        return value or None

    @property
    def bound_title(self) -> str:
        if not isinstance(self.bound_window, dict):
            return "未绑定窗口"
        return str(self.bound_window.get("title") or self.bound_window.get("class_name") or "已绑定窗口")

    def bind_window(self, info: dict[str, Any] | None) -> None:
        self.bound_window = dict(info) if isinstance(info, dict) else None
        self.save_settings()
        self.bindingChanged.emit()
        self.statusChanged.emit(
            f"已绑定 {self.bound_title}" if self.bound_window else "已取消窗口绑定"
        )

    # ---- documents ----------------------------------------------------
    def _discard_pending_recording(self) -> None:
        """换文档时录制还在跑：这一轮的检查点和选区都属于旧文档，先收掉。

        不停止的话，之后 F8 会把这一轮的键鼠塞进新文档，而且旧文档的
        检查点会撤销到新文档上。
        """
        recording = getattr(self, "recording", None)
        if recording is not None and recording.running:
            try:
                self.stop_recording(sound=False)
                self._append_log("切换文档，已结束本次录制。")
            except Exception:
                self._append_log("切换文档时结束录制失败：" + traceback.format_exc())
        # 脚本级的检测器/触发条件都注册在共享守卫上、带的是旧文档的行号：
        # 换到新文档后若不撤，那一轮执行里按行号匹配的就是另一个脚本。
        # 顺带把暂停标记复位：上一轮停/暂停时它可能还被置着，新的这一轮
        # 会整场不轮询守卫。
        guard_service = getattr(self, "guard_service", None)
        if guard_service is not None:
            try:
                guard_service.clear()
                guard_service.paused = False
            except Exception:
                self._append_log("切换文档时清理检测配置失败：" + traceback.format_exc())

    def open_script(self, path: str | Path) -> ScriptSession:
        if AppContext.reject_pending_script_save(self):
            raise ValueError('正在保存脚本，请等待完成或取消准备后切换文档。')
        self._discard_pending_recording()
        editor = AppContext._find_script_editor(self, path)
        session = editor.session if editor is not None else ScriptSession.load(path)
        self._set_loaded_script_category(session)
        self.script_session = session
        # 换掉当前文档就得把它那份草稿一起丢掉：草稿优先于 last_script_path，
        # 留着的话下次启动会把关掉的旧脚本又打开一遍。
        self.settings.pop("editor_draft", None)
        self.settings["last_script_path"] = storage.display_path(session.path)
        self.save_settings()
        self.scriptChanged.emit()
        return session

    def _set_loaded_script_category(self, session: ScriptSession) -> None:
        if session.path.suffix.casefold() == ".json":
            session.script.settings["category"] = script_session_category(session, self.settings)

    def new_script(self, name: str = "未命名脚本", *, script_type: str = "") -> ScriptSession:
        if AppContext.reject_pending_script_save(self):
            raise ValueError('正在保存脚本，请等待完成或取消准备后切换文档。')
        if script_type and script_type not in SCRIPT_TYPE_LABELS:
            raise ValueError("未知脚本类型")
        self._discard_pending_recording()
        self.script_session = ScriptSession.new(name)
        if script_type:
            self.script_session.script.settings["category"] = script_type
        self.settings.pop("editor_draft", None)
        self.save_settings()
        self.scriptChanged.emit()
        return self.script_session

    def open_workflow(self, path: str | Path) -> WorkflowSession:
        if AppContext.reject_pending_script_save(self):
            raise ValueError('正在保存脚本，请等待完成或取消准备后切换文档。')
        self._discard_pending_recording()
        session = WorkflowSession.load(path)
        AppContext._cancel_python_workflow_build(self)
        self._workflow_run_options = {}
        self._pending_workflow_restart = 0
        self._pending_workflow_restart_action = {}
        self.recovery.cancel()
        self.workflow_session = session
        self.settings.pop("workflow_draft", None)
        self.settings["workflow_path"] = storage.display_path(session.path)
        self.save_settings()
        self.workflowChanged.emit()
        return session

    def new_workflow(self, name: str = "未命名工作流") -> WorkflowSession:
        if AppContext.reject_pending_script_save(self):
            raise ValueError('正在保存脚本，请等待完成或取消准备后切换文档。')
        self._discard_pending_recording()
        AppContext._cancel_python_workflow_build(self)
        self._workflow_run_options = {}
        self._pending_workflow_restart = 0
        self._pending_workflow_restart_action = {}
        self.recovery.cancel()
        self.workflow_session = WorkflowSession.new(name)
        self.settings.pop("workflow_draft", None)
        self.save_settings()
        self.workflowChanged.emit()
        return self.workflow_session

    def reject_pending_script_save(self):
        if not AppContext.script_save_running.fget(self):
            return False
        self.noticeRequested.emit(
            '正在提交脚本引用，请等待完成。' if AppContext.script_save_committing.fget(self)
            else '已有保存正在准备中，请等待或取消。', '脚本', 4500)
        return True

    def reject_script_reference_commit(self):
        if not AppContext.script_save_committing.fget(self):
            return False
        self.noticeRequested.emit('正在提交脚本引用，请等待完成后操作。', '脚本', 4500)
        return True

    @property
    def script_save_running(self):
        preparation = getattr(self, '_reference_preparation', None)
        return preparation is not None and preparation.running

    def request_save_script(self, path=None, *, document=None, completed, failed, receiver=None):
        """Return True only for an already completed save; None means pending."""
        from copy import deepcopy
        from macroflow.services.script_reference_prepare import ReferencePreparation, prepare_reference_remap
        session = document if document is not None else self.script_session
        if self._library_refresh.closed:
            return False
        if AppContext.reject_pending_script_save(self):
            return False
        if session is None:
            failed(ValueError('没有正在编辑的脚本'))
            return False
        try:
            if self.recording.running:
                raise ValueError('正在录制，请先停止录制（F8）再保存脚本。')
            if (session.path is not None and session.path.suffix.casefold() == '.json'
                    and session._source_buffer is not None):
                session.source_buffer
                if session._source_buffer.dirty:
                    session.synchronize_source()
            if session.pending_move is not None:
                source, target = session.pending_move
            elif session.path is not None and session.path.suffix.casefold() == '.json':
                target, source = script_document_target(
                    session, path, settings=self.settings, separate_document=document is not None)
            else:
                source = None
            if source is None:
                saved = self.save_script(path, document=document)
                completed(saved)
                return True
            source, target = Path(source), Path(target)
            if (preparation := getattr(self, '_reference_preparation', None)) is None:
                preparation = self._reference_preparation = ReferencePreparation(self._referencePrepared.emit)
                self._referencePrepared.connect(self._finish_reference_preparation, Qt.ConnectionType.QueuedConnection)
                self._referenceCommitStep.connect(self._commit_reference_step, Qt.ConnectionType.QueuedConnection)
                self.destroyed.connect(preparation.close)
            settings = deepcopy(self.settings)
            updates = dict(self._library_workflow_updates)
            workflow_path = self.workflow_session.path if self.workflow_session is not None else None
            request = dict(session=session, draft=deepcopy(session.to_draft()), path=path, document=document,
                           source=source, target=target, settings=settings,
                           workflow=self.workflow_session, generation=preparation.generation,
                           current=self.script_session, completed=completed, failed=failed, receiver=receiver)
            def prepare(cancelled):
                library = discover_library(settings, studio_scripts=True, cancelled=cancelled)
                library = [item for item in library if item.path not in updates] + list(updates.values())
                return prepare_reference_remap(source, target, library, workflow_path, cancelled=cancelled)
            if not preparation.start(request, prepare):
                return False
        except Exception as exc:
            failed(exc)
            return False
        self.libraryRefreshChanged.emit()
        self.noticeRequested.emit('正在准备脚本路径引用，可取消；完成前保留当前文档。', '脚本', 6000)
        return None

    @Slot(object, object, object)
    def _finish_reference_preparation(self, token, plan, error):
        preparation = self._reference_preparation
        request = preparation.finish(token)
        if request is None:
            return
        if preparation.committing:
            state = self._reference_commit
            state['edits'] = iter(plan or ())
            state['error'] = error
            state['done'], state['total'] = 0, len(plan or ())
            self._referenceCommitStep.emit()
            return
        session = request['session']
        receiver = request['receiver']
        if isinstance(receiver, QObject):
            from shiboken6 import isValid
            if not isValid(receiver):
                self.libraryRefreshChanged.emit()
                return
        if token.is_set():
            self.noticeRequested.emit('脚本保存已取消，尚未写入。', '脚本', 4500)
            self.scriptSaveFinished.emit(False, '脚本保存已取消，尚未写入。', 'info')
            self.libraryRefreshChanged.emit()
            return
        index_invalidated = False
        try:
            if (preparation.generation != request['generation']
                    or self.script_session is not request['current']
                    or self.workflow_session is not request['workflow']
                    or self.settings != request['settings']
                    or session.to_draft() != request['draft']):
                raise ValueError('文档或资料库已变化，保存已终止，请重新保存。')
            if session.pending_move is not None:
                source, target = session.pending_move
            else:
                target, source = script_document_target(
                    session, request['path'], settings=self.settings,
                    separate_document=request['document'] is not None)
            if (source, target) != (request['source'], request['target']):
                raise ValueError('保存位置已变化，保存已终止，请重新保存。')
            # Save only as far as the original move boundary. Each reference
            # write then runs in a separate queued owner invocation.
            AppContext._invalidate_library_refresh(self)
            index_invalidated = True
            self._library_refresh.cancel()
            self._library_needs_scan = True
            steps = script_save_steps(
                session, request['path'], current_document=session is self.script_session,
                separate_document=request['document'] is not None, settings=self.settings, library=self.library,
                source_changed=self.scriptChanged.emit, persist_settings=self.save_settings,
                refresh_library=self.refresh_library)
            moving_session = next(steps)
            if moving_session.pending_move != (request['source'], request['target']):
                steps.close()
                self.refresh_library()
                raise ValueError('已保存到新位置，但目标已变化；保留旧脚本，请再次保存重试。')
            preparation.committing = True
            self._reference_commit = dict(request=request, steps=steps, session=moving_session,
                                          edits=iter(plan or ()), error=error, done=0, total=len(plan or ()))
            self.libraryRefreshChanged.emit()
            self.noticeRequested.emit('正在提交脚本引用，请等待完成；此阶段不可取消。', '脚本', 6000)
            self._referenceCommitStep.emit()
            return
        except StopIteration as done:
            self.scriptSaveFinished.emit(True, '脚本已保存。', 'success')
            request['completed'](done.value)
        except Exception as exc:
            if index_invalidated:
                self.refresh_library()
            self.scriptSaveFinished.emit(False, str(exc), 'error')
            request['failed'](exc)
        self.libraryRefreshChanged.emit()

    @property
    def script_save_committing(self):
        preparation = getattr(self, '_reference_preparation', None)
        return preparation is not None and preparation.committing

    @Slot()
    def _commit_reference_step(self):
        preparation = self._reference_preparation
        if preparation.closed or not preparation.committing:
            return
        from macroflow.services.script_reference_prepare import apply_reference_edit
        state = self._reference_commit
        request, session = state['request'], state['session']
        error, saved = None, None
        try:
            if state['error'] is not None:
                raise state['error']
            edit = next(state['edits'], None)
            if edit is not None:
                apply_reference_edit(edit, request['source'], request['target'])
                state['done'] += 1
                self.statusChanged.emit(f"正在迁移脚本引用 {state['done']}/{state['total']}")
                self._referenceCommitStep.emit()
                return
            # All planned document writes are complete. Finish the original
            # module/editor/settings/source-delete ordering on owner.
            self._prepared_reference_remap = (), None
            try:
                self._finish_script_move(session)
            finally:
                del self._prepared_reference_remap
            try:
                moving_session = next(state['steps'])
            except StopIteration as done:
                saved = done.value
            else:
                # One user save can finish an earlier partial move, then move
                # its newly edited document. This is a real next transaction,
                # not a retry of invalidated preparation.
                from copy import deepcopy
                from macroflow.services.script_reference_prepare import prepare_reference_remap
                source, target = moving_session.pending_move
                state['session'] = moving_session
                request['source'], request['target'] = source, target
                settings = deepcopy(self.settings)
                updates = dict(self._library_workflow_updates)
                workflow_path = self.workflow_session.path if self.workflow_session is not None else None
                def prepare(cancelled):
                    library = discover_library(settings, studio_scripts=True, cancelled=cancelled)
                    library = [item for item in library if item.path not in updates] + list(updates.values())
                    return prepare_reference_remap(source, target, library, workflow_path, cancelled=cancelled)
                preparation.start(request, prepare)
                return
        except Exception as exc:
            error = ValueError(
                f"已保存到新位置，保留旧脚本 {request['source']}，可再次保存重试：{exc}")
            self.refresh_library()
        state['steps'].close()
        preparation.committing = False
        del self._reference_commit
        self.libraryRefreshChanged.emit()
        receiver = request['receiver']
        if isinstance(receiver, QObject):
            from shiboken6 import isValid
            if not isValid(receiver):
                return
        if error is not None:
            self.statusChanged.emit('脚本引用提交未完成，可再次保存重试。')
            self.scriptSaveFinished.emit(False, str(error), 'error')
            request['failed'](error)
        else:
            self.statusChanged.emit('脚本已保存。')
            self.scriptSaveFinished.emit(True, '脚本已保存。', 'success')
            request['completed'](saved)

    def save_script(self, path: str | Path | None = None, *, document: ScriptSession | None = None) -> Path:
        session = document if document is not None else self.script_session
        if AppContext.script_save_running.fget(self):
            raise ValueError('正在提交脚本引用，请等待完成后保存。'
                             if AppContext.script_save_committing.fget(self)
                             else '正在准备脚本路径引用，请等待或取消后保存。')
        if session is None:
            raise ValueError("没有正在编辑的脚本")
        if self.recording.running:
            raise ValueError("正在录制，请先停止录制（F8）再保存脚本。")
        # Same-path source saves may skip catalog refresh, but can change its
        # validity/category. Never publish a scan that began before this write.
        AppContext._invalidate_library_refresh(self)
        refreshed = False

        def refresh_library():
            nonlocal refreshed
            self.refresh_library()
            refreshed = True

        saved = save_script_document(
            session, path, current_document=session is self.script_session,
            separate_document=document is not None, settings=self.settings, library=self.library,
            source_changed=lambda: self.scriptChanged.emit(), persist_settings=self.save_settings,
            refresh_library=refresh_library, finish_move=lambda value: self._finish_script_move(value),
        )
        if (not refreshed and saved.resolve().is_relative_to(
                (storage.SCRIPTS_DIR / '自动跑图' / '原生').resolve())):
            AppContext._request_library_rebuild(self, catalog_only=True)
        return saved

    def _finish_script_move(self, session: ScriptSession) -> None:
        finish_script_move(session, remap=self._remap_moved_script,
                           persist_settings=self.save_settings, refresh_library=self.refresh_library)

    def _remap_moved_script(self, source: Path, saved: Path) -> None:
        library = self.library
        prepared = getattr(self, "_prepared_reference_remap", None)
        if prepared is None and (self._library_refresh.running or self._library_needs_scan):
            # Reference migration is a synchronous disk transaction. A previous
            # submit may not yet be in the published picker snapshot; enumerate
            # current documents here rather than silently leaving stale links.
            library = discover_library(self.settings, studio_scripts=True)
            updates = self._library_workflow_updates
            library = [item for item in library if item.path not in updates] + list(updates.values())

        def hotkeys_updated(updated):
            self.set_hotkey_bindings(self.hotkey_bindings)
            self._append_log(f"已更新 {updated} 个指向新脚本路径的快捷键。")

        disk_options = {}
        if prepared is not None:
            from macroflow.services.script_reference_prepare import apply_reference_remap
            plan, error = prepared
            def apply(source, saved, library, workflow_path):
                if error is not None:
                    raise error
                return apply_reference_remap(plan, source, saved)
            disk_options['disk_remap'] = apply

        remap_document_references(
            source, saved, workflow=self.workflow_session, library=library,
            modules=self.module_objects,
            sessions=[self.script_session, *(window.session for window in getattr(self, '_script_editor_windows', []))],
            hotkey_bindings=self.hotkey_bindings, settings=self.settings,
            modules_changed=lambda: self.modulesChanged.emit(), hotkeys_updated=hotkeys_updated,
            workflow_changed=lambda: self.workflowChanged.emit(),
            **disk_options,
        )

    def save_workflow(self, path: str | Path | None = None) -> Path:
        if AppContext.reject_script_reference_commit(self):
            raise ValueError('正在提交脚本引用，请等待完成后保存。')
        if (preparation := getattr(self, "_reference_preparation", None)) is not None:
            preparation.invalidate()
        session = self.workflow_session
        if session is None:
            raise ValueError("没有正在编辑的工作流")
        if session.is_python_source:
            raise ValueError("请在 Python 源文件中修改工作流。")
        return save_workflow_document(
            session, path, settings=self.settings, library=self.library,
            persist_settings=self.save_settings, workflow_changed=self.workflowChanged.emit,
            refresh_library=self.refresh_library, log=self._append_log,
        )

    # ---- execution ----------------------------------------------------
    def start_script(self, *, start_index: int = 0, single_action: bool = False,
                     segment: tuple[int, int] | None = None,
                     segment_repeats: int = 1,
                     repeats: int | None = None,
                     start_action_id: str | None = None) -> bool:
        if AppContext.script_save_running.fget(self):
            self.statusChanged.emit(
                '正在提交脚本引用，请等待完成后执行。' if AppContext.script_save_committing.fget(self)
                else '正在准备脚本保存，请等待或取消后执行。')
            return False
        session = self.script_session
        if session is None:
            self.statusChanged.emit("请先打开或新建脚本")
            return False
        if isinstance(session, ScriptSession) and session._source_buffer is not None and session._source_buffer.dirty:
            try:
                if session.is_python_logic_source:
                    self.save_script()
                    self.scriptChanged.emit()
                else:
                    session.synchronize_source()
            except (OSError, SyntaxError, ValueError) as exc:
                self.statusChanged.emit(f"无法加载脚本：{exc}")
                return False
        if (session.is_text_source and start_action_id is None
                and not (session._source_buffer is not None and session._source_buffer.dirty)):
            return self.run_referenced_script(
                session.path, 1 if repeats is None else repeats,
                include_global_modules=self.script_globals_enabled,
            )
        if isinstance(session, ScriptSession):
            try:
                if session.is_python_logic_source and session.dirty:
                    self.save_script(session.path)
                    self.scriptChanged.emit()
                elif session.refresh_python_source():
                    self.scriptChanged.emit()
            except (OSError, SyntaxError, ValueError) as exc:
                self.statusChanged.emit(f"无法加载脚本：{exc}")
                return False
        if start_action_id is not None:
            row = next((i for i, action in enumerate(session.actions)
                        if action.get("action_id") == start_action_id), None)
            if row is None or self.script_session is not session or session.is_text_source:
                self.statusChanged.emit("脚本动作已变化，请重新选择要执行的行。")
                return False
            start_index = row
        errors = session.validation_errors()
        if errors:
            self.statusChanged.emit(errors[0])
            return False
        repeat_count = max(1, int(repeats)) if repeats is not None else 1
        return self._play_script(
            session.script,
            repeats=repeat_count,
            start_index=start_index,
            single_action=single_action,
            segment=segment,
            segment_repeats=segment_repeats,
            include_global_modules=self.script_globals_enabled,
        )

    def run_referenced_script(self, reference: str | Path, repeats: int = 1, *,
                              include_global_modules: bool = True) -> bool:
        if AppContext.script_save_running.fget(self):
            self.statusChanged.emit(
                '正在提交脚本引用，请等待完成后执行。' if AppContext.script_save_committing.fget(self)
                else '正在准备脚本保存，请等待或取消后执行。')
            return False
        """Run a referenced script on its own (context-menu entry of script_ref)."""
        raw = str(reference or "").strip()
        try:
            script_path = storage.resolve_path(raw)
        except (OSError, ValueError) as exc:
            self.statusChanged.emit(f"脚本不存在：{raw}")
            self._append_log(f"无法解析引用脚本：{exc}")
            return False
        if not script_path.is_file():
            self.statusChanged.emit(f"脚本不存在：{raw}")
            return False
        try:
            script = storage.load_script(script_path)
        except Exception as exc:  # noqa: BLE001 - user file may be broken
            self.statusChanged.emit(f"无法加载脚本：{exc}")
            self._append_log(f"引用脚本解析失败：{script_path}：{exc}")
            return False
        if self.playback.running or self.recording.running:
            self.statusChanged.emit("已有脚本或工作流正在执行。")
            return False
        if not script.actions and not (script.settings.get("trigger") or {}).get("template"):
            self.statusChanged.emit(f"脚本 {script.name} 没有动作，无法执行。")
            return False
        return self._play_script(script, repeats=max(1, int(repeats)),
                                 include_global_modules=include_global_modules)

    def _find_script_editor(self, reference: str | Path):
        path = storage.resolve_path(reference)
        return next((window for window in getattr(self, '_script_editor_windows', [])
                     if window.session.path is not None and window.session.path.resolve() == path), None)

    def script_editor_window(self, session: ScriptSession, parent=None):
        """Keep one editor and one source buffer for each open session."""
        from .script_editor_window import ScriptEditorWindow

        if not hasattr(self, '_script_editor_windows'):
            self._script_editor_windows = []
        window = next((window for window in self._script_editor_windows if window.session is session), None)
        if window is None:
            window = ScriptEditorWindow(self, session, parent)
            self._script_editor_windows.append(window)
        return window

    def close_script_editors(self) -> bool:
        return all(window.close() for window in getattr(self, '_script_editor_windows', []))

    def script_editor_for_reference(self, reference: str | Path, parent=None):
        raw = str(reference or "").strip()
        try:
            script_path = storage.resolve_path(raw)
        except (OSError, ValueError) as exc:
            raise ValueError(f"引用脚本无效：{raw}") from exc
        if not script_path.is_file():
            raise ValueError(f"引用脚本不存在：{raw}")
        window = self._find_script_editor(script_path)
        if window is None:
            active = self.script_session
            session = (active if active is not None and active.path == script_path
                       else ScriptSession.load(script_path))
            window = self.script_editor_window(session, parent)
        window.refresh()
        return window

    def edit_script_properties(self, reference: str | Path, parent=None) -> None:
        window = AppContext.script_editor_for_reference(self, reference, parent)
        window.open_properties()

    def open_script_in_new_window(self, reference: str | Path, parent=None) -> None:
        """Open source in this process without replacing the active workflow."""
        window = AppContext.script_editor_for_reference(self, reference, parent)
        if window.isMinimized():
            window.showNormal()
        else:
            window.show()
        window.raise_()
        window.activateWindow()
        self._append_log(f"已在新窗口打开引用的脚本：{window.session.path}")

    def run_external_plugin(self, reference: str | Path, label: str) -> bool:
        """Run a standalone script plugin with the open workflow's global modules."""
        workflow = self.workflow_session.workflow if self.workflow_session is not None else None

        @contextmanager
        def guard_scope():
            playback = self.playback
            service = self.guard_service
            previous_guards = service.guards[:]
            previous_paused = service.paused
            previous_poll = getattr(playback, '_guard_poll_impl', None)
            previous_pause_hook = getattr(playback, '_guard_paused_impl', None)
            previous_player_poll = playback.player.on_guard_poll
            try:
                service.clear_source('workflow')
                service.register_workflow(workflow)
                playback.set_guard_poll(service.poll, lambda value: setattr(service, 'paused', value))
                service.paused = playback.paused
                yield
            finally:
                playback.set_guard_poll(previous_poll, previous_pause_hook)
                playback.player.on_guard_poll = previous_player_poll
                service.guards[:] = previous_guards
                service.paused = previous_paused

        self._apply_background_policy()
        return self.playback.play_actions(
            [{'type': 'python_script', 'path': str(reference)}], label=label,
            guard_scope=guard_scope if self.script_globals_enabled and workflow is not None else None,
        )

    def _play_script(self, script, *, repeats: int, start_index: int = 0,
                     single_action: bool = False,
                     segment: tuple[int, int] | None = None,
                     segment_repeats: int = 1,
                     include_global_modules: bool = True) -> bool:
        if self.playback.running or self.recording.running:
            self.statusChanged.emit("已有脚本或工作流正在执行。")
            return False
        if AppContext._weekly_active(self):
            self.statusChanged.emit('请先停止周成就挂机。')
            return False
        if AppContext._rift_owns_input(self):
            self.statusChanged.emit('请先停止次元裂隙自动跑图。')
            return False
        if self.recovery.phase in _RECOVERY_PENDING_PHASES:
            self.statusChanged.emit("工作流正在恢复，按 F12 可取消")
            return False
        self.playback.focus_enabled = bool(self.settings.get("focus_mode_enabled", False))
        self._apply_background_policy()
        # 跑脚本时「重新执行工作流」没有可跳转的工作流，明确报出来；否则上一个工作流
        # 结束没清掉的接管者会把这个动作吞掉，日志里一句都没有。
        self.playback.set_restart_handler(None)
        enabled, signature, activation_interval_ms = activation_settings(script.settings)
        activation_process_name = (signature or {}).get("process_name", "")
        activation_hwnd = None
        activation_prepared = False
        activation_prepared_at = None
        if (enabled and not player_no_focus(self.playback.player)
                and not is_private_execution(self.playback.player, self.bound_hwnd)):
            try:
                activation_hwnd = resolve_activation_hwnd(script.settings)
            except RuntimeError as exc:
                self.statusChanged.emit(str(exc))
                self._append_log(str(exc))
                return False
            activation_prepared, notice = prepare_activation(activation_hwnd, activation_process_name)
            activation_prepared_at = time.perf_counter() if activation_prepared else None
            if notice:
                self._append_log(notice)
        if include_global_modules:
            trigger = script.settings.get("trigger") if isinstance(script.settings, dict) else None
            self.playback.set_script_scope(
                lambda actions, origin_row=0, last_row=None: self.guard_service.register_actions(
                    actions, start_row=origin_row, end_row=last_row,
                ),
                self.guard_service.clear_keys,
            )
            self.playback.set_script_guards(self.guard_service, trigger)
            self.playback.set_guard_poll(
                self.guard_service.poll,
                lambda value: setattr(self.guard_service, "paused", bool(value)),
            )
        else:
            self.playback.set_script_scope(None, None)
            self.playback.set_script_guards(None, None)
            self.playback.set_guard_poll(None)
        self._apply_execution_resolution()
        started = self.playback.start_script(
            script,
            repeats=max(1, int(repeats)),
            hwnd=self.bound_hwnd,
            activate_target=bool(self.settings.get("activate_target_enabled", True)),
            script_name=script.name,
            start_index=start_index,
            single_action=single_action,
            segment=segment,
            segment_repeats=max(1, int(segment_repeats)),
            activation_hwnd=activation_hwnd,
            activation_prepared=activation_prepared,
            activation_interval_ms=activation_interval_ms,
            activation_prepared_at=activation_prepared_at,
            activation_process_name=activation_process_name,
            enable_script_globals=include_global_modules,
        )
        if started:
            self._sound("run_start")
            # 这一轮能跑起来才装定时插件：播放器忙拒绝时插件保持待命，否则
            # 它的倒计时会从被拒的那一刻重新开始，等于白等一个周期。
            self.interval_plugins.arm_all()
        return started

    @property
    def python_workflow_building(self) -> bool:
        build = getattr(self, '_python_workflow_build', None)
        return build is not None and build.running

    def _cancel_python_workflow_build(self) -> bool:
        build = getattr(self, '_python_workflow_build', None)
        return build.cancel() if build is not None else False

    def _start_python_workflow(self, session: WorkflowSession, generation: int, options: dict) -> bool:
        try:
            self._python_workflow_build.start(session, generation, options)
        except RuntimeError as exc:
            detail = f'无法生成 工作流：{exc}'
            self.statusChanged.emit(detail)
            self._append_log(detail)
            return False
        self.statusChanged.emit('正在生成 工作流 · F12 取消')
        self.pythonWorkflowBuildChanged.emit()
        return True

    @Slot(object, object, int, dict, object, str)
    def _finish_python_workflow(self, stop, session, generation, options, workflow, error) -> None:
        result = self._python_workflow_build.finish(
            stop, session, generation, options, workflow, error,
            current_session=self.workflow_session, current_generation=self.playback.stop_generation,
        )
        if result is None:
            return
        try:
            if result.cancelled:
                return
            if result.refresh_preview:
                session.workflow = result.workflow
                self.workflowChanged.emit()
            if result.error:
                self.statusChanged.emit(result.error)
                self._append_log(result.error)
                return
            self.start_workflow(**result.options, restart_generation=generation,
                                _python_definition=result.workflow)
        finally:
            self.pythonWorkflowBuildChanged.emit()

    def start_workflow(self, *, start_index: int = 0,
                       start_step_id: str | None = None,
                       single_step: bool = False,
                       run_start_row: bool = False,
                       segment: tuple[int, int] | None = None,
                       segment_repeats: int = 1,
                       test_mode: bool = False,
                       include_global_modules: bool = True,
                       include_script_globals: bool = True,
                       restart_generation: int | None = None,
                       restart_reason: str | None = None,
                       _python_definition: Workflow | None = None) -> bool:
        if AppContext.script_save_running.fget(self):
            self.statusChanged.emit(
                '正在提交脚本引用，请等待完成后执行。' if AppContext.script_save_committing.fget(self)
                else '正在准备脚本保存，请等待或取消后执行。')
            return False
        if not self._adventure_start_lock.acquire(blocking=False):
            self.statusChanged.emit("另一个任务正在启动，请稍后再试。")
            return False
        try:
            generation = self.playback.stop_generation if restart_generation is None else restart_generation
            if AppContext.python_workflow_building.fget(self):
                self.statusChanged.emit('正在生成 工作流 · F12 取消')
                return False
            if self.playback.running:
                self.statusChanged.emit("已有任务正在执行，请先停止")
                return False
            if AppContext._weekly_active(self):
                self.statusChanged.emit('请先停止周成就挂机。')
                return False
            if AppContext._rift_owns_input(self):
                self.statusChanged.emit('请先停止次元裂隙自动跑图。')
                return False
            session = self.workflow_session
            if session is None:
                self.statusChanged.emit("请先打开或新建工作流")
                return False
            if blocker := adventure_cleanup_blocker(self.playback, retry_cleanup=True):
                self.statusChanged.emit(blocker)
                return False
            run_options = dict(start_index=start_index, segment=segment, segment_repeats=segment_repeats,
                               test_mode=test_mode, include_global_modules=include_global_modules,
                               include_script_globals=include_script_globals)
            if single_step:
                run_options.update(single_step=True, test_mode=True)
            if getattr(session, 'is_python_source', False):
                if generation != self.playback.stop_generation:
                    return False
                if getattr(getattr(self, 'recording', None), 'running', False):
                    self.statusChanged.emit('请先停止录制。')
                    return False
                if _python_definition is not None:
                    session.workflow = _python_definition
                    self.workflowChanged.emit()
                    if self.workflow_session is not session or generation != self.playback.stop_generation:
                        return False
                elif restart_generation is None:
                    return self._start_python_workflow(
                        session, generation, dict(run_options, restart_reason=restart_reason,
                                                  start_step_id=start_step_id, run_start_row=run_start_row))
                elif not session.steps:
                    return False
            if single_step:
                steps = session.workflow.steps
                step = steps[start_index] if 0 <= start_index < len(steps) else None
                if not step or not step.get("enabled", True) or step.get("kind") == "global_module":
                    self.statusChanged.emit("此工作流步骤已变化或停用，请重新选择。")
                    return False
            plugin = self.adventure_plugin
            if plugin is not None:
                # A normal recovery action can expand a segment into a full workflow replay.
                takes_over_game = any(
                    step.get("kind") == "plugin" and step.get("plugin") in ("game_server", "adventure_rooms", "ssjj_rift")
                    for step in ([step] if single_step else session.workflow.steps)
                )
                if takes_over_game:
                    ready = plugin.retire_if_idle()
                else:
                    ready = not (plugin.running or plugin.restore_pending
                                 or plugin.closed.is_set() and plugin.owns_game_resources)
                if not ready:
                    self.statusChanged.emit("独立冒险任务正在运行或收尾，请停止并等待资源释放后再启动工作流。")
                    return False
                if takes_over_game:
                    self.adventure_plugin = None
            return self._launch_workflow(
                session, generation, manual_start=restart_generation is None or _python_definition is not None,
                restart_reason=restart_reason, run_start_row=run_start_row, **run_options,
            )
        finally:
            self._adventure_start_lock.release()

    def _launch_workflow(self, session: WorkflowSession, generation: int, *,
                         manual_start: bool, restart_reason: str | None = None,
                         run_start_row: bool = False, **run_options) -> bool:
        self.playback.focus_enabled = bool(self.settings.get("focus_mode_enabled", False))
        self._apply_background_policy()
        # 动作里的「重新执行工作流」由这一轮回调接管：先要求本轮停下，再从目标行
        # 重跑。以前 Qt 侧没有注册，工作流里配的固定特殊动作会被当成普通动作跳过。
        if not run_options["test_mode"]:
            self.playback.set_restart_handler(self._restart_workflow_from_action)
        # Publish the run token before starting the worker.  A very fast first
        # row can request a restart before start_workflow() returns.
        if manual_start:
            self._pending_workflow_restart = 0
            self._pending_workflow_restart_action = {}
        self._workflow_run_options = dict(run_options)
        self._workflow_restart_generation = generation
        if manual_start:
            self._apply_execution_resolution()
        # A short workflow can finish inside start_workflow(). Publish its
        # supervisor first so that completion cannot leave an armed watchdog.
        if not run_options["test_mode"] and run_options["segment"] is None:
            self.recovery.arm(session.workflow, run_options=run_options, reset_replay_checkpoint=manual_start)
        else:
            self.recovery.cancel(manual=False)
        self.interval_plugins.arm_all()
        if run_start_row:
            run_options = dict(run_options, run_start_row=True)
        started = self.playback.start_workflow(
            session.workflow,
            path=None if getattr(session, 'is_python_source', False) else session.path,
            hwnd=self.bound_hwnd,
            activate_target=bool(self.settings.get("activate_target_enabled", True)),
            restart_generation=generation,
            manual_start=manual_start,
            restart_reason=restart_reason,
            **run_options,
        )
        if started:
            self._sound("run_start")
        else:
            self._workflow_run_options = {}
            self.recovery.cancel(manual=False)
            self.interval_plugins.disarm_all()
        return started

    def _resume_workflow_restart(self) -> None:
        """动作要求重启工作流时，等这一轮真正收尾后从目标行重跑。

        本轮是被我们自己停下的（stop_event），所以 ok=False；先清掉停止标记，
        免得界面把这次收尾当成用户手停，然后带上原来的执行选项重跑。
        """
        row = int(getattr(self, "_pending_workflow_restart", 0) or 0)
        options = dict(self._workflow_run_options)
        if not row:
            return
        # The UI timer retries after the finished event and worker cleanup.
        if self.playback.running or self._adventure_start_lock.locked():
            return
        if options and adventure_cleanup_blocker(self.playback, retry_cleanup=True):
            return
        self._pending_workflow_restart = 0
        action = getattr(self, '_pending_workflow_restart_action', {})
        self._pending_workflow_restart_action = {}
        # 选项和执行同一份：待重跑标记挂着而选项已经没了，说明有人换了文档
        # （打开别的工作流/恢复快照），此时重跑会把那一份从半截拉起来。
        if not options:
            return
        session = self.workflow_session
        generation = self._workflow_restart_generation
        run = getattr(self.playback, "workflow_run", None)
        reason = workflow_restart_reason(action)
        if action.get('restart_workflow_restore_repeats'):
            started = self._recovery_restart(reason=reason)
        else:
            options["start_index"] = max(0, row - 1)
            set_row = getattr(self.playback, "set_current_workflow_row", None)
            if set_row is not None:
                set_row(row)
            options.setdefault("include_global_modules", True)
            options.setdefault("include_script_globals", True)
            started = self.start_workflow(**options, restart_generation=generation, restart_reason=reason)
        if (started is False and session is not None and self.workflow_session is session
                and generation == self.playback.stop_generation):
            detail = "工作流未能重新启动，请检查运行日志后重试。"
            self._append_log(detail)
            AppContext._on_workflow_recovery_event(
                self, {"kind": "workflow_recovery", "workflow_id": id(session.workflow),
                       "workflow_run": run, "phase": "failed", "detail": detail})

    @staticmethod
    def _restart_target_row(action: dict) -> int:
        return 1

    def _restart_workflow_from_action(self, action: dict) -> bool:
        """动作「重新执行工作流」：结束当前这一轮，播放结束后从目标行重跑。

        回调在播放线程里同步执行，这里只记下目标行并要求本轮停下；真正重跑交给
        播放线程退出后的界面定时器，不在播放线程里再起
        一个播放任务。
        """
        # 单行预览（preview_action）也在播放字节码，「重新执行工作流」只在整个
        # 工作流里才有意义：预览时当无害跳过来记，否则这一行预览会以
        # 「执行已停止」收尾。
        if self.workflow_session is None or not self._workflow_run_options:
            self._append_log(special_action_log('重新执行工作流', action,
                                               '当前未在工作流中执行，已跳过'))
            return False
        self._pending_workflow_restart = self._restart_target_row(action)
        self._pending_workflow_restart_action = dict(action)
        self._reset_workflow_local_effects()
        self._append_log(special_action_log('重新执行工作流', action,
                                           f'跳转到第 {self._pending_workflow_restart} 行'))
        self.playbackEvent.emit({"kind": "workflow_recovery", "workflow_id": id(self.workflow_session.workflow),
                                 "workflow_run": getattr(self.playback, "workflow_run", None), "handoff": True,
                                 "detail": str(action.get("trigger_reason") or "工作流收到重跑请求"),
                                 "hint": "等待当前执行和后台资源收尾 · F12 取消"})
        self.playback.player.stop_event.set()
        return True

    def _reset_workflow_local_effects(self) -> None:
        for service_name, method_name in (
                ('warehouse_service', 'stop'), ('reward_service', 'stop_loop'),
                ('adventure_plugin', 'stop_without_return')):
            service = getattr(self, service_name, None)
            if service is not None:
                getattr(service, method_name)()

    def _reset_workflow_runtime(self) -> None:
        session = self.workflow_session
        if self.playback.running and (session is None or self.playback.workflow_id != id(session.workflow)):
            return
        self._reset_workflow_local_effects()
        self.guard_service.clear()
        self.guard_service.paused = False
        self.interval_plugins.disarm_all()
        self._workflow_run_options.update(start_index=0, segment=None, segment_repeats=1)
        if self.playback.running:
            self.interval_plugins.arm_all()
            if not self._workflow_run_options.get('test_mode', False):
                self.recovery.arm(session.workflow, run_options=self._workflow_run_options)
                if self.workflow_session is not session:
                    self.recovery.cancel()

    def arm_recovery(self, workflow: Workflow, *, generation: int, run_options: dict[str, bool],
                     replay_checkpoint: tuple[int, int] | None = None) -> bool:
        """Arm supervision for a restored workflow while the screen recovers."""
        if generation != self.playback.stop_generation:
            return False
        self._workflow_run_options = {"test_mode": False, **run_options}
        self._workflow_restart_generation = generation
        armed = self.recovery.arm(workflow, waiting_screen=True, run_options=run_options,
                                  replay_checkpoint=replay_checkpoint)
        if generation != self.playback.stop_generation:
            if armed:
                self.recovery.cancel()
            armed = False
        if not armed:
            self._workflow_run_options = {}
        return armed

    def restore_workflow(self, workflow: Workflow) -> WorkflowSession:
        """Adopt a workflow snapshot written by the watchdog restart.

        快照里是中断时还没保存的内容，登记成当前文档时就标脏：不然自动保存
        不写草稿，界面也看不出「有未保存修改」。
        """
        AppContext._cancel_python_workflow_build(self)
        session = WorkflowSession(workflow=workflow)
        session.history.dirty = True
        self._pending_recovery_workflow = session
        self.workflow_session = session
        self.workflowChanged.emit()
        return session

    def adopt_recovery_workflow(self) -> WorkflowSession | None:
        """Interface took over the recovery snapshot: it becomes the document."""
        session = self._pending_recovery_workflow
        self._pending_recovery_workflow = None
        return session

    def restore_recovery_file(self, path: str) -> WorkflowSession:
        import json
        generation = self.playback.stop_generation
        source = Path(path)
        snapshot = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(snapshot, dict):
            raise ValueError("工作流自动恢复快照格式无效")
        run_options = recovery_guard_options(snapshot.get(RECOVERY_OPTIONS_KEY, {}))
        replay_checkpoint = recovery_replay_checkpoint(snapshot)
        manual_only = snapshot.get(RECOVERY_MANUAL_ONLY_KEY, False)
        if type(manual_only) is not bool:
            raise ValueError("工作流自动恢复状态无效")
        workflow = Workflow.from_dict(snapshot)
        if generation != self.playback.stop_generation:
            raise RuntimeError("自动恢复已取消，恢复文件已保留")
        session = self.restore_workflow(workflow)
        if self.workflow_session is not session:
            raise RuntimeError("当前工作流已切换，恢复文件已保留")
        armed = False
        if manual_only:
            self.recovery.cancel()
            self._workflow_run_options = {}
        else:
            armed = self.arm_recovery(workflow, generation=generation, run_options=run_options,
                                      replay_checkpoint=replay_checkpoint)
        if generation != self.playback.stop_generation:
            raise RuntimeError("自动恢复已取消，恢复文件已保留")
        if not manual_only and not armed:
            raise RuntimeError("无法启用工作流自动恢复，恢复文件已保留")
        try:
            source.unlink()
        except OSError:
            if not manual_only:
                self.recovery.cancel()
                self._workflow_run_options = {}
            raise
        if manual_only:
            detail = "工作流重跑后没有新进展，已打开中断的工作流并停止自动恢复。"
            self.statusChanged.emit(detail)
            self.playbackEvent.emit({"kind": "workflow_recovery", "workflow_id": id(workflow),
                                     "phase": "failed", "detail": detail})
            self._append_log(detail)
        else:
            self.playbackEvent.emit({"kind": "workflow_recovery", "workflow_id": id(workflow),
                                     "handoff": True,
                                     "detail": "看门狗已恢复中断的工作流",
                                     "hint": "等待屏幕恢复 · F12 取消"})
            self._append_log("看门狗已恢复工作流：等待屏幕恢复后从第 1 步继续；F12 取消。")
        return session

    def preview_action(self, action: dict, label: str = "动作试跑") -> bool:
        """Execute one ad-hoc action (route preview) without touching the script."""
        if AppContext._rift_owns_input(self):
            self.statusChanged.emit('请先停止次元裂隙自动跑图。')
            return False
        if self.recovery.phase in _RECOVERY_PENDING_PHASES:
            self.statusChanged.emit("工作流正在恢复，按 F12 可取消")
            return False
        if self.playback.running:
            self.noticeRequested.emit("正在运行", "请先停止当前脚本或工作流。", 5000)
            return False
        # play_actions 会把专注锁开关关掉（插件块靠它避免收走脚本的锁），
        # 这里不还原的话，预览一次之后这一轮脚本剩下的执行就不再锁键鼠。
        focus_setting = bool(self.settings.get("focus_mode_enabled", False))
        self._apply_background_policy()
        started = self.playback.play_actions(
            [dict(action)], label=label, hwnd=self.bound_hwnd)
        self.playback.focus_enabled = focus_setting
        if started:
            # 预览也是一轮（play_actions 把轮次计数重置成 1），它结束的
            # finished 会按 last_run 撤插件；预览前装一次，收尾才撤得干净。
            # 注意这是独立的一轮，不是定时插件自己那一块，别设 _plugin_round。
            self.interval_plugins.arm_all()
        return started

    def _on_playback_paused(self) -> None:
        self.recovery.pause_relaunch()
        self._sync_plugin_pause()

    def _sync_plugin_pause(self) -> None:
        paused = self.playback.paused or self.hotkey_playback.paused
        (self.interval_plugins.pause if paused else self.interval_plugins.resume)()
        plugin = self.adventure_plugin
        if plugin is not None:
            plugin.set_paused(paused)

    def toggle_pause(self) -> None:
        services = [service for service in (self.playback, self.hotkey_playback) if service.running]
        if services:
            resume = any(service.paused for service in services)
            for service in services:
                (service.resume if resume else service.pause)()
            self._sync_plugin_pause()
        elif self.adventure_plugin is not None and self.adventure_plugin.running:
            paused = not self.adventure_plugin.paused
            self.adventure_plugin.set_paused(paused)
            (self.interval_plugins.pause if paused else self.interval_plugins.resume)()

    def stop(self, *, stop_rift_dispatch: bool = False) -> None:
        if AppContext._cancel_python_workflow_build(self):
            self.statusChanged.emit('已取消生成 工作流')
        # 用户手停要丢掉待执行的重启请求，否则收尾时会把工作流重新拉起来。
        # （动作要求重启时走的是 _resume_workflow_restart，不会经过这里。）
        workflow_id = getattr(self.playback, "workflow_id", None)
        workflow_run = getattr(self.playback, "workflow_run", None)
        session = getattr(self, "workflow_session", None)
        if workflow_id is None and session is not None and (
                self._pending_workflow_restart or self.recovery.phase in _RECOVERY_PENDING_PHASES):
            workflow_id = id(session.workflow)
            if not self._pending_workflow_restart:
                workflow_run = self.recovery.workflow_run
        self._pending_workflow_restart = 0
        self._pending_workflow_restart_action = {}
        # Worker cleanup may wait for game I/O; dismiss execution UI immediately.
        events = getattr(self, "playbackEvent", None)
        if events is not None:
            if workflow_id is not None:
                events.emit({"kind": "workflow_stopping", "workflow_id": workflow_id,
                             "workflow_run": workflow_run})
            events.emit({"kind": "stopped"})
        self.playback.stop()
        self.recovery.cancel()
        # 手停就收掉定时插件：这一轮已经没有任何边界回调可以让它们插进来。
        self._plugin_round = False
        steps = [('定时插件', self.interval_plugins.disarm_all)]
        weekly = getattr(self, 'weekly_session', None)
        if weekly is not None:
            steps.append(('周成就挂机', weekly.stop))
        warehouse = getattr(self, "warehouse_service", None)
        if warehouse is not None:
            steps.append(('仓库礼包', warehouse.stop))
        rewards = getattr(self, "reward_service", None)
        if rewards is not None:
            steps.append(('奖励领取', rewards.stop_loop))
        adventure = getattr(self, 'adventure_plugin', None)
        if adventure is not None:
                steps.append(('冒险自动进房', adventure.stop))
        forever_land = getattr(self, 'forever_land_service', None)
        if forever_land is not None:
            steps.append(('永恒之境采集', forever_land.stop))
        adventure_sweep = getattr(self, 'adventure_sweep_service', None)
        if adventure_sweep is not None:
            steps.append(('冒险火力扫荡', adventure_sweep.stop))
        collection = getattr(self, 'collection_vouchers_service', None)
        if collection is not None:
            steps.append(('藏品自动合成激活', collection.stop))
        workshop = getattr(self, 'workshop_service', None)
        if workshop is not None:
            if stop_rift_dispatch:
                steps.append(('超能强化', workshop.stop_power))
            steps.append(('生命核心升级', workshop.stop_core))
        if stop_rift_dispatch:
            rift_dispatch = getattr(self, 'rift_dispatch_service', None)
            if rift_dispatch is not None:
                steps.append(('次元裂隙派遣', rift_dispatch.stop))
        for label, stop in steps:
            try:
                stop()
            except Exception:
                try:
                    self._append_log(f'停止插件失败：{label}\n{traceback.format_exc()}')
                except Exception:
                    pass  # A destroyed UI cannot prevent the remaining cancellation.

    def _shutdown_step(self, label: str, action) -> None:
        """运行关窗清理的一步：失败不能让后面的清理（尤其解锁）也停住，但也
        不能什么都不留——退出时哪一步出错只有这份日志能查到。"""
        try:
            action()
        except Exception:
            self._append_log(f"关闭时清理失败：{label}\n{traceback.format_exc()}")

    def defer_private_rift_shutdown(self) -> bool:
        """Keep the application host alive while a private Rift owner returns and detaches."""
        owners = getattr(self, '_private_rift_quit_owners', ())
        if not owners:
            rift_owners = tuple(plugin for plugin in AppContext._rift_owners(self)
                                if getattr(plugin, 'owns_game_resources', False))
            if not rift_owners:
                return False
            from macroflow.execution.ssjj_private_rift_plugin import PrivateRiftRoomPlugin

            owners = tuple(plugin for plugin in rift_owners if isinstance(plugin, PrivateRiftRoomPlugin))
            if not owners:
                return False
            self._private_rift_quit_owners = owners
            self._pending_workflow_restart = 0
            self._pending_workflow_restart_action = {}
            self._shutdown_step('取消自动恢复', self.recovery.cancel)
            for plugin in owners:
                self._shutdown_step('请求次元裂隙正常回厅', plugin.stop)
            self._shutdown_step('停止播放器', self.playback.stop)
            self._append_log('已请求次元裂隙正常回厅，正在确认后台战斗及退出条件。')
        owners = tuple(plugin for plugin in owners if plugin.owns_game_resources)
        self._private_rift_quit_owners = owners
        deferred = False
        for plugin in owners:
            if plugin.can_exit_with_pending_cleanup() is True:
                continue
            self._shutdown_step('释放次元裂隙后台保护', plugin.retry_cleanup)
            deferred = True
        return deferred

    def shutdown(self) -> None:
        if (preparation := getattr(self, "_reference_preparation", None)) is not None:
            preparation.close()
        if (library_refresh := getattr(self, '_library_refresh', None)) is not None:
            library_refresh.close()
        AppContext._cancel_python_workflow_build(self)
        if (game_focus_guard := getattr(self, '_game_focus_guard', None)) is not None:
            self._shutdown_step('停止游戏窗口焦点保护', game_focus_guard.close)
        # Cancel all execution before detaching native hooks. A blocked native
        # worker must not keep the Qt close event or the input lock waiting.
        battle_map_stop = getattr(self, '_battle_map_stop', None)
        if battle_map_stop is not None:
            battle_map_stop.set()
        self._pending_workflow_restart = 0
        self._pending_workflow_restart_action = {}
        self._shutdown_step("取消自动恢复", self.recovery.cancel)
        self._shutdown_step("关闭快捷键播放器", lambda: self.hotkey_playback.shutdown(wait=False))
        self._shutdown_step("关闭播放器", lambda: self.playback.shutdown(wait=False))
        self._shutdown_step("释放输入锁", self.focus_guard.release)
        if getattr(self, '_log_cleanup_timer', None) is not None:
            self._shutdown_step('停止日志清理', self._stop_log_cleanup)
        self._shutdown_step("刷新日志", self.log_store.flush)
        self._shutdown_step("保存草稿", self._persist_drafts)
        if getattr(self, "_draft_timer", None) is not None:
            self._shutdown_step("停止草稿计时", self._draft_timer.stop)
        close_arena = getattr(self, 'close_normal_arena', None)
        if close_arena is not None:
            self._shutdown_step('关闭普通角斗场扫荡', close_arena)
        close_sweep = getattr(self, 'close_adventure_sweep', None)
        if close_sweep is not None:
            self._shutdown_step('关闭冒险火力扫荡', close_sweep)
        close_collection = getattr(self, 'close_collection_vouchers', None)
        if close_collection is not None:
            self._shutdown_step('关闭藏品自动合成激活', close_collection)
        close_dispatch = getattr(self, 'close_rift_dispatch', None)
        if close_dispatch is not None:
            self._shutdown_step('关闭次元裂隙派遣', close_dispatch)
        close_workshop = getattr(self, 'close_workshop', None)
        if close_workshop is not None:
            self._shutdown_step('关闭改造工坊', close_workshop)
        self._shutdown_step("关闭周成就挂机", lambda: AppContext.close_weekly_session(self))
        self._shutdown_step("关闭仓库挂接", self.close_warehouse)
        self._shutdown_step("关闭冒险挂机", lambda: self.close_adventure(wait=False))
        self._shutdown_step("关闭奖励一键领取", self.close_reward_service)
        close_homeland = getattr(self, 'close_homeland', None)
        if close_homeland is not None:
            self._shutdown_step('关闭荣光号后台制作', close_homeland)
        close_forever_land = getattr(self, 'close_forever_land', None)
        if close_forever_land is not None:
            self._shutdown_step('关闭永恒之境采集', close_forever_land)
        self._shutdown_step("关闭大厅挂接", self.close_lobby_rewards)
        self._shutdown_step("停止恢复计时", self._recovery_timer.stop)
        self._shutdown_step("关闭定时插件", self.interval_plugins.shutdown)
        self._shutdown_step("停止断线检测", self.disconnect_monitor.stop)
        self._shutdown_step("注销热键", self.stop_hotkeys)
        self._shutdown_step("停止快捷键脚本", self._stop_hotkey_script)
        self._shutdown_step("停止录制计时", self._recording_timer.stop)
        self._shutdown_step("停止录制", lambda: self.recording.stop(max_wait=1.0))
