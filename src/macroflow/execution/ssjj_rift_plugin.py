"""Resident Star Walker room selection and battle navigation."""
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import partial
import shutil
import threading
import time

import psutil

from macroflow.core.storage import BASE_DIR

from .adventure_battle_exit import BattleProcessPending, failed_battle_launch, initialized_battle_launch
from .adventure_bridge import NativeSendNotSent
from .adventure_plugin import AdventureRoomPlugin
from .adventure_rooms import JOIN_CHECKS, JOIN_REQUESTS, RoomPolicy, RoomSession
from .memory_plugin import plugin as memory_plugin
from .player import MacroPlayer
from .player.control import PlaybackStopped
from .ssjj_rift_catalog import (CHAPTERS, CHAPTER_STAGES, DEFAULT_STAY_MINUTES, DIFFICULTIES, DRAGON_MAP_IDS, STAGES,
                                STAGE_PRIORITY, select_stages)
from .ssjj_rift_chapter_test import RiftChapterTestSession
from .ssjj_rift_map_trace import RiftMapTrace
from .ssjj_rift_navigation import (NoCompleteRoute, OffMeshStart, RiftBattleLost, RiftDepartureProof,
                                   RiftMapLoadTimeout, run_rift_navigation)


_LOAD_TIMEOUT = 30
_LAUNCH_TIMEOUT = 75
_RECONNECT_TIMEOUT = 45
_NATIVE_RETURN_TIMEOUT = 30
_RESULT_RETURN_GRACE = 1.5
_DEPARTURE_PROOF_SECONDS = 1


def _nonnegative_count(value):
    return (type(value) is int or (type(value) is float and value.is_integer())) and value >= 0


class RiftRoomPolicy(RoomPolicy):
    keep_initial_bonus = False
    profile_fields = ('rpgExtBean',)
    require_report_room_id = True
    rotate_room_ids = True

    def __init__(self):
        super().__init__({
            'chapters': [{'id': chapter_id, 'name': name, 'map_type': 19}
                         for chapter_id, name in CHAPTERS.items()],
            'difficulties': {
                str(tier.difficulty_id): {
                    'id': tier.difficulty_id, 'chapter_id': tier.stage.chapter_id,
                    'level_id': tier.stage.map_id, 'name': tier.stage.name,
                    'difficulty_type': 1,
                    'difficulty_name': '普通' if tier.rank == 1 else f'{tier.rank} 倍',
                    'challenge_type': tier.stage.quota_id, 'challenge_max': tier.stage.challenge_limit,
                    'pre_difficulty_ids': tier.stage.prerequisite_ids,
                    'multiples': [{'id': tier.multiple_id, 'ordinal': tier.rank}],
                }
                for tier in DIFFICULTIES.values()
            },
        })

    def candidates(self, rooms, chapters, player, guild):
        if not isinstance(player, Mapping):
            return []
        used_counts = player.get('challengeNumRecord')
        if not isinstance(used_counts, Mapping):
            return []
        ext = player.get('rpgExtBean')
        durability = ext.get('durabilityNumRecord') if isinstance(ext, Mapping) else None
        eligible = []
        for room in rooms:
            if not isinstance(room, Mapping):
                continue
            difficulty_id = room.get('rpgGameDifficultyId')
            tier = DIFFICULTIES.get(difficulty_id) if type(difficulty_id) is int else None
            multiple = room.get('multipleId')
            if tier is None or type(multiple) is not int or multiple != tier.multiple_id:
                continue
            status = room.get('roomStatus')
            if type(status) is not int or status not in (0, 1, 2):
                continue
            if not all(_nonnegative_count(room.get(key)) for key in ('capacity', 'currentUserCount')):
                continue
            used = used_counts.get(str(tier.stage.quota_id), 0)
            if not _nonnegative_count(used) or tier.stage.challenge_limit - used < tier.rank:
                continue
            if tier.rank > 1:
                remaining = durability.get(str(difficulty_id)) if isinstance(durability, Mapping) else None
                if not _nonnegative_count(remaining) or remaining == 0:
                    continue
            eligible.append(room)
        candidates = super().candidates(eligible, chapters, player, guild)
        return sorted(candidates, key=self._stage_priority)

    @staticmethod
    def _stage_priority(room):
        tier = DIFFICULTIES[room['rpgGameDifficultyId']]
        return STAGE_PRIORITY[tier.stage.map_id], -tier.rank


@dataclass
class _Navigation:
    session: RoomSession
    target: dict
    pid: int
    player: MacroPlayer
    process: psutil.Process
    ready: threading.Event = field(default_factory=threading.Event)
    waiting_for_result: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    status: str = '等待战斗地图载入'
    error: str = ''
    load_timed_out: bool = False
    room_unreachable: bool = False
    won: bool = False
    terminal_at: float | None = None
    return_reported: bool = False
    departure: RiftDepartureProof | None = None

    def label_log(self, message):
        policy = self.session.policy
        stage_name = policy.stage_name(policy.info(self.target))
        return f'{stage_name} · {message}' if stage_name else message

    def set_result_wait(self, waiting):
        if waiting:
            self.waiting_for_result.set()
            return
        self.waiting_for_result.clear()
        with self.session.lock:
            if self.session.battle_return_pending or self.session.ended:
                self.player.stop()


@dataclass
class _RoomRecovery:
    target: dict
    lobby: psutil.Process
    transport: object
    master: tuple
    rpg_generation: int
    deadline: float
    close_after: float | None
    posted_at: float | None
    awaiting_join_result: bool
    keep_battle: bool = False
    battle_ready: bool = False
    battle_pid: int | None = None
    battle: psutil.Process | None = None
    detail: str = ''
    last_launch_probe: float = float('-inf')
    failed_launch: bool = False


