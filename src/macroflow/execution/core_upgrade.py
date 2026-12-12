"""Internal AIR workshop core upgrader, driven by confirmed login inventory."""
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import threading
import time
from types import MappingProxyType

from .adventure_bridge import AdventureBridge, SendContextChanged
from .adventure_protocol import arguments
from .core_upgrade_catalog import CORE_LEVELS, FRAGMENTS
from .warehouse_protocol import instance_id

CORE_TYPES = {1: '生命核心', 2: '护盾核心', 3: '生命回复核心', 4: '护盾回复核心'}
PROTECTED_FRAGMENTS = MappingProxyType({
    7211: '通用进阶碎片Lv2',
    7213: '黄金武器进阶碎片',
    5079: '黄金武器碎片',
})
REFUSALS = {-1: '缺少道具', -2: '核心已满级', -3: '冒险等级不足'}


@dataclass(frozen=True)
class CoreState:
    level: int
    reconstruction_level: int
    exp: int

    @classmethod
    def read(cls, bean):
        fields = tuple(bean.get(key) for key in ('coreLv', 'reconstructLv', 'reconstructExp'))
        if any(type(value) is not int or value < 0 for value in fields):
            raise ValueError('核心状态数值无效')
        return cls(*fields)


@dataclass(frozen=True)
class UpgradePlan:
    core_id: int
    instance: str
    tid: int
    available: int
    count: int


@dataclass(frozen=True)
class UpgradeResult:
    plan: UpgradePlan
    before: CoreState
    after: CoreState


def _fragment_priority(row):
    tid = row['tid']
    if (row['type'] != 3 or tid in PROTECTED_FRAGMENTS or tid not in FRAGMENTS
            or row['amount'] <= 0 or row.get('expiredTime', 0) != 0):
        return None
    grade, exp = FRAGMENTS[tid]
    return grade, exp, tid, row['id']


