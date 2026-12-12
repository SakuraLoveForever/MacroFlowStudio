"""Attach to the AIR client's own session; identify services by protocol evidence."""
import json
import os
from pathlib import Path
import threading
import time
import traceback
from collections import deque
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass
from itertools import count

import psutil

from .adventure_background_guard import BattleSessionDetach, frida_native_deadline
from .adventure_protocol import (FrameStream, WEEKLY_SEARCH_MODES, WEEKLY_SELF_RANK_ID, arguments, encode_channel_entry,
                                encode_festival_entry, encode_rpc)

SEND_START_SECONDS = 5
SEND_RECEIPT_SECONDS = 8
READ_RECEIPT_GRACE_SECONDS = 2
LOBBY_ATTACH_SECONDS = 15
LOBBY_ATTACH_ATTEMPTS = 3
LOBBY_ATTACH_RETRY_SECONDS = 0.4
AGENT_READY_SECONDS = 5
_FESTIVAL_READY_SECONDS = 8
ADVENTURE_READS = {('master', 'getClientRpgUserInfo'), ('master', 'getTeamInfo'),
                   ('master', 'getRpgArenaInfo'), ('master', 'getFavoriteBean'),
                   ('master', 'getRpgCoreSystemInfo'),
                   ('rpg', 'getRpgRoomList')}

AGENT = r'''
'use strict';
const ws = Process.getModuleByName('ws2_32.dll');
const abi = Process.arch === 'ia32' ? 'stdcall' : 'default';
const peer = new NativeFunction(ws.getExportByName('getpeername'), 'int',
    ['pointer', 'pointer', 'pointer'], {abi:abi, scheduling:'exclusive'});
const closeSocket = new NativeFunction(ws.getExportByName('closesocket'), 'int', ['pointer'], abi);
let active = true;
const peers = new Map();
let nextSocketToken = 0;
let lastSendResult = null;
function peerInfo(socket) {
    const key = socket.toString();
    if (peers.has(key)) return peers.get(key);
    const address = Memory.alloc(32), size = Memory.alloc(4);
    size.writeInt(32);
    const connected = peer(socket, address, size) === 0;
    const family = connected ? address.readU16() : 0;
    const ok = connected && (family === 2 || family === 23);
    if (!ok) return null;
    const info = {socket: key, port: address.add(2).readU8() * 256 + address.add(3).readU8(),
                  token: ++nextSocketToken};
    peers.set(key, info);
    return info;
}
function capturePeer(args) {
    this.peer = active ? peerInfo(args[0]) : null;
    this.buffer = args[1];
}
function emit(info, buffer, length, direction) {
    // Another thread can close and reuse the handle before this hook returns.
    if (!active || !info || length <= 0 || length > 16777216 || peers.get(info.socket) !== info) return;
    if (info.port > 0) {
        send({kind:'bytes', socket:info.socket, port:info.port, socket_token:info.token, direction:direction},
             buffer.readByteArray(length));
    }
}
const nativeSend = new NativeFunction(ws.getExportByName('send'), 'int', ['pointer','pointer','int','int'],
    {abi:abi, scheduling:'exclusive'});
const sending = Interceptor.attach(ws.getExportByName('send'), {
    onEnter(args) { capturePeer.call(this, args); },
    onLeave(result) { emit(this.peer, this.buffer, result.toInt32(), 'out'); }
});
const receiving = Interceptor.attach(ws.getExportByName('recv'), {
    onEnter(args) { if (!(args[3].toInt32() & 2)) capturePeer.call(this, args); },
    onLeave(result) { emit(this.peer, this.buffer, result.toInt32(), 'in'); }
});
const closing = Interceptor.attach(ws.getExportByName('closesocket'), {
    onEnter(args) {
        const key=args[0].toString(); peers.delete(key);
        if (active) send({kind:'closed',socket:key});
    }
});
function sendPacket({socket, bytes, socket_token, expires_at}) {
    const info = peers.get(socket);
    if (!active || !info || info.port <= 0 || info.token !== socket_token ||
        !Number.isFinite(expires_at) || Date.now() >= expires_at ||
        !Array.isArray(bytes) || bytes.length === 0 || bytes.length > 1024) return 'not_sent';
    const buffer = Memory.alloc(bytes.length);
    buffer.writeByteArray(bytes);
    if (Date.now() >= expires_at) return 'not_sent';
    const count = nativeSend(ptr(socket), buffer, bytes.length, 0);
    if (count === bytes.length) return 'sent';
    if (count > 0) closeSocket(ptr(socket));  // A partial frame cannot be left in the stream.
    return 'unknown';
}
function receivePacket() {
    recv('send_packet', message => {
        receivePacket();
        const {request_id} = message;
        if (request_id != null && (!Number.isSafeInteger(request_id) || request_id <= 0)) return;
        let outcome = 'unknown';
        try { outcome = sendPacket(message); }
        catch (error) { /* A native exception cannot prove whether any bytes were sent. */ }
        if (request_id != null) {
            lastSendResult = {kind:'send_result', request_id, outcome};
            send(lastSendResult);
        }
    });
}
function receiveReceiptQuery() {
    recv('send_receipt', ({request_id}) => {
        receiveReceiptQuery();
        if (lastSendResult !== null && lastSendResult.request_id === request_id)
            send(lastSendResult);
    });
}
receivePacket();
receiveReceiptQuery();
rpc.exports = {
    dispose() {
        active=false; sending.detach(); receiving.detach(); closing.detach();
        Interceptor.flush();
    }
};
send({kind:'agent_ready'});
'''

MASTER_MARKERS = {'getOnlineFriend', 'getOnlineTeamMember', 'getClientRpgUserInfo',
                  'callbackGetClientRpgUserInfo', 'callBackGetUserDataByLogin', 'onGetTeamInfo',
                  'callbackGetGameChannelServerInfo', 'callBackLoginSuccess',
                  'applyChatWindowId', 'callbackApplyChatWindowId', 'callbackUpdateRpgTask',
                  'onPushMessageByBugleType', 'callbackGetRpgAdventureEvent', 'loginBattle',
                  'callbackGetRpgTeamInfo', 'onGetHallConfig', 'callbackLoginBattle',
                  'getGameChannelServerInfo', 'getRpgAdventureEvent', 'fetchRpgAdventureReward',
                  'callbackFetchRpgAdventureReward', 'claimMonthlyCardPack',
                  'callbackClaimMonthlyCardPack', 'kingScuffleStartAfk',
                  'completeTask', 'callbackCompleteRpgTask', 'getWeeklyActiveTask',
                  'callbackGetWeeklyActiveTaskNew', 'callbackGetWeeklyActiveTask',
                  'callbackStartKingScuffleAfk', 'callbackStopKingScuffleAfk',
                  'callbackSyncUserKingScuffle'}
# 冒险日志与月卡福利：请求/回包名与参数来自 ABC 静态取证（adventure-rewards）。
REWARD_MARKERS = {'getRpgAdventureEvent', 'callbackGetRpgAdventureEvent', 'fetchRpgAdventureReward',
                  'callbackFetchRpgAdventureReward', 'callbackRecoverRpgAdventureEvent',
                  'modifyRpgAdventureLogRewardList',
                  'callbackModifyRpgAdventureLogRewardList', 'claimMonthlyCardPack',
                  'callbackClaimMonthlyCardPack', 'callbackCompleteRpgTask',
                  'callbackGetWeeklyActiveTaskNew', 'callbackGetWeeklyActiveTask',
                  'onUserEtherBeanInfo', 'onGiveTitaniumGift',
                  'callbackUserEtherBeanInfo', 'callbackGiveTitaniumGift',
                  'callbackTitaniumStatePush', 'callbackSyncEtherCalcStatus',
                  'callbackNewSignInInfo', 'callbackNewSignIn', 'callbackGetMailList',
                  'callbackReadAndFetchAllMail', 'onGetCustomAvailableActivityList',
                  'callbackCheckActivityLogicConditions', 'callbackPlayActivityNew'}
HOMELAND_MESSAGES = {'callbackGetHomelandBuildData', 'callbackGetGameCoolDownInfo',
                     'onGameCoolDownChanged', 'callbackMakeHomelandFormula',
                     'callbackAcquireHomelandFormula', 'callbackAcquireHomelandBox',
                     'onAddStorage', 'onDeleteStorage', 'callBackSyncServerTime'}
RPG_MARKERS = {'callbackEnterRpgServerSuccess', 'callbackGetRpgRoomList',
               'callbackAddRpgRoom', 'callbackDeleteRpgRoom', 'callbackUpdateRpgRoom',
               # 已经连上冒险频道但握手在我们挂接之前就完成时，用读请求确认身份。
               'callbackGetRpgTeamInfo'}
MASTER_MESSAGES = {'callbackGetClientRpgUserInfo', 'onGetTeamInfo', 'callBackGetUserDataByLogin', 'onGetHallConfig',
                   'callBackLoginSuccess', 'callbackStartKingScuffleAfk',
                   'callbackStopKingScuffleAfk', 'callbackSyncUserKingScuffle'}
RPG_MESSAGES = {'callbackGetRpgRoomList', 'callbackAddRpgRoom', 'callbackDeleteRpgRoom',
                'callbackUpdateRpgRoom', 'callbackEnterRpgServerSuccess', 'callbackCreateRpgTeam',
                'callbackChangeRpgTeam', 'callbackJoinRpgRoom', 'callbackLeaveRpgTeam',
                'callBackStartRpgGame', 'callbackRpgTeamChangeStatus',
                'callbackRpgUserChangeInGameServer', 'callBackBattleEnd', 'callbackJoinRpgTeam'}
FOREVER_MESSAGES = {'callbackGetForeverLandUserBean', 'callbackGetForeverLandPickBeans',
                    'callbackPickForeverLandItem'}