class RiftRoomPlugin(AdventureRoomPlugin):
    def __init__(self, app, *, settlement_guards=False, **callbacks):
        super().__init__(app, RiftRoomPolicy(), current_lobby_only=True, **callbacks)
        self.settlement_guards = settlement_guards
        self._settlement_gate = None
        self._navigation_lock = threading.Lock()
        self._navigation = None
        self._map_job = self._navigation_map = None
        self._navigation_error = ''
        self._terminal_status = ''
        self._room_recovery = None
        self._room_refresh_deadline = None
        self._join_posted = None
        self._last_failed_launch_probe = -1000.0
        self._unsent_joins = {}
        self._run_log = deque(maxlen=1000)
        self._run_log_lock = threading.Lock()
        self._run_log_sequence = 0
        self._last_room_status = ''
        self._configure_bridge()

    def _configure_bridge(self):
        self.bridge.on_rpg_disconnect = self._on_rpg_disconnect
        self.bridge.defer_rpg_idle = self._defer_rpg_idle

    def _activate(self, candidate, *, fresh):
        super()._activate(candidate, fresh=fresh)
        self._navigation_error = self._terminal_status = ''
        self._settlement_gate = None
        self._room_recovery = self._join_posted = None
        self._last_failed_launch_probe = -1000.0
        self._room_refresh_deadline = None
        self._unsent_joins.clear()
        self._last_room_status = ''
        self._record_run_message('开始次元裂隙自动跑图，等待大厅和房间数据')
        self._configure_bridge()

    @staticmethod
    def _check_navigation_assets(map_ids):
        if not shutil.which('node') or not (BASE_DIR / 'tools' / 'ssjj_navmesh' / 'query.mjs').is_file():
            raise RuntimeError('本地导航需要 Node.js 和源码目录中的寻路工具')
        folder = BASE_DIR / '.deps' / 'ssjj-navmesh'
        if not (folder / 'node_modules' / 'recast-navigation' / 'package.json').is_file():
            raise RuntimeError('本地导航依赖尚未安装，请按导航说明安装 Recast')
        if not memory_plugin.is_available():
            raise RuntimeError('本机 SSJJ 内存插件尚未就绪')
        if (DRAGON_MAP_IDS.intersection(map_ids)
                and not callable(getattr(memory_plugin.SSJJReader, 'read_dragon_rift_exits', None))):
            raise RuntimeError('本机 SSJJ 内存插件需要支持龙岭迷窟撤离点读取')
        missing = [str(map_id) for map_id in map_ids if not (folder / f'{map_id}.navmesh').is_file()]
        if missing:
            raise RuntimeError(f'地图 {"、".join(missing)} 尚未生成导航网格')

    def start_rift(self, difficulty_ids=None, *, chapter_minutes=None, test_chapter=None):
        options = {}
        if test_chapter is None:
            stages = selected = select_stages(difficulty_ids)
        else:
            if type(test_chapter) is not int or test_chapter not in CHAPTER_STAGES:
                raise ValueError('请选择一个有效章节进行测试')
            stages = CHAPTER_STAGES[test_chapter]
            selected = stages[:1]
            options['_session_factory'] = partial(RiftChapterTestSession, test_chapter=test_chapter)
        if chapter_minutes is not None and (not isinstance(chapter_minutes, Mapping)
                or any(type(chapter) is not int or chapter not in CHAPTERS
                       or type(minutes) is not int or not 1 <= minutes <= 60
                       for chapter, minutes in chapter_minutes.items())):
            raise ValueError('单局最长等待须为 1 至 60 分钟')
        if self.navigation_active:
            raise RuntimeError('上局导航正在收尾，请等待移动按键释放后再启动')
        self._check_navigation_assets(tuple(stage.map_id for stage in stages))
        stay_minutes = (chapter_minutes or {}).get(test_chapter, DEFAULT_STAY_MINUTES)
        self.start(list(dict.fromkeys(stage.chapter_id for stage in stages)),
                   stay_minutes=stay_minutes, chapter_minutes=chapter_minutes, stall_seconds=_LOAD_TIMEOUT,
                   auto_restart=False, peer_level_enabled=False, peer_vip_enabled=False,
                   difficulty_ids=[stage.difficulty_id for stage in selected], **options)

    @property
    def navigation_active(self):
        job = self._navigation
        return job is not None and job.thread is not None and job.thread.is_alive()

    @property
    def owns_game_resources(self):
        return self.navigation_active or super().owns_game_resources

    def log_entries(self):
        with self._run_log_lock:
            return tuple(self._run_log)

    def _record_run_message(self, message):
        message = str(message).strip()
        if not message:
            return
        if '已确认本局胜利' in message or '已确认返回大厅' in message:
            level = '成功'
        elif any(word in message for word in ('重试', '重新读取', '重新算路')):
            level = '重试'
        elif any(word in message for word in ('失败', '错误', '异常', '超时')):
            level = '错误'
        elif '已停止' in message:
            level = '停止'
        else:
            level = '信息'
        with self._run_log_lock:
            if self._run_log and self._run_log[-1][3] == message:
                return
            self._run_log_sequence += 1
            self._run_log.append((self._run_log_sequence, time.strftime('%H:%M:%S'), level, message))

    def _cleanup_message(self, message):
        self._record_run_message(message)
        super()._cleanup_message(message)

    def snapshot(self):
        state = super().snapshot()
        quota_by_difficulty = {quota['difficulty_id']: quota['remaining'] for quota in state['level_quotas']}
        state['remaining_by_map'] = {
            stage.map_id: int(remaining)
            for stage in STAGES
            if _nonnegative_count(remaining := quota_by_difficulty.get(stage.difficulty_id))
        }
        job = self._navigation
        active = (job is not None and job.session is self.session
                  and job.target is self.session.target and state['phase'] == 'occupied')
        state['navigation_status'] = self._navigation_error or (job.status if active else '')
        with self._navigation_lock:
            state['navigation_map'] = self._navigation_map.snapshot() if self._navigation_map is not None else None
        if self._terminal_status:
            state['status'] = self._terminal_status
        session = self.restart_requested or self.session
        if isinstance(session, RiftChapterTestSession):
            with session.lock:
                state['test_progress'] = session.test_progress
        return state

    def _target(self, session):
        if (session.running and session.phase == 'occupied' and session.pending is None
                and not session.join_ack_missing and not session.ended and not session.returned
                and session.joined_room is not None and session.joined_room is session.target
                and session.room_key(session.target) not in session.skipped_rooms
                and not self.stop_event.is_set() and not self.closed.is_set()):
            return session.target
        return None

    def _advance_battle_navigation(self, now, battle_pid):
        if self.paused or type(battle_pid) is not int or battle_pid <= 0:
            return
        session = self.session
        departure = None
        with session.lock, self._navigation_lock:
            target = self._target(session)
            if target is None:
                return
            tier = DIFFICULTIES.get(target.get('rpgGameDifficultyId'))
            if tier is None or target.get('multipleId') != tier.multiple_id:
                return
            job = self._navigation
            if job is None or job.session is not session or job.target is not target:
                if self.navigation_active:
                    job.player.stop()
                    return
                process = self._initialized_process(battle_pid, target['roomId'])
                if process is not None and session.reused_room:
                    posted = self._join_posted
                    try:
                        if posted is None or posted[0] is not target or process.create_time() < posted[1]:
                            process = None
                    except psutil.Error:
                        process = None
                if process is None:
                    session.status = '等待确认本局 Unity 房间与初始化回执'
                    return
                job = _Navigation(session, target, battle_pid, MacroPlayer(), process=process)
                self._start_navigation(job, tier.stage.map_id, session.room_stay_seconds(target))
                return
            if job.pid != battle_pid or not job.process.is_running():
                job.player.stop()
                error = '当前战斗进程已变化，已停止自动寻路'
            else:
                if job.ready.is_set():
                    session.battle_loaded = session.battle_process_seen = True
                if self.navigation_active or job.player.stop_event.is_set() or job.load_timed_out:
                    return
                error = job.error
                departure = job.departure
        if departure or error:
            with self.lifecycle_lock, self.pause_lock:
                with session.lock:
                    if (self.session is not session or self._navigation is not job
                            or self._target(session) is not job.target or self.paused):
                        return
                    if departure:
                        if (job.player.stop_event.is_set() or job.terminal_at is not None
                                or session.battle_return_pending or not job.ready.is_set()
                                or job.pid != battle_pid or not job.process.is_running()
                                or self._return_process() != job.process):
                            return
                        checked_at = time.monotonic()
                        if (departure.pause_generation != self.pause_generation
                                or not 0 <= checked_at - departure.observed_at <= _DEPARTURE_PROOF_SECONDS):
                            job.departure = None
                            if session.entered_at is not None:
                                remaining = session.entered_at + session.room_stay_seconds(job.target) - checked_at
                                if remaining > 0:
                                    fresh = _Navigation(session, job.target, job.pid, MacroPlayer(), process=job.process)
                                    with self._navigation_lock:
                                        self._start_navigation(fresh, tier.stage.map_id, remaining)
                            return
                        self.last_exit_probe = now
                        request = session._begin_exit(now, departure.reason, skip_room=True)
                    elif (job.ready.is_set() and job.pid == battle_pid
                          and (job.room_unreachable or isinstance(session, RiftChapterTestSession)
                               and not job.player.stop_event.is_set() and not session.battle_return_pending
                               and job.process.is_running() and self._return_process() == job.process)):
                        self.last_exit_probe = now
                        detail = '本局撤离路线不可达' if job.room_unreachable else '本关测试失败'
                        request = session._begin_exit(now, f'{detail}：{error}', skip_room=True)
                    else:
                        request = None
                        self._navigation_error = f'裂隙导航已停止：{error}'
                        self.stop_without_return()
                if request is not None:
                    self._send(*request)
                    return
            self._cleanup_message(job.label_log(self._navigation_error))

    def _start_navigation(self, job, map_id, timeout):
        job.thread = threading.Thread(target=self._run_navigation, name='MacroFlowRiftNavigation',
                                      args=(job, map_id, timeout), daemon=True)
        self._navigation = job
        job.thread.start()

    @staticmethod
    def _initialized_process(pid, room_id):
        try:
            process = psutil.Process(pid)
            return process if initialized_battle_launch(process, room_id) else None
        except psutil.Error:
            return None

    def _return_process(self):
        job, session = self._navigation, self.session
        if job is not None and job.session is session and job.target is session.joined_room is session.target:
            return job.process
        return None

    def _observe_battle(self, operation):
        process = self._return_process()
        observed = self.battle_exit.process
        if observed is not None and observed != process and self.battle_exit.close() is False:
            return None
        if process is not None and process.is_running():
            return operation(self.bridge.pid, self.stop_event, expected_process=process)
        return None

    def _observed_battle_ended(self):
        process = self._return_process()
        return process is not None and not process.is_running()

    def _battle_absence_confirmed(self, battle_pid):
        if battle_pid is not None or self.session.join_ack_missing:
            return False
        process = self._return_process()
        return process is None or not process.is_running()

    def _battle_return_options(self):
        process = self._return_process()
        if process is None:
            raise BattleProcessPending('本局 Unity 房间归属未确认，未退出战斗')
        return {'expected_process': process}

    def _run_navigation(self, job, map_id, timeout):
        accepting_map_updates = True
        map_result, map_reason = 'stopped', ''

        def on_log(message):
            if not job.player.stop_event.is_set():
                job.status = message
                self._cleanup_message(job.label_log(message))

        def read_pause_generation():
            with self.pause_lock:
                return None if self.paused else self.pause_generation

        def current_map_job():
            return (accepting_map_updates and self._navigation is job and self.session is job.session
                    and self.session.target is job.target and not job.player.stop_event.is_set())

        def mark_map_ready():
            with self._navigation_lock:
                if current_map_job() and self._map_job is not job:
                    previous = self._map_job
                    if (previous is not None and previous.session is job.session and previous.target is job.target
                            and previous.process is job.process and previous.terminal_at is None):
                        # A stale departure proof can reopen the same battle job.
                        self._navigation_map.update(active=True, result=None, gap=True, phase='等待本局撤离条件')
                    else:
                        self._navigation_map = RiftMapTrace(map_id)
                    self._map_job = job
                job.ready.set()

        def on_map_update(**fields):
            with self._navigation_lock:
                if current_map_job() and self._map_job is job and not self.paused:
                    self._navigation_map.update(**fields)

        job.player.on_log = on_log
        try:
            result = run_rift_navigation(job.player, timeout_seconds=timeout, expected_map_id=map_id,
                                         expected_pid=job.pid, expected_process=job.process,
                                         load_timeout_seconds=min(_LOAD_TIMEOUT, timeout),
                                         context_factory=self._navigation_context_factory(job),
                                         on_ready=mark_map_ready, on_result_wait=job.set_result_wait,
                                         room_departure=read_pause_generation,
                                         prefer_open_circle=isinstance(job.session, RiftChapterTestSession),
                                         on_map_update=on_map_update)
            if (isinstance(result, Mapping) and result.get('map_id') == map_id
                    and isinstance(proof := result.get('departure'), RiftDepartureProof)):
                with job.session.lock:
                    job.departure = proof
                map_result, map_reason = 'departed', proof.reason
                return
            if not isinstance(result, Mapping) or result.get('won') is not True:
                raise RuntimeError('未收到本局胜利确认')
            with job.session.lock:
                job.won = True
                job.terminal_at = time.monotonic()
            map_result = 'won'
            on_log('服务器已确认本局胜利，等待返回冒险大厅')
        except RiftBattleLost as exc:
            with job.session.lock:
                job.terminal_at = time.monotonic()
            map_result, map_reason = 'lost', str(exc)
            on_log(str(exc))
        except PlaybackStopped:
            if not job.player.stop_event.is_set():
                job.error = '导航提前停止'
        except Exception as exc:
            if not job.player.stop_event.is_set():
                job.load_timed_out = isinstance(exc, RiftMapLoadTimeout) and not job.ready.is_set()
                job.room_unreachable = isinstance(exc, (NoCompleteRoute, OffMeshStart))
                job.error = str(exc).strip() or '未知导航错误'
                map_result, map_reason = 'error', job.error
        finally:
            with self._navigation_lock:
                accepting_map_updates = False
                if self._map_job is job:
                    phase = {'won': '服务器已确认本局胜利', 'lost': '服务器已判定本局失败',
                             'departed': '本局撤离导航结束', 'error': '本局导航失败', 'stopped': '导航已停止'}[map_result]
                    self._navigation_map.update(active=False, phase=phase, result=map_result,
                                                **({'reason': map_reason} if map_reason else {}))

    def _navigation_context_factory(self, job):
        return None

    def _cancel_navigation(self):
        with self._navigation_lock:
            job = self._navigation
            if self.navigation_active:
                job.player.stop()
            return job

    def _cancel_stale_navigation(self):
        job = self._navigation
        if job is not None:
            with job.session.lock:
                if (job.session is not self.session or (self._target(job.session) is not job.target
                        and not self._wait_bound_result(job.session, job.session.clock()))):
                    self._cancel_navigation()

    def _wait_bound_result(self, session, now):
        job = self._navigation
        returned_at = session.battle_returned_at
        return (job is not None and job.session is session and job.target is session.joined_room is session.target
                and self.navigation_active and job.waiting_for_result.is_set() and session.battle_return_pending
                and session.phase == 'idle' and returned_at is not None and 0 <= now - returned_at < _RESULT_RETURN_GRACE
                and not self.stop_event.is_set() and not job.player.stop_event.is_set() and job.process.is_running())

    def _can_select_room(self):
        return self._room_recovery is None and not self.navigation_active

    def _retire_finished_visit(self):
        return True

    def _advance_without_room_list(self):
        session = self.session
        if not isinstance(session, RiftChapterTestSession):
            return False
        messages = []
        with self.lifecycle_lock, self.pause_lock, session.lock:
            bridge = self.bridge
            if (self.session is not session or not session.running or self.paused
                    or self.stop_event.is_set() or self.closed.is_set()
                    or bridge.receiver is not session or bridge.session is None
                    or bridge.connection_lost is True or (bridge.after_restart and not bridge.natural_login_seen)
                    or session.phase not in ('idle', 'restoring_team') or session.pending is not None
                    or session.battle_return_pending or session.test_visit is not None
                    or self._room_recovery is not None or self.navigation_active
                    or not session.test_quota_exhausted or not self._retire_finished_visit()):
                return False
            while not self.stop_event.is_set() and session.test_quota_exhausted:
                messages.extend(self._complete_test_stage(session, '未测', '挑战次数已用完'))
        for message in messages:
            self._cleanup_message(message)
        return self.stop_event.is_set()

    def _complete_test_stage(self, session, outcome, reason):
        session.test_wait_deadline = None
        message = session.complete_test_stage(outcome, reason)
        if session.test_stage is not None:
            return (message,)
        self.stop_without_return()
        session.status = session.test_progress
        return message, session.status

    def _next_room_request(self, now):
        session = self.session
        if not isinstance(session, RiftChapterTestSession):
            return super()._next_room_request(now)
        with self.lifecycle_lock, self.pause_lock, session.lock:
            if (self.session is not session or not session.running or self.paused
                    or self.stop_event.is_set() or self.closed.is_set()):
                return None
            if session.pending is not None or session.phase not in ('idle', 'restoring_team'):
                return session.next_request(now)
            if not self._can_select_room() or session.battle_return_pending:
                self._wait_for_test_stage(session, now, '等待上局返厅和后台资源释放')
                return None
            visit = session.test_visit
            if visit is not None:
                if not session.test_returned:
                    self._wait_for_test_stage(session, now, '等待本关返厅确认')
                    return None
                job = self._navigation
                if job is not None and (job.session is not session or job.target is not visit):
                    job = None
                if job is not None and job.won:
                    outcome, reason = '成功', '已确认胜利并返回大厅'
                elif session.test_started:
                    outcome = '失败'
                    reason = '已返回大厅，未确认本局胜利'
                    if job is not None:
                        if job.departure is not None:
                            reason = job.departure.reason
                        elif job.terminal_at is not None:
                            reason = '服务器已判定本局失败'
                        elif job.error:
                            reason = job.error
                else:
                    outcome, reason = '未测', '已返回大厅，未确认本局战斗开始'
            else:
                if not session.test_data_ready:
                    self._wait_for_test_stage(session, now, '等待最新房间列表、战力和挑战次数')
                    return None
                session.test_wait_deadline = None
                request = session.next_request(now)
                if session.test_unavailable is None:
                    return request
                outcome, reason = '未测', session.test_unavailable
            messages = self._complete_test_stage(session, outcome, reason)
        for message in messages:
            self._cleanup_message(message)
        return None

    def _wait_for_test_stage(self, session, now, reason):
        if session.test_wait_deadline is None:
            session.test_wait_deadline = now + _RECONNECT_TIMEOUT
        if now >= session.test_wait_deadline:
            self._stop_room_recovery(f'{session.test_stage_name} · 本章测试等待超时：{reason}')
        else:
            session.status = reason

    @property
    def settlement_pending(self):
        if self.navigation_active:
            return None
        return self._settlement_gate or None

    def _hold_settlement(self):
        if not self.settlement_guards:
            return False
        session = self.session
        with session.lock:
            if session.battle_returned_at is None:
                self._settlement_gate = None
                return False
            if (self._settlement_gate is False or not session.running or session.phase != 'idle'
                    or session.battle_return_pending or self.stop_event.is_set() or self.closed.is_set()):
                return False
            if self._settlement_gate is None:
                self._settlement_gate = object()
            session.status = '等待工作流全局模块处理结算页面'
            return True

    def finish_settlement(self, token, *, now):
        session = self.session
        with session.lock:
            returned_at = session.battle_returned_at
            if (token is None or token is not self.settlement_pending or returned_at is None
                    or self.stop_event.is_set()):
                return
            self._settlement_gate = False
            if session.quota_wait_started is not None:
                session.quota_wait_started = now
            elapsed = max(0, now - returned_at)
            if self._room_recovery is not None:
                self._room_recovery.deadline += elapsed
            if self._room_refresh_deadline is not None:
                self._room_refresh_deadline += elapsed

    def _begin_room_recovery(self, generation, *, keep_battle=False):
        session, bridge = self.session, self.bridge
        lobby = self.recovery.lobby
        if (lobby is None or bridge.pid != lobby.pid or bridge.session is None
                or bridge.master_socket is None or session.target is None or self.stop_event.is_set()):
            return False
        now = session.clock()
        posted = self._join_posted
        posted_at = posted[1] if posted is not None and posted[0] is session.target else None
        close_after = None
        if keep_battle:
            close_after = session.entered_at + _LOAD_TIMEOUT if session.entered_at is not None else now
        self._room_recovery = _RoomRecovery(
            session.target, lobby, bridge.session, self._master_connection(), generation,
            max(now, close_after if close_after is not None else now) + _RECONNECT_TIMEOUT,
            close_after, posted_at, session.pending is not None and session.pending[0] in JOIN_REQUESTS,
            keep_battle=keep_battle, battle_ready=keep_battle and session.battle_loaded)
        session.running = True
        session.status = ('冒险频道连接切换，继续检查本局战斗' if keep_battle
                          else '本房间进房或载入未完成，正在确认大厅状态后换房')
        return True

    def _master_connection(self):
        socket = self.bridge.master_socket
        return socket, self.bridge.socket_tokens.get(socket)

    def _defer_rpg_idle(self):
        recovery = self._room_recovery
        return recovery is not None and recovery.keep_battle

    def _unconfirmed_request(self):
        session = self.session
        with self.bridge.lock, session.lock:
            if (session.phase == 'uncertain' and session.pending is not None
                    and session.pending[0] in JOIN_REQUESTS
                    and session.join_checks == JOIN_CHECKS
                    and self._begin_room_recovery(self.bridge.rpg_generation)):
                return
        super()._unconfirmed_request()

    def _recover_unconfirmed_battle(self, now):
        session = self.session
        with self.bridge.lock, session.lock:
            posted = self._join_posted
            if (self.paused or not session.running or not session.join_ack_missing or session.entered_at is None
                    or now - session.entered_at < self.stall_seconds
                    or posted is None or posted[0] is not session.target):
                return
            self._begin_room_recovery(self.bridge.rpg_generation)

    def _recover_confirmed_launch_failure(self, now):
        bridge, session = self.bridge, self.session
        with bridge.lock, session.lock:
            target, posted = self._target(session), self._join_posted
            if (self.paused or target is None or posted is None or posted[0] is not target
                    or session.battle_loaded or bridge.pid is None or now - self._last_failed_launch_probe < 1):
                return
            transport = bridge.pid, bridge.session, bridge.rpg_generation, self._master_connection()
            self._last_failed_launch_probe = now
        try:
            pid = self.battle_exit.find_battle(transport[0])
            if pid is None:
                return
            battle = psutil.Process(pid)
            if battle.create_time() < posted[1] or not failed_battle_launch(battle, target['roomId']):
                return
        except (BattleProcessPending, psutil.Error):
            return
        with bridge.lock, session.lock:
            if (self.bridge is bridge and self.session is session and self._target(session) is target
                    and self._join_posted is posted and not self.paused and not session.battle_loaded
                    and self._room_recovery is None
                    and transport == (bridge.pid, bridge.session, bridge.rpg_generation, self._master_connection())
                    and self._begin_room_recovery(bridge.rpg_generation)):
                recovery = self._room_recovery
                recovery.battle, recovery.battle_pid, recovery.failed_launch = battle, pid, True

    def _battle_recovery_desktop(self):
        return self.recovery.desktop

    def _recover_network(self, reason):
        if self._room_recovery is None:
            super()._recover_network(reason)

    def _battle_disconnected(self, now):
        if self._room_recovery is not None:
            return True
        session = self.session
        with session.lock:
            job, process = self._navigation, self.battle_exit.process
            if (job is not None and (job.won or job.terminal_at is not None) and job.session is session and process is not None
                    and process.pid == job.pid and job.target is session.joined_room is session.target):
                self.battle_disconnects = 0
                return False  # A finished client closes its battle connection before exiting.
            if (session.phase == 'occupied' and session.joined_room is not None
                    and session.joined_room is session.target and not session.join_ack_missing
                    and not session.battle_loaded and not session.ended):
                return False  # The loading watchdog owns this failed room.
        return super()._battle_disconnected(now)

    def _unconfirmed_battle_launch(self, battle_pid):
        self._stop_room_recovery('本局 Unity 启动结果未确认，未换房')

    def _recover_battle_loading(self, now, battle_pid, *, timeout):
        session = self.session
        with session.lock:
            target = self._target(session)
            job = self._navigation
            bound = (job is not None and job.session is session and job.target is target and job.pid == battle_pid)
            if (target is not None and not bound
                    and (battle_pid is not None or session.battle_start_target is target)):
                # A server-confirmed launch can still produce a Unity process after a team leave.
                deadline = session.entered_at + min(_LAUNCH_TIMEOUT, session.room_stay_seconds(target))
                if now >= deadline:
                    self._unconfirmed_battle_launch(battle_pid)
                elif battle_pid is not None:
                    session.status = '等待确认本局 Unity 房间与初始化回执'
                else:
                    session.status = '服务器已确认本局开战，等待 Unity 启动后再处理房间'
                return None
            if target is not None and bound and not job.load_timed_out:
                return None  # Navigation applies its own map-load timeout after binding the process.
            return super()._recover_battle_loading(now, battle_pid, timeout=timeout)

    def _battle_ready_to_return(self, session, battle_pid=None):
        if session.reused_room:
            return False  # The lobby receipts cannot distinguish visits to this room ID.
        if super()._battle_ready_to_return(session, battle_pid):
            return True
        job = self._navigation
        # The result in Unity and the lobby's return state are independent.
        # The reward report can still arrive after the winning battle exits.
        return (session.returned and session.battle_loaded and job is not None and job.won
                and job.session is session and job.target is session.joined_room is session.target
                and battle_pid in (None, job.pid))

    def _terminal_return_job(self, session):
        job = self._navigation
        if (session.reused_room and session.phase == 'occupied' and session.pending is None
                and job is not None and job.session is session
                and job.target is session.joined_room is session.target and job.terminal_at is not None):
            return job
        return None

    def _finish_battle_return(self, now):
        session = self.session
        timed_out = None
        with self.pause_lock, session.lock:
            if self._wait_bound_result(session, now):
                return True
            job = self._terminal_return_job(session)
            if job is not None:
                session.battle_process_seen = True
                if job.process.is_running():
                    if self.paused or now - job.terminal_at < _NATIVE_RETURN_TIMEOUT:
                        session.status = '本局 Unity 已确认结束，等待战斗端自行退出'
                        return True
                    timed_out = job
        if timed_out is not None:
            with self.lifecycle_lock, self.pause_lock:
                with session.lock:
                    if (self.session is not session or self._terminal_return_job(session) is not timed_out
                            or self.stop_event.is_set() or self.paused
                            or now - timed_out.terminal_at < _NATIVE_RETURN_TIMEOUT
                            or not timed_out.process.is_running()):
                        return True
                self._stop_room_recovery('本局 Unity 已确认结束，但战斗端未自行退出')
            return True
        return super()._finish_battle_return(now)

    def _stop_room_recovery(self, reason):
        self._room_recovery = self._room_refresh_deadline = None
        self._terminal_status = reason + '，自动进房已停止'
        self.stop_without_return(abandon=True)
        self.session.status = self._terminal_status
        self._cleanup_message(self._terminal_status)

    def _on_rpg_disconnect(self, bridge, reason):
        session = self.session
        with session.lock:
            recovery = self._room_recovery
            if (bridge is self.bridge and recovery is not None and recovery.keep_battle
                    and session.running and session.joined_room is recovery.target):
                return
            if bridge is self.bridge and recovery is None and session.running:
                posted = self._join_posted
                job = self._navigation
                target = session.target
                confirmed_room = (session.joined_room is target and not session.join_ack_missing
                                  or session.battle_start_target is target)
                matching_job = job is not None and job.session is session and job.target is target
                returning = session.phase == 'idle' and session.battle_return_pending
                just_returned = (session.phase == 'idle' and session.pending is None
                                 and session.battle_returned_at is not None and matching_job and job.won)
                owned_battle = (target is not None and posted is not None and posted[0] is target
                                and (just_returned or confirmed_room
                                     and (session.phase in ('occupied', 'exiting') or returning)))
                if owned_battle:
                    if self._begin_room_recovery(bridge.rpg_generation - 1, keep_battle=True):
                        recovery = self._room_recovery
                        if session.battle_start_target is target and session.phase == 'occupied':
                            session.joined_room = target
                            session.pending = None
                            session.join_ack_missing = False
                        if matching_job:
                            recovery.battle_pid = job.pid
                            recovery.battle_ready |= job.ready.is_set()
                        known = (self.battle_exit.close_process or self.battle_exit.process
                                 or self.battle_exit.background.process)
                        if known is not None and recovery.battle_pid in (None, known.pid):
                            recovery.battle_pid, recovery.battle = known.pid, known
                        return  # The lobby stream can close while this Unity battle is loading or running.
                elif (session.pending is not None and session.pending[0] in JOIN_REQUESTS
                      or session.join_ack_missing and posted is not None and posted[0] is target):
                    self._begin_room_recovery(bridge.rpg_generation - 1)
            session.invalidate(reason, preserve_account=True)
            if bridge is self.bridge and self._room_recovery is not None:
                # A different stream cannot acknowledge the old join.
                session.pending = None
                session.running = True

    def _expire_room_recovery(self, recovery):
        self._stop_room_recovery(recovery.detail or '换房前未收到冒险频道的空闲确认')

    def _recover_room(self, now):
        recovery = self._room_recovery
        session, bridge = self.session, self.bridge
        self._sync_pause()
        if self.stop_event.is_set() or self.closed.is_set():
            return
        if self.paused:
            return
        if (not session.running or bridge.session is not recovery.transport
                or bridge.pid != recovery.lobby.pid or not recovery.lobby.is_running()
                or self._master_connection() != recovery.master):
            self._stop_room_recovery('原大厅或账号连接已变化，无法安全继续换房')
            return
        with session.lock:
            if recovery.keep_battle and recovery.battle_ready and session.entered_at is not None:
                recovery.deadline = max(recovery.deadline,
                                        session.entered_at + session.room_stay_seconds(recovery.target)
                                        + _RECONNECT_TIMEOUT)
        same_channel = bridge.rpg_generation == recovery.rpg_generation
        expired = now >= recovery.deadline
        with session.lock:
            if (same_channel and not bridge.connection_lost and not recovery.failed_launch
                    and session.joined_room is recovery.target and not session.join_ack_missing):
                self._room_recovery = None
                return  # The sole pending join received a late success.
            late_refusal = (same_channel and not bridge.connection_lost and recovery.awaiting_join_result
                            and not recovery.failed_launch and session.target is recovery.target
                            and session.phase == 'idle' and session.pending is None
                            and recovery.target['roomId'] in session.rejected)
        if expired and (not late_refusal or recovery.battle is not None or recovery.close_after is not None):
            self._expire_room_recovery(recovery)
            return
        try:
            battle_pid = self.battle_exit.find_battle(recovery.lobby.pid)
        except BattleProcessPending:
            if not expired:
                raise
            self._expire_room_recovery(recovery)
            return
        if battle_pid is not None:
            if expired:
                self._expire_room_recovery(recovery)
                return
            if recovery.posted_at is None:
                recovery.detail = '旧战斗端仍在运行，尚未确认它属于所选房间'
                session.status = recovery.detail
                return
            try:
                if recovery.battle_pid is not None and recovery.battle_pid != battle_pid:
                    recovery.detail = '战斗端身份已变化，无法安全关闭旧进程'
                    return
                if recovery.battle is None:
                    recovery.battle = psutil.Process(battle_pid)
                    recovery.battle_pid = battle_pid
                battle = recovery.battle
                created_at = battle.create_time()
                if not battle.is_running() or created_at < recovery.posted_at:
                    recovery.detail = '旧战斗端仍在运行，进程启动时间与本次进房记录不符'
                    return
                job = self._navigation
                if (recovery.keep_battle and job is not None and job.session is session
                        and job.target is recovery.target and job.pid == battle_pid and job.ready.is_set()):
                    recovery.battle_ready = True
                if (not recovery.battle_ready and not recovery.failed_launch
                        and (recovery.close_after is None or now >= recovery.close_after)
                        and now - recovery.last_launch_probe >= 1):
                    recovery.last_launch_probe = now
                    if failed_battle_launch(battle, recovery.target['roomId']):
                        if recovery.close_after is None:
                            recovery.close_after = now + max(0, _LOAD_TIMEOUT - (time.time() - recovery.posted_at))
                        recovery.failed_launch = now >= recovery.close_after
                if not recovery.failed_launch:
                    if recovery.keep_battle and self._continue_recovery_battle(now, recovery, battle_pid):
                        return
                    recovery.detail = '战斗端仍在运行，尚未确认本局可以换房'
                    session.status = recovery.detail
                    return
                self._cancel_navigation()
                if self.navigation_active:
                    return
                status = self._recover_rift_battle_return(recovery.lobby.pid, now, battle)
                if status:
                    recovery.detail = status + '；旧战斗端仍在运行'
                    session.status = status
            except psutil.NoSuchProcess:
                pass
            return
        if recovery.battle is not None and recovery.battle.is_running():
            return  # A temporary gap in process discovery does not confirm exit.
        if recovery.battle is None and recovery.close_after is not None and now < recovery.close_after:
            return  # The acknowledged room may still launch its battle process.
        self._cancel_navigation()
        if self.navigation_active or self.battle_exit.close() is False:
            if expired:
                self._expire_room_recovery(recovery)
            return
        with bridge.lock, session.lock:
            same_channel = bridge.rpg_generation == recovery.rpg_generation
            fresh_idle = (not same_channel and bridge.rpg_socket is not None
                          and bridge.rpg_idle_generation == bridge.rpg_generation)
            if recovery.keep_battle:
                if session.phase == 'exiting':
                    session.confirm_exit_process()
                else:
                    session.confirm_battle_process_end()
                if recovery.battle_ready:
                    recovery.deadline = now + _RECONNECT_TIMEOUT
                recovery.keep_battle = False
                if fresh_idle:
                    session._accept_rpg_idle()
            refused = (same_channel and recovery.awaiting_join_result and not recovery.failed_launch
                       and session.target is recovery.target and session.pending is None)
            acknowledged_exit = (same_channel and recovery.failed_launch and session.pending is None
                                 and session.joined_room is recovery.target and not session.join_ack_missing)
            still_refused = refused and session.phase == 'idle' and recovery.target['roomId'] in session.rejected
            if (not bridge.connection_lost and (not expired or still_refused)
                    and (acknowledged_exit or session.phase == 'idle' and (refused or fresh_idle))
                    and self._master_connection() == recovery.master):
                job = self._navigation
                if job is None or job.session is not session or job.target is not recovery.target or not job.won:
                    session.skipped_rooms.add(session.room_key(recovery.target))
                if isinstance(session, RiftChapterTestSession) and recovery.awaiting_join_result and not refused:
                    session.record_test_visit(recovery.target)
                session._ready_for_next_room()
                session.rooms.clear()
                session.rooms_ready = False
                session.guild = None
                session.join_sync_pending = True
                session.status = '已确认返回大厅，正在刷新房间和挑战次数'
                self.last_master = self.last_rooms = -1000.0
                self._room_refresh_deadline = now + _RECONNECT_TIMEOUT
                self._room_recovery = None
                return
            missing_rpg = not same_channel and bridge.rpg_socket is None
            need_profile = session.player is None or session.guild is None
            recovery.detail = '旧战斗端已不在运行，仍未收到冒险频道的空闲确认'
            session.status = '正在等待冒险频道确认已回到大厅，再继续换房'
        if expired:
            self._expire_room_recovery(recovery)
            return
        if self._hold_settlement():
            return
        if missing_rpg:
            if need_profile:
                if now - self.last_master >= 2:
                    self.last_master = now
                    self._send('master', 'getClientRpgUserInfo', [])
                    self._send('master', 'getTeamInfo', [])
            else:
                bridge.enter_adventure(self.activity_stop)

    def _recover_rift_battle_return(self, lobby_pid, now, battle):
        return self.battle_exit.recover_stuck_return(
            lobby_pid, self.stop_event, now, self._battle_recovery_desktop(), expected_process=battle)

    def _continue_recovery_battle(self, now, recovery, battle_pid):
        session = self.session
        if session.phase == 'exiting' and session.joined_room is recovery.target:
            self._advance_exit(now)
            return True
        if session.joined_room is recovery.target and (
                session.reused_room or session.battle_return_pending or self._battle_ready_to_return(session, battle_pid)):
            if self._finish_battle_return(now):
                return True
        if self._target(session) is not recovery.target:
            return False
        self._advance_battle_navigation(now, battle_pid)
        with session.lock:
            if self._target(session) is recovery.target:
                if session.battle_loaded and session.entered_at is not None:
                    recovery.battle_ready = True
                    session.status = '本局战斗已就绪，完成后再恢复冒险频道'
                else:
                    recovery.detail = '本局战斗仍未确认载入完成，无法安全换房'
                    session.status = '冒险频道连接切换，继续等待本局战斗载入'
        return True

    def tick(self, now):
        self._cancel_stale_navigation()
        try:
            if self._hold_settlement():
                return
            if self._room_recovery is None:
                self._recover_confirmed_launch_failure(now)
            if self._room_recovery is None:
                self._recover_unconfirmed_battle(now)
            if self._room_recovery is not None:
                self._recover_room(now)
                return
            with self.session.lock:
                awaiting_native_exit = self._terminal_return_job(self.session) is not None
            if awaiting_native_exit and self._finish_battle_return(now):
                return
            if self._room_refresh_deadline is not None:
                session = self.session
                with session.lock:
                    if not session.join_sync_pending and session.player is not None and session.guild is not None:
                        self._room_refresh_deadline = None
                    elif not self.paused and now >= self._room_refresh_deadline:
                        self._stop_room_recovery('换房前刷新房间或挑战次数超时')
                        return
            super().tick(now)
        finally:
            self._cancel_stale_navigation()
            status = self.session.status
            if status != self._last_room_status:
                self._last_room_status = status
                self._record_run_message(status)
            if self.stop_event.is_set() and status != '已停止' and not self._terminal_status:
                self._terminal_status = status
                self._cleanup_message(status)
            job = self._navigation
            if (job is not None and job.session is self.session and self.session.battle_returned_at is not None
                    and not self.navigation_active and not job.won and not job.return_reported):
                job.return_reported = True
                reason = (job.departure.reason if job.departure is not None else
                          '服务器已判定本局失败' if job.terminal_at is not None else
                          job.error or '未读取到本局胜利确认')
                self._cleanup_message(job.label_log(f'战斗端已返回大厅。{reason}。'))

    def _send(self, role, name, params):
        if role == 'battle':
            if self._return_process() is None:
                self._stop_room_recovery('本局 Unity 房间归属未确认，未退出战斗')
                return None
            self._cancel_navigation()
        if role != 'rpg' or name not in JOIN_REQUESTS:
            return super()._send(role, name, params)

        session, bridge = self.session, self.bridge
        with self.pause_lock, session.lock:
            target = session.target
            if target is None or params != [target['roomId'], '']:
                key = None
            else:
                key = session.room_key(target)
            pause_generation = self.pause_generation
            counts = self._unsent_joins

        try:
            result = super()._send(role, name, params)
        except NativeSendNotSent:
            if key is not None:
                with self.pause_lock, session.lock:
                    if (self.session is session and self.bridge is bridge and session.running
                            and session.phase == 'idle' and session.pending is None
                            and session.target is target and session.room_key(target) == key
                            and pause_generation == self.pause_generation and not self.activity_stop.is_set()):
                        counts[key] = counts.get(key, 0) + 1
                        if counts[key] >= 3:
                            session._exclude_target()
                            counts.pop(key)
                            session.target = None
                            session.status = '本房间连续 3 次未发送进房请求，正在匹配下一间房'
            raise
        with session.lock:
            counts.pop(key, None)
        return result

    def _before_join_post(self, target):
        self._join_posted = target, time.time()

    def set_paused(self, paused):
        with self.pause_lock:
            paused_at = self.pause_started
            resumed_at = time.monotonic() if paused_at is not None and not paused else None
            super().set_paused(paused)
            if resumed_at is not None:
                session = self.session
                with session.lock:
                    if isinstance(session, RiftChapterTestSession) and session.test_wait_deadline is not None:
                        session.test_wait_deadline += resumed_at - paused_at
                    job = self._terminal_return_job(session)
                    if job is not None:
                        job.terminal_at += max(0, resumed_at - max(paused_at, job.terminal_at))
        with self._navigation_lock:
            if self.navigation_active:
                player = self._navigation.player
                if not player.stop_event.is_set():
                    (player.pause if self.paused else player.resume)()
                    if self.paused and self._map_job is self._navigation:
                        self._navigation_map.update(gap=True)

    def stop(self):
        session = self.session
        if (session.joined_room is None or session.joined_room is not session.target
                or session.join_ack_missing or self._return_process() is None):
            self.stop_without_return(abandon=True)
            return
        super().stop()
        self._cancel_navigation()

    def stop_without_return(self, abandon=False):
        super().stop_without_return(abandon)
        self._cancel_navigation()

    def _release_game_resources(self):
        job = self._cancel_navigation()
        if (job is not None and job.thread is not None and job.thread.is_alive()
                and job.thread is not threading.current_thread()):
            job.thread.join(timeout=2)
        super()._release_game_resources()
        self._record_run_message(self.session.status)
