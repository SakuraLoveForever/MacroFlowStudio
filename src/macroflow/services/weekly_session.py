"""Single-worker GUI adapter for weekly progress, with no-click default."""
import copy
import threading
import time
from datetime import datetime, timedelta

from macroflow.execution.season_weekly import active_tasks, load_catalog
from macroflow.services.participation_weekly import ParticipationWeeklyPlugin


def _rows(catalog, tasks, client=None):
    labels = {row['id']: row['label'] for row in catalog['modes']}
    result = []
    for row in tasks:
        if row['type'] != 104 or row['targetValue'] != 3:
            continue
        related = [t for t in tasks if t.get('mode_id') == row['mode_id']
                   and t.get('period') == row.get('period')]
        done, reward = None, '待同步'
        if client is not None:
            done = min(row['targetValue'], client.task_value(row))
            if all(t['id'] in client.claimed for t in related):
                reward = '已领取'
            elif any(t['id'] not in client.claimed
                     and client.task_value(t) >= t['targetValue'] for t in related):
                reward = '可领取'
            elif any(t['id'] in client.claimed for t in related):
                reward = '部分已领取'
            else:
                reward = '未达成'
        result.append(dict(id=row['mode_id'], label=labels[row['mode_id']],
                           target=row['targetValue'], done=done,
                           min_seconds=int(row['min_seconds']), reward=reward))
    periods = sorted({row['period'] for row in tasks
                      if row.get('period') and row['type'] == 104 and row['targetValue'] == 3})
    display = []
    for period in periods:
        start, end = period.split('|')
        end = datetime.fromisoformat(end) - timedelta(microseconds=1)
        display.append(f'{datetime.fromisoformat(start):%Y-%m-%d} – {end:%Y-%m-%d}')
    return result, ' / '.join(display)


class WeeklySession:
    """Own attachment and cleanup on one worker; UI reads only cached data."""

    def __init__(self, *, busy_provider=None):
        self.busy_provider = busy_provider
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._plugin = None
        self._worker = None
        self._closed = self._blocked = self._cleanup_failed = False
        status = '尚未同步服务器进度'
        try:
            catalog = load_catalog()
            modes, period = _rows(catalog, active_tasks(catalog, time.time() * 1000))
        except Exception as exc:
            modes, period = [], ''
            status = f'活动目录不可用（{type(exc).__name__}），请检查游戏任务数据'
        self._state = dict(running=False, busy=False, status=status,
                           period=period, modes=modes)

    @property
    def running(self):
        with self._lock:
            return self._state['running']

    @property
    def busy(self):
        with self._lock:
            return self._state['busy']

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._state)

    def sync(self):
        self._launch(None, read_only=True)

    def start(self, routes=None):
        self._launch(routes, read_only=False)

    def _launch(self, routes, *, read_only):
        with self._lock:
            if self._closed:
                raise RuntimeError('周成就会话已关闭')
            if self._state['busy']:
                raise RuntimeError('周成就正在运行或收尾，请稍后再试')
            if self._cleanup_failed:
                raise RuntimeError('大厅资源释放未确认，请重启软件后核对游戏状态')
            if self._blocked and not read_only:
                raise RuntimeError('上次操作结果未确认；可只读同步核对，确认游戏后重新打开软件再启动')
            if self.busy_provider is not None and self.busy_provider():
                raise RuntimeError('已有工作流或插件占用游戏大厅')
            self._cancel = threading.Event()
            self._state.update(running=not read_only, busy=True,
                               status='正在只读同步' if read_only else '正在启动周成就')
            self._worker = threading.Thread(target=self._run, args=(routes, read_only),
                                            name='MacroFlowWeeklySession', daemon=True)
            self._worker.start()

    def stop(self):
        with self._lock:
            self._cancel.set()
            plugin = self._plugin
            self._state.update(running=False, status=('已停止调度，等待后台释放' if self._state['busy'] else '已停止'))
        # Event.set has no bridge or native calls and cannot clear cancellation.
        if plugin is not None:
            plugin.client.stopped.set()

    def close(self):
        with self._lock:
            self._closed = True
        self.stop()

    def _current(self):
        return not self._cancel.is_set() and not self._closed

    def _publish(self, plugin):
        client = plugin.client
        synced = (client.server_ms is not None
                  and (plugin.tasks_generation == client.generation or plugin.completed_run))
        if synced:
            with client.condition:
                modes, period = _rows(client.catalog, plugin.task_rows, client)
            with self._lock:
                self._state.update(modes=modes, period=period)
        with self._lock:
            if self._current():
                self._state.update(status=plugin.status.replace('未指定 --routes，当前仅同步与领奖', '仅同步和领奖'),
                                   running=plugin.running and self._state['running'])

    def _run(self, routes, read_only):
        plugin = None
        message = None
        try:
            if not self._current():
                return
            plugin = ParticipationWeeklyPlugin(routes=routes, busy_provider=self.busy_provider)
            with self._lock:
                self._plugin = plugin
                if not self._current():
                    return
                plugin.start(listen=False)
            if read_only:
                deadline = time.monotonic() + 30
                while self._current():
                    if self.busy_provider is not None and self.busy_provider():
                        raise RuntimeError('大厅已被其他任务占用，停止同步')
                    if plugin._attach_account(self._current):
                        if not self._current():
                            return
                        plugin._refresh_tasks(self._current, claim=False)
                        if self._current():
                            plugin.status = '服务器进度已同步（未领奖、未点击）'
                            self._publish(plugin)
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError('同步大厅账号连接超时')
                    self._cancel.wait(.25)
            else:
                while self._current() and plugin.running:
                    if self.busy_provider is not None and self.busy_provider():
                        raise RuntimeError('大厅已被其他任务占用，停止周成就')
                    plugin.tick()
                    self._publish(plugin)
                    if plugin.running:
                        self._cancel.wait(.5)
        except InterruptedError:
            message = '周成就已取消'
        except Exception as exc:
            message = f'周成就失败（{type(exc).__name__}）'
        finally:
            blocked = cleanup_failed = False
            if plugin is not None:
                blocked = (plugin.client.unknown or plugin.route_round is not None
                           or plugin.route_blocked)
                try:
                    # No service.close(): its detached thread would permit a new
                    # worker before native retirement. Retire here, never in UI.
                    plugin.stop()
                    plugin.client.close()
                except Exception as exc:
                    blocked = cleanup_failed = True
                    message = f'大厅释放未确认（{type(exc).__name__}）'
            with self._lock:
                self._blocked = self._blocked or blocked
                self._cleanup_failed = self._cleanup_failed or cleanup_failed
                self._plugin = None
                self._state.update(busy=False, running=False)
                if message:
                    self._state['status'] = message
                elif self._cancel.is_set():
                    self._state['status'] = '已停止；后台资源已释放'