NORMAL_MESSAGES = {'callEnterChannelSuccess', 'callBackShowRoomList', 'callBackJoinRoom',
                   'callBackFastJoinRoomIsFail', 'callBackStartGame', 'callBackStartGameFail',
                   'callBackBattleEnd', 'callBackLeaveRoom', 'callBackWasKickedRoom',
                   'callbackBattleCancel', 'callBackRefreshCurrentRoom',
                   'callBackChangeTeam', 'callBackChangeGameToObserver', 'callBackRefreshUser', 'callBackUserJoin',
                   'callBackUserLeave', 'callBackUserWasKicked',
                   'callBackRoomNotExist', 'callBackRoomFull', 'callBackRoomBlackUser'}
MASTER_MARKERS |= {'getRoomChannel', 'callChannelList', 'getActivityDrawTasks', 'callbackGetActivityDrawTasks'}
MASTER_MESSAGES |= {'callChannelList', 'callbackGetActivityDrawTasks', 'callbackGetMyRankOverviewInfo'}
MASTER_MARKERS |= {'raidRpgBattleField', 'callbackRaidRpgBattleField', 'useStorageItem', 'callbackUseStorageItem'}
MASTER_MESSAGES |= {'callbackRaidRpgBattleField', 'callbackUseStorageItem', 'onChangeRpgBeanPropertyValue'}
MASTER_MARKERS |= {'getRpgArenaInfo', 'callBackGetRpgArenaInfo', 'resetRpgArenaData', 'callbackResetRpgArenaData'}
MASTER_MESSAGES |= {'callBackGetRpgArenaInfo', 'callbackResetRpgArenaData'}
MASTER_MARKERS |= {'getExpeditionTaskBeans', 'callbackGetExpeditionTaskBeans',
                   'queryExpeditionConditions', 'callbackQueryExpeditionConditions',
                   'getUpgradeInfo', 'callbackGetUpgradeInfo', 'expediteTask',
                   'callbackExpediteTask', 'acquireExpeditionReward', 'callbackAcquireExpeditionReward'}
MASTER_MESSAGES |= {'callbackGetExpeditionTaskBeans', 'callbackQueryExpeditionConditions',
                    'callbackGetUpgradeInfo', 'callbackExpediteTask', 'callbackAcquireExpeditionReward'}
MASTER_MARKERS |= {'getGlobalRoomChannel', 'callbackGetGlobalRoomChannel'}
MASTER_MESSAGES |= {'callbackGetGlobalRoomChannel'}
MASTER_MESSAGES |= {'callbackGetRpgCoreSystemInfo', 'callbackStrengthCoreLv', 'onUpdateRpgBody'}
MASTER_MARKERS |= {'getFavoriteBean', 'callbackGetFavoriteBean', 'activeFavorite',
                   'callbackActiveFavorite', 'exchangeStorageItem', 'onExchangeStorageItem', 'callbackValidateSecPsw'}
MASTER_MESSAGES |= {'callbackGetFavoriteBean', 'callbackActiveFavorite', 'onExchangeStorageItem',
                    'onAddStorage', 'onDeleteStorage', 'callbackUpdateStorages', 'callbackValidateSecPsw'}


class GameRuntimeFailure(RuntimeError):
    """A live game operation failed and needs a fresh workflow run."""


class LobbyAttachTransportError(GameRuntimeFailure):
    """The native lobby attachment failed at the transport boundary."""


class LobbyDetachPending(RuntimeError):
    """The retired lobby's native detach has yet to finish."""


class NativeSendUncertain(GameRuntimeFailure):
    """The current transport is fenced because delivery could not be confirmed."""


class NativeReadReceiptTimeout(NativeSendUncertain):
    """A read exhausted its receipt wait without evidence that it was sent."""


class SendContextChanged(InterruptedError):
    """The request was rejected before transmission because its execution context changed."""


class NativeSendNotSent(SendContextChanged):
    """The game-side bridge confirmed that it did not write the request."""


@dataclass
class _NormalAdmission:
    channel_id: int
    port: int
    account: tuple
    result: int | None = None
    socket: object = None
    token: int | None = None
    posted: bool = False
    previous_target: tuple | None = None


@dataclass
class _NormalChannel:
    channel_id: int
    account: tuple
    socket: object
    token: int


@dataclass
class _NormalSearch:
    mode_id: int
    account: tuple
    room_ids: frozenset | None = None
    posted: bool = False
    abandoned: bool = False
    rows: list | None = None


@dataclass(repr=False)
class _RiftIdentityQuery:
    account: tuple
    profile: tuple
    stopped: threading.Event
    deadline: float | None = None


class _SendReceipt:
    def __init__(self, script, request_id):
        self.script = script
        self.request_id = request_id
        self.outcome = None
        self.ready = threading.Event()


class _BridgeInbox:
    """Keep packet decoding off Frida's RPC reply thread, in arrival order."""

    MAX_BYTES = 32 * 1024 * 1024
    MESSAGE_OVERHEAD = 1024  # Budget for the Frida envelope and queue entry, even without binary data.

    def __init__(self, deliver, fail):
        self._deliver = deliver
        self._fail = fail
        self._condition = threading.Condition()
        self._pending = deque()
        self._pending_cost = 0
        self._closed = False
        self._overflow_reason = ''
        self.failed = threading.Event()
        threading.Thread(target=self._run, name='MacroFlowBridgeDecode', daemon=True).start()

    def submit(self, message, data):
        cost = self.MESSAGE_OVERHEAD + (len(data) if data is not None else 0)
        with self._condition:
            if self._closed or self.failed.is_set():
                return
            backlog_cost = self._pending_cost + cost
            if backlog_cost > self.MAX_BYTES:
                self._overflow_reason = (
                    f'后台通信解码积压过大（{len(self._pending) + 1} 条消息，'
                    f'估算 {backlog_cost / (1024 * 1024):.1f} MiB），已停用本次连接'
                )
                self.failed.set()
                self._pending.clear()
                self._pending_cost = 0
            else:
                self._pending.append((message, data, cost))
                self._pending_cost = backlog_cost
            self._condition.notify()

    def close(self):
        with self._condition:
            self._closed = True
            self._pending.clear()
            self._pending_cost = 0
            self._condition.notify()

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self.failed.is_set() or self._pending)
                if self._closed:
                    return
                if self.failed.is_set():
                    break
                message, data, cost = self._pending.popleft()
                self._pending_cost -= cost
            try:
                self._deliver(message, data)
            except Exception as exc:
                self.failed.set()
                self.close()
                self._fail(f'后台通信处理异常（{type(exc).__name__}）')
                return
        self._fail(self._overflow_reason)


def attach_with_retry(frida_module, pid, *, attempts: int = LOBBY_ATTACH_ATTEMPTS,
                      delay: float = LOBBY_ATTACH_RETRY_SECONDS, deadline=None, stopped=None):
    """frida.attach with a few quick retries.

    大厅刚起来时 Frida 那边还没就绪，attach 会抛 TransportError（界面上就是
    「后台通信尚未就绪」）；等几百毫秒再试通常就成功了，不必等下一轮轮询。
    """
    last_error = None
    attempts = max(1, int(attempts))
    for attempt in range(attempts):
        if stopped is not None and stopped.is_set():
            raise InterruptedError('大厅挂接已停止')
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('大厅挂接超时')
        try:
            return frida_module.attach(pid)
        except frida_module.TransportError as exc:
            last_error = exc
            if attempt + 1 >= attempts:
                break
            seconds = max(0.0, float(delay))
            if deadline is not None:
                seconds = min(seconds, max(0., deadline - time.monotonic()))
            time.sleep(seconds)
    raise last_error


