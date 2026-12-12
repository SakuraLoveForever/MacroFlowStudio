"""Script actions for the SSJJ challenge room and combat session."""

from contextlib import contextmanager
from dataclasses import dataclass
import re
from time import monotonic

from psutil import Error as ProcessError, Process

from macroflow.core.action_parameters import (
    AIM_TARGETS, CHALLENGE_ACTIONS, CHALLENGE_AIM, CREATE_AND_JOIN_ROOM,
)
from macroflow.execution.ssjj_room_catalog import (
    ROOM_CHANNELS, adventure_difficulty_selection, normal_room_settings, room_entries, room_entry,
)


_MOJIN_ACTIVITY = ('activity', '68:10014', 100021)
_RETURN_GRACE_SECONDS = 30

# Live verified on 2026-11-15 in room 118587231150525: 83 turn
# requests, 80 observed turns and 5 left-button fire intervals.
AIM_EXECUTION_AVAILABLE = True


@dataclass(frozen=True)
class _CreatedChallenge:
    room_id: str
    process: Process
    lobby: Process
    map_id: int = 47
    race_type: int | None = None
    adventure_difficulty: tuple[int, int] | None = None


def _room_selection(action):
    return action.get('channel'), action.get('mode'), action.get('difficulty')


def execution_blocker(kind, *, action=None):
    if kind == CREATE_AND_JOIN_ROOM:
        if action is not None:
            entry = room_entry(action.get('channel'), action.get('mode'))
            if entry is None:
                return '请选择游戏目录中的地图或关卡。'
    if kind == CHALLENGE_AIM and not AIM_EXECUTION_AVAILABLE:
        return '自瞄攻击待实机验证。确认实机瞄准与左键开火后才能执行。'
    return ''


def room_action_error(action):
    entry = room_entry(action.get('channel'), action.get('mode'))
    if entry is None:
        return '请选择该类别下的地图、关卡或活动。'
    difficulty = action.get('difficulty')
    if type(difficulty) is not int or difficulty not in dict(entry.options):
        return f'请选择该项目的{entry.option_label}。'
    if entry.transport == 'rpg':
        camp = action.get('camp')
        if camp is not None and (type(camp) is not int or camp not in (1, 2)):
            return '冒险阵营须为风暴（1）或雷霆（2）。'
        try:
            adventure_difficulty_selection(entry.key, difficulty, action.get('multiple_id', 1))
        except ValueError as error:
            return str(error)
    password = action.get('room_password')
    if not entry.accepts_password and password != '':
        return '该活动没有房间密码设置。'
    if (type(password) is not str or not re.fullmatch(r'[a-z0-9 ]{0,6}', password)
            or password.strip() != password):
        return '房间密码最长 6 位，只能输入小写字母、数字和中间空格，留空为公开房间。'
    return ''


def aim_action_error(action):
    if action.get('target_point') not in ('head', 'center', 'feet'):
        return '请选择头部、身体或脚部。'
    seconds = action.get('seconds')
    if type(seconds) is not int or not 0 <= seconds <= 30:
        return '攻击时长须为 0 至 30 秒，0 表示持续。'
    if type(action.get('use_weapon_skill', True)) is not bool:
        return '武器 E 技能设置必须是布尔值。'
    return ''


def challenge_process(player):
    match = player._created_challenge_battle
    if match is None:
        return None
    from macroflow.execution.adventure_battle_exit import initialized_battle_launch

    if not initialized_battle_launch(match.process, match.room_id):
        raise RuntimeError('刚创建的房间已离开或发生变化，已停止动作。')
    return match.process


def native_adventure_process(player, room):
    """Reuse only the initialized battle with this script's observed team difficulty."""
    entry = room_entry('adventure', room['mode'])
    expected = adventure_difficulty_selection(entry.key, room['difficulty'], room.get('multiple_id', 1))
    match = player._created_challenge_battle
    if match is None:
        raise RuntimeError('当前对局缺少已确认的冒险难度，等待所选房间')
    if match.map_id != entry.map_id or match.adventure_difficulty != expected:
        raise RuntimeError(f'当前对局与所选关卡或冒险难度不一致，未复用（要求 {expected[0]}/{expected[1]}）')
    return challenge_process(player)


