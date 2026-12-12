"""Run numbered stops and their tasks inside the course's verified battle."""
import math
from contextlib import suppress
from time import monotonic, sleep
from types import SimpleNamespace

from .motion_geometry import TargetLock, navigation_aim_point
from .ssjj_aim import FireCycle, _fixed_aim_tick
from .ssjj_challenge_progress import ChallengeProgress
from .adventure_desktop import VK_F12, desktop_key_down
from tools.ssjj_challenge_battle import (
    ChallengeBattleSettled, ChallengeStopped, _AimInputs, _CursorUnlocked, _private_input, _session_target_lock,
)
from tools.ssjj_mojin_attack import _await_turn, _turn_tracks_point
from .player.control import PlaybackStopped
from .ssjj_navigation import RouteActorDead


class StationAim:
    """Borrow the existing battle input lease for one stationary task."""

    def __init__(self, session):
        self.session = session
        self.held = _AimInputs(session)
        self.cycle = FireCycle('hold')
        self.pending = None
        self.target = None
        self.fresh_until = 0
        self.use_skill = False
        self.cancel_requested = False
        saved = vars(session).get('_station_aim_state')
        if saved is not None and saved[0] == session.map_room:
            self.pending, self.target, self.cancel_requested = saved[1:]

    def __enter__(self):
        return self

    def __exit__(self, error_type, _error, _traceback):
        if error_type is not None:
            with suppress(Exception):
                self.release()
            self._save_pending()
            with suppress(Exception):
                self.held.close()
            return False
        try:
            self.release()
            self._finish_pending()
        except BaseException:
            self._save_pending()
            with suppress(Exception):
                self.held.close()
            raise
        self._save_pending()
        self.held.close()

    def _save_pending(self):
        if self.pending is None:
            vars(self.session).pop('_station_aim_state', None)
        else:
            self.session._station_aim_state = (self.session.map_room, self.pending,
                                               self.target, self.cancel_requested)

    def _finish_pending(self):
        last_tick = None
        while self.pending is not None:
            until = min(self.pending.expires, self.session.deadline)
            if monotonic() >= until:
                raise RuntimeError('站点结束前未确认已发送的鼠标转向，停止后续任务')
            self.session.input_guard()
            sampled_at = monotonic()
            frame = self.session.aim_frame('head', include_actor_state=True)
            if (monotonic() - sampled_at <= .1
                    and (last_tick is None or frame[0] > last_tick)):
                _session_target_lock(self.session).select(frame[4], frame[5].position, candidates=())
                last_tick = frame[0]
            if self.pending.confirmed(frame[2]):
                self.pending = None
                return
            sleep(min(.02, max(0, until - monotonic())))

    def set_fire(self, want):
        if want:
            self.held.hold_fire(fresh_until=self.fresh_until)
            if self.use_skill and self.held.held:
                self.held.pulse_skill(fresh_until=self.fresh_until)
        else:
            self.held.release()

    def turn(self, dx, dy):
        self.session.input_guard()
        channel = _private_input(self.session)
        if channel is not None:
            return channel.turn(dx, dy)
        else:
            from macroflow.input.wininput import send_move_relative
            send_move_relative(dx, dy)

    def release(self):
        self.held.release()
        self.cycle.reset()
        self._cancel_pending()
        self._save_pending()

    def _cancel_pending(self):
        channel = _private_input(self.session)
        if self.pending is not None and channel is not None and not self.cancel_requested:
            channel.cancel_turn()
            self.cancel_requested = True
            if channel.turn_cancelled is True:
                self.pending = None

    def tick(self, frame, target, *, use_skill=False, track_target=False):
        target = tuple(target)
        if self.target != target:
            if track_target:
                self._cancel_pending()
            else:
                self.release()
            self.target = target
        self.use_skill = use_skill
        self.fresh_until = frame.fresh_until
        if self.pending is not None:
            if _await_turn(self.pending, frame.angles, monotonic(), _private_input(self.session),
                           allow_partial=_turn_tracks_point(self.pending, frame.camera, frame.angles, target)):
                if self.held.held:
                    self.set_fire(True)
                self._save_pending()
                return
            self.pending = None
        self.cancel_requested = False
        self.pending = _fixed_aim_tick(
            frame, target, self, self.cycle, self.pending, monotonic(),
            keep_firing=track_target and self.held.held,
        )
        self._save_pending()


