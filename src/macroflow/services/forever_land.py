"""Resident gathering with priority selection and an explicit one-shot reselect."""
import copy
import hashlib
import math
import threading
import time
from datetime import datetime

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.forever_land import ForeverLandClient, point_category
from macroflow.execution.lobby_rewards import lobby_pid

from .background_diagnostics import report_background_failure
from .homeland import load_history


_SAVE_RETRY_SECONDS = 5
_POLL_SECONDS = 15
_NO_FALLBACKS = (None, None)
_PRIORITY_LABELS = ('首选', '备选 1', '备选 2')


def _account_key(uid):
    return hashlib.sha256(str(uid).encode()).hexdigest() if uid else None


def _confirmation_time(value):
    if type(value) in (int, float):
        try:
            return datetime.fromtimestamp(value)
        except (OSError, OverflowError, ValueError):
            pass
    return None


class ForeverLandService:
    def __init__(self, *, client=None, clock=time.monotonic, category_key=None,
                 fallback_keys=None, saved_snapshot=None, persist_state=None, autostart=False):
        self.client = client if client is not None else ForeverLandClient(clock=clock)
        self.category_labels = {row['key']: row['label'] for row in self.client.catalog['categories']}
        self.clock, self.persist_state = clock, persist_state
        self.closed = threading.Event()
        self.lock = threading.RLock()
        self.listener = None
        self.category_key = category_key
        self.fallback_keys = (tuple(fallback_keys) if category_key and isinstance(fallback_keys, (tuple, list))
                              else _NO_FALLBACKS)
        self.running = self.paused = self.busy = False
        self.next_poll = 0
        self.generation = 0
        saved_snapshot = saved_snapshot if isinstance(saved_snapshot, dict) else {}
        accounts = saved_snapshot.get('accounts')
        self.accounts = {key: {'status': row['status'], 'confirmed_at': row.get('confirmed_at'), 'history': [
            event for event in load_history(row.get('history')) if isinstance(event.get('detail'), str)]}
            for key, row in accounts.items() if isinstance(row, dict) and isinstance(row.get('status'), str)
        } if isinstance(accounts, dict) else {}
        last_account = saved_snapshot.get('last_account')
        self.last_account = last_account if isinstance(last_account, str) and last_account in self.accounts else None
        self._last_saved = self._state()
        self._confirmed_scope = None
        self._festival_binding = None
        self._reselection = None
        self._save_failed = False
        self._save_retry_at = 0
        self.status = '选择物品种类后自动开始后台采集'
        if category_key is not None:
            try:
                self.start(category_key, fallback_keys=self.fallback_keys, listen=False)
            except ValueError:
                self.category_key = None
                self.fallback_keys = _NO_FALLBACKS
                self.status = '已保存的物品种类无效，请重新选择'
        if autostart:
            self.start_listening()

    def start_listening(self):
        with self.lock:
            if self.listener is None and not self.closed.is_set():
                self.listener = threading.Thread(target=self._listen, name='MacroFlowForeverLand', daemon=True)
                self.listener.start()

    def start(self, category_key, *, fallback_keys=_NO_FALLBACKS, listen=True):
        if not isinstance(fallback_keys, (tuple, list)) or len(fallback_keys) != 2:
            raise ValueError('请设置两个备选位置，备选可留空')
        keys = (category_key, *(key for key in fallback_keys if key is not None))
        if any(not isinstance(key, str) or key not in self.category_labels for key in keys):
            raise ValueError('请选择有效的采集物品种类')
        if len(keys) != len(set(keys)):
            raise ValueError('首选和备选物品不能重复')
        with self.lock:
            if self.closed.is_set() or self.client.unknown:
                raise RuntimeError('采集插件已关闭或上次请求结果不明')
            self.category_key = category_key
            self.fallback_keys = tuple(fallback_keys)
            self.generation += 1
            self.running, self.paused = True, False
            self._reselection = None
            self.next_poll = 0
            self.client.stopped.clear()
            self._confirmed_scope = None
            self.status = '正在同步采集状态；现有采集不会被中断'
            self._persist()
        if listen:
            self.start_listening()

    def _state(self):
        return {'category_key': self.category_key, 'fallback_keys': self.fallback_keys, 'snapshot': {
            'last_account': self.last_account, 'accounts': copy.deepcopy(self.accounts)}}

    def _persist(self):
        if self.persist_state is None:
            return
        state = self._state()
        if state == self._last_saved and not self._save_failed:
            return
        try:
            self.persist_state(state)
        except OSError:
            self._save_failed = True
            self._save_retry_at = self.clock() + _SAVE_RETRY_SECONDS
        else:
            self._last_saved = state
            self._save_failed = False

    def stop(self):
        with self.lock:
            self.running = False
            self.paused = False
            self.generation += 1
            self._reselection = None
            self.client.stop()
            self._confirmed_scope = None
            self.status = '后台采集已停止；游戏中正在进行的采集继续'

    def clear_selection(self):
        with self.lock:
            self.stop()
            self.category_key = None
            self.fallback_keys = _NO_FALLBACKS
            self._persist()

    def pause(self):
        with self.lock:
            self.paused = True
            self.generation += 1
            self._reselection = None
            self.client.stop()
            self._confirmed_scope = None
            self.status = '已暂停自动续采；游戏中正在进行的采集继续'

    def resume(self):
        with self.lock:
            if self.client.unknown:
                raise RuntimeError('上次采集结果不明，不能重复发送')
            self.paused = False
            self.client.stopped.clear()
            self.next_poll = 0
            self.status = '等待后台同步采集状态'

    def request_refresh(self):
        self.next_poll = 0
        self.start_listening()

    def _festival_connection(self):
        # Snapshot without taking the bridge lock. Native posting takes it before self.lock.
        bridge = self.client.bridge
        socket = bridge.festival_socket if bridge is not None else None
        if socket is None:
            return None
        return (bridge.session, socket, bridge.socket_tokens.get(socket)), self.client.account_uid

    def _can_reselect(self):
        binding = self._festival_binding
        return (self.running and not self.paused and not self.closed.is_set() and not self.client.unknown
                and self.category_key is not None and self._reselection is None and binding is not None
                and binding[1] is not None and binding[0][0] is not None and binding[0][2] is not None
                and binding == self._festival_connection())

    def request_reselect(self):
        with self.lock:
            if not self._can_reselect():
                return False
            self._reselection = self._scope(), self._festival_binding
            self.next_poll = 0
        self.start_listening()
        return True

    def _check_reselection(self, request):
        if request is not None and request != (self._scope(), self._festival_connection()):
            raise SendContextChanged('采集连接或设置已变化，本次重选已取消')

    def _attach(self):
        bridge = self.client.bridge
        if bridge is not None and not bridge.transport_usable:
            self.status = '采集连接失效，正在重新挂接'
            bridge.close()
            self.client.bridge = None
            self.client.invalidate(self.status)
            self._festival_binding = None
            return False
        if bridge is None:
            with self.lock:
                if not self.running or self.paused or self.closed.is_set():
                    return False
                self.client.stopped.clear()
            pid = lobby_pid()
            if pid is None:
                self.status = '等待游戏大厅登录；之后自动续采'
                return False
            bridge = self.client.bridge = AdventureBridge(self.client, require_unity=False)
            try:
                bridge.connect(pid)
            except Exception:
                bridge.close()
                self.client.bridge = None
                raise
        if bridge.master_socket is None:
            bridge.probe_master(self.client.stopped)
            self.status = '等待识别大厅账号连接'
            return False
        self.client.sync_account()
        if bridge.festival_socket is None:
            bridge.enter_festival(self.client.stopped)
            bridge.probe_festival(self.client.stopped)
            self.status = '等待游戏自身连接永恒之境采集频道'
            return False
        binding = self._festival_connection()
        if binding is None:
            return False
        identity, account = binding
        previous = self._festival_binding
        if previous is not None and previous[0] == identity and previous[1] != account:
            self.status = '等待新账号的永恒之境采集频道'
            return False
        self._festival_binding = binding
        return True

    def _scope(self):
        return self.generation, self.client.generation, _account_key(self.client.account_uid)

    def _record(self, account, kind, detail):
        history = account['history']
        history.append({'at': time.time(), 'kind': kind, 'detail': detail})
        del history[:-100]

    def _confirm(self, scope, status, *, saved_status=None, started=False):
        with self.lock:
            if scope != self._scope() or self.closed.is_set():
                return
            self.status = status
            self._confirmed_scope = scope
            account = self.accounts.setdefault(scope[2], {'history': []})
            cached_status = saved_status or status
            should_persist = (self._save_failed or started or self.last_account != scope[2]
                              or account.get('status') != cached_status
                              or _confirmation_time(account.get('confirmed_at')) is None)
            self.last_account = scope[2]
            account.update(status=cached_status, confirmed_at=time.time())
            if started:
                self._record(account, 'started', status)
            if should_persist:
                self._persist()

    def _collection_status(self, config, keys):
        key = point_category(config)
        text = '正在采集'
        if key in keys:
            text += _PRIORITY_LABELS[keys.index(key)]
        if key in self.category_labels:
            text += f' · {self.category_labels[key]}'
        page = self.client.point_page(config['id'])
        return text if page is None else f'{text}\n当前采集：第 {page[0]} / {page[1]} 页'

    def tick(self):
        with self.lock:
            if self.closed.is_set() or self.busy:
                return
            now = self.clock()
            if self._save_failed and now >= self._save_retry_at:
                self._persist()
            if not self.running or self.paused or now < self.next_poll:
                return
            self.busy = True
            generation = self.generation
            keys = (self.category_key, *self.fallback_keys)
            reselection = self._reselection
        poll_delay = _POLL_SECONDS
        try:
            self._check_reselection(reselection)
            if not self._attach():
                self._confirmed_scope = None
                return
            self._check_reselection(reselection)
            scope = self._scope()
            if generation != scope[0] or scope[2] is None:
                return
            context = self.client.mutation_context()
            if self._festival_binding is not None and context[1] != self._festival_binding[1]:
                return
            previous_pick = self.client.refresh()
            self._check_reselection(reselection)
            if scope != self._scope():
                return
            now = self.client.server_now()
            collection, active_point = self.client.collection_state(now, previous_pick=previous_pick)
            if active_point is not None and reselection is None:
                self._confirm(scope, self._collection_status(active_point, keys))
                return
            cooldown = self.client.cooldown_remaining(now) if active_point is None else 0
            if active_point is None and cooldown > 0:
                poll_delay = min(_POLL_SECONDS, cooldown)
                waiting = '采集点已被抢，等待冷却' if collection == 'robbed' else '等待采集冷却'
                self._confirm(scope, f'{waiting}：{math.ceil(cooldown)} 秒后可续采',
                              saved_status=f'{waiting}，结束后自动续采')
                return
            active_key = point_category(active_point) if active_point is not None else None
            for key in filter(None, keys):
                if key == active_key:
                    break
                available = self.client.available_points(key)
                for offset in range(0, len(available), 8):
                    if scope != self._scope():
                        return
                    batch = available[offset:offset + 8]
                    self.client.query_points([row['id'] for row in batch])
                    self._check_reselection(reselection)
                    for point in batch:
                        if scope != self._scope():
                            return
                        if not self.client.point_available(point):
                            continue
                        self.client.query_points([point['id']])
                        self._check_reselection(reselection)
                        if scope != self._scope():
                            return
                        if not self.client.point_available(point):
                            continue
                        if active_point is not None:
                            cooldown = self.client.cooldown_remaining(self.client.server_now())
                            if cooldown > 0:
                                status = self._collection_status(active_point, keys)
                                self._confirm(scope, f'采集冷却还剩 {math.ceil(cooldown)} 秒，本次重选结束',
                                              saved_status=status)
                                return
                        self.client.pick(point['id'], context=context,
                                         before_post=lambda: (generation == self.generation
                                                              and (reselection is None or reselection[1]
                                                                   == self._festival_connection())
                                                              and self.client.point_available(point)),
                                         post_scope=self.lock)
                        status = self._collection_status(point, keys)
                        self._confirm(scope, f'已切换 · {status}' if active_point is not None else status,
                                      saved_status=status, started=True)
                        return
            if active_point is not None:
                status = self._collection_status(active_point, keys)
                message = '已保留当前采集点' if active_key in keys else '暂无可切换的采集点'
                self._confirm(scope, f'{message}\n{status}', saved_status=status)
            else:
                self._confirm(scope, '首选和已设置的备选暂无可用采集点，等待自动刷新')
        except Exception as exc:
            with self.lock:
                if self.closed.is_set() or self.paused or not self.running or generation != self.generation:
                    return
                self._confirmed_scope = None
                terminal = self.client.unknown
                if terminal:
                    self.running = False
                    self._reselection = None
                    self.status = '已停止：采集结果不明，未重复发送；重启应用后重新同步'
                    account = self.accounts.get(self._scope()[2])
                    if account is not None:
                        self._record(account, 'failed', self.status)
                        self._persist()
                else:
                    self.status = f'等待重新同步采集状态：{exc}'
            if terminal:
                report_background_failure('forever_land', exc)
        finally:
            with self.lock:
                self.busy = False
                if reselection is not None and self._reselection == reselection:
                    self._reselection = None
                if generation == self.generation:
                    if self._reselection is not None:
                        self.next_poll = 0
                    else:
                        self.next_poll = self.clock() + (poll_delay if self.client.bridge is not None
                                                        and self.client.bridge.festival_socket is not None else 1)

    def _listen(self):
        while not self.closed.is_set():
            self.tick()
            self.closed.wait(.5)

    def snapshot(self):
        with self.lock:
            scope = self._scope()
            key = scope[2]
            if key is None:
                uid = self.client.cache_account_uid()
                key = self.last_account if uid is None else _account_key(uid)
            account = self.accounts.get(key, {})
            status = self.status if self._confirmed_scope in (None, scope) else '等待后台同步采集状态'
            if self._confirmed_scope != scope and account.get('status'):
                confirmed_at = _confirmation_time(account.get('confirmed_at'))
                if confirmed_at is not None:
                    status = f'{confirmed_at:%m-%d %H:%M} · {status}'
                cached_status = account['status'].replace('\n', ' · ')
                status = f'上次确认：{cached_status}\n{status}'
            if self._reselection is not None:
                status = '正在按优先级重选采集点…'
            if self._save_failed:
                status += '\n采集记录暂未保存'
            return {'running': self.running, 'paused': self.paused, 'busy': self.busy,
                    'category_key': self.category_key, 'fallback_keys': self.fallback_keys, 'status': status,
                    'can_reselect': self._can_reselect(), 'reselecting': self._reselection is not None,
                    'categories': [dict(row) for row in self.client.catalog['categories']],
                    'history': [dict(row) for row in account.get('history', [])], 'unknown': self.client.unknown}

    def close(self):
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            self.stop()
            self._persist()
        threading.Thread(target=self.client.close, name='MacroFlowForeverLandDetach', daemon=True).start()
