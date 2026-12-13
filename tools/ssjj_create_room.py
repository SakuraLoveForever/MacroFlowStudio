"""Create a password-protected room through the running SSJJ lobby's server connection."""

import argparse
from contextlib import contextmanager, suppress
import json
import re
import sys
from threading import Event, Thread
from time import monotonic, time

import psutil

from macroflow.execution.adventure_battle_exit import (
    AdventureBattleExit, BattleProcessPending, battle_launch_matches_room,
    close_disconnected_loading_battle, initialized_battle_launch,
)
from macroflow.execution.adventure_bridge import (
    LobbyDetachPending, NativeSendNotSent, SEND_RECEIPT_SECONDS, SendContextChanged,
)
from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
from macroflow.execution.lobby_rewards import lobby_pid
from macroflow.execution.mojin_match import MAP_ID as MOJIN_MAP_ID, _playing
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.ssjj_room_catalog import adventure_room_entry, level_room_settings, room_entries
from macroflow.execution.ssjj_room_create import (
    FestivalMatchBusy, NormalRoomLeftBeforeStart, NormalRoomRelease, NormalRoomSettings, RoomCreationBridge,
)
from tools.probe_season_weekly import PassiveSeasonWeeklyClient
from tools.ssjj_challenge_battle import MAP_ID, RACE_TYPE, ChallengeBattle

COMMAND_ERRORS = (RuntimeError, OSError, ValueError, EOFError, psutil.Error)
ZOMBIE_CHANNEL = 431
NORMAL_CATALOG_TIMEOUT = 20
NORMAL_CATALOG_RETRY_INTERVAL = 5
NORMAL_CATALOG_MAX_READS = 3
NORMAL_LOAD_TIMEOUT = 50
NORMAL_RETURN_TIMEOUT = 10
NORMAL_FORCED_EXIT_TIMEOUT = 5
_NORMAL_ROOM_MUTEX = r'Local\MacroFlowStudio-SSJJ-NormalRoom'
_SERVER_REJECTION = re.compile(r'服务器拒绝(?:普通建房|冒险建房|开始游戏)（-?[0-9]+）')


class RoomEntryError(RuntimeError):
    """A room-entry stage failed, with a diagnostic safe to log."""


class _BattleLoadTimeout(TimeoutError):
    """The start receipt arrived, but its battle did not become playable in time."""


class _BattleLoadingDisconnected(RuntimeError):
    def __init__(self, process, reason):
        super().__init__(reason)
        self.process = process


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    room = parser.add_subparsers(dest='kind', required=True)
    normal = room.add_parser('normal', help='在指定普通频道创建竞技或挑战房间')
    normal.add_argument('--channel', type=int, required=True)
    normal.add_argument('--name', required=True)
    normal.add_argument('--race', type=int, required=True)
    normal.add_argument('--scene', type=int, required=True)
    normal.add_argument('--limit', type=int, required=True)
    normal.add_argument('--sub-race', type=int, default=0)
    normal.add_argument('--rule-type', type=int, default=0)
    normal.add_argument('--rule-value', type=int, default=0)
    normal.add_argument('--revive-time', type=int, default=0)
    zombie = room.add_parser('zombie-siege', help='在挑战频道创建丧尸围城房间')
    zombie.add_argument('--scene', type=int, default=MAP_ID)
    zombie.add_argument('--rule-type', type=int, default=4)
    zombie.add_argument('--rule-value', type=int, default=1)
    zombie.add_argument('--limit', type=int, default=6)
    zombie.add_argument('--enter-only', action='store_true', help='建房开局并等待同一房间加载，不发送战斗输入')
    adventure = room.add_parser('adventure', help='在冒险频道按难度 ID 创建普通冒险房间')
    adventure.add_argument('--difficulty', type=int, required=True)
    adventure.add_argument('--multiple-id', type=int, default=1, help='游戏目录中的真实倍率 ID，例如工业1专家5为101601')
    adventure.add_argument('--camp', type=int, choices=(1, 2), help='风暴为1，雷霆为2；省略保持当前阵营')


    for mode in (normal, zombie, adventure):
        mode.add_argument('--password-stdin', action='store_true', help='从标准输入读取一行密码，空行创建公开房间；默认密码132')
    return parser


def _password(from_stdin):
    if from_stdin:
        line = sys.stdin.readline(98)
        if not line:
            raise ValueError('未从标准输入读取到密码')
        return line.rstrip('\r\n')
    return '132'


def _watch_stop(stopped, finished):
    while not finished.wait(.05) and not stopped.is_set():
        if desktop_key_down(VK_F12):
            stopped.set()


def _check_stop(stopped):
    if stopped.is_set() or desktop_key_down(VK_F12):
        raise InterruptedError('已停止')