class StationRunner:
    def __init__(self, course, *, run_script=None):
        self.course = course
        self.session = course.session
        self.run_script = run_script
        self.progress = ChallengeProgress(self.session.reader, course.plan['map_id'], course.room)
        self.boosted = False
        self.door_barrier = None
        owner = self.session.playback_player if self.session.playback_player is not None else self.session.reader
        saved = vars(owner).get('_ssjj_target_lock')
        if saved is None or saved[0] != self.session.map_room:
            if saved is not None:
                saved[1].clear()
            saved = self.session.map_room, TargetLock()
            owner._ssjj_target_lock = saved
        self.target_lock = saved[1]

    def _check(self, origin):
        self.course._check()
        actor = self.session.player()
        if (not actor.on_ground or math.dist(actor.position[:2], origin[:2]) > 50
                or abs(actor.position[2] - origin[2]) > 24):
            raise RuntimeError('人物离开当前编号站位，已停止到点任务')

    def _frame(self, origin, previous, *, allow_duplicate=False):
        self._check(origin)
        started = monotonic()
        tick, camera, angles, gains, enemies, actor = self.session.aim_frame('head', include_actor_state=True)
        if (not actor.on_ground or math.dist(actor.position[:2], origin[:2]) > 50
                or abs(actor.position[2] - origin[2]) > 24):
            raise RuntimeError('攻击采样期间离开当前编号站位')
        if previous is not None and (tick < previous or (tick == previous and not allow_duplicate)):
            return None
        fresh = monotonic() < started + .1 and (previous is None or tick > previous)
        if fresh:
            self.target_lock.select(enemies, actor.position, candidates=())
        return SimpleNamespace(tick=tick, camera=camera, angles=angles, gains=gains,
                               enemies=enemies, actor_position=actor.position, fresh_until=started + .1,
                               fresh=fresh)

    def _target(self, frame):
        candidates = [enemy for enemy in frame.enemies if not getattr(enemy, 'dead', False)
                      and (point := navigation_aim_point(enemy, 'head')) is not None
                      and math.dist(frame.camera, point) > 1]
        frame.fresh = frame.fresh and monotonic() < frame.fresh_until
        if not frame.fresh:
            return next((enemy for enemy in candidates if enemy.identity == self.target_lock.identity), None)
        return self.target_lock.select(frame.enemies, frame.actor_position, candidates=candidates)

    def _start_task(self, task):
        self.session.deadline = monotonic() + task.get('timeout_seconds', 300 + task.get('no_mobs_seconds', 0))

    def _pause(self):
        self.course._wait(20)

    def red_door(self, task, origin):
        self._start_task(task)
        self._check(origin)
        barrier = self.door_barrier
        self.door_barrier = None
        if barrier is None:
            barrier = self.progress.begin_door()
        active = None
        previous = None
        with StationAim(self.session) as aim:
            while monotonic() < self.session.deadline:
                self._check(origin)
                state = self.progress.sample(self.session.map_room)
                if state.sequence > barrier and state.door_state == 'active':
                    active = state.sequence
                elif (state.door_state == 'broken' and active is not None
                      and state.sequence > active):
                    aim.release()
                    self.session.deadline = math.inf
                    return
                elif state.door_state != 'active':
                    active = None
                    aim.release()
                if active is not None:
                    frame = self._frame(origin, previous)
                    if frame is not None:
                        previous = frame.tick
                        aim.tick(frame, task['target'])
                    else:
                        aim.release()
                self._pause()
            raise TimeoutError('红门任务超时，尚未确认本步骤的可攻击和已击破事件')

    def clear(self, task, origin):
        self._start_task(task)
        previous = None
        empty_since = None
        expected = task.get('wave')
        seen_mobs = False
        fresh_wave = False
        wave_barrier = self.progress.sample(self.session.map_room).wave_sequence
        pause_seconds = getattr(self.course, 'pause_seconds', 0)
        with StationAim(self.session) as aim:
            while monotonic() < self.session.deadline:
                self._check(origin)
                state = self.progress.sample(self.session.map_room)
                fresh_wave |= state.wave_sequence > wave_barrier
                if expected is None and state.wave is not None:
                    expected = state.wave
                if expected is not None and state.wave != expected:
                    aim.release()
                    empty_since = None
                    if state.wave is not None and expected is not None and state.wave > expected:
                        raise RuntimeError('清怪期间已进入其他波次，停止当前编号任务')
                    self._pause()
                    continue
                minor_locked = self.target_lock.identity is not None and not self.target_lock.boss
                frame = self._frame(origin, previous, allow_duplicate=True)
                if pause_seconds != getattr(self.course, 'pause_seconds', 0):
                    pause_seconds = self.course.pause_seconds
                    empty_since = None
                if frame is None:
                    aim.release()
                    empty_since = None
                    self._pause()
                    continue
                counts = self.session.pve.read_enemy_counts(self.session.reader)
                if counts.map_id != self.course.plan['map_id']:
                    raise RuntimeError('清怪计数所属地图已变化')
                target = self._target(frame)
                if minor_locked and self.target_lock.boss:
                    aim.release()
                enemies_present = bool(counts.mobs or counts.bosses or self.target_lock.identity is not None
                                       or self.target_lock.has_known_bosses)
                if not frame.fresh:
                    if frame.tick != previous or not enemies_present or target is None:
                        aim.release()
                    if enemies_present:
                        empty_since = None
                    self._pause()
                    continue
                previous = frame.tick
                if enemies_present:
                    seen_mobs = True
                    empty_since = None
                    if target is None:
                        aim.release()
                    else:
                        aim.tick(frame, navigation_aim_point(target, 'head'),
                                 use_skill=task.get('use_weapon_skill', True), track_target=True)
                else:
                    aim.release()
                    if not seen_mobs and not fresh_wave:
                        empty_since = None
                    elif empty_since is None:
                        empty_since = monotonic()
                    elif monotonic() - empty_since >= task.get('no_mobs_seconds', 2):
                        self.session.deadline = math.inf
                        return
                self._pause()
            raise TimeoutError('清怪任务超时，尚未确认指定波次的小怪持续清空')

    def boss(self, task, origin):
        self._start_task(task)
        before_script = task.get('before_script')
        channel = _private_input(self.session)
        if before_script and channel is None and self.run_script is None:
            raise ValueError('所选 Boss 拉加成脚本尚未绑定')
        previous = None
        while monotonic() < self.session.deadline:
            frame = self._frame(origin, previous)
            if frame is not None:
                self._target(frame)
                if frame.fresh:
                    previous = frame.tick
                    if any(enemy.boss and not getattr(enemy, 'dead', False) for enemy in frame.enemies):
                        break
            self._pause()
        else:
            raise TimeoutError('Boss 任务超时，尚未确认本局 Boss 出现')
        if before_script and not self.boosted:
            if channel is not None:
                channel.release()
            remaining = self.session.deadline - monotonic()
            self.session.deadline = math.inf
            try:
                if channel is not None:
                    from macroflow.core import storage
                    from .ssjj_background_replay import run_battle_replay

                    path = storage.resolve_path(before_script)
                    script = storage.load_script(path, strict=True)
                    if storage.is_python_logic_script(script, path):
                        raise ValueError('后台拉加成需要可预检的动作脚本')
                    run_battle_replay(script.actions, channel)
                else:
                    self.run_script(before_script)
            finally:
                if channel is not None:
                    channel.release()
            self._check(origin)
            self.boosted = True
            self.session.combat_room = self.course.room
            self.session.deadline = monotonic() + remaining
        with StationAim(self.session) as aim:
            while monotonic() < self.session.deadline:
                frame = self._frame(origin, previous, allow_duplicate=True)
                if frame is not None:
                    target = self._target(frame)
                    if target is None or (not frame.fresh and frame.tick != previous):
                        aim.release()
                    elif frame.fresh:
                        aim.tick(frame, navigation_aim_point(target, 'head'),
                                 use_skill=task.get('use_weapon_skill', True), track_target=True)
                    if frame.fresh:
                        previous = frame.tick
                else:
                    aim.release()
                self._pause()
            raise TimeoutError('Boss 战超时，尚未收到本局结算')

    def run(self, stations, *, settlement_timeout_seconds=300, start_from_nearest=False):
        self.course.progress_observer = lambda: self.progress.sample(self.session.map_room)
        try:
            first = 0
            if start_from_nearest:
                first = self.course.nearest_entry([tuple(station['position']) for station in stations])
            for index in range(first, len(stations)):
                station = stations[index]
                origin = tuple(station['position'])
                self.course.player._log_event(f'整关挑战 · 寻路到编号 #{station["number"]}')
                movement = station.get('phase', {'mode': station.get('mode', 'walk'),
                                                 'points': [{'position': list(origin)}]})
                phase = {key: value for key, value in movement.items()
                         if key in ('mode', 'points', 'jump_indices', 'interact_indices', 'timeout_ms')}
                if start_from_nearest and index == first:
                    phase = {'mode': 'walk', 'points': [{'position': list(origin)}]}
                phase['attack_gates'] = False
                self.course.run_phase(phase)
                self._check(origin)
                if any(task['type'] == 'red_door' for task in station['tasks']):
                    self.door_barrier = self.progress.begin_door()
                for task in station['tasks']:
                    self.course.player._log_event(f'编号 #{station["number"]} · {task["type"]}')
                    getattr(self, task['type'])(task, origin)
            self.course.progress_observer = None
            self.session.deadline = monotonic() + settlement_timeout_seconds
            while monotonic() < self.session.deadline:
                self.course._check()
                self.course._wait(50)
            raise TimeoutError('编号路线已结束，等待本局结算超时')
        except (RouteActorDead, _CursorUnlocked):
            raise
        except (ChallengeBattleSettled, PlaybackStopped):
            self.target_lock.clear()
            raise
        except ChallengeStopped:
            if desktop_key_down(VK_F12):
                self.target_lock.clear()
            raise
        finally:
            self.course.progress_observer = None
            player = self.session.playback_player
            if (self.session.map_room != self.course.room
                    or (player is not None and player.stop_event.is_set())):
                self.target_lock.clear()
