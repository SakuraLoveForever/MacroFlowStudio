"""Resident weekly tasks; only natural reports and server progress count."""
import threading
import time

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.lobby_rewards import lobby_pid
from macroflow.execution.season_weekly import SeasonWeeklyClient
from macroflow.services.background_diagnostics import report_background_failure


class SeasonWeeklyService:
    def __init__(self, *, client=None, clock=time.monotonic, persist_state=None,
                 settings=None, autostart=False, busy_provider=None):
        self.client = client if client is not None else SeasonWeeklyClient(clock=clock)
        self.clock, self.persist_state = clock, persist_state
        self.busy_provider = busy_provider
        self.lock = threading.RLock()
        self.background_lock = threading.Lock()
        self.closed = threading.Event()
        self.listener = None
        self.running = self.busy = False
        self.generation = 0
        self.completed_run = False
        self.auto_read = bool((settings or {}).get('auto_read', True))
        self.counts = self._counts((settings or {}).get('counts', {}))
        self.completed = {row['id']: 0 for row in self.client.catalog['modes']}
        self.seen_reports = set()
        self.history = []
        self.status = '选择任务来源后点击开始；请先进入普通游戏频道'
        self.next_refresh = 0
        self.next_discovery = 0
        self.next_match = 0
        self.task_rows = []
        self.tasks_generation = None
        self.background = None
        if autostart:
            self.start_listening()

    def _counts(self, values):
        known = {row['id'] for row in self.client.catalog['modes']}
        result = {}
        for key, value in values.items():
            key = int(key)
            if key not in known or type(value) is not int or not 1 <= value <= 999:
                raise ValueError('请选择有效的周常模式及场次（1–999）')
            result[key] = value
        return result

    def start(self, counts, *, auto_read=True, listen=True):
        counts = self._counts(counts)
        if not auto_read and not counts:
            raise ValueError('请至少选择一个模式')
        with self.lock:
            if self.closed.is_set() or self.client.unknown:
                raise RuntimeError('插件已关闭或上次请求结果不明，未重复操作')
            if not self.running and self.completed_run and self.client.phase == 'idle':
                self.completed = {row['id']: 0 for row in self.client.catalog['modes']}
            self.completed_run = False
            self.counts, self.auto_read = counts, bool(auto_read)
            self.generation += 1
            self.running = True
            self.client.stopped.clear()
            self.tasks_generation = None
            self.next_refresh = 0
            self.next_match = 0
            self.status = '正在同步；当前战斗会等待自然结算'
        if self.persist_state is not None:
            self.persist_state({'auto_read': self.auto_read,
                                'counts': {str(key): value for key, value in counts.items()}})
        if listen:
            self.start_listening()

    def stop(self):
        with self.lock:
            self.running = False
            self.generation += 1
            self.client.stop()
            self.status = '已停止后台调度；当前战斗由游戏正常结束'
            background, self.background = self.background, None
        if background is not None:
            threading.Thread(target=self._close_background, args=(background,),
                             name='MacroFlowWeeklyRelease', daemon=True).start()

    def _close_background(self, background):
        with self.background_lock:
            background.close()

    def start_listening(self):
        with self.lock:
            if self.listener is None and not self.closed.is_set():
                self.listener = threading.Thread(target=self._listen, name='MacroFlowSeasonWeekly', daemon=True)
                self.listener.start()

    def _attach(self):
        bridge = self.client.bridge
        if bridge is not None and bridge.session is None:
            self.client.close()
            bridge = self.client.bridge = None
        if bridge is None:
            pid = lobby_pid()
            if pid is None:
                self.status = '等待游戏大厅登录；请先进入普通游戏频道'
                return False
            self.client.stopped.clear()
            bridge = self.client.bridge = AdventureBridge(self.client, require_unity=False)
            bridge.connect(pid)
        if bridge.master_socket is None:
            bridge.probe_master(self.client.stopped)
            self.status = '正在识别大厅连接'
            return False
        if bridge.normal_socket is None and bridge.global_socket is None:
            if self.clock() >= self.next_discovery:
                with bridge.lock:
                    bridge.normal_requested = False
                    bridge.normal_probes.clear()
                    bridge.global_requested = False
                    bridge.global_probes.clear()
                self.next_discovery = self.clock() + 15
            bridge.discover_normal(self.client.stopped)
            bridge.probe_normal(self.client.stopped)
            bridge.discover_global(self.client.stopped)
            bridge.probe_global(self.client.stopped)
            self.status = '等待识别普通或跨服游戏频道；连接后自动识别'
            return False
        if self.background is None:
            from macroflow.execution.adventure_battle_exit import AdventureBattleExit
            self.background = AdventureBattleExit()
        return True

    def _record(self, kind, detail):
        self.history.append({'at': time.time(), 'kind': kind, 'detail': detail})
        del self.history[:-100]

    def _targets(self):
        targets = dict(self.counts) if not self.auto_read else {}
        progress = dict(self.completed) if not self.auto_read else {}
        minimum = {row['id']: 180 for row in self.client.catalog['modes']}
        for task in self.task_rows:
            mode = task.get('mode_id')
            if task['type'] != 104:
                continue
            minimum[mode] = max(minimum[mode], task['min_seconds'])
            if self.auto_read:
                target = task['targetValue']
                done = min(target, self.client.task_value(task))
                selected_target = targets.get(mode, 0)
                selected_remaining = selected_target - progress.get(mode, 0)
                # Keep the target and progress from the same server task.
                if (target - done, target) > (selected_remaining, selected_target):
                    targets[mode], progress[mode] = target, done
        return targets, progress, minimum

    def _adventure_busy(self):
        return self.busy_provider is not None and self.busy_provider()

    def _refresh_tasks(self, current, *, claim):
        if self.clock() < self.next_refresh:
            return False
        self.client.refresh()
        if not current():
            return False
        generation = self.client.generation
        self.task_rows = [row for row in self.client.tasks() if row['period']]
        if claim:
            def can_claim():
                return not self._adventure_busy() and current()

            if can_claim():
                self.client.claim_ready(before_post=can_claim)
        if not current():
            return False
        self.tasks_generation = generation
        self.next_refresh = self.clock() + 15
        return True

    def _complete(self):
        self.stop()
        self.completed_run = True
        self.status = '本周可识别挂机任务已完成并领取' if self.auto_read and self.task_rows else (
            '当前没有有效的本周挂机任务' if self.auto_read else '手动目标场次已完成')

    def tick(self):
        with self.lock:
            if not self.running or self.busy or self.closed.is_set():
                return
            self.busy = True
            generation = self.generation
        def current():
            return self.running and generation == self.generation and not self.closed.is_set()
        try:
            attached = self._attach()
            if not current():
                return
            self.client.poll()
            phase = self.client.phase
            if not attached:
                bridge = self.client.bridge
                if bridge is not None and bridge.master_socket is not None and phase == 'idle':
                    refreshed = self._refresh_tasks(current, claim=self.auto_read)
                    if (refreshed and self.auto_read and self.task_rows and not self._adventure_busy() and current()
                            and self.tasks_generation == self.client.generation
                            and self.client.tasks_context == self.client.mutation_context()
                            and all(task['id'] in self.client.claimed for task in self.task_rows)):
                        self._complete()
                return
            if phase == 'idle' and self.background is not None:
                if self.background.find_battle(self.client.bridge.pid) is not None:
                    self.status = '检测到已有战斗，等待其自然结束后再匹配'
                    return
            if phase in ('idle', 'joined') and self._adventure_busy():
                self.status = '等待冒险流程结束；未同时控制游戏房间'
                return
            if phase == 'battle':
                background = self.background
                if background is not None:
                    with self.background_lock:
                        if current():
                            background.protect(self.client.bridge.pid, self.client.stopped)
                self.status = '战斗进行中，等待自然结算；达到时长不会主动退出'
                return
            if phase in ('joining', 'starting', 'leaving'):
                self.status = '等待服务器确认匹配、开战或离房；未重复发送'
                return
            if phase == 'failed':
                raise RuntimeError(self.client.reason)
            if phase == 'joined':
                if current():
                    self.client.start_game()
                return
            report = self.client.report
            token = self.client.report_token
            if token is None and report is not None:
                token = (self.client.round_token, self.client.room_id)
            if report is not None and token not in self.seen_reports:
                self.seen_reports.add(token)
                minimum = self._targets()[2].get(self.client.mode_id, 180)
                qualified = self.client.result_qualifies(minimum)
                if qualified and not self.auto_read:
                    self.completed[self.client.mode_id] += 1
                self._record('自然结算', '有效结算，正在核对服务器进度' if qualified else '时长或身份未满足，未计入场次')
                self.next_refresh = 0
            if self.clock() >= self.next_refresh:
                self._refresh_tasks(current, claim=True)
            if not current():
                return
            if self._adventure_busy():
                self.status = '等待冒险流程结束；未同时控制游戏房间'
                return
            if phase == 'finished':
                if self.auto_read:
                    # Settlement can reach the achievement service after the room is released.
                    self.tasks_generation = None
                    self.next_refresh = 0
                self.client.leave_room()
                return
            if self.auto_read and self.tasks_generation != self.client.generation:
                return
            targets, progress, _minimum = self._targets()
            remaining = [mode['id'] for mode in self.client.catalog['modes']
                         if progress.get(mode['id'], 0) < targets.get(mode['id'], 0)]
            if remaining:
                if self.clock() < self.next_match:
                    return
                if self.client.join(remaining[0]):
                    self.status = '正在匹配下一场；将等待自然结束并核对进度'
                else:
                    self.next_match = self.clock() + 5
                    self.status = self.client.reason
                return
            passive = [row for row in self.task_rows if row['type'] in (803, 804)
                       and self.client.task_value(row) < row['targetValue']]
            if self.auto_read and passive:
                battle_time = any(row['type'] == 804 for row in passive)
                modes = [mode['id'] for mode in self.client.catalog['modes'] if mode['id'] in targets]
                if battle_time and modes:
                    if self.clock() < self.next_match:
                        return
                    if self.client.join(modes[0]):
                        self.status = '参与场次已完成，继续自然战斗以累计本周战斗时长'
                    else:
                        self.next_match = self.clock() + 5
                        self.status = self.client.reason
                else:
                    self.status = '参与场次已完成，保持在线等待本周在线时长任务；达标后领取'
                return
            if self.auto_read and any(task['id'] not in self.client.claimed for task in self.task_rows):
                self.status = '周常任务已达标，等待服务器确认领奖'
                return
            self._complete()
        except InterruptedError:
            pass
        except Exception as exc:
            if generation != self.generation:
                return
            if isinstance(exc, (OSError, TimeoutError)) and not self.client.unknown and self.client.phase == 'idle':
                self.next_refresh = self.clock() + 5
                self.status = f'赛季任务只读同步暂时失败，将自动重试：{exc}'
                return
            self.stop()
            self.status = str(exc)
            self._record('已停止', self.status)
            report_background_failure('season_weekly', exc)
        finally:
            self.busy = False

    def snapshot(self):
        with self.lock:
            targets, progress, minimum = self._targets()
            modes = []
            for mode in self.client.catalog['modes']:
                key = mode['id']
                target, done = targets.get(key, 0), progress.get(key, 0)
                status = '已完成' if target and done >= target else ('待执行' if target else '本周无任务' if self.auto_read else '未选择')
                if self.auto_read and (self.tasks_generation != self.client.generation or self.client.server_ms is None):
                    status = '待同步'
                if self.running and self.client.mode_id == key and self.client.phase == 'battle':
                    status = f'等待自然结算（至少 {minimum[key]} 秒）'
                modes.append({**mode, 'target': target, 'completed': done,
                              'min_seconds': minimum[key], 'status': status})
            return {'running': self.running, 'status': self.status, 'auto_read': self.auto_read,
                    'modes': modes, 'history': list(self.history)}

    def _listen(self):
        while not self.closed.wait(.5):
            self.tick()

    def close(self):
        self.closed.set()
        self.stop()
        threading.Thread(target=self.client.close, name='MacroFlowWeeklyClose', daemon=True).start()
