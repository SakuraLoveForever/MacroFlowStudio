"""Invoke the game's normal return-to-lobby handler on its own playback thread."""
from datetime import datetime
from pathlib import Path
import re
from threading import Lock
import time

from .adventure_rooms import MAX_VIP_LEVEL
from .adventure_background_guard import (
    AdventureBackgroundGuard, BATTLE_READY_SECONDS, BattleGuardCleanupPending, BattleSessionDetach,
    frida_native_deadline, wait_battle_agent,
)


class BattleProcessPending(RuntimeError):
    """Battle ownership is not yet unique; wait without acting on any candidate."""


class BattleOwnershipPending(BattleProcessPending):
    def __init__(self, message, candidates):
        super().__init__(message)
        self.candidates = tuple(candidates)


_BOOT_LOG_MARKER = 'FpsDisplay - Run From Command '
_BATTLE_LOGIN_ROOM = re.compile(r'Now Send LoginData To Server,RoomId ([0-9]+)\b')
_BATTLE_LOGIN_EOF = 'TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0'
_BATTLE_INIT_RECEIVED = 'OnGameinitDataHandler - Receive Data'
_BATTLE_LOAD_STARTED = 'event.stage - StartStageEnum.LoadStart'
_BATTLE_GAME_STARTED = 'event.stage - StartStageEnum.GameStart'
_BATTLE_TCP_CONNECTED = 'TcpSocket - Connect Tcp Success!'
_BATTLE_LOG_TIMESTAMP = re.compile(r'^\d{2}:\d{2}:\d{2},\d{3}\b')


def _battle_launch_log(process):
    """Read only the log section written by the current Unity launch."""
    import psutil

    try:
        executable = Path(process.exe()).resolve()
        args = process.cmdline()
        launch = args[args.index('--la') + 1]
        if not launch or not process.is_running():
            return ()
        for other in psutil.process_iter():
            if other.pid == process.pid:
                continue
            try:
                if other.name().casefold() == executable.name.casefold():
                    if Path(other.exe()).resolve() == executable:
                        return ()  # Unity processes in the same installation can share the log.
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                return ()
        with (executable.parent / 'log' / 'debug.log').open('rb') as log:
            end = log.seek(0, 2)
            log.seek(max(0, end - 262144))
            lines = log.read(262144).decode('utf-8', errors='replace').splitlines()
        for index in range(len(lines) - 1, -1, -1):
            line = lines[index]
            if _BOOT_LOG_MARKER in line:
                args = line.split(_BOOT_LOG_MARKER, 1)[1].split()
                if args[args.index('--la') + 1].strip('"') == launch and process.is_running():
                    return lines[index + 1:]
                break
    except (psutil.Error, OSError, ValueError, IndexError):
        pass
    return ()


def failed_battle_launch(process, expected_room):
    """Match an initial login EOF to this exact Unity launch without exposing its arguments."""
    return _failed_battle_launch_eof(process, expected_room) is not None


def _failed_battle_launch_eof(process, expected_room):
    """Keep the initial-login failure timestamps for stable disconnect sampling."""
    import psutil

    lines = _battle_launch_log(process)
    if not lines or _BATTLE_LOGIN_EOF not in lines[-1]:
        return None
    login_line = None
    for line in reversed(lines[:-1]):
        if _BATTLE_INIT_RECEIVED in line:
            return None
        if login_line is None and (match := _BATTLE_LOGIN_ROOM.search(line)):
            if match[1] != expected_room:
                return None
            login_line = line
    if login_line is None:
        return None
    try:
        login = datetime.strptime(login_line[:12], '%H:%M:%S,%f')
        eof = datetime.strptime(lines[-1][:12], '%H:%M:%S,%f')
        if (eof - login).total_seconds() % 86400 <= 2 and process.is_running():
            return login_line[:12], lines[-1][:12]
    except (psutil.Error, ValueError):
        pass
    return None


def battle_launch_matches_room(process, expected_room):
    """Identify a launched battle even when its login or map load stalls."""
    for line in reversed(_battle_launch_log(process)):
        if (match := _BATTLE_LOGIN_ROOM.search(line)) is not None:
            return match[1] == expected_room
        if _BATTLE_TCP_CONNECTED in line:
            return False  # A new connection has not identified its room yet.
    return False


