"""按用户选择批量领取大厅和仓库奖励。"""
from __future__ import annotations

import threading
import time

from macroflow.execution.lobby_rewards import (
    DEFAULT_TIMEOUT,
    LobbyRewards,
    RewardRefused,
    RewardQueryError,
    lobby_pid,
)

ATTACH_INTERVAL = 2.0
# 领取失败（未登录、超时）后隔一会儿再试，别把日志刷满。
CLAIM_RETRY_INTERVAL = 60.0
# 连续几轮一条都没新领到就认为已经领完：否则循环会一直重发领取请求，
# 游戏那边每轮都弹一次系统奖励弹窗。
IDLE_CYCLES_BEFORE_STOP = 1
DAILY_REWARD_OPTIONS = {
    'daily_sign_in': ('每日福利签到', '签到领取当天的每日福利'),
    'daily_artifact_essence': ('神器精华免费领', '领取当日免费神器精华'),
    'mail_attachments': ('邮件一键领取', '领取游戏邮箱内可领取的附件'),
}
REWARD_OPTIONS = {
    'warehouse': ('仓库礼包', '开启可领取的普通礼包'),
    'adventure_log': ('冒险日志', '领取可领取的免费日志'),
    'month_card': ('月卡', '领取当日月卡福利'),
    'activity': ('活跃度奖励', '领取已完成的普通任务奖励'),
    'weekly_tasks': ('周活跃任务', '领取已完成的周活跃任务奖励'),
    'weekly_chests': ('周活跃宝箱', '领取已解锁的周活跃宝箱'),
    'ether': ('以钛领取', '后台领取已成熟的免费奖励，不切换游戏前台'),
    **DAILY_REWARD_OPTIONS,
}


def reward_selection(config=None) -> dict[str, bool]:
    config = config if isinstance(config, dict) else {}
    return {key: config[key] if isinstance(config.get(key), bool) else True
            for key in REWARD_OPTIONS}


def claim_all(rewards: LobbyRewards, selection=None) -> list[str]:
    """串行检查各项勾选的大厅奖励并领取。

    一条失败不影响其它项；业务失败（RewardRefused）记下原因后继续领下一项，
    由调用方根据 snapshot 的 reason 决定停不停循环。领取结果未知时不自动重发；
    只有只读查询失败时，完成其余项目与收尾后交给宿主退避重试。
    """
    claimed: list[str] = []
    query_failure = None
    other_failure = False
    selected = reward_selection(selection)
    claims = [
        ('month_card', '月卡福利', rewards.claim_month_card),
        ('adventure_log', '冒险日志', rewards.claim_all_free_events),
        ('activity', '任务奖励', rewards.claim_task_rewards),
        ('ether', '以钛领取', rewards.claim_ether_rewards),
    ]
    claims.extend((key, label, getattr(rewards, f'claim_{key}'))
                  for key, (label, _) in DAILY_REWARD_OPTIONS.items() if selected[key])
    if selected['daily_sign_in']:
        claims.append(('daily_sign_in', '补签卡', rewards.claim_makeup_card))
    for key, label, claim in claims:
        if not (any(selected[name] for name in ('activity', 'weekly_tasks', 'weekly_chests'))
                if key == 'activity' else selected[key]):
            continue
        if key == 'ether':
            rewards.ether_failed = False
        try:
            if key == 'activity':
                result = claim(timeout=DEFAULT_TIMEOUT, include_standard=selected['activity'],
                               include_weekly_tasks=selected['weekly_tasks'],
                               include_weekly_chests=selected['weekly_chests'])
            else:
                result = claim(timeout=DEFAULT_TIMEOUT)
        except InterruptedError:
            raise
        except RewardQueryError as exc:
            query_failure = exc
            rewards._note(f'{label}：{exc}')
        except Exception as exc:       # 失败原因要原样显示给用户
            other_failure = True
            if key == 'ether':
                rewards.ether_failed = True
                rewards.ether_note = str(exc)
                rewards.reason = str(exc)
            rewards._note(f'{label}：{exc}')
        else:
            if isinstance(result, dict):
                if result.get('done') and not result.get('reason'):
                    claimed.append(label)
                reason = result.get('reason')
                if reason:
                    other_failure = True
                    rewards._note(f'{label}：{reason}')
            elif result:
                claimed.append(label)
    finalize_rewards(rewards)
    if query_failure is not None and not other_failure and not rewards.unknown:
        raise query_failure
    return claimed


