"""Execute the ordered routes and interactions of the supplied challenge courses."""
import json
import math
from contextlib import closing
from pathlib import Path
from time import monotonic

from .ssjj_challenge_actions import challenge_battle_scope, challenge_process
from .ssjj_navigation import PULSE_MAX, Route, RouteContext, follow_route, nearest_waypoint_indices
from .ssjj_navigation_planner import navigation_query
from .ssjj_rift_navigation import NoCompleteRoute, OffMeshStart
from tools.ssjj_challenge_battle import (
    ChallengeBattleSettled, ChallengeStopped, _AimInputs, _RouteConnectionRejected,
    _private_input, _route_input, _session_checkpoint, _session_target_lock, follow_combat_route,
)


def load_course(name):
    if name not in ('titan', 'jueming', 'lost_city'):
        raise ValueError('未知整关挑战脚本')
    courses = json.loads(Path(__file__).with_name('ssjj_challenge_courses.json').read_text('utf-8'))
    if name not in courses:
        raise ValueError('未知整关挑战脚本')
    return courses[name]


def _standing_point(point):
    position = tuple(point['position'])
    return (*position[:2], point.get('standing_z', position[2]))


def _course_checkpoint(session, release=None):
    started = monotonic()
    paused = _session_checkpoint(session, release=release)
    pause_seconds = monotonic() - started if paused else 0
    if paused and session.deadline is not None:
        session.deadline += pause_seconds
    session.active()
    return pause_seconds


class CourseInput(RouteContext):
    """Add authored input pulses while retaining the existing leased route input."""

    def __init__(self, base, session, query, mode):
        self.base, self.session, self.query, self.mode = base, session, query, mode
        self.jumping = self.interacting = False
        self._jump_phase = self._skill_phase = 0
        self._jump_at = self._skill_at = 0
        self._skill_down = False
        self._space_down = False
        self._rise_tick = None
        self._checked_at = 0
        self.airborne_leg = False
        self.target = None

    def brake(self):
        return self.base.brake()

    def wait(self, ms=0):
        return self.base.wait(ms=ms)

    def log(self, message, *, detail=False):
        return self.base.log(message, detail=detail)

    def __getattr__(self, name):
        return getattr(self.base, name)

    def checkpoint(self):
        _course_checkpoint(self.session, self.release)
        self.base.checkpoint()
        self.session.input_guard()

    def require_foreground(self, *, activate=False):
        self.session.input_guard()

    def _key(self, down, vk=69):
        state = '_skill_down' if vk == 69 else '_space_down'
        if down == getattr(self, state):
            return
        setattr(self, state, down)
        channel = _private_input(self.session)
        if channel is not None:
            channel.key(vk, down)
        else:
            from macroflow.input.wininput import send_key
            if down:
                self.session.input_guard()
            send_key(vk, down)

    def move(self, **options):
        self.checkpoint()
        now = monotonic()
        if self.interacting:
            if now >= self._skill_at:
                states = ((True, .05), (False, .05), (True, .05), (False, .10))
                down, duration = states[self._skill_phase]
                self._key(down)
                self._skill_at = monotonic() + duration
                self._skill_phase = (self._skill_phase + 1) % len(states)
        else:
            self._key(False)
            self._skill_phase = self._skill_at = 0
        sample, vertical_clear = None, False
        if options.get('forward'):
            sample = self.session.player()
            yaw = math.radians(sample.yaw)
            horizontal = math.dist(sample.position[:2], self.target[:2]) if self.target else 0
            height = (sample.position[2] + (self.target[2] - sample.position[2]) * min(1, 35 / horizontal)
                      if horizontal else sample.position[2])
            ahead = (sample.position[0] + 35 * math.cos(yaw),
                     sample.position[1] + 35 * math.sin(yaw), height)
            if self._rise_tick is not None and sample.client_time <= self._rise_tick:
                options['forward'] = False
            elif self.mode == 'authored' and (now >= self._checked_at or self._rise_tick is not None or self.jumping):
                clear = self.query({'courseSweep': (sample.position, ahead), 'courseMode': 'walk'}).get('clear') is True
                if not clear and (self.airborne_leg or self.jumping or not sample.on_ground):
                    flight = (*ahead[:2], sample.position[2])
                    clear = self.query({'courseSweep': (sample.position, flight), 'courseMode': 'air'}).get('clear') is True
                if not clear:
                    if self.jumping:
                        upward = (*sample.position[:2], sample.position[2] + 45)
                        vertical_clear = self.query({'courseSweep': (sample.position, upward),
                                                     'courseMode': 'air'}).get('clear') is True
                    if not vertical_clear:
                        self.release()
                        raise RuntimeError(f'整关路线前方碰撞检查失败，当前位置 {sample.position}')
                    if self._rise_tick is None:
                        self._rise_tick = sample.client_time
                    options['forward'] = False
                else:
                    self._rise_tick = None
                self._checked_at = monotonic() + .1
        if self.jumping:
            options.pop('jump', None)
            options['slow_walk'] = False
            if (monotonic() >= self._jump_at and (options.get('forward') or self._rise_tick is not None
                                                 or self._jump_phase or self._space_down)):
                down = self._jump_phase % 2 == 0
                if down and not vertical_clear:
                    sample = sample or self.session.player()
                    upward = (*sample.position[:2], sample.position[2] + 45)
                    if self.query({'courseSweep': (sample.position, upward), 'courseMode': 'air'}).get('clear') is not True:
                        self.release()
                        raise RuntimeError(f'整关跳跃上方碰撞检查失败，当前位置 {sample.position}')
                self._key(down, 32)
                self._jump_at = monotonic() + (.022, .05, .05, .60)[self._jump_phase]
                self._jump_phase = (self._jump_phase + 1) % 4
        else:
            self._key(False, 32)
            self._jump_phase = self._jump_at = 0
            self._rise_tick = None
        if not options.get('forward'):
            options['slow_walk'] = False
            options['lease_seconds'] = min(options.get('lease_seconds', PULSE_MAX), PULSE_MAX)
        return self.base.move(**options)

    def release(self):
        try:
            self._key(False)
        finally:
            try:
                self._key(False, 32)
            finally:
                self._jump_phase = self._jump_at = 0
                self._rise_tick = None
                self.base.release()