def initialized_battle_launch(process, expected_room):
    """Confirm GameInit after the current Unity launch logged in to the requested room."""
    import psutil

    initialized = False
    try:
        for line in reversed(_battle_launch_log(process)):
            if _BATTLE_LOGIN_EOF in line:
                return False
            if _BATTLE_INIT_RECEIVED in line:
                initialized = True
            if (match := _BATTLE_LOGIN_ROOM.search(line)) is not None:
                return initialized and match[1] == expected_room and process.is_running()
    except psutil.Error:
        return False
    return False


def battle_loading_tcp_eof(process, expected_room=None) -> tuple[str, str] | None:
    """Return login and EOF times for the current launch, optionally bound to a room."""
    import psutil

    lines = _battle_launch_log(process)
    for index in range(len(lines) - 1, -1, -1):
        login = _BATTLE_LOGIN_ROOM.search(lines[index])
        if login is not None:
            if expected_room is not None and login[1] != expected_room:
                return None
            break
    else:
        return None
    login_time = _BATTLE_LOG_TIMESTAMP.match(lines[index])
    if login_time is None:
        return None

    initialized = loading = started = False
    loading_eof = None
    for line in lines[index + 1:]:
        if _BATTLE_TCP_CONNECTED in line:
            return None  # A newer connection superseded this login's evidence.
        if _BATTLE_INIT_RECEIVED in line:
            initialized = True
        elif _BATTLE_LOAD_STARTED in line:
            loading = initialized
        elif _BATTLE_GAME_STARTED in line:
            started = True  # Local loading can finish even after the TCP closed.
        elif loading and not started and loading_eof is None and _BATTLE_LOGIN_EOF in line:
            eof_time = _BATTLE_LOG_TIMESTAMP.match(line)
            if eof_time is not None:
                loading_eof = login_time[0], eof_time[0]
    try:
        return loading_eof if loading_eof is not None and process.is_running() else None
    except psutil.Error:
        return None


def battle_tcp_connections(process):
    """Read battle TCP, excluding loopback and the client HTTP helper."""
    return [item for item in process.net_connections(kind='tcp')
            if not item.raddr or (item.raddr.ip != '127.0.0.1' and item.raddr.port != 80)]


def close_disconnected_loading_battle(process, room_id, stopped, *, still_owned, check_stop, checkpoint=None):
    """Close one still-owned battle after three samples of the same loading EOF."""
    import psutil

    def current_eof():
        try:
            eof = battle_loading_tcp_eof(process, room_id)
            if eof is None and room_id is not None:
                eof = _failed_battle_launch_eof(process, room_id)
            if eof is not None and not any(item.raddr and item.status == psutil.CONN_ESTABLISHED
                                           for item in battle_tcp_connections(process)):
                return eof
        except (psutil.Error, OSError):
            pass  # An unreadable TCP table does not confirm a disconnect.
        return None

    evidence = current_eof()
    if evidence is None:
        return None
    for _ in range(2):
        stopped.wait(.5)
        if checkpoint is not None:
            checkpoint()
        check_stop()
        try:
            if not still_owned() or current_eof() != evidence:
                return None
        except (BattleProcessPending, psutil.Error):
            return None
    check_stop()
    subject = f'房间 {room_id} 的战斗端' if room_id is not None else '战斗端'
    reason = f'{subject} PID {process.pid} 在加载时收到 TCP EOF（{evidence[1]}）'
    try:
        process.kill()
        process.wait(timeout=5)
    except psutil.NoSuchProcess:
        pass
    except (psutil.Error, OSError) as exc:
        raise RuntimeError(f'{reason}，关闭或确认退出失败（{type(exc).__name__}）') from exc
    if process.is_running():
        raise RuntimeError(f'{reason}，战斗端尚未退出')
    return f'{reason}，已确认退出。'


def battle_process_connected(process):
    """Report whether this process has an established remote TCP connection."""
    import psutil

    if process is None:
        return None
    try:
        return any(connection.status == psutil.CONN_ESTABLISHED and connection.raddr
                   for connection in battle_tcp_connections(process))
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError):
        return None


BATTLE_ATTACH_SECONDS = 2

