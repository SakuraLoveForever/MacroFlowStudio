"""Name-independent three-round seasonal achievement plugin; no pixel input."""
import copy
import psutil
from pathlib import Path

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_battle_exit import AdventureBattleExit
from macroflow.execution.lobby_rewards import lobby_pid
from macroflow.execution.season_weekly import SeasonWeeklyClient, active_tasks
from macroflow.services.season_weekly import SeasonWeeklyService


class ParticipationWeeklyClient(SeasonWeeklyClient):
    def __init__(self, *, catalog=None, **kwargs):
        super().__init__(**kwargs)
        if catalog is not None:
            self.catalog = copy.deepcopy(catalog)

    def tasks(self):
        rows = active_tasks(self.catalog, self.server_now())
        modes = {row['id'] for row in self.catalog['modes']}
        selected = {(row['mode_id'], row['period']) for row in rows
                    if row['type'] == 104 and row['targetValue'] == 3
                    and row.get('mode_id') in modes and row.get('period')}
        if not selected:
            raise RuntimeError('当前活动目录没有有效的当周三场参与任务；请更新目录，未匹配或领奖')
        # The one-round milestone shares the same actual participation progress.
        return [row for row in rows if row['type'] == 104
                and row['targetValue'] in (1, 3)
                and (row.get('mode_id'), row.get('period')) in selected]


