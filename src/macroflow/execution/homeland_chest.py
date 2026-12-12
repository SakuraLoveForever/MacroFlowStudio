"""Chest protocol and fixed five-slot material selection, verified from client bytecode."""
import time

from .adventure_bridge import SendContextChanged
from .homeland import HomelandClient, integer
from .adventure_protocol import arguments, encode_rpc
from .warehouse_protocol import WarehouseInventory, instance_id

MATERIALS = (
    {'tid': 7184, 'name': '宝石 Lv.1', 'score': 10},
    {'tid': 7185, 'name': '宝石 Lv.2', 'score': 20},
    {'tid': 7186, 'name': '宝石 Lv.3', 'score': 60},
    {'tid': 6498, 'name': '材料 Lv.1', 'score': 5},
    {'tid': 6499, 'name': '材料 Lv.2', 'score': 10},
    {'tid': 6500, 'name': '材料 Lv.3', 'score': 30},
    {'tid': 6501, 'name': '材料 Lv.4', 'score': 60},
)
MATERIAL_IDS = frozenset(row['tid'] for row in MATERIALS)
CHEST_DURATION_MS = 86400000


class MaterialShortage(ValueError):
    """Configured materials are valid but currently insufficient."""


class ChestStatePending(RuntimeError):
    """The current box and cooldown still need a coherent refresh."""


def validate_slots(slots):
    if not isinstance(slots, (list, tuple)) or len(slots) != 5:
        raise ValueError('宝箱需要保存五个材料槽')
    if not any(value is not None for value in slots):
        raise ValueError('请至少选择一个宝箱材料')
    if any(value is not None and (type(value) is not int or value not in MATERIAL_IDS) for value in slots):
        raise ValueError('宝箱材料无效')
    return list(slots)


def resolve_slots(slots, items):
    slots = validate_slots(slots)
    available = {}
    for raw in items:
        if raw.get('type') != 3 or raw.get('tid') not in MATERIAL_IDS:
            continue
        key = instance_id(raw['id'])
        amount = integer(raw['amount'])
        available.setdefault(raw['tid'], []).append([key, amount])
    result = []
    for tid in slots:
        if tid is None:
            continue
        candidates = available.get(tid, [])
        row = next((row for row in candidates if row[1] > 0), None)
        if row is None:
            name = next(row['name'] for row in MATERIALS if row['tid'] == tid)
            raise MaterialShortage(f'宝箱材料不足（{name}），等待补充，未替换材料')
        result.append(row[0])
        row[1] -= 1
    return result


