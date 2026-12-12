"""仓库一键开启服务：挂接大厅、截获登录库存、后台逐项发开箱协议。

Tk 版把线程和状态都塞在窗口类里；这里只暴露可轮询的纯状态，Qt 窗口
负责渲染，执行端不需要 tkinter。
"""
from __future__ import annotations

import queue
import json
import gzip
from pathlib import Path
import threading
import time

from macroflow.execution.warehouse_bridge import WarehouseBridge
from macroflow.execution.reward_popup_cleanup import close_reward_popups
from macroflow.execution.warehouse_protocol import (
    WarehouseInventory, read_cache, write_cache,
)
from macroflow.services.background_diagnostics import report_background_failure
from macroflow.services.role_outfit import RoleOutfitService

ATTACH_INTERVAL = 2.0
CLAIM_RETRY_INTERVAL = 15.0


def lobby_pid():
    from macroflow.execution.adventure_recovery import game_processes
    pids = [process.pid for process in game_processes({'airlobbypreloader.exe'})]
    if len(pids) > 1:
        raise RuntimeError('检测到多个游戏大厅，请只保留要开启仓库的一个')
    return pids[0] if pids else None


class WarehouseService:
    """Owns the Frida bridge and one attach thread; callers poll snapshot()."""

    def __init__(self, *, busy_provider=None, on_message=None, autostart: bool = True,
                 auto_claim: bool = False, enable_outfit: bool = False) -> None:
        self.inventory = WarehouseInventory(persist=self._persist)
        self.catalog = {}
        catalog_error = ""
        try:
            with gzip.open(Path(__file__).parents[1] / "execution" / "warehouse_catalog.json.gz", "rt", encoding="utf-8") as catalog:
                self.catalog = json.load(catalog)
        except (OSError, ValueError, EOFError):
            catalog_error = "礼包名称目录读取失败，请恢复源码中的 warehouse_catalog.json.gz"
        cached = read_cache()
        if cached:
            self.inventory.load(cached["items"], cached["captured"], account_uid=cached.get('account_uid'))
        self.bridge = WarehouseBridge(self.inventory)
        self.stop_event = threading.Event()
        self._claim_lock = threading.RLock()
        self.claim_busy = threading.Event()
        self.messages: queue.Queue[str] = queue.Queue(maxsize=20)
        self._last_message = None
        self.closed = False
        self._listener_stop = threading.Event()
        self.listener: threading.Thread | None = None
        self.worker: threading.Thread | None = None
        self.busy_provider = busy_provider or (lambda: False)
        self.outfit = RoleOutfitService(self) if enable_outfit else None
        if self.outfit is not None:
            self.bridge.outfit_observer = self.outfit.observe
        self.on_message = on_message
        # 自动领取同时追踪登录修订和后续库存推送，不漏掉开箱/领奖后新增的礼包。
        # 重试间隔必须有，否则「大厅没挂上 / 宿主在忙」会被每轮监听刷成日志。
        self.auto_claim = auto_claim
        self.claimed_revision = self.inventory.revision
        self.claimed_update_seq = self.inventory.update_seq
        self._claim_retry_at = 0.0
        self._claim_skip_reason = ""
        if catalog_error:
            self._emit(catalog_error)
        if autostart:
            self.start_listening()

    def start_listening(self) -> None:
        """Application-owned listener; opening/closing a dialog never owns it."""
        if self.closed:
            raise RuntimeError("插件已关闭")
        if self.listener is None:
            self.listener = threading.Thread(
                target=self.watch_lobby, name="MacroFlowWarehouseAttach", daemon=True,
            )
            self.listener.start()

    def _persist(self, captured, items) -> None:
        try:
            write_cache(items, captured, account_uid=self.inventory.account_uid)
        except OSError:
            pass  # 缓存只影响下次启动的便利性。

    def item_name(self, item) -> str:
        """Names are keyed by StorageBean.type/tid, never by shop_item.type."""
        return self.catalog.get(str(item["type"]), {}).get(
            str(item["tid"]), f"未收录的礼包（模板 {item['tid']}）",
        )

    def _emit(self, text: str) -> None:
        if text == self._last_message:
            return
        self._last_message = text
        try:
            self.messages.put_nowait(text)
        except queue.Full:
            try:
                self.messages.get_nowait()
            except queue.Empty:
                pass
            try:
                self.messages.put_nowait(text)
            except queue.Full:
                pass
        if self.on_message is not None:
            try:
                self.on_message(text)
            except Exception:
                pass

    def watch_lobby(self) -> None:
        while not self.closed:
            try:
                if self.bridge.session is None:
                    pid = lobby_pid()
                    if pid is not None:
                        try:
                            self.bridge.connect(pid)
                            self._emit(f"已挂接游戏大厅 PID {pid}")
                        except Exception as exc:
                            self._emit(f"挂接大厅失败：{exc}")
                self._claim_after_login()
            except Exception as exc:
                self._emit(f"挂接大厅失败：{exc}")
            # 关闭时不必再等满一个轮询间隔（挂接尝试可能刚失败）。
            self._listener_stop.wait(ATTACH_INTERVAL)

    def _claim_after_login(self) -> None:
        """登录或库存增量到手后开箱；用户停止后等新登录再自动开始。"""
        with self._claim_lock:
            if not self.auto_claim or self.closed:
                return
            revision, update_seq = self.inventory.revision, self.inventory.update_seq
            if ((revision == self.claimed_revision
                 and (update_seq == self.claimed_update_seq or self.stop_event.is_set()))
                    or self.claim_busy.is_set() or time.monotonic() < self._claim_retry_at):
                return
            try:
                self.start()
            except RuntimeError as exc:  # 未挂接 / 业务连接还没起来 / 宿主正在跑任务
                self._claim_retry_at = time.monotonic() + CLAIM_RETRY_INTERVAL
                if str(exc) != self._claim_skip_reason:
                    self._claim_skip_reason = str(exc)
                    self._emit(f"登录后未能自动领取：{exc}")
                return
            # Capture before the worker starts so a concurrent push cannot be lost.
            self.claimed_revision = revision
            self.claimed_update_seq = update_seq
            self._claim_skip_reason = ""

    def busy(self) -> bool:
        return (
            bool(self.busy_provider())
            or self.claim_busy.is_set()
            or (self.outfit is not None and self.outfit.busy())
            or bool(self.inventory.snapshot()["busy"])
        )

    def _prepare_batch(self, expected_revision=None):
        with self._claim_lock:
            return self._prepare_locked(expected_revision)

    def _prepare_locked(self, expected_revision):
        if self.closed:
            raise RuntimeError("插件已关闭")
        if self.busy():
            raise RuntimeError("请先停止正在执行的脚本、工作流或录制")
        revision = self.inventory.revision if expected_revision is None else expected_revision
        if self.bridge.session is None:
            raise RuntimeError("尚未挂接游戏大厅，请先启动并登录游戏大厅")
        if self.bridge.socket is None:
            raise RuntimeError("尚未识别大厅业务连接，请在大厅里稍等片刻")
        self.inventory.require_revision(revision)
        self.stop_event.clear()
        self.claim_busy.set()
        self._emit("正在开启仓库中的礼包，F12 可停止")
        return self.bridge.pid, revision

    def _execute_batch(self, pid, revision) -> int:
        def send(name, params):
            if self.stop_event.is_set() or self.closed:
                raise InterruptedError("已停止")
            self.bridge.send(name, params, expected_revision=revision)

        confirmed = 0

        def progress(total):
            nonlocal confirmed
            confirmed = total
            self._emit(f"已确认开启 {total} 个")

        try:
            while True:
                batch_base = confirmed
                try:
                    count = self.inventory.open_all(send, self.stop_event,
                        progress=lambda total: progress(batch_base + total), expected_revision=revision)
                    confirmed = batch_base + count
                finally:
                    if (confirmed > batch_base and self.inventory.revision == revision
                            and not self.stop_event.is_set() and not self.closed):
                        close_reward_popups(pid, self.stop_event, progress=self._emit)
                # Finalization can itself deliver further gifts. Complete only
                # after checking the inventory again, without a fixed round cap.
                self.inventory.require_revision(revision)
                if not count or not self.inventory.openable():
                    break
            self._emit(f"完成：共开启 {confirmed} 个礼包")
            return confirmed
        except Exception as exc:
            if not self.stop_event.is_set():
                report_background_failure('warehouse', exc)
            raise
        finally:
            self.claim_busy.clear()

    def claim(self, *, expected_revision=None) -> int:
        """One synchronous batch, including receipt cleanup; errors propagate."""
        return self._execute_batch(*self._prepare_batch(expected_revision))

    def start(self) -> None:
        pid, revision = self._prepare_batch()

        def execute():
            try:
                self._execute_batch(pid, revision)
            except InterruptedError:
                self._emit("已停止")
            except Exception as exc:
                self._emit(str(exc))

        self.worker = threading.Thread(
            target=execute, name="MacroFlowWarehouseOpen", daemon=True,
        )
        try:
            self.worker.start()
        except Exception:
            self.claim_busy.clear()
            raise

    def drain_messages(self) -> list[str]:
        messages: list[str] = []
        while True:
            try:
                messages.append(self.messages.get_nowait())
            except queue.Empty:
                return messages

    def stop(self) -> None:
        # Cancel this login's queued retry as well as its active worker. A new
        # login still follows auto_claim; an explicit start remains available.
        with self._claim_lock:
            self.claimed_revision = self.inventory.revision
            self.stop_event.set()
            if self.outfit is not None:
                self.outfit.stop()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._listener_stop.set()
        self.stop()

        def disconnect():
            try:
                self.bridge.close()
            except Exception:
                pass  # 进程已退出时没有可卸载的钩子。
        threading.Thread(
            target=disconnect, name="MacroFlowWarehouseDetach", daemon=True,
        ).start()