AGENT = r'''
'use strict';
let initWaiting = false, dispose = null, paused = false;
rpc.exports = {
    dispose() { if (dispose) dispose(); }
};
try {
function checkedError(message) {
    const error = new Error(message);
    error.observerReason = message;
    return error;
}
function waiting() { initWaiting = true; throw new Error('战斗端正在初始化'); }
if (Process.arch !== 'x64') throw new Error('仅支持已核查的 64 位战斗端');
const mono = Process.findModuleByName('mono-2.0-bdwgc.dll');
if (mono === null) waiting();
function api(name, result, args) {
    return new NativeFunction(mono.getExportByName(name), result, args);
}
const rootDomain = api('mono_get_root_domain', 'pointer', []);
const attachThread = api('mono_thread_attach', 'pointer', ['pointer']);
const detachThread = api('mono_thread_detach', 'void', ['pointer']);
const assemblies = api('mono_assembly_foreach', 'void', ['pointer', 'pointer']);
const imageOf = api('mono_assembly_get_image', 'pointer', ['pointer']);
const imageName = api('mono_image_get_name', 'pointer', ['pointer']);
const classOf = api('mono_class_from_name', 'pointer', ['pointer', 'pointer', 'pointer']);
const methodOf = api('mono_class_get_method_from_name', 'pointer', ['pointer', 'pointer', 'int']);
const signatureOf = api('mono_method_signature', 'pointer', ['pointer']);
const paramCount = api('mono_signature_get_param_count', 'uint', ['pointer']);
const returnType = api('mono_signature_get_return_type', 'pointer', ['pointer']);
const typeCode = api('mono_type_get_type', 'int', ['pointer']);
const paramType = api('mono_signature_get_params', 'pointer', ['pointer', 'pointer']);
const typeClass = api('mono_class_from_mono_type', 'pointer', ['pointer']);
const className = api('mono_class_get_name', 'pointer', ['pointer']);
const namespaceOf = api('mono_class_get_namespace', 'pointer', ['pointer']);
const unbox = api('mono_object_unbox', 'pointer', ['pointer']);
const objectClass = api('mono_object_get_class', 'pointer', ['pointer']);
const methodFlags = api('mono_method_get_flags', 'uint', ['pointer', 'pointer']);
const compile = api('mono_compile_method', 'pointer', ['pointer']);
const invoke = api('mono_runtime_invoke', 'pointer', ['pointer', 'pointer', 'pointer', 'pointer']);
const monoNull = ptr(0);
let image = monoNull, menuClass = monoNull, playback = monoNull, back = monoNull, entry = monoNull;
let getAll = monoNull, getRanked = monoNull, getSelf = monoNull, getVip = monoNull, handleEntry = monoNull, backEntry = monoNull;
function method(klass, name, count, result, isStatic) {
    if (klass.isNull()) throw checkedError('找不到已核查的托管类型：' + name);
    const found = methodOf(klass, Memory.allocUtf8String(name), count);
    if (found.isNull()) throw checkedError('找不到已核查的方法：' + name);
    const signature = signatureOf(found);
    const flags = Memory.alloc(4);
    if (signature.isNull() || paramCount(signature) !== count ||
            (result !== null && typeCode(returnType(signature)) !== result) ||
            Boolean(methodFlags(found, flags) & 0x10) !== isStatic) {
        throw checkedError('托管方法签名不匹配：' + name);
    }
    return found;
}
const domain = rootDomain();
if (domain.isNull()) waiting();
const thread = attachThread(domain);
if (thread.isNull()) throw new Error('无法附着 Mono 元数据线程');
try {
    const each = new NativeCallback(function(assembly, unused) {
        const candidate = imageOf(assembly);
        if (!candidate.isNull() && imageName(candidate).readUtf8String().replace(/\.dll$/i, '') === 'Assembly-CSharp') image = candidate;
    }, 'void', ['pointer', 'pointer']);
    assemblies(each, monoNull);
    if (image.isNull()) waiting();
    menuClass = classOf(image, Memory.allocUtf8String('Assets.Sources.Ui.Model.Common'), Memory.allocUtf8String('MenuModel'));
    if (menuClass.isNull()) throw new Error('当前战斗版本没有已核查的 MenuModel');
    playback = methodOf(menuClass, Memory.allocUtf8String('OnPlayback'), 0);
    back = methodOf(menuClass, Memory.allocUtf8String('BackLobbyClick'), 1);
    if (playback.isNull() || back.isNull()) throw new Error('当前战斗版本没有正常返回大厅入口');
    for (const [method, count] of [[playback, 0], [back, 1]]) {
        const signature = signatureOf(method);
        const flags = Memory.alloc(4);
        if (signature.isNull() || paramCount(signature) !== count || typeCode(returnType(signature)) !== 1 ||
                (methodFlags(method, flags) & 0x10)) throw new Error('返回大厅方法签名不匹配');
    }
    const iterator = Memory.alloc(Process.pointerSize); iterator.writePointer(monoNull);
    const eventClass = typeClass(paramType(signatureOf(back), iterator));
    if (eventClass.isNull() || className(eventClass).readUtf8String() !== 'BaseEventData' ||
            namespaceOf(eventClass).readUtf8String() !== 'UnityEngine.EventSystems') {
        throw new Error('返回大厅参数类型不匹配');
    }
    const conditionClass = classOf(image, Memory.allocUtf8String('Assets.Sources.Modules.Ui.UiEventCondition'), Memory.allocUtf8String('UiIEventCondition'));
    getAll = method(conditionClass, 'Get_allKillInfo_All', 0, 0x15, true);
    // Current PveScoreRankModel.DoSubscribe uses Team2; Handle sorts All then
    // fills Team2 in that order. Read that authoritative order, never re-sort.
    getRanked = method(conditionClass, 'Get_allKillInfo_Team2', 0, 0x15, true);
    getSelf = method(conditionClass, 'Get_uiMyPlayer_PlayerId', 0, 8, true);
    getVip = method(conditionClass, 'Get_OneKillInfoData_VipLevel', 2, 8, true);
    const handlerClass = classOf(image, Memory.allocUtf8String('Assets.Sources.Systems.PacketHandle.Handlers'), Memory.allocUtf8String('AllKillInfoDataHandler'));
    const handle = method(handlerClass, 'Handle', 1, 1, false);
    const handleIterator = Memory.alloc(Process.pointerSize); handleIterator.writePointer(monoNull);
    const packetClass = typeClass(paramType(signatureOf(handle), handleIterator));
    if (packetClass.isNull() || className(packetClass).readUtf8String() !== 'AllKillInfoData' ||
            namespaceOf(packetClass).readUtf8String() !== 'NetData') throw new Error('完整战绩处理器参数类型不匹配');
    handleEntry = compile(handle);
    if (handleEntry.isNull()) throw new Error('无法定位完整战绩更新入口');
    entry = compile(playback);
    if (entry.isNull()) throw new Error('无法定位游戏主线程播放入口');
    backEntry = compile(back);
    if (backEntry.isNull()) throw new Error('无法定位正常返回大厅观察入口');
} finally {
    detachThread(thread);
}
let armed = false, consumed = false, disposed = false;
const args = Memory.alloc(Process.pointerSize); args.writePointer(monoNull);
const exception = Memory.alloc(Process.pointerSize);
let fullUpdate = 0, lastSample = 0, activity = 0;
const updateHook = Interceptor.attach(handleEntry, {
    onLeave() {
        if (disposed || paused) return;
        fullUpdate = Date.now();
        // Preserve peers (or uncertainty) that appear between the one-second snapshots.
        try { if (readRoster().levels.length !== 0) activity++; }
        catch (_) { activity++; }
    }
});
function call(method, self, parameters) {
    exception.writePointer(monoNull);
    const value = invoke(method, self, parameters || monoNull, exception);
    if (!exception.readPointer().isNull()) throw checkedError('读取托管战绩数据失败');
    return value;
}
function number(method, self, parameters, boolean) {
    const value = call(method, self, parameters);
    if (value.isNull()) throw checkedError('战绩字段尚未就绪');
    return boolean ? unbox(value).readU8() !== 0 : unbox(value).readS32();
}
function readRoster() {
    const localId = number(getSelf, monoNull);
    const list = call(getAll, monoNull);
    if (localId <= 0 || list.isNull()) throw checkedError('本机玩家尚未就绪');
    const listClass = objectClass(list);
    const count = number(method(listClass, 'get_Count', 0, 8, false), list);
    if (count < 1 || count > 256) throw checkedError('完整战绩人数尚未就绪');
    const item = method(listClass, 'get_Item', 1, null, false);
    const index = Memory.alloc(4), parameters = Memory.alloc(Process.pointerSize);
    parameters.writePointer(index);
    const levels = [], vips = [];
    const vipIndex = Memory.alloc(4); vipIndex.writeS32(0);
    const vipArgs = Memory.alloc(Process.pointerSize * 2);
    vipArgs.add(Process.pointerSize).writePointer(vipIndex);
    let localFound = false;
    const ids = new Set();
    for (let i = 0; i < count; i++) {
        index.writeS32(i);
        const player = call(item, list, parameters);
        if (player.isNull()) throw checkedError('完整战绩存在空玩家');
        const klass = objectClass(player);
        if (className(klass).readUtf8String() !== 'OneKillInfoData' ||
                namespaceOf(klass).readUtf8String() !== 'NetData') throw checkedError('完整战绩玩家类型不匹配');
        if (!number(method(klass, 'get_IdSpecified', 0, 2, false), player, null, true)) throw checkedError('玩家编号缺失');
        const id = number(method(klass, 'get_Id', 0, 8, false), player);
        if (id <= 0 || ids.has(id)) throw checkedError('玩家编号尚未就绪');
        ids.add(id);
        if (id === localId) { localFound = true; continue; }
        const specified = number(method(klass, 'get_LvSpecified', 0, 2, false), player, null, true);
        const level = specified ? number(method(klass, 'get_Lv', 0, 8, false), player) : 0;
        levels.push(level > 0 && level <= 10000 ? level : null);
        vipArgs.writePointer(player);
        const vip = number(getVip, monoNull, vipArgs);
        vips.push(vip >= 0 && vip <= 18 ? vip : null);
    }
    if (!localFound) throw checkedError('完整战绩缺少本机玩家');
    let leader = null;
    try {
        const ranked = call(getRanked, monoNull);
        if (!ranked.isNull()) {
            const rankedClass = objectClass(ranked);
            const rankedCount = number(method(rankedClass, 'get_Count', 0, 8, false), ranked);
            if (rankedCount > 0 && rankedCount <= count) {
                index.writeS32(0);
                const first = call(method(rankedClass, 'get_Item', 1, null, false), ranked, parameters);
                const klass = objectClass(first);
                if (className(klass).readUtf8String() === 'OneKillInfoData' &&
                        namespaceOf(klass).readUtf8String() === 'NetData' &&
                        number(method(klass, 'get_IdSpecified', 0, 2, false), first, null, true) &&
                        number(method(klass, 'get_BeKillNumSpecified', 0, 2, false), first, null, true)) {
                    const id = number(method(klass, 'get_Id', 0, 8, false), first);
                    const deaths = number(method(klass, 'get_BeKillNum', 0, 8, false), first);
                    if (ids.has(id) && deaths >= 0) leader = {id:id, deaths:deaths};
                }
            }
        }
    } catch (_) { leader = null; }
    return {levels:levels, vips:vips, leader:leader};
}
function sampleRoster() {
    const now = Date.now();
    if (now - lastSample < 1000) return;
    lastSample = now;
    let levels = null, vips = null, leader = null, reason = '';
    try {
        if (!fullUpdate || now - fullUpdate > 3000) throw checkedError('完整战绩尚未更新');
        const roster = readRoster();
        levels = roster.levels;
        vips = roster.vips;
        leader = roster.leader;
    } catch (error) {
        levels = null;
        // Only our fixed metadata/readiness messages are emitted; never exception data from the game.
        reason = error.observerReason || '读取完整战绩失败';
    }
    send({kind:'peer_levels', levels:levels, vips:vips, leader:leader, reason:reason, activity:activity,
        age_ms:fullUpdate ? now - fullUpdate : 3001});
}
const hook = Interceptor.attach(entry, {
    onEnter(parameters) {
        if (disposed || (paused && !armed)) return;
        const self = parameters[0];
        if (self.isNull() || !objectClass(self).equals(menuClass)) return;
        if (!paused) sampleRoster();
        if (!armed || consumed) return;
        consumed = true; armed = false;
        try {
            exception.writePointer(monoNull);
            invoke(back, self, args, exception);
            if (!exception.readPointer().isNull()) throw new Error('正常返回大厅方法执行异常');
            send({kind:'return_invoked'});
        } catch (error) {
            send({kind:'return_error', message:String(error)});
        }
    }
});
const manualHook = Interceptor.attach(backEntry, {
    onEnter(parameters) {
        if (disposed || consumed) return;
        const self = parameters[0];
        if (self.isNull() || !objectClass(self).equals(menuClass)) return;
        send({kind:'manual_return'});
    }
});
dispose = function() { armed = false; disposed = true; hook.detach(); updateHook.detach(); manualHook.detach(); };
recv('cancel', dispose);
recv('return_to_lobby', () => { if (!disposed && !consumed) armed = true; });
let pauseRevision = 0;
function receivePause() {
    recv('set_paused', ({paused: desired, revision}) => {
        receivePause();
        if (disposed || typeof desired !== 'boolean' || !Number.isSafeInteger(revision) || revision <= pauseRevision) return;
        pauseRevision = revision;
        paused = desired;
    });
}
receivePause();
send({kind:'agent_init', state:'ready'});
} catch (error) {
    send(initWaiting ? {kind:'agent_init', state:'waiting'} :
        {kind:'agent_init', state:'error', error:String(error.message || error)});
}

'''


