"""Internal ordinary workshop strengthening on a confirmed adventure account."""
from collections.abc import Mapping
from dataclasses import dataclass
from threading import Condition, Event, Lock
import time

from .adventure_bridge import AdventureBridge, SendContextChanged
from .adventure_protocol import arguments
from .lobby_rewards import lobby_pid

# rpg_super_update[stage + 1].StrSilver, identical in the Nov 11/13 client data.
SILVER_COST = (250, 750, 1250, 2250, 3500, 3750, 4000, 4250, 4500, 5000)
# LoadMcView.exp displays /1000 and rolls over using 1000 - old + new.
XP_PER_LEVEL = 1000
NORMAL_XP = 100
# WORD_7629 identifies critical strengthening as double experience.
CRITICAL_XP = 2 * NORMAL_XP
PROFILE_REFRESH_DELAY = .25
PROFILE_FIELDS = ('uid', 'lv', 'sup_slv', 'sup_lv', 'sup_lv_exp', 'silver')


class PowerUnavailable(RuntimeError):
    """Current level, stage, or balance cannot support an ordinary action."""


class PowerRefused(PowerUnavailable):
    """The server explicitly declined an ordinary action."""


class PowerUncertain(RuntimeError):
    """The action may have run. This client cannot repeat it."""

    def __init__(self, message, *, pending=None):
        super().__init__(message)
        self.pending = pending


@dataclass(frozen=True)
class PowerState:
    uid: int
    adventure_level: int
    stage: int
    level: int
    exp: int
    silver: int

    @classmethod
    def read(cls, values):
        if len(values) != 1 or not isinstance(values[0], Mapping):
            raise ValueError('超能强化资料回执无效')
        bean = values[0].get('rpgBean')
        if not isinstance(bean, Mapping):
            raise ValueError('超能强化资料回执无效')
        fields = tuple(bean.get(key) for key in PROFILE_FIELDS)
        if any(type(value) not in (int, float) or not 0 <= value < 2**53
               or value % 1 for value in fields):
            raise ValueError('超能强化资料数值无效')
        state = cls(*(int(value) for value in fields))
        if (state.uid < 1 or state.adventure_level < 1 or state.stage > len(SILVER_COST)
                or state.level > 10 or state.exp >= XP_PER_LEVEL):
            raise ValueError('超能强化资料数值超出范围')
        return state

    def cost(self):
        if self.stage == len(SILVER_COST) or (
                self.stage == len(SILVER_COST) - 1 and self.level == 10):
            raise PowerUnavailable('超能强化已满级')
        if self.level == 10:
            raise PowerUnavailable('本阶段普通超能强化已满级，等待星级改造')
        if self.adventure_level <= self.stage * 10 + self.level:
            raise PowerUnavailable('冒险等级不足，等待提升')
        cost = SILVER_COST[self.stage]
        if self.silver < cost:
            raise PowerUnavailable('银币不足，等待补充')
        return cost


@dataclass(frozen=True)
class PowerResult:
    before: PowerState
    after: PowerState
    critical: bool


@dataclass(frozen=True)
class PendingPower:
    before: PowerState
    cost: int
    critical: bool | None

    def confirms(self, after, *, after_relogin=False):
        if (after.uid != self.before.uid or after.stage != self.before.stage
                or self.before.silver - after.silver != self.cost):
            return False
        gained = (after.level - self.before.level) * XP_PER_LEVEL + after.exp - self.before.exp
        capped = (self.before.level == 9 and self.before.exp == 900
                  and after.level == 10 and after.exp == 0)
        if self.critical is False:
            return gained == NORMAL_XP
        if self.critical is True:
            return (gained == CRITICAL_XP or capped) if after_relogin else gained > 0
        return gained in (NORMAL_XP, CRITICAL_XP)


