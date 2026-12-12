"""Verified festival-channel gathering; uncertain mutations are never replayed."""
from collections.abc import Mapping
import gzip
import json
import math
from pathlib import Path
import threading
import time

from .adventure_bridge import SendContextChanged
from .adventure_protocol import arguments


def load_catalog():
    return json.loads(gzip.decompress(Path(__file__).with_name('forever_land_catalog.json.gz').read_bytes()))


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value != int(value) or not 0 <= value < 2**53:
        raise ValueError('采集响应数值无效')
    return int(value)


def pick_bean(raw):
    if not isinstance(raw, Mapping):
        raise ValueError('采集点状态无效')
    return {key: number(raw[key]) for key in ('pickId', 'pickGCid', 'pickLevel', 'pickTime', 'pickedNum')}


def point_category(config):
    return f"{config['pickItemType']}:{config['pickItemTid']}"


class ForeverLandClient:
    def __init__(self, *, clock=time.monotonic, timeout=15):
        self.catalog = load_catalog()
        self.clock, self.timeout = clock, timeout
        self.condition = threading.Condition(threading.RLock())
        self.rpc_lock = threading.Lock()
        self.stopped = threading.Event()
        self.bridge = None
        self.account_uid = None
        self._pending_login_uid = None
        self._cache_uid = None  # 0 means a login was observed but has no verified UID.
        self.user = None
        self.points = {}
        self.server_ms = None
        self.server_at = 0
        self.sequences = {'account': 0, 'user': 0, 'points': 0, 'time': 0}
        self.requested_points = set()
        self.pending = None
        self.unknown = False
        self.reason = '等待永恒之境采集频道'
        self.generation = 0

    def stop(self):
        self.stopped.set()
        with self.condition:
            self.generation += 1
            self.condition.notify_all()

    def invalidate(self, reason, *, preserve_account=False):
        with self.condition:
            if self.pending is not None and self.pending['code'] is None:
                self.unknown = True
            self.reason = str(reason)
            self.generation += 1
            if not preserve_account:
                self.account_uid = None
                self._pending_login_uid = None
            self.user = None
            self.points.clear()
            self.server_ms = None
            self.condition.notify_all()

    def receive(self, message):
        name = message.get('functionName')
        if name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
            with self.condition:
                self.invalidate('采集账号登录状态已变化，等待重新同步')
                self._cache_uid = 0
                try:
                    user, = arguments(message)
                    if (isinstance(user, Mapping) and (name == 'callBackLoginSuccess'
                            or number(user.get('loginRet')) == 1)):
                        self._cache_uid = number(user.get('userId'))
                        self._pending_login_uid = self._cache_uid or None
                except ValueError:
                    pass
            return
        if name not in ('callbackGetClientRpgUserInfo', 'callbackGetForeverLandUserBean', 'callbackGetForeverLandPickBeans',
                        'callbackPickForeverLandItem', 'callBackSyncServerTime'):
            return
        with self.condition:
            try:
                values = arguments(message)
                if name == 'callbackGetClientRpgUserInfo':
                    uid = number(values[0]['rpgBean']['uid']) if len(values) == 1 else 0
                    if uid == 0 or self._pending_login_uid not in (None, uid):
                        return
                    if self.account_uid is not None and self.account_uid != uid:
                        self.invalidate('采集账号已变化，等待重新同步')
                    self.account_uid = uid
                    self._cache_uid = uid
                    self._pending_login_uid = None
                    self.sequences['account'] += 1
                elif name == 'callbackGetForeverLandUserBean':
                    if len(values) != 1 or not isinstance(values[0], Mapping):
                        raise ValueError('采集用户状态无效')
                    raw = values[0]
                    self.user = {'level': number(raw['level']), 'pickTime': number(raw['pickTime']),
                                 'pickBean': pick_bean(raw['pickBean']) if raw.get('pickBean') else None}
                    self.sequences['user'] += 1
                elif name == 'callBackSyncServerTime':
                    if len(values) != 2:
                        raise ValueError('采集服务器时间无效')
                    self.server_ms, self.server_at = number(values[0]), self.clock()
                    self.sequences['time'] += 1
                elif name == 'callbackGetForeverLandPickBeans':
                    if len(values) != 2 or values[0] != 1 or not isinstance(values[1], (list, tuple)):
                        raise ValueError('采集点同步失败')
                    beans = [pick_bean(raw) for raw in values[1]]
                    if len({bean['pickId'] for bean in beans}) != len(beans):
                        raise ValueError('采集点同步条目重复')
                    if self.requested_points:
                        if any(bean['pickId'] not in self.requested_points for bean in beans):
                            return  # A delayed response for another page cannot confirm this query.
                        self.points.update({key: {'pickId': key, 'pickGCid': 0, 'pickLevel': 0,
                                                 'pickTime': 0, 'pickedNum': 0}
                                            for key in self.requested_points})
                    self.points.update({bean['pickId']: bean for bean in beans})
                    self.sequences['points'] += 1
                elif self.pending is not None:
                    if self.pending['generation'] != self.generation:
                        return
                    if len(values) != 3:
                        raise ValueError('采集确认参数无效')
                    code = number(values[0])
                    bean = pick_bean(values[1]) if code == 1 else None
                    if bean is not None and bean['pickId'] != self.pending['id']:
                        return
                    self.pending['code'] = code
                    if bean is not None:
                        self.points[bean['pickId']] = bean
                        if self.user is not None:
                            self.user.update(pickBean=bean, pickTime=bean['pickTime'])
            except (ValueError, KeyError, TypeError):
                self.invalidate('永恒之境响应无效，等待重新同步')
            self.condition.notify_all()

    def mutation_context(self):
        with self.condition:
            bridge = self.bridge
            return (self.generation, self.account_uid, bridge.session if bridge else None,
                    bridge.festival_socket if bridge else None)

    def cache_account_uid(self):
        with self.condition:
            return self._cache_uid

    def _request(self, name, params, *, sequence=None, point_id=None, role='festival', context=None,
                 before_post=None, post_scope=None):
        with self.rpc_lock:
            with self.condition:
                bridge = self.bridge
                if self.stopped.is_set():
                    raise InterruptedError('采集已停止')
                if self.unknown:
                    raise RuntimeError('上次采集结果不明，已停止且不会重复发送')
                if point_id is not None and (self.account_uid is None or self.mutation_context() != context):
                    raise SendContextChanged('采集账号连接变化，请求尚未发送')
                socket = (bridge.master_socket if role == 'master' else bridge.festival_socket) if bridge else None
                if bridge is None or bridge.session is None or socket is None:
                    raise RuntimeError('等待永恒之境采集频道确认')
                generation = self.generation
                previous = self.sequences[sequence] if sequence else None
                pending = {'id': point_id, 'code': None, 'generation': generation} if point_id is not None else None
                self.pending = pending
                if name == 'getForeverLandPickBeans':
                    self.requested_points = set(params[0])
            try:
                if pending is None:
                    bridge.send(role, name, params, self.stopped)
                else:
                    sent = bridge.send(role, name, params, self.stopped, expected_context=context,
                                       before_post=before_post, post_scope=post_scope)
                    if sent is False:
                        raise SendContextChanged('采集条件已变化，请求尚未发送')
                deadline = time.monotonic() + self.timeout
                with self.condition:
                    while True:
                        if self.stopped.is_set():
                            raise InterruptedError('采集已停止；在途请求不重发')
                        if self.generation != generation:
                            raise RuntimeError(self.reason)
                        if pending is not None and pending['code'] is not None:
                            if pending['code'] != 1:
                                raise ValueError(f'服务器拒绝采集，错误码 {pending["code"]}')
                            return
                        if sequence and self.sequences[sequence] > previous:
                            return
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError('等待采集服务器确认超时')
                        self.condition.wait(min(.05, remaining))
            except SendContextChanged:
                if pending is not None:
                    with self.condition:
                        self.pending = None
                        self.unknown = False
                raise
            except Exception:
                if pending is not None and pending['code'] is None:
                    self.unknown = True
                raise
            finally:
                with self.condition:
                    self.pending = None
                    self.requested_points.clear()

    def sync_account(self):
        if self.account_uid is None:
            self._request('getClientRpgUserInfo', [], sequence='account', role='master')

    def refresh(self):
        with self.condition:
            generation = self.generation
            previous = self.user['pickBean'] if self.user is not None else None
        self._request('syncServerTime', [], sequence='time', role='master')
        self._request('getForeverLandUserBean', [], sequence='user')
        with self.condition:
            if generation != self.generation or self.user is None:
                raise RuntimeError(self.reason)
            own = self.user['pickBean']
        if own and own['pickGCid'] and own['pickId']:
            self.query_points([own['pickId']])
        elif previous and previous['pickGCid'] and previous['pickId']:
            # The user reply can clear the current point before the next poll.
            self.query_points([previous['pickId']])
            return previous
        return None

    def query_points(self, ids):
        self._request('getForeverLandPickBeans', [list(ids)], sequence='points')

    def pick(self, point_id, *, context, before_post=None, post_scope=None):
        def current():
            return self.mutation_context() == context and (before_post is None or before_post())

        self._request('pickForeverLandItem', [point_id], point_id=point_id, context=context,
                      before_post=current, post_scope=post_scope)

    def server_now(self):
        if self.server_ms is None:
            raise RuntimeError('尚未同步采集服务器时间')
        return self.server_ms + (self.clock() - self.server_at) * 1000

    def cooldown_remaining(self, now):
        return max(0, (self.user['pickTime'] + 600_000 - now) / 1000)

    def collection_state(self, now, *, previous_pick=None):
        own = self.user['pickBean']
        current = bool(own and own['pickGCid'])
        tracked = own if current else previous_pick
        if tracked is None:
            return 'idle', None
        fresh = self.points.get(tracked['pickId'])
        config = next((row for row in self.catalog['points'] if row['id'] == tracked['pickId']), None)
        if fresh is None or config is None:
            raise RuntimeError('当前采集点未同步，未切换采集')
        if fresh['pickGCid'] != tracked['pickGCid']:
            return ('robbed' if fresh['pickGCid'] else 'idle'), None
        if not current:
            return 'idle', None
        progress = fresh['pickedNum'] + config['pickSpeed'] * max(0, now - fresh['pickTime']) / 60_000_000
        return ('active', config) if progress < config['pickTotal'] else ('idle', None)

    def available_points(self, category_key):
        grade = self.catalog['levels'].get(str(self.user['level']), 0)
        return [row for row in self.catalog['points']
                if row['pickGrade'] == grade
                and point_category(row) == category_key]

    def point_page(self, point_id=None):
        """Use the game's full level-filtered list, eight points per page."""
        with self.condition:
            if self.user is None:
                return None
            if point_id is None:
                own = self.user['pickBean']
                point_id = own['pickId'] if own else None
            grade = self.catalog['levels'].get(str(self.user['level']), 0)
            points = [row for row in self.catalog['points'] if row['pickGrade'] == grade]
            for index, row in enumerate(points):
                if row['id'] == point_id:
                    return index // 8 + 1, (len(points) + 7) // 8
        return None

    def point_available(self, config):
        bean = self.points.get(config['id'])
        return bean is not None and bean['pickGCid'] == 0 and bean['pickedNum'] < config['pickTotal']

    def close(self):
        self.stop()
        bridge, self.bridge = self.bridge, None
        if bridge is not None:
            bridge.close()