@contextmanager
def challenge_battle_scope(player, *, expected_process=None, map_id=None, infer_map=False):
    from tools.ssjj_challenge_battle import ChallengeBattle, ChallengeBattleSettled

    match = player._created_challenge_battle
    if map_id is not None and match is not None and map_id != match.map_id:
        raise RuntimeError('寻路地图与刚创建的房间地图不一致，已停止动作。')
    selected_map = map_id
    if selected_map is None and match is not None:
        selected_map = match.map_id
    if selected_map is None and not infer_map:
        selected_map = 47
    options = dict(player=player, expected_process=expected_process)
    if selected_map != 47 or match is not None and match.race_type is not None:
        options['map_id'] = selected_map
        if match is not None:
            options['race_type'] = match.race_type
    try:
        with ChallengeBattle(**options) as battle:
            yield battle
    except ChallengeBattleSettled:
        if (match is not None and player._created_challenge_battle is match
                and expected_process == match.process):
            _return_settled_challenge(player, match)


def _return_settled_challenge(player, match):
    from frida import (InvalidOperationError, OperationCancelledError, PermissionDeniedError,
                       ProcessNotFoundError, ProcessNotRespondingError, TimedOutError, TransportError)
    from macroflow.execution.player.control import PlaybackStopped
    from macroflow.execution.adventure_battle_exit import AdventureBattleExit
    from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
    from macroflow.execution.lobby_rewards import lobby_pid

    stopped, process, lobby = player.stop_event, match.process, match.lobby
    battle_exit = AdventureBattleExit()
    deadline = monotonic() + _RETURN_GRACE_SECONDS
    previous_status = ''
    request_status = None

    def same_lobby():
        return lobby_pid() == lobby.pid and lobby.is_running()

    def check_stop():
        if desktop_key_down(VK_F12):
            stopped.set()
        if stopped.is_set():
            raise PlaybackStopped()

    player._log_event(f'房间 {match.room_id} 已结算，正在返回游戏大厅。')
    try:
        while player._created_challenge_battle is match:
            check_stop()
            deadline += player.wait_while_paused()
            status = '未能确认原游戏大厅和本局 Unity 战斗端的身份'
            try:
                if same_lobby():
                    active_pid = battle_exit.find_battle(lobby.pid)
                    running = process.is_running()
                    if not running and active_pid is None and same_lobby():
                        check_stop()
                        if player._created_challenge_battle is match:
                            player._created_challenge_battle = None
                            player._log_event(f'房间 {match.room_id} 的 Unity 战斗端已退出，大厅画面恢复尚未确认。')
                        return
                    if running and active_pid == process.pid:
                        if request_status:
                            status = ('原生返厅执行失败，本局 Unity 战斗端仍在运行'
                                      if battle_exit.error else request_status)
                        elif battle_exit.manual_return_observed:
                            status = '已观测到手动返厅，本局 Unity 战斗端仍在运行'
                        else:
                            status = '原生返厅入口尚未就绪'
                            if not player.paused and monotonic() < deadline:
                                ready = battle_exit.watch(lobby.pid, stopped, expected_process=process)
                                check_stop()
                                if battle_exit.manual_return_observed:
                                    status = '已观测到手动返厅，本局 Unity 战斗端仍在运行'
                                elif (ready == process.pid and not player.paused and monotonic() < deadline
                                      and player._created_challenge_battle is match and same_lobby()):
                                    request_status = status = '原生返厅请求结果未确认，本局 Unity 战斗端仍在运行'
                                    if battle_exit.request(lobby.pid, stopped, expected_process=process,
                                                           ready_only=True) == process.pid:
                                        request_status = status = '已请求原生返厅，本局 Unity 战斗端仍在运行'
            except (RuntimeError, OSError, ProcessError, InvalidOperationError, OperationCancelledError,
                    PermissionDeniedError, ProcessNotFoundError, ProcessNotRespondingError,
                    TimedOutError, TransportError) as exc:
                status = f'{status}（{type(exc).__name__}）'
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError(f'房间 {match.room_id} 返厅超时，{status}。')
            if status != previous_status:
                player._log_event(status + '。')
                previous_status = status
            if stopped.wait(min(.5, remaining)):
                raise PlaybackStopped()
    finally:
        battle_exit.close()


