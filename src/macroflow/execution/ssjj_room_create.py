"""Internal one-shot room creation on an authenticated lobby channel."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum, auto
import re
from threading import Event
from time import monotonic

from .adventure_bridge import AdventureBridge, NativeReadReceiptTimeout, NativeSendNotSent, SendContextChanged
from .adventure_protocol import _u29, _utf8, arguments, encode_channel_entry, encode_rpc
from .adventure_rooms import room_id


_FESTIVAL_START_FAILURES = {
    -2: '请确认所有小队成员都已经准备', -3: '挑战次数不足', -4: '未达到关卡要求等级',
    -5: '关卡错误', -6: '战斗系统异常', -7: '未达到关卡战斗力要求', -8: '当前不在匹配时间段',
    -10: '匹配服务繁忙中，请过会再继续参加活动', -11: '此账号已被GM封禁',
    -12: '信誉分未能达到要求，请查看活动规则', -13: '已经达到结算条件，请重新进入大厅',
    -14: '门票不足，无法参与红包雨活动', -15: '剩余耐久不足或未激活',
    -101: '密码错误', -102: '未达到房间要求战斗力', -103: '未达到房间要求等级',
    -104: '房间仅允许好友加入', -105: '房间仅允许战队成员加入', -106: '加密房卡不足',
}


class FestivalMatchBusy(RuntimeError):
    """The server explicitly declined this attempt because matching is busy."""


def _festival_start_failure(code):
    reason = _FESTIVAL_START_FAILURES.get(code, '服务端未提供说明')
    error = FestivalMatchBusy if code == -10 else RuntimeError
    return error(f'服务器拒绝活动开局（{code}）：{reason}')


@dataclass(frozen=True)
class NormalRoomSettings:
    name: str
    password: str = field(repr=False)
    race_type: int
    scene_id: int
    limit_number: int
    sub_race_type: int = 0
    rule_type: int = 0
    rule_value: int = 0
    revive_time: int = 0
    observer: bool = False
    quick_start: bool = False
    friendly_fire_disabled: bool = False


@dataclass(frozen=True)
class RoomReceipt:
    room_id: str
    channel_id: int
    race_type: int
    scene_id: int
    password_protected: bool | None


@dataclass(frozen=True)
class StartReceipt:
    room_id: str


class NormalRoomRelease(Enum):
    PENDING = auto()
    RELEASED = auto()
    DISCONNECTED = auto()
    RECONNECTED = auto()


@dataclass(frozen=True)
class _NormalRoomContext:
    account: tuple
    target: tuple
    mutation: object
    room_generation: int
    joined_at: float


class NormalRoomLeftBeforeStart(InterruptedError):
    """The server confirmed departure from this attempt’s owned room before play."""

    def __init__(self, room, context):
        super().__init__('普通房间已离开，已停止')
        self.room = room
        self.context = context


@dataclass(frozen=True)
class AdventureRoomReceipt:
    room_id: str
    difficulty_id: int
    password_protected: bool
    multiple_id: int = 1
    camp: int | None = None


@dataclass(frozen=True)
class FestivalRoomReceipt:
    room_id: str
    festival_id: int
    difficulty_id: int


class _AdventureTeamAlreadyJoined(RuntimeError):
    """The server rejected creation because the authenticated account is already in a team."""


class FestivalTeamAlreadyJoined(RuntimeError):
    """The authenticated user must leave its prior activity team first."""


def _text(value, *, required=False):
    if (type(value) is not str or (required and not value)
            or value.strip() != value or len(value.encode('utf-8')) > 96
            or not all(character.isprintable() for character in value)):
        raise ValueError('房间名称或密码无效')


def _value(value):
    if isinstance(value, bytes):
        return value  # Already encoded typed RoomInfo.
    if value is None:
        return b'\x01'
    if type(value) is bool:
        return b'\x03' if value else b'\x02'
    if isinstance(value, str):
        return b'\x06' + _utf8(value)
    return b'\x04' + _u29(value)


def _packet(name, params):
    body = b'\x0a\x2b' + _utf8('common.net.APC') + _utf8('functionName') + _utf8('parameters')
    body += _value(name)
    body += (b'\x01' if params is None else
             b'\x09' + _u29(2 * len(params) + 1) + b'\x01' + b''.join(map(_value, params)))
    body += _utf8('isTrace') + b'\x03\x01'
    frame = (len(body) + 1).to_bytes(4, 'big') + b'\0' + body
    if len(frame) > 1024:
        raise ValueError('建房请求过长')
    return frame


def _normal_gameplay_fields(settings):
    return {
        'raceType': settings.race_type, 'subRaceType': settings.sub_race_type,
        'ruleType': settings.rule_type, 'ruleValue': settings.rule_value,
        'limitNumber': settings.limit_number, 'sceneId': settings.scene_id, 'reLiveTime': settings.revive_time,
        'observerFlag': settings.observer, 'quickStartFlag': settings.quick_start,
        'mateBoomHurtInvalid': settings.friendly_fire_disabled,
    }


def _normal_settings_fields(settings):
    return {'roomName': settings.name, 'password': settings.password, **_normal_gameplay_fields(settings)}


def _normal_room_differences(room, fields, *, partial=False):
    return [name for name, value in fields.items() if (not partial or name in room)
            and (type(room.get(name)) is not type(value) or room[name] != value)]


def _normal_create_packet(settings):
    _text(settings.name, required=True)
    if len(settings.name) > 12 or type(settings.password) is not str or not re.fullmatch(
            r'[a-z0-9 ]{0,6}', settings.password) or settings.password.strip() != settings.password:
        raise ValueError('普通房间名称或密码无效')
    numbers = (settings.race_type, settings.scene_id, settings.limit_number, settings.sub_race_type,
               settings.rule_type, settings.rule_value, settings.revive_time)
    if (any(type(number) is not int or not 0 <= number < 2**28 for number in numbers)
            or not all(numbers[:3])):
        raise ValueError('普通房间模式、地图或规则参数无效')
    if any(type(flag) is not bool for flag in (settings.observer, settings.quick_start,
                                               settings.friendly_fire_disabled)):
        raise ValueError('普通房间开关无效')
    # Sealed fields and their defaults come from lobby.model.remoteobj:RoomInfo.
    fields = {
        'roomId': 0, 'roomDisplayId': 0, **_normal_settings_fields(settings),
        'status': 0, 'createCharacterId': 0, 'createCharVipLv': 0,
        'isGmCreated': False, 'onlyGMJoinObserver': False, 'createCharName': '',
        'accessNumber': 0, 'battleNumber': 0, 'isJoin': True,
        'gameStatus': 0, 'gameLimitNumber': 0, 'botLevel': 1, 'botWeapon': 7,
        'bagDataWeaponSlotScore': 0, 'customizeWeaponIndexList': None,
        'customizeWeaponRoundNum': 0, 'isUnlimitedSpeed': False,
    }
    room = (b'\x0a' + _u29(3 | len(fields) << 4) + _utf8('bean.RoomInfo')
            + b''.join(map(_utf8, fields)) + b''.join(map(_value, fields.values())))
    return _packet('createRoom', (room,))


def _room_push_room_id(obj):
    """从房间列表推送里取房间号：callbackAddRpgRoom/callbackUpdateRpgRoom 的参数是房间对象。"""
    try:
        values = arguments(obj)
    except (TypeError, ValueError):
        return None
    for value in values or ():
        if isinstance(value, Mapping):
            room_id = _positive_id(value.get('roomId') or value.get('id') or value.get('room_id'))
            if room_id is not None:
                return room_id
    return None


def _positive_id(value):
    try:
        normalized = room_id(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized if 0 < int(normalized) < 2**53 else None


@dataclass
class _Pending:
    account: tuple
    target: tuple
    role: str
    channel_id: int | None
    expected_context: object
    operation: str
    stopped: Event
    requested: object
    adventure_team: tuple | None = None
    festival_team: tuple | None = None
    posted: bool = False
    result: object = None
    error: Exception | None = None
    responded: Event = field(default_factory=Event)
    accepted: bool = False
    started_room_id: str | None = None
    joined_normal: tuple | None = None
    protection_query_posted: bool = False
    wake: Event = field(default_factory=Event)


@dataclass(frozen=True)
class _AdventureTeam:
    room_context: tuple
    team_id: str
    owner_id: str
    difficulty_id: int
    status: int
    multiple_id: int = 1
    character_id: str | None = None
    camp: int | None = None


@dataclass(frozen=True)
class _FestivalTeam:
    context: tuple
    team_id: str
    owner_id: str
    festival_id: int
    difficulty_id: int
    status: int


@dataclass(frozen=True)
class _CreatedNormalRoom:
    account: tuple
    target: tuple
    receipt: RoomReceipt
    owner: str
    password_requested: bool
    fields: dict


class RoomCreationBridge(AdventureBridge):
    def __init__(self, receiver, **kwargs):
        super().__init__(receiver, **kwargs)
        self._room_operation = None
        self._created_normal = None
        self._normal_departure = None
        self._normal_joined = None
        self._normal_room_generation = 0
        self._normal_room_joined_at = 0.0
        self._adventure_user = None
        self._adventure_entry = None
        self._adventure_team = None
        self._adventure_battle = None
        self._normal_catalog_rows = None
        self._closed_normal_admission = None
        self._festival_team = None
        self._festival_start_requested = None
        self._festival_room = None
        self._festival_start_error = None
        self.festival_entry_error = None
        self.festival_queue_position = None
        self._festival_entry_account = None

    def enter_festival(self, stopped):
        if self._festival_entry_target is None:
            self.festival_entry_error = None
            self.festival_queue_position = None
            self._festival_entry_account = self._normal_account()
        return super().enter_festival(stopped)

    def festival_entry_status(self):
        with self.lock:
            if (self._festival_entry_target != self._send_target(self.master_socket)
                    or self._festival_entry_account != self._normal_account()):
                raise SendContextChanged('等待活动频道时，大厅账号连接已变化')
            if self.festival_entry_error is not None:
                raise self.festival_entry_error
            if self.festival_queue_position is not None:
                return f'活动频道排队中，前方 {self.festival_queue_position} 人'
            return '未收到活动频道地址' if self.festival_port is None else '已确认活动频道地址，未确认客户端登录或只读回执'

    def _observe_festival_entry(self, socket, direction, name, obj):
        if (direction != 'in' or self._festival_entry_target != self._send_target(self.master_socket)
                or self._festival_entry_account != self._normal_account()):
            return
        try:
            params = arguments(obj)
        except (TypeError, ValueError):
            return
        if socket == self.master_socket and name == 'callbackGetGameChannelServerInfo' and len(params) == 2:
            result, endpoint = params
            if (type(result) is int and result != 1
                    and (endpoint is None or isinstance(endpoint, Mapping) and endpoint.get('type') == 'festival')):
                self.festival_entry_error = RuntimeError(f'服务器拒绝进入活动频道（{result}）')
            return
        if name == 'callbackGetForeverLandUserBean' and socket == self.festival_socket:
            if len(params) != 1 or not isinstance(params[0], Mapping):
                self.festival_socket = None
                self.festival_entry_error = RuntimeError('活动频道只读回执格式无效')
            return
        if (not self._festival_candidate(socket, self._festival_entry_target)
                or self.socket_tokens.get(socket) is None):
            return
        if name == 'callbackEnterChannelQueuePosition' and len(params) == 2:
            if type(params[0]) is int and params[0] == 1 and type(params[1]) is int and params[1] >= 0:
                self.festival_queue_position = params[1]
            elif type(params[0]) is int:
                self.festival_entry_error = RuntimeError(f'服务器拒绝活动频道排队（{params[0]}）')
        elif name == 'callbackEnterChannelServer' and len(params) == 4:
            if (type(params[1]) is int and params[1] == 1
                    and isinstance(params[2], Mapping) and params[2].get('isInGame') is False):
                self.festival_socket = socket
                self.festival_queue_position = None
            elif type(params[1]) is int:
                self.festival_entry_error = RuntimeError(f'活动频道未确认空闲登录（{params[1]}）')

    def admit_normal(self, channel_id, stopped, *, expected_context=None, timeout=15, allow_switch=True):
        try:
            return super().admit_normal(channel_id, stopped, expected_context=expected_context,
                                        timeout=timeout, allow_switch=allow_switch)
        except TimeoutError:
            with self.lock:
                admission = self._normal_admission
                if (stopped.is_set() or admission is None or admission.channel_id != channel_id
                        or admission.account != self._normal_account() or admission.result != 1):
                    raise
                if (admission.socket is not None
                        and self.socket_tokens.get(admission.socket) == admission.token):
                    message = '普通频道已登录，未收到房间列表，未重发'
                elif self._closed_normal_admission is admission:
                    message = '服务器已确认普通频道登录，但频道连接随后关闭，未重发'
                else:
                    raise
            raise TimeoutError(message) from None

    def socket_closed(self, socket):
        with self.lock:
            admission = self._normal_admission
            if (socket is not None and admission is not None and admission.socket == socket
                    and self.socket_tokens.get(socket) == admission.token
                    and admission.account == self._normal_account()):
                self._closed_normal_admission = admission
            super().socket_closed(socket)

    def normal_channel_for_type(self, channel_type):
        if type(channel_type) is not int or channel_type <= 0:
            raise ValueError('普通频道类型无效')
        with self.lock:
            if (self._normal_catalog_account != self._normal_account()
                    or self._normal_catalog_rows is None):
                raise SendContextChanged('当前账号的普通频道目录尚未确认')
            candidates = [row for row in self._normal_catalog_rows
                          if type(row.get('id')) is int and type(row.get('port')) is int
                          and type(row.get('allowedRoomTypeId')) is int
                          and row['allowedRoomTypeId'] == channel_type
                          and self.normal_channels.get(row.get('id')) == row.get('port')]
            if not candidates:
                raise ValueError('当前区服没有支持所选模式的房间频道')
            candidates.sort(key=lambda row: (row['id'] != self.normal_channel_id,
                                             row['position'] if type(row.get('position')) is int else 100000,
                                             row['id']))
            return candidates[0]['id']

    def normal_catalog_context(self):
        with self.lock:
            account = self._normal_account()
            if self.closed or self.script is None or None in account:
                raise SendContextChanged('读取区服频道目录时，大厅账号连接已断开或无法确认')
            return self.script, account

    def normal_catalog(self, context):
        with self.lock:
            if self.normal_catalog_context() != context:
                raise SendContextChanged('读取区服频道目录时，大厅账号连接已变化')
            if self._normal_catalog_account == context[1]:
                return self.normal_channels.copy()
            return None

    def query_normal_catalog(self, stopped, context):
        def before_post():
            if self.normal_catalog(context):
                return False  # An earlier read returned while waiting for the send lock.
            self.normal_requested = True
            return True

        return self.send('master', 'getRoomChannel', [], stopped, before_post=before_post)

    def _current(self, pending):
        if (self.closed or self._normal_account() != pending.account
                or self._send_target(pending.target[1]) != pending.target
                or (pending.expected_context is not None
                    and self.receiver.mutation_context() != pending.expected_context)):
            return False
        if pending.role == 'normal':
            return (pending.target[1] == self.normal_socket and self.normal_channel_id == pending.channel_id
                    and self.rpg_socket is None and self.global_socket is None)
        if pending.role == 'festival':
            return (pending.target[1] == self.festival_socket
                    and self._festival_entry_target == self._send_target(self.master_socket)
                    and self._festival_entry_account == pending.account
                    and (pending.festival_team is None or pending.festival_team == self._festival_team_key()))
        return (pending.target[1] == self.rpg_socket and self.rpg_authenticated
                and (pending.adventure_team is None
                     or self._adventure_team_key(include_camp=pending.operation != 'changeRpgCamp')
                     == pending.adventure_team))

    def _context_interruption(self, pending):
        # Report fixed guard names only; identities, tokens and request data stay private.
        changes = []
        if pending.stopped.is_set():
            changes.append('stop')
        if self.closed:
            changes.append('bridge_closed')
        changes.extend(name for name, before, after in zip(
            ('account_session', 'master_socket', 'master_token', 'login_generation'),
            pending.account, self._normal_account()) if before != after)
        changes.extend(name for name, before, after in zip(
            ('target_script', 'target_socket', 'target_token'), pending.target,
            self._send_target(pending.target[1])) if before != after)
        if (pending.expected_context is not None
                and self.receiver.mutation_context() != pending.expected_context):
            changes.append('receiver_context')
        if pending.target[1] != getattr(self, pending.role + '_socket'):
            changes.append('channel_socket')
        if pending.role == 'rpg':
            if not self.rpg_authenticated:
                changes.append('rpg_authenticated')
            if (pending.adventure_team is not None
                    and self._adventure_team_key(include_camp=pending.operation != 'changeRpgCamp')
                    != pending.adventure_team):
                changes.append('adventure_team')
        elif pending.role == 'normal':
            if self.normal_channel_id != pending.channel_id or self.rpg_socket is not None or self.global_socket is not None:
                changes.append('normal_channel')
        elif pending.role == 'festival':
            changes.append('festival_context')
        return InterruptedError('房间频道已变化或操作停止，服务器结果未确认'
                                f'（{pending.operation}；{", ".join(changes)}；'
                                f'result_received={pending.result is not None}）')

    def _post(self, packet, operation, stopped, *, expected_context, timeout, role='normal',
              channel_id=None, requested=None, retry_room=None, deadline=None, adventure_context=None):
        if type(timeout) not in (float, int) or not 0 < timeout <= 60:
            raise ValueError('房间请求等待时限无效')
        with self.lock:
            if self._room_operation is not None:
                raise RuntimeError('上个房间请求尚未确认，停止重复发送')
            socket = {'normal': self.normal_socket, 'rpg': self.rpg_socket, 'festival': self.festival_socket}[role]
            target, account = self._send_target(socket), self._normal_account()
            if adventure_context is not None and self._adventure_context() != adventure_context:
                raise SendContextChanged('冒险账号或频道已变化，未发送后续请求')
            pending = _Pending(account, target, role, channel_id, expected_context, operation, stopped, requested)
            if stopped.is_set() or None in target or None in account or not self._current(pending):
                raise SendContextChanged('房间频道或大厅账号尚未确认，未发送请求')
            if operation == 'createRoom' and self._normal_room_bound(account, target):
                raise SendContextChanged('当前普通频道已有确认房间，未发送建房请求')
            if retry_room is not None and not self._normal_retry_ready(*retry_room):
                raise SendContextChanged('旧对局尚未离开，未发送建房请求')
            if role == 'normal' and operation == 'startGame':
                if not self._owns_normal_room(account, target, requested):
                    if departure := self._released_normal_departure(requested[0]):
                        raise departure
                    raise SendContextChanged('未确认当前房间，未发送开局请求')
            if role == 'rpg' and not self._adventure_can_post(operation, requested):
                raise SendContextChanged('当前冒险账号、队伍或战斗状态不允许该请求')
            if role == 'festival' and not self._festival_can_post(operation, requested):
                raise SendContextChanged('当前活动账号、队伍或战斗状态不允许该请求')
            if operation in ('createRpgRoom', 'changeRpgCamp'):
                pending.adventure_team = self._adventure_team_key(include_camp=operation != 'changeRpgCamp')
            if operation == 'startFestivalGame':
                pending.festival_team = self._festival_team_key()
            self._room_operation = pending

        def before_post():
            if (self._room_operation is not pending or not self._current(pending) or stopped.is_set()):
                return False
            if deadline is not None and monotonic() >= deadline:
                return False
            if operation == 'createRoom' and self._normal_room_bound(account, target):
                return False
            if retry_room is not None and not self._normal_retry_ready(*retry_room):
                return False
            if role == 'normal' and operation == 'startGame' and not self._owns_normal_room(account, target, requested):
                if departure := self._released_normal_departure(requested[0]):
                    raise departure
                return False
            if role == 'rpg' and not self._adventure_can_post(operation, requested):
                return False
            if role == 'festival' and not self._festival_can_post(operation, requested):
                return False
            if operation == 'startFestivalGame':
                self._festival_start_requested = self._festival_team_key()
            pending.posted = True
            return True

        try:
            send_options = {'team_leave': True} if operation == 'leaveRpgTeam' else {}
            sent = self._send_packet(target, packet, stopped, operation=operation, before_post=before_post,
                                     **send_options)
            if sent is False:
                if deadline is not None and monotonic() >= deadline:
                    raise TimeoutError('等待进入战斗超时，未发送开局请求')
                raise SendContextChanged('房间频道或账号状态发生变化，未发送请求')
            wait_until = monotonic() + timeout
            if deadline is not None:
                wait_until = min(wait_until, deadline)
            while True:
                query_protection = False
                with self.lock:
                    if stopped.is_set() or not self._current(pending):
                        raise self._context_interruption(pending)
                    if pending.error is not None:
                        raise pending.error
                    if pending.result is not None:
                        if operation == 'createRoom':
                            return self._accept_normal_join(pending, pending.result)
                        if operation == 'startGame':
                            self._created_normal = None
                        return pending.result
                    query_protection = (pending.joined_normal is not None
                                        and not pending.protection_query_posted)
                    pending.wake.clear()
                if query_protection:
                    try:
                        self._send_normal_protection_query(pending)
                    except (NativeReadReceiptTimeout, NativeSendNotSent):
                        with self.lock:
                            pending.protection_query_posted = True
                    continue
                remaining = wait_until - monotonic()
                if remaining <= 0:
                    if pending.joined_normal is not None:
                        with self.lock:
                            if not self._current(pending) or stopped.is_set():
                                raise self._context_interruption(pending)
                            if pending.error is not None:
                                raise pending.error
                            pending.result = pending.result or pending.joined_normal
                            return self._accept_normal_join(pending, pending.result)
                    if operation == 'leaveRpgTeam':
                        raise TimeoutError('没有收到冒险退队回执，未继续建队或建房')
                    raise TimeoutError('没有收到当前房间请求的服务器回执，停止重复发送')
                pending.wake.wait(min(remaining, 0.1))
        except NativeSendNotSent:
            pending.posted = False
            raise
        finally:
            with self.lock:
                if (not pending.posted or pending.result is not None
                        or isinstance(pending.error, NormalRoomLeftBeforeStart)
                        or (pending.error is not None and not isinstance(pending.error, InterruptedError))):
                    self._room_operation = None

    def create_normal_room(self, channel_id, settings, stopped, *, expected_context=None,
                           character_id=None, timeout=15, retry_room=None):
        if type(channel_id) is not int or channel_id <= 0:
            raise ValueError('普通频道 ID 无效')
        owner = _positive_id(character_id) if character_id is not None else None
        if character_id is not None and owner is None:
            raise ValueError('房主角色 ID 无效')
        packet = _normal_create_packet(settings)
        return self._post(packet, 'createRoom', stopped, expected_context=expected_context, timeout=timeout,
                          channel_id=channel_id, requested=(settings, owner), retry_room=retry_room)

    def start_normal_room(self, room, stopped, *, expected_context=None, timeout=15, deadline=None):
        with self.lock:
            current = self._created_normal
            if current is None or current.receipt is not room:
                if not stopped.is_set() and (departure := self._released_normal_departure(room)):
                    raise departure
                raise RuntimeError('未确认本会话建成的房间，未开局')
            if current.password_requested and room.password_protected is False:
                raise RuntimeError('服务器确认新房间没有密码保护，未开局')
            owner = current.owner
        # LobbyLogic omits the vector, and TcpSocket.call normalizes null to [] before serialization.
        return self._post(_packet('startGame', ()), 'startGame', stopped, expected_context=expected_context,
                          timeout=timeout, channel_id=room.channel_id, requested=(room, owner), deadline=deadline)

    def _accept_normal_join(self, pending, joined):
        receipt, owner = joined
        if self._normal_joined != (pending.account, pending.target, receipt.room_id):
            raise InterruptedError('已离开服务器确认的普通房间')
        settings, _ = pending.requested
        fields = _normal_gameplay_fields(settings)
        self._created_normal = _CreatedNormalRoom(pending.account, pending.target, receipt, owner,
                                                 bool(settings.password), fields)
        return receipt

    def _owns_normal_room(self, account, target, requested):
        room, owner = requested
        current = self._created_normal
        return (current is not None and current.account == account and current.target == target
                and current.receipt is room and current.owner == owner
                and self._normal_joined == (account, target, room.room_id))

    def _normal_room_bound(self, account, target):
        return self._normal_joined is not None and self._normal_joined[:2] == (account, target)

    def normal_room_context(self, room):
        with self.lock:
            if (self.closed or self.normal_channel_id != room.channel_id
                    or self.rpg_socket is not None or self.global_socket is not None):
                raise InterruptedError('旧对局的普通频道已变化')
            account, target = self._normal_account(), self._send_target(self.normal_socket)
            if self._normal_joined != (account, target, room.room_id):
                if departure := self._released_normal_departure(room):
                    raise departure
                raise InterruptedError('旧对局的房间已变化')
            return _NormalRoomContext(account, target, self.receiver.mutation_context(),
                                      self._normal_room_generation, self._normal_room_joined_at)

    def normal_room_release(self, room, context):
        with self.lock:
            if (self.closed or self.script is not context.target[0] or self._normal_account() != context.account
                    or self._normal_room_generation != context.room_generation
                    or self._normal_joined not in (None, (context.account, context.target, room.room_id))):
                raise InterruptedError('旧对局的账号、频道或房间已变化')
            if any(socket is not None for socket in (self.rpg_socket, self.global_socket, self.festival_socket)):
                raise InterruptedError('旧对局的普通频道已变化')
            if self._send_target(context.target[1]) == context.target:
                if (self._send_target(self.normal_socket) != context.target
                        or self.normal_channel_id != room.channel_id):
                    raise InterruptedError('旧对局的普通频道已变化')
                if self.receiver.mutation_context() != context.mutation:
                    raise InterruptedError('旧对局的账号、频道或房间已变化')
                return NormalRoomRelease.RELEASED if self._normal_joined is None else NormalRoomRelease.PENDING
            if self.normal_socket is None:
                return NormalRoomRelease.DISCONNECTED
            if self.normal_channel_id == room.channel_id:
                return NormalRoomRelease.RECONNECTED
            raise InterruptedError('旧对局的普通频道已变化')

    def _released_normal_departure(self, room):
        departure = self._normal_departure
        if departure is None or departure.room is not room:
            return None
        try:
            if self.normal_room_release(room, departure.context) is NormalRoomRelease.RELEASED:
                return departure
        except InterruptedError:
            pass
        self._normal_departure = None
        return None

    def _normal_retry_ready(self, room, context, replacement=None):
        release = self.normal_room_release(room, context)
        if replacement is None:
            return release is NormalRoomRelease.RELEASED
        return release is NormalRoomRelease.RECONNECTED and self.receiver.mutation_context() == replacement

    def _observe_normal_binding(self, socket, key):
        joined = self._normal_account(), self._send_target(socket), key
        if joined != self._normal_joined:
            self._normal_departure = None
            self._normal_room_generation += 1
            self._normal_room_joined_at = monotonic()
            self._normal_joined = joined

    def _send_normal_protection_query(self, pending):
        def before_post():
            if (self._room_operation is not pending or pending.stopped.is_set() or not self._current(pending)
                    or pending.protection_query_posted or pending.joined_normal is None
                    or self._normal_joined != (pending.account, pending.target, pending.joined_normal[0].room_id)):
                return False
            pending.protection_query_posted = True
            return True

        if self._send_packet(pending.target, encode_rpc('roomList', []), pending.stopped, operation='roomList',
                             before_post=before_post, recover_receipt=True) is False:
            with self.lock:
                if (isinstance(pending.error, NormalRoomLeftBeforeStart) and self._current(pending)
                        and not pending.stopped.is_set()):
                    raise pending.error
            raise InterruptedError('普通房间状态已变化，未确认密码保护')

    @property
    def adventure_user_id(self):
        with self.lock:
            account, user = self._adventure_user or (None, None)
            return user if account == self._normal_account() else None

    def enter_room_adventure(self, stopped):
        """Enter adventure from the current authenticated account without UI."""
        with self.lock:
            account = self._normal_account()
            if (self.closed or self.script is None or self.adventure_user_id is None
                    or self.channel_entry_sent or self._adventure_entry == account
                    or any(socket is not None for socket in
                           (self.rpg_socket, self.normal_socket, self.global_socket, self.festival_socket))):
                return False
            target = self._send_target(self.master_socket)
            self._adventure_entry = account

        def before_post():
            if (account != self._normal_account() or self.adventure_user_id is None
                    or self._adventure_entry != account or self.channel_entry_sent
                    or any(socket is not None for socket in
                           (self.rpg_socket, self.normal_socket, self.global_socket, self.festival_socket))):
                return False
            self.channel_entry_sent = True
            return True

        try:
            return self._send_packet(target, encode_channel_entry(), stopped, operation='进入冒险频道',
                                     before_post=before_post) is not False
        finally:
            with self.lock:
                if self._adventure_entry == account and not self.channel_entry_sent:
                    self._adventure_entry = None

    def _adventure_context(self):
        return self._normal_account(), self._send_target(self.rpg_socket)

    def _current_adventure_team(self):
        team = self._adventure_team
        return team if team is not None and team.room_context == self._adventure_context() else None

    def _adventure_team_key(self, *, include_camp=True):
        if (team := self._current_adventure_team()) is not None:
            key = team.team_id, team.owner_id, team.difficulty_id, team.multiple_id, team.character_id
            return (*key, team.camp) if include_camp else key
        return None

    def _adventure_can_post(self, operation, requested):
        user, context = self.adventure_user_id, self._adventure_context()
        if (user is None or self._adventure_battle == context or self.normal_socket is not None
                or self.global_socket is not None):
            return False
        team = self._current_adventure_team()
        if operation == 'leaveRpgTeam':
            return team == requested and (team is None or team.status == 0)
        difficulty, _, multiple_id, camp = requested
        if team is None:
            return operation in ('createRpgTeam', 'createMultipleRpgTeam')
        if team.owner_id != user or team.status != 0:
            return False
        matches = (team.difficulty_id, team.multiple_id) == (difficulty, multiple_id)
        if operation in ('changeRpgTeam', 'changeMultipleRpgTeam'):
            return not matches
        if operation == 'notUsePlotWeapon':
            return True
        if operation == 'changeRpgCamp':
            return matches and team.character_id is not None and camp is not None and team.camp != camp
        return operation == 'createRpgRoom' and matches and (camp is None or team.camp == camp)



    def create_adventure_room(self, difficulty_id, password, stopped, *, multiple_id=1,
                              camp=None, expected_context=None, timeout=15):
        """Prepare the normal owner team and confirm the new adventure room."""
        from .ssjj_room_catalog import adventure_difficulty_selection, adventure_room_entry

        _text(password)
        if type(difficulty_id) is not int or not 0 < difficulty_id < 2**28:
            raise ValueError('未核实的冒险难度 ID')
        entry = adventure_room_entry(difficulty_id)
        adventure_difficulty_selection(entry.key, difficulty_id, multiple_id)
        if camp is not None and (type(camp) is not int or camp not in (1, 2)):
            raise ValueError('冒险阵营须为风暴（1）或雷霆（2）。')
        requested = (difficulty_id, bool(password), multiple_id, camp)
        with self.lock:
            context = self._adventure_context()
            team = self._current_adventure_team()
            needs_leave = team is not None and team.owner_id != self.adventure_user_id
            if team is None:
                preparation = 'createRpgTeam'
            else:
                preparation = ('changeRpgTeam' if (team.difficulty_id, team.multiple_id)
                               != (difficulty_id, multiple_id) else None)
        options = dict(role='rpg', expected_context=expected_context, timeout=timeout, adventure_context=context)

        def prepare(operation):
            params = [difficulty_id]
            if multiple_id > 1:
                operation = operation.replace('RpgTeam', 'MultipleRpgTeam')
                params.append(multiple_id)
            self._post(encode_rpc(operation, params), operation, stopped, requested=requested, **options)

        def leave_and_prepare(team_to_leave):
            self._post(encode_rpc('leaveRpgTeam', []), 'leaveRpgTeam', stopped, requested=team_to_leave, **options)
            prepare('createRpgTeam')

        if needs_leave:
            leave_and_prepare(team)
        elif preparation is not None:
            try:
                prepare(preparation)
            except _AdventureTeamAlreadyJoined:
                # A freshly attached client may not have seen the existing team. Retry once, after its leave ack.
                leave_and_prepare(None)
        if camp is not None:
            with self.lock:
                team = self._current_adventure_team()
                if team is None or team.character_id is None:
                    raise SendContextChanged('未确认冒险队伍中本人的角色 ID，未发送阵营请求')
                change_camp = team.camp != camp
            if change_camp:
                self._post(_packet('changeRpgCamp', (camp,)), 'changeRpgCamp', stopped,
                           requested=requested, **options)
        return self._post(_packet('createRpgRoom', (difficulty_id, password)), 'createRpgRoom', stopped,
                          requested=requested, **options)

    def _festival_context(self):
        return self._normal_account(), self._send_target(self.festival_socket)

    def _festival_team_key(self):
        team = self._festival_team
        if team is not None and team.context == self._festival_context():
            return team.team_id, team.owner_id, team.festival_id, team.difficulty_id
        return None

    def _festival_owner_id(self):
        return self.adventure_user_id

    def _festival_can_post(self, operation, requested):
        owner = self._festival_owner_id()
        if owner is None:
            return False
        if operation in ('createFestivalChannelTeam', 'leaveFestivalTeam'):
            return True
        team = self._festival_team
        key = self._festival_team_key()
        return (operation == 'startFestivalGame' and key is not None
                and team.owner_id == owner and team.status == 0
                and (team.festival_id, team.difficulty_id) == requested
                and self._festival_start_requested != key)

    def create_festival_room(self, festival_id, difficulty_id, stopped, *, expected_context=None, timeout=30):
        from .ssjj_room_catalog import room_entries

        if (type(festival_id) is not int or type(difficulty_id) is not int or not any(
                entry.transport == 'festival' and entry.group_id == festival_id and difficulty_id in dict(entry.options)
                for category in ('adventure', 'activity') for entry in room_entries(category))):
            raise ValueError('请选择活动目录中的关卡和难度')
        requested = festival_id, difficulty_id
        options = dict(role='festival', requested=requested, expected_context=expected_context, timeout=timeout)
        try:
            self._post(_packet('createFestivalChannelTeam', requested), 'createFestivalChannelTeam', stopped, **options)
        except FestivalTeamAlreadyJoined:
            self._post(_packet('leaveChannelTeam', ()), 'leaveFestivalTeam', stopped, **options)
            self._post(_packet('createFestivalChannelTeam', requested), 'createFestivalChannelTeam', stopped, **options)
        with self.lock:
            key = self._festival_team_key()
            native_start = key is not None and self._festival_start_requested == key
            context = self._festival_context()
        if native_start:
            deadline = monotonic() + timeout
            while not stopped.is_set():
                with self.lock:
                    if self._festival_context() != context or self._festival_team_key() != key:
                        raise InterruptedError('活动账号或队伍在开局期间已变化')
                    if self._festival_start_error is not None:
                        raise self._festival_start_error
                    if self._festival_room is not None and self._festival_room[0] == key:
                        return self._festival_room[1]
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError('客户端已发出活动开局，未确认服务端回执，未重复发送')
                stopped.wait(min(.1, remaining))
            raise InterruptedError('活动开局已停止')
        return self._post(_packet('startGame', None), 'startFestivalGame', stopped, **options)

    def _observe_festival_state(self, socket, direction, name, obj):
        if socket != self.festival_socket:
            return
        if direction == 'out':
            if name == 'startGame' and obj.get('parameters') is None:
                key = self._festival_team_key()
                if key is not None:
                    self._festival_start_requested = key
            return
        try:
            params = arguments(obj)
        except (TypeError, ValueError):
            return
        if (name == 'callbackCreateChannelTeam' and len(params) == 2
                and type(params[0]) is int and params[0] == 1 and isinstance(params[1], Mapping)):
            row = params[1]
            team_id, owner_id = _positive_id(row.get('teamId')), _positive_id(row.get('ownerId'))
            if (team_id is not None and owner_id is not None and owner_id == self._festival_owner_id()
                    and type(row.get('festivalId')) is int and type(row.get('difficultyId')) is int
                    and type(row.get('teamStatus')) is int and row['teamStatus'] == 0):
                self._festival_team = _FestivalTeam(self._festival_context(), team_id, owner_id,
                                                    row['festivalId'], row['difficultyId'], 0)
                self._festival_start_requested = self._festival_room = None
                self._festival_start_error = None
        elif name == 'callbackChannelTeamChangeStatus' and len(params) == 1 and type(params[0]) is int:
            team = self._festival_team
            if self._festival_team_key() is not None:
                self._festival_team = _FestivalTeam(team.context, team.team_id, team.owner_id,
                                                    team.festival_id, team.difficulty_id, params[0])
        elif name in ('callbackLeaveChannelTeam', 'callbackJoinChannelTeam', 'callbackChannelUserLeave'):
            self._festival_team = self._festival_start_requested = self._festival_room = None
        elif name in ('callbackStartChannelGameFail', 'callBackStartGameFail') and params and type(params[0]) is int:
            if self._festival_team_key() is not None and self._festival_start_requested == self._festival_team_key():
                self._festival_start_error = _festival_start_failure(params[0])
        elif name == 'callbackStartChannelGame' and len(params) == 5:
            key = self._festival_team_key()
            room = _positive_id(params[0])
            if (key is not None and key == self._festival_start_requested and room is not None
                    and type(params[1]) is str and params[1]
                    and type(params[2]) is int and 0 < params[2] <= 65535
                    and all(type(value) is str for value in params[3:])):
                self._festival_room = key, FestivalRoomReceipt(room, key[2], key[3])

    def _observe_festival_request(self, pending, name, obj):
        try:
            params = arguments(obj)
        except (TypeError, ValueError):
            return
        if name in ('callbackStartChannelGameFail', 'callBackStartGameFail') and params and type(params[0]) is int:
            pending.error = _festival_start_failure(params[0])
            return
        if pending.operation == 'createFestivalChannelTeam' and name == 'callbackCreateChannelTeam' and params:
            code = params[0]
            if type(code) is not int:
                return
            if code == -2:
                pending.error = FestivalTeamAlreadyJoined('服务器确认当前账号已在其他活动队伍中')
            elif code != 1:
                pending.error = RuntimeError(f'服务器拒绝创建活动队伍（{code}）')
            else:
                team = self._festival_team
                if (self._festival_team_key() is not None and team.status == 0
                        and (team.festival_id, team.difficulty_id) == pending.requested):
                    pending.result = True
        elif pending.operation == 'leaveFestivalTeam' and name == 'callbackLeaveChannelTeam' and not params:
            pending.result = True
        elif pending.operation == 'startFestivalGame':
            if self._festival_room is not None and self._festival_room[0] == pending.festival_team:
                pending.result = self._festival_room[1]

    def observe(self, socket, direction, obj, port):
        super().observe(socket, direction, obj, port)
        self._observe_festival_entry(socket, direction, obj.get('functionName'), obj)
        self._observe_festival_state(socket, direction, obj.get('functionName'), obj)
        if direction != 'in':
            return
        name = obj.get('functionName')
        if (socket == self.master_socket and name == 'callChannelList' and self.normal_requested
                and self._normal_catalog_account == self._normal_account()):
            params = arguments(obj)
            if len(params) == 2 and isinstance(params[0], (list, tuple)):
                self._normal_catalog_rows = [dict(row) for row in params[0] if isinstance(row, Mapping)]
        if socket == self.master_socket and name == 'callbackGetClientRpgUserInfo':
            self._observe_adventure_user(obj)
        if socket == self.rpg_socket:
            self._observe_adventure_state(name, obj)
        room_binding = name in ('callBackJoinRoom', 'callBackRefreshCurrentRoom', 'callBackStartGame')
        if ((socket == self.normal_socket
             and (room_binding or name in ('callBackLeaveRoom', 'callBackWasKickedRoom')))
                or (room_binding and self.normal_socket is None and port in self.normal_channels.values()
                    and socket not in (self.master_socket, self.rpg_socket, self.global_socket, self.festival_socket))):
            self._observe_normal_state(socket, name, obj)
        pending = self._room_operation
        if (pending is not None and pending.posted and pending.adventure_team is not None
                and socket == pending.target[1]
                and self._adventure_team_key(include_camp=pending.operation != 'changeRpgCamp')
                != pending.adventure_team):
            # Latch the context change so a late callback cannot confirm a different team.
            pending.error = InterruptedError('冒险队伍在建房过程中已变化，服务器结果未确认')
            pending.responded.set()
            pending.wake.set()
        if (pending is None or not pending.posted or pending.responded.is_set()
                or socket != pending.target[1] or not self._current(pending)):
            return
        if pending.operation == 'createRoom':
            self._observe_normal_create(pending, name, obj)
        elif pending.operation == 'startGame':
            self._observe_normal_start(pending, name, obj)
        elif pending.role == 'rpg':
            self._observe_adventure_request(pending, name, obj)
        elif pending.role == 'festival':
            self._observe_festival_request(pending, name, obj)
        if pending.result is not None or pending.error is not None:
            pending.responded.set()
            pending.wake.set()

    def _observe_normal_state(self, socket, name, obj):
        if name in ('callBackLeaveRoom', 'callBackWasKickedRoom'):
            departure = self._normal_departure_before_start(socket, obj) if name == 'callBackLeaveRoom' else None
            self._normal_joined = None
            self._invalidate_normal_room('已离开' if name == 'callBackLeaveRoom' else '已被服务器踢出', departure)
            return
        try:
            params = arguments(obj)
        except (TypeError, ValueError):
            return
        row = None
        if name == 'callBackJoinRoom' and len(params) == 3 and params[0] == 1:
            row = params[1]
        elif name == 'callBackRefreshCurrentRoom' and len(params) == 1:
            row = params[0]
        if isinstance(row, Mapping):
            key = _positive_id(row.get('roomId'))
            owner = _positive_id(row.get('createCharacterId'))
            if key is not None:
                self._observe_normal_binding(socket, key)
                current = self._created_normal
                pending = self._room_operation
                if current is not None:
                    receipt, expected_owner, fields = current.receipt, current.owner, current.fields
                elif pending is not None and pending.operation == 'createRoom':
                    candidate = pending.result or pending.joined_normal
                    if candidate is None:
                        return
                    receipt, expected_owner = candidate
                    fields = _normal_gameplay_fields(pending.requested[0])
                else:
                    return
                if key != receipt.room_id:
                    self._invalidate_normal_room('编号已变化')
                elif 'createCharacterId' in row and owner != expected_owner:
                    self._invalidate_normal_room('房主已变化')
                elif changed := _normal_room_differences(row, fields, partial=True):
                    self._invalidate_normal_room(f'设置已变化（{", ".join(changed)}）')
        elif name == 'callBackStartGame' and len(params) == 7 and (key := _positive_id(params[1])) is not None:
            self._observe_normal_binding(socket, key)
            self._created_normal = None
            pending = self._room_operation
            if (pending is not None and pending.operation == 'createRoom' and pending.posted
                    and pending.target[1] == socket and self._current(pending)):
                pending.started_room_id = key

    def _normal_departure_before_start(self, socket, message):
        pending = self._room_operation
        if pending is None:
            current = self._created_normal
            if (self.closed or current is None or self.normal_channel_id != current.receipt.channel_id
                    or any(sock is not None for sock in (self.rpg_socket, self.global_socket, self.festival_socket))
                    or not self._owns_normal_room(self._normal_account(), self._send_target(socket),
                                                  (current.receipt, current.owner))):
                return None
            room = current.receipt
        elif (pending.role != 'normal' or pending.error is not None or pending.stopped.is_set()
              or pending.target[1] != socket or not self._current(pending)):
            return None
        elif pending.operation == 'createRoom':
            candidate = pending.result or pending.joined_normal
            if not pending.posted or candidate is None or pending.started_room_id is not None:
                return None
            room, owner = candidate
            if (owner != pending.requested[1]
                    or self._normal_joined != (pending.account, pending.target, room.room_id)):
                return None
        elif pending.operation == 'startGame':
            if (pending.responded.is_set()
                    or not self._owns_normal_room(pending.account, pending.target, pending.requested)):
                return None
            room, _ = pending.requested
        else:
            return None
        if 'parameters' not in message:
            return None
        if message['parameters'] is not None:
            try:
                if arguments(message):
                    return None
            except (TypeError, ValueError):
                return None
        return NormalRoomLeftBeforeStart(room, self.normal_room_context(room))

    def _invalidate_normal_room(self, reason, error=None):
        self._created_normal = None
        pending = self._room_operation
        self._normal_departure = error if pending is None or not pending.posted else None
        if (pending is not None and pending.role == 'normal' and pending.posted
                and (pending.operation == 'startGame' or pending.joined_normal is not None
                     or pending.result is not None)):
            pending.result = None
            pending.error = error if error is not None else InterruptedError(f'普通房间{reason}，已停止')
            pending.responded.set()
            pending.wake.set()

    @staticmethod
    def _observe_normal_create(pending, name, obj):
        if name == 'callBackShowRoomList' and pending.protection_query_posted:
            RoomCreationBridge._observe_normal_protection(pending, obj)
            return
        if name not in ('callBackJoinRoom', 'callBackCanNotCreateRoom', 'callbackCanNotCreateRoom'):
            return
        try:
            code, *details = arguments(obj)
        except (TypeError, ValueError):
            return
        if type(code) is not int:
            return
        if name != 'callBackJoinRoom' or code != 1:
            pending.error = RuntimeError(f'服务器拒绝普通建房（{code}）')
            return
        if len(details) != 2 or not isinstance(details[0], Mapping):
            return
        room = details[0]
        settings, expected_owner = pending.requested
        key = _positive_id(room.get('roomId'))
        owner = _positive_id(room.get('createCharacterId'))
        room_name = room.get('roomName')
        # The server may normalize the display name when creating our room.
        name_matches = type(room_name) is str and (
            room_name == settings.name or (expected_owner is not None and bool(room_name.strip()))
        )
        if (key is None or owner is None or expected_owner not in (None, owner)
                or not name_matches or _normal_room_differences(room, _normal_gameplay_fields(settings))):
            return
        fields = key, pending.channel_id, settings.race_type, settings.scene_id
        if type(room.get('password')) is str and room['password'] == settings.password:
            pending.result = (RoomReceipt(*fields, bool(settings.password)), owner)
        elif pending.joined_normal is None:
            pending.joined_normal = (RoomReceipt(*fields, None), owner)
            pending.wake.set()

    @staticmethod
    def _observe_normal_protection(pending, obj):
        if pending.joined_normal is None:
            return
        try:
            rows, channel = arguments(obj)
        except (TypeError, ValueError):
            return
        if type(channel) is not int or channel != pending.channel_id:
            return
        if isinstance(rows, Mapping):
            rows = rows.values()
        elif not isinstance(rows, (tuple, list)):
            return
        receipt, owner = pending.joined_normal
        matches = [row for row in rows if isinstance(row, Mapping)
                   and _positive_id(row.get('roomId', row.get('id'))) == receipt.room_id]
        if len(matches) == 1 and type(matches[0].get('isEncrypt')) is bool:
            confirmed = RoomReceipt(receipt.room_id, receipt.channel_id, receipt.race_type, receipt.scene_id,
                                    matches[0]['isEncrypt'])
            pending.result = (confirmed, owner)

    @staticmethod
    def _observe_normal_start(pending, name, obj):
        if name not in ('callBackStartGame', 'callBackStartGameFail'):
            return
        try:
            params = arguments(obj)
        except (TypeError, ValueError):
            return
        if name == 'callBackStartGameFail' and len(params) == 1 and type(params[0]) is int:
            pending.error = RuntimeError(f'服务器拒绝开始游戏（{params[0]}）')
            return
        room, owner = pending.requested
        if (len(params) == 7 and _positive_id(params[0]) == owner
                and _positive_id(params[1]) == room.room_id and type(params[2]) is str and params[2]
                and type(params[3]) is int and 0 < params[3] <= 65535):
            pending.result = StartReceipt(room.room_id)

    def _observe_adventure_user(self, obj):
        try:
            data, *_ = arguments(obj)
        except (TypeError, ValueError):
            return
        bean = data.get('rpgBean') if isinstance(data, Mapping) else None
        uid = _positive_id(bean.get('uid')) if isinstance(bean, Mapping) else None
        if uid is not None:
            self._adventure_user = self._normal_account(), uid

    def _observe_adventure_state(self, name, obj):
        if name not in ('callbackCreateRpgTeam', 'callbackJoinRpgTeam', 'callbackChangeRpgTeam',
                        'callbackRpgUserChangeTeam',
                        'callbackRpgTeamChangeStatus', 'callbackLeaveRpgTeam', 'callBackStartRpgGame',
                        'callbackEnterRpgServerSuccess', 'callbackRpgUserChangeInGameServer'):
            return
        context = self._adventure_context()
        try:
            params = arguments(obj)
        except (TypeError, ValueError):
            return
        team = self._adventure_team
        if name == 'callbackLeaveRpgTeam' and not params:
            self._adventure_team = None
        elif name in ('callbackCreateRpgTeam', 'callbackJoinRpgTeam') and len(params) == 2:
            code, data = params
            if type(code) is int and code >= 0 and isinstance(data, Mapping):
                owner = data.get('owner')
                owner_id = _positive_id(owner.get('uid')) if isinstance(owner, Mapping) else None
                key, difficulty, status = (_positive_id(data.get('teamId')), data.get('rpgGameDifficultyId'),
                                           data.get('teamStatus'))
                multiple = data.get('multipleId', 1)
                character_id = _positive_id(owner.get('gCid')) if isinstance(owner, Mapping) else None
                camp = owner.get('camp') if isinstance(owner, Mapping) else None
                if (owner_id is not None and key is not None and type(difficulty) is int
                        and type(status) is int and type(multiple) is int):
                    self._adventure_team = _AdventureTeam(context, key, owner_id, difficulty, status,
                                                          multiple if multiple > 1 else 1, character_id,
                                                          camp if type(camp) is int and camp in (1, 2) else None)
        elif (name in ('callbackEnterRpgServerSuccess', 'callbackRpgUserChangeInGameServer')
              and len(params) == 1 and type(params[0]) is bool):
            self._adventure_battle = context if params[0] else None
        elif name == 'callBackStartRpgGame':
            self._adventure_battle = context
        elif (team is not None and team.room_context == context
              and name == 'callbackChangeRpgTeam' and len(params) == 3
              and type(params[0]) is int and params[0] >= 0
              and type(params[1]) is int and type(params[2]) is int):
            self._adventure_team = replace(team, difficulty_id=params[1],
                                           multiple_id=params[2] if params[2] > 1 else 1)
        elif (team is not None and team.room_context == context and name == 'callbackRpgUserChangeTeam'
              and len(params) == 2 and team.character_id is not None
              and _positive_id(params[0]) == team.character_id and type(params[1]) is int and params[1] in (1, 2)):
            self._adventure_team = replace(team, camp=params[1])
        elif (team is not None and team.room_context == context and name == 'callbackRpgTeamChangeStatus'
              and len(params) == 1 and type(params[0]) is int):
            self._adventure_team = replace(team, status=params[0])

    def _observe_adventure_request(self, pending, name, obj):
        callbacks = {
            'notUsePlotWeapon': ('callbackNotUsePlotWeapon',),
            'createRpgTeam': ('callbackCreateRpgTeam',),
            'createMultipleRpgTeam': ('callbackCreateRpgTeam',),
            'changeRpgTeam': ('callbackChangeRpgTeam',),
            'changeMultipleRpgTeam': ('callbackChangeRpgTeam',),
            'changeRpgCamp': ('callbackRpgUserChangeTeam',),
            'leaveRpgTeam': ('callbackLeaveRpgTeam',),
            'createRpgRoom': ('callbackCreateRpgRoom', 'callbackAddRpgRoom', 'callbackUpdateRpgRoom',
                              'callBackStartRpgGame', 'callBackStartGameFail'),
        }
        if name not in callbacks[pending.operation]:
            return
        try:
            params = arguments(obj)
        except (TypeError, ValueError):
            return
        if name == 'callbackLeaveRpgTeam':
            if not params:
                pending.result = True
            return
        if name == 'callbackNotUsePlotWeapon':
            # 回包没有意义，收到即视为已切回自己的装配。
            pending.result = True
            return
        if not params:
            return
        if name == 'callbackRpgUserChangeTeam':
            team = self._current_adventure_team()
            if (team is not None and len(params) == 2 and _positive_id(params[0]) == team.character_id
                    and type(params[1]) is int and params[1] == pending.requested[3]
                    and self._adventure_can_post('createRpgRoom', pending.requested)):
                pending.result = True
            return
        result = params[0]
        if name in ('callbackCreateRpgTeam', 'callbackChangeRpgTeam'):
            if name == 'callbackCreateRpgTeam' and type(result) is int and result == -2:
                pending.error = _AdventureTeamAlreadyJoined('冒险队伍准备失败：已经在其他队伍（-2）')
            elif type(result) is int and result < 0:
                pending.error = RuntimeError(f'冒险队伍准备失败（{result}）')
            elif self._adventure_can_post('createRpgRoom', (*pending.requested[:3], None)):
                pending.result = True
            return
        if name == 'callBackStartGameFail':
            pending.error = RuntimeError(f'服务器拒绝冒险建房（{result}）')
            return
        if name == 'callbackCreateRpgRoom' and type(result) is int:
            if result != 1:
                pending.error = RuntimeError(f'服务器拒绝冒险建房（{result}）')
                return
            pending.accepted = True
        elif name in ('callbackAddRpgRoom', 'callbackUpdateRpgRoom'):
            # 冒险频道建房后服务器用房间列表推送回应，没有单独的 callbackCreateRpgRoom。
            room_id = _room_push_room_id(obj)
            if room_id is not None:
                pending.accepted = True
                # 推送里的房间号只作兜底：开局回调给的才是本队房间。
                if getattr(pending, "push_room_id", None) is None:
                    pending.push_room_id = room_id
        elif name == 'callBackStartRpgGame' and len(params) == 5:
            key = _positive_id(result)
            if key is not None and type(params[1]) is str and params[1] and type(params[2]) is int and 0 < params[2] <= 65535:
                pending.started_room_id = key
                # 服务器已经通知开局，说明房间确实建好了；不再等 callbackCreateRpgRoom。
                pending.accepted = True
        # 只有开局回调带回来的房间号才算本队房间；房间列表推送只用于确认“已建房”。
        if pending.accepted and pending.started_room_id is not None:
            difficulty, protected, multiple_id, _camp = pending.requested
            team = self._current_adventure_team()
            if team is None or (team.difficulty_id, team.multiple_id) != (difficulty, multiple_id):
                pending.error = SendContextChanged('本队实际冒险难度与请求不一致，未确认开局')
                return
            pending.result = AdventureRoomReceipt(pending.started_room_id, team.difficulty_id, protected, team.multiple_id,
                                                  team.camp)
