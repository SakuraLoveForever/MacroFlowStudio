"""Account-pinned expedition RPCs. Queries remain available after an uncertain write."""
from collections.abc import Mapping
import threading
import time

from .adventure_bridge import SendContextChanged
from .adventure_protocol import arguments
from .homeland import integer, signed_integer
from .rift_dispatch import load_catalog, rows
from .warehouse_protocol import instance_id, login_stamp


class DispatchRefused(ValueError):
    pass


def task_bean(raw):
    if not isinstance(raw, Mapping) or not isinstance(raw.get('gunSpiritIds'), (list, tuple)):
        raise ValueError('派遣任务格式无效')
    members = [instance_id(key) for key in raw['gunSpiritIds']]
    if len(members) != len(set(members)):
        raise ValueError('派遣成员重复')
    return {'startTime': integer(raw['startTime']), 'count': integer(raw['count']),
            'gunSpiritIds': members}


class RiftDispatchClient:
    def __init__(self, *, timeout=15, clock=time.monotonic):
        self.catalog, self.timeout, self.clock = load_catalog(), timeout, clock
        self.condition = threading.Condition(threading.RLock())
        self.rpc_lock = threading.Lock()
        self.stopped = threading.Event()
        self.bridge = self.user = self.pending = None
        self.tasks, self.conditions, self.gun_levels = {}, {}, {}
        self.upgrade = None
        self.server_ms, self.server_at = None, 0
        self.generation = 0
        self.sequences = {}
        self.unknown = False
        self.unresolved = None
        self.login_stamp = None
        self._login_uid = None
        self._awaiting_login_profile = False
        self.control_epoch = 0

    def stop(self):
        self.stopped.set()
        with self.condition:
            self.control_epoch += 1
            self.condition.notify_all()

    def invalidate(self, reason, *, preserve_account=True):
        with self.condition:
            if self.pending and self.pending['mutation'] and self.pending['code'] is None:
                self.unknown = True
            self.generation += 1
            if not preserve_account:
                self.login_stamp = self._login_uid = None
                self._awaiting_login_profile = False
            self.user = self.upgrade = self.server_ms = None
            self.tasks, self.conditions, self.gun_levels = {}, {}, {}
            self.condition.notify_all()

    def mutation_context(self):
        with self.condition:
            bridge = self.bridge
            return (self.generation, self.user['uid'] if self.user else None,
                    bridge.session if bridge else None, bridge.master_socket if bridge else None,
                    self.control_epoch)

    def _advance(self, key):
        self.sequences[key] = self.sequences.get(key, 0) + 1

    def receive(self, message):
        name = message.get('functionName')
        if name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
            with self.condition:
                self.invalidate('派遣账号登录状态变化', preserve_account=False)
                try:
                    values = arguments(message)
                except ValueError:
                    return
                if values and (stamp := login_stamp(values[0])) is not None:
                    self.login_stamp = stamp
                    self._login_uid = int(values[0]['userId'])
                    self._awaiting_login_profile = True
            return
        if name not in ('callBackSyncServerTime', 'callbackGetClientRpgUserInfo',
                        'callbackGetExpeditionTaskBeans', 'callbackQueryExpeditionConditions',
                        'callbackGetUpgradeInfo', 'callbackExpediteTask', 'callbackAcquireExpeditionReward'):
            return
        with self.condition:
            try:
                values = arguments(message)
                if name == 'callBackSyncServerTime' and len(values) == 2:
                    self.server_ms, self.server_at = integer(values[0], 1), self.clock()
                    self._advance('time')
                elif name == 'callbackGetClientRpgUserInfo' and len(values) == 1:
                    data, bean = values[0], values[0]['rpgBean']
                    record = bean['challengeNumRecord']
                    if not isinstance(record, Mapping):
                        raise ValueError('派遣挑战次数格式无效')
                    completed = data['rpgCompletedGameDifficultyIdArray']
                    if not isinstance(completed, (list, tuple)):
                        raise ValueError('派遣通关列表格式无效')
                    user = {key: integer(bean[key], 1 if key == 'uid' else 0)
                            for key in ('uid', 'silver', 'normalActionPoint')}
                    user['challengeNumRecord'] = {str(integer(int(key), 1)): integer(value)
                                                   for key, value in record.items()}
                    user['completed'] = {integer(key, 1) for key in completed}
                    monthly = data.get('monthlyCardBean')
                    user['monthly_expiry'] = integer(monthly['timeExpired']) if monthly is not None else 0
                    uid = user['uid']
                    if self._awaiting_login_profile and self._login_uid != uid:
                        return  # An older profile cannot override a verified full login.
                    if self._login_uid not in (None, uid) or (self.user and self.user['uid'] != uid):
                        self.invalidate('派遣账号变化', preserve_account=False)
                    self._awaiting_login_profile = False
                    self.user = user
                    self._advance('user')
                elif name == 'callbackGetExpeditionTaskBeans' and len(values) == 1:
                    if not isinstance(values[0], Mapping):
                        raise ValueError('派遣队伍列表格式无效')
                    tasks = {}
                    for key, raw in values[0].items():
                        if raw is not None:
                            normalized = task_bean(raw)
                            if normalized['startTime'] > 0:
                                if not normalized['count'] or not normalized['gunSpiritIds']:
                                    raise ValueError('活动派遣队伍为空')
                                tasks[integer(int(key), 1)] = normalized
                    self.tasks = tasks
                    self._advance('tasks')
                elif name == 'callbackGetUpgradeInfo' and len(values) == 2:
                    system, beans = values
                    if not isinstance(beans, (list, tuple)):
                        raise ValueError('派遣升级状态格式无效')
                    if system == 'gunSpiritExpedition':
                        matching = [raw for raw in beans if integer(raw['expLine']) == 61000]
                        if len(matching) > 1:
                            raise ValueError('派遣建设状态重复')
                        level = integer(matching[0]['level']) if matching else 0
                        config = next((row for row in self.catalog['upgrades'].values()
                                       if row['expLine'] == 61000 and row['level'] == level), None)
                        if config is None:
                            raise ValueError('派遣建设等级未收录')
                        outputs = rows(config['outputs'])
                        if len(outputs) != 1:
                            raise ValueError('派遣建设输出不唯一')
                        self.upgrade = {key: integer(outputs[0][key], 0 if key == 'accRate' else 1)
                                        for key in ('teamNum', 'slotNum', 'unlockTaskLv', 'accRate')}
                        self._advance(system)
                    elif system == 'gunSpiritService':
                        self.gun_levels = {integer(int(raw['subId']), 1): integer(raw['level']) for raw in beans}
                        self._advance(system)
                elif name == 'callbackQueryExpeditionConditions' and len(values) == 1:
                    if not isinstance(values[0], Mapping):
                        raise ValueError('派遣条件状态无效')
                    conditions = {integer(int(key), 1): integer(value, 1) for key, value in values[0].items()}
                    pending = self.pending
                    if pending and pending['name'] == 'queryExpeditionConditions':
                        if not set(pending['params'][0]) <= conditions.keys():
                            return
                        self.conditions.update(conditions)
                        self._advance('conditions')
                elif name in ('callbackExpediteTask', 'callbackAcquireExpeditionReward'):
                    pending = self.pending if self.pending and self.pending['mutation'] else self.unresolved
                    if not pending or not pending['mutation'] or pending['generation'] != self.generation:
                        return
                    expected = 'callbackExpediteTask' if pending['name'] == 'expediteTask' else 'callbackAcquireExpeditionReward'
                    if name != expected or len(values) != 3 or integer(values[1], 1) != pending['params'][0]:
                        return
                    code = signed_integer(values[0])
                    if code == 1:
                        if name == 'callbackExpediteTask':
                            bean = task_bean(values[2])
                            if (bean['count'] != pending['params'][1] or bean['startTime'] <= 0
                                    or sorted(bean['gunSpiritIds']) != pending['member_templates']):
                                return
                            self.tasks[values[1]] = bean
                        else:
                            if not isinstance(values[2], (list, tuple)):
                                return
                            self.tasks.pop(values[1], None)
                    pending['code'] = code
            except (ValueError, KeyError, TypeError, IndexError):
                return  # A malformed message cannot confirm a query or a consuming write.
            self.condition.notify_all()

    def _request(self, name, params, *, sequence=None, context=None, member_templates=None, post_scope=None):
        mutation = sequence is None
        with self.rpc_lock:
            with self.condition:
                if self.stopped.is_set():
                    raise SendContextChanged('派遣已停止，请求尚未发送')
                if mutation and self.unknown:
                    raise RuntimeError('上次派遣请求结果待核对，未重复发送')
                if mutation and (self.user is None or context is None or self.mutation_context() != context):
                    raise SendContextChanged('派遣账号连接变化，请求尚未发送')
                bridge = self.bridge
                if bridge is None or bridge.session is None or bridge.master_socket is None:
                    raise RuntimeError('等待派遣大厅连接')
                generation, before = self.generation, self.sequences.get(sequence, 0)
                pending = self.pending = dict(name=name, params=params, mutation=mutation,
                                              generation=generation, code=None,
                                              member_templates=member_templates)
            try:
                if mutation:
                    sent = bridge.send('master', name, params, self.stopped, expected_context=context,
                                       before_post=lambda: self.mutation_context() == context, post_scope=post_scope)
                    if sent is False:
                        raise SendContextChanged('派遣账号连接变化，请求尚未发送')
                else:
                    bridge.send('master', name, params, self.stopped)
                deadline = self.clock() + self.timeout
                with self.condition:
                    while True:
                        if self.stopped.is_set() or self.generation != generation:
                            raise InterruptedError('派遣连接变化或已停止，未重发')
                        if mutation and pending['code'] is not None:
                            if pending['code'] != 1:
                                raise DispatchRefused(f'服务器拒绝派遣操作，错误码 {pending["code"]}')
                            return
                        if sequence and self.sequences.get(sequence, 0) > before:
                            return
                        remaining = deadline - self.clock()
                        if remaining <= 0:
                            raise TimeoutError('派遣请求等待确认超时，将先查询任务状态')
                        self.condition.wait(min(.05, remaining))
            except SendContextChanged:
                if mutation:
                    with self.condition:
                        self.pending = None
                        self.unknown = False  # The bridge proved this request never left the process.
                raise
            except Exception:
                if mutation and pending['code'] is None:
                    self.unknown = True
                    self.unresolved = pending
                raise
            finally:
                with self.condition:
                    self.pending = None

    def refresh(self):
        for name, params, sequence in (
                ('syncServerTime', [], 'time'), ('getClientRpgUserInfo', [], 'user'),
                ('getUpgradeInfo', ['gunSpiritExpedition'], 'gunSpiritExpedition'),
                ('getUpgradeInfo', ['gunSpiritService'], 'gunSpiritService'),
                ('getExpeditionTaskBeans', [], 'tasks')):
            self._request(name, params, sequence=sequence)

    def query_conditions(self, task_ids):
        self._request('queryExpeditionConditions', [list(task_ids)], sequence='conditions')

    def server_now(self):
        if self.server_ms is None:
            raise RuntimeError('派遣服务器时间待同步')
        return self.server_ms + (self.clock() - self.server_at) * 1000

    def monthly_rate(self):
        if self.user['monthly_expiry'] < self.server_now():
            return 1
        infos = list(self.catalog['monthlyCardInfo'].values())
        if len(infos) != 1 or any(key in infos[0] for key in ('startTime', 'endTime')):
            raise ValueError('月卡派遣时间配置需要重新核对')
        reduction = integer(infos[0].get('reduceExpeditionTime', 0))
        if reduction >= 1000:
            raise ValueError('月卡派遣时间倍率无效')
        return (1000 - reduction) / 1000

    def dispatch(self, task_id, count, members, *, member_templates, context, post_scope=None):
        self._request('expediteTask', [integer(task_id, 1), integer(count, 1), list(members)],
                      context=context, member_templates=sorted(instance_id(tid) for tid in member_templates),
                      post_scope=post_scope)

    def claim(self, task_id, *, context):
        self._request('acquireExpeditionReward', [integer(task_id, 1)], context=context)

    def close(self):
        self.stop()
        if self.bridge is not None:
            self.bridge.close()
