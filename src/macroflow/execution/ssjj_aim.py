"""Generic PvE aim action: persistent boss-first target, configurable fire modes."""
from dataclasses import dataclass
import math
import time

from macroflow.core.action_parameters import (
    AIM_TARGETS, DEFAULT_COMBO_COOLDOWN_MS, DEFAULT_FIRE_MODE, DEFAULT_HOLD_MS,
    DEFAULT_HOLD_UNTIL_SETTLE, DEFAULT_INTERVAL_MS, DEFAULT_SECONDS, DEFAULT_SKILL,
    DEFAULT_TARGET, FIRE_MODES,
)

from .background_policy import background_binding, player_no_focus
from .motion_geometry import (
    AIM_RESPONSE_SECONDS, AIM_TOLERANCE, AimTurnFeedback, TargetLock, aim_error, aim_target_point, select_target,
)


MIN_MS = 10
MAX_MS = 5000
TAP_PRESS_MS = 40
POLL_SECONDS = .03
DEFAULT_CLEAR_MS = 1500
MAX_STEP = 32767
_ORIGIN_XY_TOLERANCE = 60
_ORIGIN_Z_TOLERANCE = 24
_FRAME_READ_RECOVERY_SECONDS = .5
_FIRE_LEASE_MS = 150
_TURN_LEASE_SECONDS = .15  # _ProcessRoute.turn's single-frame command lease


def _valid_point(point):
    return (isinstance(point, (tuple, list)) and len(point) == 3
            and all(type(value) in (int, float) and abs(value) < 1e8 for value in point))


def _at_required_origin(position, origin):
    return (_valid_point(position) and math.dist(position[:2], origin[:2]) <= _ORIGIN_XY_TOLERANCE
            and abs(position[2] - origin[2]) <= _ORIGIN_Z_TOLERANCE)


