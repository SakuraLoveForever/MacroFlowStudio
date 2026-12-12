"""Playback actions for the verified Mojin PvE battle client."""
from contextlib import ExitStack, nullcontext
from functools import partial
from importlib import import_module
import math
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
from macroflow.execution.memory_plugin import import_plugin
from macroflow.execution.ssjj_battle_map import battle_map, battle_route_identity
from macroflow.execution.ssjj_handpicked_network import build_handpicked_network, plan_handpicked_route
from macroflow.execution.ssjj_navigation import (
    NAVIGATION_CORRIDOR_TOLERANCE, NAVIGATION_ENGAGE_DISTANCE, RouteActorDead,
    navigation_arrived, rounded_point,
)
from macroflow.execution.ssjj_navigation_maps import ZOMBIE_MAP_ID
from macroflow.execution.ssjj_navigation_planner import navigation_query, navigation_source_graph
from macroflow.execution.ssjj_navigation_slots import ROUTE_SLOT_1
from macroflow.execution.ssjj_node_route import NodeRoute
from macroflow.input.wininput import input_dispatcher
from macroflow.services.actions import validate_action
from tools import ssjj_mojin_attack as attack
from tools.ssjj_mojin_growth import _next_upgrade


ROOT = Path(__file__).resolve().parents[1]
ACTION_ARRIVAL_RADIUS = 28


def _navigation_points(action, *, start=None, checkpoint=lambda: None):
    errors = validate_action(action)
    if errors:
        raise ValueError('；'.join(errors))
    if not action.get('target'):
        use_source = (action.get('route_slot', ROUTE_SLOT_1) == ROUTE_SLOT_1
                      and not action.get('network_nodes'))
        route = NodeRoute.from_action(action, use_source=use_source)
        # The actual source entry is selected only after binding the battle pose.
        if route.authored and start is not None and start not in route.nodes.values():
            with navigation_query(action['map_id'], checkpoint) as query:
                points = route.ordered_points(start, map_id=action['map_id'], query=query)
        else:
            points = ((next(iter(route.nodes.values())),) if route.authored and start is None
                      else route.ordered_points(start))
        return points[-1], points[:-1]
    return (rounded_point(action['target']),
            tuple(rounded_point(point) for point in action.get('waypoints', ())))


def _open_battle(resources, player, *, aim=False, allow_dead=False, allow_unlocked=False, target_point='feet'):
    attack._check_player_stop(player)
    if input_dispatcher() is not None:
        raise RuntimeError('摸金战场需要关闭强制专注模式')
    if player._held_keys or player._held_buttons:
        raise RuntimeError('请先释放脚本已按下的键鼠输入')
    plugin = import_plugin()
    pve = import_module('.ssjj_pve', plugin.__name__)
    if aim and not callable(getattr(pve, 'read_enemy_feet', None)):
        raise RuntimeError('本机 SSJJ 内存插件不支持读取怪物脚部，请更新插件')
    if target_point != 'feet' and not callable(getattr(pve, 'read_enemies', None)):
        raise RuntimeError('本机 SSJJ 内存插件不支持读取怪物身体，请更新插件')
    reader = resources.enter_context(plugin.SSJJReader())
    attack._bind_workspace(resources, player, reader)
    if not attack._input_ready(reader):
        raise RuntimeError('请切回摸金战斗窗口')
    attack.verify_input_files(reader.pid)
    initial = attack.read_frame(reader, pve, include_enemies=False)
    if initial.session[0] != attack.MAP_ID or not initial.playing:
        raise RuntimeError('需要在进行中的摸金战斗内执行动作')
    if not initial.alive and not allow_dead:
        raise RouteActorDead('角色已死亡，停止执行摸金动作')
    if initial.alive and not initial.cursor_locked and not allow_unlocked:
        raise RuntimeError('请先关闭战斗菜单，确认准星已锁定')
    return reader, pve, initial, plugin


