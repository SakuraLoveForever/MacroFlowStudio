"""Monitor battle TCP and recover an AIR crash while the app is idle."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

import psutil

from .adventure_battle_exit import battle_loading_tcp_eof, battle_tcp_connections
from .flash_crash_protocol import check_flash_crash


TARGET_PROCESS = "SSJJ_BattleClient_Unity.exe"
CHECK_INTERVAL_SECONDS = 5
# 战斗端刚拉起时会先有个「等待对手 / 加载资源」的空窗，连接表统计从启动时刻
# 起这么久之后才算有效：太短会把「还没连上」当成掉线。
CONNECTION_GRACE_SECONDS = 60
# 连续多少次异常才结束战斗端：单次抖动（加载、切图、服务器瞬断）不算掉线。
CONSECUTIVE_FAILURES = 3


class DisconnectMonitor:
    def __init__(self, log: Callable[[str], None], *, playback_busy=None,
                 on_confirmed_disconnect: Callable[[str], None] | None = None):
        self.log = log
        self.playback_busy = playback_busy
        # 确认断线（已终止战斗端）后通知宿主，便于立刻重跑工作流而不是等下一步失败。
        self.on_confirmed_disconnect = on_confirmed_disconnect
        self._flash_status = None
        self._stop = threading.Event()
        self._stop.set()
        self._failures = {}
        self._connected = set()

    def start(self) -> None:
        if not self._stop.is_set():
            return
        # Each run owns its event: re-enabling cannot revive an old scan.
        self._stop = threading.Event()
        self._failures = {}
        self._connected = set()
        threading.Thread(target=self._run, args=(self._stop,),
                         name="battle-disconnect-monitor", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._failures = {}
        self._connected = set()

    def _run(self, stop: threading.Event) -> None:
        while not stop.wait(CHECK_INTERVAL_SECONDS):
            try:
                self.check_once(stop)
            except (psutil.Error, OSError) as exc:
                if stop.is_set():
                    return
                self._failures.clear()
                self.log(f"断线检测失败：{exc}")

    def check_once(self, stop: threading.Event) -> None:
        now = time.time()
        # Keep an old cancelled scan's counters separate from a newly enabled run.
        failures = self._failures
        connected = self._connected
        seen = set()
        for process in psutil.process_iter():
            if stop.is_set():
                return
            identity = None
            try:
                if process.name().casefold() != TARGET_PROCESS.casefold():
                    continue
                created = process.create_time()
                identity = (process.pid, created)
                seen.add(identity)
                # Loading clients have no reliable connection evidence yet.
                if created is None or now - created <= CONNECTION_GRACE_SECONDS:
                    failures.pop(identity, None)
                    continue
                connections = battle_tcp_connections(process)
                if stop.is_set():
                    return
                # Listening/closing sockets do not invalidate a live remote connection.
                if any(item.raddr and item.status == psutil.CONN_ESTABLISHED
                       for item in connections):
                    connected.add(identity)
                    failures.pop(identity, None)
                    continue
                # A connection can open and close entirely within the startup grace period.
                log_eof = None
                if identity not in connected:
                    log_eof = battle_loading_tcp_eof(process)
                    if log_eof is None:
                        failures.pop(identity, None)
                        continue
                count, previous_log_eof = failures.get(identity, (0, None))
                count = count + 1 if previous_log_eof == log_eof else 1
                failures[identity] = count, log_eof
                reason = (", ".join(sorted({item.status for item in connections}))
                          or "无有效 TCP 连接")
                if log_eof is not None:
                    reason += f"；启动日志 {log_eof[0]} 登录，{log_eof[1]} 加载时收到 TCP EOF"
                if count < CONSECUTIVE_FAILURES:
                    if count == 1:
                        self.log(f"断线检测：战斗端 {TARGET_PROCESS}（PID {process.pid}）连接异常"
                                 f"（{reason}），连续 {CONSECUTIVE_FAILURES} 次异常才结束。")
                    continue
                if stop.is_set():
                    return
                # psutil.kill checks process identity before terminating, preventing PID reuse.
                process.kill()
                message = (f"断线检测：战斗端 {TARGET_PROCESS} 连续 {count} 次连接异常"
                           f"（PID {process.pid}；{reason}），已结束。")
                self.log(message)
                if self.on_confirmed_disconnect is not None:
                    try:
                        self.on_confirmed_disconnect(message)
                    except Exception as exc:  # 回调失败不能拖垮监控线程
                        self.log(f"断线处理回调失败：{exc}")
                failures.pop(identity, None)
                connected.discard(identity)
            except psutil.NoSuchProcess:
                failures.pop(identity, None)
                connected.discard(identity)
            except (psutil.Error, OSError) as exc:
                # An unreadable connection table is not evidence of disconnection.
                failures.pop(identity, None)
                if stop.is_set():
                    return
                self.log(f"断线检测：无法检查或结束战斗端 PID {process.pid}：{exc}")
        for identity in list(failures):
            if identity not in seen:
                failures.pop(identity, None)
        connected.intersection_update(seen)
        status = check_flash_crash(stop, relogin=True, blocked=self.playback_busy)
        if status == "sent":
            self.log("断线检测：检测到 FlashPlayer 崩溃，已调用客户端重新登陆。")
        elif status == "failed":
            self.log("断线检测：检测到 FlashPlayer 崩溃，客户端重新登陆调用失败。")
        elif status == "unavailable" and self._flash_status != status:
            self.log("断线检测：检测到 FlashPlayer 崩溃，客户端重新登陆入口不可用。")
        elif status == "missing_dependency" and self._flash_status != status:
            self.log("断线检测：FlashPlayer 崩溃恢复缺少 websocket-client，请安装项目依赖。")
        self._flash_status = status
