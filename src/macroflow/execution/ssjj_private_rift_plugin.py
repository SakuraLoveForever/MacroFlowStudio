"""Run the Rift room workflow without borrowing the visible Windows desktop."""

import threading
import time
from types import SimpleNamespace

import psutil

from .adventure_battle_exit import (
    AdventureBattleExit, BattleProcessPending, failed_battle_launch, initialized_battle_launch,
)
from .adventure_bridge import GameRuntimeFailure, SendContextChanged
from .adventure_entry import AdventureModeEntry
from .adventure_network_error import loading_shell_visible
from .adventure_plugin import AdventureRoomPlugin
from .adventure_rooms import JOIN_REQUESTS
from .ssjj_private_desktop import is_private_desktop
from .ssjj_rift_input import open_unity_route_input
from .ssjj_rift_plugin import RiftRoomPlugin, _LAUNCH_TIMEOUT
from .ssjj_rift_room_launch import BorrowedBattleProtection, OwnedRiftProcessPending, RiftRoomLaunch


class _SuppressedRiftLaunchExpired(OwnedRiftProcessPending):
    """The suppressed and unloaded visit reached its launch deadline."""


class PrivateRiftRoomPlugin(RiftRoomPlugin):
    def __init__(self, app, **callbacks):
        self._launch = None
        self._armed_at = None
        self._owned_pending = False
        self._owned_pending_since = None
        self._startup_loading_scope = None
        self._startup_loading = False
        self.workflow_starting = False
        super().__init__(app, **callbacks)
        self.network_entry.template_reference_width = 1024
        self._mode_entry = AdventureModeEntry(self.network_entry)

    @property
    def owns_game_resources(self):
        return self.workflow_starting or super().owns_game_resources

    def _activate(self, candidate, *, fresh):
        if self._launch is not None:
            raise RuntimeError('旧裂隙后台启动器尚未释放')
        super()._activate(candidate, fresh=fresh)
        self._armed_at = self._startup_loading_scope = None
        self._owned_pending = False
        self._owned_pending_since = None
        self._startup_loading = False
        self.network_entry.last_probe = float('-inf')
        self._mode_entry = AdventureModeEntry(self.network_entry)
        launch = self._launch = RiftRoomLaunch(self.recovery.lobby)
        launch.prepare()
        self.battle_exit.background = BorrowedBattleProtection(launch)
        self.battle_exit.find_battle = self._find_owned_battle

    def _before_join_post(self, target):
        launch = self._launch
        reason = '未确认本局后台 Unity 启动保护，未发送进房请求'
        if launch is None:
            raise SendContextChanged(reason)
        previous = launch.attempt
        try:
            armed = launch.arm(self.bridge, self.session, target)
        except (OSError, RuntimeError) as exc:
            raise SendContextChanged(reason) from exc  # This guard runs before native post.
        finally:
            if launch.attempt is not previous:
                self._armed_at = time.monotonic()
        if not armed:
            raise SendContextChanged(reason)
        super()._before_join_post(target)

    def _find_owned_battle(self, lobby_pid):
        self._owned_pending = False
        launch = self._launch
        try:
            pid = launch.find_battle(lobby_pid) if launch is not None else AdventureBattleExit.find_battle(lobby_pid)
        except OwnedRiftProcessPending:
            self._owned_pending = True
            raise
        self._owned_pending_since = None
        return pid

    def _reconcile_pending_join(self, now):
        # An owned Rift launch starts only after the original join/start receipts.
        # Process discovery cannot acknowledge a pending join on its own.
        return

    def _observe_battle(self, operation):
        try:
            return super()._observe_battle(operation)
        except OwnedRiftProcessPending:
            self._owned_pending = True
            return None  # Allow receipt processing and read-only room checks to continue.

    def tick(self, now):
        self._sync_pause()
        launch = self._launch
        if (launch is not None and not self.paused and not self.stop_event.is_set()
                and not self.closed.is_set() and self.workflow_restart_reason is None):
            with self.session.lock:
                if launch.attempt is not None and self.session.phase == 'idle' and self._retire_finished_visit():
                    self._owned_pending = False
                    self._owned_pending_since = None
            if launch.attempt is None and self.session.phase == 'idle' and self.session.report_shard is None:
                self.bridge.recover_rift_identity(self.activity_stop)
            launch.advance(self.bridge, self.session, allowed=lambda: not (
                self.paused or self.stop_event.is_set() or self.closed.is_set()))
        try:
            super().tick(now)
        except _SuppressedRiftLaunchExpired:
            self._wait_owned_battle(now, suppressed_launch_expired=True)
            return  # End this tick before the base loop can request another room operation.
        except OwnedRiftProcessPending:
            self._owned_pending = True
        if self._owned_pending:
            self._wait_owned_battle(now)

    def _owns_unloaded_suppression(self, launch, attempt):
        session = self.session
        return (attempt is not None and attempt.session is session and self._target(session) is attempt.target
                and session.battle_start_target is attempt.target and not session.battle_loaded
                and launch.same_connection(self.bridge, session) and launch.background.suppressed_without_child)

    def _unconfirmed_battle_launch(self, battle_pid):
        launch = self._launch
        if (self.workflow_owned and battle_pid is None and launch is not None
                and self._owns_unloaded_suppression(launch, launch.attempt)):
            raise _SuppressedRiftLaunchExpired
        super()._unconfirmed_battle_launch(battle_pid)

    def _wait_owned_battle(self, now, *, suppressed_launch_expired=False):
        launch = self._launch
        attempt = launch.attempt if launch is not None else None
        session = self.session
        with self.lifecycle_lock, self.pause_lock, session.lock:
            if (attempt is None or attempt.session is not session or self._launch is not launch
                    or launch.attempt is not attempt or self.session is not session or self.paused
                    or self.stop_event.is_set() or self.closed.is_set() or self.workflow_restart_reason is not None):
                return
            if suppressed_launch_expired and not self._owns_unloaded_suppression(launch, attempt):
                return  # A receipt can advance the visit while the tick unwinds.
            if self._owned_pending_since is None:
                self._owned_pending_since = now
            bound = launch.bound_process is not None
            since = self._owned_pending_since
            if not bound and self._armed_at is not None:
                since = self._armed_at
            if (not bound and session.joined_room is attempt.target and not session.join_ack_missing
                    and session.entered_at is not None):
                since = max(since, session.entered_at)
            recovery = self._room_recovery
            if recovery is not None and recovery.failed_launch:
                if now >= recovery.deadline:
                    self._expire_room_recovery(recovery)
                return  # Losing the window during a confirmed failed launch is not grounds to replay.
            expired = (suppressed_launch_expired or now >= since + _LAUNCH_TIMEOUT
                       or recovery is not None and now >= recovery.deadline)
            if not expired:
                if session.phase != 'joining' and recovery is None:
                    session.status = ('等待本局 Unity 战斗进程状态确认' if bound else
                                      '等待本局 Unity 后台启动和私有窗口确认')
                return
            reason = ('本局 Unity 战斗进程收尾未获确认' if bound and not suppressed_launch_expired
                      else '本局后台 Unity 启动未获确认')
            if self.workflow_owned:
                launch.background.cancel_pending()
                self.workflow_restart_reason = reason
                session.status = reason + '；保留本局启动保护，从工作流第一行重新执行'
                self.battle_exit.cancel()
            else:
                self._stop_room_recovery(reason)

    def _expire_room_recovery(self, recovery):
        launch = self._launch
        if (not recovery.failed_launch and launch is not None and launch.attempt is not None
                and launch.attempt.target is recovery.target):
            try:
                self._find_owned_battle(recovery.lobby.pid)
            except OwnedRiftProcessPending:
                raise  # Apply the private visit's replay policy at the recovery deadline.
            except BattleProcessPending:
                pass  # Foreign or ambiguous ownership cannot authorize a replay.
        super()._expire_room_recovery(recovery)

    def _stop_room_recovery(self, reason):
        recovery = self._room_recovery
        if recovery is not None and recovery.failed_launch:
            if self._failed_visit_exited(recovery):
                reason = '本局 Unity 已退出，但返厅状态仍未确认，保留后台启动保护'
            else:
                reason = f'本局 Unity 启动失败后仍未确认退出，保留后台启动保护；{reason}'
            self.workflow_terminal_failure = reason
        super()._stop_room_recovery(reason)

    def _failed_visit_exited(self, recovery):
        launch = self._launch
        attempt = launch.attempt if launch is not None else None
        if (attempt is None or attempt.session is not self.session or attempt.target is not recovery.target
                or launch.lobby is not recovery.lobby or recovery.battle is None):
            return False
        try:
            return not recovery.battle.is_running() and launch.find_battle(recovery.lobby.pid) is None
        except (BattleProcessPending, psutil.Error, OSError):
            return False

    def _recover_room(self, now):
        recovery = self._room_recovery
        bridge, session = self.bridge, self.session
        super()._recover_room(now)
        if (not recovery.failed_launch or self._room_recovery is not None
                or self._room_refresh_deadline is None):
            return
        with self.lifecycle_lock, bridge.lock, session.lock:
            if (bridge is not self.bridge or session is not self.session
                    or self.stop_event.is_set() or self.closed.is_set()):
                return
            same_account = (self.recovery.lobby is recovery.lobby and bridge.pid == recovery.lobby.pid
                            and bridge.session is recovery.transport and not bridge.connection_lost
                            and self._master_connection() == recovery.master)
            if same_account and bridge.rpg_generation == recovery.rpg_generation:
                return  # The original channel can still retire the fence and continue the same step.
            if (same_account and bridge.rpg_authenticated and bridge.rpg_socket is not None
                    and bridge.rpg_idle_generation == bridge.rpg_generation
                    and session.phase == 'idle' and session.pending is None and session.joined_room is None
                    and self._failed_visit_exited(recovery)):
                # An idle replacement stream cannot retire the old fence.
                self._stop_room_recovery('本局 Unity 已退出，原冒险频道已变化，保留旧启动保护')
            else:
                self._room_refresh_deadline = None
                self._room_recovery = recovery

    def set_paused(self, paused):
        with self.pause_lock:
            paused_at = self.pause_started
            super().set_paused(paused)
            if paused_at is not None and not self.paused:
                now = time.monotonic()
                for name in ('_armed_at', '_owned_pending_since'):
                    since = getattr(self, name)
                    if since is not None:
                        setattr(self, name, since + max(0, now - max(paused_at, since)))
                if self._room_recovery is not None:
                    self._room_recovery.deadline += now - paused_at

    def _initialized_process(self, pid, room_id):
        process = self._launch.process if self._launch is not None else None
        return process if process is not None and process.pid == pid and initialized_battle_launch(process, room_id) else None

    def _return_process(self):
        launch = self._launch
        attempt = launch.attempt if launch is not None else None
        if (attempt is None or attempt.session is not self.session
                or attempt.target is not self.session.joined_room or attempt.target is not self.session.target
                or not launch.same_connection(self.bridge, self.session, returning=True)):
            return None
        process = super()._return_process()
        if process is not None and process == launch.bound_process:
            return process
        process = launch.process
        return process if process is not None and initialized_battle_launch(process, attempt.target['roomId']) else None

    def _navigation_context_factory(self, job):
        launch, bridge = self._launch, self.bridge
        attempt = launch.attempt if launch is not None else None

        def isolated():
            with job.session.lock:
                return (self._launch is launch and attempt is not None and launch.attempt is attempt
                        and self.bridge is bridge and self.session is job.session is attempt.session
                        and job.target is attempt.target is job.session.target and job.process == launch.process
                        and launch.same_connection(bridge, job.session, returning=job.waiting_for_result.is_set())
                        and (self._target(job.session) is job.target or job.waiting_for_result.is_set()))

        def open_input(player, reader, map_id):
            return open_unity_route_input(player, reader, map_id, process=job.process,
                                          room=job.target['roomId'], background_check=isolated)

        return open_input

    def _can_select_room(self):
        if not super()._can_select_room() or not self._retire_finished_visit():
            return False
        session = self.session
        if session.team_known and session.team is not None and session.report_shard is None:
            session.status = '等待当前角色的区服信息，确认后再进房'
            return False
        return True

    def _retire_finished_visit(self):
        launch = self._launch
        attempt = launch.attempt if launch is not None else None
        if attempt is None:
            return True
        session = self.session
        if (attempt.session is not session or session.phase != 'idle' or session.pending is not None
                or session.battle_return_pending or not launch.same_connection(self.bridge, session, returning=True)):
            return False
        native = launch.background.status()
        refused = (attempt.target is session.target and attempt.target['roomId'] in session.rejected
                   and native['state'] == 'armed' and not native.get('captured'))
        returned = (session.battle_returned_at is not None and session.battle_returned_at != attempt.previous_return
                    and session.joined_room is None
                    and (native['state'] == 'exited' or launch.background.suppressed_without_child))
        return (refused or returned) and launch.reset_terminal()

    def _send(self, role, name, params):
        previous_arm = self._armed_at
        launch = self._launch
        session = self.session
        previous_attempt = launch.attempt if launch is not None else None
        try:
            return super()._send(role, name, params)
        except SendContextChanged:
            if role == 'rpg' and name in JOIN_REQUESTS and launch is not None:
                with session.lock:
                    attempt = launch.attempt
                    if (self._launch is launch and attempt is not None and attempt is not previous_attempt
                            and attempt.session is self.session is session and session.phase == 'idle'
                            and session.pending is None and session.target is attempt.target
                            and params == [attempt.target['roomId'], '']):
                        try:
                            native = launch.background.status()
                            if native['state'] == 'armed' and not native.get('captured') and launch.reset_terminal():
                                self._armed_at = previous_arm
                        except (OSError, RuntimeError):
                            pass  # The unsent join still owns the fence until reset is confirmed.
            raise

    def stop(self):
        if self._launch is not None and self._launch.attempt is not None:
            AdventureRoomPlugin.stop(self)
            self._cancel_navigation()
        else:
            super().stop()

    def _finish_stop(self):
        if self.cleanup_pending:
            # Teardown has begun. A repeated stop cannot schedule a return on the old worker.
            self.restore_pending = False
            self.restore_stage = self.restore_deadline = None
        else:
            super()._finish_stop()
        if not self.restore_pending:
            self.stop_without_return_requested = True

    def _restore_lobby(self, now):
        launch = self._launch
        if launch is not None and launch.attempt is not None:
            if not launch.same_connection(self.bridge, self.session, returning=True):
                self.session.status = '等待原大厅账号和冒险频道确认返厅'
                if self.restore_deadline is None:
                    self.restore_deadline = now + 20
                elif now >= self.restore_deadline:
                    self.restore_pending = False  # Release will retain the unresolved launch guard.
                    self.stop_without_return_requested = True
                return
            if (self.restore_stage in (None, 'loading') and self.session.joined_room is launch.attempt.target
                    and launch.bound_process is None and launch.confirm_suppressed_without_child()):
                self.restore_stage = None
        super()._restore_lobby(now)
        if not self.restore_pending and self.stop_event.is_set():
            self.stop_without_return_requested = True

    def _restore_leave_guard(self):
        launch, bridge, session = self._launch, self.bridge, self.session
        attempt = launch.attempt if launch is not None else None
        if attempt is None:
            return None

        def check():
            if (self._launch is not launch or launch.attempt is not attempt or self.bridge is not bridge
                    or self.session is not session or not launch.same_connection(bridge, session, returning=True)):
                raise SendContextChanged('退队前原大厅或冒险频道已变化')
            try:
                battle = launch.find_battle(bridge.pid)
            except BattleProcessPending as exc:
                raise SendContextChanged('退队前仍在确认本局 Unity 是否退出') from exc
            if battle is not None:
                raise SendContextChanged('退队前仍有本局 Unity 进程')
            return True

        return check

    @property
    def _can_restart_workflow(self):
        return (self._launch is None or self._launch.attempt is None) and super()._can_restart_workflow

    def _restart_game(self, reason, candidate=None):
        if self._launch is not None and self._launch.attempt is not None:
            self.session.status = f'{reason}，等待本局后台战斗清理'
            return
        super()._restart_game(reason, candidate)

    def _network_failure(self, now):
        if self.paused or self.stop_event.is_set() or self.closed.is_set():
            return True
        if self.recovery.lobby is not None and not self.recovery.lobby.is_running():
            self._recover_network('本次游戏大厅进程已关闭')
            return True
        if self.bridge.connection_lost is True:
            self._recover_network('大厅或冒险连接已断开')
            return True
        return False

    def _startup_loading_context(self):
        lobby, bridge, session, launch = self.recovery.lobby, self.bridge, self.session, self._launch
        if (self._armed_at is not None or launch is None or launch.attempt is not None
                or lobby is None or bridge.pid != lobby.pid or bridge.session is None or bridge.connection_lost
                or not session.running or session.phase != 'idle' or session.pending is not None
                or session.joined_room is not None or session.battle_return_pending or not lobby.is_running()):
            return None
        rpg = bridge.rpg_socket
        owner = lobby, bridge, bridge.session, session, launch
        connection = self._master_connection(), (rpg, bridge.socket_tokens.get(rpg))
        return owner, connection

    def _startup_wait_stage(self):
        if self._startup_loading:
            return '等待本地客户端加载完成'
        if (self.bridge.rpg_socket is not None and self._mode_entry.entrance_seen
                and self._mode_entry.home_frames < 2):
            return '等待本地冒险首页'
        return super()._startup_wait_stage()

    def _observe_page(self, now):
        try:
            handled = super()._observe_page(now)
        except OwnedRiftProcessPending:
            self._owned_pending = True
            return False  # Do not classify an unknown battle as absent or abort the room tick.
        if handled or self.paused or self.stop_event.is_set() or self.closed.is_set():
            return True
        scope = self._startup_loading_context()
        if scope is None:
            return False
        if scope != self._startup_loading_scope:
            previous = self._startup_loading_scope
            if previous is not None and scope[0] != previous[0]:
                self._startup_loading = False
                self._mode_entry = AdventureModeEntry(self.network_entry)
            self._startup_loading_scope = scope
            self._mode_entry.home_frames = 0
            self.last_popup_probe = float('-inf')
        (lobby, _, _, session, _), (master, (rpg, _)) = scope
        mode = self._mode_entry
        if now - self.last_popup_probe >= 1.5:
            if self._battle_in_progress(lobby.pid):
                self._startup_loading = False
                mode.home_frames = 0
                return False
            pause_generation = self.pause_generation

            def still_current(*, local_only=False):
                self._sync_pause()
                if (self.paused or self.pause_generation != pause_generation
                        or self.stop_event.is_set() or self.closed.is_set()):
                    return False
                current_scope = self._startup_loading_context()
                if local_only:
                    return current_scope is not None and current_scope[0] == scope[0]
                return current_scope == scope

            self.last_popup_probe = now
            try:
                frame = self.network_entry._capture(self.recovery, self.stop_event)
            except Exception:
                frame = None  # A failed optional frame cannot clear confirmed loading.
            if not still_current(local_only=True):
                return True  # Recheck the new startup state on the next tick.
            try:
                loading = frame is not None and loading_shell_visible(frame[0])
            except Exception:
                frame, loading = None, False
            if not still_current(local_only=True):
                return True
            if loading:
                self._startup_loading = True
                mode.home_frames = 0
                if self.recovery.waiting_until is None:
                    self.recovery.waiting_until = now + 180
            elif not still_current():
                return True
            elif master[0] is not None and (rpg is not None or self._startup_loading):
                def allowed():
                    deadline = self.recovery.waiting_until
                    return still_current() and (deadline is None or time.monotonic() < deadline)

                token = SimpleNamespace(is_set=lambda: not allowed(), wait=self.stop_event.wait)
                try:
                    if (self._startup_loading and frame is not None
                            and self.network_entry._match('退出冒险频道的确定', frame) is not None):
                        frame = None
                    ready = mode.observe(frame, token, allowed=allowed, click=self._click_local_adventure,
                                         progress=lambda message: setattr(session, 'status', message))
                except ValueError:
                    # An unavailable image module is an unreadable optional observation.
                    mode.home_frames = 0
                    ready = False
                except InterruptedError:
                    return True
                if not still_current():
                    return True
                if ready:
                    self._startup_loading = False
                if rpg is not None and mode.entrance_seen and not ready and self.recovery.waiting_until is None:
                    self.recovery.waiting_until = now + 180
            deadline = self.recovery.waiting_until
            current = max(now, time.monotonic())
            if deadline is not None and current >= deadline:
                return super()._observe_page(current)
        if self._startup_loading:
            session.status = '本地客户端仍在加载，等待冒险首页恢复；暂缓首次进房'
            return True
        if rpg is not None and mode.entrance_seen and mode.home_frames < 2:
            session.status = '已识别普通大厅，等待后台进入本地冒险首页；暂缓首次进房'
            return True
        return False

    def _click_local_adventure(self, name, hit, frame, stopped):
        import pywintypes
        if stopped.is_set() or self._battle_in_progress(self.recovery.lobby.pid) or stopped.is_set():
            return False
        try:
            return self._mode_entry.entry._click(name, hit, frame, stopped)
        except InterruptedError:
            raise
        except (OSError, pywintypes.error) as exc:
            raise GameRuntimeFailure(f'{name}后台操作失败：{exc}') from exc

    def _recover_missing_adventure_channel(self, now):
        waiting = super()._recover_missing_adventure_channel(now)
        lobby, bridge, session, launch = self.recovery.lobby, self.bridge, self.session, self._launch
        native, master = bridge.session, self._master_connection()
        pause_generation = self.pause_generation

        def allowed():
            self._sync_pause()
            current = time.monotonic()
            channel_since = self.channel_waiting_since
            deadline = self.recovery.waiting_until
            return (not self.paused and self.pause_generation == pause_generation
                    and not self.stop_event.is_set() and not self.closed.is_set() and not self.workflow_restart_reason
                    and (channel_since is None or current < channel_since + self.stall_seconds)
                    and (deadline is None or current < deadline)
                    and lobby is not None and lobby is self.recovery.lobby and lobby.pid == bridge.pid
                    and bridge is self.bridge and native is not None and native is bridge.session
                    and master[0] is not None and master == self._master_connection() and bridge.rpg_socket is None
                    and not bridge.connection_lost and lobby.is_running()
                    and launch is not None and launch is self._launch and launch.attempt is None
                    and session is self.session and session.running and session.phase == 'idle'
                    and session.pending is None and session.joined_room is None and not session.battle_return_pending)

        if not allowed() or self._battle_in_progress(lobby.pid):
            return waiting
        mode = self._mode_entry
        if now - mode.entry.last_probe < 1.5:
            return waiting
        mode.entry.last_probe = now

        try:
            token = SimpleNamespace(is_set=lambda: not allowed(), wait=self.stop_event.wait)
            ready = mode.step(self.recovery, token, allowed=allowed, click=self._click_local_adventure,
                              progress=lambda message: setattr(session, 'status', message))
        except InterruptedError:
            return waiting  # Preserve the current channel deadline when pausing mid-sample.
        if not allowed():
            return waiting
        if ready:
            session.status = '已确认本地冒险首页，等待游戏自己的冒险频道'
        return waiting or ready or mode.click_sent

    def _keep_game_minimized(self, now):
        return  # The lobby remains in place and the owned battle is on a private desktop.

    def _recover_stuck_battle_return(self, lobby_pid, now):
        return '等待本局 Unity 正常退出，保留后台启动保护'

    def _recover_rift_battle_return(self, lobby_pid, now, battle):
        waiting = '本局 Unity 启动失败，等待确认私有战斗端退出'
        launch, recovery = self._launch, self._room_recovery
        attempt = launch.attempt if launch is not None else None
        if attempt is None or recovery is None:
            return waiting
        bridge, session = self.bridge, self.session
        desktop = launch.background.desktop

        def active():
            return not self.paused and not self.stop_event.is_set() and not self.closed.is_set()

        def current():
            return (active()
                    and launch is self._launch and attempt is launch.attempt
                    and recovery is self._room_recovery and recovery.failed_launch and not recovery.battle_ready
                    and session is self.session is attempt.session and session.running and not session.battle_loaded
                    and (session.target is None or session.target is attempt.target)
                    and (session.joined_room is None or session.joined_room is attempt.target)
                    and recovery.target is attempt.target and recovery.battle == battle
                    and bridge is self.bridge is attempt.bridge
                    and bridge.session is recovery.transport is attempt.native
                    and self._master_connection() == recovery.master == (attempt.master, attempt.master_token)
                    and recovery.lobby is launch.lobby is self.recovery.lobby
                    and bridge.pid == lobby_pid == recovery.lobby.pid and recovery.lobby.is_running()
                    and launch.process == battle == launch.bound_process)

        def allowed():
            # The RPG stream may already have moved; only the original owned process can be closed.
            self._sync_pause()
            if not (current() and is_private_desktop(desktop)
                    and failed_battle_launch(battle, attempt.room) and current()):
                return False
            self._sync_pause()
            return active()

        with self.lifecycle_lock, self.pause_lock, bridge.lock, session.lock:
            self._sync_pause()
            if not current():
                return waiting
            if now - self.last_exit_probe < 1:
                return None
            self.last_exit_probe = now
            return self.battle_exit.recover_stuck_return(
                lobby_pid, self.stop_event, now, desktop, expected_process=battle, allowed=allowed)

    def can_exit_with_pending_cleanup(self):
        """Allow host exit without declaring the old launch or native detach complete."""
        launch, worker = self._launch, self.thread
        try:
            return (self.stop_event.is_set() and self.cleanup_pending and not self.workflow_starting
                    and not self.navigation_active and not self.restore_pending
                    and (worker is None or not worker.is_alive()) and launch is not None
                    and launch.background.can_exit_host(pending_visit=launch.attempt is not None,
                                                        bound_process=launch.bound_process))
        except Exception:
            return False  # Preserve the quit gate when worker or process state cannot be read.

    def _release_game_resources(self):
        launch = self._launch
        if launch is not None:
            self.cleanup_pending = True
            try:
                job = self._cancel_navigation()
                if self.navigation_active and job.thread is not threading.current_thread():
                    job.thread.join(timeout=2)
                with self.session.lock:
                    if not self.navigation_active:
                        self._retire_finished_visit()
                released = not self.navigation_active and launch.close()
            except Exception as exc:
                released = False
                message = f'裂隙后台保护暂无法释放（{type(exc).__name__}）'
            else:
                message = '裂隙后台战斗尚未确认清理，保留本局启动保护'
            if not released:
                if self._cleanup_failure != message:
                    self._cleanup_failure = message
                    self._cleanup_message(message)
                return
            self._launch = None
            self.battle_exit.find_battle = AdventureBattleExit.find_battle
        super()._release_game_resources()
