"""Resident expedition scheduler; server tasks are authoritative across app restarts."""
from contextlib import contextmanager
import copy
import hashlib
import threading
import time

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.lobby_rewards import lobby_pid
from macroflow.execution.rift_dispatch import finish_at, next_dispatch
from macroflow.execution.rift_dispatch_client import DispatchRefused, RiftDispatchClient
from macroflow.services.background_diagnostics import report_background_failure


class RiftDispatchService:
    def __init__(self, *, client=None, warehouse=None, state=None, persist_state=None,
                 busy_provider=None, clock=time.monotonic):
        self.client = client if client is not None else RiftDispatchClient()
        self.warehouse, self.persist_state = warehouse, persist_state
        self.busy_provider, self.clock = busy_provider, clock
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.refresh_requested = threading.Event()
        self.listener = None
        self.busy = False
        state = state if isinstance(state, dict) else {}
        self.running = True
        self.accounts = copy.deepcopy(state.get('accounts', {}))
        self.current_account = state.get('last_account')
        self.next_poll = 0
        self._last_saved = None
        self.rejected = {}
        self.status = '保存的派遣记录待同步；从后往前尝试，完成后自动领取续派'

    def state(self):
        with self.lock:
            return {'last_account': self.current_account, 'accounts': copy.deepcopy(self.accounts)}

    def _save(self, *, required=False):
        if self.persist_state is None:
            if required:
                raise OSError('派遣操作未配置状态保存，未发送')
            return
        state = self.state()
        if state != self._last_saved:
            self.persist_state(state)
            self._last_saved = copy.deepcopy(state)

    def start(self, *, listen=True):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('派遣插件已关闭')
            self.running = True
            self.client.stopped.clear()
            with self.client.condition:
                self.client.control_epoch += 1
            self.rejected.clear()
            self.next_poll = 0
            self.status = '正在后台同步派遣队伍与完成时间'
        if listen:
            self.start_listening()

    def stop(self):
        with self.lock:
            self.running = False
            self.client.stop()
            self.status = '已停止自动领取和派遣；游戏中的队伍继续执行'

    def request_refresh(self):
        self.refresh_requested.set()
        self.next_poll = 0
        self.start_listening()

    def start_listening(self):
        with self.lock:
            if self.listener is None and not self.closed.is_set():
                self.listener = threading.Thread(target=self._listen, name='MacroFlowRiftDispatch', daemon=True)
                self.listener.start()

    def _attach(self):
        bridge = self.client.bridge
        if bridge is not None and not bridge.transport_usable:
            self.status = '派遣连接失效，正在重新挂接；已保存队伍记录'
            bridge.close()
            self.client.bridge = None
            self.client.invalidate(self.status, preserve_account=False)
            return False
        if bridge is None:
            pid = lobby_pid()
            if pid is None:
                self.status = '等待游戏大厅连接；已保存队伍完成时间'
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
            self.status = '正在识别派遣账号连接'
            return False
        return True

    def _account(self):
        key = hashlib.sha256(str(self.client.user['uid']).encode()).hexdigest()
        self.current_account = key
        return self.accounts.setdefault(key, {'rows': [], 'pending': None, 'history': []})

    def _record(self, account, detail):
        account['history'].append({'at': time.time(), 'detail': detail})
        del account['history'][:-100]

    def _update_rows(self, account):
        tasks = {row['id']: row for row in self.client.catalog['tasks']}
        account['rows'] = []
        for task_id, bean in sorted(self.client.tasks.items(), reverse=True):
            task = tasks.get(task_id)
            account['rows'].append({'id': task_id, 'name': task['name'] if task else f'未收录关卡 {task_id}',
                'count': bean['count'], 'start_at': bean['startTime'],
                'finish_at': finish_at(bean, task, self.client.upgrade, self.client.monthly_rate()) if task else None,
                'members': list(bean['gunSpiritIds'])})

    def _reconcile(self, account):
        pending = account['pending']
        if not pending:
            self.client.unknown = False
            return True
        current = self.client.tasks.get(pending['id'])
        receipt = self.client.unresolved
        matched = (receipt is not None and receipt['name'] == pending['rpc']
                   and receipt['params'][0] == pending['id']
                   and receipt['generation'] == self.client.generation
                   and pending['pid'] == self.client.bridge.pid and receipt['code'] is not None)
        proved = pending['kind'] == 'claim' and current is None
        if pending['kind'] == 'dispatch' and current is not None:
            sent_after = pending.get('server_time')
            proved = (type(sent_after) is int and current['startTime'] >= sent_after
                      and current['count'] == pending['count']
                      and sorted(current['gunSpiritIds']) == pending.get('member_templates'))
        if proved or (matched and receipt['code'] != 1):
            detail = ('派遣已确认' if pending['kind'] == 'dispatch' else '领取状态已确认') if proved or receipt['code'] == 1 else '上次操作已被服务器拒绝'
            self._record(account, f'{detail}：关卡 {pending["id"]}')
            account['pending'] = None
            self._save()
            self.client.unknown, self.client.unresolved = False, None
            return True
        if matched:
            self.status = '已收到成功确认，等待派遣列表同步；未重复发送'
            return False
        if pending['pid'] != self.client.bridge.pid:
            # The old game connection is gone; a fresh server task map has
            # established the new state, so only new plans may be submitted.
            self._record(account, '旧游戏进程请求未确认；已按新连接任务状态重新规划')
            account['pending'] = None
            self._save()
            self.client.unknown, self.client.unresolved = False, None
            return True
        self.status = '上次派遣操作仍待服务器确认；正在只读核对，未重复消耗'
        return False

    def _inventory_version(self, warehouse_bridge, inventory):
        warehouse, bridge, user = self.warehouse, self.client.bridge, self.client.user
        if (warehouse is None or warehouse.bridge is not warehouse_bridge or warehouse.inventory is not inventory
                or bridge is None or bridge.session is None or user is None or warehouse_bridge.session is None
                or warehouse_bridge.pid != bridge.pid or warehouse_bridge.socket is None
                or warehouse_bridge.socket != bridge.master_socket
                or not inventory.ready or not inventory.live or inventory.account_uid != user['uid']
                or not inventory.login_stamp
                or (self.client.login_stamp is not None and self.client.login_stamp != inventory.login_stamp)):
            return None
        return (warehouse_bridge.session, warehouse_bridge.pid, warehouse_bridge.socket,
                inventory.account_uid, inventory.login_stamp, inventory.revision, inventory.update_seq)

    def _inventory(self):
        warehouse = self.warehouse
        if warehouse is None:
            return [], {}, None
        warehouse_bridge, inventory = warehouse.bridge, warehouse.inventory
        with warehouse_bridge.lock, inventory.condition:
            version = self._inventory_version(warehouse_bridge, inventory)
            if version is None:
                return [], {}, None
            items = inventory.snapshot()['items']
        stock, guns = {}, []
        for row in items:
            if row['type'] == 3:
                stock[row['tid']] = stock.get(row['tid'], 0) + row['amount']
            avatar = self.client.catalog['gunSpiritAvatars'].get(str(row['tid']))
            properties = self.client.catalog['gunSpiritProperties'].get(str(row['tid']))
            if (row['type'] == 2 and avatar and avatar['type'] == 6 and properties
                    and row.get('expiredTime') == 0):
                guns.append({'id': row['id'], 'tid': row['tid'], 'lv': self.client.gun_levels.get(row['tid'], 0),
                             'xlv': avatar['xlv'], 'group': properties['group'], 'elementType': properties['elementType']})
        return guns, stock, (warehouse_bridge, inventory, version)

    @contextmanager
    def _dispatch_stock(self, scope):
        warehouse_bridge, inventory, version = scope
        with warehouse_bridge.lock, inventory.condition:
            if self._inventory_version(warehouse_bridge, inventory) != version:
                raise SendContextChanged('派遣库存已变化，请求尚未发送')
            yield  # The bridge releases these locks before waiting for the native receipt.

    def _operate(self, account, kind, task_id, count=0, members=(), *, context, member_templates=(), stock_scope=None):
        if (not self.running or self.closed.is_set() or self.client.stopped.is_set()
                or context != self.client.mutation_context()):
            raise SendContextChanged('派遣调度已变化，请求尚未发送')
        pending = {'kind': kind, 'rpc': 'expediteTask' if kind == 'dispatch' else 'acquireExpeditionReward',
                   'id': task_id, 'count': count, 'member_templates': sorted(member_templates),
                   'server_time': int(self.client.server_now() / 1000),
                   'pid': self.client.bridge.pid, 'at': time.time()}
        account['pending'] = pending
        try:
            self._save(required=True)  # Retain an intent before any consumption.
        except Exception:
            account['pending'] = None
            raise
        try:
            if kind == 'dispatch':
                self.client.dispatch(task_id, count, members, member_templates=member_templates, context=context,
                                     post_scope=self._dispatch_stock(stock_scope))
            else:
                self.client.claim(task_id, context=context)
        except (SendContextChanged, DispatchRefused):
            account['pending'] = None
            self._save()
            raise
        except Exception as exc:
            report_background_failure('rift_dispatch', exc)
            raise
        self._record(account, f'{"派遣成功" if kind == "dispatch" else "领取成功"}：关卡 {task_id}'
                              + (f' · {count} 次' if count else ''))
        account['pending'] = None
        self.client.unresolved = None
        self._update_rows(account)
        self._save()

    def tick(self):
        with self.lock:
            pending = self.accounts.get(self.current_account, {}).get('pending')
            if (self.closed.is_set() or self.busy or not (self.running or self.refresh_requested.is_set() or pending)
                    or self.clock() < self.next_poll):
                return
            self.busy = True
            run_epoch = self.client.control_epoch
            self.client.stopped.clear()
        try:
            if not self._attach():
                self.next_poll = self.clock() + 2
                return
            self.client.refresh()
            context = self.client.mutation_context()
            account = self._account()
            self._update_rows(account)
            self.refresh_requested.clear()
            self.next_poll = self.clock() + 2
            if not self._reconcile(account):
                self._save()
                return
            self._save()
            if (not self.running or run_epoch != self.client.control_epoch or self.closed.is_set()
                    or (self.busy_provider and self.busy_provider())):
                self.status = '派遣记录已同步；等待自动调度恢复'
                return
            now = self.client.server_now() / 1000
            due = [row for row in account['rows'] if row['finish_at'] is not None and row['finish_at'] + 1 <= now]
            if due:
                self._operate(account, 'claim', due[0]['id'], context=context)
                self.status = f'领取成功：{due[0]["name"]}；立即核对并补派下一队'
                self.next_poll = 0
                return
            if len(self.client.tasks) >= self.client.upgrade['teamNum']:
                self.status = f'队伍已满（{len(self.client.tasks)} / {self.client.upgrade["teamNum"]}），等待完成后自动领取'
                deadlines = [row['finish_at'] + 1 - now for row in account['rows'] if row['finish_at'] is not None]
                self.next_poll = self.clock() + min(10, max(.5, min(deadlines))) if deadlines else self.clock() + 10
                return
            guns, _, _ = self._inventory()
            if not guns:
                self.status = '等待本次登录的永久枪灵库存；请在软件运行期间登录游戏，缓存仅用于显示完成时间'
                return
            ids = [row['id'] for row in self.client.catalog['tasks']
                   if row['diffId'] in self.client.user['completed'] and row['id'] not in self.client.tasks
                   and row['lv'] <= self.client.upgrade['unlockTaskLv']]
            for index in range(0, len(ids), 8):
                self.client.query_conditions(ids[index:index + 8])
            guns, stock, stock_scope = self._inventory()
            if not guns:
                self.status = '当前库存已变化，等待可派遣的永久枪灵'
                return
            catalog = dict(self.client.catalog, tasks=list(self.client.catalog['tasks']))
            while True:
                plan = next_dispatch(catalog, self.client.user, self.client.upgrade,
                                     self.client.tasks, self.client.conditions, guns, stock)
                if plan is None:
                    break
                task_id = plan['task']['id']
                signature = (self.client.conditions.get(task_id), plan['count'], tuple(plan['members']),
                             tuple(sorted(self.client.gun_levels.items())), tuple(sorted(self.client.upgrade.items())),
                             self.client.user['silver'], self.client.user['normalActionPoint'],
                             self.client.user['challengeNumRecord'].get(str(plan['task']['challengeNumType']), 0),
                             stock.get(plan['task']['cardId'], 0))
                if self.rejected.get((self.client.user['uid'], task_id)) != signature:
                    break
                catalog['tasks'] = [row for row in catalog['tasks'] if row['id'] != task_id]
            if plan is None:
                self.status = '已从后往前检查；当前枪灵条件、资源或挑战次数不足，继续等待'
                self.next_poll = self.clock() + 10
                return
            if self.running and not self.client.stopped.is_set() and not self.closed.is_set():
                try:
                    self._operate(account, 'dispatch', task_id, plan['count'], plan['members'],
                                  context=context, member_templates=plan['member_templates'], stock_scope=stock_scope)
                except DispatchRefused as exc:
                    self.rejected[(context[1], plan['task']['id'])] = signature
                    self._record(account, f'跳过关卡 {plan["task"]["id"]}：{exc}')
                    self._save()
                    self.status = f'{exc}；继续尝试更前面的关卡'
                    self.next_poll = 0
                    return
                self.status = f'派遣成功：{plan["task"]["name"]} · {plan["count"]} 次；继续填充空闲队伍'
                self.next_poll = 0
        except InterruptedError:
            pass
        except Exception as exc:
            self.status = str(exc)
            self.next_poll = self.clock() + 5
        finally:
            self.busy = False

    def snapshot(self):
        with self.lock:
            account = self.accounts.get(self.current_account, {})
            return {'running': self.running, 'busy': self.busy, 'status': self.status,
                    'rows': copy.deepcopy(account.get('rows', [])),
                    'pending': copy.deepcopy(account.get('pending')),
                    'history': copy.deepcopy(account.get('history', [])),
                    'server_now': self.client.server_now() / 1000 if self.client.server_ms is not None else None,
                    'capacity': self.client.upgrade['teamNum'] if self.client.upgrade else None}

    def _listen(self):
        while not self.closed.wait(.5):
            self.tick()

    def close(self):
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            self.client.stop()
            self._save()
        threading.Thread(target=self.client.close, name='MacroFlowRiftDispatchClose', daemon=True).start()
