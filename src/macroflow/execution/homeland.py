"""Confirmed lobby requests and account state for homeland workbench recipes."""
from __future__ import annotations

from collections.abc import Mapping
import json
import math
from pathlib import Path
import threading
import time

from .adventure_protocol import arguments


def integer(value, minimum=0):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value != int(value) or not minimum <= value < 2**53):
        raise ValueError('荣光号数值无效')
    return int(value)


def signed_integer(value):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value != int(value) or not -2**53 < value < 2**53):
        raise ValueError('荣光号有符号数值无效')
    return int(value)


def load_catalog():
    payload = json.loads(Path(__file__).with_name('homeland_catalog.json').read_text('utf-8'))
    recipes = {}
    for row in payload['recipes']:
        recipe_id = integer(row['id'], 1)
        for field in ('cooldown_id', 'cooldown_group', 'duration_ms'):
            integer(row[field], 1)
        if recipe_id in recipes or not row['name'] or not row['materials']:
            raise ValueError('荣光号配方目录无效')
        recipes[recipe_id] = row
    return recipes


def _ids(values):
    if not isinstance(values, (list, tuple)):
        raise ValueError('荣光号配方列表无效')
    result = [integer(value, 1) for value in values]
    if len(set(result)) != len(result):
        raise ValueError('荣光号配方列表重复')
    return set(result)


def partition_recipes(recipes, *, last_unlocked=()):
    unlocked, locked = [], []
    for row in recipes:
        state = row.get('unlocked')
        group = unlocked if state is True or (state is None and row['id'] in last_unlocked) else locked
        group.append(row)
    return unlocked, locked


