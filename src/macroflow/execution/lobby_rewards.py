"""后台领取：免费日志选择类型 1、月卡福利、已完成的任务及成熟以钛果实。

客户端证据见 docs/research/ssjj-room-list/2026-10-28-background-protocol-corrections.md。
日志剩余数是 eventList.length + eventCount；免费领取固定传 1，而非列表下标。
任务 completeTask(id, false) 不自动接取后续任务。只有对应回包确认才报告领取。
"""
from __future__ import annotations

import threading
import time
import math
from collections.abc import Mapping

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.adventure_protocol import arguments
from macroflow.execution.adventure_tasks import completed_adventure_tasks
from macroflow.execution.daily_reward import (
    SUCCESS_CODE,
    parse_artifact_claim,
    parse_artifact_eligibility,
    parse_artifact_list,
    parse_server_time,
    parse_sign_claim,
    parse_sign_status,
    settle_artifact_essence,
    settle_makeup_card,
    settle_sign_in,
)
from macroflow.execution.daily_reward_failure import DailyRewardFailure
from macroflow.execution.lobby_artifact_essence import daily_artifact_candidates
from macroflow.execution.mail_attachments import (
    parse_claim_receipt,
    parse_mail_page,
    settle_mail_attachments,
)
from macroflow.execution.receipt_replay import RewardClaimRefused
from macroflow.execution.weekly_tasks import completed_weekly_tasks

ATTACH_INTERVAL = 2.0
DEFAULT_TIMEOUT = 15.0
DAILY_REPLIES = {
    'syncServerTime': 'callBackSyncServerTime',
    'getNewSignInInfo': 'callbackNewSignInInfo',
    'newSignIn': 'callbackNewSignIn',
    'getMailList': 'callbackGetMailList',
    'readAndFetchAllMail': 'callbackReadAndFetchAllMail',
    'getCustomAvailableActivityList': 'onGetCustomAvailableActivityList',
    'checkActivityLogicConditions': 'callbackCheckActivityLogicConditions',
    'playActivityNew': 'callbackPlayActivityNew',
}
DAILY_WRITES = {'newSignIn', 'readAndFetchAllMail', 'playActivityNew'}
# (request argument, response argument) pairs for shared callback names.
DAILY_CORRELATION = {'getMailList': (0, 2), 'getCustomAvailableActivityList': (0, 0),
                     'checkActivityLogicConditions': (1, 1), 'playActivityNew': (0, 0)}
DAILY_LABELS = {
    'daily_sign_in': '每日福利签到',
    'daily_artifact_essence': '神器精华免费领',
    'mail_attachments': '邮件一键领取',
    'makeup_card': '补签卡',
}


def lobby_pid():
    from macroflow.execution.adventure_recovery import game_processes
    pids = [process.pid for process in game_processes({'airlobbypreloader.exe'})]
    if len(pids) > 1:
        raise RuntimeError('检测到多个游戏大厅，请只保留要领取奖励的一个')
    return pids[0] if pids else None


class RewardRefused(RuntimeError):
    """业务失败：服务器明确说领不了（已满 / 不可领），再领没用，循环该停。"""


class RewardQueryError(RuntimeError):
    """A read-only query failed and can be retried without repeating a claim."""


class RewardQueryTimeout(RewardQueryError, TimeoutError):
    """A read-only response was lost; no claim outcome is uncertain."""


def _ether_number(value, *, signed=False):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or abs(value) >= 2**53 or (not signed and value < 0)):
        raise ValueError('以钛数值无效')
    return value


def _ether_amount(value):
    # The live AMF response carries fruit amounts as decimal strings.
    if isinstance(value, str):
        value = float(value)
    return _ether_number(value)


def _ether_fruits(values):
    if len(values) != 1 or not isinstance(values[0], Mapping):
        raise ValueError('以钛列表响应无效')
    rows = values[0].get('fruitList')
    if not isinstance(rows, (list, tuple)):
        raise ValueError('以钛 fruitList 数据无效')
    result = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError('以钛果实数据无效')
        result.append({'timeFruitRipe': _ether_number(row.get('timeFruitRipe')),
                       'amount': _ether_amount(row.get('amount'))})
    return result


def _event(raw):
    """CfgRpgAdventureLogEvent 只取前台用得上的字段，其余原样忽略。"""
    if not isinstance(raw, dict):
        return None
    index = raw.get('eventId')
    if type(index) is not int or index < 0:
        return None
    title = raw.get("name") or raw.get("desc") or f'冒险日志 {index}'
    return {'id': index, 'name': str(title)}


class RewardWriter:
    """给后台脚本模块用的发送口：共用大厅挂接与发送锁，并维护自己的回包窗口。

    模块只发查询类请求就够了（自动进房｜步骤动作里的三次查询），所以这里
    不接收入包，只保证「发出去了」；要拿结果走 LobbyRewards 自己的领取方法。
    """

    def __init__(self, bridge, stopped, lock=None):
        self.bridge = bridge
        self.stopped = stopped
        self.lock = lock or threading.RLock()
        self.reason = '等待大厅登录数据；如已登录请在大厅重新登录一次'

    @property
    def ready(self):
        return self.bridge is not None and getattr(self.bridge, "session", None) is not None

    def send(self, params):
        if not isinstance(params, dict):
            raise ValueError('后台查询参数无效')
        name = params.get("functionName")
        values = params.get("parameters")
        if not isinstance(name, str) or not name or not isinstance(values, (list, tuple)):
            raise ValueError('后台查询参数无效')
        with self.lock:
            if self.stopped.is_set():
                raise InterruptedError('已停止')
            bridge = self.bridge
            if bridge is None or getattr(bridge, "session", None) is None:
                raise RuntimeError('尚未挂接游戏大厅，请先启动并登录游戏大厅')
            bridge.send("master", name, list(values), self.stopped)


