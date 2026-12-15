"""Name-independent three-round seasonal achievement plugin; no pixel input."""
import copy

from macroflow.execution.adventure_bridge import AdventureBridge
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
    """Track live participation and claim rewards; native room entry is unavailable."""

    def __init__(self, *, catalog=None, client=None, **kwargs):
        if client is None:
            options = {'clock': kwargs['clock']} if 'clock' in kwargs else {}
            client = ParticipationWeeklyClient(catalog=catalog, **options)
        super().__init__(client=client, **kwargs)

    def start(self, *, listen=True):
        super().start({}, auto_read=True, listen=listen)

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

    def tick(self):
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
            self._refresh_tasks(current, claim=True)
            if not current() or self.tasks_generation != self.client.generation:
                return
            targets, progress, _minimum = self._targets()
            remaining = [f"{row['label']} {targets[row['id']] - progress.get(row['id'], 0)} 场"
                         for row in self.client.catalog['modes']
                         if targets.get(row['id'], 0) > progress.get(row['id'], 0)]
            if remaining:
                self.status = ('自动进房不可用（客户端原生参战入口尚未验证）；尚缺：'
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
            if isinstance(exc, (OSError, TimeoutError)) and not self.client.unknown:
                self.next_refresh = self.clock() + 5
                self.status = f'周成就只读同步暂时失败（{type(exc).__name__}），稍后重试'
            else:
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