@contextmanager
def _normal_room_mutex(stopped, *, checkpoint=None):
    import win32event

    mutex = win32event.CreateMutex(None, False, _NORMAL_ROOM_MUTEX)
    acquired = False
    try:
        _check_stop(stopped)
        outcome = win32event.WaitForSingleObject(mutex, 0)
        queued = outcome == win32event.WAIT_TIMEOUT
        while outcome == win32event.WAIT_TIMEOUT:
            if checkpoint is not None:
                checkpoint()
            _check_stop(stopped)
            outcome = win32event.WaitForSingleObject(mutex, 100)
        if outcome not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED):
            raise OSError(f'等待普通房间操作失败（{outcome}）')
        acquired = True
        _check_stop(stopped)
        yield queued
    finally:
        try:
            if acquired:
                win32event.ReleaseMutex(mutex)
        finally:
            mutex.Close()


def _close_client(client, *, stopped=None, checkpoint=None):
    # SeasonWeeklyClient.close() signals its own stop event. Do not stop the enclosing script.
    stopped = client.stopped if stopped is None else stopped
    # close() clears client.bridge before its first bounded native-detach wait.
    # Retain that exact owner until its existing retirement actually completes.
    bridge = client.bridge
    client.stopped = Event()
    try:
        client.close()
    except LobbyDetachPending:
        while True:
            if checkpoint is not None:
                checkpoint()
            _check_stop(stopped)
            try:
                bridge.close(detach_timeout=.1)
            except LobbyDetachPending:
                continue
            return


def _connect(stopped, *, bridge_type=RoomCreationBridge, expected_lobby=None):
    pid = lobby_pid()
    if pid is None:
        raise RuntimeError('未发现已运行的游戏大厅')
    client = PassiveSeasonWeeklyClient(timeout=15)
    client.stopped = stopped
    try:
        _check_stop(stopped)
        # 冒险建房一律要求 Unity：客户端选择 Flash 时直接报错，不要静默走进 Flash 引擎。
        bridge = client.bridge = bridge_type(client, require_unity=True)
        if expected_lobby is None:
            bridge.connect(pid)
        else:
            bridge.connect(pid, expected_identity=expected_lobby)
        deadline = monotonic() + 35
        while bridge.master_socket is None:
            _check_stop(stopped)
            if monotonic() >= deadline:
                raise TimeoutError('等待大厅账号连接超时')
            bridge.probe_master(stopped)
            stopped.wait(.15)
    except BaseException:
        with suppress(*COMMAND_ERRORS):
            _close_client(client)
        raise
    return client, pid


@contextmanager
def _room_connection(stopped, *, checkpoint=None, **connect_options):
    client, pid = _connect(stopped, **connect_options)
    try:
        yield client, pid
    except BaseException as error:
        bridge_error = client.bridge.error
        with suppress(*COMMAND_ERRORS):
            _close_client(client, stopped=stopped)
        if isinstance(error, (InterruptedError, PlaybackStopped)) and bridge_error:
            raise RuntimeError(bridge_error) from error
        raise
    else:
        _close_client(client, stopped=stopped, checkpoint=checkpoint)


def _wait_for_normal_lobby_idle(stopped, checkpoint):
    pid = lobby_pid()
    if pid is None:
        raise RuntimeError('未发现已运行的游戏大厅')
    while True:
        if checkpoint is not None:
            checkpoint()
        _check_stop(stopped)
        if lobby_pid() != pid:
            raise InterruptedError('等待前一局结束时，游戏大厅已改变')
        try:
            if AdventureBattleExit.find_battle(pid) is None:
                return pid
        except BattleProcessPending:
            pass  # The preceding attempt is still launching its battle.
        stopped.wait(.2)


@contextmanager
def _normal_room_connection(stopped, *, checkpoint=None):
    with _normal_room_mutex(stopped, checkpoint=checkpoint) as queued:
        idle_pid = _wait_for_normal_lobby_idle(stopped, checkpoint) if queued else None
        with _room_connection(stopped, checkpoint=checkpoint) as (client, pid):
            if queued and idle_pid != pid:
                raise InterruptedError('等待前一局结束时，游戏大厅已改变')
            yield client, pid


def _wait_for_normal_catalog(bridge, stopped):
    _check_stop(stopped)
    context = bridge.normal_catalog_context()
    next_query = monotonic()
    deadline = next_query + NORMAL_CATALOG_TIMEOUT
    attempts = 0
    while True:
        _check_stop(stopped)
        catalog = bridge.normal_catalog(context)
        if catalog:
            return catalog
        now = monotonic()
        if now >= deadline:
            reason = '目录为空或没有有效频道' if catalog is not None else '未收到有效目录回执'
            raise TimeoutError(f'等待区服频道目录超时（尝试查询 {attempts} 次，{reason}）')
        if (attempts < NORMAL_CATALOG_MAX_READS and now >= next_query
                and now <= deadline - SEND_RECEIPT_SECONDS):
            attempts += 1
            next_query = now + NORMAL_CATALOG_RETRY_INTERVAL
            bridge.query_normal_catalog(stopped, context)
            continue
        stopped.wait(min(.1, deadline - now))


def _probe_normal_channel(bridge, stopped, channel_id):
    deadline = monotonic() + 5
    while bridge.normal_channel_id is None and monotonic() < deadline:
        _check_stop(stopped)
        sent = bridge.probe_normal(stopped, channel_id=channel_id)
        if not sent:
            sent = bridge.probe_normal(stopped)
        stopped.wait(.2 if sent else .1)