def run_challenge_action(player, action):
    from macroflow.execution.player.control import PlaybackStopped

    kind = action['type']
    error = room_action_error(action) if kind == CREATE_AND_JOIN_ROOM else aim_action_error(action)
    if error:
        raise ValueError(error)
    blocker = execution_blocker(kind, action=action)
    if blocker:
        raise RuntimeError(blocker)

    player._stop_mojin_aim()
    if player._held_keys or player._held_buttons:
        raise RuntimeError('请先释放脚本已按下的键鼠输入。')
    player.wait_while_paused()
    if kind == CREATE_AND_JOIN_ROOM:
        player._created_challenge_battle = None
        if _room_selection(action) == _MOJIN_ACTIVITY:
            from macroflow.execution.mojin_match import MojinMatch

            try:
                with MojinMatch(stopped=player.stop_event, checkpoint=player.wait_while_paused,
                                log=player._log_event) as match:
                    match.wait_for_battle()
            except InterruptedError:
                if player.stop_event.is_set():
                    raise PlaybackStopped() from None
                raise
            player._log_event('已通过活动匹配进入摸金战场。')
            return

        from tools.ssjj_create_room import (
            create_and_enter_activity, create_and_enter_adventure, create_and_enter_normal, create_and_enter_zombie,
        )

        entry = room_entry(action['channel'], action['mode'])

        room_id = lobby = race_type = observed_difficulty = None
        selected_map = entry.map_id

        def on_lobby_bound(process):
            nonlocal lobby
            lobby = process

        def report(receipt):
            nonlocal room_id, race_type, selected_map, observed_difficulty
            if 'difficulty_id' in receipt and 'multiple_id' in receipt:
                observed_difficulty = receipt['difficulty_id'], receipt['multiple_id']
            if 'race_type' in receipt:
                race_type = receipt['race_type']
            if 'map_id' in receipt:
                if entry.map_id is not None and receipt['map_id'] != entry.map_id:
                    raise RuntimeError('本局实际地图与所选关卡不一致。')
                selected_map = receipt['map_id']
            if 'joined_room_id' in receipt:
                room_id = receipt['joined_room_id']
                player._log_event(f'已进入房间 {room_id} 的对局。')
            elif 'started_room_id' in receipt:
                player._log_event(f'已收到房间 {receipt["started_room_id"]} 的开局回执，正在等待对局加载。')
            elif 'loading_disconnected_room_id' in receipt:
                player._log_event(receipt['reason'])
            elif 'timed_out_room_id' in receipt:
                player._log_event(f'房间 {receipt["timed_out_room_id"]} 等待 {receipt["timeout_seconds"]} 秒未加载，'
                                  '确认旧局退出后将建新房。')
            elif 'left_room_id' in receipt:
                player._log_event(f'服务器确认已离开房间 {receipt["left_room_id"]}，正在重新建房。')
            elif 'retrying_normal_room_create' in receipt:
                player._log_event(receipt['reason'])
            else:
                player._log_event(f'已创建房间 {receipt["room_id"]}，正在请求开局。')

        try:
            options = dict(stopped=player.stop_event, report=report, checkpoint=player.wait_while_paused,
                           on_lobby_bound=on_lobby_bound)
            if entry.transport == 'rpg':
                process = create_and_enter_adventure(
                    difficulty_id=action['difficulty'], scene_id=entry.map_id,
                    password=action['room_password'], multiple_id=action.get('multiple_id', 1),
                    camp=action.get('camp'),
                    progress=player._log_event, **options)
            elif entry.transport == 'normal':
                if entry.key == 'zombie_siege':
                    process = create_and_enter_zombie(password=action['room_password'],
                                                     rule_value=action['difficulty'], **options)
                else:
                    process = create_and_enter_normal(
                        channel_type=1 if action['channel'] == 'competitive' else 2,
                        settings=normal_room_settings(entry, action['difficulty'], action['room_password']), **options)
            else:
                process = create_and_enter_activity(
                    festival_id=entry.group_id, difficulty_id=action['difficulty'], scene_id=entry.map_id,
                    progress=player._log_event, **options)
        except InterruptedError:
            if player.stop_event.is_set():
                raise PlaybackStopped() from None
            raise
        if room_id is None or lobby is None or selected_map is None:
            raise RuntimeError('未确认进入刚创建的房间。')
        player._created_challenge_battle = _CreatedChallenge(room_id, process, lobby, selected_map, race_type,
                                                           observed_difficulty)
        return

    process = challenge_process(player)
    player._validate_execution_display(None, keyboard=True)
    with challenge_battle_scope(player, expected_process=process, infer_map=True) as battle:
        battle.aim(seconds=action['seconds'], target_point=action['target_point'],
                   use_weapon_skill=action.get('use_weapon_skill', True))