class CourseRunner:
    def __init__(self, player, battle, plan):
        self.player, self.battle, self.plan = player, battle, plan
        self.session = battle._active_session()
        self.session.combat_room = self.session.map_room
        self.room = self.session.map_room
        self.pause_seconds = 0

    def _check(self):
        paused = _course_checkpoint(self.session)
        self.pause_seconds += paused
        if self.session.map_room != self.room:
            raise RuntimeError('整关挑战对局已变化')
        if observer := getattr(self, 'progress_observer', None):
            observer()
        return paused

    def _wait(self, milliseconds):
        until = monotonic() + milliseconds / 1000
        while monotonic() < until:
            self._check()
            self.player._wait(min(50, max(1, round((until - monotonic()) * 1000))))

    def nearest_entry(self, points):
        """Select a reachable stop from the current grounded pose before moving."""
        self._check()
        actor = self.battle._wait_for_route_ready(self.session)
        if not actor.on_ground:
            raise RuntimeError('请在角色落地后选择最近路线节点')
        with navigation_query(self.plan['map_id'], self._check) as query:
            for index in nearest_waypoint_indices(points, actor.position):
                self._check()
                try:
                    self.battle._plan_bound_leg(actor.position, points[index], self._check,
                                               algorithm='astar', query=query)
                except (NoCompleteRoute, OffMeshStart, _RouteConnectionRejected):
                    continue
                return index
        raise RuntimeError('当前位置没有可接入的路线节点')

    def _fire(self, target, milliseconds, origin):
        from .ssjj_aim import FireCycle, _fixed_aim_tick
        from types import SimpleNamespace
        session = self.session
        self._check()
        until = monotonic() + 5 + milliseconds / 1000
        cycle, pending = FireCycle('hold'), None
        last_tick, fresh_at = None, monotonic()
        with closing(_AimInputs(session)) as held:
            class Inputs:
                firing_since = None

                def set_fire(self, want):
                    if want:
                        if not held.held:
                            self.firing_since = None
                        held.hold_fire(fresh_until=monotonic() + .1)
                        if held.held and self.firing_since is None:
                            self.firing_since = monotonic()
                    else:
                        held.release_fire()
                        self.firing_since = None

                def turn(self, dx, dy):
                    session.input_guard()
                    channel = _private_input(session)
                    if channel is not None:
                        channel.turn(dx, dy)
                    else:
                        from macroflow.input.wininput import send_move_relative
                        send_move_relative(dx, dy)

            inputs = Inputs()
            while monotonic() < until:
                self._check()
                state = session.player()
                if not state.on_ground or math.dist(state.position[:2], origin[:2]) > 60 or abs(state.position[2] - origin[2]) > 24:
                    raise RuntimeError('整关定点攻击期间离开站位')
                sampled_at = monotonic()
                tick, camera, angles, gains, enemies, actor = session.aim_frame('head', include_actor_state=True)
                if tick == last_tick:
                    if monotonic() - fresh_at >= .5:
                        raise RuntimeError('本关定点攻击的角色帧未更新')
                    self._wait(10)
                    continue
                if (monotonic() - sampled_at <= .1
                        and (last_tick is None or tick > last_tick)):
                    _session_target_lock(session).select(enemies, actor.position, candidates=())
                last_tick, fresh_at = tick, monotonic()
                frame = SimpleNamespace(camera=camera, angles=angles, gains=gains)
                pending = _fixed_aim_tick(frame, target, inputs, cycle, pending, monotonic())
                if inputs.firing_since is not None and monotonic() - inputs.firing_since >= milliseconds / 1000:
                    break
                self._wait(10)
            else:
                raise RuntimeError('本关定点攻击未在时限内完成瞄准及持续开火')
        self._check()

    def _fight_wait(self, milliseconds):
        until = monotonic() + milliseconds / 1000
        while monotonic() < until:
            until += self._check()
            duration = min(30, until - monotonic())
            if duration <= 0:
                break
            started = monotonic()
            try:
                self.battle.aim(seconds=duration, target_point='head', use_weapon_skill=True)
            except ChallengeStopped as exc:
                if (str(exc) != '已到时限或指定停止' or monotonic() < started + duration
                        or self.player.stop_event.is_set()):
                    raise
            finally:
                self.session.combat_room = self.room
                self.session.deadline = math.inf

    def _gate(self, point, following, *, attack=True):
        self._check()
        origin = self.session.player()
        if not origin.on_ground or math.dist(origin.position[:2], point[:2]) > 60:
            raise RuntimeError('未到达本关开门站位')
        if attack:
            self._fire((*following[:2], following[2] + 35), 2000, origin.position)
        with _route_input(self.session) as inputs:
            for _ in range(2):
                channel = _private_input(self.session)
                try:
                    self._check()
                    if channel is not None:
                        channel.key(69, True)
                    else:
                        from macroflow.input.wininput import send_key
                        self.session.input_guard()
                        send_key(69, True)
                    inputs.wait(ms=50)
                finally:
                    if channel is not None:
                        channel.key(69, False)
                    else:
                        send_key(69, False)
                inputs.wait(ms=50)

    def _planned_drop(self, record):
        from .ssjj_rift_navigation import _drop_transition, _traverse_drop

        map_id = self.plan['map_id']
        start = self.battle._wait_for_route_ready(self.session)
        movement_map, physics = self.session.reader.read_rift_movement()
        if movement_map != map_id:
            raise RuntimeError('跨层移动参数所属地图已变化')
        gravity = physics['gravity'] * physics.get('gravityFactor', 1)
        velocity = physics['jumpVelocity']
        if (gravity <= 0 or velocity <= 0 or physics['weightless']
                or not physics['groundSpeed'] or not physics['airAcceleration']):
            raise RuntimeError('当前跨层移动参数尚未就绪')
        max_drop = max_jump_drop = 20000
        if physics['fallDamage']:
            max_drop = 1400 ** 2 / (2 * gravity)
            max_jump_drop = max(0, (1400 ** 2 - velocity ** 2) / (2 * gravity))
        target = _standing_point(record)
        self.session.deadline = monotonic() + 90
        with navigation_query(map_id, self._check) as query:
            data = query({'start': start.position, 'exits': [target], 'groundedStart': True,
                          'drop': {'physics': {'gravity': gravity, 'jumpVelocity': velocity,
                                               'maxDrop': max_drop, 'maxJumpDrop': max_jump_drop,
                                               'groundSpeed': physics['groundSpeed'],
                                               'airAcceleration': physics['airAcceleration']}}})
            transition = _drop_transition(data['transition'])
            if tuple(data['target']) != target:
                raise RuntimeError('跨层规划偏离本关指定终点')
            heading = math.degrees(math.atan2(transition.crossing[1] - transition.launch[1],
                                              transition.crossing[0] - transition.launch[0]))
            with _route_input(self.session) as base:
                inputs = CourseInput(base, self.session, query, 'walk')
                def check(sample, index):
                    self._check()
                    return sample, index
                try:
                    points = data['points']
                    if len(points) < 2:
                        points = [start.position, transition.launch]
                    follow_route(inputs, Route(map_id, points, allow_long_segments=True),
                                 reader=self.session.reader, strict_path=True, full_turns=True,
                                 continuous_walk=True, on_progress=check, final_yaw=heading,
                                 terminal_tolerance=12, align_initial_pitch=True)
                    _traverse_drop(inputs, self.session.reader, map_id, transition, check)
                finally:
                    inputs.release()
        # The physics controller confirms the actual lower floor. Plan from that
        # real landing rather than assuming its predicted landing was reached.
        grounded_record = {key: value for key, value in record.items() if key != 'transition'}
        return self._run_segment({'mode': 'walk', 'points': [grounded_record]})

    def run_phase(self, phase):
        records = phase['points']
        if len(records) == 1 and records[0].get('transition') == 'planned_drop':
            end = self._planned_drop(records[0])
        else:
            end = self._run_segment(phase)
        if phase.get('wait_ms'):
            self._fight_wait(phase['wait_ms'])
        if fire := phase.get('fire'):
            self._fire(tuple(fire['position']), fire['duration_ms'], tuple(fire.get('required_origin', end.position)))

    def _run_segment(self, phase):
        self._check()
        records = phase['points']
        points = [_standing_point(record) for record in records]
        start = self.battle._wait_for_route_ready(self.session)
        mode = phase.get('mode', 'walk')
        self.session.deadline = monotonic() + phase.get('timeout_ms', max(45000, len(points) * 15000)) / 1000
        with navigation_query(self.plan['map_id'], self._check) as query:
            path, targets = [start.position], []
            flight_checkpoints, pads = set(), {}
            for record, target in zip(records, points):
                if mode == 'authored':
                    if entry := record.get('transition_entry'):
                        path.append(tuple(entry))
                        flight_checkpoints.add(len(path) - 1)
                        pads[len(targets)] = tuple(entry)
                    leg = [path[-1], target]
                else:
                    leg = self.battle._plan_bound_leg(path[-1], target, self._check,
                                                      algorithm='astar', query=query)
                path.extend(point for point in leg[1:] if point != path[-1])
                targets.append(len(path) - 1)
                if record.get('grounded') is False:
                    flight_checkpoints.add(targets[-1])
            completed = 0
            jump_checkpoints = {targets[i - 1] for i in phase.get('jump_indices', ())}
            flight_checkpoints.update(jump_checkpoints)
            visited_pads = set()
            airborne_pads = set()
            confirmed_landings = set()
            landing_indices = {i for i, record in enumerate(records)
                               if record.get('transition') and record.get('grounded') is not False}
            with _route_input(self.session) as base:
                inputs = CourseInput(base, self.session, query, mode)

                def progress(sample, index):
                    nonlocal completed
                    self._check()
                    if any(targets[i] == index and not sample.on_ground
                           and math.dist(sample.position[:2], points[i][:2]) <= 50
                           and abs(sample.position[2] - points[i][2]) <= 24 for i in landing_indices):
                        inputs.release()
                        landing_until = monotonic() + 2
                        while not sample.on_ground and monotonic() < landing_until:
                            self._wait(10)
                            sample = self.session.player()
                        if not sample.on_ground:
                            raise RuntimeError('本关跨层落地等待超时')
                    for pad_index, pad in pads.items():
                        if math.dist(sample.position[:2], pad[:2]) <= 165 and abs(sample.position[2] - pad[2]) <= 120:
                            visited_pads.add(pad_index)
                        if pad_index in visited_pads and not sample.on_ground and completed <= pad_index:
                            airborne_pads.add(pad_index)
                    for i in landing_indices:
                        target = points[i]
                        if (sample.on_ground and math.dist(sample.position[:2], target[:2]) <= 50
                                and abs(sample.position[2] - target[2]) <= 24):
                            confirmed_landings.add(i)
                    if (index in flight_checkpoints and index < len(path) - 1
                            and math.dist(sample.position[:2], path[index][:2]) <= (25 if index in jump_checkpoints else 80)
                            and abs(sample.position[2] - path[index][2]) <= (35 if index in jump_checkpoints else 150)):
                        index += 1
                    while completed < len(targets) and targets[completed] < index:
                        record = records[completed]
                        if completed in landing_indices and completed not in confirmed_landings:
                            raise RuntimeError('未确认通过本关跨层落地点')
                        if record.get('flag') == 6 and completed + 1 < len(points):
                            inputs.release()
                            if phase.get('attack_gates', True):
                                self._gate(points[completed], points[completed + 1])
                            else:
                                self._gate(points[completed], points[completed + 1], attack=False)
                            sample = self.session.player()
                        completed += 1
                    active = min(completed + 1, len(points))
                    inputs.mode = mode
                    active_record = records[active - 1]
                    inputs.target = points[active - 1]
                    inputs.airborne_leg = (active_record.get('grounded') is False or
                                           active_record.get('transition') in (
                                               'drop', 'supported_descent', 'launch_pad', 'moving_platform', 'short_gap'))
                    inputs.jumping = active in phase.get('jump_indices', ())
                    inputs.interacting = active in phase.get('interact_indices', ())
                    return sample, index

                try:
                    gates = frozenset(targets[i] for i, record in enumerate(records) if record.get('flag') == 6)
                    actions = set(phase.get('interact_indices', ())) | set(phase.get('jump_indices', ()))
                    stops = gates | {targets[i] for i in landing_indices}
                    protected = stops | {targets[i - 1] for i in actions} | flight_checkpoints
                    if len(path) == 1:
                        end = start
                    else:
                        end = follow_combat_route(inputs, Route(self.plan['map_id'], path, allow_long_segments=True),
                                           session=self.session, on_progress=progress, follow=follow_route,
                                           can_fight=lambda sample, _index: sample.on_ground and not (
                                               inputs.jumping or inputs.interacting or inputs.airborne_leg),
                                           strict_path=True, continuous_walk=True,
                                           pace_steep_descents=False, follow_corners_in_motion=True,
                                           advance_past_corners=True, terminal_tolerance=20,
                                           align_initial_pitch=True, required_indices=protected, stop_indices=stops)
                finally:
                    inputs.release()
        self._check()
        target = points[-1]
        if not end.on_ground or math.dist(end.position[:2], target[:2]) > 50 or abs(end.position[2] - target[2]) > 24:
            raise RuntimeError(f'未确认通过本关路线，目标 {target}，当前位置 {end.position}')
        if any(i not in airborne_pads for i in pads):
            raise RuntimeError('未确认弹跳台起跳及落地过程')
        if pads and len(visited_pads) != len(pads):
            raise RuntimeError('未确认经过本关指定弹跳台')
        self.session.deadline = math.inf
        return end