def plan_upgrade(core_type, adventure_level, cores, items):
    """Pick the first available tier and the lowest-grade eligible fragment."""
    if type(core_type) is not int or core_type not in CORE_TYPES:
        raise ValueError('核心类型无效')
    candidates = ((priority, row) for row in items if (priority := _fragment_priority(row)) is not None)
    pick = min(candidates, key=lambda candidate: candidate[0], default=None)
    if pick is None:
        return None
    (_, fragment_exp, tid, instance), row = pick
    for core_id in range((core_type - 1) * 10 + 1, (core_type - 1) * 10 + 6):
        before = cores.get(core_id)
        if before is None:
            continue  # The client only lists core beans supplied by the server.
        levels = CORE_LEVELS[core_id]
        if before.level >= len(levels):
            raise ValueError('当前核心等级超出已知客户端配置')
        required_level, cap_exp = levels[before.level]
        if adventure_level < required_level or cap_exp <= before.exp:
            continue
        count = min(row['amount'], (cap_exp - before.exp + fragment_exp - 1) // fragment_exp)
        return UpgradePlan(core_id, instance, tid, row['amount'], count)
    return None


class _UpgradeRefused(RuntimeError):
    pass


class _WarehouseUpgradeState:
    def __init__(self):
        self.run_lock = threading.Lock()
        self.uncertain_login = None
        self.retiring_bridge = None


def _warehouse_upgrade_state(inventory):
    # Multiple callers can wrap the same authenticated warehouse. Its inventory
    # owns both the run lock and the unresolved result until a fresh login.
    with inventory.condition:
        state = getattr(inventory, '_core_upgrade_state', None)
        if state is None:
            state = inventory._core_upgrade_state = _WarehouseUpgradeState()
        return state


class CoreUpgradeClient:
    """Run one session at a time and require both a core receipt and stock deduction."""

    def __init__(self, warehouse, *, timeout=15):
        self.warehouse = warehouse
        self.timeout = timeout
        self.bridge = None
        self.stopped = threading.Event()
        self._condition = threading.Condition()
        self._pending = None
        self._reply = None
        self._failure = ''

    def stop(self):
        self.stopped.set()

    def invalidate(self, reason, *, preserve_account=False):
        if not preserve_account:
            self._failure = reason
            self.stop()

    def receive(self, message):
        with self._condition:
            if self._pending is None or message.get('functionName') != self._pending[0]:
                return
            try:
                values = arguments(message)
            except ValueError:
                return
            expected_id = self._pending[1]
            if expected_id is not None and values and values[0] == 1:
                bean = values[1] if len(values) == 2 else None
                if (not isinstance(bean, Mapping) or type(bean.get('coreId')) is not int
                        or bean['coreId'] != expected_id):
                    return
            if self._reply is None:
                self._reply = values
                self._condition.notify_all()

    @contextmanager
    def _stock_lock(self):
        with self.warehouse.bridge.lock, self.warehouse.inventory.condition:
            yield

    def _login(self):
        inv, source = self.warehouse.inventory, self.warehouse.bridge
        if (source.session is None or source.socket is None or not source._socket_verified
                or not inv.ready or not inv.live or inv.account_uid is None or not inv.login_stamp):
            raise RuntimeError('等待本次大厅登录的实时仓库，缓存不能用于核心升级')
        return source.session, source.pid, source.socket, inv.account_uid, inv.revision

    def login_context(self):
        """Bind an explicit start to the authenticated login active at that time."""
        with self._stock_lock():
            return self._login()

    def _context(self):
        bridge = self.bridge
        login = self._login()
        token = bridge.socket_tokens.get(bridge.master_socket)
        if bridge.session is None or token is None or (bridge.pid, bridge.master_socket) != login[1:3]:
            raise RuntimeError('核心状态与仓库未绑定到同一游戏账号连接')
        return bridge.session, token, login

    def _check(self, context):
        if self._context() != context:
            raise SendContextChanged('大厅连接或实时库存已变化，已停止核心升级')

    def _cancelled(self):
        if self.stopped.is_set():
            raise InterruptedError(self._failure or '已停止核心升级')

    def _call(self, name, params, callback, *, core_id=None, validate=None):
        def before_post():
            if validate is not None:
                validate()
            with self._condition:
                self._pending = callback, core_id
                self._reply = None
            return True

        try:
            self.bridge.send('master', name, params, self.stopped, before_post=before_post,
                             post_scope=self._stock_lock() if validate is not None else None)
            deadline = time.monotonic() + self.timeout
            with self._condition:
                while self._reply is None:
                    self._cancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f'等待服务器回执超时（{name}）')
                    self._condition.wait(min(.1, remaining))
                return self._reply
        finally:
            with self._condition:
                self._pending = self._reply = None

    def _read_cores(self, context):
        reply = self._call('getRpgCoreSystemInfo', [], 'callbackGetRpgCoreSystemInfo',
                           validate=lambda: self._check(context))
        if len(reply) != 1 or not isinstance(reply[0], Mapping):
            raise ValueError('核心列表回执无效')
        cores = {}
        for key, bean in reply[0].items():
            if not isinstance(bean, Mapping) or type(bean.get('coreId')) is not int or key != str(bean['coreId']):
                raise ValueError('核心列表回执包含无效条目')
            cores[bean['coreId']] = CoreState.read(bean)
        return cores

    def _await_stock(self, context, plan):
        inv = self.warehouse.inventory
        deadline = time.monotonic() + self.timeout
        while True:
            with self.bridge.lock, self._stock_lock():
                self._check(context)
                row = inv.items.get(plan.instance)
                amount = 0 if row is None else row['amount']
                if row is not None and (row['type'], row['tid']) != (3, plan.tid):
                    raise RuntimeError('材料实例已变化')
                if amount == plan.available - plan.count:
                    return
                if amount != plan.available:
                    raise RuntimeError('实际材料扣减与本次升级不一致')
            self._cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('等待实时材料扣减超时')
            self.stopped.wait(min(.1, remaining))

    def _upgrade(self, context, plan, before, state):
        inv = self.warehouse.inventory
        armed = False
        received = False

        def validate():
            nonlocal armed
            self._check(context)
            row = inv.items.get(plan.instance)
            if (inv.busy or row is None or row['id'] != plan.instance or row['tid'] != plan.tid
                    or row['amount'] != plan.available or not 0 < plan.count <= row['amount']
                    or _fragment_priority(row) is None):
                raise SendContextChanged('材料实时库存已变化或材料不可用于升级，本次请求未发送')
            armed = True

        try:
            reply = self._call('strengthCoreLv', [plan.core_id, plan.instance, plan.count],
                               'callbackStrengthCoreLv', core_id=plan.core_id, validate=validate)
            received = True
            code = reply[0] if reply and type(reply[0]) is int else None
            if code in REFUSALS:
                raise _UpgradeRefused(f'服务器拒绝升级：{REFUSALS[code]}')
            if code != 1:
                raise ValueError('核心升级回执无效')
            after = CoreState.read(reply[1])
            if not (before.level <= after.level < len(CORE_LEVELS[plan.core_id])
                    and (after.level > before.level or after.exp > before.exp)):
                raise ValueError('核心状态未确认升级进度')
            self._await_stock(context, plan)
            return UpgradeResult(plan, before, after)
        except _UpgradeRefused:
            raise
        except Exception as exc:
            if not armed or (isinstance(exc, SendContextChanged) and not received):
                raise
            state.uncertain_login = context[-1]
            raise RuntimeError(f'{exc}。本次升级结果待确认，重新同步实时仓库前不会继续升级') from exc

    def run(self, core_type, *, expected_login=None, progress=lambda result: None,
            max_requests=None, count_limit=None):
        """Upgrade eligible tiers in order. Cancellation lasts for this client."""
        if type(core_type) is not int or core_type not in CORE_TYPES:
            raise ValueError('核心类型无效')
        if any(limit is not None and (type(limit) is not int or limit <= 0)
               for limit in (max_requests, count_limit)):
            raise ValueError('验证请求上限无效')
        state = _warehouse_upgrade_state(self.warehouse.inventory)
        if not state.run_lock.acquire(blocking=False):
            raise RuntimeError('核心升级正在执行')
        try:
            self._cancelled()
            with self._stock_lock():
                login = self._login()
                if expected_login is not None and login != expected_login:
                    raise SendContextChanged('大厅登录已变化，请重新开始核心升级')
                if login == state.uncertain_login:
                    raise RuntimeError('上次升级结果待确认，请重新登录以同步实时仓库')
                state.uncertain_login = None
            if state.retiring_bridge is not None:
                state.retiring_bridge.close()
                state.retiring_bridge = None
            bridge = self.bridge = AdventureBridge(self, require_unity=False)
            try:
                self._cancelled()
                bridge.connect(login[1])
                deadline = time.monotonic() + self.timeout
                while bridge.master_socket is None:
                    self._cancelled()
                    if time.monotonic() >= deadline:
                        raise TimeoutError(bridge.master_probe_status)
                    bridge.probe_master(self.stopped)
                    self.stopped.wait(.1)
                profile_reply = self._call('getClientRpgUserInfo', [], 'callbackGetClientRpgUserInfo')
                profile = profile_reply[0].get('rpgBean') if len(profile_reply) == 1 and isinstance(profile_reply[0], Mapping) else None
                if not isinstance(profile, Mapping) or type(profile.get('lv')) is not int or profile['lv'] < 1:
                    raise ValueError('冒险资料回执无效')
                with bridge.lock, self._stock_lock():
                    context = self._context()
                    if context[-1] != login or instance_id(profile.get('uid')) != str(login[3]):
                        raise SendContextChanged('冒险账号与实时仓库不一致')
                cores = self._read_cores(context)
                completed = 0
                while max_requests is None or completed < max_requests:
                    self._cancelled()
                    with bridge.lock, self._stock_lock():
                        self._check(context)
                        plan = plan_upgrade(core_type, profile['lv'], cores, self.warehouse.inventory.items.values())
                    if plan is None:
                        break
                    if count_limit is not None and plan.count > count_limit:
                        plan = UpgradePlan(plan.core_id, plan.instance, plan.tid, plan.available, count_limit)
                    result = self._upgrade(context, plan, cores[plan.core_id], state)
                    cores[plan.core_id] = result.after
                    completed += 1
                    progress(result)
                return completed
            finally:
                state.retiring_bridge = bridge
                bridge.close()
                state.retiring_bridge = None
        finally:
            state.run_lock.release()
