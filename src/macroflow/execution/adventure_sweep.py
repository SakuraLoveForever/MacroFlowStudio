"""Classical sweeping with acknowledgements for raids, items and restored quota."""
from collections.abc import Mapping
import json
from pathlib import Path
import threading
import time

from .adventure_protocol import arguments
from .adventure_bridge import SendContextChanged
from .homeland import integer

SNAPSHOT_SECONDS = 30
QUOTA_PUSH_GRACE_SECONDS = .15

# The ordinary Endless Zone's native panel always targets the first level of each mode.
ENDLESS_ZONE_MODES = {
    'solo': {'name': '无尽战区单人挑战', 'id': 30011, 'limit_lv': 10,
             'quota_type': 14000, 'quota_max': 3, 'raid_type': 30001, 'raid_max': 3},
    'multi': {'name': '无尽战区多人挑战', 'id': 30012, 'limit_lv': 10,
              'quota_type': 14500, 'quota_max': 3, 'raid_type': 30002, 'raid_max': 3},
}


def load_catalog():
    return json.loads(Path(__file__).with_name('adventure_sweep_catalog.json').read_text('utf-8'))


def _count_record(record):
    if not isinstance(record, Mapping) or any(not str(key).isdecimal() for key in record):
        raise ValueError('扫荡次数记录无效')
    return {str(key): integer(value, 0) for key, value in record.items()}


def _endless_zone_waves(record):
    waves = {}
    if isinstance(record, Mapping):
        for diff in ENDLESS_ZONE_MODES.values():
            key = str(diff['quota_type'])
            mode = record.get(key)
            if isinstance(mode, Mapping):
                try:
                    waves[key] = integer(mode.get('maxRpgInfinityWave'))
                except ValueError:
                    pass
    return waves


