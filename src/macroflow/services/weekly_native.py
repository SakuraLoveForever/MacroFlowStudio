"""Native weekly participation through the authenticated client's normal channel."""
import time
import threading

import psutil

from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.adventure_battle_exit import (
    AdventureBattleExit, battle_launch_matches_room, initialized_battle_launch,
)
from macroflow.execution.adventure_protocol import arguments
from macroflow.execution.ssjj_room_create import RoomCreationBridge, _packet

SETTLEMENT_WAIT_SECONDS = 30
RETURN_WAIT_SECONDS = 30


def retire_weekly_resources(client, rounds=None, *, on_pending=None):
    """Retire on the owning worker; never abandon its mutex while hooks remain.

    Repeating close only waits for retirement. It does not retry a game action.
    Keep the exact lobby bridge because client.close clears its public reference.
    """
    bridge = getattr(client, 'bridge', None)
    first = True
    client_done = False
    while True:
        try:
            if not client_done:
                if first:
                    first = False
                    result = client.close()
                elif bridge is not None:
                    result = bridge.close()
                else:
                    result = client.close()
                client_done = result is not False
            if client_done and (rounds is None or rounds.close() is not False):
                return
            error = None
        except Exception as exc:
            if rounds is None:
                raise  # Preserve the sync-only adapter's existing failure fence.
            error = exc
        if on_pending is not None:
            on_pending(error)
        # Cancellation must not wake this into a tight loop or end its owning
        # thread. That would abandon the named mutex before native retirement.
        time.sleep(.1)


class NativeWeeklyBridge(RoomCreationBridge):
    """Keep the public codec closed; expose only the verified native weekly path."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.weekly_engine = None

    def observe(self, socket, direction, obj, port):
        super().observe(socket, direction, obj, port)
        if direction == 'in' and socket == self.master_socket and obj.get('functionName') == 'onGetHallConfig':
            values = arguments(obj)
            if len(values) == 1 and isinstance(values[0], dict):
                flags = tuple(values[0].get(k) for k in ('microUseUnityClient', 'normalChannelUseUnity'))
                self.weekly_engine = self._normal_account(), all(v is True or type(v) in (int, float) and v == 1
                                                               or v in ('1', 'true') for v in flags)

    def send(self, role, name, params, stopped, *, expected_context=None, before_post=None, **kwargs):
        if name not in ('getHallConfig', 'fastJoinRoom', 'startGame', 'leaveRoom'):
            return super().send(role, name, params, stopped, expected_context=expected_context,
                                before_post=before_post, **kwargs)
        if expected_context is None or expected_context != self.receiver.mutation_context():
            raise SendContextChanged('周成就账号或频道变化，请求未发送')
        if name == 'getHallConfig':
            if role != 'master' or params:
                raise ValueError('只允许当前账号的大厅配置查询')
            socket = self.master_socket
        else:
            if role != 'normal' or self.normal_socket is None or self.rpg_socket is not None or self.global_socket is not None:
                raise SendContextChanged('未确认独占普通频道，未发送周成就请求')
            if self.weekly_engine != (self._normal_account(), True):
                raise ValueError('当前大厅未确认普通频道 Unity 配置，未发送进房请求')
            if name == 'fastJoinRoom':
                if (len(params) != 4 or params[0] not in {r['id'] for r in self.receiver.catalog['modes']}
                        or params[1:] != [0, 0, 0]):
                    raise ValueError('周成就匹配参数无效')
            elif params:
                raise ValueError('周成就房间请求无参数')
            socket = self.normal_socket
        target = self._send_target(socket)

        def current():
            if expected_context != self.receiver.mutation_context() or self._send_target(socket) != target:
                raise SendContextChanged('周成就请求排队期间账号或频道变化，未发送')
            return not stopped.is_set() and (before_post is None or before_post())

        return self._send_packet(target, _packet(name, params if params else None), stopped,
                                 operation=name, before_post=current)


class WeeklyBattleExit(AdventureBattleExit):
    """Keep a proven launch identity when the game's short-lived launcher exits."""

    def __init__(self, rounds):
        super().__init__()
        self.rounds = rounds

    def find_battle(self, lobby_pid):
        r = self.rounds.round
        if r is not None and r['process'] is not None:
            c = self.rounds.owner.client
            if lobby_pid != c.bridge.pid or r['context'] != c.mutation_context():
                raise RuntimeError('本轮大厅或账号绑定已变化')
            process = r['process']
            if not process.is_running():
                return None
            # An ordinary GameEnd may close its TCP connection. Cached GameInit
            # stays proven; only a different launch/room invalidates ownership.
            if r['initialized'] and not battle_launch_matches_room(process, str(c.room_id)):
                raise RuntimeError('本轮战斗初始化身份已变化')
            return process.pid
        return AdventureBattleExit.find_battle(lobby_pid)