def aim_action_error(action):
    """Return a configuration error for one 自瞄 action, or None."""
    completion = action.get('completion')
    if completion is not None:
        if completion not in ('red_door', 'boss'):
            return '攻击完成条件无效'
        if not _valid_point(action.get('required_origin')):
            return '红门或 Boss 任务需要明确的攻击站位'
        timeout = action.get('timeout_seconds')
        if type(timeout) not in (int, float) or not 0 < timeout <= 3600:
            return '红门或 Boss 超时须为 0–3600 秒之间的正数'
        if action.get('seconds', 0) or 'fixed_duration_ms' in action:
            return '红门或 Boss 任务使用超时而非固定时长结束'
        if (completion == 'red_door') != ('fixed_target' in action):
            return '红门需要明确射击目标，Boss 战使用自动选敌'
        if completion == 'boss' and action.get('hold_until_settle', DEFAULT_HOLD_UNTIL_SETTLE) is not True:
            return 'Boss 战固定等待同局结算，不能关闭持续到结算。'
    mode = str(action.get('fire_mode', DEFAULT_FIRE_MODE))
    if mode not in dict(FIRE_MODES):
        return '开火方式无效'
    if str(action.get('target_point', DEFAULT_TARGET)) not in dict(AIM_TARGETS):
        return '瞄准位置无效'
    try:
        seconds = int(action.get('seconds', DEFAULT_SECONDS))
    except (TypeError, ValueError):
        return '攻击时长必须是整数秒'
    if not 0 <= seconds <= 3600:
        return '攻击时长必须在 0–3600 秒之间'
    if 'fixed_target' in action and not _valid_point(action['fixed_target']):
        return '定点攻击需要三个有限的地图坐标'
    if 'required_origin' in action and not _valid_point(action['required_origin']):
        return '自瞄站位需要三个有限的地图坐标'
    if 'fixed_target' in action or 'required_origin' in action:
        map_id = action.get('map_id')
        if type(map_id) is not int or map_id <= 0:
            return '定点或站位攻击需要明确的地图编号'
    if 'fixed_duration_ms' in action:
        duration = action['fixed_duration_ms']
        if 'fixed_target' not in action or seconds:
            return '毫秒时长仅用于定点攻击，且不能同时指定秒时长'
        if type(duration) is not int or not 50 <= duration <= 60_000:
            return '定点攻击毫秒时长必须是 50–60000 的整数'
    elif 'fixed_target' in action and not seconds and completion != 'red_door':
        return '定点攻击需要大于 0 秒的时长'
    if type(action.get('use_weapon_skill', DEFAULT_SKILL)) is not bool:
        return '自动使用 E 技能必须是布尔值'
    if type(action.get('hold_until_settle', DEFAULT_HOLD_UNTIL_SETTLE)) is not bool:
        return '持续到结算必须是布尔值'
    if action.get('normal_combo') and 'fixed_target' in action:
        return '定点攻击和普通怪加成需分开设置'
    if action.get('boss_combo') and completion != 'boss':
        return 'Boss 加成只用于 Boss 战'
    if completion == 'boss' and action.get('normal_combo'):
        return 'Boss 战请使用 Boss 加成队列'
    for key, cooldown_key in (('normal_combo', 'combo_cooldown_ms'), ('boss_combo', 'boss_combo_cooldown_ms')):
        steps = action.get(key, ())
        if not isinstance(steps, (list, tuple)) or len(steps) > 32:
            return '加成最多接受 32 个动作'
        if any(not isinstance(step, (list, tuple)) or len(step) != 2
               or not isinstance(step[0], str)
               or (step[0] != 'left' and (len(step[0]) != 1 or step[0] not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'))
               or type(step[1]) is not int or not 50 <= step[1] <= 1000 for step in steps):
            return '加成支持大写字母、数字或 left，每步按住 50–1000 ms'
        cooldown = action.get(cooldown_key, DEFAULT_COMBO_COOLDOWN_MS)
        if type(cooldown) is not int or not 500 <= cooldown <= 120_000:
            return '加成冷却必须是 500–120000 的整数毫秒'
    clear_ms = action.get('clear_ms', DEFAULT_CLEAR_MS)
    if type(clear_ms) is not int or not 50 <= clear_ms <= 10000:
        return '清怪后等待必须是 50–10000 的整数毫秒'
    for key, default in (('hold_ms', DEFAULT_HOLD_MS), ('interval_ms', DEFAULT_INTERVAL_MS)):
        try:
            value = int(action.get(key, default))
        except (TypeError, ValueError):
            return f'{key} 必须是整数毫秒'
        if not MIN_MS <= value <= MAX_MS:
            return f'{key} 必须在 {MIN_MS}–{MAX_MS} ms 之间'
    return None


def aim_config(action):
    error = aim_action_error(action)
    if error:
        raise ValueError(error)
    return {
        'fire_mode': str(action.get('fire_mode', DEFAULT_FIRE_MODE)),
        'target_point': str(action.get('target_point', DEFAULT_TARGET)),
        'seconds': int(action.get('seconds', DEFAULT_SECONDS)),
        'use_weapon_skill': bool(action.get('use_weapon_skill', DEFAULT_SKILL)),
        'hold_until_settle': bool(action.get('hold_until_settle', DEFAULT_HOLD_UNTIL_SETTLE)),
        'clear_ms': action.get('clear_ms', DEFAULT_CLEAR_MS),
        'normal_combo': tuple(tuple(step) for step in action.get('normal_combo', ())),
        'combo_cooldown_ms': action.get('combo_cooldown_ms', DEFAULT_COMBO_COOLDOWN_MS),
        'fixed_target': tuple(action['fixed_target']) if 'fixed_target' in action else None,
        'required_origin': tuple(action['required_origin']) if 'required_origin' in action else None,
        'fixed_duration_ms': action.get('fixed_duration_ms'),
        'hold_ms': int(action.get('hold_ms', DEFAULT_HOLD_MS)),
        'interval_ms': int(action.get('interval_ms', DEFAULT_INTERVAL_MS)),
        'completion': action.get('completion'),
        'timeout_seconds': action.get('timeout_seconds'),
        'boss_combo': tuple(tuple(step) for step in action.get('boss_combo', ())),
        'boss_combo_cooldown_ms': action.get('boss_combo_cooldown_ms', DEFAULT_COMBO_COOLDOWN_MS),
    }


@dataclass(frozen=True)
class AimFrame:
    map_id: int
    tick: int
    cursor_locked: bool
    camera: tuple[float, float, float]
    angles: tuple[float, float]
    gains: tuple[float, float]
    enemies: tuple
    dead: bool
    on_ground: bool
    actor_position: tuple[float, float, float] | None = None
    session: tuple[int, ...] | None = None
    settled: bool = False


class NormalCombo:
    """Timers for a sequential native action queue, without any input side effects."""

    def __init__(self, steps, cooldown_ms, *, started):
        self.steps = steps
        self.cooldown = cooldown_ms / 1000
        self.next_at = started + self.cooldown
        self.index = None
        self.step_end = 0.0

    def cancel(self, now):
        if self.index is not None:
            self.index = None
            self.next_at = now + self.cooldown

    def tick(self, now, *, eligible):
        if not eligible:
            self.cancel(now)
            return None
        if self.index is None:
            if now < self.next_at:
                return None
            self.index = 0
            self.step_end = now + self.steps[0][1] / 1000
        elif now >= self.step_end:
            if self.index + 1 == len(self.steps):
                self.cancel(now)
                return None
            self.index += 1
            self.step_end = now + self.steps[self.index][1] / 1000
        return self.index, self.steps[self.index][0]


class FireCycle:
    """Turn a locked target into left-button on/off pulses for one fire mode."""

    def __init__(self, mode, *, hold_ms=DEFAULT_HOLD_MS, interval_ms=DEFAULT_INTERVAL_MS,
                 clock=time.monotonic):
        if mode not in dict(FIRE_MODES):
            raise ValueError('开火方式无效')
        self.mode = mode
        self.hold = hold_ms / 1000
        self.interval = interval_ms / 1000
        self.clock = clock
        self.firing = False
        self.on_since = 0.0
        self.next_at = 0.0

    def reset(self):
        self.firing = False
        self.next_at = 0.0

    def wants_fire(self, has_target):
        now = self.clock()
        if not has_target:
            self.reset()
            return False
        if self.mode == 'hold':
            return True
        if self.firing:
            limit = TAP_PRESS_MS / 1000 if self.mode == 'tap' else self.hold
            if now - self.on_since >= limit:
                self.firing = False
                self.next_at = now + self.interval
            return self.firing
        if now >= self.next_at:
            self.firing = True
            self.on_since = now
            return True
        return False


def _component(reader, pve, shared, context, name):
    entities, check = pve.context_entities(reader, shared, context)
    components = [value for entity in entities
                  if (value := pve.component_map(reader, entity).get(name))]
    if len(components) != 1:
        raise RuntimeError(f'未读取到唯一的游戏组件：{name}')
    check()
    return components[0], check


def _integer(reader, obj, name):
    import struct
    return struct.unpack('<i', reader.read(reader.field(obj, name), 4))[0]


def read_aim_frame(reader, pve, *, include_enemies=True):
    """Read the rendered camera and room-scoped enemy/death evidence for one tick."""
    import struct

    map_id = reader.map_id()
    state = reader.snapshot()
    if state.map_id != map_id:
        raise pve.SnapshotChanged('采样期间战斗地图变化')
    shared_slot = reader.static(reader.contexts) + reader.fields(reader.contexts)['_sharedInstance']
    shared = reader.ptr(shared_slot)
    if not shared:
        raise pve.SnapshotChanged('战斗会话尚未就绪')
    room_slot = reader.field(shared, '<battleRoom>k__BackingField')
    room = reader.ptr(room_slot)
    room_entities, check_room = pve.context_entities(reader, shared, 'battleRoom')
    room_components = {}
    for entity in room_entities:
        room_components.update(pve.component_map(reader, entity))
    game = room_components['GameStateComponent']
    data_slot = reader.field(room_components['RoomDataComponent'], 'Data')
    data = reader.ptr(data_slot)
    session = map_id, shared, room, game, data
    result = room_components['GameOverComponent']
    settled = reader.read(reader.field(result, 'IsGameOver'), 1) == b'\x01'
    if settled or state.dead:
        check_room()
        if (reader.map_id() != map_id or reader.ptr(shared_slot) != shared
                or reader.ptr(room_slot) != room or reader.ptr(data_slot) != data):
            raise pve.SnapshotChanged('采样期间战斗房间变化')
        return AimFrame(map_id, state.client_time, False, (0, 0, 0), (0, 0), (0, 0), (),
                        state.dead, state.on_ground, getattr(state, 'position', None), session, settled)
    control, check_control = _component(reader, pve, shared, 'userCommand', 'InputComponent')
    cursor = _integer(reader, control, 'CursorState')
    if cursor != 0:
        return AimFrame(map_id, state.client_time, False, (0, 0, 0), (0, 0), (0, 0), (),
                        False, state.on_ground, getattr(state, 'position', None), session)
    camera, check_camera = _component(reader, pve, shared, 'worldCamera',
                                      'CameraTransformComponent')
    config_slot = getattr(reader, '_aim_mouse_config_slot', None)
    if config_slot is None:
        settings_class = reader.find_class(reader.assembly, 'GameSetting', 'Assets.Sources.Config')
        config_slot = reader.static(settings_class) + reader.fields(settings_class)['_config']
        reader._aim_mouse_config_slot = config_slot
    config = reader.ptr(config_slot)
    names = ('MouseSensitivity', 'RawInput', 'MouseReversal')
    settings = tuple(_integer(reader, config, name) for name in names)
    sensitivity, raw, reversal = settings
    player_slot = reader.static(reader.ui) + reader.fields(reader.ui)['MyPlayerEntity']
    player = reader.ptr(player_slot)
    fov_component = pve.component_map(reader, player).get('FovComponent') if player else None
    if fov_component is None:
        raise RuntimeError('开镜倍率尚未就绪')
    fov = _integer(reader, fov_component, 'Fov')
    if not (0 <= sensitivity <= 100 and raw in (0, 1) and reversal in (0, 1) and 0 < fov < 180):
        raise RuntimeError('游戏鼠标设置无效')
    # Count-to-angle gain for relative mouse commands, regardless of RawInput.
    gain = (0.01 + 0.001 * sensitivity) * fov / 90
    enemy_map, enemies = (pve.read_enemies(reader, include_centers=True, include_feet=True, include_dead=True, death_scope=session)
                          if include_enemies else (map_id, ()))
    # Rendered angles include recoil and shake; InputComponent angles do not.
    position = struct.unpack('<3f', reader.read(reader.field(camera, 'position'), 12))
    angles = tuple(struct.unpack('<f', reader.read(reader.field(camera, name), 4))[0]
                   for name in ('Yaw', 'Pitch'))
    if not all(math.isfinite(value) for value in (*position, *angles)):
        raise RuntimeError('游戏相机数据无效')
    check_control()
    check_camera()
    check_room()
    if (reader.map_id() != map_id or enemy_map != map_id
            or reader.ptr(shared_slot) != shared or reader.ptr(config_slot) != config
            or reader.ptr(room_slot) != room or reader.ptr(data_slot) != data
            or reader.ptr(player_slot) != player or _integer(reader, fov_component, 'Fov') != fov
            or tuple(_integer(reader, config, name) for name in names) != settings
            or _integer(reader, control, 'CursorState') != 0
            or reader.read(reader.field(result, 'IsGameOver'), 1) == b'\x01'):
        raise pve.SnapshotChanged('采样期间战斗或输入状态变化')
    return AimFrame(map_id, state.client_time, True, position, angles,
                    (-gain, gain if reversal else -gain), tuple(enemies),
                    False, state.on_ground, getattr(state, 'position', None), session)


def battle_settled(reader, pve):
    """True when the battle room has reported game over (challenge or mojin)."""
    try:
        shared_slot = reader.static(reader.contexts) + reader.fields(reader.contexts)['_sharedInstance']
        shared = reader.ptr(shared_slot)
        if not shared:
            return False
        entities, check = pve.context_entities(reader, shared, 'battleRoom')
        components = {}
        for entity in entities:
            components.update(pve.component_map(reader, entity))
        result = components.get('GameOverComponent')
        if result is None:
            return False
        over = reader.read(reader.field(result, 'IsGameOver'), 1) == b'\x01'
        check()
        return over
    except Exception:
        return False


class _AimInput:
    """Use the background route chosen for this playback, if any."""

    def __init__(self, player, reader, map_id):
        self.reader = reader
        self.route = None
        self.firing = False
        self.renew_fire_at = 0.0
        self.combo_vkey = None
        try:
            from .ssjj_workspace_input import workspace_battle
            with background_binding(player, '自瞄'):
                workspace = workspace_battle(reader.pid)
        except RuntimeError:
            workspace = None
        if workspace is not None:
            try:
                from .ssjj_rift_input import open_workspace_input
                with background_binding(player, '自瞄'):
                    self.route = open_workspace_input(
                        player, reader, map_id, process=workspace.process,
                        background_check=workspace.verify)
            except (RuntimeError, OSError):
                self.route = None
        elif player_no_focus(player):
            from .ssjj_rift_input import open_desktop_input
            with background_binding(player, '自瞄'):
                self.route = open_desktop_input(player, reader, map_id)
        if self.route is None:
            reader.require_foreground()

    def turn(self, dx, dy):
        dx, dy = max(-MAX_STEP, min(MAX_STEP, int(round(dx)))), max(-MAX_STEP, min(MAX_STEP, int(round(dy))))
        if not dx and not dy:
            return
        if self.route is not None:
            return self.route.turn(dx, dy)
        else:
            from macroflow.input.wininput import send_move_relative
            self.reader.require_foreground(activate=False)
            send_move_relative(dx, dy)

    def set_fire(self, want):
        if self.route is not None:
            if want:
                now = time.monotonic()
                if not self.firing or now >= self.renew_fire_at:
                    self.firing = self.route.combat(fire=True, skill=False, lease_ms=_FIRE_LEASE_MS)
                    self.renew_fire_at = now + _FIRE_LEASE_MS / 2000
            elif self.firing:
                self.route.release_combat()
                self.firing = False
        elif want != self.firing:
            from macroflow.input.wininput import send_button
            self.reader.require_foreground(activate=False)
            send_button('left', want)
            self.firing = want

    def press_key(self, vk):
        if self.route is not None:
            self.route.key(vk, True)
            self.route.key(vk, False)
        else:
            from macroflow.input.wininput import send_key
            self.reader.require_foreground(activate=False)
            send_key(vk, True)
            send_key(vk, False)

    def set_combo_key(self, vk):
        if self.combo_vkey == vk:
            return

        def send(key, down):
            if self.route is not None:
                self.route.key(key, down)
            else:
                from macroflow.input.wininput import send_key
                if down:
                    self.reader.require_foreground(activate=False)
                send_key(key, down)

        if self.combo_vkey is not None:
            send(self.combo_vkey, False)
            self.combo_vkey = None
        if vk is not None:
            self.combo_vkey = vk
            send(vk, True)

    def close(self):
        try:
            try:
                self.set_fire(False)
            finally:
                self.set_combo_key(None)
        finally:
            if self.route is not None:
                self.route.close()


def _awaiting_turn(pending, angles, now):
    awaiting = pending.awaiting(angles, now, retry_on_timeout=True)
    retry_at = pending.expires - AIM_RESPONSE_SECONDS + _TURN_LEASE_SECONDS
    return awaiting and (pending.observed_progress or now < retry_at)


def _fixed_aim_tick(frame, point, inputs, cycle, pending, now, *, keep_firing=False):
    valid_distance = math.dist(frame.camera, point) > 1
    error = aim_error(frame.camera, frame.angles, point) if valid_distance else (0.0, 0.0)
    if valid_distance and max(map(abs, error)) <= AIM_TOLERANCE:
        inputs.set_fire(cycle.wants_fire(True))
        return None
    inputs.set_fire(keep_firing and valid_distance)
    if not keep_firing or not valid_distance:
        cycle.reset()
    if not valid_distance:
        return None
    if pending is not None and _awaiting_turn(pending, frame.angles, now):
        return pending
    if inputs.turn(*(round(delta / gain) for delta, gain in zip(error, frame.gains))) is False:
        return None
    expected = tuple(angle + delta for angle, delta in zip(frame.angles, error))
    return AimTurnFeedback(expected, time.monotonic() + AIM_RESPONSE_SECONDS, initial=frame.angles)


def run_aim_action(player, action):
    """Keep the living boss-first target across turns and same-room aim actions."""
    from importlib import import_module
    from .memory_plugin import MemoryPluginUnavailable, import_plugin
    from .player.control import PlaybackStopped

    config = aim_config(action)
    completion = config['completion']
    fixed = config['fixed_target']
    origin = config['required_origin']
    exact_ms = config['fixed_duration_ms']
    duration = exact_ms / 1000 if exact_ms is not None else config['seconds']
    duration_text = f'{exact_ms} ms' if exact_ms is not None else f"{config['seconds']} 秒"

    plugin = import_plugin()
    pve = import_module('.ssjj_pve', plugin.__name__)
    if fixed is None and not callable(getattr(pve, 'read_enemies', None)):
        raise RuntimeError('本机 SSJJ 内存插件不支持读取怪物，请更新插件')
    with plugin.SSJJReader() as reader:
        initial = reader.snapshot()
        map_id = initial.map_id
        if (fixed is not None or origin is not None) and map_id != action['map_id']:
            raise RuntimeError(f"本段攻击仅适用于地图 {action['map_id']}，当前地图 {map_id}")
        if origin is not None and (initial.dead or not initial.on_ground
                                   or not _at_required_origin(initial.position, origin)):
            raise RuntimeError('未到达本段攻击站位，未发送攻击输入')
        inputs = _AimInput(player, reader, map_id)
        cycle = FireCycle(config['fire_mode'], hold_ms=config['hold_ms'],
                          interval_ms=config['interval_ms'], clock=time.monotonic)
        no_target_since = None
        waiting_logged = False
        settle_checked_at = 0.0
        locked_logged = False
        skill_pressed_at = 0.0
        pending_turn = None
        confirmed_target = None
        target_lock = None
        last_tick = None
        started_at = last_fresh_at = time.monotonic()
        frame_error_since = None
        steps = config['boss_combo'] if completion == 'boss' else config['normal_combo']
        cooldown = config['boss_combo_cooldown_ms'] if completion == 'boss' else config['combo_cooldown_ms']
        combo = NormalCombo(steps, cooldown, started=started_at) if steps else None
        if combo is not None and completion == 'boss':
            combo.next_at = started_at
        combo_fire = FireCycle('hold', clock=time.monotonic) if combo is not None else None
        combo_step = None
        battle_identity = None
        seen_boss = False
        door_progress = None
        door_barrier = None

        def reset_lock(*, keep_turn=False):
            nonlocal pending_turn, confirmed_target, combo_step
            inputs.set_fire(False)
            if combo_step is not None:
                combo.cancel(time.monotonic())
                inputs.set_combo_key(None)
                combo_fire.reset()
                combo_step = None
            cycle.reset()
            if not keep_turn:
                pending_turn = None
            confirmed_target = None

        def clear_target_lock():
            saved = vars(player).pop('_ssjj_target_lock', None)
            if saved is not None:
                saved[1].clear()

        try:
            while True:
                if player.stop_event.is_set():
                    raise PlaybackStopped()
                if player.paused:
                    no_target_since = None
                    reset_lock()
                    paused_at = time.monotonic()
                    player.wait_while_paused()
                    started_at += time.monotonic() - paused_at
                    continue
                if completion and time.monotonic() - started_at >= config['timeout_seconds']:
                    raise TimeoutError('红门击破或 Boss 结算尚未确认，任务超时')
                if origin is None and duration and time.monotonic() - started_at >= duration:
                    player._log_event(f'自瞄已达到设定时长 {duration_text}，结束。')
                    return None
                door_state = None
                if completion == 'red_door' and door_progress is not None:
                    # Read the message before the frame that will authorize input
                    # or completion: a same-map room replacement must be observed.
                    door_state = door_progress.sample(battle_identity)
                sampled_at = time.monotonic()
                try:
                    frame = (read_aim_frame(reader, pve) if fixed is None
                             else read_aim_frame(reader, pve, include_enemies=False))
                except MemoryPluginUnavailable as exc:
                    if origin is not None:
                        raise RuntimeError('站位攻击未完成：游戏状态读取不可用。') from exc
                    player._log_event(f'内存读取插件不可用，停止自瞄：{exc}')
                    return None
                except plugin.GameUnavailable as exc:
                    if str(exc) != '无效的游戏内存范围':
                        if origin is not None:
                            raise RuntimeError('站位攻击未完成：对局已结束或状态不可读。') from exc
                        player._log_event(f'对局已结束或游戏不可读，停止自瞄：{exc}')
                        return None
                    now = time.monotonic()
                    no_target_since = None
                    if frame_error_since is None:
                        frame_error_since = now
                        reset_lock()
                        player._log_event('游戏状态暂时不可读，等待重新采样。')
                    elif now - frame_error_since >= _FRAME_READ_RECOVERY_SECONDS:
                        raise RuntimeError(f'游戏状态持续不可读，未确认对局结束：{exc}') from exc
                    time.sleep(POLL_SECONDS)
                    continue
                except (pve.SnapshotChanged, RuntimeError) as exc:
                    no_target_since = None
                    if combo_step is not None:
                        reset_lock()
                    if isinstance(exc, pve.SnapshotChanged) or 'SnapshotChanged' in type(exc).__name__:
                        if reader.map_id() != map_id:
                            clear_target_lock()
                            if origin is not None:
                                raise RuntimeError('站位攻击未完成：地图已变化。') from exc
                            player._log_event('地图已变化，停止自瞄。')
                            return None
                        if ((confirmed_target is not None or fixed is not None)
                                and time.monotonic() - last_fresh_at >= _FIRE_LEASE_MS / 1000):
                            reset_lock()
                        time.sleep(POLL_SECONDS)
                        continue
                    if '鼠标未锁定' in str(exc) or '开镜倍率' in str(exc):
                        reset_lock()
                        time.sleep(POLL_SECONDS)
                        continue
                    raise
                frame_error_since = None
                if player.stop_event.is_set():
                    raise PlaybackStopped()
                if player.paused:
                    reset_lock()
                    continue
                if completion:
                    if frame.map_id != map_id:
                        raise RuntimeError('站位攻击未完成：地图已变化。')
                    if player.stop_event.is_set():
                        raise PlaybackStopped()
                    if player.paused:
                        reset_lock()
                        continue
                    if frame.session is None:
                        raise RuntimeError('未读取到本段攻击的对局身份')
                    if battle_identity is None:
                        battle_identity = frame.session
                    elif frame.session != battle_identity:
                        raise RuntimeError('攻击期间对局已变化，停止后续动作')
                    if frame.dead:
                        raise RuntimeError('角色已死亡，停止本段站位攻击')
                    if frame.settled:
                        if (time.monotonic() - sampled_at >= .1
                                or last_tick is not None and frame.tick <= last_tick):
                            reset_lock()
                            time.sleep(POLL_SECONDS)
                            continue
                        if time.monotonic() - started_at >= config['timeout_seconds']:
                            raise TimeoutError('红门击破或 Boss 结算尚未确认，任务超时')
                        if completion == 'boss' and seen_boss:
                            inputs.set_fire(False)
                            inputs.set_combo_key(None)
                            player._log_event('已确认本局 Boss 出现后的结算，Boss 战结束。')
                            return None
                        raise RuntimeError('尚未确认 Boss 或红门任务完成，对局已提前结算')
                if frame.map_id != map_id:
                    clear_target_lock()
                    if origin is not None:
                        raise RuntimeError('站位攻击未完成：地图已变化。')
                    player._log_event('地图已变化，停止自瞄。')
                    return None
                if frame.session is not None:
                    saved = vars(player).get('_ssjj_target_lock')
                    if saved is None or saved[0] != frame.session:
                        if saved is not None:
                            saved[1].clear()
                            reset_lock()
                            last_tick = None
                        target_lock = TargetLock()
                        player._ssjj_target_lock = (frame.session, target_lock)
                    else:
                        target_lock = saved[1]
                elif target_lock is None:
                    target_lock = TargetLock()
                if frame.settled:
                    clear_target_lock()
                    if origin is not None:
                        raise RuntimeError('站位攻击未完成：对局已提前结算。')
                    player._log_event('对局已结算，自瞄结束。')
                    return None
                if origin is not None and frame.dead:
                    raise RuntimeError('角色已死亡，停止本段站位攻击')
                if frame.dead or not frame.cursor_locked:
                    no_target_since = None
                    reset_lock()
                    time.sleep(POLL_SECONDS)
                    continue
                if origin is not None and (not frame.on_ground
                                           or not _at_required_origin(frame.actor_position, origin)):
                    raise RuntimeError('已偏离本段攻击站位，停止攻击')
                now = time.monotonic()
                if completion and now - started_at >= config['timeout_seconds']:
                    raise TimeoutError('红门击破或 Boss 结算尚未确认，任务超时')
                if completion and now - sampled_at >= .1:
                    reset_lock()
                    time.sleep(POLL_SECONDS)
                    continue
                if last_tick is not None and frame.tick < last_tick:
                    no_target_since = None
                    reset_lock()
                    time.sleep(POLL_SECONDS)
                    continue
                stale = now - last_fresh_at >= _FIRE_LEASE_MS / 1000
                if stale:
                    no_target_since = None
                    if combo_step is not None:
                        reset_lock()
                if frame.tick == last_tick:
                    if fixed is None and not any(not getattr(enemy, 'dead', False)
                                                  for enemy in frame.enemies):
                        reset_lock()
                    elif (confirmed_target is not None or fixed is not None) and stale:
                        reset_lock()
                    time.sleep(POLL_SECONDS)
                    continue
                last_tick, last_fresh_at = frame.tick, now
                if completion == 'red_door':
                    from .ssjj_challenge_progress import ChallengeProgress

                    if door_progress is None:
                        door_progress = ChallengeProgress(reader, map_id, battle_identity)
                        door_barrier = door_progress.begin_door(accept_current_active=True)
                        door_state = door_progress.sample(battle_identity)
                        # The initial arm/sample occurs after the first frame.
                        # Read fresh room and actor evidence before using it.
                        verified_at = time.monotonic()
                        verified = read_aim_frame(reader, pve, include_enemies=False)
                        if verified.map_id != map_id or verified.session != battle_identity:
                            raise RuntimeError('红门消息读取期间对局已变化，停止后续动作')
                        if verified.dead or verified.settled:
                            raise RuntimeError('红门消息读取期间角色死亡或对局已结算')
                        if (not verified.on_ground
                                or not _at_required_origin(verified.actor_position, origin)):
                            raise RuntimeError('红门消息读取期间已偏离攻击站位')
                        if (not verified.cursor_locked or verified.tick <= frame.tick
                                or time.monotonic() - verified_at >= .1):
                            reset_lock()
                            time.sleep(POLL_SECONDS)
                            continue
                        frame = verified
                        last_tick, last_fresh_at = frame.tick, time.monotonic()
                    if player.stop_event.is_set():
                        raise PlaybackStopped()
                    if time.monotonic() - started_at >= config['timeout_seconds']:
                        raise TimeoutError('红门击破尚未确认，任务超时')
                    if player.paused:
                        reset_lock()
                        continue
                    if time.monotonic() - sampled_at >= .1:
                        reset_lock()
                        time.sleep(POLL_SECONDS)
                        continue
                    if door_state.door_state == 'broken' and door_state.sequence > door_barrier:
                        inputs.set_fire(False)
                        player._log_event('已确认本步骤红门击破，继续下一步。')
                        return None
                    if door_state.door_state != 'active':
                        reset_lock()
                        time.sleep(POLL_SECONDS)
                        continue
                if fixed is None:
                    candidates = tuple(enemy for enemy in frame.enemies
                                       if not getattr(enemy, 'dead', False)
                                       and (point := aim_target_point(enemy, config['target_point'])) is not None
                                       and math.dist(frame.camera, point) > 1)
                    target = target_lock.select(frame.enemies, frame.actor_position or frame.camera,
                                                candidates=candidates)
                if duration and now - started_at >= duration:
                    player._log_event(f'自瞄已达到设定时长 {duration_text}，结束。')
                    return None
                if fixed is not None:
                    pending_turn = _fixed_aim_tick(frame, fixed, inputs, cycle, pending_turn, now)
                    time.sleep(POLL_SECONDS)
                    continue
                if completion == 'boss':
                    bosses = tuple(enemy for enemy in frame.enemies
                                   if enemy.boss and not getattr(enemy, 'dead', False)
                                   and (point := aim_target_point(enemy, config['target_point'])) is not None
                                   and math.dist(frame.camera, point) > 1)
                    if bosses:
                        target = select_target(bosses, frame.actor_position or frame.camera)
                    elif target is not None and target.boss:
                        target = None
                    seen_boss |= any(enemy.boss and not getattr(enemy, 'dead', False) for enemy in frame.enemies)
                if target is None:
                    reset_lock(keep_turn=True)
                    if config['hold_until_settle'] or completion:
                        if not waiting_logged:
                            waiting_logged = True
                            player._log_event('暂时没有可瞄准的目标，持续等待下一波（勾选「持续到结算」）。')
                        if completion is None and now - settle_checked_at >= .5:
                            settle_checked_at = now
                            if battle_settled(reader, pve):
                                clear_target_lock()
                                if origin is not None:
                                    raise RuntimeError('站位攻击未完成：对局已提前结算。')
                                player._log_event('对局已结算，自瞄结束。')
                                return None
                        time.sleep(POLL_SECONDS)
                        continue
                    if no_target_since is None:
                        no_target_since = now
                    elif now - no_target_since >= config['clear_ms'] / 1000:
                        player._log_event('没有可瞄准的怪物或 BOSS，自瞄结束。')
                        return None
                    time.sleep(POLL_SECONDS)
                    continue
                no_target_since = None
                waiting_logged = False
                if target.boss and confirmed_target is not None and confirmed_target != target.identity:
                    reset_lock(keep_turn=True)
                if not locked_logged:
                    locked_logged = True
                    point_name = dict(AIM_TARGETS)[config['target_point']]
                    player._log_event(
                        f'自瞄锁定{"BOSS" if target.boss else "小怪"}（{point_name}），开火方式'
                        f'{"长按攻击" if config["fire_mode"] == "hold" else dict(FIRE_MODES).get(config["fire_mode"], config["fire_mode"])}。')
                if combo is not None:
                    step = combo.tick(now, eligible=target.boss if completion == 'boss' else not target.boss)
                    if step != combo_step:
                        inputs.set_fire(False)
                        inputs.set_combo_key(None)
                        cycle.reset()
                        combo_fire.reset()
                        pending_turn = confirmed_target = None
                        combo_step = step
                        if step is not None and step[1] != 'left':
                            inputs.set_combo_key(ord(step[1]))
                    if step is not None:
                        if step[1] == 'left':
                            point = aim_target_point(target, config['target_point'])
                            pending_turn = _fixed_aim_tick(frame, point, inputs, combo_fire, pending_turn, now)
                        time.sleep(POLL_SECONDS)
                        continue
                if config['use_weapon_skill'] and now - skill_pressed_at >= 1.0:
                    skill_pressed_at = now
                    inputs.press_key(0x45)
                # Hold keeps firing across target switches once the first turn is confirmed.
                if (cycle.mode != 'hold' and confirmed_target is not None
                        and confirmed_target != target.identity):
                    inputs.set_fire(False)
                    cycle.reset()
                    confirmed_target = None
                if pending_turn is not None:
                    reached = pending_turn.confirmed(frame.angles)
                    if (reached and target.identity == pending_turn.target_id
                            and max(map(abs, aim_error(frame.camera, frame.angles,
                                                      aim_target_point(target, config['target_point'])))) <= AIM_TOLERANCE):
                        # An old turn receipt only permits fire when the fresh ray is aligned.
                        confirmed_target = target.identity
                        pending_turn = None
                        inputs.set_fire(cycle.wants_fire(True))
                        continue
                    if not reached and _awaiting_turn(pending_turn, frame.angles, now):
                        if confirmed_target is not None:
                            inputs.set_fire(cycle.wants_fire(True))
                        continue
                    pending_turn = None

                aim_point = aim_target_point(target, config['target_point'])
                error = aim_error(frame.camera, frame.angles, aim_point)
                aligned = max(map(abs, error)) <= AIM_TOLERANCE
                if aligned:
                    confirmed_target = target.identity
                if confirmed_target is not None:
                    inputs.set_fire(cycle.wants_fire(True))
                if not aligned:
                    steps = tuple(round(delta / gain) for delta, gain in zip(error, frame.gains))
                    if inputs.turn(*steps) is not False:
                        expected = tuple(angle + delta for angle, delta in zip(frame.angles, error))
                        pending_turn = AimTurnFeedback(expected, time.monotonic() + AIM_RESPONSE_SECONDS,
                                                       initial=frame.angles, target_id=target.identity)
        except PlaybackStopped:
            clear_target_lock()
            raise
        finally:
            if player.stop_event.is_set():
                clear_target_lock()
            inputs.close()
