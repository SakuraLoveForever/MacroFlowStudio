"""Two independent homeland recipes, confirmed claims and immediate continuation."""
from __future__ import annotations

import threading
import time
import math
from collections.abc import Mapping

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.homeland import HomelandClient
from macroflow.execution.lobby_rewards import lobby_pid
from macroflow.services.background_diagnostics import report_background_failure


def load_history(value):
    if not isinstance(value, list):
        return []
    return [dict(row) for row in value[-100:] if isinstance(row, dict)
            and row.get('kind') in ('started', 'claimed', 'failed')
            and type(row.get('at')) in (int, float)
            and math.isfinite(row['at']) and row['at'] >= 0]


class HomelandService:
    def __init__(self, *, client=None, clock=time.monotonic, autostart=False,
                 resume_state=None, persist_state=None, warehouse=None, chest_client=None,
                 selected_recipe_ids=None, chest_slots=None):
        self.client = client if client is not None else HomelandClient(clock=clock)
        self.clock = clock
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.close_done = threading.Event()
        self.refresh_requested = threading.Event()
        self.listener = None
        self.running = False
        self.busy = False
        self.resume_requested = False
        self.selected_recipe_ids = []
        self.active_recipe_ids = [None, None]
        self.settling_claim_ids = set()
        self.recipe_errors = {}
        self.history = []
        self.recipe_progress = {}
        self.next_action_at = None
        self.retry_at = None
        self.generation = None
        self.cycles = 0
        self.persist_state = persist_state
        self.persistence_error = ''
        self.resume_enabled = False
        self.last_claimed_recipe_id = None
        self.last_claimed_at = None
        if isinstance(resume_state, Mapping):
            try:
                self.selected_recipe_ids = self._validate_recipes(resume_state.get('recipe_ids'), allow_empty=True)
                self.resume_enabled = resume_state.get('enabled') is True
            except ValueError:
                pass
            try:
                active = self._validate_recipes(resume_state.get('active_recipe_ids'), allow_empty=True)
                self.active_recipe_ids[:len(active)] = active
            except ValueError:
                pass
            settling = resume_state.get('settling_claim_ids')
            if isinstance(settling, list):
                self.settling_claim_ids = {value for value in settling
                                           if type(value) is int and value in self.client.catalog}
            claimed_id = resume_state.get('last_claimed_recipe_id')
            if type(claimed_id) is int and claimed_id in self.client.catalog:
                self.last_claimed_recipe_id = claimed_id
            claimed_at = resume_state.get('last_claimed_at')
            if type(claimed_at) in (int, float) and math.isfinite(claimed_at) and claimed_at >= 0:
                self.last_claimed_at = float(claimed_at)
            self.history = load_history(resume_state.get('history'))
            progress = resume_state.get('recipe_progress')
            if isinstance(progress, Mapping):
                for key, row in progress.items():
                    if not isinstance(key, str) or not key.isdecimal() or int(key) not in self.client.catalog or not isinstance(row, Mapping):
                        continue
                    stamp, cycles = row.get('last_claimed_at'), row.get('cycles')
                    if type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0 and type(cycles) is int and cycles >= 0:
                        self.recipe_progress[int(key)] = {'last_claimed_at': stamp, 'cycles': cycles}
            self.cycles = sum(row['cycles'] for row in self.recipe_progress.values())
        # A saved selection starts automatically in each new application session.
        if selected_recipe_ids is not None:
            if isinstance(resume_state, Mapping) and 'active_recipe_ids' in resume_state:
                self.resume_enabled = bool(self.selected_recipe_ids)
            else:
                try:
                    self.selected_recipe_ids = self._validate_recipes(selected_recipe_ids)
                    self.resume_enabled = True
                except ValueError:
                    pass
        from .homeland_chest import ChestLoop
        self.chest = ChestLoop(clock=clock, warehouse=warehouse, client=chest_client,
            state=resume_state.get('chest') if isinstance(resume_state, Mapping) else None, persist=self._persist,
            selected_slots=chest_slots)
        self.status = '选择配方，开始后台循环制作'
        if autostart:
            self.start_listening()

    def start_listening(self):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('荣光号插件已关闭')
            if self.listener is not None:
                return
            self.listener = threading.Thread(target=self._listen, name='MacroFlowHomeland', daemon=True)
            self.listener.start()

    def request_refresh(self):
        self.chest.request_refresh()
        with self.lock:
            self.refresh_requested.set()
        self.start_listening()

    def _state(self):
        return {
            'chest': self.chest.state(),
            'enabled': bool(self.resume_enabled),
            'recipe_ids': list(self.selected_recipe_ids),
            'active_recipe_ids': list(self.active_recipe_ids),
            'settling_claim_ids': sorted(self.settling_claim_ids),
            'history': [dict(row) for row in self.history],
            'recipe_progress': {str(key): dict(row) for key, row in self.recipe_progress.items()},
            'last_claimed_recipe_id': self.last_claimed_recipe_id,
            'last_claimed_at': self.last_claimed_at,
        }

    def _persist(self):
        if self.persist_state is not None:
            with self.lock:
                try:
                    self.persist_state(self._state())
                except Exception as exc:
                    self.persistence_error = f'荣光号状态保存失败：{exc}'
                else:
                    self.persistence_error = ''

    def resume(self):
        chest_resumed = self.chest.resume()
        if chest_resumed:
            self.start_listening()
        with self.lock:
            if not self.resume_enabled or not self.selected_recipe_ids:
                return chest_resumed
            if self.closed.is_set() or self.running or self.resume_requested:
                return False
            self._request_start()
        self.start_listening()
        return True

    def _validate_recipes(self, recipe_ids, *, allow_empty=False):
        if not isinstance(recipe_ids, (list, tuple)) or len(recipe_ids) > 2:
            raise ValueError('请选择一到两个荣光号配方')
        ids = [recipe_id for recipe_id in recipe_ids if recipe_id is not None]
        if not ids and not allow_empty:
            raise ValueError('请选择一到两个荣光号配方')
        if any(type(recipe_id) is not int or recipe_id not in self.client.catalog for recipe_id in ids) or len(set(ids)) != len(ids):
            raise ValueError('请选择有效且不重复的荣光号配方')
        choices = list(recipe_ids)
        while choices and choices[-1] is None:
            choices.pop()
        return choices

    def _select_recipes(self, recipe_ids):
        for slot, previous in enumerate(self.selected_recipe_ids):
            selected = recipe_ids[slot] if slot < len(recipe_ids) else None
            if previous != selected and self.active_recipe_ids[slot] is None and previous not in self.active_recipe_ids:
                self.active_recipe_ids[slot] = previous
        self.selected_recipe_ids = recipe_ids
        self.next_action_at = None

    def set_recipes(self, recipe_ids):
        recipe_ids = self._validate_recipes(recipe_ids, allow_empty=True)
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('荣光号插件已关闭')
            if recipe_ids == self.selected_recipe_ids:
                return
            first_selection = (not self.selected_recipe_ids and not any(self.active_recipe_ids)
                               and not self.client.unknown)
            self._select_recipes(recipe_ids)
            if not recipe_ids:
                self._stop_workbench()
            elif first_selection:
                self._request_start()
        self._persist()

    def _activate(self):
        self.running = True
        self.resume_requested = False
        self.retry_at = self.generation = None
        self.recipe_errors.clear()
        self.refresh_requested.set()

    def _request_start(self):
        self.resume_enabled = True
        self.next_action_at = None
        if not self.running:
            self.status = '等待同步荣光号状态'
            if self.busy or self.client.unknown:
                self.resume_requested = True
            else:
                self._activate()

    def start(self, recipe_ids=None):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('荣光号插件已关闭')
            if recipe_ids is not None:
                if type(recipe_ids) is int:
                    recipe_ids = [recipe_ids]
                self._select_recipes(self._validate_recipes(recipe_ids))
            if not self.selected_recipe_ids:
                return
            self._request_start()
        self._persist()

    def start_chest(self, slots):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('荣光号插件已关闭')
            self.chest.start(slots)
        self.start_listening()

    def stop_chest(self):
        with self.lock:
            self.chest.stop()

    def stop(self):
        self.stop_workbench()
        self.stop_chest()

    def stop_workbench(self):
        with self.lock:
            self._stop_workbench()
        self._persist()

    def _stop_workbench(self):
        self.resume_enabled = self.running = self.resume_requested = False
        self.next_action_at = self.retry_at = None
        self.refresh_requested.clear()
        self.status = '已停止荣光号循环制作'
        self.client.stop()

    def _attach(self):
        bridge = self.client.bridge
        if bridge is not None and bridge.session is None:
            bridge.close()
            self.client.bridge = None
            self.client.invalidate('大厅连接已断开，请重新启动循环')
            if self.running:
                raise RuntimeError(self.client.reason)
        if self.client.bridge is None:
            pid = lobby_pid()
            if pid is None:
                self.status = '等待游戏大厅进程，请先登录游戏'
                return False
            with self.lock:
                if self.closed.is_set() or self.client.stopped.is_set():
                    return False
                bridge = AdventureBridge(self.client)
                self.client.bridge = bridge
            try:
                bridge.connect(pid)
            except Exception:
                self.client.bridge = None
                bridge.close()
                raise
        bridge = self.client.bridge
        if bridge.master_socket is None:
            bridge.probe_master(self.client.stopped)
            self.status = '已连接大厅，等待识别账号连接'
            return False
        return True

    def _retire_uncertain_bridge(self):
        client = self.client
        bridge = client.bridge
        if (bridge is None or not client.unknown
                or bridge.session is not None and bridge.session is not client.unknown_session):
            return True
        try:
            # Keep ownership of this bridge until native detach is confirmed.
            bridge.close()
        except Exception as exc:
            with self.lock:
                if self.running:
                    self.retry_at = self.clock() + 5
                    self.status = f'等待旧大厅连接释放：{exc}'
            return False
        with self.lock:
            if self.closed.is_set() or client.bridge is not bridge:
                return False
            client.bridge = None
            client.invalidate('已释放上次结果不明的大厅连接，等待重新同步')
            if not self.running:
                return False
            client.stopped.clear()
        return True

    def _wait_for_connection(self, reason):
        details = str(reason)
        try:
            self.client.close()
        except Exception as exc:
            details += f'；释放旧连接失败：{exc}'
        finally:
            self.client.invalidate(details)
        with self.lock:
            if not self.running or self.closed.is_set():
                return
            self.next_action_at = None
            self.generation = None
            self.retry_at = self.clock() + 5
            self.refresh_requested.set()
            self.status = f'等待游戏大厅连接，自动重试：{details}'

    def _listen(self):
        while not self.closed.is_set():
            self.tick()
            self.closed.wait(.5)

    def tick(self):
        try:
            self._tick_workbench()
        finally:
            if not self.closed.is_set():
                self.chest.tick()

    def _tick_workbench(self):
        with self.lock:
            if self.closed.is_set() or self.busy:
                return
            if self.resume_requested:
                self._activate()
            if not self.running and not self.refresh_requested.is_set():
                return
            if self.retry_at is not None and self.clock() < self.retry_at:
                return
            self.busy = True
            self.client.stopped.clear()
        state = None
        unknown_session = self.client.unknown_session
        try:
            if self.running and not self._retire_uncertain_bridge():
                return
            state = self.client.snapshot()
            if self.running and self.generation is not None and state['generation'] != self.generation:
                if state['unknown']:
                    raise RuntimeError(state['reason'])
                self._wait_for_connection(state['reason'])
                return
            try:
                attached = self._attach()
            except Exception as exc:
                if not self.running:
                    raise
                self._wait_for_connection(exc)
                return
            with self.lock:
                if self.closed.is_set() or self.client.stopped.is_set():
                    return
                if not attached:
                    self.retry_at = self.clock() + 5
                    return
                self.retry_at = None
                refresh = self.refresh_requested.is_set()
                self.refresh_requested.clear()
                running = self.running
                if running:
                    if self.generation is None:
                        self.generation = self.client.generation
                    if not refresh and self.next_action_at is not None and self.client.ready:
                        with self.client.condition:
                            # Preserve the poll deadline if no server timer is available.
                            due = self._next_due_at()
                            if due is not None:
                                self.next_action_at = min(self.next_action_at, due)
                    if not refresh and self.next_action_at is not None and self.clock() < self.next_action_at:
                        return
            if not running:
                if refresh:
                    self._refresh_workbench()
                    with self.lock:
                        if not self.resume_requested and not self.client.stopped.is_set():
                            self.status = '配方与账号状态已同步；未制作或领取'
                return
            self._cycle()
        except Exception as exc:
            if self.closed.is_set():
                return
            still_reconciling = unknown_session is not None and self.client.unknown_session is unknown_session
            if self.running and (still_reconciling or not self.client.unknown) and (
                    isinstance(exc, (OSError, TimeoutError))
                    or self.client.stopped.is_set()
                    or state is not None and state['generation'] != self.client.generation):
                self._wait_for_connection(exc)
                return
            with self.lock:
                if self.resume_requested or not self.running and self.client.stopped.is_set():
                    return
                self.resume_enabled = False
                self.running = False
                self.next_action_at = None
                self.retry_at = None
                self.refresh_requested.clear()
                self.status = f'已停止：{exc}'
            self._persist()
            report_background_failure('homeland', exc)
        finally:
            with self.lock:
                self.busy = False

    def _record(self, kind, recipe_id, detail=''):
        with self.lock:
            stamp = time.time()
            self.history.append({'kind': kind, 'at': stamp, 'recipe_id': recipe_id, 'detail': detail})
            del self.history[:-100]
            if kind == 'claimed':
                self.settling_claim_ids.add(recipe_id)
                progress = self.recipe_progress.setdefault(recipe_id, {'cycles': 0, 'last_claimed_at': None})
                progress['cycles'] += 1
                progress['last_claimed_at'] = stamp
                self.cycles += 1
                self.last_claimed_recipe_id = recipe_id
                self.last_claimed_at = stamp
            self._persist()

    def _recipe_failed(self, recipe_id, exc):
        with self.lock:
            self.recipe_errors[recipe_id] = str(exc)
            self._record('failed', recipe_id, str(exc))

    def _recipe_active(self, recipe_id):
        return (recipe_id in self.client.making
                or self.client.catalog[recipe_id]['cooldown_id'] in self.client.cooldowns)

    def _refresh_workbench(self, *, just_started=None):
        self.client.refresh()
        with self.lock:
            with self.client.condition:
                if not self.client.ready or self.client.unknown or self.client.stopped.is_set():
                    return
                previous = list(self.active_recipe_ids)
                settled = {recipe_id for recipe_id in self.settling_claim_ids
                           if not self._recipe_active(recipe_id)}
                self.settling_claim_ids.difference_update(settled)
                for recipe_id in settled:
                    self.recipe_errors.pop(recipe_id, None)
                for slot, recipe_id in enumerate(previous):
                    if recipe_id is not None and recipe_id != just_started and not self._recipe_active(recipe_id):
                        self.active_recipe_ids[slot] = None
                for slot, recipe_id in enumerate(self.selected_recipe_ids):
                    if (recipe_id is not None and self.active_recipe_ids[slot] is None
                            and recipe_id not in self.active_recipe_ids and self._recipe_active(recipe_id)):
                        self.active_recipe_ids[slot] = recipe_id
            if previous != self.active_recipe_ids or settled:
                self._persist()

    def _cycle(self):
        self._refresh_workbench()
        if not self.running:
            return
        while True:
            due_recipe_ids = [recipe_id for recipe_id in self.client.due_recipe_ids()
                              if recipe_id not in self.recipe_errors
                              and recipe_id not in self.settling_claim_ids]
            if not due_recipe_ids:
                break
            for claim_id in due_recipe_ids:
                if not self.running:
                    return
                self.status = '正在后台领取，等待服务器确认'
                try:
                    self.client.claim(claim_id)
                except ValueError as exc:
                    if self.client.unknown:
                        raise
                    self._recipe_failed(claim_id, exc)
                    continue
                self._record('claimed', claim_id)
                if not self.running:
                    return
                self._refresh_workbench()
                if claim_id in self.settling_claim_ids:
                    self._recipe_failed(claim_id, RuntimeError('领取已确认，等待服务器清除旧配方状态'))
        if not self.running:
            return
        for slot in range(len(self.active_recipe_ids)):
            try:
                with self.lock:
                    if not self.running:
                        return
                    if slot >= len(self.selected_recipe_ids):
                        continue
                    recipe_id = self.selected_recipe_ids[slot]
                    if (recipe_id is None or recipe_id in self.recipe_errors
                            or self.active_recipe_ids[slot] is not None
                            or recipe_id in self.active_recipe_ids or recipe_id in self.settling_claim_ids):
                        continue
                    with self.client.condition:
                        self.client._require_recipe(recipe_id)
                        if self._recipe_active(recipe_id):
                            continue
                    # An edit arriving during the RPC still has this craft to wait for.
                    self.active_recipe_ids[slot] = recipe_id
                    self.status = f'正在后台制作 #{recipe_id}，等待服务器确认'
                    self._persist()
                self.client.make(recipe_id)
                self._record('started', recipe_id)
                if not self.running:
                    return
                self._refresh_workbench(just_started=recipe_id)
                if self.client.due_at(recipe_id) is None:
                    self._recipe_failed(recipe_id, RuntimeError('制作已确认，但服务器冷却未同步，已停止以免重复消耗材料'))
            except ValueError as exc:
                if self.client.unknown:
                    raise
                self._recipe_failed(recipe_id, exc)
            except RuntimeError as exc:
                if recipe_id not in self.client.unlocked and self.client.ready:
                    self._recipe_failed(recipe_id, exc)
                else:
                    raise
        with self.lock:
            if not self.running:
                return
            with self.client.condition:
                self.next_action_at = self._next_due_at()
            if all(recipe_id is None or recipe_id in self.recipe_errors for recipe_id in self.selected_recipe_ids):
                self.running = self.resume_enabled = False
                self.status = '已停止：' + '；'.join(self.recipe_errors.values())
                self._persist()
            else:
                self.status = '各配方独立计时，完成后自动领取并立即续造'
                if self.recipe_errors:
                    self.status += '；部分配方已停止：' + '；'.join(f'#{key} {value}' for key, value in self.recipe_errors.items())

    def _next_due_at(self):
        if not self.client.ready:
            return None
        if any(recipe_id is not None and recipe_id not in self.recipe_errors
               and self.active_recipe_ids[slot] is None and recipe_id not in self.active_recipe_ids
               and recipe_id not in self.settling_claim_ids and not self._recipe_active(recipe_id)
               for slot, recipe_id in enumerate(self.selected_recipe_ids)):
            return None
        due_times = [due for recipe_id in self.client.unlocked & self.client.catalog.keys()
                     if recipe_id not in self.recipe_errors and recipe_id not in self.settling_claim_ids
                     for due in (self.client.due_at(recipe_id),) if due is not None]
        if self.settling_claim_ids or any(
                recipe_id is not None and (recipe_id in self.recipe_errors
                                           or self.client.due_at(recipe_id) is None)
                for recipe_id in self.active_recipe_ids):
            due_times.append(self.clock() + 5)
        return min(due_times, default=None)

    def _workbench_snapshot(self):
        rows = []
        for index, active in enumerate(self.active_recipe_ids):
            selected = self.selected_recipe_ids[index] if index < len(self.selected_recipe_ids) else None
            recipe_id = active if active is not None else selected
            if recipe_id is None:
                continue
            recipe = self.client.catalog[recipe_id]
            due = self.client.due_at(recipe_id) if self.client.ready else None
            bean = self.client.cooldowns.get(recipe['cooldown_id'])
            started = bean['dateline'] / 1000 if bean is not None else None
            error = self.recipe_errors.get(recipe_id, '')
            phase = ('failed' if error else 'stopped' if not self.running else
                     'waiting' if not self.client.ready or due is None else
                     'making' if self.clock() < due else 'claimable')
            rows.append({'slot': index + 1, 'recipe_id': recipe_id, 'name': recipe['name'],
                         'phase': phase, 'status': error or self.status,
                         'started_at': started,
                         'ready_at': None if started is None else started + recipe['duration_ms'] / 1000,
                         'next_action_in': None if due is None else max(0, due - self.clock()),
                         **self.recipe_progress.get(recipe_id, {'cycles': 0, 'last_claimed_at': None})})
        return rows

    def snapshot(self):
        with self.lock:
            status = self.status
            if self.persistence_error:
                status += f'；{self.persistence_error}'
            with self.client.condition:
                state = self.client.snapshot()
                workbench = self._workbench_snapshot()
            return {**state, 'chest': self.chest.snapshot(), 'running': self.running, 'busy': self.busy,
                    'resume_requested': self.resume_requested,
                    'selected_recipe_ids': list(self.selected_recipe_ids),
                    'workbench': workbench, 'history': [dict(row) for row in self.history],
                    'status': status, 'persistence_error': self.persistence_error, 'cycles': self.cycles,
                    'resume_enabled': self.resume_enabled,
                    'last_claimed_recipe_id': self.last_claimed_recipe_id,
                    'last_claimed_at': self.last_claimed_at,
                    'next_action_in': None if self.next_action_at is None else max(0, self.next_action_at - self.clock())}

    def close(self):
        with self.lock:
            if self.closed.is_set():
                return
            self._persist()
            self.closed.set()
            self.running = self.resume_requested = False
            self.next_action_at = None
            self.retry_at = None
            self.refresh_requested.clear()
            self.client.stop()
            self.chest.closed = True
            self.chest.running = False
            self.chest.client.stop()
            bridges = [self.client.bridge, self.chest.client.bridge]
            self.client.bridge = self.chest.client.bridge = None

        def detach():
            try:
                for bridge in bridges:
                    if bridge is not None:
                        try:
                            bridge.close()
                        except Exception:
                            pass
                listener = self.listener
                if listener is not None and listener is not threading.current_thread():
                    listener.join(timeout=1)
            finally:
                self.close_done.set()

        threading.Thread(target=detach, name='MacroFlowHomelandClose', daemon=True).start()
