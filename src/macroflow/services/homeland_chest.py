"""Independent resident chest loop; material choices never change automatically."""
import time
from collections.abc import Mapping

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.homeland_chest import (
    ChestStatePending, HomelandChestClient, MATERIALS, MaterialShortage, resolve_slots, validate_slots,
)
from macroflow.execution.lobby_rewards import lobby_pid
from .homeland import load_history


class ChestLoop:
    def __init__(self, *, clock, warehouse, client, state, persist, selected_slots=None):
        self.client = client or HomelandChestClient(clock=clock)
        self.clock, self.warehouse, self.persist = clock, warehouse, persist
        self.slots = [None] * 5
        self.enabled = self.running = self.busy = False
        self.closed = False
        self.refresh_requested = False
        self._claimed_cycle = None
        self.cycles = 0
        self.history = []
        self.next_action_at = self.retry_at = self.last_claimed_at = None
        self.status = '选择材料，开始后台宝箱探索'
        if isinstance(state, Mapping):
            try:
                self.slots = validate_slots(state.get('slots'))
                self.enabled = state.get('enabled') is True
            except ValueError:
                pass
            claimed = state.get('last_claimed_at')
            if type(claimed) in (int, float) and 0 <= claimed < float('inf'):
                self.last_claimed_at = claimed
            cycles = state.get('cycles')
            if type(cycles) is int and cycles >= 0:
                self.cycles = cycles
            self.history = load_history(state.get('history'))
        if selected_slots is not None:
            try:
                self.slots = validate_slots(selected_slots)
                self.enabled = True
            except ValueError:
                pass

    def state(self):
        return {'enabled': self.enabled, 'slots': list(self.slots), 'last_claimed_at': self.last_claimed_at,
                'cycles': self.cycles, 'history': [dict(row) for row in self.history]}

    def _record(self, kind, detail='', *, slots=None):
        stamp = time.time()
        self.history.append({'kind': kind, 'at': stamp,
                             'slots': list(self.slots if slots is None else slots), 'detail': detail})
        del self.history[:-100]
        if kind == 'claimed':
            self.cycles += 1
            self.last_claimed_at = stamp
        self.persist()

    def start(self, slots):
        slots = validate_slots(slots)
        if self.busy and not self.running:
            raise RuntimeError('宝箱探索仍在运行或停止中')
        if self.client.unknown:
            raise RuntimeError('上次宝箱请求结果不明，请重新连接大厅后刷新')
        self.slots = slots
        if self.running:
            self.persist()
            return
        self.running = self.enabled = True
        self.next_action_at = self.retry_at = None
        self.client.stopped.clear()
        self.status = '等待同步宝箱与材料库存'
        self.persist()

    def stop(self):
        self.running = self.enabled = False
        self.next_action_at = self.retry_at = None
        self.client.stop()
        self.status = '已停止宝箱循环探索'
        self.persist()

    def resume(self):
        if not self.enabled or self.running:
            return False
        self.start(self.slots)
        return True

    def inventory(self, *, verify_cache=False):
        client_bridge = self.client.bridge
        own = self.client.inventory.snapshot()
        if own['ready'] and own.get('live'):
            return own, None
        warehouse = self.warehouse
        if warehouse is None or client_bridge is None:
            raise RuntimeError('等待本次登录的材料库存')
        bridge = warehouse.bridge
        # A matching OS process and TCP socket identify the game account connection;
        # Frida Session objects belong to different instrumentation attachments.
        master_socket = client_bridge.master_socket
        if (bridge.session is None or bridge.pid != client_bridge.pid or master_socket is None
                or bridge.socket not in (None, master_socket)):
            raise RuntimeError('材料库存与宝箱大厅连接不一致')
        state = warehouse.inventory.snapshot()
        if not state['ready']:
            raise RuntimeError('等待本次登录的材料库存，请重新登录大厅同步')
        owner = state.get('account_uid')
        context = self.client.mutation_context()
        if verify_cache and owner is not None and (
                bridge.socket is None or (not state.get('live') and context is None)):
            self.client.refresh_inventory_account()
            return self.inventory()
        if bridge.socket is None:
            raise RuntimeError('等待确认材料库存的大厅连接')
        if state.get('live'):
            return state, None
        if owner is None:
            raise RuntimeError('材料库存缓存缺少账号归属，请重新登录大厅同步')
        if context is None or context[0] != owner:
            raise RuntimeError('等待与当前账号匹配的材料库存')
        return state, context

    def _cached_stock_matches(self, context, slots, storage_ids):
        if not self.running or self.closed or self.slots != slots:
            return False
        try:
            stock, current_context = self.inventory()
            return current_context == context and resolve_slots(slots, stock['items']) == storage_ids
        except (RuntimeError, MaterialShortage):
            return False

    def request_refresh(self):
        self.refresh_requested = True

    def _check_claim_clearance(self, cycle):
        claimed_cycle, self._claimed_cycle = self._claimed_cycle, None
        if cycle is not None and cycle == claimed_cycle:
            raise ValueError('领取已确认但宝箱状态尚未清除，未重复领取')

    def tick(self):
        if self.closed or (not self.running and not self.refresh_requested) or self.busy:
            return
        if self.retry_at is not None and self.clock() < self.retry_at:
            return
        self.retry_at = None
        self.busy = True
        generation = self.client.generation
        try:
            client = self.client
            if client.unknown and self.running:
                raise ValueError('上次宝箱请求结果不明，请重新连接大厅并刷新')
            bridge = client.bridge
            if bridge is not None and bridge.session is None:
                client.close()
                client.invalidate('大厅连接已断开')
                bridge = None
            if bridge is None:
                pid = lobby_pid()
                if pid is None:
                    self.status = '等待游戏大厅连接，宝箱循环将自动恢复'
                    self.retry_at = self.clock() + 5
                    return
                bridge = AdventureBridge(client)
                client.bridge = bridge
                bridge.connect(pid)
            client.stopped.clear()
            if bridge.master_socket is None:
                bridge.probe_master(client.stopped)
                self.status = '等待识别宝箱大厅账号连接'
                self.retry_at = self.clock() + 5
                return
            if self.next_action_at is not None and client.ready:
                try:
                    self.next_action_at = client.chest_due_at()
                except ChestStatePending:
                    self.next_action_at = None
            if self.next_action_at is not None and client.ready and self.clock() < self.next_action_at:
                return
            client.refresh()
            cycle, due = client.chest_schedule()
            self.refresh_requested = False
            if not self.running:
                self.status = '宝箱与账号状态已同步；未探索或领取'
                return
            self._check_claim_clearance(cycle)
            if due is not None and self.clock() >= due:
                self.status = '正在后台领取宝箱，等待确认'
                self._claimed_cycle = client.claim_chest()
                self._record('claimed')
                if not self.running:
                    return
                client.refresh()
                cycle, due = client.chest_schedule()
                self._check_claim_clearance(cycle)
            if due is not None:
                self.next_action_at = due
                self.status = '探索中，完成后自动领取并按原材料续造'
                return
            if not self.running:
                return
            stock, context = self.inventory(verify_cache=True)
            selected_slots = list(self.slots)
            storage_ids = resolve_slots(selected_slots, stock['items'])
            if not self.running:
                return
            self.status = '正在后台探索宝箱，等待确认'
            if context is None:
                client.search_chest(storage_ids)
            else:
                client.search_chest(storage_ids, context=context,
                                    before_post=lambda: self._cached_stock_matches(context, selected_slots, storage_ids),
                                    post_scope=self.warehouse.inventory.condition)
            self._record('started', slots=selected_slots)
            if not self.running:
                return
            self.next_action_at = client.chest_due_at()
            if self.next_action_at is None:
                raise ValueError('宝箱开始后冷却未同步，已停止以免重复消耗')
            self.status = '探索中，完成后自动领取并按原材料续造'
        except Exception as exc:
            if self.closed:
                return
            self.next_action_at = None
            if not self.client.unknown and self.running and (
                    isinstance(exc, (OSError, TimeoutError)) or self.client.stopped.is_set()
                    or generation != self.client.generation):
                details = str(exc)
                try:
                    self.client.close()
                except Exception as cleanup_error:
                    details += f'；释放旧连接失败：{cleanup_error}'
                finally:
                    self.client.invalidate(details)
                self.retry_at = self.clock() + 5
                self.status = f'等待宝箱大厅连接，自动重试：{details}'
            elif (not self.client.unknown and (self.running or self.refresh_requested)
                  and isinstance(exc, ChestStatePending)):
                self.retry_at = self.clock() + 5
                self.status = str(exc)
            elif not self.client.unknown and self.running and (
                    isinstance(exc, (MaterialShortage, SendContextChanged))
                    or isinstance(exc, RuntimeError) and '库存' in str(exc)):
                self.retry_at = self.clock() + 5
                self.status = str(exc)
            else:
                self.running = self.enabled = False
                self.refresh_requested = False
                self.retry_at = None
                self.status = f'宝箱已停止：{exc}'
                self._record('failed', str(exc))
        finally:
            self.busy = False

    def snapshot(self):
        try:
            stock, _ = self.inventory()
            items = stock['items']
            inventory_ready = True
        except RuntimeError:
            items, inventory_ready = [], False
        amounts = {row['tid']: sum(item['amount'] for item in items if item['type'] == 3 and item['tid'] == row['tid']) for row in MATERIALS}
        status = self.status
        with self.client.condition:
            ready = self.client.ready
            try:
                cycle, due = self.client.chest_schedule() if ready else (None, None)
            except ChestStatePending as exc:
                ready, cycle, due = False, None, None
                if self.running and not self.client.unknown:
                    status = str(exc)
        started = cycle[1] / 1000 if cycle is not None else None
        phase = ('failed' if self.client.unknown else 'stopped' if not self.running else
                 'waiting' if due is None else 'making' if self.clock() < due else 'claimable')
        return {'running': self.running, 'busy': self.busy, 'slots': list(self.slots),
                'resume_enabled': self.enabled, 'status': status, 'cycles': self.cycles,
                'history': [dict(row) for row in self.history], 'phase': phase,
                'started_at': started, 'ready_at': None if started is None else started + 86400,
                'retry_in': None if self.retry_at is None else max(0, self.retry_at - self.clock()),
                'last_claimed_at': self.last_claimed_at, 'unknown': self.client.unknown,
                'ready': ready, 'inventory_ready': inventory_ready,
                'options': [{**row, 'amount': amounts[row['tid']]} for row in MATERIALS],
                'next_action_in': None if due is None else max(0, due - self.clock())}

    def close(self):
        self.closed = True
        self.running = False
        self.client.close()