class ParticipationWeeklyPlugin(SeasonWeeklyService):
    """Track server progress, run calibrated native routes, and claim ready rewards."""

    def __init__(self, *, catalog=None, client=None, routes=None, native=False, **kwargs):
        if client is None:
            options = {'clock': kwargs['clock']} if 'clock' in kwargs else {}
            client = ParticipationWeeklyClient(catalog=catalog, **options)
        super().__init__(client=client, **kwargs)
        if isinstance(routes, (str, Path)):
            from macroflow.execution.weekly_routes import WeeklyRoutes
            routes = WeeklyRoutes(routes)
        if native and routes is not None:
            raise ValueError("原生进房不能同时加载坐标路线")
        self.native = bool(native)
        self.routes = routes
        self.route_round = None
        self.route_blocked = False
        self.external_battle_sequence = None
        from .weekly_native import NativeWeeklyRounds
        self.native_rounds = NativeWeeklyRounds(self) if self.native else None

    def start(self, *, listen=True):
        if self.native and listen:
            raise ValueError('原生进房请使用 WeeklySession.start(native=True) 或 --native 单工作线程入口')
        if self.route_blocked or self.route_round is not None:
            raise RuntimeError('上次进房或结算结果未确认；请核对游戏后重新创建插件，未重发路线')
        super().start({}, auto_read=True, listen=listen)

    def close(self):
        if not self.native:
            return super().close()
        import threading
        from .weekly_native import retire_weekly_resources
        self.closed.set()
        self.stop()
        owner = self.native_rounds._owner_thread
        if owner is not None and owner != threading.get_ident():
            return False
        retire_weekly_resources(self.client, self.native_rounds)
        return True

    def _attach_account(self, current):
        if not current():
            return False
        client, bridge = self.client, self.client.bridge
        if bridge is not None and bridge.session is None:
            bridge.close()
            if not current():
                return False
            client.invalidate('大厅连接已变化，重新读取任务')
            if client.unknown:
                raise RuntimeError('上次领奖结果尚未确认，未重连或重发')
            bridge = client.bridge = None
            self.tasks_generation = None
            self.next_refresh = 0
        if bridge is None:
            pid = lobby_pid()
            if not current():
                return False
            if pid is None:
                self.status = '等待游戏大厅登录；未启动游戏或切换频道'
                return False
            if self.native:
                from .weekly_native import NativeWeeklyBridge
                bridge = client.bridge = NativeWeeklyBridge(client, require_unity=True)
            else:
                bridge = client.bridge = AdventureBridge(client, require_unity=False)
            if not current():
                return False
            bridge.connect(pid, stopped=client.stopped)
        if not current():
            return False
        if bridge.master_socket is None:
            if not current():
                return False
            bridge.probe_master(client.stopped)
            self.status = '正在识别大厅账号连接；未切换频道'
            return False
        return True

    def _route_context(self):
        client, bridge = self.client, self.client.bridge
        return (client.generation, bridge.session, bridge.master_socket,
                bridge.socket_tokens.get(bridge.master_socket), bridge.adventure_user_id)

    def _route_tick(self, current):
        client, now = self.client, self.clock()
        round_ = self.route_round
        if client.unknown or client.phase == 'failed':
            raise RuntimeError('服务器操作状态未确认或拒绝参战，停止自动进房')
        if round_ is not None and self._route_context() != round_['context']:
            raise RuntimeError('账号或大厅连接已变化，停止自动进房；未重复投递')
        if self._adventure_busy():
            self.status = '等待冒险流程结束；未同时控制房间'
            return
        battle = AdventureBattleExit.find_battle(client.bridge.pid)
        if not current():
            return
        battle_identity = None
        if battle is not None and round_ is not None:
            try:
                battle_identity = (battle, psutil.Process(battle).create_time())
            except psutil.NoSuchProcess:
                # The finder returns a PID, not a Process. A vanished PID
                # between enumeration and identity lookup is not evidence of
                # a finished round; sample again without releasing the fence.
                self.status = '战斗进程在核对期间退出，等待下一轮确认；未重复进房'
                return
        if round_ is not None:
            task = next((row for row in self.task_rows if row['id'] == round_['task']), None)
            if task is None:
                raise RuntimeError('当前任务周期已变化，停止原进房计划')
            phase = round_['phase']
            if phase == 'starting':
                if battle is not None:
                    round_['battle'] = battle_identity
                    round_['phase'] = 'battle'
                    self.status = '已确认新战斗进程，等待自然结算和服务器任务进度'
                elif now >= round_['until']:
                    raise RuntimeError('进房路线已投递，但未确认战斗启动；停止且不重复点击')
                else:
                    self.status = '进房路线已投递，等待新战斗进程；未重复点击'
                return
            if phase == 'battle':
                if battle is not None:
                    if battle_identity != round_['battle']:
                        raise RuntimeError('战斗进程已替换，停止自动进房')
                    self.status = '战斗进行中，等待自然结束；不主动退出'
                    return
                round_['phase'] = 'progress'
                round_['sequence'] = client.sequences['tasks']
                round_['until'] = now + 120
                self.next_refresh = 0
                self.status = '战斗进程已退出，等待服务器确认参与场次；未重复进房'
                return
            if battle is not None:
                raise RuntimeError('等待结算时出现另一战斗，停止自动进房')
            if (client.sequences['tasks'] > round_['sequence']
                    and client.task_value(task) > round_['progress']):
                self.route_round = None
                self.status = '服务器已确认本场进度，下一轮继续未完成模式'
            elif now >= round_['until']:
                raise RuntimeError('战斗已退出但参与进度未增加，停止且不重复进房')
            return
        if battle is not None:
            self.external_battle_sequence = -1
            self.status = '检测到已有战斗，等待自然结束；未发送进房路线'
            return
        if self.external_battle_sequence is not None:
            if self.external_battle_sequence == -1:
                self.external_battle_sequence = client.sequences['tasks']
                self.next_refresh = 0
                self.status = '已有战斗已结束，等待最新参与进度；未发送路线'
                return
            if client.sequences['tasks'] <= self.external_battle_sequence:
                return
            self.external_battle_sequence = None
        remaining = [row for row in self.task_rows
                     if row['targetValue'] == 3 and client.task_value(row) < 3]
        if not remaining:
            return
        task = remaining[0]
        mode = task['mode_id']
        if mode not in self.routes.modes:
            raise RuntimeError(f'尚未标定模式 {mode} 的进房路线')
        context = self._route_context()
        if client.tasks_context != client.mutation_context() or self.tasks_generation != client.generation:
            self.status = '等待当前账号任务同步；未发送路线'
            return
        if not current():
            return
        self.route_round = dict(task=task['id'], progress=client.task_value(task),
                                context=context, phase='starting', until=now + 120)
        # A failed or cancelled native route may already have sent one or more
        # clicks. Retain the round fence; never retry it as a read-only failure.
        plugin = self
        class RouteStop:
            def is_set(self):
                return not current() or plugin._route_context() != context
            def wait(self, seconds):
                deadline = plugin.clock() + seconds
                while not self.is_set():
                    remaining = deadline - plugin.clock()
                    if remaining <= 0:
                        return False
                    client.stopped.wait(min(.1, remaining))
                return True
        try:
            self.routes.play(client.bridge.pid, mode, RouteStop())
        except InterruptedError as exc:
            self.route_blocked = True
            if current():
                raise RuntimeError('原生路线已取消或上下文变化，停止且不重投') from exc
            raise
        except Exception:
            self.route_blocked = True
            raise
        self.route_round['until'] = self.clock() + 120
        if not current():
            self.route_blocked = True
            return
        if self._route_context() != context:
            raise RuntimeError('路线执行期间账号连接变化，停止并保留未确认状态')
        self.status = '进房路线已投递，等待战斗启动；点击不代表任务完成'

    def tick(self):
        if self.native_rounds is not None:
            self.native_rounds.tick()
            return
        with self.lock:
            if not self.running or self.busy or self.closed.is_set():
                return
            self.busy = True
            generation = self.generation

        def current():
            return (self.running and generation == self.generation
                    and not self.closed.is_set() and not self.client.stopped.is_set())

        try:
            if not self._attach_account(current) or not current():
                return
            if self.route_round is not None and self._route_context() != self.route_round['context']:
                raise RuntimeError('账号或大厅连接已变化，停止自动进房；未重复投递')
            self._refresh_tasks(current, claim=True)
            if not current() or self.tasks_generation != self.client.generation:
                return
            targets, progress, _minimum = self._targets()
            remaining = [f"{row['label']} {targets[row['id']] - progress.get(row['id'], 0)} 场"
                         for row in self.client.catalog['modes']
                         if targets.get(row['id'], 0) > progress.get(row['id'], 0)]
            if self.routes is not None:
                self._route_tick(current)
                if self.route_round is not None or not current():
                    return
                if remaining:
                    return
            if remaining:
                self.status = ('未指定 --routes，当前仅同步与领奖；尚缺：'
                               + '、'.join(remaining) + '；持续同步进度，达标后自动领取')
            elif any(row['id'] not in self.client.claimed for row in self.task_rows):
                self.status = '参与场次已达标，等待服务器确认领奖'
            else:
                self._complete()
        except InterruptedError:
            pass
        except Exception as exc:
            if not current():
                return
            if (isinstance(exc, (OSError, TimeoutError)) and not self.client.unknown
                    and self.route_round is None and not self.route_blocked):
                self.next_refresh = self.clock() + 5
                self.status = f'周成就只读同步暂时失败（{type(exc).__name__}），稍后重试'
            else:
                if self.route_round is not None:
                    self.route_blocked = True
                self.stop()
                self.status = str(exc)
                self._record('已停止', self.status)
        finally:
            self.busy = False


def start_participation_weekly(*, catalog=None, **kwargs):
    """Stable plugin entry, independent of activity/character display names."""
    plugin = ParticipationWeeklyPlugin(catalog=catalog, **kwargs)
    plugin.start()
    return plugin
