"""Lobby APC framing plus push-driven warehouse tracking; never sends input."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
import json
import hashlib
import math
import os
from pathlib import Path
import threading
import time
from .adventure_protocol import FrameStream

MAX_AMOUNT = 100                 # 客户端自己的“全部使用”在数量大于 100 时改走手动面板
EMPTY_SETTLE_SECONDS = 1.0       # 扣减和派生礼包可能分成不同的库存推送。
PACK_TYPE = 4                    # 普通礼包：ServersLogic.useStoragePack
RUNE_PACK_TYPE = 21              # 符文包：ServersLogic.useStorageRunePack
# 类型 → 请求名；两者参数都是 [String 实例 ID, int 数量]（见 StorageMediator.onUseAllPack）。
# 回包 onUseStoragePack(int, Array) / callbackUseStorageRunePack(int, Array) 的第一个参数
# 在客户端 handler 里未使用、且与配置 tid 对不上，故只用于展示，不作为确认依据。
USE_METHODS = {PACK_TYPE: 'useStoragePack', RUNE_PACK_TYPE: 'useStorageRunePack'}
TYPE_LABELS = {PACK_TYPE: '普通礼包', RUNE_PACK_TYPE: '符文包'}


def instance_id(value):
    if isinstance(value, str):
        if not value.isascii() or not value.isdigit():
            raise ValueError('物品实例 ID 无效')
        value = int(value)
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value != int(value) or not 0 < value < 2**53):
        raise ValueError('物品实例 ID 无效')
    return str(int(value))


def _integer(value, minimum=0, maximum=2**31 - 1):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value != int(value) or not minimum <= value <= maximum):
        raise ValueError('库存数值无效')
    return int(value)


def _bean(raw):
    if not isinstance(raw, Mapping):
        raise ValueError('库存条目无效')
    item = {'id': instance_id(raw['id']), 'tid': _integer(raw['tid'], 1),
            'type': _integer(raw['type'], 1), 'amount': _integer(raw['amount'])}
    if 'expiredTime' in raw:
        item['expiredTime'] = _integer(raw['expiredTime'], maximum=2**53 - 1)
    return item


def login_stamp(user):
    """Identify the same full login seen by independent passive observers."""
    if not isinstance(user, Mapping) or not isinstance(user.get('storageMap'), Mapping):
        return None
    try:
        payload = [_integer(user['userId'], 1, 2**53 - 1),
                   _integer(user.get('operatorId', 0)), _integer(user.get('loginId', 0)),
                   sorted((_bean(raw) for raw in user['storageMap'].values()), key=lambda row: row['id'])]
    except (ValueError, KeyError, TypeError):
        return None
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def arguments(message):
    params = message.get('parameters')
    if isinstance(params, Mapping):
        if set(params) != {str(i) for i in range(len(params))}:
            raise ValueError('协议参数数组无效')
        return [params[str(i)] for i in range(len(params))]
    if isinstance(params, (list, tuple)):
        return list(params)
    raise ValueError('协议参数缺失')


def _u29(value):
    """AMF3 variable-length unsigned integer, up to four bytes."""
    if not 0 <= value < 2**29:
        raise ValueError('AMF3 整数超出范围')
    if value < 0x80:
        return bytes((value,))
    if value < 0x4000:
        return bytes((0x80 | value >> 7, value & 0x7F))
    if value < 0x200000:
        return bytes((0x80 | value >> 14, 0x80 | value >> 7 & 0x7F, value & 0x7F))
    return bytes((0x80 | value >> 22, 0x80 | value >> 15 & 0x7F,
                  0x80 | value >> 8 & 0x7F, value & 0xFF))


def _utf8(text):
    """Class, trait and dynamic-member names carry no string marker byte."""
    data = text.encode('utf-8')
    return _u29(len(data) << 1 | 1) + data


def _string(text):
    data = text.encode('utf-8')
    return b'\x06' + _u29(len(data) << 1 | 1) + data


def _amf3_array(values):
    """Dense array: 0x09, length, empty associative terminator, then values."""
    out = bytearray(b'\x09')
    out += _u29(len(values) << 1 | 1)
    out += b'\x01'
    for value in values:
        if isinstance(value, str):
            out += _string(value)
        elif isinstance(value, bool) or not isinstance(value, int):
            raise ValueError('不支持的 AMF3 参数')
        elif 0 <= value < 0x20000000:
            out += b'\x04' + _u29(value)
        else:
            raise ValueError('不支持的 AMF3 参数')
    return bytes(out)


def encode_rpc(name, params):
    """Only the two verified inventory-use requests can leave the process.

    Layout is byte-identical to the real client frames captured in
    docs/research/sweep95/evidence: 0x0A typed object, inline traits with two
    sealed members plus one dynamic member, then functionName, parameters and
    isTrace. pyamf writes a different (rejected) shape, so it stays decode-only.
    """
    if name not in ('useStoragePack', 'useStorageRunePack'):
        raise ValueError('不支持的仓库请求')
    if len(params) != 2:
        raise ValueError('不支持的仓库请求')
    key = instance_id(params[0])
    amount = _integer(params[1], 1, MAX_AMOUNT)
    return _encode_apc(name, [key, amount])


def encode_outfit(role_id, instance, *, wing=False, facade=0):
    """Encode one supported equipment change using the client's argument types."""
    if type(role_id) is not int or not 0 < role_id < 2**28:
        raise ValueError('角色编号无效')
    if type(wing) is not bool or type(facade) is not int or not 0 <= facade < 2**28 or (wing and facade):
        raise ValueError('装备部位参数无效')
    key = instance_id(instance)
    if wing:
        return _encode_apc('equipPropertyWing', [role_id, key])
    return _encode_apc('equipRootAvatarInfo', [role_id, key, facade])