def finalize_rewards(rewards: LobbyRewards) -> None:
    """Close confirmed receipts without issuing any further claim requests."""
    try:
        rewards.dismiss_reward_popups()
    except InterruptedError:
        raise
    except Exception as exc:
        detail = f'奖励弹窗关闭未确认，自动领取已停止：{exc}'
        if not rewards.unknown:
            rewards.unknown = True
            rewards.reason = detail
        rewards._note(detail)


class RewardService:
    """持有唯一的大厅挂接线程；调用方轮询 snapshot() 或直接 claim()。"""

    def __init__(self, *, on_message=None, autostart: bool = True,
                 auto_claim: bool = False, warehouse=None, selection=None,
                 busy_provider=None, on_loop_changed=None) -> None:
        self.rewards = LobbyRewards()
        self.warehouse = warehouse
        self.selection = reward_selection(selection)
        self.busy_provider = busy_provider or (lambda: False)
        self._batch_lock = threading.Lock()
        self._warehouse_error = ''
        self._warehouse_failed_revision = None
        self.closed = False
        self.listener_stop = threading.Event()
        self.listener: threading.Thread | None = None
        self.on_message = on_message
        self.on_loop_changed = on_loop_changed
        self.auto_claim = bool(auto_claim and any(self.selection.values()))
        self.claim_busy = threading.Event()
        # 启动时恢复调用方保存的偏好；关闭软件不等于用户停止自动领取。
        self.loop = threading.Event()
        if self.auto_claim:
            self.loop.set()
        self.claim_retry_at = 0.0
        self.refresh_session = None
        self.refresh_retry_at = 0.0
        self.refresh_requested = threading.Event()
        self.cycles = 0
        # 区分手动停止、已领空和失败。
        self.stop_reason = ''
        self.stop_detail = ''
        self._stop_generation = 0
        self._last_message = None
        self._last_ether_message = None
        self._host_deferred = False
        self._idle_cycles = 0
        # The active card event can become eligible after the initial batch finishes.
        self._makeup_only_session = None
        if autostart:
            self.start_listening()

    def _emit(self, text: str) -> None:
        if text == self._last_message:
            return
        self._last_message = text
        self.rewards._note(text)
        if self.on_message is not None:
            try:
                self.on_message(text)
            except Exception:
                pass

    def _persist_loop(self, enabled: bool) -> None:
        self.auto_claim = enabled
        if self.on_loop_changed is not None:
            try:
                self.on_loop_changed(enabled)
            except Exception as exc:
                self._emit(f'自动领取开关保存失败：{exc}')

    def _host_busy(self) -> bool:
        occupied = bool(self.busy_provider())
        if self.looping():
            if occupied and not self._host_deferred:
                self._host_deferred = True
                self._emit('自动领取等待脚本、工作流或录制结束，空闲后自动恢复')
            elif not occupied and self._host_deferred:
                self._host_deferred = False
                self._emit('脚本、工作流或录制已结束，恢复自动领取')
        return occupied

    def _report_ether(self) -> None:
        if not self.selection['ether']:
            return
        note = self.rewards.ether_note
        if isinstance(note, str) and note and note != self._last_ether_message:
            self._last_ether_message = note
            self._emit(f'以钛领取：{note}')

    def start_listening(self) -> None:
        if self.closed:
            raise RuntimeError('领取插件已关闭')
        if self.listener is not None:
            return
        self.listener = threading.Thread(
            target=self._listen, name='MacroFlowRewardAttach', daemon=True,
        )
        self.listener.start()

    def _listen(self) -> None:
        while not self.listener_stop.is_set():
            try:
                self.rewards._attach_once()
                self._initialize_rewards()
                self._claim_after_login()
            except Exception as exc:  # 常驻线程不能因为一次意外就退场
                self.rewards.reason = f'大厅挂接出错，正在重试：{exc}'
                self._emit(self.rewards.reason)
            self.listener_stop.wait(ATTACH_INTERVAL)

    def _initialize_rewards(self) -> None:
        """An identified account connection can query its list before ready=True."""
        bridge = self.rewards.bridge
        session = getattr(bridge, 'session', None)
        if (session is None or self.busy() or self._host_busy() or not self._remote_selected()
                or (self.rewards.ready and not self.refresh_requested.is_set())):
            return
        if not self._batch_lock.acquire(blocking=False):
            return
        self.claim_busy.set()
        try:
            if session is not self.refresh_session:
                self.refresh_session = session
                self.refresh_retry_at = 0.0
            if bridge.master_socket is None:
                bridge.probe_master(self.rewards.stopped)
                return
            if time.monotonic() < self.refresh_retry_at:
                return
            self.refresh_requested.clear()
            self.refresh_retry_at = time.monotonic() + CLAIM_RETRY_INTERVAL
            self.rewards.refresh()
        except InterruptedError:
            return
        except Exception as exc:
            self.rewards.reason = f'奖励列表初始化失败，正在重试：{exc}'
            self._emit(self.rewards.reason)
        finally:
            self.claim_busy.clear()
            self._batch_lock.release()

    def request_refresh(self) -> None:
        """Queue a list query on the listener; never wait for network on the UI thread."""
        if self.closed:
            raise RuntimeError('领取插件已关闭')
        self.refresh_retry_at = 0.0
        self.refresh_requested.set()
        self.start_listening()

    def request_claim(self) -> None:
        """Resume an immediate claim cycle on the listener, without blocking Qt."""
        self.start_loop()
        self.start_listening()

    def set_selection(self, selection) -> None:
        if self.busy() or self.looping():
            raise RuntimeError('请先停止领取，再修改领取内容')
        self.selection = reward_selection(selection)

    def _remote_selected(self) -> bool:
        return any(enabled for key, enabled in self.selection.items() if key != 'warehouse')

    def _tasks_selected(self) -> bool:
        return any(self.selection[key] for key in ('activity', 'weekly_tasks', 'weekly_chests'))

    def _selected_daily_states(self) -> list[dict]:
        keys = [key for key in DAILY_REWARD_OPTIONS if self.selection[key]]
        if not keys:
            return []
        states = self.rewards.snapshot()['daily_rewards']
        return [states[key] for key in keys]

    def _remote_session(self):
        session = getattr(self.rewards.bridge, 'session', None)
        if session is not None and self.rewards.ready and self._remote_selected():
            return session, self.rewards.session_generation
        return None

    def _warehouse_ready(self) -> bool:
        warehouse = self.warehouse
        if warehouse is not None and self._warehouse_failed_revision is not None:
            if self._warehouse_failed_revision == (warehouse.bridge.session, warehouse.inventory.revision):
                return False
            self._warehouse_failed_revision = None
            self._warehouse_error = ''
        return bool(warehouse is not None and warehouse.bridge.session is not None
                    and warehouse.bridge.socket is not None
                    and warehouse.inventory.snapshot()['ready'])

    def _run_batch(self, *, manual: bool = False) -> list[str]:
        if self._host_busy():
            raise RuntimeError('请先停止正在执行的脚本、工作流或录制')
        if not self._batch_lock.acquire(blocking=False):
            raise RuntimeError('正在领取，请等待本轮结束')
        self.claim_busy.set()
        try:
            stop_generation = self._stop_generation
            if not manual and not self.looping():
                return []
            if manual:
                self.rewards.reset_daily_reward_feedback()
            claimed = []
            remote_session = self._remote_session()
            if not manual and self._makeup_only_session == remote_session and remote_session is not None:
                try:
                    result = self.rewards.claim_makeup_card(timeout=DEFAULT_TIMEOUT)
                finally:
                    finalize_rewards(self.rewards)
                if result.get('done'):
                    claimed.append('补签卡')
                self.cycles += 1
                if not self.closed and stop_generation == self._stop_generation:
                    self._finish_batch(remote_session, manual=False)
                return claimed
            warehouse = self.warehouse
            if self.selection['warehouse'] and self._warehouse_ready():
                revision = warehouse.inventory.revision
                attempt = (warehouse.bridge.session, revision)
                try:
                    count = warehouse.claim(expected_revision=revision)
                except InterruptedError:
                    raise
                except Exception as exc:
                    message = f'仓库礼包：{exc}'
                    current = (warehouse.bridge.session, warehouse.inventory.revision)
                    if current == attempt or not warehouse.inventory.snapshot()['ready']:
                        self._warehouse_error = message
                        self._warehouse_failed_revision = current
                    self._emit(message)
                    if not self._remote_selected():
                        raise
                else:
                    self._warehouse_error = ''
                    if count:
                        claimed.append('仓库礼包')
            remote_session = self._remote_session()
            if remote_session is not None:
                claimed.extend(claim_all(self.rewards, self.selection))
                self._report_ether()
            self.cycles += 1
            if not self.closed and stop_generation == self._stop_generation:
                self._finish_batch(remote_session, manual=manual)
        finally:
            self.claim_busy.clear()
            self._batch_lock.release()
        # Count only this batch's verified remote session, after releasing IO ownership.
        if (not manual and not claimed and not self.closed
                and stop_generation == self._stop_generation and self.looping()
                and self._makeup_only_session is None and remote_session is not None
                and remote_session == self._remote_session()):
            self._idle_cycles += 1
            if self._idle_cycles >= IDLE_CYCLES_BEFORE_STOP:
                self.stop_loop(
                    'completed',
                    f'所选项目已领完（连续 {IDLE_CYCLES_BEFORE_STOP} 轮没有新奖励），已停止自动领取')
        return claimed

    def _claim_after_login(self) -> None:
        """登录数据就绪后领取，所选奖励领空后自动停止。"""
        if self.closed or self.busy() or self._host_busy():
            return
        # Success can arrive after a timeout has stopped the claim loop.
        # Drain that receipt on this worker, never on the protocol callback.
        if self.rewards.reward_popup_pending:
            self.claim_busy.set()
            try:
                finalize_rewards(self.rewards)
            finally:
                self.claim_busy.clear()
        if self.rewards.unknown:
            self.stop_loop('failed', self.rewards.reason)
        if not self.loop.is_set():
            return
        if self._remote_session() is None and not (self.selection['warehouse'] and self._warehouse_ready()):
            return
        if self._makeup_only_session != self._remote_session():
            self._makeup_only_session = None
        if time.monotonic() < self.claim_retry_at:
            return
        makeup_only = self._makeup_only_session is not None
        try:
            claimed = self._run_batch()
        except InterruptedError:
            self.stop_loop('stopped', '')   # rewards.close() 之后不会再有下一轮
            return
        except Exception as exc:
            if self.rewards.unknown or (makeup_only and self._failed()):
                self.stop_loop('failed', self.rewards.reason or str(exc))
                return
            if self._warehouse_error and not self._remote_selected():
                self.stop_loop('failed', self._warehouse_error)
                return
            self.rewards.reason = f'自动领取失败：{exc}'
            self._emit(self.rewards.reason)
            self.claim_retry_at = time.monotonic() + CLAIM_RETRY_INTERVAL
        else:
            if claimed:
                self._idle_cycles = 0

    def _finish_batch(self, remote_session, *, manual: bool) -> None:
        remote_checked = remote_session is not None and remote_session == self._remote_session()
        if self.rewards.unknown:
            self.stop_loop('failed', self.rewards.reason or '请求结果未知，请在游戏中确认后再手动开始')
            return
        elif remote_checked and self._failed():
            self.stop_loop('failed', self.rewards.reason)
            return

        if not self._remote_selected() or (remote_checked and self._remote_clean()):
            issue = self._warehouse_completion()
            if issue is not None:
                if issue:
                    self.stop_loop('failed', issue)
                elif (remote_checked and self.selection['daily_sign_in']
                      and not self.rewards.snapshot()['daily_rewards']['makeup_card']['clean']):
                    self._makeup_only_session = remote_session
                    if manual and not self.looping():
                        self.start_loop(reset_feedback=False)
                        self._makeup_only_session = remote_session
                    self.claim_retry_at = time.monotonic() + CLAIM_RETRY_INTERVAL
                else:
                    self.stop_loop('completed', '所选项目当前无可领取奖励')
                return
        if manual:
            # 直接领取后仍有待处理项目时，开启后台循环并保留仓库失败边界。
            warehouse_failure = self._warehouse_error, self._warehouse_failed_revision
            self.start_loop(reset_feedback=False)
            self._warehouse_error, self._warehouse_failed_revision = warehouse_failure

    def _warehouse_completion(self) -> str | None:
        """None 等待数据或剩余礼包，空字符串确认领空，其他文本表示异常。"""
        if not self.selection['warehouse']:
            return ''
        ready = self._warehouse_ready()
        if self._warehouse_error:
            return self._warehouse_error
        if not ready:
            return None
        inventory = self.warehouse.inventory
        with inventory.condition:
            state = inventory.snapshot()
            if not state['ready'] or inventory.openable():
                return None
            if inventory.uncertain or not state['live']:
                return state.get('reason') or '仓库状态未确认，请刷新库存后再领取'
            return ''

    def _remote_clean(self) -> bool:
        """所有已选大厅项目均确认领空。"""
        month = self.rewards.month_card
        month_done = self.rewards.month_state in ('done', 'empty') or (
            isinstance(month, dict) and bool(month.get('ok')))
        return ((not self.selection['month_card'] or month_done)
                and (not self._tasks_selected() or bool(getattr(self.rewards, 'task_clean', True)))
                and (not self.selection['ether'] or self.rewards.ether_clean)
                and (not self.selection['adventure_log'] or self.rewards.event_count <= 0)
                and all(state['clean'] for state in self._selected_daily_states()))

    def _failed(self) -> bool:
        """检查已选大厅项目是否报告业务失败。"""
        return (bool(self.selection['ether'] and self.rewards.ether_failed)
                or (self.selection['month_card'] and getattr(self.rewards, 'month_state', '') == 'failed')
                or (self._tasks_selected() and not getattr(self.rewards, 'task_clean', True))
                or (self.selection['adventure_log'] and self.rewards.event_count > 0
                    and not getattr(self.rewards, 'event_claimed', False))
                or any(state['failed'] for state in self._selected_daily_states())
                or (self.selection['daily_sign_in']
                    and self.rewards.snapshot()['daily_rewards']['makeup_card']['failed']))

    def claim(self) -> list[str]:
        """直接领一轮，不等后台轮询；仍有待处理项目才继续循环。"""
        if self.closed:
            raise RuntimeError('领取插件已关闭')
        if not any(self.selection.values()):
            raise ValueError('请至少选择一项领取内容')
        if self.rewards.unknown:
            raise RuntimeError('上次领取结果未知；请在游戏中确认后手动开始循环')
        self._warehouse_error = ''
        self._warehouse_failed_revision = None
        return self._run_batch(manual=True)

    def start_loop(self, *, reset_feedback: bool = True) -> None:
        """开始/继续循环领取。"""
        if self.closed:
            raise RuntimeError('领取插件已关闭')
        if not any(self.selection.values()):
            raise ValueError('请至少选择一项领取内容')
        self._warehouse_error = ''
        self._warehouse_failed_revision = None
        if reset_feedback:
            self.rewards.reset_daily_reward_feedback()
        self.rewards.unknown = False
        self.claim_retry_at = 0.0   # 用户明确要开，立刻就领，不等退避
        self.refresh_retry_at = 0.0
        self.stop_reason = ''
        self.stop_detail = ''
        self.loop.set()
        self._host_deferred = False
        self._last_ether_message = None
        self._idle_cycles = 0
        self._makeup_only_session = None
        self._persist_loop(True)
        labels = '、'.join(REWARD_OPTIONS[key][0] for key, enabled in self.selection.items() if enabled)
        self._emit(f'自动领取已开启：{labels}')

    def stop_loop(self, why: str = 'stopped', detail: str = '') -> None:
        """用户停止、奖励领空或业务失败时结束循环。

        在途请求照常等回包，这一轮结束后不再开下一轮。默认参数就是 UI 的停止按钮。
        """
        was_enabled = self.auto_claim
        self._stop_generation += 1
        self.loop.clear()
        self.stop_reason = why
        self.stop_detail = str(detail or '')
        self._host_deferred = False
        self._makeup_only_session = None
        if was_enabled:
            self._persist_loop(False)
        if why == 'completed':
            # 领完只弹这一次成功提示，后面循环已经停了，不会再弹。
            message = f'奖励领取完成：{self.stop_detail}' if self.stop_detail else '奖励领取完成'
        else:
            message = f'自动领取已停止：{self.stop_detail}' if self.stop_detail else '自动领取已停止'
        self._emit(message)

    def looping(self) -> bool:
        return self.loop.is_set()

    def busy(self) -> bool:
        """后台领取正在等回包时，界面按钮不该再开一个请求。"""
        return self.claim_busy.is_set()

    def drain_messages(self) -> list[str]:
        with self.rewards.condition:
            messages = list(self.rewards.messages)
            self.rewards.messages.clear()
        return messages

    def snapshot(self) -> dict:
        state = self.rewards.snapshot()
        state.pop('messages', None)
        warehouse = self.warehouse
        warehouse_state = (warehouse.inventory.snapshot() if warehouse is not None
                           else {'ready': False, 'reason': '等待仓库服务'})
        warehouse_state = {**warehouse_state,
                           'uncertain': len(warehouse.inventory.uncertain) if warehouse is not None else 0,
                           'packs': (sum(item['amount'] for item in warehouse.inventory.openable())
                                     if warehouse is not None else 0)}
        if self._warehouse_error:
            warehouse_state.update(ready=False, reason=self._warehouse_error)
        messages = self.drain_messages()
        if warehouse is not None:
            messages.extend(warehouse.drain_messages())
        return {**state, 'pid': getattr(self.rewards.bridge, 'pid', None),
                'selection': self.selection.copy(), 'warehouse': warehouse_state,
                'busy': self.busy(), 'looping': self.looping(),
                'cycles': self.cycles, 'stop_reason': self.stop_reason,
                'stop_detail': self.stop_detail, 'messages': messages}

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.listener_stop.set()
        self.rewards.close()
        threading.Thread(
            target=lambda: self.rewards.detach('领取插件已关闭'),
            name='MacroFlowRewardDetach', daemon=True,
        ).start()
