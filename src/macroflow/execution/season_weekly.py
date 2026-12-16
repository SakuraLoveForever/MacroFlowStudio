"""Normal-channel rounds and server-confirmed seasonal participation achievements."""
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
import hashlib
import math
from pathlib import Path
import threading
import time

from .adventure_protocol import arguments
from .adventure_bridge import SendContextChanged

SERVER_ZONE = timezone(timedelta(hours=8))


def load_catalog():
    return json.loads(Path(__file__).with_name('season_weekly_catalog.json').read_text('utf-8'))


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value != int(value) or not 0 <= value < 2**53:
        raise ValueError('周常响应数值无效')
    return int(value)


def timestamp(value):
    if value.endswith(' 24:00:00'):
        return (datetime.fromisoformat(value[:10]).replace(tzinfo=SERVER_ZONE) + timedelta(days=1)).timestamp() * 1000
    return datetime.fromisoformat(value).replace(tzinfo=SERVER_ZONE).timestamp() * 1000


def active_tasks(catalog, now_ms):
    result = []
    for season in catalog['seasons']:
        if not timestamp(season['start']) <= now_ms < timestamp(season['end']):
            continue
        for task_id in season['task_ids']:
            row = catalog['tasks'][str(task_id)]
            if row['period']:
                start, end = row['period'].split('|')
                if not timestamp(start) <= now_ms < timestamp(end):
                    continue
            result.append(row)
    return result


def qualified_report(report, *, mode_id, room_id, character_id, min_seconds):
    """The raw report duration is seconds; task params encode milliseconds."""
    if not isinstance(report, Mapping) or report.get('roomId') != room_id or character_id is None:
        return False
    room = report.get('roomData')
    if not isinstance(room, Mapping) or room.get('raceType') != mode_id:
        return False
    rows = report.get('userReportList')
    if not isinstance(rows, (list, tuple)):
        return False
    matches = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        try:
            cid, server, operator = (number(row.get(key, 0)) for key in ('characterId', 'dId', 'operatorId'))
        except ValueError:
            continue
        # UserProxy.isSelf13726: local reports use 0/0; global IDs use
        # UserIdUtil.generateGCid14634 with verified constant pool values.
        identity = cid if server == operator == 0 else operator * 10**12 + server * 10**8 + cid
        if identity == character_id:
            matches.append(row)
    if len(matches) != 1:
        return False
    own = matches[0]
    duration = own.get('duration')
    return (type(duration) in (int, float) and math.isfinite(duration) and duration >= min_seconds
            and own.get('disconnectedFlag') is False)