class AdventureSweepClient:
    def __init__(self, *, timeout=15, clock=time.monotonic):
        self.catalog, self.timeout, self.clock = load_catalog(), timeout, clock
        self.condition = threading.Condition(threading.RLock())
        self.rpc_lock = threading.Lock()
        self.stopped = threading.Event()
        self.bridge = self.user = self.pending = None
        self.completed = set()
        self.unknown = False
        self.generation = self.user_seq = self.time_seq = 0
        self.server_ms = None
        self.server_at = 0
        self._snapshot = self._raid_quota = None
        self._snapshot_at = 0
        self._raid_event = self._snapshot_raid_event = 0

    def invalidate(self, reason, **kwargs):
        with self.condition:
            if self.pending and self.pending['mutation'] and not self.pending['done']:
                self.unknown = True
            self.generation += 1
            self.user = None
            self.completed.clear()
            self._snapshot = self._raid_quota = None
            self.condition.notify_all()

    def _note_raid_quota(self, record):
        if self._raid_quota is not None:
            quota_type, expected = self._raid_quota
            if record.get(quota_type, 0) >= expected:
                self._raid_quota = None

    def _receive_raid(self, raid_type, count):
        pending = self.pending
        if (pending is None or pending['generation'] != self.generation
                or pending['name'] != 'raidRpgBattleField' or pending['key'] != (raid_type, count)):
            self._raid_event += 1  # A manual or otherwise untracked sweep needs a fresh server read.
            return
        if pending['done']:
            return
        quota_type, expected_quota, raid_key, expected_raids = pending['raid']
        raids = self.user['raidNumRecord']
        raids[raid_key] = max(raids.get(raid_key, 0), expected_raids)
        if quota_type is not None:
            self._raid_quota = (quota_type, expected_quota)
            self._note_raid_quota(self.user['challengeNumRecord'])
        pending['done'] = True

    def receive(self, message):
        name = message.get('functionName')
        if name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
            self.invalidate('账号登录状态变化')
            return
        try:
            values = arguments(message)
            with self.condition:
                if name == 'callBackSyncServerTime' and len(values) == 2:
                    stamp = integer(values[0], 1)
                    self.server_ms, self.server_at = stamp, self.clock()
                    self.time_seq += 1
                elif name == 'callbackGetClientRpgUserInfo' and len(values) == 1:
                    data = values[0]
                    bean = data['rpgBean']
                    normalized = {key: integer(bean[key], 1 if key == 'uid' else 0)
                                  for key in ('uid', 'lv', 'vipExpireTimestamp')}
                    for key in ('challengeNumRecord', 'raidNumRecord'):
                        normalized[key] = _count_record(bean[key])
                    normalized['endless_zone_waves'] = _endless_zone_waves(data.get('rpgInfinityRecordMap'))
                    try:
                        normalized['normalActionPoint'] = integer(bean.get('normalActionPoint'))
                    except ValueError:
                        pass  # Mainline requires this field; trial and forbidden use their own quotas.
                    completed = data['rpgCompletedGameDifficultyIdArray']
                    if not isinstance(completed, (list, tuple)):
                        raise ValueError('关卡解锁记录无效')
                    completed = {integer(value, 1) for value in completed}
                    if self.user is not None and self.user['uid'] != normalized['uid']:
                        self.invalidate('账号已变化')
                    elif self.user is not None and self._snapshot is not None and self._snapshot == self._scope():
                        raids = normalized['raidNumRecord']
                        for raid_type, used in self.user['raidNumRecord'].items():
                            raids[raid_type] = max(raids.get(raid_type, 0), used)
                    self.completed = completed
                    self.user = normalized
                    self._note_raid_quota(normalized['challengeNumRecord'])
                    self.user_seq += 1
                elif name == 'onChangeRpgBeanPropertyValue' and len(values) == 2 and values[0] == 'challengeNumRecord':
                    record = _count_record(values[1])
                    if self.user is not None:
                        self.user['challengeNumRecord'] = record
                    self._note_raid_quota(record)
                    pending = self.pending
                    if pending and pending['generation'] == self.generation and pending['restore'] is not None:
                        quota_type, used = pending['restore']
                        if record.get(quota_type, 0) < used:
                            pending['done'] = True
                elif name == 'onChangeRpgBeanPropertyValue' and len(values) == 2 and values[0] == 'normalActionPoint':
                    if self.user is not None:
                        self.user['normalActionPoint'] = integer(values[1])
                elif name == 'callbackRaidRpgBattleField' and len(values) == 9 and isinstance(values[8], (list, tuple)):
                    self._receive_raid(integer(values[0], 1), integer(values[1], 1))
                elif name == 'callbackUseStorageItem' and self.pending:
                    pending = self.pending
                    if (pending['generation'] == self.generation and pending['name'] == 'useStorageItem'
                            and pending['restore'] is None):
                        if len(values) == 1 and str(integer(values[0], 1)) == pending['key']:
                            pending['done'] = True
                self.condition.notify_all()
        except (KeyError, TypeError, ValueError):
            return  # Malformed or unrelated replies never acknowledge a mutation.

    def mutation_context(self):
        with self.condition:
            bridge = self.bridge
            return (self.generation, self.user['uid'] if self.user is not None else None,
                    bridge.session if bridge is not None else None,
                    bridge.master_socket if bridge is not None else None)

    def _check_send_context(self, context):
        with self.condition:
            if context is None or self.mutation_context() != context:
                raise SendContextChanged('扫荡账号已变化，本次请求尚未发送')
            if self._snapshot is not None and self._snapshot != self._scope():
                raise SendContextChanged('扫荡日期或连接已变化，本次请求尚未发送')
            if self._raid_event != self._snapshot_raid_event:
                raise SendContextChanged('检测到其他扫荡，本次请求尚未发送')
            return True

    def _request(self, name, params, *, key=None, sequence=None, context=None, quota_type=None,
                 difficulty=None, before_send=None):
        mutation = key is not None
        with self.rpc_lock:
            with self.condition:
                if self.stopped.is_set():
                    raise InterruptedError('扫荡已停止')
                if mutation and self.unknown:
                    raise RuntimeError('上次扫荡结果未知，未重复发送')
                if mutation:
                    self._check_send_context(context)
                    if self._raid_quota is not None:
                        raise SendContextChanged('本批挑战次数尚未更新，本次请求尚未发送')
                if self.bridge is None or self.bridge.session is None or self.bridge.master_socket is None:
                    raise RuntimeError('等待游戏大厅账号连接')
                generation = self.generation
                sent = getattr(self, sequence) if sequence else 0
                restore = None
                raid = None
                if quota_type is not None:
                    used = self.user['challengeNumRecord'].get(quota_type, 0)
                    if used < params[1]:
                        raise SendContextChanged('挑战次数已变化，本次恢复请求尚未发送')
                    restore = (quota_type, used)
                if difficulty is not None:
                    quota, expected_quota = None, None
                    raid_type, count = str(key[0]), key[1]
                    expected_raids = self.user['raidNumRecord'].get(raid_type, 0) + count
                    if 'quota_type' in difficulty:
                        quota = str(difficulty['quota_type'])
                        expected_quota = self.user['challengeNumRecord'].get(quota, 0) + count
                        if expected_quota > difficulty['quota_max']:
                            raise SendContextChanged('挑战额度已变化，本次扫荡尚未发送')
                    if expected_raids > difficulty['raid_max']:
                        raise SendContextChanged('扫荡额度已变化，本次请求尚未发送')
                    raid = (quota, expected_quota, raid_type, expected_raids)
                pending = {'name': name, 'key': key, 'mutation': mutation,
                           'generation': generation, 'done': False, 'restore': restore, 'raid': raid}
                self.pending = pending
            try:
                if mutation:
                    def validate():
                        return self._check_send_context(context) and (before_send is None or before_send())

                    self.bridge.send('master', name, params, self.stopped, expected_context=context,
                                     before_post=validate)
                else:
                    self.bridge.send('master', name, params, self.stopped)
                deadline = self.clock() + self.timeout
                with self.condition:
                    while True:
                        # Stop prevents further requests but cannot undo a matched receipt.
                        if mutation and pending['done'] and generation == self.generation:
                            return
                        if self.stopped.is_set() or generation != self.generation:
                            raise InterruptedError('扫荡连接变化或已停止，未重发')
                        if not mutation and getattr(self, sequence) > sent:
                            return
                        remaining = deadline - self.clock()
                        if remaining <= 0:
                            raise TimeoutError('扫荡请求等待确认超时，未重发')
                        self.condition.wait(min(.05, remaining))
            except SendContextChanged:
                if mutation:
                    self.unknown = False  # invalidate() may have marked this pending request; it was never sent.
                raise
            except Exception:
                if mutation:
                    self.unknown = True
                raise
            finally:
                with self.condition:
                    self.pending = None

    def _scope(self):
        if self.user is None or self.server_ms is None:
            return None
        day = int((self.server_now() + 8 * 3_600_000) // 86_400_000)
        return self.mutation_context(), day

    def _snapshot_reusable(self):
        return (self._snapshot is not None and self._snapshot == self._scope()
                and self.clock() - min(self.server_at, self._snapshot_at) < SNAPSHOT_SECONDS)

    def refresh(self, *, reuse=False):
        reuse_clock = False
        with self.condition:
            if reuse and self._snapshot_reusable():
                self.condition.wait_for(
                    lambda: self._raid_quota is None or self.stopped.is_set() or not self._snapshot_reusable(),
                    timeout=QUOTA_PUSH_GRACE_SECONDS)
                if self.stopped.is_set():
                    raise InterruptedError('扫荡已停止')
                reuse_clock = self._snapshot_reusable()
                if reuse_clock and self._raid_quota is None and self._raid_event == self._snapshot_raid_event:
                    return
        if not reuse_clock:
            self._request('syncServerTime', [], sequence='time_seq')
        with self.condition:
            if self._snapshot != self._scope():
                self._raid_quota = None
            raid_event = self._raid_event
        self._request('getClientRpgUserInfo', [], sequence='user_seq')
        with self.condition:
            if self._raid_quota is not None:
                raise RuntimeError('等待服务器更新本批挑战次数')
            if self._raid_event != raid_event:
                raise RuntimeError('等待服务器同步新的扫荡次数')
            self._snapshot, self._snapshot_at = self._scope(), self.clock()
            self._snapshot_raid_event = raid_event

    def server_now(self):
        if self.server_ms is None:
            raise RuntimeError('等待服务器时间')
        return self.server_ms + (self.clock() - self.server_at) * 1000

    def raid(self, difficulty, count, *, context, before_send=None):
        count = integer(count, 1)
        if count > 100:
            raise ValueError('扫荡次数超过每关上限')
        self._request('raidRpgBattleField', [difficulty['id'], difficulty.get('multiplier', 1), count],
                      key=(difficulty['raid_type'], count), context=context, difficulty=difficulty,
                      before_send=before_send)

    def use_item(self, instance_id, count, *, context, quota_type=None, before_send=None):
        instance_id, count = str(instance_id), integer(count, 1)
        if not instance_id.isdecimal() or count > 100:
            raise ValueError('扫荡道具或数量无效')
        integer(int(instance_id), 1)
        quota_type = str(integer(quota_type, 1)) if quota_type is not None else None
        self._request('useStorageItem', [instance_id, count],
                      key=instance_id, context=context, quota_type=quota_type, before_send=before_send)

    def stop(self):
        self.stopped.set()
        with self.condition:
            self.condition.notify_all()

    def close(self):
        self.stop()
        bridge, self.bridge = self.bridge, None
        if bridge is not None:
            bridge.close()
