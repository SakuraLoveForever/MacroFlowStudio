"""Serial native collection synthesis/activation with persisted uncertain intent."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
import copy
import threading
import time
import uuid

from .adventure_bridge import AdventureBridge, SendContextChanged
from .adventure_protocol import arguments
from .collection_catalog import load_catalog, stock_amounts
from .homeland import integer, signed_integer
from .lobby_rewards import lobby_pid


class CollectionVerificationRequired(RuntimeError):
    """The native server requested an in-game secondary-password check."""


class CollectionRestartRequired(RuntimeError):
    """A fresh login resolved an unchanged intent; require an explicit new run."""


class CollectionVouchersClient:
    def __init__(self, warehouse, *, catalog=None, timeout=15, operation=None, blocked=(),
                 persist_operation=None, on_confirm=None, on_reject=None, on_unapplied=None,
                 bridge_factory=AdventureBridge):
        self.warehouse, self.catalog, self.timeout = warehouse, catalog, timeout
        self._catalog_injected = catalog is not None
        self._catalog_context = None
        self.persist_operation, self.on_confirm = persist_operation, on_confirm
        self.on_reject = on_reject
        self.on_unapplied = on_unapplied
        self.bridge_factory = bridge_factory
        self.bridge = None
        self.stopped = threading.Event()
        self.condition = threading.Condition(threading.RLock())
        self.rpc_lock = threading.RLock()
        self.generation = 0
        self.uid = None
        self.active = set()
        self.ready = False
        self.server_ms = None
        self.server_at = 0
        self.operation = copy.deepcopy(operation)
        self.blocked = copy.deepcopy(list(blocked))
        self._blocked_contexts = {}
        self._operation_context = None
        # Session-only display context belongs to the intent, not the current catalog.
        self._operation_paths = {}
        self._query = None
        self.verification = dict(required=False, code=None, mode=None, scope='')
        self.last_rejection = None
        self.rejection_seq = 0
        self.unapplied_seq = 0
        self.refreshed_at = 0

    @contextmanager
    def _stock_lock(self):
        with self.warehouse.bridge.lock, self.warehouse.inventory.condition:
            yield

    def mutation_context(self):
        bridge, source, inv = self.bridge, self.warehouse.bridge, self.warehouse.inventory
        return (self.generation, self.uid, bridge.session if bridge else None,
                bridge.master_socket if bridge else None,
                bridge.socket_tokens.get(bridge.master_socket) if bridge else None,
                source.session, source.pid, source.socket, inv.account_uid, inv.revision,
                inv.login_stamp)

    def _now(self):
        return self.server_ms / 1000 + time.monotonic() - self.server_at if self.server_ms else time.time()

    def _stock(self):
        return stock_amounts(self.warehouse.inventory.items.values(), now=self._now())

    def _live_login(self):
        inv, source, bridge = self.warehouse.inventory, self.warehouse.bridge, self.bridge
        if (not inv.ready or not inv.live or not inv.login_stamp or inv.account_uid is None
                or source.session is None or not source._socket_verified or source.socket is None):
            raise RuntimeError('等待本次大厅登录的实时仓库，历史快照只用于预览')
        if (bridge is None or bridge.session is None or bridge.master_socket is None
                or (bridge.pid, bridge.master_socket) != (source.pid, source.socket)
                or self.uid != inv.account_uid or bridge.socket_tokens.get(bridge.master_socket) is None):
            raise SendContextChanged('藏品与实时仓库未绑定到同一账号连接')

    def _cancelled(self):
        if self.stopped.is_set():
            raise InterruptedError('藏品自动合成激活已停止')

    def _check(self, context):
        self._cancelled()
        self._live_login()
        if self.warehouse.inventory.busy:
            raise SendContextChanged('实时仓库正在处理其他操作，本次藏品请求未发送')
        if self.mutation_context() != context:
            raise SendContextChanged('藏品账号、连接或实时库存登录已变化，本次请求未发送')
        return True

    def _save(self):
        with self.condition:
            pending_ids = {operation['id'] for operation in self.pending_operations()}
            for operation_id in list(self._operation_paths):
                if operation_id not in pending_ids:
                    del self._operation_paths[operation_id]
            operation = copy.deepcopy(self.operation)
        if self.persist_operation is not None:
            self.persist_operation(operation)

    def invalidate(self, reason, **kwargs):
        with self.condition:
            self.generation += 1
            self.uid = None
            self.ready = False
            if not self._catalog_injected:
                self.catalog = self._catalog_context = None
            self.active.clear()
            self.verification = dict(required=False, code=None, mode=None, scope='')
            for operation in self.pending_operations():
                if operation.get('attempted'):
                    operation['unknown'] = True
            self.condition.notify_all()
        self._save()

    def receive(self, message):
        name = message.get('functionName')
        if name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
            self.invalidate('大厅登录已变化')
            return
        save = False
        try:
            values = arguments(message)
            with self.condition:
                if name == 'callbackGetClientRpgUserInfo' and len(values) == 1:
                    uid = integer(values[0]['rpgBean']['uid'], 1)
                    if self.uid is not None and self.uid != uid:
                        self.invalidate('账号已变化')
                    self.uid = uid
                elif name == 'callBackSyncServerTime' and values:
                    self.server_ms, self.server_at = integer(values[0], 1), time.monotonic()
                elif name == 'callbackGetFavoriteBean' and len(values) == 1:
                    active = values[0]['activedFavoriteList']
                    if not isinstance(active, (list, tuple)):
                        return
                    self.active = {integer(value, 1) for value in active}
                elif name == 'callbackValidateSecPsw' and len(values) == 3:
                    code, mode, scope = signed_integer(values[0]), integer(values[1]), values[2]
                    if scope in ('FormulaItemBase', 'protectUnlock', 'wuxiao'):
                        if code == -102:
                            self.verification = dict(required=True, code=code, mode=mode, scope=scope)
                            if (self.operation is not None and self.operation.get('attempted')
                                    and self._operation_context == self.mutation_context()):
                                self.operation['verification'] = dict(self.verification)
                                save = True
                        elif code == 1 and mode == 2:
                            self.verification = dict(required=False, code=code, mode=mode, scope=scope)
                elif name in ('onExchangeStorageItem', 'callbackActiveFavorite'):
                    for operation in self.pending_operations():
                        context = (self._operation_context if operation is self.operation
                                   else self._blocked_contexts.get(operation['id']))
                        if not operation.get('attempted') or context != self.mutation_context():
                            continue
                        if (name == 'onExchangeStorageItem' and operation['kind'] == 'compose'
                                and len(values) == 4 and integer(values[0], 1) == operation['recipe_id']
                                and isinstance(values[2], (list, tuple)) and isinstance(values[3], (list, tuple))):
                            operation['ack'] = signed_integer(values[1]); save = True
                        elif (name == 'callbackActiveFavorite' and operation['kind'] == 'activate'
                              and len(values) == 2 and integer(values[1], 1) == operation['favorite_id']):
                            operation['ack'] = signed_integer(values[0]); save = True
                query = self._query
                if query is not None and query['callback'] == name and query['generation'] == self.generation:
                    query['reply'] = values
                self.condition.notify_all()
        except (KeyError, TypeError, ValueError):
            return
        if save:
            self._save()

    def _connect(self):
        if self.bridge is not None and self.bridge.session is not None and self.bridge.master_socket is not None:
            return
        if self.bridge is not None:
            self.bridge.close()
        self._cancelled()
        pid = lobby_pid()
        if pid is None:
            raise RuntimeError('等待游戏大厅登录')
        bridge = self.bridge = self.bridge_factory(self, require_unity=False)
        bridge.connect(pid)
        deadline = time.monotonic() + max(self.timeout, 30)
        while bridge.master_socket is None:
            self._cancelled()
            if time.monotonic() >= deadline:
                raise TimeoutError('等待识别藏品账号连接超时')
            bridge.probe_master(self.stopped)
            self.stopped.wait(.1)

    def _call(self, name, params, callback, *, context=None):
        with self.rpc_lock:
            self._cancelled()
            query = dict(callback=callback, generation=self.generation, reply=None)
            with self.condition:
                self._query = query
            try:
                self.bridge.send('master', name, params, self.stopped,
                                 expected_context=context,
                                 before_post=(lambda: self._check(context)) if context is not None else None)
                deadline = time.monotonic() + self.timeout
                with self.condition:
                    while query['reply'] is None:
                        self._cancelled()
                        if self.generation != query['generation']:
                            raise SendContextChanged('藏品查询期间账号已变化')
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError(f'等待藏品状态回执超时：{name}')
                        self.condition.wait(min(.05, remaining))
                return query['reply']
            finally:
                with self.condition:
                    self._query = None

    def refresh(self):
        """Read queries remain available when a previous mutation is uncertain."""
        with self.rpc_lock:
            self.ready = False
            self._connect()
            self._call('syncServerTime', [], 'callBackSyncServerTime')
            self._call('getClientRpgUserInfo', [], 'callbackGetClientRpgUserInfo')
            read_context = self.mutation_context()
            catalog_context = self.bridge.pid, read_context
            self._call('getFavoriteBean', [], 'callbackGetFavoriteBean')
            reload_catalog = (self.catalog is None or not self._catalog_injected
                              and self._catalog_context != catalog_context)
            candidate = self.catalog
            if reload_catalog:
                self._catalog_injected = False
                self.catalog = self._catalog_context = None
                candidate = load_catalog(pid=self.bridge.pid, stopped=self.stopped)
            # Publish a new resource snapshot only while both the lobby and the
            # full warehouse-login generation still match the reads that own it.
            with self.bridge.lock, self._stock_lock(), self.condition:
                self._cancelled()
                if (self.bridge.pid, self.mutation_context()) != catalog_context:
                    raise SendContextChanged('藏品查询或资源同步期间账号连接已变化')
                self.catalog = candidate
                if not self._catalog_injected:
                    self._catalog_context = catalog_context
                for operation in self.pending_operations():
                    if operation['account_uid'] == self.uid and operation['favorite_id'] in candidate.by_id:
                        self._operation_paths.setdefault(operation['id'],
                                                         candidate.by_id[operation['favorite_id']]['directory_path'])
                self.ready = True
                self.refreshed_at = time.time()
            self.reconcile()

    def _matches_result(self, operation, *, fresh_login=False):
        if operation['account_uid'] != self.uid:
            return False
        if operation['kind'] == 'compose' and not self._compose_evidence_complete(operation):
            return False
        if operation['kind'] == 'activate':
            if operation['favorite_id'] not in self.active:
                return False
            if fresh_login and self.warehouse.inventory.login_stamp != operation['login_stamp']:
                return True  # A new full server inventory cannot contain the old pre-activation snapshot.
        amounts = self._stock()
        expected = {tuple(map(int, key.split(':'))): amount for key, amount in operation['before'].items()}
        for kind, tid, count in operation['inputs']:
            expected[kind, tid] -= count * operation['count']
        if operation['kind'] == 'compose':
            target = tuple(operation['target'])
            expected[target] += operation['output'] * operation['count']
        return all(amounts.get(key, 0) == amount for key, amount in expected.items())

    @staticmethod
    def _compose_evidence_complete(operation):
        try:
            inputs, target, before = operation['inputs'], operation['target'], operation['before']
            if (not inputs or len(target) != 2 or operation['count'] < 1 or operation['output'] < 1
                    or any(amount < 1 for _, _, amount in inputs)):
                return False
            keys = {tuple(target), *((kind, tid) for kind, tid, _ in inputs)}
            return (set(before) == {f'{kind}:{tid}' for kind, tid in keys}
                    and all(type(amount) is int and amount >= 0 for amount in before.values()))
        except (KeyError, TypeError, ValueError):
            return False

    def _unchanged_after_login(self, operation):
        """Only a new full, live login can resolve a lost compose with no changes."""
        inventory = self.warehouse.inventory
        if (operation['kind'] != 'compose' or 'ack' not in operation or operation['ack'] is not None
                or self.verification['required'] or not operation.get('login_stamp')
                or not inventory.login_stamp or inventory.login_stamp == operation['login_stamp']
                or inventory.full_login_serial < 1 or not self._compose_evidence_complete(operation)):
            return False
        before = operation['before']
        amounts = self._stock()
        return all(amounts.get(tuple(map(int, key.split(':'))), 0) == amount
                   for key, amount in before.items())

    def pending_operations(self):
        operation = self.operation
        return ([operation] if operation is not None else []) + list(self.blocked)

    def blocked_items(self):
        items = set()
        for operation in self.blocked:
            if operation['account_uid'] != self.uid:
                continue
            items.add(tuple(operation['target']))
            items.update((kind, tid) for kind, tid, _ in operation['inputs'])
            catalog = self.catalog
            row = catalog.by_id.get(operation['favorite_id']) if catalog is not None else None
            if row is not None:
                items.update(catalog.dependencies(row))
        return items

    def _suspend_unconfirmed(self):
        if self.operation is not None:
            operation = self.operation
            if not any(row['id'] == operation['id'] for row in self.blocked):
                self.blocked.append(operation)
            self._blocked_contexts[operation['id']] = self._operation_context
            self.operation = self._operation_context = None
            self._save()

    def _discard_operation(self, operation):
        with self.condition:
            if self.operation is operation:
                self.operation = None
                self._operation_context = None
            else:
                self.blocked = [row for row in self.blocked if row['id'] != operation['id']]
                self._blocked_contexts.pop(operation['id'], None)
        self._save()

    def rejection_message(self):
        operation = self.last_rejection
        return f'服务器明确拒绝藏品操作：{operation["name"]}，返回码 {operation["ack"]}；该笔未计成功'

    def _result_event(self, operation):
        with self.condition:
            result = copy.deepcopy(operation)
            result['directory_path'] = self._operation_paths.get(operation['id'], '')
        return result

    def _reject_operation(self, operation):
        result = self._result_event(operation)
        self.last_rejection = copy.deepcopy(operation)
        self.rejection_seq += 1
        self._discard_operation(operation)
        if self.on_reject is not None:
            self.on_reject(result)

    def _complete(self, operation=None):
        operation = self.operation if operation is None else operation
        result = self._result_event(operation)
        self._discard_operation(operation)
        if self.on_confirm is not None:
            self.on_confirm(result)
        return result

    def reconcile(self):
        confirmed = None
        with self._stock_lock():
            try:
                self._live_login()
            except (RuntimeError, SendContextChanged):
                return None
            for operation in self.pending_operations():
                if operation['account_uid'] != self.uid or not operation.get('attempted'):
                    continue
                if operation.get('ack') is not None and operation['ack'] != 1:
                    self._reject_operation(operation)
                elif self._matches_result(operation, fresh_login=True):
                    confirmed = self._complete(operation)
                elif self._unchanged_after_login(operation):
                    result = self._result_event(operation)
                    self._discard_operation(operation)
                    self.unapplied_seq += 1
                    if self.on_unapplied is not None:
                        self.on_unapplied(result)
        return confirmed

    def _execute(self, action, context):
        self._check(context)
        row, count = action['favorite'], action['count']
        recipe = row['recipe'] if action['kind'] == 'compose' else None
        target = row['type'], row['tid']
        with self._stock_lock():
            before = self._stock()
            keys = {target, *((kind, tid) for kind, tid, _ in action['inputs'])}
            operation = dict(id=uuid.uuid4().hex, kind=action['kind'], favorite_id=row['id'],
                             name=row['name'], recipe_id=recipe['id'] if recipe else None, count=count,
                             account_uid=self.uid, login_stamp=self.warehouse.inventory.login_stamp,
                             pid=self.bridge.pid, created_at=time.time(), inputs=[list(i) for i in action['inputs']],
                             target=list(target), output=recipe['output'] if recipe else 0,
                             before={f'{kind}:{tid}': before.get((kind, tid), 0) for kind, tid in keys},
                             ack=None, attempted=False, unknown=False)
            with self.condition:
                self.operation, self._operation_context = operation, context
                self._operation_paths[operation['id']] = row['directory_path']
            self._save()
        sent = False
        def validate():
            self._check(context)
            current = self._stock()
            if any(current.get(tuple(map(int, key.split(':'))), 0) != amount
                   for key, amount in operation['before'].items()):
                raise SendContextChanged('藏品实时材料已变化，本次操作未发送')
            if recipe is not None and not recipe['starts_at'] <= self._now() <= recipe['ends_at']:
                raise SendContextChanged('藏品合成配方已过期，本次操作未发送')
            if recipe is None and row['id'] in self.active:
                raise SendContextChanged('藏品已激活，本次操作未发送')
            operation['attempted'] = True
            self._save()
            return True
        try:
            name, params = (('exchangeStorageItem', [recipe['id'], count, '']) if recipe else
                            ('activeFavorite', [row['id']]))
            self.bridge.send('master', name, params, self.stopped, expected_context=context,
                             before_post=validate, post_scope=self._stock_lock())
            sent = True
            deadline = time.monotonic() + self.timeout
            while operation['ack'] is None:
                self._check(context)
                if self.verification['required']:
                    raise CollectionVerificationRequired('等待游戏内完成二级密码验证；本次操作未确认，未重复发送')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('藏品操作等待回执超时，结果未确认，未重复发送')
                with self.condition:
                    self.condition.wait(min(.05, remaining))
            if operation['ack'] != 1:
                self._reject_operation(operation)
                raise RuntimeError(self.rejection_message())
            if operation['kind'] == 'activate':
                self._call('getFavoriteBean', [], 'callbackGetFavoriteBean', context=context)
            while True:
                self._check(context)
                with self._stock_lock():
                    if self._matches_result(operation):
                        return self._complete()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('藏品回执已到，库存或激活状态仍未确认，未重复发送')
                with self.condition:
                    self.condition.wait(min(.05, remaining))
        except SendContextChanged:
            if not sent:
                self.operation = None
                self._operation_context = None
            elif self.operation is not None:
                self.operation['unknown'] = True
            self._save()
            raise
        except InterruptedError:
            if operation['attempted'] and self.operation is not None:
                self.operation['unknown'] = True
            else:
                self.operation = None
                self._operation_context = None
            self._save()
            raise
        except Exception:
            if self.operation is not None:
                self.operation['unknown'] = True
                self._save()
            raise

    def run(self, *, classification=0, directory=0, max_requests=None, progress=lambda result: None):
        if max_requests is not None and (type(max_requests) is not int or max_requests < 1):
            raise ValueError('验证请求上限须为正整数')
        with self.rpc_lock:
            source_context = self.mutation_context()[5:]
            rejection_seq = self.rejection_seq
            unapplied_seq = self.unapplied_seq
            self.refresh()
            if self.rejection_seq != rejection_seq:
                raise RuntimeError(self.rejection_message())
            if self.unapplied_seq != unapplied_seq:
                raise CollectionRestartRequired('新登录实时库存核对未变化，旧合成未计成功；请再次明确开始，当前未追加请求')
            if self.mutation_context()[5:] != source_context:
                raise SendContextChanged('开始藏品处理时的实时仓库登录已变化')
            self._live_login()
            context = self.mutation_context()
            if self.verification['required']:
                raise CollectionVerificationRequired('等待游戏内完成二级密码验证；未追加藏品请求')
            self._suspend_unconfirmed()
            completed = 0
            while max_requests is None or completed < max_requests:
                with self._stock_lock():
                    self._check(context)
                    action = self.catalog.next_action(self.active, self._stock(), now=self._now(),
                                                      classification=classification, directory=directory,
                                                      blocked_items=self.blocked_items())
                if action is None:
                    return completed
                result = self._execute(action, context)
                completed += 1
                progress(result)
            return completed

    def stop(self):
        self.stopped.set()
        with self.condition:
            self.condition.notify_all()

    def close(self):
        self.stop()
        bridge, self.bridge = self.bridge, None
        if bridge is not None:
            bridge.close()