class SeasonWeeklyClient:
    channel_receipts = True

    def __init__(self, *, clock=time.monotonic, timeout=15):
        self.catalog, self.clock, self.timeout = load_catalog(), clock, timeout
        self.condition = threading.Condition(threading.RLock())
        self.rpc_lock = threading.Lock()
        self.stopped = threading.Event()
        self.bridge = None
        self.generation = 0
        self.sequences = {'time': 0, 'tasks': 0, 'rooms': 0}
        self.server_ms, self.server_at = None, 0
        self.progress, self.claimed = {}, set()
        self.phase = 'idle'
        self.mode_id = self.room_id = self.character_id = None
        self.report = None
        self.round_token = 0
        self.report_token = None
        self.report_fingerprints = set()
        self.pending = None
        self.deadline = None
        self.unknown = False
        self.reason = '等待普通游戏频道；请先在游戏中进入普通频道'
        self.channel_kind = 'normal'
        self.round_context = None
        self.tasks_context = None
        self.rooms = []
        self.selected_room = None

    def stop(self):
        self.stopped.set()
        with self.condition:
            self.generation += 1
            if self.pending is not None:
                self.unknown = True
            elif self.round_context is not None:
                context = self.mutation_context()
                if context[1:] == self.round_context[1:]:
                    self.round_context = context
            self.condition.notify_all()

    def invalidate(self, reason, **_kwargs):
        with self.condition:
            self.generation += 1
            self.reason = str(reason)
            if self.pending is not None or self.phase != 'idle':
                self.unknown = True
            self.phase = 'failed' if self.unknown else 'idle'
            self.room_id = self.mode_id = self.character_id = None
            self.report = self.report_token = None
            self.pending = self.deadline = None
            self.progress, self.claimed = {}, set()
            self.server_ms = None
            self.rooms = []
            self.round_context = self.selected_room = None
            self.tasks_context = None
            self.condition.notify_all()

    def receive(self, message, *, channel_kind='normal', channel_socket=None):
        name = message.get('functionName')
        names = {'callBackSyncServerTime', 'callbackGetActivityDrawTasks', 'callbackCompleteRpgTask',
                 'callBackJoinRoom', 'callBackStartGame', 'callBackBattleEnd', 'callBackLeaveRoom',
                 'callBackFastJoinRoomIsFail', 'callBackStartGameFail', 'callBackWasKickedRoom',
                 'callbackBattleCancel', 'callBackLoginSuccess', 'callBackGetUserDataByLogin',
                 'callBackShowRoomList', 'callBackRoomNotExist', 'callBackRoomFull', 'callBackRoomBlackUser'}
        if name not in names:
            return
        with self.condition:
            room_message = name not in ('callBackSyncServerTime', 'callbackGetActivityDrawTasks',
                'callbackCompleteRpgTask', 'callBackLoginSuccess', 'callBackGetUserDataByLogin')
            if room_message and (channel_kind != self.channel_kind or (
                    channel_socket is not None and self.bridge is not None
                    and channel_socket != getattr(self.bridge, self.channel_kind + '_socket', None))):
                return
            if not room_message and channel_socket is not None and self.bridge is not None and (
                    channel_kind != 'master' or channel_socket != self.bridge.master_socket):
                return
            try:
                values = ([] if name in ('callBackLeaveRoom', 'callBackWasKickedRoom')
                          and message.get('parameters') is None else arguments(message))
                if name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
                    self.invalidate('登录状态已变化，请重新同步周常')
                elif name == 'callBackSyncServerTime':
                    self.server_ms, self.server_at = number(values[0]), self.clock()
                    self.sequences['time'] += 1
                elif name == 'callbackGetActivityDrawTasks':
                    if len(values) != 2 or not isinstance(values[0], Mapping) or not isinstance(values[1], (list, tuple)):
                        raise ValueError('赛季任务回包无效')
                    progress = {}
                    for raw in values[0].values():
                        if not isinstance(raw, Mapping) or not isinstance(raw.get('taskInfo'), Mapping):
                            raise ValueError('赛季任务进度条目无效')
                        task = raw['taskInfo']
                        key, target = number(task['id']), number(task['targetValue'])
                        cfg = self.catalog['tasks'].get(str(key))
                        if cfg is not None and target != cfg['targetValue']:
                            raise ValueError('赛季任务目标与当前目录不符')
                        progress[key] = number(raw['value'])
                    self.progress = progress
                    self.claimed = {number(key) for key in values[1]}
                    self.sequences['tasks'] += 1
                    self.tasks_context = self.mutation_context()
                elif name == 'callbackCompleteRpgTask' and self.pending is not None:
                    if (len(values) >= 2 and self.pending.get('task_id') == values[1]
                            and self.pending.get('context') == self.mutation_context()):
                        self.pending['code'] = number(values[0])
                elif name == 'callBackShowRoomList' and channel_kind == 'global':
                    if len(values) != 2 or not isinstance(values[0], (Mapping, list, tuple)):
                        raise ValueError('跨服房间列表无效')
                    rows = values[0].values() if isinstance(values[0], Mapping) else values[0]
                    self.rooms = [dict(row) for row in rows if isinstance(row, Mapping)]
                    self.sequences['rooms'] += 1
                elif name == 'callBackJoinRoom' and self.phase == 'joining':
                    if len(values) != 3 or values[0] != 1 or not isinstance(values[1], Mapping):
                        raise ValueError('普通模式进房未获成功确认')
                    room = values[1]
                    if (self.channel_kind == 'global'
                            and room.get('roomId') != self.selected_room):
                        return
                    if room.get('raceType') != self.mode_id:
                        raise ValueError('实际进入的房间模式不符')
                    self.room_id = number(room.get('id', room.get('roomId')))
                    self.phase, self.pending, self.deadline = 'joined', None, None
                    self.unknown = False
                elif name == 'callBackStartGame' and self.phase in ('joined', 'starting'):
                    if len(values) != (6 if self.channel_kind == 'global' else 7) or values[1] != self.room_id:
                        return
                    self.character_id = number(values[0])
                    self.phase, self.pending, self.deadline = 'battle', None, None
                    self.unknown = False
                elif name == 'callBackBattleEnd' and self.phase == 'battle':
                    report = values[0] if len(values) == 1 else None
                    if not isinstance(report, Mapping) or report.get('roomId') != self.room_id:
                        return
                    fingerprint = hashlib.sha256(json.dumps(report, sort_keys=True, default=str).encode('utf-8')).digest()
                    if fingerprint in self.report_fingerprints:
                        return
                    self.report_fingerprints.add(fingerprint)
                    self.report = dict(report)
                    self.report_token = (self.round_token, self.room_id)
                    self.phase = 'finished'
                elif name == 'callBackLeaveRoom':
                    if self.phase not in ('finished', 'leaving'):
                        if self.phase in ('joining', 'joined', 'starting', 'battle'):
                            self.phase = 'failed'
                            self.reason = '战斗自然结算前已离房，未计次且已停止'
                        return
                    self.phase, self.pending, self.deadline = 'idle', None, None
                    self.unknown = False
                elif name in ('callBackFastJoinRoomIsFail', 'callBackStartGameFail',
                              'callBackWasKickedRoom', 'callbackBattleCancel',
                              'callBackRoomNotExist', 'callBackRoomFull', 'callBackRoomBlackUser'):
                    self.pending, self.deadline = None, None
                    self.phase = 'failed'
                    self.reason = '匹配、开战或结算被服务器拒绝；已停止，未伪造计次'
            except (ValueError, TypeError, KeyError, IndexError):
                self.invalidate('普通模式或赛季任务响应无效，未继续发送')
            self.condition.notify_all()

    def _query(self, name, sequence, *, role='master', expected_context=None):
        with self.rpc_lock:
            with self.condition:
                previous, generation = self.sequences[sequence], self.generation
            if expected_context is None:
                self.bridge.send(role, name, [], self.stopped)
            else:
                self.bridge.send(role, name, [], self.stopped, expected_context=expected_context)
            deadline = time.monotonic() + self.timeout
            with self.condition:
                while True:
                    if self.stopped.is_set() or generation != self.generation:
                        raise InterruptedError('周常同步已取消')
                    if self.sequences[sequence] > previous:
                        return
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('等待赛季任务同步超时')
                    self.condition.wait(min(.05, remaining))

    def refresh(self):
        self._query('syncServerTime', 'time')
        self._query('getActivityDrawTasks', 'tasks')

    def admit_normal_channel(self, channel_id, *, expected_context=None):
        """Internal acceptance entry for one explicitly selected ordinary channel."""
        from .adventure_battle_exit import AdventureBattleExit

        with self.rpc_lock:
            with self.condition:
                context = self.mutation_context()
                if (self.stopped.is_set() or self.unknown or self.phase != 'idle' or self.pending is not None
                        or (expected_context is not None and context != expected_context)
                        or self.tasks_context is None or self.tasks_context != context or self.bridge is None):
                    raise SendContextChanged('当前账号、任务或空闲状态尚未确认，未切换普通频道')
                bridge = self.bridge
                self.phase = 'admitting'
            try:
                if AdventureBattleExit.find_battle(bridge.pid) is not None:
                    raise SendContextChanged('已有战斗正在运行，未切换普通频道')
                bridge.admit_normal(channel_id, self.stopped, expected_context=context, timeout=self.timeout)
            except (SendContextChanged, ValueError):
                raise
            except Exception:
                with self.condition:
                    self.unknown = True
                raise
            finally:
                with self.condition:
                    if self.phase == 'admitting':
                        self.phase = 'idle'

    def server_now(self):
        if self.server_ms is None:
            raise RuntimeError('尚未同步赛季服务器时间')
        return self.server_ms + (self.clock() - self.server_at) * 1000

    def tasks(self):
        return [row for row in active_tasks(self.catalog, self.server_now()) if row['period']]

    def task_value(self, task):
        return task['targetValue'] if task['id'] in self.claimed else self.progress.get(task['id'], 0)

    def claimable_tasks(self):
        return [row['id'] for row in self.tasks()
                if row['id'] not in self.claimed and self.task_value(row) >= row['targetValue']]

    def claim_ready(self, *, before_post=None):
        for task_id in self.claimable_tasks():
            with self.rpc_lock:
                if before_post is not None and not before_post():
                    return
                pending = {'task_id': task_id, 'code': None}
                with self.condition:
                    if self.stopped.is_set() or self.unknown:
                        raise InterruptedError('领奖已停止')
                    context = self.tasks_context
                    if context is None or context != self.mutation_context():
                        raise SendContextChanged('任务读取后账号连接已变化，领奖请求未发送')
                    if task_id in self.claimed:
                        continue
                    pending['context'] = context
                    self.pending = pending
                    generation = self.generation
                try:
                    posted = self.bridge.send('master', 'completeTask', [task_id, False], self.stopped,
                                              expected_context=context, before_post=before_post)
                    if posted is False:
                        with self.condition:
                            if self.pending is pending:
                                self.pending = None
                                self.unknown = False
                        return
                    deadline = time.monotonic() + self.timeout
                    with self.condition:
                        while True:
                            if self.stopped.is_set() or generation != self.generation:
                                raise InterruptedError('领奖结果待确认，未重发')
                            if pending['code'] is not None:
                                break
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise TimeoutError('领奖结果未确认，未重发')
                            self.condition.wait(min(.05, remaining))
                        if pending['code'] != 1:
                            raise RuntimeError('服务器拒绝领取赛季任务奖励')
                except SendContextChanged:
                    self.unknown = False
                    raise
                except Exception:
                    if pending['code'] is None:
                        self.unknown = True
                    raise
                finally:
                    self.pending = None
            try:
                self._query('getActivityDrawTasks', 'tasks', expected_context=context)
                if self.tasks_context != context or task_id not in self.claimed:
                    raise RuntimeError('领奖回执已收到，服务器已领取状态尚未确认，未重发')
            except Exception:
                self.unknown = True
                raise

    def _command(self, name, values, phase, *, expected, timeout=30):
        with self.condition:
            if self.stopped.is_set() or self.unknown:
                raise RuntimeError('周常已停止或上次请求结果不明')
            if self.phase != expected:
                return False
            if self.round_context is None or self.mutation_context() != self.round_context:
                self.phase = 'idle'
                self.room_id = self.character_id = self.round_context = None
                raise SendContextChanged('周常账号或游戏频道已变化，请求未发送')
            self.phase = phase
            self.pending = {'command': name}
            self.deadline = self.clock() + timeout
        try:
            self.bridge.send(self.channel_kind, name, values, self.stopped,
                             expected_context=self.round_context)
            return True
        except (SendContextChanged, ValueError):
            self.unknown = False
            self.phase, self.pending, self.deadline = 'idle', None, None
            self.room_id = self.character_id = self.round_context = None
            raise
        except Exception:
            self.unknown = True
            raise

    def mutation_context(self):
        with self.condition:
            bridge = self.bridge
            room = getattr(bridge, self.channel_kind + '_socket', None)
            master = getattr(bridge, 'master_socket', None)
            tokens = bridge.socket_tokens if bridge is not None else {}
            return (self.generation, self.channel_kind, getattr(bridge, 'session', None),
                    room, master, tokens.get(room), tokens.get(master))

    def _global_room(self, mode_id):
        for row in self.rooms:
            try:
                key = number(row['roomId'])
                capacity, players, status = (number(row[name]) for name in ('limitNumber', 'accessNumber', 'status'))
                if (key > 0 and row['raceType'] == mode_id and players < capacity
                        and row.get('isEncrypt') is False and status in (0, 2)
                        and (status == 0 or row.get('isJoin') is True)
                        and not any(row.get(flag) is True for flag in
                                    ('isGmCreated', 'onlyGMJoinObserver', 'observerFlag', 'isNationFightRoom'))):
                    return key
            except (KeyError, TypeError, ValueError):
                continue
        return None

    def join(self, mode_id):
        if mode_id not in {row['id'] for row in self.catalog['modes']}:
            raise ValueError('未知周常模式')
        if self.phase != 'idle':
            raise RuntimeError('当前房间尚未结束，未重复匹配')
        bridge = self.bridge
        if bridge is None or (bridge.normal_socket is None and getattr(bridge, 'global_socket', None) is None):
            raise RuntimeError('请先在游戏中进入普通或跨服游戏频道')
        self.channel_kind = 'normal' if bridge.normal_socket is not None else 'global'
        self.round_context = self.mutation_context()
        self.mode_id, self.room_id, self.character_id = mode_id, None, None
        if self.channel_kind == 'global':
            self._query('roomList', 'rooms', role='global')
            if self.mutation_context() != self.round_context:
                raise SendContextChanged('查询期间账号或跨服频道已变化，请求未发送')
            self.selected_room = self._global_room(mode_id)
            if self.selected_room is None:
                self.reason = '等待对应模式的无密码、可加入跨服房间'
                return False
        self.round_token += 1
        if self.channel_kind == 'global':
            return self._command('joinRoom', [float(self.selected_room), ''], 'joining', expected='idle')
        return self._command('fastJoinRoom', [mode_id, 0, 0, 0], 'joining', expected='idle')

    def start_game(self):
        return self._command('startGame', [], 'starting', expected='joined', timeout=60)

    def leave_room(self):
        return self._command('leaveRoom', [], 'leaving', expected='finished')

    def poll(self, now=None):
        if self.unknown:
            raise RuntimeError('上次周常请求结果不明，已停止且不会重发')
        now = self.clock() if now is None else now
        if self.deadline is not None and now >= self.deadline:
            self.unknown = True
            raise TimeoutError('周常请求未确认，已停止且不会重发')

    def result_qualifies(self, min_seconds):
        return qualified_report(self.report, mode_id=self.mode_id, room_id=self.room_id,
                                character_id=self.character_id, min_seconds=min_seconds)

    def close(self):
        self.stop()
        bridge, self.bridge = self.bridge, None
        if bridge is not None:
            return bridge.close()