def _confirm_normal_channel(client, channel_id, *, retry_room=None, checkpoint=None):
    bridge, stopped = client.bridge, client.stopped
    if retry_room is not None:
        bridge.normal_room_release(*retry_room)
    account_context = bridge.normal_catalog_context() if retry_room is None else None
    if channel_id not in _wait_for_normal_catalog(bridge, stopped):
        raise ValueError('当前区服目录未包含指定频道')

    def check_catalog_context():
        if account_context is not None:
            catalog = bridge.normal_catalog(account_context)
            if catalog is None or channel_id not in catalog:
                raise SendContextChanged('未确认同一大厅账号的目标频道')

    if retry_room is None and checkpoint is not None:
        checkpoint()
    check_catalog_context()
    if retry_room is None:
        if not client.read_room_owner_identity():
            _check_stop(stopped)
            raise TimeoutError('未收到当前大厅账号的有效房主资料回执')
        check_catalog_context()
    _probe_normal_channel(bridge, stopped, channel_id)
    check_catalog_context()
    if bridge.normal_channel_id != channel_id:
        if retry_room is None and checkpoint is not None:
            checkpoint()
        with bridge.lock:
            check_catalog_context()
            if retry_room is None:
                needs_admission = bridge.normal_channel_id != channel_id
            else:
                needs_admission = bridge.normal_room_release(*retry_room) is NormalRoomRelease.DISCONNECTED
            context = client.mutation_context()
        if needs_admission:
            _check_stop(stopped)
            _require_no_battle(bridge.pid)
            bridge.admit_normal(channel_id, stopped, expected_context=context)
    if bridge.normal_channel_id != channel_id:
        raise RuntimeError('当前大厅已在其他房间频道，未发送建房请求')
    if retry_room is not None:
        with bridge.lock:
            # The prior role ID is still bound to the same authenticated master connection.
            if (bridge.normal_room_release(*retry_room) is not NormalRoomRelease.RECONNECTED
                    or client.room_owner_id is None):
                raise InterruptedError('未确认旧对局退出后的普通频道及账号')
            return client.mutation_context()
    check_catalog_context()


def _confirm_adventure_channel(client, *, checkpoint=None, progress=lambda message: None):
    bridge, stopped = client.bridge, client.stopped
    paused = 0.0

    def active_now():
        return monotonic() - paused

    def check():
        nonlocal paused
        if checkpoint is not None:
            before = monotonic()
            checkpoint()
            paused += monotonic() - before
        _check_stop(stopped)
        if bridge.error:
            raise RuntimeError(bridge.error)
        if lobby_pid() != bridge.pid:
            raise RuntimeError('游戏大厅已改变')

    check()
    if bridge.adventure_user_id is None:
        bridge.send('master', 'getClientRpgUserInfo', [], stopped)
    deadline = active_now() + 25
    while bridge.adventure_user_id is None:
        check()
        if active_now() >= deadline:
            raise TimeoutError('等待冒险账号资料超时')
        stopped.wait(.1)
    if not bridge.rpg_authenticated and bridge.probe_rpg(stopped):
        stopped.wait(1)
    if not bridge.rpg_authenticated:
        bridge.enter_room_adventure(stopped)
    # 已有连接的握手可能发生在挂接之前，用房间列表回执确认；尚无连接时沿用频道申请。
    deadline = active_now() + 60
    next_nudge = active_now()
    while not bridge.rpg_authenticated:
        check()
        if active_now() >= next_nudge:
            next_nudge = active_now() + 5
            if bridge.rpg_socket is not None:
                # socket 已经有了但握手发生在挂接之前：发一条读请求确认频道可用。
                bridge.send('rpg', 'getRpgRoomList', [], stopped)
            else:
                bridge.enter_room_adventure(stopped)
        if active_now() >= deadline:
            raise TimeoutError(f'等待冒险频道登录超时，未确认服务器频道；未发送建房请求'
                               f'（诊断：entry_sent={bridge.channel_entry_sent}, '
                               f'rpg_port={bridge.rpg_port}, '
                               f'rpg_socket={bridge.rpg_socket is not None}, '
                               f'master={bridge.master_socket is not None}）')
        bridge.probe_rpg(stopped)
        stopped.wait(.15)
    progress('已确认冒险账号与频道，沿用当前冒险模式。')


def _require_no_battle(pid):
    if lobby_pid() != pid:
        raise RuntimeError('游戏大厅已改变')
    if AdventureBattleExit.find_battle(pid) is not None:
        raise RuntimeError('已有战斗端在运行')