class WorkshopPowerClient:
    def __init__(self, *, timeout=15):
        self.timeout = timeout
        self.bridge = None
        self.process_identity = None
        self.stopped = Event()
        self._run_lock = Lock()
        self._condition = Condition()
        self._failure = ''
        self._uncertain = False
        self._pending = self._reply = self._profile = None
        self._profile_revision = 0

    def stop(self):
        with self._condition:
            self.stopped.set()
            self._condition.notify_all()

    def close(self):
        self.stop()
        with self._run_lock:
            if self.bridge is not None:
                self.bridge.close()
                self.bridge = None

    def invalidate(self, reason, *, preserve_account=False):
        if not preserve_account:
            with self._condition:
                self._failure = reason
                self.stopped.set()
                self._condition.notify_all()

    def _check_stopped(self):
        if self.stopped.is_set():
            raise InterruptedError(self._failure or '已停止超能强化')

    def receive(self, message):
        name = message.get('functionName')
        if name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
            self.invalidate('大厅账号登录已变化')
            return
        try:
            values = arguments(message)
            with self._condition:
                if name == 'callbackGetClientRpgUserInfo':
                    profile = PowerState.read(values)
                    if self._profile is not None and self._profile.uid != profile.uid:
                        self.invalidate('冒险账号已变化')
                        return
                    self._profile = profile
                    self._profile_revision += 1
                    if self._pending == name:
                        self._reply = profile, self._profile_revision
                elif name == 'onChangeRpgBeanPropertyValue' and values and values[0] in PROFILE_FIELDS:
                    self._profile_revision += 1
                elif (self._pending == name == 'onUpdateRpgBody' and self._reply is None
                      and len(values) == 3 and values[0] == 'lv'
                      and type(values[1]) is int and type(values[2]) is bool):
                    self._reply = values[1], values[2]
                self._condition.notify_all()
        except (TypeError, ValueError):
            return

    def mutation_context(self):
        with self._condition:
            bridge = self.bridge
            socket = bridge.master_socket
            return bridge.session, bridge.pid, socket, bridge.socket_tokens.get(socket), (
                self._profile.uid if self._profile is not None else None)

    def _attach(self):
        if self.bridge is None:
            pid = lobby_pid()
            if pid is None:
                raise PowerUnavailable('等待冒险大厅')
            self._check_stopped()
            self.bridge = AdventureBridge(self, require_unity=False)
            self.bridge.connect(pid)
            self.process_identity = self.bridge.process_identity
        bridge = self.bridge
        deadline = time.monotonic() + self.timeout
        while bridge.master_socket is None:
            self._check_stopped()
            if time.monotonic() >= deadline:
                raise TimeoutError(bridge.master_probe_status)
            bridge.probe_master(self.stopped)
            self.stopped.wait(.1)

    def _call(self, name, params, callback, *, context=None, revision=None, deadline=None):
        def before_post():
            with self._condition:
                self._check_stopped()
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError('等待超能强化状态更新超时')
                if revision is not None and revision != self._profile_revision:
                    raise SendContextChanged('强化等级或银币已变化，本次请求未发送')
                self._pending = callback
                self._reply = None
                return True

        try:
            self.bridge.send('master', name, params, self.stopped, expected_context=context,
                             before_post=before_post)
            if deadline is None:
                deadline = time.monotonic() + self.timeout
            with self._condition:
                while self._reply is None:
                    self._check_stopped()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f'等待超能强化服务器回执超时（{name}）')
                    self._condition.wait(remaining)
                self._check_stopped()
                return self._reply
        finally:
            with self._condition:
                self._pending = self._reply = None

    def _read_profile(self, context=None, *, deadline=None):
        return self._call('getClientRpgUserInfo', [], 'callbackGetClientRpgUserInfo',
                          context=context, deadline=deadline)

    def reconcile(self, pending):
        """Check an earlier write on a separately verified replacement lobby."""
        self._check_stopped()
        self._attach()
        with self.bridge.lock:
            connection = self.mutation_context()[:4]
            if self.process_identity is None or any(value is None for value in connection):
                raise RuntimeError('无法确认新游戏大厅进程身份')
        after, _ = self._read_profile()
        with self.bridge.lock:
            if (self.mutation_context() != (*connection, after.uid)
                    or not pending.confirms(after, after_relogin=True)):
                raise PowerUncertain('新大厅资料无法确认上次强化扣款和进度', pending=pending)

    def _confirm(self, pending, context):
        deadline = time.monotonic() + self.timeout
        after, _ = self._read_profile(context, deadline=deadline)
        if after == pending.before and deadline - time.monotonic() > PROFILE_REFRESH_DELAY:
            self.stopped.wait(PROFILE_REFRESH_DELAY)
            self._check_stopped()
            if time.monotonic() < deadline:
                after, _ = self._read_profile(context, deadline=deadline)
        with self.bridge.lock:
            if self.mutation_context() != context:
                raise RuntimeError('大厅账号连接已变化')
        if not pending.confirms(after):
            raise RuntimeError('银币扣减或强化进度与本次请求不一致')
        return PowerResult(pending.before, after, pending.critical)

    def run_one(self):
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError('超能强化正在执行')
        try:
            if self._uncertain:
                raise PowerUncertain('上次超能强化结果待确认，未重复发送')
            self._check_stopped()
            self._attach()
            bridge = self.bridge
            with bridge.lock:
                connection = self.mutation_context()[:4]
                if any(value is None for value in connection):
                    raise PowerUnavailable('等待冒险大厅账号连接')
            before, revision = self._read_profile()
            with bridge.lock:
                context = self.mutation_context()
                if context[:4] != connection or context[-1] != before.uid:
                    raise SendContextChanged('大厅账号连接已变化，本次请求未发送')
            cost = before.cost()
            try:
                code, critical = self._call('updateRpgBody', ['lv'], 'onUpdateRpgBody',
                                            context=context, revision=revision)
            except SendContextChanged:
                raise  # The bridge confirmed the write was not sent.
            except Exception as exc:
                raise self._mark_uncertain(exc, PendingPower(before, cost, None)) from exc
            if code != 1:
                raise PowerRefused(f'服务器拒绝超能强化（返回码 {code}）')
            pending = PendingPower(before, cost, critical)
            try:
                return self._confirm(pending, context)
            except Exception as exc:
                raise self._mark_uncertain(exc, pending) from exc
        finally:
            self._run_lock.release()

    def _mark_uncertain(self, exc, pending):
        self._uncertain = True
        return PowerUncertain(f'{exc}。本次超能强化结果待确认，未重复发送', pending=pending)
