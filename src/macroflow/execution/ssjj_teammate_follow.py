"""Follow one selected teammate through the existing navigation worker."""
from importlib import import_module
from math import dist
from threading import Event, Lock
from time import monotonic

from .background_policy import background_binding
from .memory_plugin import import_plugin
from .player.control import PlaybackStopped
from .ssjj_battle_map import _point, _read_battle, battle_map
from .ssjj_navigation import (
    NavigationRouteDisplaced, Route, RouteActorAirborne, RouteActorDead, RouteBlocked, RouteTelemetryTimeout,
    follow_navigation_route,
)
from .ssjj_navigation_maps import load_navigation_map, resolve_navigation_surface
from .ssjj_navigation_planner import navigation_query, plan_navigation_path
from .ssjj_navigation_resources import navigation_resources
from .ssjj_rift_input import open_desktop_input, open_workspace_input
from .ssjj_workspace_input import workspace_battle


_FOLLOW_DISTANCE = 150
_FOLLOW_HEIGHT = 40


class _FollowWaiting(RuntimeError):
    pass


class _TargetMissing(_FollowWaiting):
    pass


def _target(frame, battle_id, map_id, teammate):
    if (not frame.get('active') or frame.get('battle_id') != battle_id or frame.get('map_id') != map_id):
        raise RuntimeError('对局状态已变化，跟随已停止')
    if frame.get('stale'):
        raise _FollowWaiting(frame.get('status') or '等待角色与队友的最新坐标')
    points = [point for name, point in frame.get('teammates', ()) if name == teammate]
    if len(points) != 1 or (point := _point(points[0])) is None:
        raise _TargetMissing('等待队友的最新坐标')
    return point


def _near(position, target):
    return dist(position[:2], target[:2]) <= _FOLLOW_DISTANCE and abs(position[2] - target[2]) <= _FOLLOW_HEIGHT


class _Replan(Exception):
    pass


def _open_follow_input(player, reader, map_id, *, check, cancel):
    ready = False

    def checkpoint_check():
        if ready:
            check()
        else:
            while player.paused and not cancel.is_set() and not player.stop_event.is_set():
                cancel.wait(.05)
            _check_control(player, cancel)

    with background_binding(player, '跟随队友'):
        workspace = workspace_battle(reader.pid)
        if workspace is None:
            context = open_desktop_input(player, reader, map_id, checkpoint_check=checkpoint_check)
        else:
            from tools.ssjj_challenge_battle import bind_route_session
            same_battle = bind_route_session(reader, map_id, workspace)
            context = open_workspace_input(player, reader, map_id, process=workspace.process,
                                           background_check=same_battle, checkpoint_check=checkpoint_check)
    ready = True
    return context


def _check_control(player, cancel):
    if cancel.is_set() or player.stop_event.is_set():
        raise PlaybackStopped()
    if player.paused:
        raise _FollowWaiting('跟随已暂停，等待恢复')