class NativeWeeklyRounds:
    """One in-flight round; only a bound natural report and fresh task state close it."""

    def __init__(self, owner):
        self.owner = owner
        self.round = None
        self.mode = None
        self.step = '待执行'
        self.exit = WeeklyBattleExit(self)
        self._mutex = None
        self._owner_thread = None

    def close(self):
        if self._owner_thread is not None and self._owner_thread != threading.get_ident():
            return False
        if self.exit.close() is False:
            return False
        if self._mutex is not None:
            import win32event
            win32event.ReleaseMutex(self._mutex)
            self._mutex.Close()
            self._mutex = None
            self._owner_thread = None
        return True

    def prepare(self, mode, current):
        c = self.owner.client
        b, stopped = c.bridge, c.stopped
        if AdventureBattleExit.find_battle(b.pid) is not None:
            self.step = '等待现有战斗结束'
            return False
        if getattr(b, '_normal_joined', None) is not None:
            raise RuntimeError('大厅已有普通房间，未抢占用户房间')
        if b.rpg_socket is not None or b.global_socket is not None:
            raise RuntimeError('大厅已有其他房间频道，停止周成就，未抢占或点击')
        if self._mutex is None:
            import win32event
            mutex = win32event.CreateMutex(None, False, r'Local\MacroFlowStudio-SSJJ-NormalRoom')
            outcome = win32event.WaitForSingleObject(mutex, 0)
            if outcome not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
                mutex.Close()
                self.step = '等待其他普通房间任务释放'
                return False
            self._mutex = mutex
            self._owner_thread = threading.get_ident()
        context = b.normal_catalog_context()
        b.query_normal_catalog(stopped, context)
        deadline = time.monotonic() + 15
        while b.normal_catalog(context) is None:
            if not current():
                raise InterruptedError('已停止')
            if time.monotonic() >= deadline:
                raise TimeoutError('读取普通频道目录超时')
            stopped.wait(.1)
        if b.normal_socket is None:
            b.probe_normal(stopped)
            stopped.wait(.2)
        rows = b.search_normal_rooms(mode, stopped, expected_context=c.mutation_context())
        catalog = b.normal_catalog(context)
        channels = sorted({int(row['roomId']) // 2**38 for row in rows
                           if row.get('raceType') == mode and type(row.get('roomId')) in (int, float)
                           and int(row['roomId']) // 2**38 in catalog})
        if not channels:
            self.step = '等待可匹配普通频道'
            return False
        if b.normal_channel_id not in channels:
            if not current() or AdventureBattleExit.find_battle(b.pid) is not None:
                return False
            b.admit_normal(channels[0], stopped, expected_context=c.mutation_context(),
                           allow_switch=b.normal_socket is not None)
        b.weekly_engine = None
        b.send('master', 'getHallConfig', [], stopped, expected_context=c.mutation_context())
        deadline = time.monotonic() + 10
        while b.weekly_engine is None:
            if not current():
                raise InterruptedError('已停止')
            if time.monotonic() >= deadline:
                raise TimeoutError('普通频道 Unity 配置未确认')
            stopped.wait(.1)
        if b.weekly_engine != (b._normal_account(), True):
            raise RuntimeError('当前普通频道未启用 Unity，未改设置、未点击或进房')
        return current()

    def advance(self, current):
        o, c = self.owner, self.owner.client
        r = self.round
        if r is None:
            o._refresh_tasks(current, claim=True)
            if not current() or o.tasks_generation != c.generation or c.tasks_context != c.mutation_context():
                return
            tasks = [t for t in c.tasks() if t['targetValue'] == 3 and c.task_value(t) < 3]
            if not tasks:
                self.step = '领取奖励'
                if all(t['id'] in c.claimed for t in c.tasks()):
                    o._complete()
                    self.step = '已完成'
                return
            task = tasks[0]
            self.mode = task['mode_id']
            if not self.prepare(self.mode, current):
                return
            # Channel admission invalidates the old read context. Read again before writing.
            c.refresh()
            with c.condition:
                if c.tasks_context != c.mutation_context():
                    raise SendContextChanged('切换频道后的任务上下文尚未确认')
                o.task_rows = c.tasks()
                o.tasks_generation = c.generation
            if not current() or c.task_value(task) >= 3:
                return
            self.round = dict(task=task['id'], period=task['period'], before=c.task_value(task),
                              context=c.mutation_context(), process=None, initialized=False,
                              exit_requested=False, leaving=False, started=time.monotonic())
            self.step = '正在匹配'
            c.report = None
            c.report_token = None
            c.join(self.mode)
            return
        if c.mutation_context() != r['context']:
            raise RuntimeError('参战期间账号或频道变化，停止且未重发')
        if not any(t['id'] == r['task'] and t['period'] == r['period'] for t in c.tasks()):
            raise RuntimeError('任务周期变化，停止原参战计划')
        c.poll()
        if c.phase == 'failed':
            raise RuntimeError(c.reason)
        if c.phase == 'joined':
            self.step = '准备参战'
            c.start_game()
        elif c.phase in ('joining', 'starting'):
            self.step = '正在匹配' if c.phase == 'joining' else '等待Unity加载'
        elif c.phase == 'battle':
            self.step = '等待Unity加载'
            pid = self.exit.find_battle(c.bridge.pid)
            if pid is not None:
                process = psutil.Process(pid)
                if r['process'] is not None and process != r['process']:
                    raise RuntimeError('参战进程已替换，停止周成就')
                r['process'] = process
                if initialized_battle_launch(process, str(c.room_id)):
                    r['initialized'] = True
                    self.step = '挂机等自然结算'
            elif r['initialized']:
                # A process ending is not a settlement receipt. Allow a bounded
                # interval for the lobby's real report, then stop without rejoining.
                self.step = '等待结算报告'
                ended = r.setdefault('ended_at', time.monotonic())
                if time.monotonic() - ended >= SETTLEMENT_WAIT_SECONDS:
                    c.unknown = True
                    raise TimeoutError('本轮战斗进程已结束，但自然结算报告未确认，未重新进房')
            if not r['initialized'] and time.monotonic() - r['started'] > 90:
                raise TimeoutError('普通房开局回执已收到，但 Unity 参战初始化未确认')
        elif c.phase in ('finished', 'leaving', 'idle'):
            if c.report is None or not r['initialized'] or not c.result_qualifies(0):
                raise RuntimeError('未确认本角色的原生参战与自然结算，未重复进房')
            self.step = '等待返厅'
            # request() queues work on Unity's playback thread. Inspect later
            # errors as well as the exact process terminal state on every tick.
            self.exit.poll()
            deadline = r.setdefault('return_deadline', time.monotonic() + RETURN_WAIT_SECONDS)
            if time.monotonic() >= deadline:
                c.unknown = True
                raise TimeoutError('本轮原生返厅或离房结果未确认，未重发退出或进房')
            if c.phase == 'finished' and not r['leaving']:
                r['leaving'] = True
                c.leave_room()
            battle = self.exit.find_battle(c.bridge.pid)
            if battle is not None:
                if r['process'] is None or battle != r['process'].pid:
                    raise RuntimeError('返厅时出现其他战斗，未操作')
                if not r['exit_requested']:
                    r['exit_requested'] = True
                    self.exit.request(c.bridge.pid, c.stopped, expected_process=r['process'])
                return
            if c.phase != 'idle':
                return
            if not r.get('observer_retired'):
                self.step = '释放本轮观察器'
                if self.exit.close() is False:
                    return
                self.exit = WeeklyBattleExit(self)
                r['observer_retired'] = True
            self.step = '核对场次'
            c.refresh()
            if not current():
                return
            o.task_rows = c.tasks()
            o.tasks_generation = c.generation
            o.next_refresh = 0
            # A confirmed short round may legitimately add zero. Do not restart the workflow.
            self.round = None

    def tick(self):
        o = self.owner
        with o.lock:
            if not o.running or o.busy or o.closed.is_set():
                return
            o.busy = True
            generation = o.generation

        def current():
            return o.running and generation == o.generation and not o.closed.is_set() and not o.client.stopped.is_set()

        previous_step = self.step
        try:
            if o._adventure_busy():
                self.step = '等待其他任务释放大厅'
                return
            if o._attach_account(current) and current():
                self.advance(current)
                o.status = self.step
        except InterruptedError:
            pass
        except Exception as exc:
            if not current():
                return
            if self.round is None and isinstance(exc, (OSError, TimeoutError)) and not o.client.unknown:
                self.step = f'只读同步待重试（{type(exc).__name__}）'
            else:
                self.step = f'失败（{type(exc).__name__}）：{exc}'
                o.stop()
                o.route_blocked = self.round is not None or o.client.unknown
            o.status = self.step
            o._record('已停止' if not o.running else '待重试', self.step)
        finally:
            if self.step != previous_step:
                o._record('原生周成就', f'模式 {self.mode} · {self.step}')
            o.busy = False