class AdventureBridge:
    def __init__(self, receiver, *, after_restart=False, require_unity=True):
        self.receiver = receiver
        self.after_restart = after_restart
        self.require_unity = require_unity
        self.read_receipt_grace_seconds = None
        self.natural_login_seen = self.rpg_authenticated = False
        self.channel_entry_sent = False
        self._channel_entry_attempt = None
        self.on_rpg_disconnect = None
        self.keep_visit_on_rpg_close = None
        self.recover_idle_rpg_close = None
        self.defer_rpg_idle = None
        self.rpg_generation = 0
        self.rpg_idle_generation = None
        self.session = self.script = self.pid = None
        self.master_socket = self.rpg_socket = self.rpg_port = None
        self.festival_socket = self.festival_port = None
        self._festival_ready_at = 0.0
        self._festival_entry_target = None
        self._festival_probe_targets = {}
        self._retired_festival_tokens = {}
        self.socket_ports = {}
        self.socket_tokens = {}
        self.normal_socket = None
        self.normal_requested = False
        self.normal_channels = {}
        self._normal_login_generation = 0
        self._normal_catalog_account = None
        self._normal_admission = None
        self._normal_channel = None
        self._normal_search = None
        self._rift_identity_profile = self._rift_identity_query = None
        self.normal_probes = set()
        self.global_socket = None
        self.global_requested = False
        self.global_channels = {}
        self.global_probes = set()
        self.streams = {}
        self.heartbeat_sockets = set()
        self.chat_sockets = set()
        self.probed_sockets = set()
        self.master_probed_sockets = set()
        # 每个 socket 最后一条已解析的 RPC 名：探测失败后据此说明为何没有频道证据。
        self.last_rpc = {}
        self.lock = threading.RLock()
        self.error = ''
        self.battle_engine = None
        self.closed = False
        self.connection_lost = False
        self._network_failure = None
        self._network_channel = None
        self._messages = None
        self._write_lock = threading.Lock()
        self._receipt_lock = threading.Lock()
        self._send_ids = count(1)
        self._pending_receipt = None
        self._deferred_read = None
        self._retiring_read_receipt = None
        self._uncertain_script = None
        self._lifecycle_lock = threading.Lock()
        self._process_identity = None
        self._retiring_session = None
        self._retiring_process_identity = None
        self._retiring_detach = None
        self._retiring_detach_failed = False

    def connect(self, pid, *, expected_identity=None, deadline=None, stopped=None):
        with self._lifecycle_lock:
            self._connect(pid, expected_identity=expected_identity, deadline=deadline, stopped=stopped)

    @property
    def process_identity(self):
        return self._process_identity

    @property
    def native_operation_pending(self) -> bool:
        retirement = self._retiring_detach
        return (self._lifecycle_lock.locked() or self._retiring_session is not None
                and (retirement is None or retirement.pending))

    def _connect(self, pid, *, expected_identity=None, deadline=None, stopped=None):
        def remaining(limit):
            if stopped is not None and stopped.is_set():
                raise InterruptedError('大厅挂接已停止')
            seconds = limit if deadline is None else min(limit, deadline - time.monotonic())
            if seconds <= 0:
                raise GameRuntimeFailure('大厅账号确认总时限已到' if deadline is not None
                                         and time.monotonic() >= deadline else '未收到大厅通信脚本就绪确认')
            return seconds

        remaining(LOBBY_ATTACH_SECONDS)
        with self.lock:
            if self.closed or self.session is not None or self._retiring_session is not None:
                raise RuntimeError('挂接状态已变化或旧大厅会话尚未退出')
        from .game_network_watch import connection_failure_callback, game_channel_callback
        self._network_failure = connection_failure_callback(int(pid))
        self._network_channel = game_channel_callback(int(pid))
        try:
            import frida
            import pyamf  # noqa: F401 - fail before attaching if the decoder is missing
        except ImportError:
            raise RuntimeError('请先安装 requirements-adventure.txt 中的冒险插件依赖') from None
        pid = int(pid)
        process = psutil.Process(pid)
        if process.name().lower() != 'airlobbypreloader.exe':
            raise ValueError('目标必须是游戏大厅 AirLobbyPreloader')
        try:
            created_at = process.create_time()
        except (psutil.AccessDenied, OSError):
            created_at = None
        if expected_identity is not None and (created_at is None or (pid, created_at) != expected_identity):
            raise GameRuntimeFailure('原游戏大厅进程已变化或无法验证')
        self.error = ''
        try:
            with frida_native_deadline(remaining(LOBBY_ATTACH_SECONDS), '大厅挂接超时'):
                session = attach_with_retry(frida, pid, deadline=deadline, stopped=stopped)
        except TimeoutError as exc:
            raise GameRuntimeFailure('大厅挂接超时') from exc
        except frida.ProcessNotFoundError as exc:
            raise GameRuntimeFailure('大厅进程在挂接前已关闭') from exc
        except frida.TransportError as exc:
            raise LobbyAttachTransportError(
                f'未能挂接游戏大厅，后台通信尚未就绪（已重试 {LOBBY_ATTACH_ATTEMPTS} 次，稍后自动重试）') from exc
        process_identity = None
        try:
            remaining(AGENT_READY_SECONDS)
            if created_at is not None:
                # Verify the PID still refers to the process that was checked before attach.
                try:
                    current_created_at = psutil.Process(pid).create_time()
                except psutil.NoSuchProcess as exc:
                    raise GameRuntimeFailure('大厅进程已变化') from exc
                except (psutil.AccessDenied, OSError) as exc:
                    if expected_identity is not None:
                        raise GameRuntimeFailure('挂接后无法验证原游戏大厅进程') from exc
                else:
                    if current_created_at != created_at:
                        raise GameRuntimeFailure('大厅进程已变化')
                    process_identity = (pid, created_at)
            ready_deadline = time.monotonic() + remaining(AGENT_READY_SECONDS)
            try:
                with frida_native_deadline(remaining(ready_deadline - time.monotonic()), '大厅通信脚本创建超时'):
                    script = session.create_script(AGENT)
            except TimeoutError as exc:
                raise GameRuntimeFailure('大厅通信脚本创建超时') from exc
            with self.lock:
                if self.closed or self.session is not None:
                    raise RuntimeError('挂接状态已变化')
                self._messages = _BridgeInbox(
                    lambda message, data: self._message(message, data, source_session=session),
                    lambda reason: self._message_failed(reason, session),
                )
                inbox = self._messages
                self.session, self.script, self.pid = session, script, pid
                self._process_identity = process_identity
            started = threading.Event()
            startup_error = []

            def detached(*args):
                try:
                    self._detached(*args, source_session=session)
                finally:
                    started.set()

            def message_received(message, data):
                payload = message.get('payload')
                if (message.get('type') == 'send' and isinstance(payload, dict)
                        and payload.get('kind') == 'agent_ready'):
                    started.set()
                    return
                if message.get('type') == 'error' and not started.is_set():
                    startup_error.append(str(message.get('description') or '未知脚本错误'))
                    started.set()
                self._on_script_message(message, data, source_script=script, inbox=inbox)

            session.on('detached', detached)
            script.on('message', message_received)
            try:
                with frida_native_deadline(remaining(ready_deadline - time.monotonic()), '大厅通信脚本加载超时'):
                    script.load()
            except TimeoutError as exc:
                raise GameRuntimeFailure('大厅通信脚本加载超时') from exc
            while not started.is_set():
                started.wait(min(.1, remaining(ready_deadline - time.monotonic())))
            remaining(AGENT_READY_SECONDS)
            if startup_error:
                raise RuntimeError(startup_error[0])
            with self.lock:
                if self.closed or self.session is not session:
                    raise GameRuntimeFailure('挂接状态已变化')
                if inbox.failed.is_set():
                    raise GameRuntimeFailure(self.error or '大厅通信脚本初始化期间接收失败')
        except Exception as exc:
            self._retiring_session = session
            self._retiring_process_identity = process_identity
            try:
                self._detach_retired_session(timeout=None if deadline is None else max(0., deadline - time.monotonic()))
            except Exception as detach_error:
                error_type = GameRuntimeFailure if isinstance(exc, GameRuntimeFailure) else RuntimeError
                raise error_type(f'{exc}；旧大厅会话分离尚未确认') from detach_error
            finally:
                self._detached(source_session=session)
            if self.error and not isinstance(exc, GameRuntimeFailure):
                raise RuntimeError(self.error) from exc
            raise

    def _detached(self, *args, source_session=None):
        with self.lock:
            if source_session is not None and self.session is not source_session:
                return
            if self._messages is not None:
                self._messages.close()
                self._messages = None
            self._cancel_send(self.script)
            self._uncertain_script = None
            self.connection_lost = True
            self.battle_engine = None
            self.natural_login_seen = self.rpg_authenticated = False
            self._set_channel_entry_sent(False)
            self.session = self.script = self.pid = None
            self._process_identity = None
            self.master_socket = self.rpg_socket = self.rpg_port = None
            self.festival_socket = self.festival_port = None
            self._festival_entry_target = None
            self._festival_probe_targets.clear()
            self._retired_festival_tokens.clear()
            self.socket_ports.clear()
            self.socket_tokens.clear()
            self.normal_socket = None
            self.normal_requested = False
            self.normal_channels.clear()
            self._normal_catalog_account = self._normal_admission = None
            self._normal_channel = self._normal_search = None
            self._rift_identity_profile = self._rift_identity_query = None
            self.normal_probes.clear()
            self.global_socket = None
            self.global_requested = False
            self.global_channels.clear()
            self.global_probes.clear()
            self.streams.clear()
            self.heartbeat_sockets.clear()
            self.chat_sockets.clear()
            self.probed_sockets.clear()
            self.master_probed_sockets.clear()
            self.last_rpc.clear()
            self.receiver.invalidate('大厅连接已断开，等待重新进入冒险大厅')

    def socket_closed(self, socket):
        with self.lock:
            admission = self._normal_admission
            switching_normal = (admission is not None and admission.posted
                                and admission.account == self._normal_account()
                                and admission.previous_target == self._send_target(socket))
            preserve_account = self.master_socket is not None and socket != self.master_socket
            rpg_closed = socket is not None and socket == self.rpg_socket
            reason = '冒险连接切换，等待重新取得账号和房间数据'
            recoverable_rpg = not self.closed and rpg_closed and preserve_account
            keep_visit = (recoverable_rpg
                          and self.keep_visit_on_rpg_close is not None and self.keep_visit_on_rpg_close(self))
            recovering_idle = (recoverable_rpg and not keep_visit and self.recover_idle_rpg_close is not None
                               and self.recover_idle_rpg_close(self, reason))
            self.heartbeat_sockets.discard(socket)
            self.chat_sockets.discard(socket)
            self.probed_sockets.discard(socket)
            self.master_probed_sockets.discard(socket)
            self.last_rpc.pop(socket, None)
            self.socket_ports.pop(socket, None)
            self.socket_tokens.pop(socket, None)
            self._festival_probe_targets.pop(socket, None)
            self._retired_festival_tokens.pop(socket, None)
            self.normal_probes.discard(socket)
            self.global_probes.discard(socket)
            for direction in ('in', 'out'):
                self.streams.pop((socket, direction), None)
            if socket in (self.master_socket, self.rpg_socket):
                self.connection_lost = True
                if not self.closed and not (keep_visit or recovering_idle) and self._network_failure is not None:
                    self._network_failure('大厅账号连接已断开' if socket == self.master_socket else '冒险频道连接已断开')
                if socket == self.master_socket:
                    self.battle_engine = None
                    self.master_socket = None
                    self.natural_login_seen = False
                    self._invalidate_festival_account()
                    self._invalidate_normal_account()
                if rpg_closed:
                    self.rpg_socket = None
                    self.rpg_authenticated = False
                    self.rpg_generation += 1
                    self.rpg_idle_generation = None
                if keep_visit or recovering_idle:
                    self._set_channel_entry_sent(False)
                elif rpg_closed and preserve_account and self.on_rpg_disconnect is not None:
                    self._set_channel_entry_sent(False)
                    self.on_rpg_disconnect(self, reason)
                else:
                    self.receiver.invalidate(reason, preserve_account=preserve_account)
            if socket == self.festival_socket:
                self.festival_socket = self.festival_port = None
                self._festival_entry_target = None
                self.receiver.invalidate('永恒之境采集频道已断开', preserve_account=True)
            if socket == self.normal_socket:
                self.normal_socket = None
                self._normal_channel = None
                if not switching_normal:
                    self.receiver.invalidate('普通游戏频道已断开', preserve_account=True)
            if socket == self.global_socket:
                self.global_socket = None
                self.receiver.invalidate('跨服游戏频道已断开', preserve_account=True)

    def observe(self, socket, direction, obj, port):
        self.socket_ports[socket] = port
        name = obj.get('functionName')
        if direction == 'in' and name in ('onSearchRoomListAllChannel', 'onRefreshRoomStatus'):
            self._receive_normal_search(socket, obj)
        if (self.global_requested and socket == self.master_socket and direction == 'in'
                and name == 'callbackGetGlobalRoomChannel'):
            values = arguments(obj)
            if len(values) == 1 and isinstance(values[0], (list, tuple)):
                self.global_channels = {row['id']: row['port'] for row in values[0]
                    if isinstance(row, Mapping) and type(row.get('id')) is int
                    and type(row.get('port')) is int and 0 < row['port'] <= 65535}
        if (self.global_requested and self.global_socket is None and direction == 'in'
                and name == 'callBackShowRoomList' and socket in self.global_probes):
            values = arguments(obj)
            if (len(values) == 2 and type(values[1]) is int
                    and self.global_channels.get(values[1]) == port
                    and socket not in (self.master_socket, self.rpg_socket, self.festival_socket, self.normal_socket)):
                self.global_socket = socket
        if (self.normal_requested and socket == self.master_socket and direction == 'in'
                and name == 'callChannelList'):
            values = arguments(obj)
            if len(values) == 2 and isinstance(values[0], (list, tuple)):
                self.normal_channels = {row['id']: row['port'] for row in values[0]
                    if isinstance(row, Mapping) and type(row.get('id')) is int
                    and type(row.get('port')) is int and 0 < row['port'] <= 65535}
                self._normal_catalog_account = self._normal_account()
        admission = self._normal_admission
        if (admission is not None and admission.posted and direction == 'in'
                and self._normal_account() == admission.account):
            # A channel switch may replace the socket before the new client
            # connection reports callEnterChannelSuccess. Keep the admission
            # alive and let the replacement socket claim it.
            if (admission.socket is not None
                    and self.socket_tokens.get(admission.socket) != admission.token):
                admission.socket = admission.token = None
            if name == 'onChannelAvaliable' and socket == self.master_socket and admission.result is None:
                values = arguments(obj)
                if len(values) == 2 and type(values[0]) is int and values[0] == admission.channel_id:
                    if type(values[1]) is int:
                        admission.result = values[1]
            elif (name == 'callEnterChannelSuccess' and admission.result == 1
                    and port == admission.port
                    and socket not in (self.master_socket, self.rpg_socket, self.festival_socket, self.global_socket)
                    and self.socket_tokens.get(socket) is not None):
                values = arguments(obj)
                if (len(values) == 2 and type(values[1]) is int and values[1] == admission.channel_id
                        and type(values[0]) is int):
                    if values[0] == 1:
                        if admission.socket is None:
                            admission.socket, admission.token = socket, self.socket_tokens[socket]
                            if admission.previous_target == self._send_target(self.normal_socket):
                                self.normal_socket = self._normal_channel = None
                            # A list requested before this login might have gone unanswered.
                            self.normal_probes.discard(socket)
                    else:
                        admission.result = values[0]
        if (self.normal_requested and self.normal_socket is None and direction == 'in'
                and name == 'callBackShowRoomList' and (socket in self.normal_probes or admission is not None)):
            values = arguments(obj)
            valid_reply = (
                len(values) == 2 and type(values[1]) is int
                and isinstance(values[0], (Mapping, list, tuple))
                and self.normal_channels.get(values[1]) == port
                and socket not in (self.master_socket, self.rpg_socket, self.festival_socket, self.global_socket)
            )
            admitted = False
            if len(values) == 2 and type(values[1]) is int:
                admitted = (
                    admission is None
                    or (
                        admission.account == self._normal_account()
                        and admission.result == 1
                        and admission.channel_id == values[1]
                        and (
                            admission.socket is None
                            or (
                                admission.socket == socket
                                and admission.token == self.socket_tokens.get(socket)
                            )
                        )
                    )
                )
            if valid_reply and admitted:
                self.normal_socket = socket
                token = self.socket_tokens.get(socket)
                if token is not None and self._normal_catalog_account == self._normal_account():
                    self._normal_channel = _NormalChannel(values[1], self._normal_account(), socket, token)
        if isinstance(name, str):
            self.last_rpc[socket] = name
            self._trace_rpc(socket, direction, name, obj)
        if direction == 'out' and name == 'heartBeat':
            self.heartbeat_sockets.add(socket)
        if direction == 'in' and name == 'onSyncNewMessage':
            self.chat_sockets.add(socket)
        rpg_channel = False
        if name == 'callbackGetGameChannelServerInfo' and direction == 'in':
            values = arguments(obj)
            self._trace_channel_entry('in', values)
            if (socket == self.master_socket and self._festival_entry_target == self._send_target(socket)
                    and len(values) == 2 and values[0] == 1
                    and isinstance(values[1], Mapping) and values[1].get('type') == 'festival'):
                festival_port = int(values[1]['port'])
                if festival_port != self.festival_port:
                    # The native client connects and logs in after endpoint assignment.
                    self._festival_ready_at = time.monotonic() + _FESTIVAL_READY_SECONDS
                self.festival_port = festival_port
            if (len(values) > 1 and values[0] == 1 and isinstance(values[1], Mapping)
                    and values[1].get('type') == 'rpg'):
                self.rpg_port = int(values[1]['port'])
                self._set_channel_entry_sent(True)
                # 官方频道表声明了 rpg 端口：连到该端口的 socket 就是冒险频道，
                # 用户已在大厅里时 rpg_socket 常由这一条建立，而不必等房间列表。
                rpg_channel = port == self.rpg_port
        if direction == 'in' and name == 'callbackGetForeverLandUserBean':
            target = self._festival_probe_targets.get(socket)
            if (target is not None and target == self._send_target(socket)
                    and self._festival_candidate(socket, self._festival_entry_target)):
                self.festival_socket = socket
        own_probe = (direction == 'out' and name == 'getClientRpgUserInfo'
                     and socket in self.master_probed_sockets)
        if self.master_socket is None and socket != self.rpg_socket and name in MASTER_MARKERS and not own_probe:
            self.master_socket = socket
        if self.rpg_socket is None and socket != self.master_socket and (
                name in RPG_MARKERS or rpg_channel
                or (self.rpg_port is not None and port == self.rpg_port)):
            self.rpg_socket = socket
        if self.master_socket is not None and self.rpg_socket is not None:
            self.connection_lost = False
        if self._network_channel is not None and socket in (self.master_socket, self.rpg_socket):
            self._network_channel(port)
        if socket == self.master_socket:
            if direction == 'out' and name == 'getGameChannelServerInfo':
                values = arguments(obj)
                self._trace_channel_entry('out', values)
                if values and values[0] == 'rpg':
                    self._set_channel_entry_sent(True)
            if direction == 'out' and name == 'loginBattle':
                values = arguments(obj)
                engine = values[1] if len(values) > 1 else None
                if type(engine) is not int or engine not in (0, 1):
                    raise ValueError('无法识别客户端战斗引擎参数')
                self.battle_engine = engine
                if engine == 0 and self.require_unity:
                    self.error = ('客户端实际请求了 Flash 战斗引擎，未启动 Unity；自动进房已停止。'
                                  '冒险频道连接不代表本地冒险模式已初始化，不能视为进战成功')
                    self.receiver.stop()
                    self.receiver.status = self.error
            if direction == 'in' and name in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
                self._invalidate_festival_account()
                self._invalidate_normal_account()
                values = arguments(obj)
                if values and isinstance(values[0], Mapping):
                    self.natural_login_seen |= bool(values[0].get('characterId') or values[0].get('userId'))
        if direction == 'in' and socket == self.rpg_socket and name in RPG_MARKERS:
            self.rpg_authenticated = True
            if name == 'callbackEnterRpgServerSuccess' and (
                    self.on_rpg_disconnect is not None or self.defer_rpg_idle is not None):
                values = arguments(obj)
                self.rpg_idle_generation = self.rpg_generation if values and values[0] is False else None
                if self.rpg_idle_generation is not None and self.defer_rpg_idle is not None and self.defer_rpg_idle():
                    return
        if direction == 'in' and ((socket == self.master_socket and name in MASTER_MESSAGES | REWARD_MARKERS | HOMELAND_MESSAGES)
                                   or (socket == self.rpg_socket and name in RPG_MESSAGES)
                                   or (socket == self.festival_socket and name in FOREVER_MESSAGES)
                                   or (socket in (self.normal_socket, self.global_socket) and name in NORMAL_MESSAGES)):
            rift_profile = socket == self.master_socket and name == 'callbackGetClientRpgUserInfo'
            previous_profile = getattr(self.receiver, 'raw_player', None) if rift_profile else None
            if getattr(self.receiver, 'channel_receipts', False) is True:
                kind = ('global' if socket == self.global_socket else 'normal' if socket == self.normal_socket
                        else 'master' if socket == self.master_socket else 'rpg' if socket == self.rpg_socket else 'festival')
                self.receiver.receive(obj, channel_kind=kind, channel_socket=socket)
            else:
                self.receiver.receive(obj)
            if rift_profile and getattr(self.receiver, 'raw_player', None) is not previous_profile:
                profile = getattr(self.receiver, 'rift_identity_profile', None)
                self._rift_identity_profile = (self._normal_account(), profile) if type(profile) is tuple else None
            if socket == self.master_socket and name == 'callbackGetMyRankOverviewInfo':
                self._receive_rift_identity(obj)

    def _on_script_message(self, message, data, *, source_script, inbox=None):
        payload = message.get('payload')
        if message.get('type') == 'send' and isinstance(payload, dict) and payload.get('kind') == 'engine_probe':
            import os
            path = os.environ.get("MACROFLOW_RPC_TRACE")
            if path:
                try:
                    with open(path, "a", encoding="utf-8") as handle:
                        handle.write(f"{time.strftime('%H:%M:%S')} probe found={payload.get('found')} {payload.get('hex', '')[:400]}\n")
                except OSError:
                    pass
            return
        if message.get('type') == 'send' and isinstance(payload, dict) and payload.get('kind') == 'send_result':
            outcome = payload.get('outcome')
            request_id = payload.get('request_id')
            with self._receipt_lock:
                receipt = self._pending_receipt
                retiring = self._retiring_read_receipt
                if (retiring is not None and retiring.script is source_script
                        and retiring.request_id == request_id):
                    receipt = retiring
                if (receipt is not None and receipt.script is source_script
                        and (not receipt.ready.is_set() or receipt is retiring and receipt.outcome is None)
                        and type(request_id) is int and receipt.request_id == request_id
                        and outcome in ('sent', 'not_sent', 'unknown')):
                    receipt.outcome = outcome
                    receipt.ready.set()
            return
        if inbox is not None:
            inbox.submit(message, data)

    def _cancel_send(self, script, *, recover_read=False):
        with self._receipt_lock:
            receipt = self._pending_receipt
            if recover_read:
                retiring = self._retiring_read_receipt
                if retiring is None and self._deferred_read is not None:
                    retiring = receipt
                if retiring is not None and retiring.outcome == 'unknown':
                    raise GameRuntimeFailure('本地发送回执超时后收到未知发送结果')
                self._retiring_read_receipt = retiring
            if receipt is not None and receipt.script is script:
                receipt.ready.set()
                if self._deferred_read is not None:
                    self._deferred_read = self._pending_receipt = None

    def _notify_send_failure(self):
        notify = getattr(type(self.receiver), 'transport_failed', None)
        if callable(notify):
            notify(self.receiver, self)
        else:
            self.receiver.stop()

    def _message_failed(self, reason, source_session):
        with self.lock:
            if self.closed or self.session is not source_session:
                return
            self.error = reason
            self.connection_lost = True
            self.receiver.stop()
            self.receiver.invalidate(reason)

    def _message(self, message, data, *, source_session=None):
        with self.lock:
            if self.closed or (source_session is not None and self.session is not source_session):
                return
            if message.get('type') == 'error':
                detail = str(message.get('description') or '未知脚本错误')
                self.error = f'后台通信桥接失败：{detail}'
                self.receiver.stop()
                self.master_socket = self.rpg_socket = self.festival_socket = self.normal_socket = self.global_socket = None
                self.receiver.invalidate(self.error)
                return
            payload = message.get('payload') or {}
            socket = payload.get('socket')
            if payload.get('kind') == 'closed':
                self.socket_closed(socket)
                return
            direction = payload.get('direction')
            if payload.get('kind') != 'bytes' or not data or direction not in ('in', 'out'):
                return
            socket_token = payload.get('socket_token')
            if type(socket_token) is int and socket_token > 0:
                self.socket_tokens[socket] = socket_token
            key = (socket, direction)
            stream = self.streams.setdefault(key, FrameStream())
        # Only the inbox worker feeds this stream. Closing or rebinding can
        # remove it without waiting for a large room list to finish decoding.
        try:
            objects = stream.feed(data)
        except Exception as exc:
            with self.lock:
                if self.streams.get(key) is not stream:
                    return
                self.streams.pop(key)
                if socket in (self.master_socket, self.rpg_socket, self.festival_socket, self.normal_socket, self.global_socket):
                    self.master_socket = self.rpg_socket = self.festival_socket = self.normal_socket = self.global_socket = None
                    self._report_failure('报文解码失败', exc)
            return
        with self.lock:
            if self.streams.get(key) is not stream:
                return
            if self._messages is not None and self._messages.failed.is_set():
                return
            for obj in objects:
                try:
                    self.observe(socket, direction, obj, payload['port'])
                except Exception as exc:
                    self._report_failure('消息处理失败', exc, obj.get('functionName'))
                    return

    def _report_failure(self, stage, exc, name=None):
        # Store code locations and fixed protocol names, never packet contents,
        # exception values, account identifiers or authentication data.
        name = name if name in MASTER_MARKERS | RPG_MESSAGES | REWARD_MARKERS else None
        frames = traceback.extract_tb(exc.__traceback__)
        location = (f'{Path(frames[-1].filename).name}:{frames[-1].lineno}' if frames else '')
        detail = {'stage': stage, 'rpc': name, 'exception': type(exc).__name__, 'location': location}
        if exc.__cause__ is not None:
            detail['cause'] = type(exc.__cause__).__name__
        self.error = (f'失败步骤：冒险{stage}；已确认：'
                      + ' · '.join(filter(None, (name, type(exc).__name__, location)))
                      + '；具体原因未知。影响：自动进房已停止且不会重发；处理：检查客户端提示，保留错误记录供排查')
        try:
            target = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'MacroFlowStudio' / 'adventure-error.json'
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(detail, ensure_ascii=False), 'utf-8')
        except OSError:
            pass  # Diagnostics cannot interrupt stopping an uncertain request.
        self.receiver.stop()
        self.receiver.invalidate(self.error)

    def send(self, role, name, params, stopped, *, expected_context=None, before_post=None, post_scope=None,
             expected_target=None, read_deadline=None):
        """Queue one APC. Hold post_scope through validation and posting, then release it."""
        if name in ('getRpgCoreSystemInfo', 'strengthCoreLv') and role != 'master':
            raise ValueError('核心升级请求必须使用账号连接')
        if name == 'strengthCoreLv' and (before_post is None or post_scope is None):
            raise ValueError('核心升级必须在发送前验证实时材料')
        if name == 'updateRpgBody':
            if role != 'master':
                raise ValueError('超能强化必须使用账号连接')
            if before_post is None or expected_context is None:
                raise ValueError('超能强化必须在发送前验证实时账号状态')
        if ((name == 'roomList' and role not in ('normal', 'global'))
                or name in ('channelAvaliable', 'searchRoomListAllChannel', 'refreshRoomStatus')
                or (name == 'getReducedRankOverviewInfo' and role != 'master')
                or (name == 'leaveRpgTeam' and role != 'rpg')):
            raise ValueError('房间请求必须使用对应的已确认游戏频道')
        packet = encode_rpc(name, params)
        if stopped.is_set():
            raise SendContextChanged('已停止，请求尚未发送')
        with self.lock:
            if expected_context is not None and self.receiver.mutation_context() != expected_context:
                raise SendContextChanged('账号连接已变化，本次请求尚未发送')
            if role not in ('master', 'rpg', 'festival', 'normal', 'global'):
                raise ValueError('未知游戏通信频道')
            socket = {'rpg': self.rpg_socket, 'master': self.master_socket,
                      'festival': self.festival_socket, 'normal': self.normal_socket, 'global': self.global_socket}[role]
            target = self._send_target(socket)
            if expected_target is not None and target != expected_target:
                raise SendContextChanged('后台连接已变化，请求尚未发送')
            if self.closed or self.script is None or socket is None:
                raise GameRuntimeFailure('等待识别冒险连接，请先进入冒险大厅')
        def check_context():
            if self.receiver.mutation_context() != expected_context:
                raise SendContextChanged('账号连接已变化，本次请求尚未发送')
            return before_post is None or before_post()

        read = not params and (role, name) in ADVENTURE_READS
        self._trace_own_send(role, name, params)
        return self._send_packet(target, packet, stopped, operation=name, team_leave=name == 'leaveRpgTeam',
                                 recover_receipt=read, deadline=read_deadline if read else None,
                                 before_post=check_context if expected_context is not None else before_post,
                                 post_scope=post_scope)

    def _trace_own_send(self, role, name, params):
        """把我们自己注入的请求也写进 RPC 抓包文件（原生 send 不会被 recv 钩子看到）。"""
        import os
        path = os.environ.get("MACROFLOW_RPC_TRACE")
        if not path:
            return
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%H:%M:%S')} {role:8} our {name} {list(params)!r}\n")
        except OSError:
            return

    def _trace_rpc(self, socket, direction, name, obj):
        """MACROFLOW_RPC_TRACE=<路径> 时按连接记录每条 RPC 名与参数（排查建房/频道用）。"""
        import os
        path = os.environ.get("MACROFLOW_RPC_TRACE")
        if not path:
            return
        role = ("master" if socket == self.master_socket else
                "rpg" if socket == self.rpg_socket else
                "normal" if socket == self.normal_socket else
                "festival" if socket == self.festival_socket else "other")
        detail = ""
        if name in ("loginBattle", "callBackStartRpgGame", "createRpgRoom", "createRpgTeam",
                    "callbackCreateRpgRoom", "callbackCreateRpgTeam", "callbackLoginBattle",
                    "notUsePlotWeapon", "callbackNotUsePlotWeapon"):
            try:
                detail = f" {arguments(obj)!r}"[:220]
            except (TypeError, ValueError):
                detail = ""
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%H:%M:%S')} {role:8} {direction:3} {name}{detail}"
                             f"  [socket={socket!r}]\n")
        except OSError:
            return

    def _trace_channel_entry(self, direction, values):
        """把 getGameChannelServerInfo 的收发记到 .tmp/test-logs/channel-entry.log（排查频道登录用）。"""
        import os
        path = os.environ.get("MACROFLOW_CHANNEL_TRACE")
        if not path:
            return
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%H:%M:%S')} {direction} {values!r}\n")
        except OSError:
            return

    def _set_channel_entry_sent(self, sent):
        # A native observation or channel reset supersedes a provisional send.
        self.channel_entry_sent = sent
        self._channel_entry_attempt = None

    def enter_adventure(self, stopped, *, before_post=None, deadline=None):
        """Initialize the client's adventure channel once after confirming its home page."""
        if stopped.is_set():
            raise InterruptedError('已停止')
        with self.lock:
            if (self.closed or self.script is None or self.master_socket is None
                    or self.rpg_socket is not None or self.channel_entry_sent
                    or self.receiver.player is None or self.receiver.guild is None
                    or (self.after_restart and not self.natural_login_seen)
                    or (before_post is not None and not before_post())):
                return False
            if before_post is None:
                self._set_channel_entry_sent(True)
            target = self._send_target(self.master_socket)
        if before_post is None:
            self._send_packet(target, encode_channel_entry(), stopped)
            return True

        attempt = object()

        def ready():
            if (self.rpg_socket is not None or self.channel_entry_sent
                    or target != self._send_target(self.master_socket) or not before_post()):
                return False
            self.channel_entry_sent = True
            self._channel_entry_attempt = attempt
            return True

        not_sent = False
        try:
            return self._send_packet(target, encode_channel_entry(), stopped, before_post=ready,
                                     deadline=deadline) is not False
        except SendContextChanged:
            not_sent = True
            raise
        finally:
            with self.lock:
                if self._channel_entry_attempt is attempt:
                    if not_sent and target == self._send_target(self.master_socket):
                        self.channel_entry_sent = False
                    self._channel_entry_attempt = None

    def _invalidate_festival_account(self):
        if self._festival_entry_target is not None or self._festival_probe_targets:
            # A user-bean reply proves the channel type but does not carry account identity.
            self._retired_festival_tokens.update(self.socket_tokens)
        self.festival_socket = self.festival_port = self._festival_entry_target = None
        self._festival_probe_targets.clear()

    def enter_festival(self, stopped):
        """Let the client allocate/login its festival connection; never handle tokens."""
        if stopped.is_set():
            raise InterruptedError('已停止')
        with self.lock:
            if (self.closed or self.script is None or self.master_socket is None
                    or self.festival_socket is not None or self._festival_entry_target is not None):
                return False
            target = self._festival_entry_target = self._send_target(self.master_socket)
        try:
            sent = self._send_packet(target, encode_festival_entry(), stopped,
                                     before_post=lambda: self._festival_entry_target is target)
            if sent is False:
                raise SendContextChanged('采集大厅连接已变化，请求尚未发送')
        except SendContextChanged:
            with self.lock:
                if self._festival_entry_target is target:
                    self._festival_entry_target = None
            raise
        return True

    def _festival_candidate(self, socket, master_target):
        return (master_target is not None and master_target is self._festival_entry_target
                and self.master_socket is not None and master_target == self._send_target(self.master_socket)
                and self.festival_socket is None and self.festival_port is not None
                and self.socket_ports.get(socket) == self.festival_port
                and socket not in (self.master_socket, self.rpg_socket, self.normal_socket, self.global_socket)
                and self.socket_tokens.get(socket) != self._retired_festival_tokens.get(socket))

    def probe_festival(self, stopped):
        if stopped.is_set():
            raise InterruptedError('已停止')
        with self.lock:
            if (self.closed or self.script is None or self._uncertain_script is self.script
                    or time.monotonic() < self._festival_ready_at):
                return False
            master_target = self._festival_entry_target
            candidates = [socket for socket in self.socket_ports if socket not in self._festival_probe_targets
                          and self._festival_candidate(socket, master_target)]
            if not candidates:
                return False
            socket = min(candidates, key=str)
            # The reply has no request ID. One posted read per socket avoids
            # passing a late duplicate discovery reply to the normal refresh.
            target = self._festival_probe_targets[socket] = self._send_target(socket)

        def current_probe():
            return (self._festival_probe_targets.get(socket) is target and target == self._send_target(socket)
                    and self._festival_candidate(socket, master_target) and time.monotonic() >= self._festival_ready_at)

        try:
            sent = self._send_packet(target, encode_rpc('getForeverLandUserBean', []), stopped,
                                     before_post=current_probe)
            if sent is False:
                raise SendContextChanged('采集频道连接已变化，请求尚未发送')
        except SendContextChanged:
            with self.lock:
                if self._festival_probe_targets.get(socket) is target:
                    del self._festival_probe_targets[socket]
            raise
        return True

    def discover_normal(self, stopped):
        with self.lock:
            if self.normal_requested or self.master_socket is None or self.closed:
                return False
            self.normal_requested = True
        self.send('master', 'getRoomChannel', [], stopped)
        return True

    def _normal_account(self):
        return (self.session, self.master_socket, self.socket_tokens.get(self.master_socket),
                self._normal_login_generation)

    def _current_rift_identity_query(self, query):
        receiver = self.receiver
        with receiver.lock:
            return (self._rift_identity_query is query and not query.stopped.is_set() and self.rpg_authenticated
                    and query.account == self._normal_account()
                    and self._rift_identity_profile == (query.account, query.profile)
                    and receiver.rift_identity_profile == query.profile and receiver.running
                    and receiver.phase in ('idle', 'restoring_team') and receiver.pending is None
                    and receiver.report_shard is None)

    def recover_rift_identity(self, stopped):
        """Post one self-rank read for the current authenticated Rift profile."""
        with self.lock, self.receiver.lock:
            if self.receiver.report_shard is not None:
                return True
            account = self._normal_account()
            profile = self.receiver.rift_identity_profile
            if (stopped.is_set() or self.closed or not self.rpg_authenticated or self.script is None
                    or None in account[:3] or profile is None or self._rift_identity_profile != (account, profile)
                    or not self.receiver.running or self.receiver.phase not in ('idle', 'restoring_team')
                    or self.receiver.pending is not None):
                return False
            query = self._rift_identity_query
            if query is not None and query.account[:3] == account[:3]:
                # An unresolved reply on this socket has no per-request ID.
                return (self._current_rift_identity_query(query) and query.deadline is not None
                        and time.monotonic() <= query.deadline)
            query = self._rift_identity_query = _RiftIdentityQuery(account, profile, stopped)

        def before_post():
            if not self._current_rift_identity_query(query):
                return False
            query.deadline = time.monotonic() + SEND_RECEIPT_SECONDS
            return True

        return self.send('master', 'getReducedRankOverviewInfo', [WEEKLY_SELF_RANK_ID], stopped,
                         before_post=before_post) is not False

    def _receive_rift_identity(self, message):
        query = self._rift_identity_query
        if (query is None or query.deadline is None or time.monotonic() > query.deadline
                or not self._current_rift_identity_query(query)):
            return
        try:
            code, rank, overview = arguments(message)
        except (TypeError, ValueError):
            return
        if (type(code) in (int, float) and code == 1 and type(rank) in (int, float) and rank == WEEKLY_SELF_RANK_ID
                and isinstance(overview, Mapping)):
            self.receiver.confirm_rift_report_shard(query.profile, overview.get('infoBean'))

    @property
    def normal_channel_id(self):
        with self.lock:
            channel = self._normal_channel
            if (channel is not None and channel.account == self._normal_account()
                    and channel.socket == self.normal_socket and self.socket_tokens.get(channel.socket) == channel.token
                    and self.normal_channels.get(channel.channel_id) == self.socket_ports.get(channel.socket)):
                return channel.channel_id
            return None

    def _receive_normal_search(self, socket, obj):
        search = self._normal_search
        if (search is None or not search.posted or search.rows is not None or socket != self.master_socket
                or search.account != self._normal_account()):
            return
        reply_name = 'onSearchRoomListAllChannel' if search.room_ids is None else 'onRefreshRoomStatus'
        if obj.get('functionName') != reply_name:
            return
        try:
            values = arguments(obj)
        except ValueError:
            return
        if len(values) != 1 or not isinstance(values[0], (list, tuple, Mapping)):
            return
        rows = list(values[0].values()) if isinstance(values[0], Mapping) else list(values[0])
        if any(not isinstance(row, Mapping) or row.get('raceType') != search.mode_id for row in rows):
            return
        if search.room_ids is not None:
            ids = [row.get('roomId') for row in rows]
            if (any(type(room_id) not in (int, float) or room_id not in search.room_ids for room_id in ids)
                    or len(set(ids)) != len(ids)):
                return
        if search.abandoned:
            self._normal_search = None
        else:
            search.rows = rows

    def search_normal_rooms(self, mode_id, stopped, *, expected_context=None, timeout=10):
        """Query all-area public candidates on the current account connection."""
        return self._query_normal_rooms(mode_id, stopped, expected_context, timeout)

    def refresh_normal_rooms(self, mode_id, room_ids, stopped, *, expected_context=None, timeout=10):
        """Read newer room rows for the exact public search candidates."""
        room_ids = tuple(room_ids)
        if type(mode_id) is not int or mode_id not in WEEKLY_SEARCH_MODES or any(type(key) is not int for key in room_ids):
            raise ValueError('房态查询需要明确的周常模式和房间编号')
        return self._query_normal_rooms(mode_id, stopped, expected_context, timeout, room_ids)

    def _query_normal_rooms(self, mode_id, stopped, expected_context, timeout, room_ids=None):
        if room_ids is None:
            name, params = 'searchRoomListAllChannel', [mode_id, 0, 0]
        else:
            name, params = 'refreshRoomStatus', ['|'.join(str(key) for key in room_ids)]
        packet = encode_rpc(name, params)
        with self.lock:
            account = self._normal_account()
            if self.closed or self.script is None or None in account:
                raise SendContextChanged('账号连接尚未确认，未发送全区找房请求')
            if self._normal_search is not None and self._normal_search.account == account:
                # The reply has no request ID, and an empty list carries no mode.
                raise TimeoutError('等待上次全区找房回包，暂不重复查询')
            search = self._normal_search = _NormalSearch(mode_id, account,
                                                        None if room_ids is None else frozenset(room_ids))
            target = self._send_target(self.master_socket)

        def is_current():
            return (self._normal_search is search and self._normal_account() == account
                    and (expected_context is None or self.receiver.mutation_context() == expected_context))

        def mark_posting():
            if not is_current():
                return False
            search.posted = True
            return True

        try:
            try:
                if self._send_packet(target, packet, stopped, operation=name, recover_receipt=True,
                                     before_post=mark_posting) is False:
                    raise SendContextChanged('账号连接已变化，未发送全区找房请求')
            except SendContextChanged:
                # This attempt cannot have a late search response.
                with self.lock:
                    search.posted = False
                raise
            deadline = time.monotonic() + timeout
            while not stopped.is_set():
                with self.lock:
                    if not is_current():
                        raise SendContextChanged('全区找房期间账号连接已变化')
                    if search.rows is not None:
                        return search.rows
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('等待全区找房回包超时')
                stopped.wait(min(.05, remaining))
            raise InterruptedError('全区找房已停止')
        finally:
            with self.lock:
                if self._normal_search is search:
                    if search.posted and search.rows is None and self._normal_account() == account:
                        search.abandoned = True
                    else:
                        self._normal_search = None

    def _invalidate_normal_account(self):
        self._normal_login_generation += 1
        self.normal_socket = None
        self.normal_requested = False
        self.normal_channels.clear()
        self.normal_probes.clear()
        self._normal_catalog_account = self._normal_admission = None
        self._normal_channel = self._normal_search = None

    def admit_normal(self, channel_id, stopped, *, expected_context=None, timeout=15, allow_switch=False):
        """Request a known normal channel once and wait for client login and room-list receipts."""
        if type(channel_id) is not int or channel_id <= 0:
            raise ValueError('普通频道 ID 无效')
        packet = encode_rpc('channelAvaliable', [channel_id])
        with self.lock:
            account = self._normal_account()
            port = self.normal_channels.get(channel_id)
            if self.closed or None in account or account != self._normal_catalog_account or port is None:
                raise SendContextChanged('当前大厅尚未确认普通频道目录')
            if self._normal_admission is not None:
                raise RuntimeError('已请求切换普通频道，先核实当前状态')
            if (self.rpg_socket is not None or self.global_socket is not None
                    or self.normal_socket is not None and not allow_switch):
                raise SendContextChanged('当前大厅已连接房间频道，未切换普通频道')
            admission = self._normal_admission = _NormalAdmission(channel_id, port, account)
            if self.normal_socket is not None:
                admission.previous_target = self._send_target(self.normal_socket)
            target = self._send_target(self.master_socket)

        def mark_posting():
            if (self._normal_admission is not admission or self._normal_account() != account
                    or self._normal_catalog_account != account or self.normal_channels.get(channel_id) != port
                    or self.rpg_socket is not None or self.global_socket is not None
                    or (self.normal_socket is not None
                        and self._send_target(self.normal_socket) != admission.previous_target)
                    or (expected_context is not None and self.receiver.mutation_context() != expected_context)):
                return False
            admission.posted = True
            return True

        try:
            result = self._send_packet(target, packet, stopped, operation='channelAvaliable',
                                       before_post=mark_posting)
            if result is False:
                raise SendContextChanged('频道目录或账号连接已变化，未发送切换请求')
        except SendContextChanged:
            with self.lock:
                if self._normal_admission is admission:
                    self._normal_admission = None
            raise

        deadline = time.monotonic() + timeout
        while not stopped.is_set():
            with self.lock:
                if self._normal_account() != account or self._normal_catalog_account != account:
                    raise RuntimeError('频道切换结果未确认，账号连接已变化')
                if admission.result not in (None, 1):
                    self._normal_admission = None
                    raise RuntimeError('服务器拒绝进入普通频道')
                if self.normal_channel_id == channel_id:
                    self._normal_admission = None
                    return
                if admission.socket is not None and self.socket_tokens.get(admission.socket) != admission.token:
                    # The client replaced the channel connection. Keep waiting
                    # for the replacement instead of treating a reconnect as a
                    # failed switch.
                    admission.socket = admission.token = None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.probe_normal(stopped)
            stopped.wait(min(.05, remaining))
        raise TimeoutError('普通频道切换结果未确认，未重发')

    def probe_normal(self, stopped, *, channel_id=None):
        if stopped.is_set():
            raise InterruptedError('已停止')
        with self.lock:
            if self.closed or self.script is None or self.normal_socket is not None:
                return False
            if channel_id is None:
                ports = set(self.normal_channels.values())
            else:
                port = self.normal_channels.get(channel_id)
                if port is None:
                    return False
                ports = {port}
            candidates = {socket for socket, candidate_port in self.socket_ports.items()
                          if candidate_port in ports} - self.normal_probes
            candidates -= {self.master_socket, self.rpg_socket, self.festival_socket, self.global_socket}
            if self._normal_admission is not None:
                admission = self._normal_admission
                if (admission.account != self._normal_account() or admission.socket is None
                        or admission.token != self.socket_tokens.get(admission.socket)):
                    return False
                candidates &= {admission.socket}
            if not candidates:
                return False
            socket = sorted(candidates, key=str)[0]
            self.normal_probes.add(socket)
            target = self._send_target(socket)
        self._send_packet(target, encode_rpc('roomList', []), stopped)
        return True

    def discover_global(self, stopped):
        with self.lock:
            if self.global_requested or self.master_socket is None or self.closed:
                return False
            self.global_requested = True
        self.send('master', 'getGlobalRoomChannel', [], stopped)
        return True

    def probe_global(self, stopped):
        if stopped.is_set():
            raise InterruptedError('已停止')
        with self.lock:
            if self.closed or self.script is None or self.global_socket is not None:
                return False
            candidates = {socket for socket, port in self.socket_ports.items()
                          if port in self.global_channels.values()} - self.global_probes
            candidates -= {self.master_socket, self.rpg_socket, self.festival_socket, self.normal_socket}
            if not candidates:
                return False
            socket = sorted(candidates, key=str)[0]
            self.global_probes.add(socket)
            target = self._send_target(socket)
        self._send_packet(target, encode_rpc('roomList', []), stopped)
        return True

    def probe_rpg(self, stopped, *, before_post=None, read_deadline=None):
        """Read a room list from one unclassified socket per call; only a reply assigns the role.

        身份不明的连接（任一非账号 socket，包括只发过心跳的）每轮只试一个，试过的 socket
        进 probed_sockets 不再重发；回应 callbackGetRpgRoomList 才会经 observe 变成 rpg_socket。
        """
        if stopped.is_set():
            raise InterruptedError('已停止')
        with self.lock:
            if (self.closed or self.script is None or self.rpg_socket is not None
                    or (before_post is not None and not before_post())):
                return False
            # A decoded RPC proves this is a game connection even when its
            # heartbeat has not occurred since attaching to the running lobby.
            candidates = (set(self.last_rpc) | self.heartbeat_sockets) - self.chat_sockets - {
                self.master_socket, self.rpg_socket}
            socket = next((s for s in sorted(candidates, key=str)
                           if s not in self.probed_sockets), None)
            if socket is None:
                return False
            self.probed_sockets.add(socket)
            target = self._send_target(socket)
        try:
            sent = self._send_packet(target, encode_rpc('getRpgRoomList', []), stopped,
                                     operation='getRpgRoomList', recover_receipt=True, before_post=before_post,
                                     deadline=read_deadline)
        except InterruptedError:
            with self.lock:
                if self._send_target(socket) == target:
                    self.probed_sockets.discard(socket)
            raise
        if sent is False:
            with self.lock:
                if self._send_target(socket) == target:
                    self.probed_sockets.discard(socket)
            return False
        return True

    def probe_master(self, stopped, *, before_post=None, read_deadline=None):
        """Identify an existing account socket by a read-only user-info reply."""
        if stopped.is_set():
            raise InterruptedError('已停止')
        with self.lock:
            if (self.closed or self.script is None or self.master_socket is not None
                    or (before_post is not None and not before_post())):
                return False
            # A decoded RPC already proves this is an APC connection; waiting
            # for its next heartbeat adds no evidence needed for a read-only query.
            candidates = (set(self.last_rpc) | self.heartbeat_sockets) - self.chat_sockets
            candidates -= self.master_probed_sockets | {self.rpg_socket}
            if not candidates:
                return False
            socket = sorted(candidates, key=str)[0]
            self.master_probed_sockets.add(socket)
            target = self._send_target(socket)
        try:
            sent = self._send_packet(target, encode_rpc('getClientRpgUserInfo', []), stopped,
                                     operation='getClientRpgUserInfo', recover_receipt=True, before_post=before_post,
                                     deadline=read_deadline)
        except InterruptedError:
            with self.lock:
                if self._send_target(socket) == target:
                    self.master_probed_sockets.discard(socket)
            raise
        if sent is False:
            with self.lock:
                if self._send_target(socket) == target:
                    self.master_probed_sockets.discard(socket)
            return False
        return True

    @property
    def transport_usable(self):
        with self.lock:
            return (not self.closed and self.session is not None and self.script is not None
                    and self._uncertain_script is not self.script
                    and (self._messages is None or not self._messages.failed.is_set()))

    @property
    def master_probe_status(self):
        """Account discovery phase without packet contents or account/socket IDs."""
        with self.lock:
            if self.master_socket is not None:
                return '已确认账号连接'
            candidates = (set(self.last_rpc) | self.heartbeat_sockets) - self.chat_sockets - {self.rpg_socket}
            pending = candidates - self.master_probed_sockets
            if not candidates:
                return '等待大厅通信：尚未发现可查询的账号候选连接'
            if pending:
                return f'已发现 {len(candidates)} 个账号候选连接，可查询 {len(pending)} 个'
            return f'已查询 {len(candidates)} 个候选连接，等待账号资料回包'

    @property
    def probe_status(self):
        """定位未确认冒险频道的原因：只用 socket 数量与固定协议名，不含包内容或账号数据。"""
        with self.lock:
            if self.closed or self.script is None:
                return '大厅通信未挂接'
            if self.master_socket is None:
                return f'未识别账号连接（已知连接 {len(self.heartbeat_sockets | self.chat_sockets)} 个）'
            tried = [f'{s}（最后消息 {self.last_rpc.get(s) or "未知"}）'
                     for s in sorted(self.probed_sockets, key=str)]
            if not tried:
                return f'没有可试探的候选连接（已知连接 {len(self.heartbeat_sockets | self.chat_sockets)} 个）'
            return f'已试探 {len(tried)} 个候选连接均无房间列表应答：' + '、'.join(tried)

    def _send_target(self, socket):
        # Capture the session and socket incarnation together under the bridge lock.
        return self.script, socket, self.socket_tokens.get(socket)

    def _recover_read_receipt(self, target, receipt, stopped, read_deadline):
        # Ask the agent for its recorded result while retaining the send lock.
        # A missing receipt can hide a partial write, so never post the packet again.
        script, socket, socket_token = target
        if stopped.is_set():
            return receipt.ready.is_set()
        with self.lock:
            if self.closed or self.script is not script or self.socket_tokens.get(socket) != socket_token:
                return receipt.ready.is_set()
        if receipt.ready.is_set():
            return True
        script.post({'type': 'send_receipt', 'request_id': receipt.request_id})
        grace = self.read_receipt_grace_seconds
        if grace is None and read_deadline is None:
            return receipt.ready.wait(READ_RECEIPT_GRACE_SECONDS)
        grace = READ_RECEIPT_GRACE_SECONDS if grace is None else grace
        if not receipt.ready.is_set():
            self.receiver.status = f'大厅同步回执暂未到达，继续等待 {grace} 秒'
        deadline = time.monotonic() + grace
        if read_deadline is not None:
            deadline = min(deadline, read_deadline)
        while not receipt.ready.is_set() and not stopped.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            receipt.ready.wait(min(.1, remaining))
        return receipt.ready.is_set()

    def resume_read_receipt(self, stopped):
        """Unfence a recovery read only when its exact native result is known."""
        with self._write_lock, self.lock:
            target = self._deferred_read
            if target is None:
                return True
            script, socket, _ = target
            if stopped.is_set():
                raise SendContextChanged('已停止等待只读查询回执')
            if self._send_target(socket) != target or self.closed:
                raise GameRuntimeFailure('本地发送回执超时后的连接已变化')
            with self._receipt_lock:
                receipt = self._pending_receipt
                if receipt.ready.is_set():
                    if receipt.outcome not in ('sent', 'not_sent'):
                        raise GameRuntimeFailure('本地发送回执超时后收到未知发送结果')
                    self._pending_receipt = self._deferred_read = None
                    self._uncertain_script = None
                    self.error = ''
                    return True
            script.post({'type': 'send_receipt', 'request_id': receipt.request_id})
            return False

    def _send_packet(self, target, packet, stopped, *, operation='后台请求',
                     team_leave=False, recover_receipt=False, before_post=None, post_scope=None, deadline=None):
        script, socket, socket_token = target
        with self._write_lock:
            if stopped.is_set():
                raise SendContextChanged('已停止，请求尚未发送')
            with self.lock:
                if (self.closed or self.script is not script
                        or self.socket_tokens.get(socket) != socket_token
                        or self._uncertain_script is script
                        or (self._messages is not None and self._messages.failed.is_set())):
                    raise SendContextChanged('后台连接已变化，请求尚未发送')
                if team_leave and socket_token is None:
                    raise SendContextChanged('退队连接身份待确认，本次请求尚未发送')
                receipt = None if team_leave else _SendReceipt(script, next(self._send_ids))
                with self._receipt_lock:
                    self._pending_receipt = receipt
            failure = '无法向大厅通信代理提交请求'
            failure_type = NativeSendUncertain
            post_started = False
            deferred = False
            try:
                # The decoder applies room/account callbacks under this same lock.
                with (self.lock if before_post is not None or post_scope is not None else nullcontext()), (
                        post_scope if post_scope is not None else nullcontext()):
                    if before_post is not None:
                        if not before_post():
                            return False
                        if stopped.is_set():
                            raise SendContextChanged('已停止，请求尚未发送')
                    if receipt is not None and receipt.ready.is_set():
                        raise SendContextChanged('后台连接已关闭，请求尚未发送')
                    send_window = SEND_START_SECONDS
                    if deadline is not None:
                        send_window = min(send_window, deadline - time.monotonic())
                        if send_window <= 0:
                            raise SendContextChanged('恢复等待超时，请求尚未发送')
                    post_started = True
                    script.post({'type': 'send_packet', 'socket': socket, 'socket_token': socket_token,
                                 'bytes': list(packet), 'request_id': receipt.request_id if receipt else None,
                                 'expires_at': int((time.time() + send_window) * 1000)})
                if receipt is None:
                    return  # Team leave still waits for the separate server acknowledgment.
                failure = '未收到原生发送回执'
                wait = SEND_RECEIPT_SECONDS
                if deadline is not None:
                    wait = max(0., min(wait, deadline - time.monotonic()))
                if not receipt.ready.wait(wait) and not (
                        recover_receipt and self._recover_read_receipt(target, receipt, stopped, deadline)):
                    if recover_receipt:
                        failure_type = NativeReadReceiptTimeout
                    raise TimeoutError(failure)
                if receipt.outcome == 'not_sent':
                    raise NativeSendNotSent('发送窗口已过或套接字身份变化，请求尚未发送')
                if receipt.outcome != 'sent':
                    failure = '原生发送中断或只写入了部分报文'
                    raise RuntimeError(failure)
            except SendContextChanged:
                raise
            except Exception as exc:
                if not post_started:
                    raise
                detail = f'{operation}：{failure}。请求结果未知，已禁用当前会话发送'
                with self.lock:
                    current = self.script is script
                    if current:
                        self._uncertain_script = script
                        self.error = detail
                        if failure_type is NativeReadReceiptTimeout and deadline is not None:
                            self._deferred_read = target
                            deferred = True
                if current and not deferred:
                    self._notify_send_failure()
                raise failure_type(detail) from exc
            finally:
                with self._receipt_lock:
                    if not deferred:
                        self._pending_receipt = None

    def check_read_recovery(self, publish=None):
        """Validate the retired read and optionally publish local state atomically."""
        with self._receipt_lock:
            receipt = self._retiring_read_receipt
            if receipt is not None and receipt.outcome == 'unknown':
                raise GameRuntimeFailure('本地发送回执超时后收到未知发送结果')
            if publish is not None:
                publish()

    def close(self, *, detach_timeout=None, recover_read=False):
        with self._lifecycle_lock:
            self._close(detach_timeout=detach_timeout, recover_read=recover_read)

    def _close(self, *, detach_timeout=None, recover_read=False):
        with self.lock:
            script, session = self.script, self.session
            # Validate and retain the read's exact result in the same critical
            # section that cancels sending, before beginning native retirement.
            self._cancel_send(script, recover_read=recover_read)
            self.battle_engine = None
            self.closed = True
            if self._messages is not None:
                self._messages.close()
                self._messages = None
            self._network_failure = None
            self._network_channel = None
            if session is not None:
                self._retiring_session = session
                self._retiring_process_identity = self._process_identity
            self._uncertain_script = None
            self.script = self.session = self.pid = None
            self._process_identity = None
            self.master_socket = self.rpg_socket = None
            self.festival_socket = self.festival_port = None
            self._festival_entry_target = None
            self._festival_probe_targets.clear()
            self._retired_festival_tokens.clear()
            self.socket_ports.clear()
            self.socket_tokens.clear()
            self.normal_socket = None
            self.normal_requested = False
            self.normal_channels.clear()
            self._normal_catalog_account = self._normal_admission = None
            self._normal_channel = self._normal_search = None
            self.normal_probes.clear()
            self.global_socket = None
            self.global_requested = False
            self.global_channels.clear()
            self.global_probes.clear()
            self.streams.clear()
            self.heartbeat_sockets.clear()
            self.chat_sockets.clear()
            self.probed_sockets.clear()
            self.master_probed_sockets.clear()
            self.last_rpc.clear()
        self._detach_retired_session(timeout=detach_timeout)
        if recover_read:
            self.check_read_recovery()

    def _detach_retired_session(self, *, timeout=None):
        if self._retiring_session is None:
            return
        if self._retiring_detach_failed:
            if not self._retired_process_exited():
                raise RuntimeError('旧大厅会话分离尚未确认，等待原游戏进程退出')
        else:
            if self._retiring_detach is None:
                self._retiring_detach = BattleSessionDetach(
                    self._retiring_session, None,
                    cancel_if_exited=(self._retired_process_exited
                                      if self._retiring_process_identity is not None else None),
                )
            if not self._retiring_detach.wait(timeout=timeout):
                if self._retiring_detach.error is not None:
                    # Frida can report detached before the target acknowledges teardown.
                    self._retiring_detach_failed = True
                    raise self._retiring_detach.error
                raise LobbyDetachPending('旧大厅会话分离尚未确认，正在等待原生调用完成')
        self._retiring_session = None
        self._retiring_process_identity = None
        self._retiring_detach = None
        self._retiring_detach_failed = False

    def _retired_process_exited(self) -> bool:
        if self._retiring_process_identity is None:
            return False
        pid, created_at = self._retiring_process_identity
        try:
            current_created_at = psutil.Process(pid).create_time()
        except psutil.NoSuchProcess:
            return True
        except (psutil.Error, OSError):
            return False
        return current_created_at is not None and current_created_at != created_at
