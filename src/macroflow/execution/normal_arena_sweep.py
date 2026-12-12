"""普通角斗场扫荡：复用大厅自身连接发送 raidRpgBattleField。

线上参数顺序为 [difficultyId, multipleId, count]，难度 34011..34101 共用 raid 类型
34012；仅在服务器当前层为 0 且还有挑战次数时初始化，不重置正在进行的层数。
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import time

from .adventure_bridge import SendContextChanged
from .adventure_protocol import arguments
from .adventure_sweep import AdventureSweepClient
from .homeland import integer, signed_integer

ARENA_RACE_TYPE = 18901
ARENA_RAID_TYPE = 34012
ARENA_RAID_MAX = 10
MAX_COUNT = 10
_FLOORS = tuple({'id': 34011 + 10 * index, 'floor': index + 1, 'raid_type': ARENA_RAID_TYPE,
                 'raid_max': ARENA_RAID_MAX, 'multiplier': 1} for index in range(10))
FLOORS = {floor['id']: floor for floor in _FLOORS}
ORDER = tuple(FLOORS)


def floor_ids():
    return ORDER


def floor_by_id(difficulty_id):
    floor = FLOORS.get(integer(difficulty_id, 1))
    if floor is None:
        raise ValueError('普通角斗场层数不在已核实范围内')
    return floor


class NormalArenaSweep(AdventureSweepClient):
    """按指定层扫荡；次数由服务器剩余 raid 次数与本地上限共同决定。"""

    def __init__(self, **options):
        super().__init__(**options)
        self.arena = self._arena_scope = None
        self.arena_seq = 0
        self._reset_status = None

    def invalidate(self, reason, **kwargs):
        with self.condition:
            self.arena = self._arena_scope = None
            super().invalidate(reason, **kwargs)

    def _receive_arena(self, record):
        if not isinstance(record, Mapping) or self.user is None:
            return False
        uid, race = integer(record['userId'], 1), integer(record['raceType'], 1)
        floor, challenges = integer(record['currentDifficultId']), integer(record['challengeNum'])
        if (uid != self.user['uid'] or race != ARENA_RACE_TYPE
                or floor != 0 and floor not in FLOORS):
            return False
        self.arena = dict(userId=uid, raceType=race, currentDifficultId=floor, challengeNum=challenges)
        self._arena_scope = self._scope()
        self.arena_seq += 1
        return True

    def receive(self, message):
        name = message.get('functionName')
        if name not in ('callBackGetRpgArenaInfo', 'callbackResetRpgArenaData'):
            return super().receive(message)
        try:
            values = arguments(message)
            with self.condition:
                if name == 'callBackGetRpgArenaInfo' and len(values) == 1:
                    self._receive_arena(values[0])
                elif name == 'callbackResetRpgArenaData' and len(values) == 2:
                    status, record = signed_integer(values[0]), values[1]
                    if status == 1:
                        if not self._receive_arena(record):
                            return
                    elif status != -2:
                        return
                    pending = self.pending
                    if (pending is not None and pending['generation'] == self.generation
                            and pending['name'] == 'resetRpgArenaData' and pending['key'] == ARENA_RACE_TYPE):
                        self._reset_status = status
                        pending['done'] = True
                self.condition.notify_all()
        except (KeyError, TypeError, ValueError):
            return

    def refresh(self, *, reuse=False):
        super().refresh(reuse=reuse)
        self._request('getRpgArenaInfo', [], sequence='arena_seq')

    def _current_arena(self):
        return self.arena if self._arena_scope == self._scope() else None

    def used_raids(self):
        if self.user is None:
            raise RuntimeError('等待游戏大厅账号记录')
        return integer(self.user['raidNumRecord'].get(str(ARENA_RAID_TYPE), 0))

    def remaining(self):
        record = self._current_arena()
        if record is not None and record['currentDifficultId'] == 0 and record['challengeNum'] == 0:
            return 0
        return max(0, min(ARENA_RAID_MAX, ARENA_RAID_MAX - self.used_raids()))

    def current_floor(self):
        """服务器的普通角斗场进度独立于今日扫荡次数。"""
        record = self._current_arena()
        return FLOORS.get(record['currentDifficultId']) if record is not None else None

    def _check_arena(self, floor):
        record = self._current_arena()
        if (record is None or record['currentDifficultId'] != floor
                or floor == 0 and record['challengeNum'] == 0):
            raise SendContextChanged('普通角斗场进度已变化，本次请求尚未发送')
        return True

    def _prepare_floor(self, context):
        self._check_send_context(context)
        record = self._current_arena()
        if record is None:
            raise RuntimeError('等待服务器同步普通角斗场进度')
        if record['currentDifficultId'] == 0:
            if record['challengeNum'] == 0:
                raise RuntimeError('普通角斗场今日挑战次数已用完，无可扫荡进度')
            self._reset_status = None
            self._request('resetRpgArenaData', [ARENA_RACE_TYPE], key=ARENA_RACE_TYPE,
                          context=context, before_send=lambda: self._check_arena(0))
            if self._reset_status == -2:
                raise RuntimeError('普通角斗场今日挑战次数已用完')
        difficulty = self.current_floor()
        if difficulty is None:
            raise RuntimeError('等待服务器确认普通角斗场初始化进度')
        return difficulty

    def sweep(self, count=1, *, floor, context=None, refresh=True):
        count = integer(count, 1)
        if not 1 <= count <= MAX_COUNT:
            raise ValueError('单次扫荡次数必须是 1..10')
        difficulty = floor_by_id(floor)
        if refresh:
            self.refresh(reuse=True)
        count = min(count, difficulty['raid_max'], self.remaining())
        if count < 1:
            raise RuntimeError('普通角斗场本批扫荡次数已用完')
        context = self.mutation_context() if context is None else context
        self._check_send_context(context)
        self._prepare_floor(context)
        self._check_arena(difficulty['id'])
        self.raid(difficulty, count, context=context,
                  before_send=lambda: self._check_arena(difficulty['id']))
        return count

    def sweep_auto(self, count=1, *, start=None, probe_seconds=None):
        """Sweep one recorded current floor; an absent receipt remains unknown."""
        count = integer(count, 1)
        if count > MAX_COUNT:
            raise ValueError('单次扫荡次数必须是 1..10')
        self.refresh(reuse=True)
        context = self.mutation_context()
        if self.unknown:
            raise RuntimeError('上次扫荡结果未知，未重复发送')
        if self.remaining() < 1:
            raise RuntimeError('普通角斗场今日可扫荡进度或次数已用完')
        current = self._prepare_floor(context)
        difficulty = current if start is None else floor_by_id(start)
        timeout = self.timeout
        try:
            if probe_seconds is not None:
                self.timeout = probe_seconds
            try:
                swept = self.sweep(count, floor=difficulty['id'], context=context, refresh=False)
            except TimeoutError as exc:
                raise TimeoutError(
                    f"普通角斗场第 {difficulty['floor']} 层扫荡回执超时，结果未知；"
                    '已停止，未探测其他层或重复发送') from exc
            return difficulty['id'], swept
        finally:
            self.timeout = timeout

    def sweep_progress(self, *, count=1, start=None, probe_seconds=None, limit=None):
        """Continue confirmed sweeps until the daily quota or requested limit is reached."""
        results, difficulty_id = [], start
        self.refresh()
        if self.unknown:
            raise RuntimeError('上次扫荡结果未知，未重复发送')
        while self.remaining() and (limit is None or len(results) < limit):
            swept_floor, swept = self.sweep_auto(count, start=difficulty_id, probe_seconds=probe_seconds)
            results.append((swept_floor, swept))
            difficulty_id = None
        return results


def attach(client, *, timeout=60.0):
    from .adventure_bridge import AdventureBridge
    from .lobby_rewards import lobby_pid

    pid = lobby_pid()
    if pid is None:
        raise RuntimeError('等待游戏大厅登录')
    client.stopped.clear()
    if client.bridge is not None:
        client.close()
    client.bridge = AdventureBridge(client, require_unity=False)
    client.bridge.connect(pid)
    deadline = time.monotonic() + timeout
    while client.bridge.master_socket is None:
        if time.monotonic() >= deadline:
            raise RuntimeError('等待识别游戏大厅账号连接超时')
        client.bridge.probe_master(client.stopped)
        time.sleep(.2)
    return client


def main(argv=None):
    parser = argparse.ArgumentParser(description='通过游戏大厅自身的连接扫荡普通角斗场')
    parser.add_argument('--floor', type=int, default=None, help='难度 ID，取 34011、34021 …… 34101；省略则用当前记录层')
    parser.add_argument('--from', dest='start', type=int, default=None, help='指定本次起始层，不自动试其他层')
    parser.add_argument('--all', action='store_true', help='连续扫荡到每日额度用尽或结果未知')
    parser.add_argument('--count', type=int, default=1, help='每次请求的扫荡次数（1..10）')
    parser.add_argument('--probe', type=float, default=None, help='单次回执等待秒数，默认使用客户端等待时间')
    options = parser.parse_args(argv)
    client = NormalArenaSweep()
    try:
        attach(client)
        if options.floor is not None:
            swept = client.sweep(options.count, floor=options.floor)
            print(f'普通角斗场扫荡已确认：难度 {options.floor}，次数 {swept}，'
                  f'累计已用 {client.used_raids()}/{ARENA_RAID_MAX}')
        elif options.all:
            for difficulty_id, swept in client.sweep_progress(
                    count=options.count, start=options.start, probe_seconds=options.probe):
                print(f'普通角斗场扫荡已确认：难度 {difficulty_id}，次数 {swept}，'
                      f'累计已用 {client.used_raids()}/{ARENA_RAID_MAX}')
        else:
            difficulty_id, swept = client.sweep_auto(options.count, start=options.start,
                                                     probe_seconds=options.probe)
            print(f'普通角斗场扫荡已确认：难度 {difficulty_id}，次数 {swept}，'
                  f'累计已用 {client.used_raids()}/{ARENA_RAID_MAX}')
        return 0
    finally:
        client.close()


if __name__ == '__main__':
    raise SystemExit(main())