def run_challenge_course(player, name, *, numbered_plan=None, run_script=None, start_from_nearest=False):
    if type(start_from_nearest) is not bool:
        raise ValueError('最近路线节点开关须为布尔值')
    plan = load_course(name)
    match = player._created_challenge_battle
    if match is None:
        raise RuntimeError('请先通过建房动作进入本关')
    if match.map_id != plan['map_id']:
        raise RuntimeError('整关挑战地图与刚创建的房间不一致')
    if plan.get('race_type') is not None and getattr(match, 'race_type', None) != plan['race_type']:
        raise RuntimeError('整关挑战模式与刚创建的房间不一致')
    process = challenge_process(player)
    player._stop_mojin_aim()
    settled = False
    with challenge_battle_scope(player, expected_process=process, map_id=plan['map_id']) as battle:
        runner = CourseRunner(player, battle, plan)
        try:
            if numbered_plan is None:
                phases = plan['phases']
                first = 0
                if start_from_nearest:
                    first = runner.nearest_entry([_standing_point(phase['points'][-1]) for phase in phases])
                for index in range(first, len(phases)):
                    phase = phases[index]
                    number = index + 1
                    player._log_event(f'{plan["title"]} · 路线 {number}/{len(plan["phases"])}')
                    if start_from_nearest and index == first:
                        phase = {key: value for key, value in phase.items() if key in ('wait_ms', 'fire')}
                        endpoint = _standing_point(phases[index]['points'][-1])
                        phase.update(mode='walk', points=[{'position': list(endpoint)}])
                    runner.run_phase(phase)
                battle.aim(seconds=0, target_point='head', use_weapon_skill=True)
            else:
                from .ssjj_challenge_stations import StationRunner
                options = {'start_from_nearest': True} if start_from_nearest else {}
                StationRunner(runner, run_script=run_script).run(numbered_plan['stations'], **options)
            raise RuntimeError('整关挑战尚未确认结算')
        except ChallengeBattleSettled:
            settled = True
            raise
        finally:
            runner.session.combat_room = None
            runner.session.deadline = None
    if not settled:
        raise RuntimeError('整关挑战未收到结算证据')
    return {'settled': True, 'map_id': plan['map_id']}