class LobbyRewards:
    """AdventureBridge 的接收端：维护奖励状态并确认后台领取回包。"""

    def __init__(self):
        self.condition = threading.Condition()
        self.events: list[dict] = []
        self.event_count = 0
        self.ready = False
        self.reason = '等待大厅登录数据；如已登录请在大厅重新登录一次'
        self.messages: list[str] = []  # 只保留最近几条，界面关着时后台仍会写。
        self.month_card: dict | None = None
        # 月卡领取结果：'' 未领 / done 今天已领过 / failed 服务器拒绝。
        self.month_state = ''
        self.month_checked_day = ''
        # 本次领取的机器可读结论，排程据此决定停不停循环。
        self.event_claimed = False
        # 任务奖励：领完了没有（False 表示还有待领，但还没有可用协议）。
        self.task_clean = True
        self.task_note = '等待任务数据'
        self.tasks_ready = False
        self.tasks = []
        self.task_result = None
        self.task_seq = self.fetch_seq = 0
        self.task_list_seq = self.weekly_list_seq = 0
        self.task_error = ''
        self.weekly_tasks = []
        self.weekly_error = ''
        self.reward_popup_pending = False
        self.unknown = False
        self.watching = False
        self.bridge: AdventureBridge | None = None
        self._attaching_bridge: AdventureBridge | None = None
        self._retiring_bridge: AdventureBridge | None = None
        self.stopped = threading.Event()
        self.lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        # 每次列表/领取回包递进一次；发送时记下序号，才能只认本次请求的应答。
        # 序号和回包在同一个发送锁里递增，保证「先取序号再发」时自己的应答一定更大。
        self.event_seq = 0
        self.event_list_seq = 0
        self.event_seq_count = 0
        self.month_seq = 0
        self.send_lock = threading.RLock()
        self.rpc_lock = threading.RLock()
        self.ether_lock = threading.RLock()
        self.ether_ready = self.ether_clean = False
        self.ether_failed = False
        self.ether_note = '等待以钛数据'
        self.ether_fruits = []
        self.ether_seq = self.ether_claim_seq = self.ether_time_seq = 0
        self.session_generation = 0
        self.daily_pending = None
        self.daily_late = None
        self.reset_daily_reward_feedback()
        self.ether_pending = None
        self.ether_unknown_pid = None
        self.ether_server_ms = None
        self.ether_server_at = 0.0
        # write 供后台脚本模块借用同一条挂接：桥只有一份，frida RPC 也不是
        # 线程安全的，所以与领取请求共用 rpc_lock。回包线程不能等待这把锁。
        self.write = RewardWriter(None, self.stopped, self.rpc_lock)

    # ---- 接收端接口（AdventureBridge 需要 receive/invalidate/stop/status） ----
    def receive(self, message):
        with self.condition:
            if self._retiring_bridge is not None:
                return
            name = message.get('functionName')
            pending = self.daily_pending
            if (pending and pending['posted'] and name == pending['callback'] and pending['reply'] is None
                    and self._matches_daily_reply(pending, message)):
                pending['reply'] = message
                self.condition.notify_all()
            elif self.daily_late is not None:
                self._receive_late_daily_popup(message)
            if name in ('callbackUserEtherBeanInfo', 'callbackGiveTitaniumGift',
                        'callBackSyncServerTime', 'callbackTitaniumStatePush',
                        'callbackSyncEtherCalcStatus'):
                self._receive_ether(message)
                return
            try:
                values = arguments(message)
            except ValueError:
                return
            if name == 'callbackGetClientRpgUserInfo' and values and isinstance(values[0], dict):
                info = values[0]
                try:
                    if (not isinstance(info.get('rpgTaskProgressMap'), dict)
                            or not isinstance(info.get('completedTaskSet'), (list, tuple))):
                        raise ValueError('普通任务列表数据格式未知')
                    self.tasks = completed_adventure_tasks(info)
                    self.task_error = ''
                except ValueError as exc:
                    self.tasks = []
                    self.task_error = str(exc)
                self.task_list_seq += 1
                self.tasks_ready = True
                self.task_clean = False  # 还需核对本轮周活跃任务与宝箱。
                self.task_note = self.task_error or f'普通任务可领取 {len(self.tasks)} 项；待核对周活跃'
            elif name == 'callbackGetWeeklyActiveTaskNew':
                self.weekly_list_seq += 1
                try:
                    self.weekly_tasks = completed_weekly_tasks(
                        values[0] if values else None, values[1] if len(values) > 1 else None)
                    self.weekly_error = ''
                except ValueError as exc:
                    self.weekly_tasks = []
                    self.weekly_error = str(exc)
                self.task_clean = False
            elif name == 'callbackCompleteRpgTask' and len(values) >= 2:
                self.task_seq += 1
                self.task_result = {'code': values[0], 'id': values[1], 'seq': self.task_seq}
                if type(values[0]) is int and values[0] == SUCCESS_CODE:
                    self.reward_popup_pending = True
                    self.tasks = [task for task in self.tasks if task['id'] != values[1]]
                    self.weekly_tasks = [task for task in self.weekly_tasks if task['id'] != values[1]]
                    self.task_clean = False  # 成功回包不代替重新查询后的清空确认。
                    self.task_note = f'可领取 {len(self.tasks)} 项'
            elif name == 'callbackGetRpgAdventureEvent':
                if len(values) == 1 and (self._apply_events(values[0])
                        or (type(values[0]) is int and values[0] == 0)):
                    self.event_list_seq += 1
            elif name == 'callbackRecoverRpgAdventureEvent' and len(values) == 2:
                self._load_events(values[0], values[1])
            elif name == 'callbackFetchRpgAdventureReward':
                self._apply_fetch(values)
            elif name == 'callbackClaimMonthlyCardPack':
                self._apply_month(values)
            self.condition.notify_all()

    def invalidate(self, reason, **_kwargs):
        with self.condition:
            if self.ether_pending is not None and self.ether_pending['mutation']:
                self.unknown = True
                self.ether_unknown_pid = self.ether_pending['pid']
            self.session_generation += 1
            if self.daily_pending and self.daily_pending['mutation'] and self.daily_pending['posted']:
                self.unknown = True
            self.daily_late = None
            self.reset_daily_reward_feedback()
            self.ether_ready = self.ether_clean = False
            self.ether_failed = False
            self.ether_fruits = []
            self.ether_server_ms = None
            self.ether_note = '等待以钛数据'
            self.reward_popup_pending = False
            self.ready = False
            self.tasks_ready = False
            self.tasks = []
            self.weekly_tasks = []
            self.weekly_error = ''
            self.task_error = ''
            self.task_clean = False
            self.task_note = '等待任务数据'
            self.month_state = ''
            self.month_checked_day = ''
            self.month_card = None
            self.reason = str(reason or self.reason)
            self.condition.notify_all()

    def stop(self):
        with self.lock:
            self.transport_failed(self.bridge or self._attaching_bridge)

    def transport_failed(self, bridge):
        """Invalidate the failed link without waiting on its native session."""
        self._retire_bridge(bridge, '大厅连接失败，正在重新挂接')

    def close(self):
        self.stopped.set()
        # 等着的领取请求靠这条通知醒来，别让关闭拖满一个超时。
        with self.condition:
            self.condition.notify_all()

    def dead_bridge(self) -> bool:
        bridge = self.bridge
        return self._retiring_bridge is not None or (bridge is not None and (
            bool(getattr(bridge, 'closed', False)) or bridge.session is None))

    def _retire_bridge(self, bridge, reason):
        with self.lock, self.condition:
            if bridge is None or (bridge is not self.bridge and bridge is not self._attaching_bridge):
                return
            self._retiring_bridge = bridge
            self.bridge = self.write.bridge = self._attaching_bridge = None
            self.invalidate(reason)

    def _close_retiring_bridge(self) -> bool:
        # Only the lifecycle owner may detach. Keep the exact link across a failed close.
        bridge = self._retiring_bridge
        if bridge is not None:
            try:
                bridge.close()
            except Exception as exc:
                self.reason = f'关闭旧大厅连接失败，正在重试：{exc}'
                return False
            with self.lock:
                self._retiring_bridge = None
        return True

    def detach(self, reason):
        with self.lock:
            self._retire_bridge(self.bridge or self._attaching_bridge, reason)
        if not self._lifecycle_lock.acquire(blocking=False):
            return
        try:
            self._close_retiring_bridge()
        finally:
            self._lifecycle_lock.release()

    @property
    def status(self):
        return self.reason

    @status.setter
    def status(self, value):
        self.reason = str(value or '')

    def _apply_events(self, raw):
        bean = raw.get('bean') if isinstance(raw, dict) else None
        if not isinstance(bean, dict):
            return False  # 已登录后的重复请求只回标量；保留现有列表。
        return self._load_events(bean.get('eventList'), bean.get('eventCount'))

    def _load_events(self, raw_list, count):
        with self.send_lock:
            return self._store_events(raw_list, count)

    def _store_events(self, raw_list, count):
        if not isinstance(raw_list, (list, tuple)) or type(count) is not int or count < 0:
            return False
        items = []
        for value in raw_list:
            event = _event(value)
            if event is None:
                return False
            items.append(event)
        # 领取后列表可能为空但总数仍要更新，所以不以 items 非空为前提。
        self.events = items
        self.event_count = len(items) + count
        self.event_seq += 1
        self.event_seq_count = self.event_count
        self.ready = True
        self.reason = '事件库已就绪'
        if self.event_count <= 0:
            self.event_claimed = False   # 新的一期清空：可领状态从头算
        return True

    def _apply_fetch(self, values):
        # (Array a, int b, Array c, int d)：只有 c/d 与客户端一致，a/b 同客户端一样不用。
        if len(values) < 4:
            return
        before = self.event_count
        if not self._load_events(values[2], values[3]):
            return
        self.fetch_seq += 1
        self.reward_popup_pending = True
        if self.event_count < before:
            self._note(f'已领取：事件数 {before} → {self.event_count}')
        else:
            self._note(f'服务器未减少可领事件数（仍为 {self.event_count}）')

    def _apply_month(self, values):
        code = values[0] if values else None
        with self.send_lock:
            self.month_seq += 1
            seq = self.month_seq
        items = values[1] if len(values) > 1 and isinstance(values[1], (tuple, list)) else []
        self.month_card = {'ok': type(code) is int and code == SUCCESS_CODE and bool(items),
                           'code': code, 'seq': seq, 'item_count': len(items)}
        if self.month_card['ok']:
            self.reward_popup_pending = True
        self._note('月卡福利已领取' if self.month_card['ok']
                   else '月卡本次没有返回奖励' if type(code) is int and code == SUCCESS_CODE
                   else f'月卡福利未领取成功（返回 {code}）')

    def _note(self, text):
        # 界面没打开时没人 pop，列表会一直长；只留最近 20 条，旧提示没价值。
        self.messages.append(str(text))
        del self.messages[:-20]

    def _receive_ether(self, message):
        name = message['functionName']
        with self.condition:
            pending = self.ether_pending
            try:
                values = arguments(message)
                if name == 'callbackUserEtherBeanInfo':
                    self.ether_fruits = _ether_fruits(values)
                    self.ether_ready = True
                    self.ether_clean = False
                    self.ether_seq += 1
                elif name == 'callBackSyncServerTime':
                    if len(values) != 2:
                        raise ValueError('以钛服务器时间响应无效')
                    stamp = _ether_number(values[0])
                    _ether_number(values[1], signed=True)
                    if stamp <= 0 or stamp != int(stamp) or values[1] != int(values[1]):
                        raise ValueError('以钛服务器时间无效')
                    self.ether_server_ms, self.ether_server_at = stamp, time.monotonic()
                    self.ether_time_seq += 1
                elif name == 'callbackGiveTitaniumGift':
                    # This integer is the removed list index, NOT a status code.
                    if len(values) != 1 or type(values[0]) is not int or values[0] < 0:
                        raise ValueError('以钛领取确认下标无效')
                    self.ether_claim_seq += 1
                    self.ether_ready = self.ether_clean = False
                    if pending and pending['name'] == 'onGiveTitaniumGift':
                        if values[0] != pending['index']:
                            raise ValueError('以钛领取确认下标不一致')
                        pending['done'] = True
                elif name == 'callbackTitaniumStatePush' and not (
                        len(values) == 2 and type(values[0]) is int and values[0] in (2, 3)):
                    # Kind 1 appends fruit; kinds 2/3 only change currencies.
                    # Calculation-status notifications do not change indexes.
                    self.ether_ready = self.ether_clean = False
                if pending and pending['callback'] == name and not pending['mutation']:
                    pending['done'] = True
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                self.ether_ready = self.ether_clean = False
                self.ether_note = str(exc)
                if pending and pending['callback'] == name:
                    pending['error'] = str(exc)
            self.condition.notify_all()

    def _ether_request(self, name, params, timeout):
        callbacks = {'syncServerTime': 'callBackSyncServerTime',
                     'onUserEtherBeanInfo': 'callbackUserEtherBeanInfo',
                     'onGiveTitaniumGift': 'callbackGiveTitaniumGift'}
        mutation = name == 'onGiveTitaniumGift'
        with self.rpc_lock:
            with self.condition:
                if self.stopped.is_set():
                    raise InterruptedError('以钛领取已停止')
                bridge = self.bridge
                if (bridge is None or bridge.session is None or bridge.master_socket is None
                        or type(bridge.pid) is not int or bridge.pid <= 0):
                    raise RuntimeError('尚未识别游戏大厅账号连接')
                if self.unknown or bridge.pid == self.ether_unknown_pid:
                    raise RuntimeError('上次请求结果未知，请重启游戏大厅后再领取以钛')
                if mutation and not self.ether_ready:
                    raise RewardRefused('以钛列表已变化，已停止领取，请重新查询')
                generation = self.session_generation
                pending = {'name': name, 'callback': callbacks[name], 'mutation': mutation,
                           'index': params[0] if mutation else None, 'done': False,
                           'error': '', 'pid': bridge.pid}
                self.ether_pending = pending
            try:
                # The callback can complete on another thread before send returns.
                bridge.send('master', name, params, self.stopped)
                deadline = time.monotonic() + timeout
                with self.condition:
                    while True:
                        if self.stopped.is_set():
                            raise InterruptedError('以钛领取已停止；在途请求不会重发')
                        if generation != self.session_generation:
                            raise RuntimeError(self.reason)
                        if pending['error']:
                            raise RewardRefused(pending['error'])
                        if pending['done']:
                            return
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError('以钛：等待服务器确认超时；未重发')
                        self.condition.wait(min(.05, remaining))
            except Exception as exc:
                with self.condition:
                    if mutation and not pending['done']:
                        self.unknown = True
                        self.ether_unknown_pid = pending['pid']
                    self.ether_clean = False
                    self.ether_note = self.reason = str(exc)
                raise
            finally:
                with self.condition:
                    self.ether_pending = None

    def claim_ether_rewards(self, timeout=DEFAULT_TIMEOUT):
        """Claim only mature free fruit; never open a panel or replay an uncertain claim."""
        with self.ether_lock:
            self.ether_clean = False
            self._ether_request('syncServerTime', [], timeout)
            claimed, previous_fruit, previous_count = 0, None, 0
            while True:
                self._ether_request('onUserEtherBeanInfo', [], timeout)
                with self.condition:
                    if not self.ether_ready or self.ether_server_ms is None:
                        raise RewardRefused('以钛状态已变化，请重新查询')
                    if (previous_fruit is not None
                            and self.ether_fruits.count(previous_fruit) >= previous_count):
                        raise RewardRefused('领取确认后对应以钛果实未减少，已停止重复领取')
                    now = self.ether_server_ms / 1000 + time.monotonic() - self.ether_server_at
                    index = next((i for i, row in enumerate(self.ether_fruits)
                                  if now >= row['timeFruitRipe'] + 14400), None)
                    if index is None:
                        self.ether_clean = True
                        self.ether_note = f'已领取 {claimed} 个以钛果实；没有已成熟果实'
                        return {'label': '以钛领取', 'done': bool(claimed),
                                'reason': '', 'claimed': claimed}
                    # A newly grown fruit may replace the removed list entry,
                    # so total length alone cannot confirm progress.
                    previous_fruit = self.ether_fruits[index]
                    previous_count = self.ether_fruits.count(previous_fruit)
                self._ether_request('onGiveTitaniumGift', [index], timeout)
                claimed += 1
                self._note('以钛成熟果实免费领取已确认')

    def reset_daily_reward_feedback(self):
        with self.condition:
            self.daily_rewards = {key: {'clean': False, 'failed': False, 'note': '', 'last_success': ''}
                                  for key in DAILY_LABELS}

    def _run_daily_reward(self, key, reward, action, timeout):
        label = DAILY_LABELS[key]
        with DailyRewardFailure(reward, self._note) as recording, self.rpc_lock:
            with self.condition:
                if self.unknown:
                    raise RewardRefused('上次领取结果未知')
                context = self.bridge, self.session_generation
                state = self.daily_rewards[key]
                state.update(clean=False, failed=False)
            try:
                def exchange(step, name, params, parse, *, offset=None):
                    return self._daily_exchange(
                        context, name, params, parse, timeout,
                        on_post=recording.mark_attempted,
                        on_reply=lambda values: recording.remember(step, values, offset=offset),
                    )

                claimed, clean, note = action(exchange, context[0], recording)
            except RewardQueryError as exc:
                with self.condition:
                    state['note'] = str(exc)
                raise
            except InterruptedError:
                raise
            except Exception as exc:
                with self.condition:
                    self.reason = f'{label}：{exc}'
                    state.update(failed=True, note=str(exc))
                if isinstance(exc, RewardClaimRefused):
                    raise RewardRefused(str(exc)) from exc
                raise
            with self.condition:
                if context != (self.bridge, self.session_generation):
                    raise RewardQueryError('大厅账号已变化，请重查领取状态')
                state['clean'] = clean
                if claimed:
                    state['last_success'] = note
                    self._note(note)
                state['note'] = state['last_success'] or note
            return {'done': bool(claimed), 'reason': '', 'claimed': claimed}

    @staticmethod
    def _matches_daily_reply(pending, message):
        correlation = DAILY_CORRELATION.get(pending['name'])
        if correlation is None:
            return True
        sent_index, reply_index = correlation
        try:
            values = arguments(message)
        except ValueError:
            return False
        return len(values) > reply_index and values[reply_index] == pending['params'][sent_index]

    def _receive_late_daily_popup(self, message):
        late = self.daily_late
        if late['callback'] != message.get('functionName') or not self._matches_daily_reply(late, message):
            return
        try:
            # Reuse the write parser's popup detection. A late receipt only owns popup cleanup.
            late['parse'](arguments(message))
        except ValueError:
            return
        self.daily_late = None

    def _daily_exchange(self, context, name, params, parse, timeout, *, on_post, on_reply):
        bridge, generation = context
        mutation = name in DAILY_WRITES
        if self.stopped.is_set():
            raise InterruptedError('已停止')
        if bridge is None or bridge.master_socket is None:
            raise RewardQueryError('等待大厅账号连接')
        pending = {'name': name, 'params': params, 'callback': DAILY_REPLIES[name], 'mutation': mutation,
                   'posted': False, 'reply': None, 'parse': parse}

        def before_post():
            if (self.bridge, self.session_generation) != context:
                return False
            pending['posted'] = True
            on_post()
            return True

        with self.condition:
            self.daily_pending = pending
        try:
            if bridge.send('master', name, params, self.stopped, before_post=before_post,
                           post_scope=self.condition) is False:
                raise SendContextChanged('大厅账号已变化，请求尚未发送')
            deadline = time.monotonic() + timeout
            with self.condition:
                while (generation == self.session_generation and not self.stopped.is_set()
                       and pending['reply'] is None):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('等待服务器回执超时')
                    self.condition.wait(min(.05, remaining))
                if self.stopped.is_set():
                    raise InterruptedError('已停止')
                if (self.bridge, self.session_generation) != context:
                    raise RuntimeError('大厅账号已变化')
                values = arguments(pending['reply'])
                on_reply(values)
                return parse(values)
        except SendContextChanged as exc:
            if self.stopped.is_set():
                raise
            raise RewardQueryError(str(exc)) from exc
        except Exception as exc:
            if mutation and pending['posted']:
                with self.condition:
                    self.unknown = True
                    self.reason = '领取结果未知，已停止自动重发'
                    if (self.bridge, self.session_generation) == context:
                        self.daily_pending = None
                        self.daily_late = pending
                        if pending['reply'] is not None:
                            self._receive_late_daily_popup(pending['reply'])
                raise
            if isinstance(exc, InterruptedError):
                raise
            if isinstance(exc, TimeoutError):
                raise RewardQueryTimeout(str(exc)) from exc
            raise RewardQueryError(str(exc)) from exc
        finally:
            with self.condition:
                self.daily_pending = None

    def _daily_claim_result(self, parse, values):
        status = parse(values)
        if status == SUCCESS_CODE:
            self.reward_popup_pending = True
        return status

    def claim_daily_sign_in(self, timeout=DEFAULT_TIMEOUT):
        def claim(exchange, _bridge, recording):
            return settle_sign_in(
                lambda: exchange('server_time', 'syncServerTime', [], parse_server_time),
                lambda: exchange('sign_status', 'getNewSignInInfo', [], parse_sign_status),
                lambda: exchange('claim_receipt', 'newSignIn', [],
                                 lambda values: self._daily_claim_result(parse_sign_claim, values)),
                on_step=recording.on_step,
            )
        return self._run_daily_reward('daily_sign_in', 'sign-in', claim, timeout)

    def claim_daily_artifact_essence(self, timeout=DEFAULT_TIMEOUT):
        return self._claim_free_activity('daily_artifact_essence', 'artifact-essence',
                                         '神器精华免费领', settle_artifact_essence, timeout)

    def claim_makeup_card(self, timeout=DEFAULT_TIMEOUT):
        return self._claim_free_activity('makeup_card', 'makeup-card', '补签卡', settle_makeup_card, timeout)

    def _claim_free_activity(self, key, reward, label, settle, timeout):
        def claim(exchange, bridge, recording):
            def read_candidates():
                try:
                    candidates = daily_artifact_candidates(bridge.pid, label=label)
                except ValueError as exc:
                    raise RewardQueryError(str(exc)) from exc
                recording.remember('candidate_ids', candidates)
                return candidates

            def read_claim(activity_id):
                return exchange('claim_receipt', 'playActivityNew', [activity_id, []],
                                lambda values: self._daily_claim_result(parse_artifact_claim, values))

            return settle(
                lambda: exchange('server_time', 'syncServerTime', [], parse_server_time),
                read_candidates,
                lambda ids: exchange('activity_list', 'getCustomAvailableActivityList', [ids], parse_artifact_list),
                lambda activity_id: exchange('eligibility', 'checkActivityLogicConditions', [0, [activity_id]],
                                             parse_artifact_eligibility),
                read_claim,
                on_step=recording.on_step,
            )
        return self._run_daily_reward(key, reward, claim, timeout)

    def _daily_mail_result(self, values):
        status, reward_items = parse_claim_receipt(values)
        if reward_items:
            self.reward_popup_pending = True
        return status, reward_items

    def claim_mail_attachments(self, timeout=DEFAULT_TIMEOUT):
        def claim(exchange, _bridge, recording):
            def read_page(step, offset):
                return exchange(step, 'getMailList', [offset], lambda values: parse_mail_page(values, offset),
                                offset=offset)

            def read_claim():
                return exchange('claim_receipt', 'readAndFetchAllMail', [], self._daily_mail_result)

            return settle_mail_attachments(read_page, read_claim, on_step=recording.on_step)
        return self._run_daily_reward('mail_attachments', 'mail-attachments', claim, timeout)

    # ---- 发送 ----
    def dismiss_reward_popups(self):
        with self.condition:
            if not self.reward_popup_pending:
                return
            if self.stopped.is_set():
                raise InterruptedError('已停止，未继续发送弹窗关闭输入')
            bridge = self.bridge
            # Consume only receipts already observed. A callback arriving during
            # cleanup must remain pending for the listener's next pass. Failures
            # stop the loop instead of automatically repeating close inputs.
            self.reward_popup_pending = False
        from macroflow.execution.reward_popup_cleanup import close_reward_popups

        closed = close_reward_popups(bridge.pid, self.stopped, progress=self._note)
        if closed:
            self._note(f'本轮奖励弹窗已后台关闭（{closed} 个）')

    def claim_month_card(self, timeout=DEFAULT_TIMEOUT):
        """同日同会话成功领取后不重复；已确认的空结果允许后续周期再核对。"""
        self._require_ready()
        today = time.strftime('%Y-%m-%d')
        if self.month_state == 'done' and self.month_checked_day == today:
            return {'label': '月卡福利', 'done': False, 'reason': ''}
        self.month_card = None
        self.month_state = ''
        self._send('claimMonthlyCardPack', [],
                   lambda sent: self.month_card is not None and self.month_card.get('seq', 0) > sent,
                   timeout, '月卡福利')
        code = self.month_card.get('code') if self.month_card else None
        if type(code) is int and code == SUCCESS_CODE:
            claimed = bool(self.month_card.get('ok'))
            self.month_state = 'done' if claimed else 'empty'
            self.month_checked_day = today
            return {'label': '月卡福利', 'done': claimed, 'reason': ''}
        self.month_state = 'failed'
        return {'label': '月卡福利', 'done': True,
                'reason': f'服务器拒绝领取月卡福利（返回 {code}）'}

    def claim_free_event(self, timeout=DEFAULT_TIMEOUT):
        self._require_ready()
        if not self.events:
            raise ValueError('当前没有可领取的日志事件')
        before = self.event_count
        before_events = list(self.events)
        self._send('fetchRpgAdventureReward', [1],
                   lambda sent: self.fetch_seq > sent, timeout, '冒险日志免费领取')
        if self.event_count >= before and self.events == before_events:
            raise RewardRefused(f'服务器未减少日志剩余数量（仍为 {self.event_count}），已停止')
        self.event_claimed = True
        self._note('冒险日志免费领取已确认')

    def claim_task_rewards(self, timeout=DEFAULT_TIMEOUT, *, include_standard=True,
                           include_weekly_tasks=True, include_weekly_chests=True):
        self.task_clean = False
        categories = [label for enabled, label in (
            (include_standard, '普通任务'), (include_weekly_tasks, '周活跃任务'),
            (include_weekly_chests, '周活跃宝箱')) if enabled]
        self.task_note = '正在核对' + '、'.join(categories) if categories else '未选择任务奖励'
        if not categories:
            self.task_clean = True
            return {'label': '任务奖励', 'done': False, 'reason': ''}
        self._require_ready()
        claimed = set()
        generation = self.session_generation
        while True:
            tasks = []
            if include_standard:
                self._send('getClientRpgUserInfo', [], lambda sent: self.task_list_seq > sent,
                           timeout, '冒险任务列表')
                if self.task_error:
                    raise RewardRefused(self.task_error)
                tasks.extend(self.tasks)
            if include_weekly_tasks or include_weekly_chests:
                self._send('getWeeklyActiveTask', [], lambda sent: self.weekly_list_seq > sent,
                           timeout, '周活跃任务及活跃宝箱列表')
                if self.weekly_error:
                    raise RewardRefused(self.weekly_error)
                tasks.extend(task for task in self.weekly_tasks if
                             (include_weekly_chests if task['is_chest'] else include_weekly_tasks))
            if generation != self.session_generation:
                raise RewardQueryError('账号连接已变化，已丢弃上一账号的任务列表')
            pending = {task['id']: task for task in tasks}
            if not pending:
                self.task_clean = True
                self.task_note = f'已领取 {len(claimed)} 项；' + '、'.join(categories) + '均无可领奖励'
                return {'label': '任务奖励', 'done': bool(claimed), 'reason': ''}
            if claimed.intersection(pending):
                raise RewardRefused('已确认领取的任务仍在可领列表，已停止重复领取')
            # The confirmed list already identifies every eligible task. Drain
            # it with one acknowledged mutation at a time, then refresh once to
            # discover newly unlocked chests and verify none remain claimable.
            for task_id in pending:
                if generation != self.session_generation:
                    raise RewardQueryError('账号连接已变化，已丢弃上一账号的任务列表')
                self._send('completeTask', [task_id, False], lambda sent: (
                    self.task_result is not None and self.task_result['seq'] > sent
                    and self.task_result['id'] == task_id), timeout, f'任务 {task_id}')
                code = self.task_result['code']
                if type(code) is not int or code != SUCCESS_CODE:
                    raise RewardRefused(f'服务器拒绝领取任务 {task_id}（返回 {code}）')
                claimed.add(task_id)

    def claim_all_free_events(self, timeout=DEFAULT_TIMEOUT):
        """逐条领免费事件：客户端每次免费领取传类型 1，领取后使用服务器补发的列表。"""
        claimed: list[int] = []
        self.event_claimed = False
        self.refresh(timeout=timeout)
        while True:
            self._require_ready()
            if not self.events:
                return claimed
            self.claim_free_event(timeout=timeout)
            claimed.append(1)

    def refresh(self, *, timeout=None):
        bridge = self.bridge
        if bridge is None or bridge.session is None:
            raise RuntimeError('尚未挂接游戏大厅，请先启动并登录游戏大厅')
        if bridge.master_socket is None:
            raise RuntimeError('已挂接大厅，等待识别账号连接，请在大厅完成登录')
        self._send('getRpgAdventureEvent', [], lambda sent: self.ready and self.event_list_seq > sent,
                   DEFAULT_TIMEOUT if timeout is None else timeout, '事件库列表')

    def _require_ready(self):
        bridge = self.bridge
        if bridge is None:
            raise RuntimeError('尚未挂接游戏大厅，请先启动并登录游戏大厅')
        if not self.ready:
            raise RuntimeError(self.reason)

    def _send(self, name, params, done, timeout, label):
        # done 只接收序号；不用实例方法名，避免调用方重写方法时被吞掉。
        mutation = name in ('claimMonthlyCardPack', 'fetchRpgAdventureReward', 'completeTask')
        if self.stopped.is_set():
            raise InterruptedError('已停止')
        # 先取序号再发送：回包在发送途中就可能到达，取晚了会把自己的应答算成
        # 上一个请求的余波而白等一个超时。
        sent_attr = {'claimMonthlyCardPack': 'month_seq', 'fetchRpgAdventureReward': 'fetch_seq',
                     'getRpgAdventureEvent': 'event_list_seq',
                     'getClientRpgUserInfo': 'task_list_seq',
                     'getWeeklyActiveTask': 'weekly_list_seq',
                     'completeTask': 'task_seq'}.get(name, 'event_seq')
        with self.rpc_lock:
            with self.condition:
                if self.stopped.is_set():
                    raise InterruptedError('已停止')
                bridge = self.bridge
                if bridge is None:
                    raise InterruptedError('大厅连接已变化，请求尚未发送')
                generation = self.session_generation
                with self.send_lock:
                    sent = getattr(self, sent_attr)
            # Frida may deliver the reply before exports_sync returns. Holding
            # the receiver's state lock here blocks its callback and the RPC.
            try:
                bridge.send('master', name, params, self.stopped)
            except InterruptedError:
                raise
            except Exception as exc:
                if mutation:
                    self.unknown = True
                    self.reason = f'{label}：发送结果未知，自动领取已停止'
                    raise
                raise RewardQueryError(f'{label}：查询发送失败，稍后重试：{exc}') from exc
        deadline = time.monotonic() + timeout
        with self.condition:
            while True:
                if self.stopped.is_set():
                    raise InterruptedError(f'{label}：已停止；在途请求不会重发')
                # Sequence numbers are local counters, not cross-login request IDs.
                # Check the session before accepting even an already-arrived reply.
                if generation != self.session_generation:
                    if mutation:
                        self.unknown = True
                        self.reason = f'{label}：连接已变化，领取结果未知；未重发'
                        raise RuntimeError(self.reason)
                    raise RewardQueryError(f'{label}：连接已变化，查询已取消，稍后重试')
                if done(sent):
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if mutation:
                        self.unknown = True
                        self.reason = f'{label}：结果未知，已停止自动重发'
                        raise TimeoutError(f'{label}：等待服务器确认超时；未重发，请重新登录大厅')
                    self.reason = f'{label}：查询超时，稍后重试'
                    raise RewardQueryTimeout(self.reason)
                self.condition.wait(min(.05, remaining))

    # ---- 挂接 ----
    def watch_lobby(self):
        """后台挂接大厅；已挂接则直接复用，返回时仍在挂接状态。"""
        self.watching = True
        try:
            while not self.stopped.is_set():
                try:
                    self._attach_once()
                except Exception as exc:
                    # 常驻线程不能因为某一次意外就退场：对象还在，调用方会一直拿到
                    # 这个没人挂接的实例，之后所有请求都报「尚未挂接」。记下原因
                    # 下一轮接着来（psutil 枚举、桥构造都可能偶发失败）。
                    self.reason = f'大厅挂接出错，正在重试：{exc}'
                # 用 stopped 事件等间隔：关闭时不必再等满两秒的轮询。
                self.stopped.wait(ATTACH_INTERVAL)
        finally:
            self.watching = False
            self.detach('领取插件已关闭')

    def _attach_once(self):
        """挂接一轮：死桥先摘，没桥就找大厅进程挂上去。"""
        if not self._lifecycle_lock.acquire(blocking=False):
            return
        try:
            if self.dead_bridge():
                self._retire_bridge(self.bridge, '大厅连接已关闭，正在重新挂接')
            if not self._close_retiring_bridge():
                return
            if self.stopped.is_set() or self.bridge is not None:
                return
            pid = lobby_pid()
            if pid is None:
                self.reason = '等待游戏大厅进程（启动或登录后自动挂接）'
                return
            with self.lock:
                if self.stopped.is_set() or self._retiring_bridge is not None:
                    return
                bridge = AdventureBridge(self)
                self._attaching_bridge = bridge
            try:
                bridge.connect(pid)
            except Exception as exc:
                self._retire_bridge(bridge, f'挂接大厅失败：{exc}')
            else:
                with self.lock:
                    if self._attaching_bridge is bridge and not self.stopped.is_set():
                        self._attaching_bridge = None
                        self.bridge = self.write.bridge = bridge
                        # 登录数据可能在 connect 返回前已经到达。
                        if not self.ready:
                            self.reason = '已重新挂接大厅，等待登录数据'
                        return
                self._retire_bridge(bridge, '领取插件已关闭')
            self._close_retiring_bridge()
        finally:
            self._lifecycle_lock.release()

    def snapshot(self):
        with self.condition:
            return {'ready': self.ready, 'reason': self.reason, 'events': list(self.events),
                    'event_count': self.event_count, 'month_card': dict(self.month_card or {}) or None,
                    'month_state': self.month_state, 'task_clean': self.task_clean,
                    'task_note': self.task_note,
                    'ether_ready': self.ether_ready, 'ether_clean': self.ether_clean,
                    'ether_note': self.ether_note,
                    'daily_rewards': {
                        key: {name: state[name] for name in ('clean', 'failed', 'note')}
                        for key, state in self.daily_rewards.items()
                    },
                    'messages': list(self.messages)}
