"""Preview and apply a batch of role equipment on the authenticated lobby."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
import json
import threading
import time
from types import MappingProxyType

from macroflow.execution.warehouse_protocol import arguments, instance_id
from macroflow.services.background_diagnostics import report_background_failure


SLOTS = {
    'wing_property': '属性翅膀',
    'back': '背部挂饰',
    'feet': '脚部挂饰',
    'wing_appearance': '翅膀外观',
    'head': '头部挂饰',
    'waist': '腰部挂饰',
}
PRESET_NAME = '迷窟探宝'
PRESET = MappingProxyType({'wing_property': 221, 'back': 1100, 'feet': 30058})
SLOT_POSITIONS = {'head': 1, 'back': 2, 'waist': 3, 'wing_property': 4, 'wing_appearance': 4, 'feet': 6}
PART_SLOTS = {1: 'head', 2: 'back', 3: 'waist', 4: 'wing_appearance', 6: 'feet'}
CATALOG_PATH = Path(__file__).parents[1] / 'execution' / 'role_outfit_catalog.json'
LOGIN_MESSAGES = {'callBackGetUserDataByLogin', 'callBackLoginSuccess'}
WAITING_FOR_ROLES = '请在 MacroFlow Studio 运行时重新登录，以同步当前账号的角色装备'
UNCERTAIN = '未收到匹配回执，等待角色数据重新同步'


@dataclass(frozen=True, slots=True)
class _Equipped:
    instance: str
    tid: int | None


@dataclass(frozen=True, slots=True)
class _Change:
    role_id: int
    slot: str
    tid: int
    instance: str
    current: _Equipped | None

    @property
    def wing(self):
        return self.slot == 'wing_property'

    @property
    def facade(self):
        return self.tid if self.slot == 'wing_appearance' else 0


@dataclass(frozen=True, slots=True)
class OutfitPreview:
    selection: Mapping
    rows: tuple
    counts: Mapping
    role_count: int
    reason: str
    _revision: int
    _changes: tuple[_Change, ...]


def _id(value):
    try:
        return instance_id(value)
    except ValueError:
        return None


def _role_id(value):
    parsed = _id(value)
    return int(parsed) if parsed is not None and int(parsed) < 2**28 else None


def _numbered_rows(value) -> Iterator:
    if isinstance(value, Mapping):
        return iter(value.items())
    if isinstance(value, (list, tuple)):
        return iter(enumerate(value))
    raise ValueError('角色装备数据格式无效')


def _optional_id(value):
    if value in (None, 0, '0') and not isinstance(value, bool):
        return None
    result = _id(value)
    if result is None:
        raise ValueError('装备实例编号无效')
    return result


class RoleOutfitService:
    def __init__(self, warehouse, *, receipt_timeout=5.0, send_interval=.65):
        self.warehouse = warehouse
        self.inventory = warehouse.inventory
        self.condition = self.inventory.condition
        self.stop_event = threading.Event()
        self.worker = None
        self._running = False
        self._role_revision = None
        self._roles = {}
        self._result = None
        self._result_account = None
        self._waiting = None
        self._waiting_code = None
        self._uncertain = {}
        self._state_error = ''
        self.receipt_timeout = receipt_timeout
        self.send_interval = send_interval
        self.catalog_error = ''
        try:
            catalog = json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
            self._items = {int(tid): row for tid, row in catalog['items'].items()}
            self._catalog_roles = {int(rid): row for rid, row in catalog['roles'].items()}
            self._compatibility = [{int(pos): frozenset(ids) for pos, ids in group.items()}
                                   for group in catalog['compatibility']]
        except (OSError, ValueError, KeyError, TypeError):
            self._items, self._catalog_roles, self._compatibility = {}, {}, []
            self.catalog_error = '角色装备目录不可用'

    def observe(self, message):
        """Receive the existing warehouse bridge's authenticated role messages."""
        name = message.get('functionName')
        if name not in LOGIN_MESSAGES | {
            'onUpdateRootAvatarData', 'onGroupRootAvatarChanged', 'callbackEquipPropertyWing',
            'callBackEquipRootAvatarInfo', 'callbackUnEquipPropertyWing', 'callBackUnEquipRootAvatarInfo',
        }:
            return
        with self.condition:
            try:
                values = arguments(message)
                if name in LOGIN_MESSAGES:
                    if values and isinstance(values[0], Mapping):
                        self._load_roles(values[0])
                elif self._ready():
                    if name in ('onUpdateRootAvatarData', 'onGroupRootAvatarChanged'):
                        self._observe_role(values)
                    elif name in ('callbackUnEquipPropertyWing', 'callBackUnEquipRootAvatarInfo'):
                        self._observe_removed(name, values)
                    else:
                        self._observe_equipped(name, values)
            except (ValueError, KeyError, TypeError):
                # Keep malformed role state from falling through to warehouse invalidation.
                self._role_revision = None
                self._state_error = '角色装备数据异常，请在软件运行时重新登录大厅'
            self.condition.notify_all()

    def _load_roles(self, user):
        # A role snapshot is usable only alongside the full warehouse login on the same socket.
        roles = user.get('rootAvatarDataHashMap')
        self._roles = {}
        self._role_revision = None
        self._state_error = ''
        if self.inventory.account_uid != self._result_account:
            self._result = None
            self._uncertain.clear()
        if not self.inventory.live or _id(user.get('userId')) != _id(self.inventory.account_uid):
            return
        if roles is None:
            return
        for raw_id, values in _numbered_rows(roles):
            if values is None:
                continue
            if not isinstance(values, Mapping):
                raise ValueError('角色记录无效')
            role_id = _role_id(values.get('rootAvatarId', raw_id))
            if role_id is None or (isinstance(roles, Mapping) and role_id != _role_id(raw_id)):
                raise ValueError('角色编号不匹配')
            if self._permanent(values):
                if role_id in self._roles:
                    raise ValueError('角色编号重复')
                self._roles[role_id] = self._read_equipment(values)
        self._role_revision = self.inventory.revision
        self._reconcile(fresh_login=True)

    def _read_equipment(self, values):
        result = {}
        wing_id = _optional_id(values.get('propertyWingStorageId'))
        if wing_id is not None:
            result['wing_property'] = _Equipped(wing_id, self._stock_tid(wing_id))
        parts = values.get('avatarPartDataMap')
        if parts is None:
            return result
        facade = _role_id(values.get('facadePartId'))
        for raw_position, item in _numbered_rows(parts):
            slot = PART_SLOTS.get(_role_id(raw_position))
            if item is None:
                continue
            if not isinstance(item, Mapping):
                raise ValueError('挂饰记录无效')
            if slot is None:
                continue
            key = _optional_id(item.get('avatarPartStorageId'))
            if key is not None:
                tid = _role_id(item.get('avatarPartId')) or self._stock_tid(key)
                result[slot] = _Equipped(key, (facade or tid) if slot == 'wing_appearance' else tid)
        return result

    @staticmethod
    def _permanent(values):
        expiry = values.get('expiredTime')
        if type(expiry) not in (int, float) or not 0 <= expiry < 2**53:
            raise ValueError('角色有效期无法判断')
        return expiry == 0

    def _observe_role(self, values):
        if not values or not isinstance(row := values[-1], Mapping):
            return
        role_id = _role_id(row.get('rootAvatarId'))
        if role_id is None:
            return
        if self._permanent(row):
            self._roles[role_id] = self._read_equipment(row)
            self._reconcile(role_id=role_id)
        else:
            self._roles.pop(role_id, None)

    def _observe_equipped(self, name, values):
        wing = name == 'callbackEquipPropertyWing'
        if len(values) != (3 if wing else 4):
            return
        code, raw_role, raw_instance = values[:3]
        role_id = _role_id(raw_role)
        key = _id(raw_instance)
        if type(code) is not int or key is None or role_id not in self._roles:
            return
        tid = self._stock_tid(key)
        item = self._items.get(tid)
        facade = 0 if wing else values[3]
        if type(facade) is not int:
            return
        if (pending := self._waiting) is not None and (
                role_id, key, wing, facade) == (pending.role_id, pending.instance, pending.wing, pending.facade):
            if self._waiting_code != 1:
                self._waiting_code = code
            tid, slot = pending.tid, pending.slot
        elif wing:
            slot = 'wing_property'
        elif item is not None and item['position'] in PART_SLOTS:
            slot = PART_SLOTS[item['position']]
            if slot == 'wing_appearance' and facade > 0:
                tid = facade
        else:
            return
        if code == 1:
            self._roles[role_id][slot] = _Equipped(key, tid)
            self._reconcile(role_id=role_id, slot=slot)
        else:
            uncertain = self._uncertain.get((role_id, slot))
            if uncertain is not None and (key, facade) == (uncertain.instance, uncertain.facade):
                self._resolve(uncertain, 'rejected', f'服务端拒绝（{code}）')

    def _observe_removed(self, name, values):
        if len(values) != (3 if name == 'callbackUnEquipPropertyWing' else 4) or values[0] != 1:
            return
        key = _id(values[2])
        role_ids = [values[1]] if name == 'callbackUnEquipPropertyWing' else values[1]
        if key is None or not isinstance(role_ids, (list, tuple)):
            return
        slots = ('wing_property',) if name == 'callbackUnEquipPropertyWing' else tuple(PART_SLOTS.values())
        for raw_id in role_ids:
            equipment = self._roles.get(_role_id(raw_id), {})
            for slot in slots:
                if (current := equipment.get(slot)) is not None and current.instance == key:
                    equipment.pop(slot)

    def _stock_tid(self, key):
        item = self.inventory.items.get(key)
        return item['tid'] if item is not None and item['type'] == 16 else None

    def _ready(self):
        return (not self.catalog_error and self.warehouse.bridge.outfit_authorized
                and self.inventory.live and self.inventory.account_uid is not None
                and self._role_revision == self.inventory.revision)

    def _connected(self):
        bridge = self.warehouse.bridge
        return bridge.session is not None and bridge.socket is not None

    def _stock(self):
        stock = {}
        now = time.time() * 1000
        for key, row in self.inventory.items.items():
            expiry = row.get('expiredTime')
            if (row['type'] == 16 and row['tid'] in self._items and row['amount'] > 0
                    and (expiry == 0 or expiry is not None and expiry > now)):
                stock.setdefault(row['tid'], []).append(key)
        return stock

    def _available(self, slot, tid, stock, role_parts=None):
        item = self._items.get(tid)
        if item is None or item['position'] != SLOT_POSITIONS[slot]:
            return None
        if role_parts is not None and tid not in role_parts:
            return None
        candidates = item.get('appearance_sources', ()) if slot == 'wing_appearance' else [tid]
        for candidate in candidates:
            if candidate in stock and (role_parts is None or candidate in role_parts):
                return stock[candidate][0]
        return None

    def _item_name(self, tid):
        return self._items[tid]['name'] if tid in self._items else f'装备 {tid}'

    def snapshot(self):
        with self.condition:
            connected = self._connected()
            ready = connected and self._ready()
            stock = self._stock() if ready else {}
            options = {slot: [
                {'tid': tid, 'name': item['name']} for tid, item in self._items.items()
                if self._available(slot, tid, stock) is not None
            ] for slot in SLOTS}
            result = None
            if self._result is not None and self._result_account == self.inventory.account_uid:
                result = {**self._result, 'selection': dict(self._result['selection']),
                          'rows': [dict(row) for row in self._result['rows']]}
            return {'connected': connected, 'ready': ready, 'reason': self._reason(),
                    'running': self._running, 'options': options, 'result': result}

    def _reason(self):
        if self.catalog_error:
            return self.catalog_error
        if not self._connected():
            return '等待游戏大厅连接'
        if not self._ready():
            return self._state_error or WAITING_FOR_ROLES
        return '仓库与角色已同步'

    def preview(self, selection):
        selected = dict(selection)
        if any(slot not in SLOTS or type(tid) is not int for slot, tid in selected.items()):
            raise ValueError('装备选择无效')
        with self.condition:
            counts = dict.fromkeys(selected, 0)
            rows, changes = [], []
            reason = ''
            if not self._connected() or not self._ready():
                reason = self._reason()
            if not reason and selected:
                stock = self._stock()
                missing = [SLOTS[slot] for slot, tid in selected.items() if self._available(slot, tid, stock) is None]
                if missing:
                    reason = '仓库中缺少可用装备：' + '、'.join(missing)
                for role_id, equipment in sorted(self._roles.items()):
                    meta = self._catalog_roles.get(role_id)
                    if meta is None:
                        continue  # The game version does not identify this role in the local catalog.
                    compatible = self._compatibility[meta['compatibility']]
                    for slot in SLOTS:
                        if slot not in selected:
                            continue
                        position = SLOT_POSITIONS[slot]
                        tid = selected[slot]
                        available = self._available(slot, tid, stock, compatible.get(position, ()))
                        current = equipment.get(slot)
                        status, detail = 'unsupported', '该角色不支持所选装备'
                        if available is not None:
                            counts[slot] += 1
                            if current is not None and current.tid == tid:
                                status, detail = 'already', '已穿目标装备'
                            elif (role_id, slot) in self._uncertain:
                                status, detail = 'unknown', UNCERTAIN
                            else:
                                status, detail = 'queued', '替换现有装备' if current else '装备到空部位'
                                changes.append(_Change(role_id, slot, tid, available, current))
                        rows.append(MappingProxyType({'role_id': role_id, 'role_name': meta['name'],
                            'slot': slot, 'tid': tid, 'item_name': self._item_name(tid),
                            'current_name': (self._item_name(current.tid) if current.tid else '未知装备') if current else '',
                            'status': status, 'detail': detail}))
            return OutfitPreview(MappingProxyType(selected), tuple(rows), MappingProxyType(counts),
                                 len({change.role_id for change in changes}), reason,
                                 self.inventory.revision, tuple(changes))

    def busy(self):
        with self.condition:
            return self._running

    def stop(self):
        self.stop_event.set()
        with self.condition:
            self.condition.notify_all()

    def start(self, preview):
        if not isinstance(preview, OutfitPreview):
            raise TypeError('请先生成换装预览')
        with self.warehouse._claim_lock, self.condition:
            if self.warehouse.closed or self._running or self.warehouse.busy():
                raise RuntimeError('请先停止正在运行的任务，再应用搭配')
            now = self.preview(preview.selection)
            if now.reason:
                raise RuntimeError(now.reason)
            if now != preview:
                raise RuntimeError('角色或仓库状态已变化，请重新查看换装预览')
            if not now._changes:
                raise RuntimeError('没有可应用的换装项目')
            self.stop_event.clear()
            self._running = True
            self._result_account = self.inventory.account_uid
            self._result = {'selection': dict(now.selection), 'rows': [dict(row) for row in now.rows],
                            'finished': False}
            self.worker = threading.Thread(target=self._run, args=(now,), name='MacroFlowRoleOutfit', daemon=True)
            try:
                self.worker.start()
            except Exception:
                self._running = False
                self._result = None
                raise

    def _set_row(self, change, status, detail):
        if self._result is not None:
            for row in self._result['rows']:
                if (row['role_id'], row['slot'], row['tid']) == (change.role_id, change.slot, change.tid):
                    row.update(status=status, detail=detail)
                    break

    def _resolve(self, change, status, detail):
        self._uncertain.pop((change.role_id, change.slot), None)
        self._set_row(change, status, detail)

    def _reconcile(self, *, fresh_login=False, role_id=None, slot=None):
        for change in tuple(self._uncertain.values()):
            if (role_id is not None and role_id != change.role_id) or (slot is not None and slot != change.slot):
                continue
            if self._is_equipped(change):
                self._resolve(change, 'success', '已从服务器角色数据确认')
            elif fresh_login:
                self._resolve(change, 'unchanged', '重新登录确认该装备当前未佩戴')

    def _is_equipped(self, change):
        current = self._roles.get(change.role_id, {}).get(change.slot)
        return current == _Equipped(change.instance, change.tid)

    def recheck(self):
        with self.condition:
            if not self._connected() or not self._ready():
                return self._reason()
            self._reconcile()
            if self._uncertain:
                return '仍有待核对项目，请保持软件运行并重新登录游戏大厅'
            return '本轮装备状态已核对'

    def _can_send(self, change, revision):
        if (self.stop_event.is_set() or self.warehouse.closed or self.warehouse.busy_provider() or not self._ready()
                or self.inventory.revision != revision):
            return False
        current_role = self._roles.get(change.role_id)
        if current_role is None or current_role.get(change.slot) != change.current:
            return False
        item = self.inventory.items.get(change.instance)
        if item is None or item['type'] != 16 or item['amount'] <= 0:
            return False
        expiry = item.get('expiredTime')
        if expiry is None or expiry and expiry <= time.time() * 1000:
            return False
        expected = self._items[change.tid].get('appearance_sources', ()) if change.facade else [change.tid]
        return item['tid'] in expected

    def _run(self, preview):
        try:
            for change in preview._changes:
                revision = preview._revision
                with self.condition:
                    if self.stop_event.is_set() or self.inventory.revision != revision:
                        break
                    self._waiting, self._waiting_code = change, None
                try:
                    sent = self.warehouse.bridge.send_outfit(
                        change.role_id, change.instance, wing=change.wing, facade=change.facade,
                        expected_revision=revision, before_send=lambda: self._can_send(change, revision),
                    )
                except Exception as exc:
                    with self.condition:
                        self._finish_request(change, revision)
                    if not self.stop_event.is_set():
                        report_background_failure('role_outfit', exc)
                    break
                with self.condition:
                    if sent:
                        self.condition.wait_for(lambda: self._waiting_code is not None
                            or self.inventory.revision != revision or self._is_equipped(change)
                            or not self._ready() or self.stop_event.is_set(), timeout=self.receipt_timeout)
                        self._finish_request(change, revision)
                    else:
                        self._set_row(change, 'not_sent', '账号、仓库或角色装备已变化')
                    self._waiting = None
                if self.stop_event.wait(self.send_interval):
                    break
        finally:
            with self.condition:
                self._waiting = None
                self._running = False
                if self._result is not None:
                    for row in self._result['rows']:
                        if row['status'] == 'queued':
                            row.update(status='not_sent', detail='本轮结束前未提交')
                    self._result['finished'] = True
                self.condition.notify_all()

    def _finish_request(self, change, revision):
        if self.inventory.account_uid != self._result_account:
            return
        if self._waiting_code == 1 or (self._ready() and self._is_equipped(change)):
            self._set_row(change, 'success', '服务器已确认')
        elif self._waiting_code is not None:
            self._set_row(change, 'rejected', f'服务端拒绝（{self._waiting_code}）')
        elif self._ready() and self.inventory.revision != revision:
            self._set_row(change, 'unchanged', '重新登录确认该装备当前未佩戴')
        else:
            self._uncertain[change.role_id, change.slot] = change
            self._set_row(change, 'unknown', UNCERTAIN)