def _aim_loop(player, reader, pve, session, dodge, snapshot_changed, stopped):
    previous_tick = input_barrier_tick = None
    pending = None
    target_id = None
    target_lock = attack._battle_target_lock(reader, session, player)
    anchor = None
    suspended_since = None
    next_growth_check = monotonic() + attack.GROWTH_CHECK_SECONDS

    def running():
        return (not stopped.is_set() and player.running
                and not player.stop_event.is_set() and not desktop_key_down(VK_F12)
                and not player._held_keys and not player._held_buttons
                and input_dispatcher() is None and attack._input_ready(reader))

    def allowed():
        return not player.paused and running()

    def suspend_turn(tick, *, since=None):
        nonlocal pending, input_barrier_tick, suspended_since
        route = attack._input_route(reader)
        if pending is not None and route is not None:
            route.release()
        pending = attack._resume_turn(pending, route)
        if suspended_since is None:
            suspended_since = monotonic() if since is None else since
        if tick is not None:
            input_barrier_tick = tick if input_barrier_tick is None else max(input_barrier_tick, tick)

    def read():
        return attack.read_frame(reader, pve)

    def in_upgrade_area(frame):
        return (anchor is not None and frame.grounded and not frame.movement_reversed
                and attack._on_platform(frame.position, anchor, radius=ACTION_ARRIVAL_RADIUS)
                and not attack.in_danger(frame.position, frame.hazards))

    def upgrade_allowed(owned_panel):
        if not allowed() or (attack._input_route(reader) is None and desktop_key_down(1)):
            return False
        started = monotonic()
        try:
            current = attack.read_frame(reader, pve, include_enemies=False)
        except (attack._BattleEnded, snapshot_changed):
            return False
        return (current.session == session and current.playing and current.alive
                and (owned_panel or current.cursor_locked) and in_upgrade_area(current)
                and monotonic() - started <= attack.SAMPLE_LIMIT and allowed()
                and (attack._input_route(reader) is not None or not desktop_key_down(1)))

    def sample_growth():
        try:
            return attack.read_growth(reader, pve)
        except (OSError, RuntimeError, KeyError):
            return None

    def wait_for_upgrade(duration):
        deadline = monotonic() + duration
        while allowed():
            remaining = deadline - monotonic()
            if remaining <= 0:
                return
            stopped.wait(min(.01, remaining))
        raise attack._StopInput

    left = attack._LeftButtonLease(allowed, lambda: desktop_key_down(1), attack._input_route(reader))
    try:
        while running():
            if player.paused:
                left.release()
                suspend_turn(previous_tick)
                stopped.wait(attack.AIM_POLL_SECONDS)
                continue
            started = monotonic()
            try:
                frame = read()
            except attack._BattleEnded:
                target_lock.clear()
                return
            except attack._StopInput:
                return
            except snapshot_changed:
                left.release()
                stopped.wait(attack.AIM_POLL_SECONDS)
                continue
            if frame.session != session or not frame.playing:
                target_lock.clear()
                return
            if not frame.alive:
                return
            if not allowed():
                left.release()
                previous_tick = frame.tick
                suspend_turn(frame.tick, since=started)
                continue
            now = monotonic()
            if not frame.cursor_locked:
                left.release()
                suspend_turn(frame.tick, since=started)
                stopped.wait(attack.AIM_POLL_SECONDS)
                continue
            if suspended_since is not None:
                pending = attack._resume_turn(pending, None, now - suspended_since)
                suspended_since = None
            if (now - started > attack.SAMPLE_LIMIT or (previous_tick is not None and frame.tick < previous_tick)):
                left.release()
                stopped.wait(attack.AIM_POLL_SECONDS)
                continue
            if anchor is None and frame.grounded:
                anchor = frame.position
            fresh = ((previous_tick is None or frame.tick > previous_tick)
                     and (input_barrier_tick is None or frame.tick > input_barrier_tick))
            previous_tick = frame.tick
            if not fresh:
                visible = {enemy.identity for enemy in frame.enemies
                           if not getattr(enemy, 'dead', False) and enemy.feet is not None}
                was_pending = pending is not None
                if target_id not in visible:
                    left.release()
                    target_id = None
                if (was_pending or target_id is not None or not visible
                        or (input_barrier_tick is not None and frame.tick <= input_barrier_tick)):
                    stopped.wait(attack.AIM_POLL_SECONDS)
                    continue
            targets = tuple(enemy for enemy in frame.enemies
                            if not getattr(enemy, 'dead', False) and enemy.feet is not None
                            and math.dist(frame.camera, enemy.feet) > 1)
            target = target_lock.select(frame.enemies, frame.position, candidates=targets)
            if attack.in_danger(frame.position, frame.hazards):
                left.release()
                try:
                    attack._try_evade(read, frame, dodge, started, allowed, snapshot_changed, attack._input_route(reader), target_lock=target_lock)
                except attack._BattleEnded:
                    return
                except attack._StopInput:
                    continue
                stopped.wait(attack.POLL_SECONDS)
                continue
            locked = (target if pending is not None and target is not None
                      and target.identity == target_id else None)
            if target is None:
                left.release()
            if pending is not None:
                if attack._await_turn(
                        pending, frame.angles, now, attack._input_route(reader),
                        allow_partial=locked is not None and attack._turn_tracks_point(
                            pending, frame.camera, frame.angles, locked.feet)):
                    if left.held:
                        left.hold(renew_only=True)
                    stopped.wait(attack.AIM_POLL_SECONDS)
                    continue
                if (locked is not None and pending.confirmed(frame.angles)
                        and max(map(abs, attack.aim_error(frame.camera, frame.angles, locked.feet))) <= attack.AIM_TOLERANCE):
                    left.hold()
                    pending = None
                    stopped.wait(attack.AIM_POLL_SECONDS)
                    continue
                if target is not None or pending.confirmed(frame.angles):
                    pending = None
            if now >= next_growth_check and in_upgrade_area(frame):
                next_growth_check = now + attack.GROWTH_CHECK_SECONDS
                state = sample_growth()
                if state is not None and not state.visible and _next_upgrade(state) is not None:
                    left.release()
                    previous_tick = None
                    try:
                        result = attack.try_upgrade(sample_growth, upgrade_allowed, wait_for_upgrade, **attack._key_options(reader))
                    except attack._StopInput:
                        continue
                    if result is not None:
                        skill, level = result
                        player._log_event(f'成长面板技能 {skill} 已升至 {level} 级。')
                    continue
                if (state is not None and state.visible) or monotonic() - started > attack.SAMPLE_LIMIT:
                    left.release()
                    previous_tick = None
                    continue
            if target is None:
                left.release()
            elif allowed():
                target_id = target.identity
                error = attack.aim_error(frame.camera, frame.angles, target.feet)
                if max(map(abs, error)) <= attack.AIM_TOLERANCE:
                    left.hold()
                else:
                    if left.held:
                        left.hold(renew_only=True)
                    if allowed():
                        pending = attack._turn_to_feet(frame, error, attack._input_route(reader))
                        if pending is not None:
                            input_barrier_tick = frame.tick
                        target_id = target.identity
            stopped.wait(attack.AIM_POLL_SECONDS)
    except attack.PlaybackStopped:
        target_lock.clear()
        raise
    finally:
        if player.stop_event.is_set() or desktop_key_down(VK_F12):
            target_lock.clear()
        left.close()