class HomelandChestClient(HomelandClient):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.box_id = None
        self.inventory = WarehouseInventory()
        self.chest_cooldown_sequence = 0
        self.unknown_pid = None
        self.sequences['inventory_account'] = 0
        self._inventory_context = None

    def invalidate(self, reason, **kwargs):
        with self.condition:
            pending = self.pending
            super().invalidate(reason, **kwargs)
            if pending is not None:
                self.unknown_pid = pending.get('pid')
            self.box_id = None
            self._inventory_context = None
        if hasattr(self, 'inventory'):
            self.inventory.invalidate(reason)

    def _master_identity(self):
        bridge = self.bridge
        if bridge is None or bridge.session is None or bridge.master_socket is None:
            return None
        socket = bridge.master_socket
        return self.generation, bridge.session, bridge.pid, socket, bridge.socket_tokens.get(socket)

    def mutation_context(self):
        with self.condition:
            context = self._inventory_context
            return context if context is not None and context[1] == self._master_identity() else None

    def refresh_inventory_account(self):
        self._request('getClientRpgUserInfo', [], sequence='inventory_account')

    def receive(self, message):
        name = message.get('functionName')
        super().receive(message)
        self.inventory.receive(message)
        with self.condition:
            try:
                if name == 'callbackGetClientRpgUserInfo':
                    try:
                        uid = integer(arguments(message)[0]['rpgBean']['uid'], 1)
                    except (ValueError, TypeError, KeyError, IndexError):
                        self._inventory_context = None
                    else:
                        identity = self._master_identity()
                        self._inventory_context = (uid, identity) if identity is not None else None
                    self.sequences['inventory_account'] += 1
                elif name == 'callbackGetHomelandBuildData':
                    self.box_id = integer(arguments(message)[0]['boxId'])
                elif name == 'onGameCoolDownChanged' and arguments(message)[0] == 5:
                    self.chest_cooldown_sequence += 1
                elif name == 'callbackAcquireHomelandBox':
                    values = arguments(message)
                    if len(values) != 2 or not isinstance(values[1], (list, tuple)):
                        raise ValueError('宝箱领取响应无效')
                    code = integer(values[0])
                    if self.pending is not None and self.pending['callback'] == name:
                        self.pending['code'] = code
            except (ValueError, TypeError, KeyError, IndexError) as exc:
                self.invalidate(f'宝箱响应无效：{exc}')
            self.condition.notify_all()

    def refresh(self):
        bridge = self.bridge
        if self.unknown and bridge is not None and bridge.pid == self.unknown_pid:
            raise RuntimeError('上次宝箱请求结果不明，请重启游戏大厅后刷新，未重发')
        super().refresh()
        if not self.unknown:
            self.unknown_pid = None

    def chest_schedule(self):
        """Return the authoritative cycle identity and its local deadline."""
        with self.condition:
            if not self.ready or self.box_id is None:
                raise ChestStatePending('等待同步宝箱建设状态')
            bean = self.cooldowns.get(5)
            if bool(self.box_id) != (bean is not None):
                raise ChestStatePending('等待同步宝箱与冷却状态')
            if self.box_id == 0:
                return None, None
            started = bean['dateline']
            due = self.server_at + (started + CHEST_DURATION_MS - self.server_ms) / 1000
            return (self.box_id, started), due

    def chest_due_at(self):
        return self.chest_schedule()[1]

    def _chest_request(self, name, values, *, context=None, before_post=None, post_scope=None):
        encode_rpc(name, values)
        with self.rpc_lock:
            bridge = self.bridge
            if bridge is None or bridge.session is None or bridge.master_socket is None:
                raise RuntimeError('尚未识别游戏大厅账号连接')
            with self.condition:
                if self.stopped.is_set():
                    raise InterruptedError('已停止宝箱探索')
                if self.unknown:
                    raise RuntimeError('上次宝箱请求结果不明，请重新连接大厅后刷新')
                generation = self.generation
                build_sequence = self.sequences['build']
                cooldown_sequence = self.chest_cooldown_sequence
                previous_cooldown = self.sequences['cooldown']
                pending = {'callback': 'callbackAcquireHomelandBox' if name == 'onGameCoolDownCompleted' else 'searchHomelandBox',
                           'code': None, 'session': bridge.session, 'pid': bridge.pid}
                self.pending = pending
            posted = False
            try:
                sent = bridge.send('master', name, values, self.stopped, expected_context=context,
                                   before_post=before_post, post_scope=post_scope)
                if sent is False:
                    raise SendContextChanged('材料库存已变化，本次宝箱探索尚未发送')
                posted = True
                # A start has no dedicated acknowledgment. Query authoritative state
                # after sending; read-only queries do not repeat material consumption.
                if name == 'searchHomelandBox':
                    bridge.send('master', 'getHomelandBuildData', [], self.stopped)
                    bridge.send('master', 'getGameCoolDownInfo', [], self.stopped)
                deadline = time.monotonic() + self.timeout
                with self.condition:
                    while True:
                        if self.stopped.is_set() or generation != self.generation:
                            raise InterruptedError('宝箱连接或运行状态已改变，在途请求未重发')
                        if name == 'searchHomelandBox':
                            if (self.sequences['build'] > build_sequence and self.box_id
                                    and (self.chest_cooldown_sequence > cooldown_sequence or self.sequences['cooldown'] > previous_cooldown)
                                    and self.cooldowns.get(5)):
                                pending['code'] = 1
                        if pending['code'] is not None:
                            if pending['code'] != 1:
                                raise ValueError(f'服务器拒绝领取宝箱，错误码 {pending["code"]}')
                            return
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError('等待宝箱确认超时，结果不明，未重发')
                        self.condition.wait(min(.05, remaining))
            except Exception as exc:
                with self.condition:
                    if not posted and isinstance(exc, SendContextChanged):
                        self.unknown = False
                        self.unknown_session = self.unknown_pid = None
                    elif pending['code'] is None:
                        self.unknown = True
                        self.unknown_session = pending['session']
                        self.unknown_pid = pending['pid']
                raise
            finally:
                with self.condition:
                    self.pending = None

    def search_chest(self, storage_ids, *, context=None, before_post=None, post_scope=None):
        if self.chest_due_at() is not None:
            raise RuntimeError('宝箱仍在探索或等待领取')
        return self._chest_request('searchHomelandBox', [storage_ids], context=context,
                                   before_post=before_post, post_scope=post_scope)

    def claim_chest(self):
        cycle, due = self.chest_schedule()
        if due is None or self.clock() < due:
            raise RuntimeError('宝箱尚未到领取时间')
        self._chest_request('onGameCoolDownCompleted', [2])
        return cycle