def _encode_apc(name, parameters):
    body = bytearray(b'\x0a')
    body += b'\x2b'                      # inline traits: 2 sealed members, dynamic
    body += _utf8('common.net.APC')
    body += _utf8('functionName') + _utf8('parameters')
    body += _string(name)
    body += _amf3_array(parameters)
    body += _utf8('isTrace') + b'\x03' + b'\x01'
    return (len(body) + 1).to_bytes(4, 'big') + b'\0' + bytes(body)


def decode_rpc(body):
    import pyamf
    objects = list(pyamf.decode(body, encoding=pyamf.AMF3))
    if len(objects) != 1 or not isinstance(objects[0], Mapping) or not isinstance(objects[0].get('functionName'), str):
        raise ValueError('不是完整的大厅 APC 消息')
    return objects[0]


def cache_file():
    """登录快照缓存放在用户目录，和本地插件一样不进源码仓库。"""
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'MacroFlowStudio' / 'warehouse.json'


def read_cache(path=None):
    try:
        data = json.loads(Path(path or cache_file()).read_text('utf-8'))
        items = [_bean(value) for value in data['items']]
        owner = data.get('account_uid')
        return {'captured': str(data.get('captured') or ''), 'items': items,
                'account_uid': _integer(owner, 1, 2**53 - 1) if owner is not None else None}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_cache(items, captured, path=None, *, account_uid=None):
    target = Path(path or cache_file())
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {'version': 1, 'captured': str(captured or ''),
               'account_uid': _integer(account_uid, 1, 2**53 - 1) if account_uid is not None else None,
               'items': sorted(items, key=lambda item: item['id'])}
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False), 'utf-8')
    temporary.replace(target)