class _AimWorker:
    def __init__(self, player, resources, reader, pve, session, dodge, snapshot_changed):
        self.stopped = Event()

        def run():
            try:
                with resources:
                    _aim_loop(player, reader, pve, session, dodge, snapshot_changed, self.stopped)
            except Exception as exc:
                if not self.stopped.is_set():
                    player._log_event(f'摸金自瞄已停止：{exc}')

        self.thread = Thread(target=run, name='mojin-script-aim', daemon=True)


def mojin_aim_active(player):
    worker = getattr(player, '_mojin_aim_worker', None)
    return worker is not None and worker.thread.is_alive()


def stop_mojin_aim(player):
    worker = getattr(player, '_mojin_aim_worker', None)
    if worker is not None:
        worker.stopped.set()
        worker.thread.join()
        player._mojin_aim_worker = None


def execute_mojin_action(player, action, *, expected_process=None):
    if action.get('type') == 'ssjj_mojin_navigate':
        use_source = (action.get('route_slot', ROUTE_SLOT_1) == ROUTE_SLOT_1
                      and action.get('custom_route') is not True
                      and not action.get('network_nodes') and not action.get('waypoints'))
        handpicked = None
        has_route_gates = False
        if 'node_target' in action or not action.get('target'):
            _navigation_points(action)
            route = NodeRoute.from_action(action, use_source=use_source)
            handpicked = route.plan
            has_route_gates = any(route.point_role(node) == 'gate' for node in route.nodes)
        elif nodes := action.get('network_nodes'):
            _navigation_points(action)  # Reject an invalid action before querying the map.
            checkpoint = lambda: attack._check_player_stop(player)
            checkpoint()
            network = build_handpicked_network(action['map_id'], nodes, checkpoint)
            if not network[1]:
                raise ValueError('所选寻路网没有可走连线。')
            handpicked = partial(plan_handpicked_route, network)
        with navigation_source_graph(use_source, handpicked=handpicked):
            return _execute_mojin_action(player, action, expected_process=expected_process, use_source=use_source,
                                        has_route_gates=has_route_gates)
    return _execute_mojin_action(player, action, expected_process=expected_process)


def _numbered_arrival(position, point, *, algorithm):
    return navigation_arrived(position, point, algorithm=algorithm) and abs(position[2] - point[2]) <= 24


