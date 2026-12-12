"""普通角斗场扫荡插件：常驻大厅挂接，避免每次重新挂接。"""
from __future__ import annotations

import threading
import time

from macroflow.execution.normal_arena_sweep import (
    ARENA_RAID_MAX, NormalArenaSweep, attach, floor_by_id,
)


class NormalArenaService:
    def __init__(self, *, on_log=None, clock=time.monotonic):
        self.client = NormalArenaSweep(timeout=4)
        self.on_log, self.clock = on_log, clock
        self.lock = threading.RLock()
        self.operation_lock = threading.RLock()
        self._attaching = False
        self.closed = threading.Event()
        # Reconnect/attach resets the transport stop flag; user cancellation
        # must survive those connection lifecycle changes.
        self.cancelled = threading.Event()
        self.worker = None
        self.status = '等待挂接游戏大厅'
        self.result = ''
        self.outcome = 'idle'
        self.account = None
        self.pid = None
        self.floor = None

    def _log(self, text):
        with self.lock:
            self.status = text
        if self.on_log is not None:
            try:
                self.on_log(f'[普通角斗场] {text}')
            except Exception:
                pass

    def _numbers(self):
        client = self.client
        try:
            used = client.used_raids()
        except (RuntimeError, KeyError):
            return None, None
        return used, client.remaining()

    def snapshot(self):
        with self.lock:
            used, remaining = self._numbers()
            bridge = self.client.bridge
            return {
                'status': self.status,
                'result': self.result,
                'outcome': self.outcome,
                'account': self.account,
                'pid': self.pid,
                'floor': self.floor,
                'used': used,
                'remaining': remaining,
                'raid_max': ARENA_RAID_MAX,
                'connected': bool(bridge is not None and bridge.master_socket is not None),
                'busy': self.busy(),
            }

    def busy(self):
        worker = self.worker
        return worker is not None and worker.is_alive()

    def attach(self):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('插件已关闭')
            client = self.client
            bridge = client.bridge
            if bridge is not None and (bridge.session is None or bridge.master_socket is None):
                client.close()
            if client.bridge is None:
                attach(client, timeout=60)
            bridge = client.bridge
            self.pid = getattr(bridge, 'pid', None)
            return client

    def refresh(self):
        with self.operation_lock:
            client = self.attach()
            client.refresh()
            with self.lock:
                self.account = client.user['uid'] if client.user else None
                self.floor = client.current_floor()
            return self.snapshot()

    def sweep(self, count=1, *, limit=None):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('插件已关闭')
            if self.worker is not None:
                raise RuntimeError('扫荡正在进行')
            worker = threading.Thread(target=self._run, args=(int(count), limit),
                                      name='MacroFlowNormalArena', daemon=True)
            self.cancelled.clear()
            self.client.stopped.clear()
            self.result = ''
            self.outcome = 'running'
            self.worker = worker
            try:
                worker.start()
            except RuntimeError:
                self.worker = None
                self.outcome = 'error'
                raise

    def attach_async(self, *, reconnect=False):
        """Serialize background account reads and reconnects with the sweep worker."""
        with self.lock:
            if self.busy() or self._attaching or self.closed.is_set():
                return
            self._attaching = True
            self.cancelled.clear()
            self.client.stopped.clear()

        def run():
            try:
                with self.operation_lock:
                    if self.closed.is_set() or self.cancelled.is_set():
                        return
                    if reconnect:
                        self.client.close()
                    if self.closed.is_set():
                        return
                        self.client.stopped.clear()
                    state = self.refresh()
                    if self.cancelled.is_set():
                        self.client.stop()
                        raise InterruptedError('扫荡已停止')
                    self._log(f"已挂接 大厅 #{state['pid']} · 账号 {state['account']}")
            except Exception as exc:
                self._log(f'挂接失败：{exc}')
            finally:
                with self.lock:
                    self._attaching = False

        threading.Thread(target=run, name='MacroFlowNormalArenaAttach', daemon=True).start()

    def _run(self, count, limit):
        try:
            with self.operation_lock:
                if self.closed.is_set() or self.cancelled.is_set() or self.client.stopped.is_set():
                    raise InterruptedError('扫荡已停止')
                client = self.attach()
                if self.cancelled.is_set() or client.stopped.is_set():
                    client.stop()
                    raise InterruptedError('扫荡已停止')
                self._log('同步账号记录')
                done = []
                while True:
                    if client.unknown:
                        raise RuntimeError('上次扫荡结果未知，未重复发送')
                    # Sync once before starting. Later sweeps reuse the scoped
                    # account snapshot and each matched receipt updates quota.
                    if done and client.remaining() == 0:
                        break
                    if not done:
                        client.refresh()
                        if client.remaining() == 0:
                            self.outcome = 'completed'
                            self._log('普通角斗场今日挑战次数已用完，无可扫荡进度'
                                      if client.used_raids() < ARENA_RAID_MAX and client.current_floor() is None
                                      else '普通角斗场今日扫荡次数已用完')
                            return
                    floor_id, swept = client.sweep_auto(count)
                    done.append(floor_id)
                    with self.lock:
                        self.account = client.user['uid'] if client.user else None
                        self.floor = floor_by_id(floor_id)
                    self._log(f'已确认扫荡 {swept} 次：{floor_id}，'
                              f'{client.used_raids()}/{ARENA_RAID_MAX}')
                    if limit is not None and len(done) >= limit:
                        break
                with self.lock:
                    self.outcome = 'completed'
                    self.result = f'本次成功 {len(done)} 次：{done[0]}…{done[-1]}'
                self._log(self.result)
        except InterruptedError:
            self.outcome = 'stopped'
            self._log('扫荡已停止')
        except Exception as exc:
            self.outcome = 'error'
            self._log(f'扫荡未完成：{exc}')
        finally:
            with self.lock:
                self.worker = None

    def stop(self):
        self.cancelled.set()
        self.client.stop()
        self._log('已请求停止')

    def close(self):
        self.closed.set()
        self.cancelled.set()
        worker, self.worker = self.worker, None
        self.client.stop()
        if worker is not None and worker.is_alive():
            worker.join(timeout=5)
        with self.operation_lock:
            self.client.close()