def _wait_for_new_battle(lobby, room_id, started_at, stopped, *, scene_id, race_type=None, deadline=None,
                         checkpoint=None):
    if deadline is None:
        deadline = monotonic() + 90
    bound_lobby = psutil.Process(lobby)

    def check_stop():
        _check_stop(stopped)

    def require_lobby():
        if lobby_pid() != lobby or not bound_lobby.is_running():
            raise RuntimeError('游戏大厅已改变')

    def owns_battle(process):
        require_lobby()
        return (AdventureBattleExit.find_battle(lobby) == process.pid
                and psutil.Process(process.pid) == process and process.is_running())

    while monotonic() < deadline:
        if checkpoint is not None:
            checkpoint()
        check_stop()
        require_lobby()
        ready = pending = None
        try:
            pid = AdventureBattleExit.find_battle(lobby)
            if pid is not None:
                process = psutil.Process(pid)
                if process.create_time() >= started_at:
                    if not initialized_battle_launch(process, room_id):
                        pending = process
                    else:
                        if (scene_id, race_type) == (MAP_ID, RACE_TYPE):
                            playable = False
                            with ChallengeBattle(dry_run=True, expected_process=process) as battle:
                                battle.verify_playable()
                                playable = True
                        else:
                            playable = _playing(process, expected_map=scene_id)
                        if playable and initialized_battle_launch(process, room_id):
                            ready = process
        except (BattleProcessPending, psutil.NoSuchProcess):
            pass
        except (RuntimeError, OSError, KeyError):
            # Map, room components and player can appear at different times during GameInit.
            pass
        if pending is not None:
            reason = close_disconnected_loading_battle(
                pending, room_id, stopped, still_owned=lambda: owns_battle(pending),
                check_stop=check_stop, checkpoint=checkpoint)
            if reason is not None:
                raise _BattleLoadingDisconnected(pending, reason)
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        if ready is not None:
            check_stop()
            require_lobby()
            return ready
        stopped.wait(min(.2, remaining))
    check_stop()
    raise _BattleLoadTimeout(f'未确认本房间的地图 {scene_id} 战斗端已加载')