def _wait_for_numbered_entry(player, expected_process, map_id, entry, *, algorithm):
    """Read positions only. Movement is enabled after reaching the selected entry point."""
    number, point = entry['number'], entry['position']
    timeout = entry['timeout_seconds']
    attack._check_player_stop(player)
    player._log_event(f'等待同层到达起点 #{number}（最多 {timeout} 秒）；到点前不自动移动。')
    plugin = import_plugin()
    with plugin.SSJJReader() as reader:
        deadline = monotonic() + timeout
        while True:
            attack._check_player_stop(player)
            deadline += player.wait_while_paused()
            attack._check_player_stop(player)
            if monotonic() >= deadline:
                raise TimeoutError(f'等待起点 #{number} 超时，尚未开始寻路。')
            if expected_process is not None and (reader.pid != expected_process.pid or not expected_process.is_running()):
                raise RuntimeError('当前战斗与已确认的房间不匹配，尚未开始寻路。')
            pose = reader.snapshot_stable()
            attack._check_player_stop(player)
            if monotonic() >= deadline:
                raise TimeoutError(f'等待起点 #{number} 超时，尚未开始寻路。')
            if pose.map_id != map_id:
                raise RuntimeError(f'当前地图不是 {map_id}，尚未开始寻路。')
            if pose.on_ground and not pose.dead and _numbered_arrival(pose.position, point, algorithm=algorithm):
                player._log_event(f'已确认到达起点 #{number}，开始自动寻路。')
                return
            player.stop_event.wait(min(.5, max(0.0, deadline - monotonic())))


def _walk_named_challenge_points(battle, player, visits, points, navigation_options):
    for number, point in zip(visits, points, strict=True):
        # Plan each mandatory leg independently from the current pose; never skip to a later point.
        player._log_event(f'从当前位置寻路到编号 #{number}。')
        result = battle.navigate_route([point], allow_map_target=False, **navigation_options)
        if len(result) != 1 or result[0].get('arrived') is not True:
            raise RuntimeError(f'未确认到达编号 #{number}，已停止路线。')
        pose = battle.navigation_pose()
        if not pose.on_ground or not _numbered_arrival(pose.position, point, algorithm=navigation_options['algorithm']):
            raise RuntimeError(f'未确认在编号 #{number} 的同层落地，已停止路线。')
        player._log_event(f'已到达编号 #{number}。')