class AdventureBattleExit:
    def __init__(self):
        self.background = AdventureBackgroundGuard()
        self.process = self.session = self.script = None
        self._retiring_observer = None
        self.error = ''
        self.roster_reason = ''
        self.roster_activity = 0
        self.cancelled = False
        self.return_requested = False
        self.close_process = self.close_deadline = None
        self._levels = None
        self._vips = None
        self._leader = None
        self.manual_return_observed = False
        self._generation = 0
        self._roster_at = 0.0
        self.paused = False
        self._pause_lock = Lock()
        self._pause_revision = 0
        self._pause_ready_generation = None

    def set_paused(self, paused):
        paused = bool(paused)
        with self._pause_lock:
            if paused == self.paused:
                return
            self.paused = paused
            script = self.script
            if script is None or self.cancelled or self._pause_ready_generation != self._generation:
                return
            try:
                self._post_pause(script)
            except Exception:
                if self.script is script:
                    self.cancel()  # Disarm the old observer so watch() can reattach.

    def _post_pause(self, script):
        self._pause_revision += 1
        script.post({'type': 'set_paused', 'paused': self.paused, 'revision': self._pause_revision})

    def _sync_initial_pause(self, script, generation):
        with self._pause_lock:
            if self.script is not script or generation != self._generation or self.cancelled:
                raise InterruptedError('战斗端观察器已变化')
            if self.paused:
                self._post_pause(script)
            self._pause_ready_generation = generation

    @staticmethod
    def find_battle(lobby_pid):
        import psutil
        if lobby_pid is None:
            raise RuntimeError('尚未绑定游戏大厅，不能退出战斗')
        try:
            lobby = psutil.Process(lobby_pid)
            root = Path(lobby.exe()).resolve().parent.parent / 'battle'
        except psutil.NoSuchProcess:
            return None
        candidates = []
        for process in psutil.process_iter(['name', 'exe']):
            # Other observers replace cached Process.info with different attrs.
            # Read process metadata directly so an unrelated poll cannot erase it.
            try:
                if (process.name().lower() == 'ssjj_battleclient_unity.exe'
                        and Path(process.exe()).resolve().is_relative_to(root)):
                    candidates.append(process)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if candidates:
            owners = {lobby_pid}
            parent = lobby
            for _ in range(12):
                try:
                    parent = parent.parent()
                    if parent is None or not Path(parent.exe()).resolve().is_relative_to(root.parent):
                        break
                    name = parent.name().lower()
                    if name in ('microclient.exe', 'wdlauncher.exe', 'hd_wdlauncher.exe'):
                        owners.add(parent.pid)
                    if name == 'microclient.exe':
                        break  # An outer launcher may also own a different MicroClient instance.
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    break  # Direct lobby and already verified ancestry remain valid.
            owned, vanished = [], 0
            for process in candidates:
                try:
                    if any(ancestor.pid in owners for ancestor in process.parents()):
                        owned.append(process)
                except psutil.NoSuchProcess:
                    vanished += 1  # Ended between enumeration and the ancestry lookup.
                except psutil.AccessDenied:
                    continue  # An unreadable candidate cannot erase another verified match.
            if not owned and vanished == len(candidates):
                return None  # Every candidate ended meanwhile: this battle is already over.
            if len(owned) != 1:
                raise BattleOwnershipPending(
                    '无法确认本次游戏唯一的战斗端，未退出任何房间；等待战斗端状态及进程归属明确'
                    f'（候选 PID：{", ".join(str(process.pid) for process in candidates)}；'
                    f'归属已确认：{", ".join(str(process.pid) for process in owned) or "无"}）',
                    candidates)
            candidates = owned
        return candidates[0].pid if candidates else None

    def _ready_observer(self, pid):
        return (self.process is not None and self.process.pid == pid and self.process.is_running()
                and not self.cancelled and self._pause_ready_generation == self._generation
                and self.session is not None and self.session.is_detached is not True
                and self.script is not None and self.script.is_destroyed is not True)

    def watch(self, lobby_pid, stopped, *, expected_process=None):
        if stopped.is_set():
            raise InterruptedError('已停止')
        if self.process is not None and not self.process.is_running():
            return None  # Keep the ended identity until the controller consumes it.
        pid = self.find_battle(lobby_pid)
        if pid is None:
            self.close()
            return None
        if expected_process is not None and (pid != expected_process.pid or not expected_process.is_running()):
            raise BattleProcessPending('当前战斗端与已确认的房间进程不同')
        if self._ready_observer(pid):
            if self.error:
                raise RuntimeError(self.error)
            return pid
        import frida
        import psutil
        if not self.close(keep_background=True):
            raise BattleProcessPending('旧战斗观察器尚未分离，等待原会话收尾')
        self.error = ''
        self.cancelled = False
        self.process = expected_process if expected_process is not None else psutil.Process(pid)
        self.process.create_time()  # Cache the process identity to detect PID reuse.
        generation = self._generation
        try:
            with frida_native_deadline(BATTLE_ATTACH_SECONDS):
                self.session = frida.attach(pid)
                script = self.script = self.session.create_script(AGENT)

            def receive(message, data):
                if generation == self._generation:
                    self._message(message, data)

            ready = wait_battle_agent(script, receive, timeout=BATTLE_READY_SECONDS)
            if generation != self._generation or stopped.is_set():
                raise InterruptedError('已停止')
            if not self.process.is_running():
                self.close(keep_background=True)
                return None
            if self.error:
                raise RuntimeError(self.error)
            if not ready:
                self.close(keep_background=True)
                return None
            self._sync_initial_pause(script, generation)
            return pid
        except TimeoutError:
            self.close(keep_background=True)
            if stopped.is_set():
                raise InterruptedError('已停止') from None
            self.roster_reason = '战斗观察器未在时限内就绪，等待重试'
            return None
        except Exception:
            self.close(keep_background=True)
            raise

    def protect(self, lobby_pid, stopped, *, expected_process=None):
        """Native protection does not wait for Mono metadata or battle rosters."""
        if stopped.is_set():
            raise InterruptedError('已停止')
        pid = self.find_battle(lobby_pid)
        if pid is None:
            self.background.close()
        else:
            if expected_process is not None and (pid != expected_process.pid or not expected_process.is_running()):
                raise BattleProcessPending('当前战斗端与已确认的房间进程不同')
            try:
                self.background.protect(pid)
            except (BattleGuardCleanupPending, TimeoutError) as exc:
                raise BattleProcessPending(str(exc)) from exc

    def request(self, lobby_pid, stopped, *, expected_process=None, ready_only=False):
        """Post a return, optionally without attaching after the caller's final guards."""
        if ready_only:
            if stopped.is_set():
                raise InterruptedError('已停止')
            process = self.process
            if process is None or (expected_process is not None and process != expected_process):
                return None
            try:
                pid = self.find_battle(lobby_pid)
            except BattleProcessPending:
                return None
            if pid != process.pid or self.process != process or not self._ready_observer(pid):
                return None
            if self.error:
                raise RuntimeError(self.error)
            expected_process = process
        else:
            pid = self.watch(lobby_pid, stopped, expected_process=expected_process)
        if pid is not None:
            if stopped.is_set():
                self.cancel()
                raise InterruptedError('已停止')
            if expected_process is not None and (self.process != expected_process or not expected_process.is_running()):
                raise BattleProcessPending('当前战斗端与已确认的房间进程不同')
            try:
                # Unity may tear down Frida while returning. Process exit, not
                # an RPC reply from that disappearing agent, confirms progress.
                self.script.post({'type': 'return_to_lobby'})
                self.return_requested = True
            except Exception:
                if self.process is not None and not self.process.is_running():
                    return None  # The exit loop still needs the ended process identity.
                self.close()
                raise
        return pid

    def roster(self):
        if self.error:
            raise RuntimeError(self.error)
        if (self.cancelled or self.process is None or not self.process.is_running()
                or time.monotonic() - self._roster_at > 3):
            return None
        return None if self._levels is None else list(self._levels)

    def vip_roster(self):
        if self.roster() is None or self._vips is None:
            return None
        return list(self._vips)

    def leader(self):
        if self.roster() is None or self._leader is None:
            return None
        return dict(self._leader)

    def _message(self, message, data):
        if message.get('type') == 'error':
            self.error = '游戏正常退出入口执行失败：' + str(message.get('description') or '')
        payload = message.get('payload') or {}
        if payload.get('kind') == 'peer_levels':
            self.roster_reason = str(payload.get('reason') or '')
            activity = payload.get('activity', self.roster_activity)
            if type(activity) is int and activity >= self.roster_activity:
                self.roster_activity = activity
            levels = payload.get('levels')
            self._levels = (list(levels) if isinstance(levels, list) and all(
                value is None or type(value) is int and 1 <= value <= 10000 for value in levels) else None)
            vips = payload.get('vips')
            self._vips = (list(vips) if self._levels is not None and isinstance(vips, list)
                          and len(vips) == len(self._levels) and all(
                              value is None or type(value) is int and 0 <= value <= MAX_VIP_LEVEL
                              for value in vips) else None)
            age = payload.get('age_ms', 0)
            if type(age) not in (int, float) or not 0 <= age <= 3000:
                self._levels = None
                age = 0
            self._roster_at = time.monotonic() - age / 1000
            leader = payload.get('leader')
            self._leader = (dict(leader) if self._levels is not None and isinstance(leader, dict)
                            and type(leader.get('id')) is int and leader['id'] > 0
                            and type(leader.get('deaths')) is int and leader['deaths'] >= 0 else None)
        if payload.get('kind') == 'manual_return':
            self.manual_return_observed = True
        if payload.get('kind') == 'return_error':
            self.error = str(payload.get('message') or '正常退出战斗失败')

    def poll(self):
        process = self.close_process or self.process
        if process is not None and not process.is_running():
            return True
        if self.error:
            raise RuntimeError(self.error)
        return False

    def recover_stuck_return(self, lobby_pid, stopped, now, desktop, *, expected_process=None, allowed=None):
        """Close just the verified Unity battle, then force only that same identity if needed."""
        import psutil
        from .adventure_recovery import close_windows

        if stopped.is_set():
            raise InterruptedError('已停止')
        process = self.close_process
        if expected_process is not None and process is not None and process != expected_process:
            return '战斗端身份已变化，等待原战斗收尾'
        if process is not None and (self.close_deadline is None or now < self.close_deadline):
            return None
        try:
            pid = self.find_battle(lobby_pid)
            if pid is None:
                return None  # The next tick consumes normal process exit.
            if process is None:
                bound = expected_process or self.process or self.background.process
                if bound is not None and (bound.pid != pid or not bound.is_running()):
                    return '战斗端身份已变化，等待原战斗收尾'
                process = bound if bound is not None else psutil.Process(pid)
                process.create_time()
                if (self.find_battle(lobby_pid) != pid or not process.is_running()
                        or (allowed is not None and not allowed()) or stopped.is_set()):
                    return None
                self.cancel()
                # Cancelling the old return can block on the native observer.
                if (allowed is not None and not allowed()) or stopped.is_set():
                    return None
                self.close_process, self.close_deadline = process, now + 3
                close_windows({pid}, desktop)
                return '正常返回未确认，正在关闭本局 Unity 战斗窗口，保留大厅'
            self.close_deadline = None  # Never terminate a replacement or repeat the request.
            if process.pid != pid or not process.is_running():
                return '战斗端身份已变化，等待原战斗收尾'
            if (allowed is not None and not allowed()) or stopped.is_set():
                return None
            process.terminate()
            return '本局 Unity 战斗端未响应关闭，已请求结束该进程，保留大厅'
        except psutil.NoSuchProcess:
            return None
        except (psutil.AccessDenied, RuntimeError, OSError) as exc:
            return f'无法安全关闭本局 Unity 战斗端（{type(exc).__name__}），等待当前战斗退出'

    def connected(self):
        """None means unavailable evidence, never a confirmed disconnection."""
        return battle_process_connected(self.process)

    def cancel(self):
        self._generation += 1
        self.return_requested = False
        self._levels = None
        self._vips = None
        self._leader = None
        if self.script is not None and not self.cancelled:
            self.cancelled = True
            try:
                self.script.post({'type': 'cancel'})
            except Exception:
                pass  # The battle process may already be exiting normally.

    def close(self, *, keep_background=False):
        if self.return_requested:
            self.cancel()
        background_closed = keep_background or self.background.close() is not False
        self._generation += 1
        self.return_requested = False
        self.close_process = self.close_deadline = None
        self.roster_activity = 0
        self._levels = None
        self._vips = None
        self._leader = None
        self.manual_return_observed = False
        self._roster_at = 0.0
        session, self.session = self.session, None
        process = self.process
        self.script = None
        self.process = None
        if session is not None:
            self._retiring_observer = BattleSessionDetach(session, process)
        if self._retiring_observer is not None and self._retiring_observer.wait():
            self._retiring_observer = None
        return background_closed and self._retiring_observer is None