def _report(data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def _report_error(error, password):
    print(_redacted_error(error, password), file=sys.stderr)


def _redacted_error(error, password):
    message = str(error)
    if _SERVER_REJECTION.fullmatch(message):
        return message
    return message.replace(password, '***') if isinstance(password, str) and password else message


def _zombie_settings(password, rule_value, scene, limit, rule_type):
    return NormalRoomSettings('丧尸围城', password, RACE_TYPE, scene, limit, rule_type=rule_type, rule_value=rule_value)


def _create_normal(client, pid, channel, settings, stopped, report, *, checkpoint=None, retry_room=None):
    if retry_room is None:
        _confirm_normal_channel(client, channel, checkpoint=checkpoint)

    def ready_binding():
        if checkpoint is not None:
            checkpoint()
        _check_stop(stopped)
        _require_no_battle(pid)
        with client.bridge.lock:
            owner = client.room_owner_id
            if owner is None:
                raise SendContextChanged('建房前大厅账号连接已变化，原房主资料已失效')
            return owner, client.mutation_context()

    def create(expected_context, release_proof):
        options = {'retry_room': release_proof} if release_proof is not None else {}
        return client.bridge.create_normal_room(
            channel, settings, stopped, expected_context=expected_context, character_id=character_id, **options)

    character_id, context = ready_binding()
    try:
        receipt = create(context, retry_room)
    except NativeSendNotSent:
        current_owner, current_context = ready_binding()
        if current_owner != character_id:
            raise SendContextChanged('建房重试前房主角色已变化') from None
        if current_context != context:
            if retry_room is None:
                raise SendContextChanged('建房重试前频道连接已变化') from None
            old_room = retry_room[:2]
            context = _confirm_normal_channel(client, channel, retry_room=old_room)
            if ready_binding() != (character_id, context):
                raise SendContextChanged('建房重试前房主角色或频道连接已变化') from None
            retry_room = (*old_room, context)
        action = '重新建房' if retry_room is not None else '建房'
        report({'retrying_normal_room_create': True, 'reason': f'{action}请求尚未发送，正在重试一次。'})
        receipt = create(context, retry_room)
    if (receipt.channel_id, receipt.race_type, receipt.scene_id) != (channel, settings.race_type, settings.scene_id):
        raise RuntimeError('建房回执中的频道、模式或地图与请求不一致')
    if retry_room is not None and receipt.room_id == retry_room[0].room_id:
        raise RuntimeError('建房回执仍是上一个房间，未重新开局')
    report({'room_id': receipt.room_id, 'channel_id': receipt.channel_id, 'race_type': receipt.race_type,
            'scene_id': receipt.scene_id, 'password_protected': receipt.password_protected})
    return receipt


def _confirm_battle_entry(lobby, room_id, started_at, stopped, report, *, scene_id, race_type=None, deadline=None,
                          checkpoint=None):
    report({'started_room_id': room_id})
    try:
        process = _wait_for_new_battle(lobby, room_id, started_at, stopped, scene_id=scene_id,
                                       race_type=race_type, deadline=deadline, checkpoint=checkpoint)
    except _BattleLoadingDisconnected as exc:
        report({'loading_disconnected_room_id': room_id, 'battle_pid': exc.process.pid, 'reason': str(exc)})
        raise
    _check_stop(stopped)
    report({'joined_room_id': room_id, 'battle_pid': process.pid})
    return process


def _start_normal(client, pid, receipt, stopped, *, checkpoint=None):
    if checkpoint is not None:
        checkpoint()
    _check_stop(stopped)
    _require_no_battle(pid)
    context = client.bridge.normal_room_context(receipt)
    deadline = context.joined_at + NORMAL_LOAD_TIMEOUT
    if monotonic() >= deadline:
        raise TimeoutError(f'加入房间已满 {NORMAL_LOAD_TIMEOUT} 秒，未发送开局请求')
    started_at = time()
    start = client.bridge.start_normal_room(receipt, stopped, expected_context=client.mutation_context(),
                                            deadline=deadline)
    if start.room_id != receipt.room_id:
        raise RuntimeError('开局回执与已创建的房间不一致')
    return started_at, deadline, context


def _normal_launch_matches(process, room_id, started_at):
    return (process.create_time() >= started_at and process.is_running()
            and battle_launch_matches_room(process, room_id))


def _wait_for_normal_room_release(client, lobby, room, context, started_at, stopped, *, checkpoint=None,
                                  old_battle=None):
    deadline = monotonic() + NORMAL_RETURN_TIMEOUT
    battle_exit = AdventureBattleExit()
    request_outcome = None
    force_requested = False
    reason = '未确认旧对局已退出'

    def check_lobby():
        _check_stop(stopped)
        if lobby_pid() != lobby:
            raise InterruptedError('等待旧对局退出时，游戏大厅已改变')

    def room_release():
        check_lobby()
        return client.bridge.normal_room_release(room, context)

    def same_battle(process):
        return (battle_exit.find_battle(lobby) == process.pid
                and psutil.Process(process.pid) == process
                and _normal_launch_matches(process, room.room_id, started_at))

    def call_native(method, process, **options):
        from frida import (InvalidOperationError, OperationCancelledError, PermissionDeniedError,
                           ProcessNotFoundError, ProcessNotRespondingError, TimedOutError, TransportError)

        try:
            return method(lobby, stopped, expected_process=process, **options)
        except InterruptedError:
            raise
        except (RuntimeError, OSError, psutil.Error, InvalidOperationError, OperationCancelledError,
                PermissionDeniedError, ProcessNotFoundError, ProcessNotRespondingError, TimedOutError,
                TransportError):
            return None

    def request_return(process):
        if checkpoint is not None:
            checkpoint()
        if room_release() is NormalRoomRelease.RELEASED or monotonic() >= deadline:
            return None
        # Let lobby receipts update room state while the native observer attaches.
        if call_native(battle_exit.watch, process) is None:
            return None
        if checkpoint is not None:
            checkpoint()
        with client.bridge.lock:
            if room_release() is NormalRoomRelease.RELEASED or monotonic() >= deadline:
                return None
            if not same_battle(process):
                return None
            check_lobby()
            # Even an uncertain dispatch must not be repeated.
            return call_native(battle_exit.request, process, ready_only=True) is not None

    def force_return(process):
        if checkpoint is not None:
            checkpoint()
        with client.bridge.lock:
            room_release()
            if not same_battle(process):
                return False
            check_lobby()
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass  # Verify exit as usual if the process ended before kill.
            except (psutil.Error, OSError) as error:
                raise RuntimeError(f'无法强制关闭本局 Unity 战斗端（{type(error).__name__}）') from error
            return True

    try:
        while True:
            remaining = deadline - monotonic()
            release = room_release()
            try:
                pid = battle_exit.find_battle(lobby)
                if pid is None and (old_battle is None or not old_battle.is_running()):
                    if release is not NormalRoomRelease.PENDING:
                        _check_stop(stopped)
                        return release
                    reason = '未检测到旧 Unity 战斗端' if old_battle is None else '旧 Unity 战斗端已退出'
                    reason += '，未收到普通频道离房回执（callBackLeaveRoom / callBackWasKickedRoom）'
                elif pid is None:
                    reason = '旧 Unity 战斗端仍在运行，当前进程归属未确认'
                else:
                    process = psutil.Process(pid)
                    if old_battle is not None and old_battle != process:
                        raise InterruptedError('等待旧对局退出时，战斗端进程已变化')
                    can_prepare = (remaining > 0 and not force_requested and release is not NormalRoomRelease.RELEASED
                                   and request_outcome is None)
                    if (old_battle is None or can_prepare) and _normal_launch_matches(process, room.room_id, started_at):
                        old_battle = process
                        if can_prepare:
                            request_outcome = request_return(process)
                    if (remaining <= 0 and not force_requested and old_battle is not None
                            and force_return(old_battle)):
                        force_requested = True
                        deadline = monotonic() + NORMAL_FORCED_EXIT_TIMEOUT
                        continue
                    if force_requested:
                        reason = '已请求强制关闭，本局 Unity 战斗端仍在运行'
                    elif old_battle is None:
                        reason = '未确认当前战斗端属于超时的旧对局'
                    elif release is NormalRoomRelease.RELEASED:
                        reason = '已收到普通频道离房回执，旧 Unity 战斗端仍在运行'
                    elif request_outcome is None:
                        reason = '旧 Unity 战斗端仍在运行，原生返厅入口未就绪'
                    elif battle_exit.error:
                        reason = '原生返厅执行失败，旧 Unity 战斗端仍在运行'
                    elif request_outcome:
                        reason = '已请求原生返厅，旧 Unity 战斗端仍在运行'
                    else:
                        reason = '原生返厅请求结果未确认，旧 Unity 战斗端仍在运行'
            except (BattleProcessPending, psutil.NoSuchProcess):
                reason = '未确认旧对局的战斗端身份或退出状态'
            if remaining <= 0:
                break
            stopped.wait(min(.2, remaining))
        _check_stop(stopped)
        raise TimeoutError(f'{reason}，未创建新对局')
    finally:
        battle_exit.close()


def create_and_enter_normal(*, channel_id=None, channel_type=None, settings: NormalRoomSettings,
                            stopped, report, checkpoint=None, on_lobby_bound=None):
    """Create an ordinary room and skip confirmed loading failures until a battle is ready."""
    stage = '连接大厅'
    try:
        with _normal_room_connection(stopped, checkpoint=checkpoint) as (client, pid):
            if on_lobby_bound is not None:
                on_lobby_bound(psutil.Process(pid))
            stage = '创建并加入房间'
            _require_no_battle(pid)
            if channel_type is not None:
                if type(channel_type) is not int or channel_type not in (1, 2) or channel_id is not None:
                    raise ValueError('请选择一种普通房间频道类型')
                _wait_for_normal_catalog(client.bridge, stopped)
                channel_id = client.bridge.normal_channel_for_type(channel_type)
            retry_room = None
            while True:
                receipt = None
                try:
                    stage = '重新创建并加入房间' if retry_room else '创建并加入房间'
                    receipt = _create_normal(client, pid, channel_id, settings, stopped, report,
                                             checkpoint=checkpoint, retry_room=retry_room)
                    stage = '重新开局并进入战斗' if retry_room else '开局并进入战斗'
                    started_at, deadline, context = _start_normal(client, pid, receipt, stopped, checkpoint=checkpoint)
                except NormalRoomLeftBeforeStart as departure:
                    room = departure.room
                    if ((receipt is not None and room is not receipt)
                            or (room.channel_id, room.race_type, room.scene_id)
                            != (channel_id, settings.race_type, settings.scene_id)
                            or (retry_room is not None and room.room_id == retry_room[0].room_id)):
                        raise
                    _check_stop(stopped)
                    _require_no_battle(pid)
                    if client.bridge.normal_room_release(room, departure.context) is not NormalRoomRelease.RELEASED:
                        raise
                    retry_room = room, departure.context
                    report({'left_room_id': room.room_id})
                    continue
                try:
                    process = _confirm_battle_entry(pid, receipt.room_id, started_at, stopped, report,
                                                     scene_id=receipt.scene_id, race_type=receipt.race_type,
                                                     deadline=deadline, checkpoint=checkpoint)
                    break
                except (_BattleLoadTimeout, _BattleLoadingDisconnected) as error:
                    if isinstance(error, _BattleLoadTimeout):
                        report({'timed_out_room_id': receipt.room_id, 'timeout_seconds': NORMAL_LOAD_TIMEOUT})
                    stage = '等待旧对局退出'
                    old_battle = error.process if isinstance(error, _BattleLoadingDisconnected) else None
                    release = _wait_for_normal_room_release(client, pid, receipt, context, started_at, stopped,
                                                            checkpoint=checkpoint, old_battle=old_battle)
                    retry_room = receipt, context
                    if release in (NormalRoomRelease.DISCONNECTED, NormalRoomRelease.RECONNECTED):
                        stage = '重新确认普通频道'
                        _require_no_battle(pid)
                        replacement = _confirm_normal_channel(client, channel_id, retry_room=retry_room)
                        retry_room += (replacement,)
            stage = '分离大厅连接'
        _check_stop(stopped)
        return process
    except NativeSendNotSent as error:
        raise InterruptedError(f'{stage}失败：{_redacted_error(error, settings.password)}') from None
    except InterruptedError as error:
        raise InterruptedError(_redacted_error(error, settings.password)) from None
    except COMMAND_ERRORS as error:
        raise RoomEntryError(f'{stage}失败：{_redacted_error(error, settings.password)}') from None


def create_and_enter_zombie(*, password='132', stopped, report, rule_value=1, scene=MAP_ID, limit=6, rule_type=4,
                           checkpoint=None, on_lobby_bound=None):
    """Return the playable process after creating and starting one Zombie Siege room."""
    if scene != MAP_ID:
        raise ValueError('当前开局验证仅支持丧尸围城地图 47')
    return create_and_enter_normal(
        channel_id=ZOMBIE_CHANNEL, settings=_zombie_settings(password, rule_value, scene, limit, rule_type),
        stopped=stopped, report=report, checkpoint=checkpoint, on_lobby_bound=on_lobby_bound,
    )


def create_and_enter_adventure(*, difficulty_id, scene_id, password='132', stopped, report, checkpoint=None,
                               progress=lambda message: None, on_lobby_bound=None, multiple_id=1, camp=None):
    """Create a room on the authenticated Adventure channel, without using the lobby UI."""
    entry = adventure_room_entry(difficulty_id)
    from macroflow.execution.ssjj_room_catalog import adventure_difficulty_selection

    adventure_difficulty_selection(entry.key, difficulty_id, multiple_id)
    if camp is not None and (type(camp) is not int or camp not in (1, 2)):
        raise ValueError('冒险阵营须为风暴（1）或雷霆（2）。')
    if type(scene_id) is not int or scene_id <= 0:
        raise ValueError('未核实的冒险地图 ID')
    if entry.map_id != scene_id:
        raise ValueError('冒险难度与地图未在目录中唯一匹配')
    bridge = None
    creation_not_sent = False
    stage = '连接大厅'
    try:
        pid = lobby_pid()
        if pid is None:
            raise RuntimeError('未发现已运行的游戏大厅')
        _require_no_battle(pid)
        with _room_connection(stopped, checkpoint=checkpoint) as (client, connected_pid):
            bridge = client.bridge
            if connected_pid != pid:
                raise RuntimeError('游戏大厅已改变')
            if on_lobby_bound is not None:
                on_lobby_bound(psutil.Process(pid))
            stage = '确认冒险频道'
            progress('默认已在冒险模式，后台确认账号与频道后创建 Unity 对局。')
            _confirm_adventure_channel(client, checkpoint=checkpoint, progress=progress)
            # 客户端正常进房前会先发这条：不用极速/剧情战备武器，改用自己的装配。
            # 不发的话服务器按默认发期限武器（打完回收），看起来就像“武器不是自己的”。
            try:
                client.bridge.send('rpg', 'notUsePlotWeapon', [1, 1], stopped)
                progress('已通知服务器：不使用极速战备武器，改用自己的装配')
            except Exception as exc:
                progress(f'未确认能否关闭极速战备武器：{exc}')
            if checkpoint is not None:
                checkpoint()
            _check_stop(stopped)
            _require_no_battle(pid)
            stage = '创建并加入房间'
            started_at = time()
            try:
                receipt = client.bridge.create_adventure_room(
                    difficulty_id, password, stopped, multiple_id=multiple_id, camp=camp,
                    expected_context=client.mutation_context())
            except NativeSendNotSent:
                # Team preparation may have succeeded, but the room was not posted.
                creation_not_sent = True
                raise
            if (receipt.difficulty_id, receipt.multiple_id) != (difficulty_id, multiple_id):
                raise RuntimeError('建房回执中的冒险难度与请求不一致')
            if camp is not None and receipt.camp != camp:
                raise RuntimeError('建房回执中的冒险阵营与请求不一致')
            from macroflow.execution.ssjj_room_catalog import adventure_difficulty_label
            progress(f'已确认本队开局难度：{adventure_difficulty_label(entry.key, receipt.difficulty_id, receipt.multiple_id)}'
                     f'（队伍回执 difficulty={receipt.difficulty_id}, multiple={receipt.multiple_id}）')
            report({'room_id': receipt.room_id, 'difficulty_id': receipt.difficulty_id,
                    'multiple_id': receipt.multiple_id, 'camp': receipt.camp,
                    'password_protected': receipt.password_protected})
            # This Adventure receipt already includes the same team's start callback.
            stage = '进入战斗'
            process = _confirm_battle_entry(pid, receipt.room_id, started_at, stopped, report,
                                            scene_id=scene_id, checkpoint=checkpoint)
            stage = '分离大厅连接'
        _check_stop(stopped)
        return process
    except NativeSendNotSent as error:
        if creation_not_sent:
            raise NativeSendNotSent(_redacted_error(error, password)) from None
        # A later send can fail after the room already exists; never re-create it.
        raise InterruptedError(_redacted_error(error, password)) from None
    except InterruptedError as error:
        raise InterruptedError(_redacted_error(error, password)) from None
    except COMMAND_ERRORS as error:
        failure = RoomEntryError(f'{stage}失败：{_redacted_error(error, password)}')
        if bridge is not None and stopped.is_set() and bridge.error:
            # The workflow treats a shared stop flag as cancellation, so publish its cause first.
            progress(str(failure))
        raise failure from None


def _confirm_festival_channel(client, stopped, checkpoint, progress=lambda message: None):
    bridge = client.bridge
    if bridge.adventure_user_id is None:
        bridge.send('master', 'getClientRpgUserInfo', [], stopped)
    deadline = monotonic() + 30
    while bridge.adventure_user_id is None:
        _check_stop(stopped)
        if monotonic() >= deadline:
            raise TimeoutError('等待活动账号资料超时')
        if checkpoint is not None:
            checkpoint()
        stopped.wait(.1)
    bridge.enter_festival(stopped)
    deadline = monotonic() + 45
    queued = False
    previous_status = None
    while bridge.festival_socket is None:
        _check_stop(stopped)
        status = bridge.festival_entry_status()
        if status != previous_status:
            progress(status + '。')
            previous_status = status
        if bridge.festival_queue_position is not None and not queued:
            deadline = monotonic() + 900
            queued = True
        if monotonic() >= deadline:
            raise TimeoutError(f'等待客户端活动频道登录超时：{status}')
        if checkpoint is not None:
            checkpoint()
        bridge.probe_festival(stopped)
        stopped.wait(.15)


def create_and_enter_activity(*, festival_id, difficulty_id, scene_id, stopped, report,
                              checkpoint=None, on_lobby_bound=None, expected_lobby=None,
                              progress=lambda message: None):
    entries = [entry for category in ('adventure', 'activity') for entry in room_entries(category)
               if entry.transport == 'festival' and entry.group_id == festival_id
               and difficulty_id in dict(entry.options)]
    if len(entries) != 1 or entries[0].map_id != scene_id:
        raise ValueError('活动、难度与地图未在目录中唯一匹配')
    settings = level_room_settings(entries[0])
    connect_options = {}
    if expected_lobby is not None:
        connect_options['expected_lobby'] = expected_lobby
    if scene_id == MOJIN_MAP_ID:
        from macroflow.execution.mojin_activity import MojinRoomCreationBridge
        connect_options['bridge_type'] = MojinRoomCreationBridge
    stage = '连接大厅'
    try:
        with _room_connection(stopped, checkpoint=checkpoint, **connect_options) as (client, pid):
            if on_lobby_bound is not None:
                on_lobby_bound(psutil.Process(pid))
            _require_no_battle(pid)
            stage = '进入活动频道'
            _confirm_festival_channel(client, stopped, checkpoint, progress)
            if scene_id == MOJIN_MAP_ID:
                stage = '确认摸金角色身份'
                client.bridge.confirm_festival_owner(stopped, checkpoint=checkpoint)
            _require_no_battle(pid)
            stage = '创建活动队伍并开局'
            if checkpoint is not None:
                checkpoint()
            _check_stop(stopped)
            progress(f'正在进入活动 {festival_id}，难度 {difficulty_id}。')
            started_at = time()
            receipt = client.bridge.create_festival_room(festival_id, difficulty_id, stopped)
            if (receipt.festival_id, receipt.difficulty_id) != (festival_id, difficulty_id):
                raise RuntimeError('活动开局回执与所选项目不一致')
            report({'room_id': receipt.room_id, 'festival_id': festival_id, 'difficulty_id': difficulty_id,
                    'race_type': settings['race_type'], 'password_protected': False})
            stage = '进入活动战斗'
            process = _confirm_battle_entry(pid, receipt.room_id, started_at, stopped, report,
                                            scene_id=scene_id, checkpoint=checkpoint)
        _check_stop(stopped)
        return process
    except FestivalMatchBusy as error:
        if scene_id == MOJIN_MAP_ID:
            raise
        raise RoomEntryError(f'{stage}失败：{error}') from None
    except InterruptedError:
        raise
    except COMMAND_ERRORS as error:
        raise RoomEntryError(f'{stage}失败：{error}') from None


def main(argv=None):
    options = _parser().parse_args(argv)
    password, client = '', None
    stopped, finished = Event(), Event()
    watcher = None
    status = 0
    try:
        password = _password(options.password_stdin)
        watcher = Thread(target=_watch_stop, args=(stopped, finished), daemon=True)
        watcher.start()
        if options.kind == 'zombie-siege' and options.enter_only:
            create_and_enter_zombie(password=password, stopped=stopped, report=_report,
                                    rule_value=options.rule_value, scene=options.scene,
                                    limit=options.limit, rule_type=options.rule_type)
            return 0
        if options.kind == 'adventure':
            client, pid = _connect(stopped)
            _require_no_battle(pid)
            _confirm_adventure_channel(client)
            _check_stop(stopped)
            _require_no_battle(pid)

            # 客户端在建队前发过一次；这里在建房请求前再补一次，覆盖“必须在建房前一刻”的情况。
            try:
                client.bridge.send('rpg', 'notUsePlotWeapon', [1, 1], stopped)
            except Exception:
                pass
            receipt = client.bridge.create_adventure_room(
                options.difficulty, password, stopped, multiple_id=options.multiple_id,
                camp=options.camp,
                expected_context=client.mutation_context())
            _report({'room_id': receipt.room_id, 'difficulty_id': receipt.difficulty_id,
                     'multiple_id': receipt.multiple_id, 'camp': receipt.camp,
                     'password_protected': receipt.password_protected})
        else:
            if options.kind == 'zombie-siege':
                channel = ZOMBIE_CHANNEL
                settings = _zombie_settings(password, options.rule_value, options.scene, options.limit, options.rule_type)
            else:
                channel = options.channel
                settings = NormalRoomSettings(
                    options.name, password, options.race, options.scene, options.limit,
                    sub_race_type=options.sub_race, rule_type=options.rule_type, rule_value=options.rule_value,
                    revive_time=options.revive_time)
            with _normal_room_connection(stopped) as (room_client, pid):
                _create_normal(room_client, pid, channel, settings, stopped, _report)
    except KeyboardInterrupt:
        print('已停止', file=sys.stderr)
        status = 130
    except RoomEntryError as error:
        print(error, file=sys.stderr)
        status = 1
    except COMMAND_ERRORS as error:
        _report_error(error, password)
        status = 1
    finally:
        finished.set()
        if watcher is not None:
            watcher.join()
        if client is not None:
            try:
                _close_client(client)
            except COMMAND_ERRORS as error:
                _report_error(error, password)
                if not status:
                    status = 1
    return status


if __name__ == '__main__':
    raise SystemExit(main())