class WarehouseInventory:
    """Storage rows learned from the login snapshot and kept alive by pushes.

    服务器只在登录流程下发 storageMap；已登录的客户端再请求用户数据时该字段
    为 null，因此仓库表只能由登录快照打底、再由 onAddStorage/onDeleteStorage
    增量维护。
    """
    def __init__(self, persist=None):
        self.condition = threading.Condition()
        self.items = {}
        self.ready = False
        self.live = False
        self.account_uid = None
        self.login_stamp = None
        self.full_login_serial = 0
        self.reason = '等待大厅登录数据；如已登录请在大厅重新登录一次'
        self.captured = ''
        self.busy = False
        self.pending = None
        self.revision = 0
        self.update_seq = 0  # Stock pushes advance independently of login/invalidation.
        self.stock_observations = {}
        self.stock_snapshot_at = 0
        self.uncertain = set()   # 等待确认超时的实例 ID：结果不明，不再重发
        self.persist = persist

    def invalidate(self, reason):
        with self.condition:
            self.ready = False
            self.live = False
            self.login_stamp = None
            self.stock_observations.clear()
            self.stock_snapshot_at = 0
            self.pending = None
            self.reason = reason
            self.revision += 1
            self.condition.notify_all()

    def load(self, items, captured, *, account_uid=None):
        """Restore a previous login snapshot; still unverified against the server."""
        with self.condition:
            self.items = {item['id']: dict(item) for item in items}
            self.ready = True
            self.captured = str(captured or '')
            self.live = False
            self.login_stamp = None
            self.stock_observations.clear()
            self.stock_snapshot_at = 0
            self.pending = None
            self.account_uid = _integer(account_uid, 1, 2**53 - 1) if account_uid is not None else None
            self.reason = f'使用 {self.captured} 的登录快照，重新登录可刷新'
            self.revision += 1

    def snapshot(self, *, include_stock_observations=False):
        with self.condition:
            items = [dict(item) for item in self.items.values() if item['amount'] > 0]
            snapshot = {'ready': self.ready, 'live': self.live, 'reason': self.reason, 'busy': self.busy,
                        'account_uid': self.account_uid,
                        'login_stamp': self.login_stamp,
                        'full_login_serial': self.full_login_serial,
                        'captured': self.captured,
                        'items': sorted(items, key=lambda i: (i['type'], i['tid'], i['id']))}
            if include_stock_observations:
                snapshot['stock_observations'] = {str(tid): tuple(history)
                                                  for tid, history in self.stock_observations.items()}
                snapshot['stock_snapshot_at'] = self.stock_snapshot_at
            return snapshot

    def _observe_stock(self, tids):
        if not tids or not self.ready:
            return
        amounts = dict.fromkeys(tids, 0)
        for item in self.items.values():
            if item['type'] == 3 and item['tid'] in amounts:
                amounts[item['tid']] += item['amount']
        observed_at = time.time_ns()
        for tid, amount in amounts.items():
            self.stock_observations.setdefault(tid, deque(maxlen=8)).append((observed_at, amount))

    def openable(self):
        with self.condition:
            items = [dict(item) for item in self.items.values()
                     if item['type'] in USE_METHODS and item['amount'] > 0
                     and item['id'] not in self.uncertain]
        return sorted(items, key=lambda i: (i['type'], i['tid'], i['id']))

    def receive(self, message):
        name = message.get('functionName')
        if name not in ('callBackGetUserDataByLogin', 'callBackLoginSuccess', 'onAddStorage',
                        'onDeleteStorage', 'callbackUpdateStorages', 'callbackGetClientRpgUserInfo'):
            return
        try:
            values = arguments(message)
        except ValueError:
            return
        entry = values[0] if values else None
        with self.condition:
            try:
                updated = set()
                if name == 'callbackGetClientRpgUserInfo':
                    if self.ready and self.account_uid is not None and isinstance(entry, Mapping):
                        uid = _integer(entry['rpgBean']['uid'], 1, 2**53 - 1)
                        if self.account_uid != uid:
                            self.invalidate('仓库账号已变化，等待新登录的完整库存')
                elif name in ('callBackGetUserDataByLogin', 'callBackLoginSuccess'):
                    self._login(entry)
                elif name == 'onAddStorage':
                    updated.update(self._add(entry))
                elif name == 'callbackUpdateStorages':
                    if type(entry) is int and entry == 1:
                        if len(values) != 2 or not isinstance(values[1], (list, tuple)):
                            raise ValueError('仓库批量更新数据无效')
                        items = [_bean(raw) for raw in values[1]]
                        for index, item in enumerate(items):
                            previous = self.items.get(item['id'])
                            try:
                                updated.update(self._upsert(item, persist=False))
                            except ValueError:
                                if index:
                                    # The failed row already mutated live state. Publish
                                    # only the valid prefix without rolling that state back.
                                    prefix = dict(self.items)
                                    if previous is None:
                                        prefix.pop(item['id'], None)
                                    else:
                                        prefix[item['id']] = previous
                                    self._persist(prefix)
                                raise
                        if items:
                            self._persist()
                else:
                    updated.update(self._drop(entry))
                self._observe_stock(updated)
            except (ValueError, KeyError, TypeError) as exc:
                # 只有和本次在途请求的数量变化矛盾才会走到这里。
                self.invalidate(str(exc))
            self.condition.notify_all()

    def _add(self, raw):
        try:
            item = _bean(raw)
        except (ValueError, KeyError, TypeError):
            return ()  # 大厅推送里还有武器、角色等非仓库行，忽略即可。
        return self._upsert(item)

    def _drop(self, raw):
        try:
            return self._remove(instance_id(raw))
        except (ValueError, TypeError):
            return ()

    def _login(self, user):
        storage = user.get('storageMap') if isinstance(user, Mapping) else None
        if not isinstance(storage, Mapping):
            return  # 已登录后的重复请求只回标量；保留现有快照。
        items = [_bean(value) for value in storage.values()]
        if len({item['id'] for item in items}) != len(items):
            raise ValueError('仓库中有重复的实例 ID')
        self.items = {item['id']: item for item in items}
        self.stock_observations.clear()
        self.stock_snapshot_at = time.time_ns()
        self.ready = True
        self.pending = None
        self.uncertain.clear()
        self.live = True
        # Full login userId is the RPG bean's uid; characterId is a different ID.
        self.account_uid = _integer(user['userId'], 1, 2**53 - 1) if 'userId' in user else None
        self.login_stamp = login_stamp(user)
        self.full_login_serial += 1
        self.captured = time.strftime('%Y-%m-%d %H:%M')
        self.reason = f'已从本次登录同步仓库（{self.captured}）'
        self.revision += 1
        self.update_seq += 1
        self._persist()

    def _upsert(self, item, *, persist=True):
        previous = self.items.get(item['id'])
        if item['amount'] <= 0:
            self.items.pop(item['id'], None)
        else:
            self.items[item['id']] = item
        if previous != self.items.get(item['id']):
            self.update_seq += 1
        pending = self.pending
        if pending and item['id'] == pending['id']:
            remaining = pending['before'] - pending['amount']
            if item['amount'] > remaining:
                raise ValueError('库存变化与本次开启数量不一致，已停止')
            if item['amount'] == remaining:
                pending['updated'] = True
        if persist:
            self._persist()
        if previous != self.items.get(item['id']):
            return (row['tid'] for row in (previous, item) if row is not None and row['type'] == 3)
        return ()

    def _remove(self, key):
        previous = self.items.pop(key, None)
        if previous is not None:
            self.update_seq += 1
        pending = self.pending
        if pending and key == pending['id']:
            if pending['before'] != pending['amount']:
                raise ValueError('物品被提前删除，与本次开启数量不一致，已停止')
            pending['updated'] = True
        self._persist()
        return (previous['tid'],) if previous is not None and previous['type'] == 3 else ()

    def _persist(self, items=None):
        if self.persist is None or not self.ready:
            return
        try:
            source = self.items if items is None else items
            self.persist(self.captured, [dict(item) for item in source.values()])
        except OSError:
            pass  # 缓存只是加速启动，写失败不影响协议正确性。

    def require_revision(self, revision):
        with self.condition:
            if not self.ready:
                raise RuntimeError(self.reason)
            if self.revision != revision:
                raise RuntimeError('仓库被重新同步，已停止批量开启')

    def _wait(self, predicate, stop, timeout, revision):
        deadline = time.monotonic() + timeout
        while True:
            if stop.is_set():
                raise InterruptedError('已停止；在途请求不会重发')
            self.require_revision(revision)
            if predicate():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('等待服务器确认超时；未重发，请重新登录大厅刷新仓库')
            self.condition.wait(min(.05, remaining))

    def open_all(self, send, stop, timeout=15, progress=lambda total: None, *, expected_revision=None):
        """Open every pack and rune pack, one request at a time, never retry.

        每发一个请求都必须等到服务器推送把该实例的数量改成预期值（或整叠删除）
        才算成功；超时视为结果不明，跳过该物品继续下一个，绝不重发。
        """
        with self.condition:
            if self.busy:
                raise RuntimeError('仓库插件正在执行')
            revision = self.revision if expected_revision is None else expected_revision
            self.require_revision(revision)
            if stop.is_set():
                raise InterruptedError('已停止')
            self.busy = True
        total = 0
        missed = 0
        in_flight = None
        empty_deadline = None
        try:
            while True:
                if missed >= 2:
                    # 本地快照过期时服务器对这些实例 ID 静默丢弃，逐项等超时毫无意义。
                    raise RuntimeError('连续两个物品没有收到服务器确认，本地快照可能已过期；请在大厅重新登录刷新仓库')
                with self.condition:
                    self._wait(lambda: True, stop, timeout, revision)
                    candidates = self.openable()
                    if not candidates:
                        # A confirmed deduction is not the end of its reward
                        # pushes. Leave the receiver free to deliver nested gifts.
                        if total:
                            if empty_deadline is None:
                                empty_deadline = time.monotonic() + EMPTY_SETTLE_SECONDS
                            remaining = empty_deadline - time.monotonic()
                            if remaining > 0:
                                self.condition.wait(min(.05, remaining))
                                continue
                        return total
                    empty_deadline = None
                    item = candidates[0]
                    key, kind = item['id'], item['type']
                    amount = min(item['amount'], MAX_AMOUNT)
                    in_flight = key
                    pending = self.pending = {'id': key, 'tid': item['tid'], 'type': kind,
                                              'before': item['amount'], 'amount': amount,
                                              'updated': False}
                send(USE_METHODS[kind], [key, amount])
                with self.condition:
                    try:
                        self._wait(lambda: pending['updated'], stop, timeout, revision)
                        self.pending = None
                    except TimeoutError:
                        self.uncertain.add(key)
                        self.pending = None
                        self.reason = f'{len(self.uncertain)} 个物品等待确认超时，已跳过；重新登录可刷新'
                        self.condition.notify_all()
                        missed += 1
                        in_flight = None
                        continue
                missed = 0
                in_flight = None
                total += amount
                progress(total)
        except InterruptedError:
            with self.condition:
                if self.revision == revision:
                    if in_flight is not None:
                        # 请求已发出却没等到确认就停了：结果不明，再点一次不能拿同一批
                        # 实例重发，否则一叠 250 个会被连开两次。
                        self.uncertain.add(in_flight)
                    self.reason = '已停止；在途请求不会重发'
                    self.condition.notify_all()
            raise
        except Exception as exc:
            with self.condition:
                if self.revision == revision:
                    self.invalidate(str(exc))
            raise
        finally:
            with self.condition:
                self.pending = None
                self.busy = False