def run_teammate_follow(player, *, battle_id, map_id, teammate, cancel,
                        snapshot=battle_map.snapshot, progress=lambda message: None, selection=None):
    """Keep following until cancelled or the selected live target becomes invalid."""
    resources = navigation_resources(map_id)
    chart = load_navigation_map(map_id)
    plugin = import_plugin()
    pve = import_module('.ssjj_pve', plugin.__name__)
    with plugin.SSJJReader() as reader:
        identity, _sample = _read_battle(reader, pve)
        if identity is None or identity[0] != map_id:
            raise RuntimeError('当前对局不匹配，跟随未启动')

        last_room_check = monotonic()
        last_target = None
        last_target_at = 0.0
        target_missing = False
        current_position = None
        context = None

        def read_target():
            nonlocal teammate, last_target, last_target_at, target_missing
            selected = selection() if selection is not None else teammate
            if selected != teammate:
                teammate, last_target, last_target_at = selected, None, 0.0
            try:
                target = _target(snapshot(), battle_id, map_id, teammate)
            except _TargetMissing:
                target_missing = True
                if (context is not None and context.forward is True and last_target is not None
                        and current_position is not None and not _near(current_position, last_target)
                        and monotonic() - last_target_at <= .35):
                    return last_target
                raise
            last_target, last_target_at, target_missing = target, monotonic(), False
            return target

        def check_room():
            nonlocal last_room_check
            _check_control(player, cancel)
            now = monotonic()
            if now - last_room_check >= .1:
                current_room, pose = _read_battle(reader, pve)
                if current_room != identity or pose is None:
                    raise RuntimeError('角色或对局状态已变化，跟随已停止')
                last_room_check = now
                if pose.dead:
                    raise _FollowWaiting('角色死亡，等待复活后继续跟随')

        def check():
            check_room()
            read_target()

        context = _open_follow_input(player, reader, map_id, check=check, cancel=cancel)

        def make_route(pose, target):
            surfaces = resolve_navigation_surface(map_id, target[:2], query=query, resources=resources, chart=chart)
            if not surfaces:
                raise _FollowWaiting('等待队友回到可行走的导航表面')
            destination = min(surfaces, key=lambda point: abs(point[2] - target[2]))
            points = plan_navigation_path(map_id, pose.position, destination,
                                          check_room, algorithm='astar', query=query)
            check()
            if len(points) < 2:
                raise _FollowWaiting('等待通往队友的行走路线')
            return Route(map_id, points)

        try:
            with navigation_query(map_id, check_room) as query:
                while not cancel.is_set():
                    try:
                        context.checkpoint()
                        context.require_foreground(activate=False)
                        target = read_target()
                        current = reader.snapshot_stable()
                        current_position = current.position
                        if current.dead:
                            raise _FollowWaiting('角色死亡，等待复活后继续跟随')
                        if not current.on_ground:
                            raise _FollowWaiting('等待角色落地后继续跟随')
                        if _near(current.position, target):
                            context.move()
                            progress(f'已靠近 {teammate}，等待队友移动')
                            context.wait(ms=100)
                            continue
                        route = make_route(current, target)
                        planned_at = monotonic()
                        planned_target = target
                        planned_teammate = teammate

                        def update(pose):
                            nonlocal current_position, planned_at, planned_target, planned_teammate
                            current_position = pose.position
                            check()
                            latest = read_target()
                            moved = (teammate != planned_teammate or dist(latest[:2], planned_target[:2]) >= 50
                                     or abs(latest[2] - planned_target[2]) >= 25)
                            if (target_missing or not pose.on_ground or _near(pose.position, latest)
                                    or not moved or monotonic() - planned_at < .2):
                                return None
                            replacement = make_route(pose, latest)
                            planned_at, planned_target, planned_teammate = monotonic(), latest, teammate
                            return replacement

                        def observe(pose, index):
                            nonlocal current_position
                            current_position = pose.position
                            check()
                            if _near(pose.position, read_target()):
                                raise _Replan()
                            return pose, index

                        progress(f'正在跟随 {teammate}')
                        try:
                            follow_navigation_route(
                                context, route, reader=reader, on_progress=observe, update_route=update,
                                align_initial_pitch=False, slow_walk_at_goal=False, continuous_walk=True,
                                full_turns=True, follow_corners_in_motion=True, advance_past_corners=True,
                                pace_steep_descents=False,
                            )
                        except _Replan:
                            context.move()
                    except (_FollowWaiting, RouteBlocked, RouteTelemetryTimeout, RouteActorDead, RouteActorAirborne,
                            NavigationRouteDisplaced) as exc:
                        context.move()
                        progress(str(exc))
                        context.wait(ms=100)
        except PlaybackStopped:
            if not cancel.is_set() and not player.stop_event.is_set():
                raise
        finally:
            context.close()


class TeammateFollow:
    """Own cancellation for this plugin while playback owns movement exclusivity."""
    def __init__(self, playback, *, busy, snapshot=battle_map.snapshot):
        self._playback, self._busy, self._snapshot = playback, busy, snapshot
        self._lock = Lock()
        self._cancel = None
        self._state = dict(running=False, message='', battle_id=None, teammate=None)

    def state(self):
        with self._lock:
            return dict(self._state, running=self._cancel is not None and not self._cancel.is_set())

    def start(self, battle_id, map_id, teammate):
        with self._lock:
            if self._cancel is not None and not self._cancel.is_set():
                return False
            self._state = dict(running=False, message='', battle_id=battle_id, teammate=teammate)
            if self._busy():
                self._state['message'] = '已有任务在执行，请先停止后再跟随'
                return False
            try:
                _target(self._snapshot(), battle_id, map_id, teammate)
            except RuntimeError as exc:
                self._state['message'] = str(exc)
                return False
            cancel = self._cancel = Event()
            self._state = dict(running=True, message=f'正在启动跟随 {teammate}',
                               battle_id=battle_id, teammate=teammate)

        def report(message):
            with self._lock:
                self._state['message'] = message

        def execute():
            try:
                run_teammate_follow(self._playback.player, battle_id=battle_id, map_id=map_id,
                                    teammate=teammate, cancel=cancel, snapshot=self._snapshot, progress=report,
                                    selection=lambda: self.state()['teammate'])
                report('跟随已停止')
            except Exception as exc:
                report(str(exc))
                raise
            finally:
                cancel.set()

        if not self._playback.start_background_job(execute, label=f'跟随队友 · {teammate}'):
            cancel.set()
            report('已有任务在执行，跟随未启动')
            return False
        return True

    def select(self, teammate):
        with self._lock:
            frame = self._snapshot()
            if (self._cancel is None or self._cancel.is_set() or not frame.get('dead')
                    or frame.get('battle_id') != self._state['battle_id']
                    or teammate not in frame.get('teammate_names', ())):
                return False
            self._state['teammate'] = teammate
            self._state['message'] = f'等待复活后跟随 {teammate}'
            return True

    def stop(self):
        with self._lock:
            if self._cancel is not None:
                self._cancel.set()