def _execute_mojin_action(player, action, *, expected_process, use_source=True, has_route_gates=False):
    kind = action.get('type')
    if kind == 'ssjj_mojin_aim_stop':
        stop_mojin_aim(player)
        return
    if kind not in ('ssjj_mojin_navigate', 'ssjj_mojin_aim_start'):
        raise ValueError(f'未知摸金动作：{kind}')
    navigate = kind == 'ssjj_mojin_navigate'
    attack_at_goal = navigate and bool(action.get('target')) and action.get('attack_at_goal', True)
    visits = action.get('numbered_visits') if navigate else None
    navigation_options = {}
    if navigate:
        target, waypoints = _navigation_points(action)
        navigation_options = {'algorithm': action.get('algorithm', 'dijkstra'),
                              'engage_distance': action.get('engage_distance', NAVIGATION_ENGAGE_DISTANCE),
                              'aim_distance': action.get('engage_distance', NAVIGATION_ENGAGE_DISTANCE),
                              'target_point': action.get('target_point', 'feet'),
                              'corridor_tolerance': action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE),
                              'start_from_nearest': ((use_source or 'route_slot' not in action)
                                                     and not visits and bool(action.get('target'))
                                                     and not action.get('custom_route')
                                                     and not action.get('network_nodes')
                                                     and 'node_target' not in action
                                                     and not action.get('red_doors')),
                              'replan_on_displacement': True}
        if action.get('attack_on_route', True) is False:
            navigation_options['engage_distance'] = 0 if action['map_id'] == attack.MAP_ID else None
        created = getattr(player, '_created_challenge_battle', None)
        if created is not None and created.map_id != action['map_id']:
            raise RuntimeError('请为刚创建的房间选择对应的寻路地图。')
    if not navigate and mojin_aim_active(player):
        raise RuntimeError('摸金自瞄已经启动')
    stop_mojin_aim(player)
    if navigate and (entry := action.get('numbered_entry')) is not None:
        if player._held_keys or player._held_buttons:
            raise RuntimeError('请先释放脚本已按下的键鼠输入')
        _wait_for_numbered_entry(player, expected_process, action['map_id'], entry,
                                 algorithm=navigation_options['algorithm'])

    if navigate and action['map_id'] != attack.MAP_ID:
        from macroflow.execution.ssjj_challenge_actions import challenge_battle_scope

        if player._held_keys or player._held_buttons:
            raise RuntimeError('请先释放脚本已按下的键鼠输入')
        attack._check_player_stop(player)
        options = {} if action['map_id'] == ZOMBIE_MAP_ID else {'map_id': action['map_id']}
        numbered_arrived = False
        with challenge_battle_scope(player, expected_process=expected_process, **options) as battle:
            if not visits and (has_route_gates or action.get('red_doors')):
                from macroflow.execution.zeustool_native_runner import navigate_bound_gates

                return navigate_bound_gates(player, battle, action)
            if not action.get('target'):
                target, waypoints = _navigation_points(action, start=battle.navigation_pose().position,
                                                       checkpoint=lambda: attack._check_player_stop(player))
            navigate_route = battle.navigate_and_fight if attack_at_goal else battle.navigate_route
            if attack_at_goal and 'use_weapon_skill' in action:
                navigation_options['use_weapon_skill'] = action['use_weapon_skill']
            if visits:
                _walk_named_challenge_points(battle, player, visits, (*waypoints, target), navigation_options)
                numbered_arrived = True
            else:
                navigate_route((*waypoints, target), allow_map_target=bool(action.get('target')), **navigation_options)
        if visits and not numbered_arrived:
            raise RuntimeError('对局已结束，未确认编号路线全部到达。')
        return

    with ExitStack() as resources:
        if navigate and (monitor := getattr(player, '_mojin_respawn_monitor', None)) is not None:
            # This route recovers in the same battle without replaying preceding script actions.
            player._mojin_respawn_monitor = None
            resources.callback(setattr, player, '_mojin_respawn_monitor', monitor)
        reader, pve, initial, plugin = _open_battle(resources, player, aim=True,
                                                    allow_dead=navigate, allow_unlocked=attack_at_goal,
                                                    target_point=navigation_options.get('target_point', 'feet'))
        if expected_process is not None and (reader.pid != expected_process.pid or not expected_process.is_running()):
            raise RuntimeError('战斗进程与已确认的房间不匹配。')
        dodge = attack.DodgePlanner.open(ROOT)
        if dodge is not None:
            resources.callback(dodge.close)
        if navigate:
            if dodge is None:
                raise RuntimeError('摸金战场导航数据不可用')
            if not action.get('target'):
                target, waypoints = _navigation_points(action, start=initial.position,
                                                       checkpoint=lambda: attack._check_player_stop(player))
            if visits:
                session = initial.session
                for number, point in zip(visits, (*waypoints, target), strict=True):
                    attack._reach_platform(reader, pve, initial, point, dodge, plugin.SnapshotChanged, player,
                                           math.inf, destination=f'编号 #{number}', arrival_radius=ACTION_ARRIVAL_RADIUS,
                                           waypoints=(), map_route=None, resume_after_death=True, planar_arrival=True,
                                           **navigation_options)
                    initial = attack.read_frame(reader, pve, include_enemies=False)
                    if (initial.session != session or not initial.playing or not initial.alive or not initial.grounded
                            or not _numbered_arrival(initial.position, point, algorithm=navigation_options['algorithm'])):
                        raise RuntimeError(f'未确认到达编号 #{number}，已停止路线。')
                    player._log_event(f'已到达编号 #{number}。')
                return
            identity = battle_route_identity(reader.pid, initial.session)
            scope = (nullcontext() if identity is None or not action.get('target')
                     else battle_map.route(attack.MAP_ID, attack._map_sample(initial), identity=identity))
            with scope as map_route:
                if attack_at_goal:
                    attack.run_attack(reader, pve, initial.session, math.inf,
                                      plugin.SnapshotChanged, dodge, player=player, platform=target,
                                      waypoints=waypoints, panel_upgrades=False, destination='指定坐标',
                                      arrival_radius=ACTION_ARRIVAL_RADIUS, map_route=map_route,
                                      resume_after_death=True, respawn_waypoints=waypoints,
                                      planar_arrival=True, **navigation_options)
                else:
                    attack._reach_platform(reader, pve, initial, target, dodge, plugin.SnapshotChanged, player,
                                           math.inf, destination='指定坐标',
                                           arrival_radius=ACTION_ARRIVAL_RADIUS, waypoints=waypoints,
                                           map_route=map_route, resume_after_death=True, respawn_waypoints=waypoints,
                                           planar_arrival=True, **navigation_options)
            return

        owned = resources.pop_all()
        worker = _AimWorker(player, owned, reader, pve, initial.session, dodge, plugin.SnapshotChanged)
        try:
            worker.thread.start()
        except BaseException:
            owned.close()
            raise
        player._mojin_aim_worker = worker