class HomelandClient:
    def __init__(self, *, clock=time.monotonic, timeout=15.0):
        self.catalog = load_catalog()
        self.clock, self.timeout = clock, timeout
        self.condition = threading.Condition(threading.RLock())
        self.rpc_lock = threading.Lock()
        self.stopped = threading.Event()
        self.bridge = None
        self.unlocked = set()
        self.last_unlocked = frozenset()
        self.making = set()
        self.cooldowns = {}
        self.sequences = {'build': 0, 'cooldown': 0, 'time': 0}
        self.valid = set()
        self.server_ms = None
        self.server_at = 0.0
        self.generation = 0
        self.pending = None
        self.unknown = False
        self.unknown_session = None
        self.reason = '等待游戏大厅连接'

    @property
    def ready(self):
        return self.valid == {'build', 'cooldown', 'time'}

    @property
    def status(self):
        return self.reason

    @status.setter
    def status(self, value):
        self.reason = str(value)

    def stop(self):
        self.stopped.set()
        with self.condition:
            self.condition.notify_all()

    def invalidate(self, reason, **_kwargs):
        with self.condition:
            if self.pending is not None:
                self.unknown = True
                self.unknown_session = self.pending['session']
            if self.ready or self.pending is not None:
                self.stopped.set()
            self.valid.clear()
            self.unlocked.clear()
            self.making.clear()
            self.cooldowns.clear()
            self.server_ms = None
            self.generation += 1
            self.reason = str(reason)
            self.condition.notify_all()

    def _cooldown(self, raw):
        if not isinstance(raw, Mapping):
            raise ValueError('荣光号冷却条目无效')
        cooldown_id = integer(raw['tid'])
        if cooldown_id == 0:
            return None
        return {'tid': cooldown_id, 'dateline': integer(raw['dateline'], 1)}

    def receive(self, message):
        name = message.get('functionName')
        if name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
            self.invalidate('登录状态已更新，请刷新荣光号配方')
            return
        if name not in ('callbackGetHomelandBuildData', 'callbackGetGameCoolDownInfo',
                        'onGameCoolDownChanged', 'callbackMakeHomelandFormula',
                        'callbackAcquireHomelandFormula', 'callBackSyncServerTime'):
            return
        with self.condition:
            try:
                values = arguments(message)
                if name == 'callbackGetHomelandBuildData':
                    if len(values) != 1 or not isinstance(values[0], Mapping):
                        raise ValueError('荣光号建设状态无效')
                    unlocked = _ids(values[0]['formulaIds'])
                    making = _ids(values[0]['makingFormulaIds'])
                    self.unlocked, self.making = unlocked, making
                    self.last_unlocked = frozenset(unlocked)
                    self.sequences['build'] += 1
                    self.valid.add('build')
                elif name == 'callbackGetGameCoolDownInfo':
                    if len(values) != 1 or not isinstance(values[0], (Mapping, list, tuple)):
                        raise ValueError('荣光号冷却列表无效')
                    raw_rows = values[0].values() if isinstance(values[0], Mapping) else values[0]
                    rows = [row for raw in raw_rows if (row := self._cooldown(raw)) is not None]
                    if len({row['tid'] for row in rows}) != len(rows):
                        raise ValueError('荣光号冷却条目重复')
                    self.cooldowns = {row['tid']: row for row in rows}
                    self.sequences['cooldown'] += 1
                    self.valid.add('cooldown')
                elif name == 'callBackSyncServerTime':
                    if len(values) != 2:
                        raise ValueError('服务器时间无效')
                    signed_integer(values[1])
                    self.server_ms, self.server_at = integer(values[0], 1), self.clock()
                    self.sequences['time'] += 1
                    self.valid.add('time')
                elif name == 'onGameCoolDownChanged':
                    if len(values) != 2:
                        raise ValueError('荣光号冷却更新无效')
                    cooldown_id = integer(values[0], 1)
                    raw = values[1]
                    if raw is None or (isinstance(raw, Mapping) and integer(raw['tid']) == 0):
                        self.cooldowns.pop(cooldown_id, None)
                    else:
                        row = self._cooldown(raw)
                        if row['tid'] != cooldown_id:
                            raise ValueError('荣光号冷却 ID 不一致')
                        self.cooldowns[cooldown_id] = row
                else:
                    self._acknowledge(name, values)
            except (ValueError, TypeError, KeyError, IndexError) as exc:
                self.invalidate(f'荣光号响应无效：{exc}')
            self.condition.notify_all()

    def _acknowledge(self, name, values):
        expected = 2 if name == 'callbackMakeHomelandFormula' else 3
        if len(values) != expected:
            raise ValueError('荣光号确认参数无效')
        if name == 'callbackAcquireHomelandFormula' and not isinstance(values[1], (list, tuple)):
            raise ValueError('荣光号领取奖励列表无效')
        code, recipe_id = integer(values[0]), integer(values[-1], 1)
        pending = self.pending
        if pending is not None and pending['callback'] == name and pending['id'] == recipe_id:
            pending['code'] = code

    def _request(self, name, values, *, sequence=None, recipe_id=None):
        with self.rpc_lock:
            bridge = self.bridge
            if bridge is None or bridge.session is None or bridge.master_socket is None:
                raise RuntimeError('尚未识别游戏大厅账号连接')
            with self.condition:
                if self.stopped.is_set():
                    raise InterruptedError('已停止荣光号制作')
                if self.unknown and bridge.session is self.unknown_session:
                    raise RuntimeError('上次荣光号请求结果不明，请重新连接大厅后再试')
                if recipe_id is not None and self.unknown:
                    raise RuntimeError('上次请求结果不明，请重新连接大厅后刷新状态')
                generation = self.generation
                previous = self.sequences[sequence] if sequence else None
                pending = None
                if recipe_id is not None:
                    callback = ('callbackMakeHomelandFormula' if name == 'makeHomelandFormula'
                                else 'callbackAcquireHomelandFormula')
                    pending = {'callback': callback, 'id': recipe_id, 'code': None, 'session': bridge.session}
                    self.pending = pending
                sent_at = self.clock()
            try:
                bridge.send('master', name, values, self.stopped)
                deadline = time.monotonic() + self.timeout
                with self.condition:
                    while True:
                        if self.stopped.is_set():
                            raise InterruptedError('已停止；在途请求不会重发')
                        if generation != self.generation:
                            raise RuntimeError(self.reason)
                        if pending is not None and pending['code'] is not None:
                            if pending['code'] != 1:
                                raise ValueError(f'服务器拒绝{("制作" if name == "makeHomelandFormula" else "领取")}，错误码 {pending["code"]}；请检查材料及工作台状态')
                            return sent_at
                        if sequence and self.sequences[sequence] > previous:
                            return sent_at
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError('等待荣光号服务器确认超时，结果不明，未重发')
                        self.condition.wait(min(.05, remaining))
            except Exception as exc:
                with self.condition:
                    if pending is not None and pending['code'] is None:
                        self.unknown = True
                        self.unknown_session = bridge.session
                    self.reason = str(exc)
                raise
            finally:
                with self.condition:
                    self.pending = None

    def refresh(self):
        with self.condition:
            bridge = self.bridge
            if bridge is None or bridge.session is None:
                raise RuntimeError('尚未识别游戏大厅账号连接')
            if self.unknown and bridge.session is self.unknown_session:
                raise RuntimeError('上次荣光号请求结果不明，请重新连接大厅后再试')
        self._request('syncServerTime', [], sequence='time')
        self._request('getHomelandBuildData', [], sequence='build')
        self._request('getGameCoolDownInfo', [], sequence='cooldown')
        with self.condition:
            if self.ready and self.unknown and self.bridge.session is not self.unknown_session:
                self.unknown = False
                self.unknown_session = None

    def make(self, recipe_id):
        with self.condition:
            self._require_recipe(recipe_id)
            recipe = self.catalog[recipe_id]
            if recipe['cooldown_id'] in self.cooldowns or recipe_id in self.making:
                raise RuntimeError('所选配方仍在制作或等待领取，未重复制做')
        return self._request('makeHomelandFormula', [recipe_id], recipe_id=recipe_id)

    def claim(self, recipe_id):
        with self.condition:
            self._require_recipe(recipe_id)
            due = self.due_at(recipe_id)
            if due is None or self.clock() < due:
                raise RuntimeError('所选配方尚未到领取时间')
            group = self.catalog[recipe_id]['cooldown_group']
        self._request('onGameCoolDownCompleted', [group], recipe_id=recipe_id)

    def _require_recipe(self, recipe_id):
        if not self.ready:
            raise RuntimeError('请先同步荣光号建设与冷却状态')
        if recipe_id not in self.unlocked:
            raise RuntimeError('所选配方尚未解锁，未消耗材料')

    def due_at(self, recipe_id):
        with self.condition:
            recipe = self.catalog[recipe_id]
            bean = self.cooldowns.get(recipe['cooldown_id'])
            if bean is None:
                return None
            if self.server_ms is None:
                raise RuntimeError('尚未同步服务器时间')
            return self.server_at + (bean['dateline'] + recipe['duration_ms'] - self.server_ms) / 1000

    def due_recipe_ids(self):
        with self.condition:
            if not self.ready:
                return []
            now = self.clock()
            return [recipe_id for recipe_id in sorted(self.catalog)
                    if recipe_id in self.unlocked
                    and (due := self.due_at(recipe_id)) is not None
                    and now >= due]

    def next_due_at(self):
        with self.condition:
            if not self.ready:
                return None
            due_times = [due for recipe_id in sorted(self.catalog)
                         if recipe_id in self.unlocked
                         for due in (self.due_at(recipe_id),) if due is not None]
            return min(due_times, default=None)

    def snapshot(self):
        with self.condition:
            return {'ready': self.ready, 'reason': self.reason, 'unknown': self.unknown,
                    'last_unlocked': sorted(self.last_unlocked),
                    'generation': self.generation, 'recipes': [
                        {**row, 'unlocked': row['id'] in self.unlocked if 'build' in self.valid else None}
                        for row in self.catalog.values()]}

    def close(self):
        self.stop()
        bridge = self.bridge
        self.bridge = None
        if bridge is not None:
            bridge.close()
