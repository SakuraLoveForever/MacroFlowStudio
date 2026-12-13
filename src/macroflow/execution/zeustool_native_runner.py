"""Execute compiled autoroutes with one battle session and one game IO owner.

The Python program runs on its caller's thread. Its commands cross a queue to
the controller; navigation checkpoints service that same queue. Lua polling
delays therefore never become the controller's enemy sampling interval.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from math import dist
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Event, Thread, current_thread
from time import monotonic, perf_counter
from types import SimpleNamespace

from .mojin_combat import MojinCombat
from .navigation_minimap import navigation_overlay, navigation_scope
from .ssjj_boost_scheduler import CooldownBoostScheduler, parse_boost_steps
from .ssjj_navigation import RouteBlocked, RouteCombatInterrupted
from .ssjj_red_door import RedDoorConfig, RedDoorRecognizer, match_red_door_config, normalize_red_doors


FORMAT = 'macroflow-native-autoroute-v1'
LIVE_CAPABILITY_GAPS = {
    'get_target': '尚缺 primary 对象筛选、坐标、类型及三类计数的共享快照读取',
    'get_second_target': '尚缺 secondary 对象筛选及共享快照读取',
    'target_begin': '依赖尚未核实的 primary/secondary 缓存坐标',
    'target_count': '依赖尚未核实的三类对象计数，不能用怪物计数代替',
    'target_type': '依赖尚未核实的对象类型枚举与 primary/secondary 缓存',
    'target_dist': '依赖尚未核实的 primary/secondary 缓存坐标',
    'target_detect_pwd': '尚缺箱子密码按键序列的真实读取',
    'get_move_object_count': '尚缺原始 moving-object 统计集合的真实读取',
    'drop_counts': '尚未核实命运眷顾、光辉宝石、传说宝石三类掉落的官方身份映射',
}
METHODS = frozenset('''start shutdown sleep checkpoint position is_running is_dead select_backpack configure_boost boost_ready navigate
path_clear path_add path_start path_stop path_index goto attack_to stop_attack
key_down key_up mouse_down mouse_up key_seq_add key_seq_mouse key_seq_clear
key_seq_cooldown key_seq_ready boss_key_seq_add boss_key_seq_mouse boss_key_seq_clear
boss_key_seq_cooldown boss_key_seq_count force_key_seq force_boss_key_seq
set_auto_attack set_auto_fire set_combat_enabled set_enemy_clear_wait set_enemy_dist
show_aim set_stuck_enabled graph_load graph_goal graph_arrived set_graph_mode
stop_graph_goal has_enemy has_boss is_enemy_clear has_exit get_exit_node get_boss_node
get_target get_second_target target_begin target_count target_type target_dist
target_detect_pwd get_move_object_count drop_counts'''.split())

_SOURCE_ALIASES = {'getPos': 'position', 'getPathIdx': 'path_index', 'clearPath': 'path_clear',
                   'addPoint': 'path_add', 'startPath': 'path_start', 'stopPath': 'path_stop',
                   'loadGraphStr': 'graph_load', 'setGraphGoalNode': 'graph_goal',
                   'graphIsArrived': 'graph_arrived'}


class NativeCapabilityError(RuntimeError):
    """An observed source operation lacks proven native telemetry or execution."""


class _PathChanged(RouteCombatInterrupted):
    pass


@dataclass(frozen=True)
class NativePoint:
    position: tuple
    flag: int = 0
    role: str | None = None

    @property
    def is_gate(self):
        return self.role == 'gate' or self.role is None and self.flag == 6


def native_key(code):
    """Translate Unity/Zeus key codes to the existing Windows-VK input API."""
    code = int(code)
    if 97 <= code <= 122:
        return code - 32
    return {301: 20, 304: 16, 303: 16, 306: 17, 305: 17}.get(code, code)


def load_native_program(path):
    """Load literal metadata and lazy Python definitions, never top-level work."""
    path = Path(path).resolve()
    tree = ast.parse(path.read_text('utf-8-sig'), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            parameters = (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs,
                          *(arg for arg in (node.args.vararg, node.args.kwarg) if arg is not None))
            defaults = (*node.args.defaults, *(value for value in node.args.kw_defaults if value is not None))
            if (node.decorator_list or node.returns is not None or any(arg.annotation is not None for arg in parameters)
                    or any(not isinstance(default, ast.Constant) for default in defaults)):
                raise ValueError('原生跑图函数须为惰性定义，不能含装饰器或求值默认值')
        elif (isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(node.targets[0], ast.Name) and node.targets[0].id.isupper()):
            ast.literal_eval(node.value)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            pass
        else:
            raise ValueError('原生跑图顶层只允许大写字面常量和函数定义')
    declarations = [node for node in tree.body if isinstance(node, ast.Assign) and node.targets[0].id == 'AUTOROUTE']
    if len(declarations) != 1:
        raise ValueError('原生跑图须有唯一 AUTOROUTE 合同')
    metadata = ast.literal_eval(declarations[0].value)
    if (not isinstance(metadata, dict) or metadata.get('format') != FORMAT
            or not isinstance(metadata.get('map_ids'), list) or not metadata['map_ids']
            or any(type(value) is not int or value <= 0 for value in metadata['map_ids'])
            or not any(isinstance(node, ast.FunctionDef) and node.name == 'program' for node in tree.body)):
        raise ValueError('原生跑图合同无效：需要格式、地图与 program(runtime)')
    unknown = set(metadata.get('runtime_calls', ())) - METHODS
    if unknown:
        raise NativeCapabilityError('原生跑图缺少方法：' + ', '.join(sorted(unknown)))
    gaps = set(metadata.get('runtime_calls', ())) & LIVE_CAPABILITY_GAPS.keys()
    if gaps:
        raise NativeCapabilityError(str(path) + '：' + '；'.join(
            f'{name}: {LIVE_CAPABILITY_GAPS[name]}' for name in sorted(gaps)))
    namespace = {'__file__': str(path), '__name__': '__native_autoroute__'}
    exec(compile(tree, str(path), 'exec'), namespace)
    return metadata, namespace['program']


class NativeAutorouteRuntime:
    """Source-visible state; only the controller thread may call the driver."""

    def __init__(self, driver, *, map_ids):
        self.driver, self.map_ids = driver, tuple(map_ids)
        self.points = []
        self.index = 0
        self.path_active = False
        self.generation = 0
        self.running = False
        self.started = False
        self.stopped = False
        self.result = {'settled': False, 'victory': None}
        self.error = None
        self.commands = Queue()
        self.deferred = []
        self.finished = Event()
        self.worker = None
        self._io_revision = 0
        self._heartbeat_revision = None
        self.snapshot = None
        self.normal_actions, self.boss_actions = [], []
        self.normal_cooldown = self.boss_cooldown = 20.
        self.enemy_distance = 18000.
        self.clear_wait = 0.
        self.auto_attack = self.auto_fire = self.combat_enabled = True
        self.show_target = False
        self.stuck_enabled = True
        self.combat_revision = 0
        self.graph = None
        self.graph_enabled = False
        self.goal = None
        self.arrived = False
        self.manual_keys = set()
        self.manual_mouse = set()
        self.fixed_target = None
        self.forced_queue = None

    def __getattr__(self, name):
        if name in METHODS:
            return lambda *args, **kwargs: self.invoke(name, *args, **kwargs)
        raise AttributeError(name)

    def invoke(self, name, *args, **kwargs):
        original_name = name
        if name.startswith('mi_'):
            raw = name[3:]
            name = _SOURCE_ALIASES.get(raw, re.sub(r'(?<!^)(?=[A-Z])', '_', raw).lower())
        if name not in METHODS:
            raise NativeCapabilityError(f'原生跑图缺少操作：{original_name}')
        if name == 'sleep':
            deadline = monotonic() - self._paused_seconds() + max(0, float(args[0])) / 1000
            while monotonic() - self._paused_seconds() < deadline:
                self._check_error()
                self._wait(min(.01, deadline - monotonic() + self._paused_seconds()))
            self._check_error()
            return None
        if self.worker is not None and current_thread() is not self.worker:
            self._check_error()
            receipt = {'ready': Event()}
            self.commands.put((name, args, kwargs, receipt) if kwargs else (name, args, receipt))
            while not receipt['ready'].wait(.01):
                self._check_error()
            if 'error' in receipt:
                raise receipt['error']
            return receipt.get('value')
        return self._execute(name, args, **kwargs)

    def _wait(self, seconds):
        self.finished.wait(max(0, seconds))

    def _paused_seconds(self):
        player = vars(self.driver).get('player')
        if player is None:
            return 0.
        started = player._pause_started_at
        return player._total_pause_seconds + (max(0., perf_counter() - started) if started is not None else 0.)

    def _check_error(self):
        if self.error is not None:
            raise self.error
        player = vars(self.driver).get('player')
        if player is not None:
            from .player.control import PlaybackStopped
            if player.stop_event.is_set():
                raise PlaybackStopped()
            heartbeat = getattr(player, 'on_heartbeat', None)
            if heartbeat is not None and current_thread() is not self.worker and (
                    self.worker is None or self._heartbeat_revision != self._io_revision):
                heartbeat()
                self._heartbeat_revision = self._io_revision

    def _drain(self):
        if self.deferred and not getattr(self.driver, 'in_flight', False):
            pending, self.deferred = self.deferred, []
            for command in pending:
                self.commands.put(command)
        while True:
            try:
                item = self.commands.get_nowait()
            except Empty:
                return
            if len(item) == 4:
                name, args, kwargs, receipt = item
            else:
                name, args, receipt = item
                kwargs = {}
            if receipt.get('retry_at', 0) > monotonic():
                self.commands.put(item)
                return
            if getattr(self.driver, 'in_flight', False) is True and name in (
                    'key_down', 'key_up', 'mouse_down', 'mouse_up', 'force_key_seq', 'force_boss_key_seq'):
                self.deferred.append(item)
                continue
            retry = False
            try:
                receipt['value'] = self._execute(name, args, **kwargs)
            except (RuntimeError, OSError) as exc:
                from tools.ssjj_challenge_battle import ChallengeBattleSettled
                from .ssjj_navigation import RouteActorDead
                from .ssjj_rift_input import ProcessInputFailed
                try:
                    if isinstance(exc, (ChallengeBattleSettled, RouteActorDead, RouteCombatInterrupted, ProcessInputFailed)):
                        raise exc
                    self.driver.session.input_guard()
                    self.driver.release()
                except BaseException as invalid:
                    receipt['error'] = invalid
                else:
                    self.driver.player._log_event(f'原生操作 {name} 等待同局重试：{exc}')
                    receipt['retry_at'] = monotonic() + 1
                    self.commands.put(item)
                    retry = True
            except BaseException as exc:
                receipt['error'] = exc
            finally:
                if not retry:
                    receipt['ready'].set()
            if retry:
                return

    def io_checkpoint(self):
        self.driver.checkpoint(self)
        self._io_revision += 1
        self._drain()
        self.driver.renew_manual(self)

    def _execute(self, name, args, **kwargs):
        if name == 'checkpoint':
            self._check_error()
        elif name == 'start':
            self.started = True
        elif name == 'shutdown':
            self.running = self.path_active = False
            self.stopped = True
            self.generation += 1
        elif name == 'is_running':
            return self.running
        elif name == 'position':
            return tuple(self.driver.position())
        elif name == 'select_backpack':
            return self.driver.select_backpack(*args)
        elif name == 'configure_boost':
            return self.driver.configure_boost(*args, **kwargs)
        elif name == 'boost_ready':
            return self.driver.boost is None or self.driver.boost_cycles > 0
        elif name == 'navigate':
            return self.driver.navigate(*args)
        elif name == 'is_dead':
            return self.driver.is_dead()
        elif name == 'path_clear':
            self.points.clear()
            self.index = 0
            self.path_active = False
            self.running = False
            self.generation += 1
        elif name == 'path_add':
            self.points.append(NativePoint(tuple(float(value) for value in args[:3]),
                int(args[3]) if len(args) > 3 else 0, args[4] if len(args) > 4 else None))
        elif name == 'path_start':
            if not self.points:
                raise ValueError('原生路线没有路点')
            self.index, self.path_active, self.arrived, self.running = 0, True, False, True
            self.generation += 1
        elif name == 'path_stop':
            self.path_active = False
            self.running = False
            self.generation += 1
        elif name == 'stop_graph_goal':
            self.path_active = False
            self.generation += 1
        elif name == 'path_index':
            return self.index
        elif name == 'goto':
            self.points = [NativePoint(tuple(args[:3]))]
            self.index, self.path_active, self.arrived, self.running = 0, True, False, True
            self.generation += 1
        elif name in ('key_down', 'key_up'):
            code, down = native_key(args[0]), name == 'key_down'
            (self.manual_keys.add if down else self.manual_keys.discard)(code)
            self.driver.key(code, down)
        elif name in ('mouse_down', 'mouse_up'):
            code, down = int(args[0]), name == 'mouse_down'
            (self.manual_mouse.add if down else self.manual_mouse.discard)(code)
            self.driver.mouse(code, down)
        elif name == 'attack_to':
            self.path_active = self.running = False
            self.generation += 1
            self.fixed_target = tuple(float(value) for value in args[:3])
        elif name == 'stop_attack':
            self.fixed_target = None
            self.driver.stop_fire()
        elif name in ('key_seq_add', 'boss_key_seq_add', 'key_seq_mouse', 'boss_key_seq_mouse'):
            actions = self.boss_actions if name.startswith('boss_') else self.normal_actions
            key = ('mouse:' + {0: 'left', 1: 'right', 2: 'middle'}[int(args[0])]
                   if name.endswith('_mouse') else native_key(args[0]))
            actions.append((key, float(args[1])))
            self.combat_revision += 1
        elif name in ('key_seq_clear', 'boss_key_seq_clear'):
            (self.boss_actions if name.startswith('boss_') else self.normal_actions).clear()
            self.combat_revision += 1
        elif name in ('key_seq_cooldown', 'boss_key_seq_cooldown'):
            setattr(self, 'boss_cooldown' if name.startswith('boss_') else 'normal_cooldown', float(args[0]) / 1000)
            self.combat_revision += 1
        elif name == 'boss_key_seq_count':
            return len(self.boss_actions)
        elif name == 'key_seq_ready':
            return self.driver.queue_ready(False)
        elif name in ('force_key_seq', 'force_boss_key_seq'):
            self.forced_queue = name == 'force_boss_key_seq'
        elif name in ('set_auto_attack', 'set_auto_fire', 'set_combat_enabled', 'show_aim', 'set_stuck_enabled'):
            if name == 'set_stuck_enabled' and args[0] is False:
                raise NativeCapabilityError('尚未核实禁用 ZeusTool 卡点恢复的原生执行语义')
            attribute = {'set_auto_attack': 'auto_attack', 'set_auto_fire': 'auto_fire',
                         'set_combat_enabled': 'combat_enabled', 'show_aim': 'show_target',
                         'set_stuck_enabled': 'stuck_enabled'}[name]
            setattr(self, attribute, bool(args[0]))
            self.combat_revision += 1
        elif name == 'set_enemy_dist':
            self.enemy_distance = float(args[0])
            self.combat_revision += 1
        elif name == 'set_enemy_clear_wait':
            self.clear_wait = float(args[0])
            self.combat_revision += 1
        elif name == 'graph_load':
            # The offline compiler already decoded and validated this graph.
            self.graph = args[0]
        elif name == 'graph_goal':
            self.goal, self.arrived = args[0], False
            if self.graph_enabled:
                self.driver.graph_goal(self, self.goal)
        elif name == 'graph_arrived':
            return self.arrived
        elif name == 'set_graph_mode':
            self.graph_enabled = bool(args[0])
            self.driver.graph_mode(self, self.graph_enabled)
            if self.graph_enabled and self.goal is not None:
                self.driver.graph_goal(self, self.goal)
        elif name in ('has_enemy', 'has_boss', 'is_enemy_clear', 'has_exit', 'get_exit_node', 'get_boss_node',
                      'get_target', 'get_second_target', 'target_begin', 'target_count', 'target_type',
                      'target_dist', 'target_detect_pwd', 'get_move_object_count', 'drop_counts'):
            return self.driver.query(name, args, self)
        else:
            raise NativeCapabilityError(f'原生跑图操作尚未接入：{name}')

    def controller_tick(self):
        self.io_checkpoint()
        self.snapshot = self.driver.observe()
        if self.snapshot.settled:
            self.result.update(settled=True, victory=getattr(self.snapshot, 'victory', None))
            self.running = self.path_active = False
            return
        if self.path_active and self.index < len(self.points) and self.forced_queue is None and not self.manual_keys and not self.manual_mouse:
            point, generation = self.points[self.index], self.generation
            following = self.points[self.index + 1] if self.index + 1 < len(self.points) else None
            try:
                self.driver.visit(point, following, self)
                if point.is_gate:
                    self.driver.gate(point, following, self)
            except _PathChanged:
                return
            if generation == self.generation:
                self.index += 1
                if self.index >= len(self.points):
                    self.path_active = False
                    self.arrived = self.goal is not None
        self.driver.combat_tick(self)

    def run(self, program, *, source_globals=None):
        def work():
            try:
                self.driver.open(self)
                while not self.finished.is_set():
                    from tools.ssjj_challenge_battle import ChallengeBattleSettled
                    from .ssjj_navigation import RouteActorDead
                    try:
                        self.controller_tick()
                    except ChallengeBattleSettled:
                        observation = self.driver.observe()
                        if observation.settled is not True:
                            raise RuntimeError('同局结算状态在确认结果时发生变化')
                        self.running = self.path_active = False
                        self.result.update(settled=True, victory=observation.victory)
                        self._drain()
                    except RouteActorDead:
                        self.driver.release()
                    self.finished.wait(.01)
            except BaseException as exc:
                self.error = exc
            finally:
                try:
                    self.driver.close()
                except BaseException as exc:
                    if self.error is not None:
                        exc.__cause__ = self.error
                    self.error = exc
                self.finished.set()
                self._drain_failed()

        self.worker = Thread(target=work, name='native-autoroute-battle-io', daemon=True)
        self.worker.start()
        try:
            if source_globals is None:
                program(self)
            else:
                program(self, source_globals=source_globals)
            self._check_error()
            return dict(self.result, path_index=self.index)
        finally:
            self.finished.set()
            self.worker.join()
            self._check_error()

    def _drain_failed(self):
        for command in self.deferred:
            self.commands.put(command)
        self.deferred.clear()
        while True:
            try:
                _name, _args, receipt = self.commands.get_nowait()
            except Empty:
                break
            receipt['error'] = self.error or RuntimeError('原生跑图控制器已停止')
            receipt['ready'].set()


class NativeBattleDriver:
    """Adapt existing verified navigation, progress and swift combat to the owner."""

    def __init__(self, player, metadata, *, room=None):
        self.player, self.metadata = player, metadata
        self.expected_room = room
        self.battle = self.session = self.channel = None
        self.progress = None
        self.combat = None
        self.combat_revision = -1
        self.barrier = None
        self._gate_station = None
        self._active_generation = None
        self._manual_renew_at = 0.
        self.in_flight = False
        self.forced_target = None
        self.last_enemy_seen = None
        self.boost = None
        self.boost_scheduler = None
        self.boost_cycles = 0
        self.boost_pending = None
        self._boost_probe = None
        self._boost_receipt_error = None
        self.boost_loop_seconds = 0
        self._door_recognizer = None

    def open(self, runtime):
        from .memory_plugin import import_plugin
        from .ssjj_challenge_progress import ChallengeProgress
        from tools.ssjj_challenge_battle import ChallengeBattle, _retry_memory_read
        expected_process = None
        if self.expected_room is not None and self.expected_room['channel'] == 'adventure':
            from .ssjj_challenge_actions import native_adventure_process
            expected_process = native_adventure_process(self.player, self.expected_room)
        plugin = import_plugin()
        self._progress_errors = (plugin.GameUnavailable,)

        def read_map():
            with plugin.SSJJReader() as reader:
                return reader.map_id()

        map_id = _retry_memory_read('读取原生跑图地图', read_map, (plugin.GameUnavailable,))
        if map_id not in runtime.map_ids:
            raise RuntimeError(f'原生跑图地图不匹配：当前 {map_id}，要求 {runtime.map_ids}')
        self.battle = ChallengeBattle(player=self.player, map_id=map_id, background_only=True,
                                      expected_process=expected_process)
        self.battle.__enter__()
        self.session = self.battle._active_session()
        self.channel = vars(self.session).get('process_input')
        if self.channel is None:
            raise RuntimeError('原生跑图尚未绑定进程输入通道')
        if map_id == 100001 and self.expected_room is not None and self.expected_room['channel'] == 'adventure':
            from .ssjj_room_catalog import adventure_difficulty_label, adventure_difficulty_selection
            difficulty, multiple = adventure_difficulty_selection(
                self.expected_room['mode'], self.expected_room['difficulty'], self.expected_room.get('multiple_id', 1))
            label = adventure_difficulty_label(self.expected_room['mode'], difficulty, multiple)
            self.player._log_event(
                f'工业1进图档位：请求 {label}（difficulty={difficulty}, multiple={multiple}）；'
                '实际 未核实（现有进图数据未提供难度与倍率，建房回执不是局内证据）。')
        self.channel.enable_combat()
        self.channel.continuous_turns = True
        self.session.native_single_owner = True
        self.session.deadline = float('inf')
        self.session.combat_room = self.session.map_room
        self.progress = ChallengeProgress(self.session.reader, map_id, self.session.map_room)
        self.runtime = runtime
        self.session.native_observe_frame = self.observe_frame

    def observe_frame(self, frame):
        if any(enemy.feet is not None and dist(frame[5], enemy.feet) < self.runtime.enemy_distance
               for enemy in frame[4]):
            self.last_enemy_seen = monotonic()

    def close(self):
        try:
            try:
                if self.boost is not None:
                    self.boost.cancel_actions()
            finally:
                if self.combat is not None:
                    self.combat.cancel_actions()
        finally:
            if self.battle is not None:
                self.battle.__exit__(None, None, None)

    def checkpoint(self, runtime):
        from tools.ssjj_challenge_battle import _session_checkpoint
        if self.session is None:
            return
        _session_checkpoint(self.session, release=self.release)
        self._read_progress(lambda: self.progress.sample(self.session.map_room))

    def _read_progress(self, read):
        from tools.ssjj_challenge_battle import _retry_memory_read

        def sample():
            self.session.active()
            observation = read()
            self.session.active()
            return observation

        return _retry_memory_read('读取挑战进度', sample, self._progress_errors)

    def _check(self):
        self.runtime.io_checkpoint()
        return (self.runtime.stopped or self.runtime.finished.is_set() or bool(self.runtime.deferred)
                or self.combat_revision != self.runtime.combat_revision or self._active_generation is not None
                and self.runtime.generation != self._active_generation)

    def observe(self):
        from types import SimpleNamespace
        from tools.ssjj_challenge_battle import ChallengeBattleSettled
        try:
            self.session.active()
        except ChallengeBattleSettled:
            victory = self.session.reader.read_rift_outcome()
            # active() checks the bound process, map and all room pointers before
            # reporting settlement. Check them again after the result read.
            try:
                self.session.active()
            except ChallengeBattleSettled:
                return SimpleNamespace(settled=True, victory=victory)
            raise RuntimeError('同局结算状态在读取胜负时发生变化')
        return SimpleNamespace(settled=False)

    def position(self):
        return self.session._player_snapshot().position

    def select_backpack(self, slot):
        return self.channel.select_backpack(slot)

    def _read_weapon_cooldowns(self):
        session = getattr(self, 'session', None)
        reader = getattr(session, 'reader', None)
        if reader is None:
            return None
        try:
            from .memory_plugin import import_plugin
            mod = import_plugin()
            fn = getattr(mod, 'read_weapon_cooldowns', None)
            if not callable(fn):
                return None
            return fn(reader)
        except Exception:
            return None

    def _read_scene_doors(self, near_position=None):
        session = getattr(self, 'session', None)
        reader = getattr(session, 'reader', None)
        if reader is None:
            return None
        try:
            from .memory_plugin import import_plugin
            mod = import_plugin()
            fn = getattr(mod, 'read_scene_doors', None)
            if not callable(fn):
                return None
            result = fn(reader, near_position)
            if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], tuple):
                if result[0] != session.map_id:
                    return None
                return result
        except Exception:
            pass
        return None

    def _door_tracker(self):
        tracker = vars(self).get('_door_recognizer')
        if tracker is None or tracker.progress is not self.progress:
            tracker = RedDoorRecognizer(self.progress, read_doors=self._read_scene_doors)
            self._door_recognizer = tracker
        return tracker

    def configure_boost(self, keys, key_interval_ms, loop_interval_seconds, *, cooldown_driven=True):
        from .autoroute_actions import boost_actions
        actions = boost_actions(keys + '1' if ''.join(keys.split()) else '', key_interval_ms)
        if type(loop_interval_seconds) is not int or loop_interval_seconds < 0:
            raise ValueError('整套加成循环间隔须为不小于0的整数秒')
        self._boost_probe = None
        self.boost_loop_seconds = loop_interval_seconds
        if self.boost is not None:
            self.boost.cancel_actions()
        self.boost = MojinCombat(log=self.player._log_event, normal_actions=actions) if actions else None
        self.boost_scheduler = (
            CooldownBoostScheduler(
                keys,
                key_interval_ms,
                loop_interval_seconds,
                cooldown_driven=cooldown_driven,
                read_cooldowns=self._read_weapon_cooldowns,
                log=self.player._log_event,
            )
            if actions else None
        )
        self.boost_cycles = 0
        self._combat(self.runtime).actions_blocked = False

    def tick_boost(self, now):
        from .mojin_combat import _sequence
        from types import SimpleNamespace
        if self.boost is None:
            return
        combat = self._combat(self.runtime)
        target = SimpleNamespace(identity=-3, boss=False)
        scheduler = vars(self).get('boost_scheduler')
        if not self.boost.actions_active and scheduler is not None:
            steps = scheduler.ready_steps(now, fallback_ready_at=self.boost._ready_at[0])
            if not steps:
                combat.actions_blocked = False
                return
            if len(steps) < len(scheduler.steps):
                from .autoroute_actions import boost_actions
                selective = ''.join(step.key for step in steps)
                self.boost._actions = (_sequence(boost_actions(selective, scheduler.key_interval_ms)), ())
            else:
                from .autoroute_actions import boost_actions
                cleaned = ''.join(scheduler.keys.split())
                full_keys = cleaned + '1' if cleaned else ''
                self.boost._actions = (_sequence(boost_actions(full_keys, scheduler.key_interval_ms)), ())
            self.boost._ready_at[0] = -float('inf')
        due = self.boost.actions_active or self.boost.actions_ready(target, now)
        if due and not combat.actions_blocked:
            combat.cancel_actions()
        combat.actions_blocked = due
        if self.boost_pending is not None:
            if self.boost_pending == 0:
                self.send_boost_action(self.boost._action_key, True)
                return
            try:
                state = self.channel.queued_key_status(self.boost_pending)
            except OSError as exc:
                self._report_boost_wait(exc)
                return
            self._boost_receipt_error = None
            if state in ('queued', 'in-flight'):
                return
            if state in ('cancelled', 'expired'):
                self.send_boost_action(self.boost._action_key, True)
                return
            if state != 'applied':
                from .ssjj_rift_input import ProcessInputFailed
                raise ProcessInputFailed(f'加成按键尚未确认由游戏消费：{state}')
            self.boost_pending = None
        active_before = self.boost.actions_active
        active = self.boost.tick_actions(target, now, self.send_boost_action, timed_release=False)
        if active_before and not active:
            self.boost_cycles += 1
            if scheduler is not None:
                self.boost._ready_at[0] = scheduler.on_cycle_complete(now)
            else:
                self.boost._ready_at[0] = now + self.boost_loop_seconds
        combat.actions_blocked = active

    def _observe_boost_key(self, key):
        """Pair two existing combo boundaries. Candidate evidence never authorizes a key."""
        from .ssjj_boost_scheduler import WeaponCooldownSnapshot, slot_skill_remaining_ms
        previous, self._boost_probe = self._boost_probe, None
        if self.boost_pending is not None:  # expired/cancelled attempt, not an applied press
            previous = None
        letter = chr(key).lower() if isinstance(key, int) and 65 <= key <= 90 else None
        if previous is None and not letter:
            return
        frame = self._read_weapon_cooldowns()
        if not isinstance(frame, WeaponCooldownSnapshot) or frame.map_id != self.session.map_id:
            return
        slot = frame.current_slot
        weapon = (frame.weapon_slots or {}).get(slot)
        if weapon is None or weapon.slot != slot or weapon.weapon_id <= 0:
            return
        if letter:
            self._boost_probe = (letter, frame)
        if previous is None:
            return
        name, before = previous
        if (before.map_id != frame.map_id or before.current_slot != slot
                or before.weapon_slots[slot].weapon_id != weapon.weapon_id
                or frame.client_time <= before.client_time):
            return
        label = f'技能冷却：{slot}槽 装备{weapon.weapon_id} {name.upper()}'
        remaining = slot_skill_remaining_ms(frame, slot, key=name)
        if remaining is not None:
            self.player._log_event(f'{label} 剩余 {remaining} ms')
            return
        # Global skills include character effects. Record a unique edge for diagnosis only.
        def indexed(sample):
            result = {}
            for skill in sample.skills:
                identity = skill.kind, skill.skill_type, skill.skill_id
                result[identity] = skill if identity not in result else None
            return result

        old = indexed(before)
        changes = [(identity, skill.current_cd_ms) for identity, skill in indexed(frame).items()
                   if skill and old.get(identity) and old[identity].current_cd_ms == 0
                   and skill.current_cd_ms > 0]
        if len(changes) == 1:
            identity, remaining = changes[0]
            self.player._log_event(f'{label} 候选 {identity} 剩余 {remaining} ms（未确认归属）')

    def send_boost_action(self, key, down):
        if down:
            self._observe_boost_key(key)
            self.boost_pending = 0
            try:
                self.boost_pending = self.channel.queue_key(key)
            except OSError as exc:
                self._report_boost_wait(exc)
        elif self.boost_pending is not None:
            if self.channel.cancel_queued_key(self.boost_pending) != 'in-flight':
                self.boost_pending = None

    def _report_boost_wait(self, error):
        reason = str(error)
        if self._boost_receipt_error != reason:
            self.player._log_event(f'加成按键等待消费回执：{reason}')
            self._boost_receipt_error = reason

    def is_dead(self):
        return self.session._player_snapshot().dead

    def key(self, code, down):
        self.channel.key(code, down)

    def mouse(self, code, down):
        if code != 0:
            raise NativeCapabilityError(f'当前进程输入尚未核实鼠标按钮 {code}')
        if down:
            self.channel.combat(fire=True)
        else:
            self.channel.release_combat()

    def stop_fire(self):
        self.channel.release_combat()

    def release(self):
        if self.channel is not None:
            self.channel.release()

    def renew_manual(self, runtime):
        if self.channel is None or monotonic() < self._manual_renew_at:
            return
        self._manual_renew_at = monotonic() + .05
        self.tick_boost(monotonic())
        for key in runtime.manual_keys:
            self.channel.key(key, True)
        for button in runtime.manual_mouse:
            self.mouse(button, True)
        if self.combat is not None and self.combat._action_key is not None and monotonic() < self.combat._action_until:
            self.send_action(self.combat._action_key, True)

    def _combat(self, runtime):
        if self.combat_revision != runtime.combat_revision:
            from .mojin_combat import _sequence
            actions = (_sequence(runtime.normal_actions), _sequence(runtime.boss_actions))
            if self.combat is None:
                self.combat = MojinCombat(log=self.player._log_event)
            elif self.combat._actions != actions:
                self.combat.cancel_actions()
            self.combat._actions = actions
            self.combat._cooldowns = (runtime.normal_cooldown, runtime.boss_cooldown)
            self.combat.travel_distance = self.combat.station_distance = runtime.enemy_distance
            self.combat.clear_wait = runtime.clear_wait
            self.combat.auto_attack, self.combat.auto_fire = runtime.auto_attack, runtime.auto_fire
            self.combat.show_aim = runtime.show_target
            self.combat_revision = runtime.combat_revision
            self.session.native_combat = self.combat
            self.session.native_send_action = self.send_action
        return self.combat

    def send_action(self, key, down):
        if isinstance(key, str) and key.startswith('mouse:'):
            aim_inputs = vars(self.session).get('native_aim_inputs')
            if key == 'mouse:left' and not down and aim_inputs is not None and aim_inputs.held:
                return
            self.mouse({'left': 0, 'right': 1, 'middle': 2}[key[6:]], down)
        else:
            self.key(key, down)

    def queue_ready(self, boss):
        combat = self._combat(self.runtime)
        return not combat.actions_active and monotonic() >= combat._ready_at[bool(boss)]

    @navigation_scope()
    def navigate(self, action):
        from copy import copy
        from functools import partial
        from .motion_geometry import navigation_arrived
        from .ssjj_handpicked_network import build_handpicked_network, plan_handpicked_route
        from .ssjj_navigation import NAVIGATION_CORRIDOR_TOLERANCE, NAVIGATION_ENGAGE_DISTANCE
        from .ssjj_navigation_planner import navigation_source_graph
        from .ssjj_navigation_slots import ROUTE_SLOT_1
        from .ssjj_node_route import NodeRoute
        from tools.ssjj_mojin_actions import _navigation_points
        from tools.ssjj_challenge_battle import (ChallengeBattleSettled, _CursorUnlocked, _MapTargetChanged,
                                                _StationDisplaced, _aim)
        from .ssjj_navigation import RouteActorDead

        if action['map_id'] != self.session.map_id:
            raise ValueError('小地图导航地图与当前房间不一致')
        target, waypoints = _navigation_points(action, start=self.session.player().position if not action.get('target') else None,
                                               checkpoint=self._check)
        if any(key.startswith('numbered_') for key in action):
            raise ValueError('自定义导航请使用小地图节点，不使用编号路线属性')
        use_source = (action.get('route_slot', ROUTE_SLOT_1) == ROUTE_SLOT_1
                      and not action.get('custom_route', False) and not action.get('network_nodes'))
        handpicked = None
        node_route = None
        if 'node_target' in action or not action.get('target'):
            node_route = NodeRoute.from_action(action, use_source=use_source)
            handpicked = node_route.plan
        elif nodes := action.get('network_nodes'):
            handpicked = partial(plan_handpicked_route, build_handpicked_network(action['map_id'], nodes, self._check))
        algorithm = action.get('algorithm', 'dijkstra')
        engage = action.get('engage_distance', NAVIGATION_ENGAGE_DISTANCE) if action.get('attack_on_route', True) else None
        aim_distance = action.get('engage_distance', NAVIGATION_ENGAGE_DISTANCE)
        target_point = action.get('target_point', 'feet')
        self._active_generation = self.runtime.generation
        self._combat(self.runtime)
        result = {'arrived': False, 'target': target}
        try:
            # 复用已绑定的地图/角色/输入；规划和遇怪接战仍在原IO线程内。
            with navigation_source_graph(use_source, handpicked=handpicked):
                goals = (*waypoints, target)
                while True:
                    try:
                        self.session.deadline = float('inf')
                        from .ssjj_navigation_planner import GraphPath
                        points = GraphPath([self.session.player().position])
                        points.gate_segments = ()
                        points.door_configs = {}
                        pending_arrivals = []
                        for goal in goals:
                            if self._check():
                                raise _PathChanged
                            planned = copy(node_route) if node_route is not None else None
                            with navigation_source_graph(use_source, handpicked=planned.plan if planned else handpicked):
                                leg = self.battle._plan_bound_leg(points[-1], goal, self._check, algorithm=algorithm)
                            if planned is not None:
                                node_route.sequence_entry = planned.sequence_entry
                            offset = len(points) - 1
                            points.extend(leg[1:])
                            points.gate_segments += tuple((offset + door, offset + following)
                                                          for door, following in getattr(leg, 'gate_segments', ()))
                            if leg_doors := getattr(leg, 'door_configs', None):
                                points.door_configs.update(leg_doors)
                            points.terminal = getattr(leg, 'terminal', False)
                            points.door_at_end = getattr(leg, 'door_at_end', False)
                            pending_arrivals.append((goal, planned))
                            if points.terminal:
                                target = goal
                                break

                        def confirm_arrivals(sample, index):
                            while pending_arrivals:
                                goal, planned = pending_arrivals[0]
                                door_radius = (action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE)
                                               if goal in door_nodes else None)
                                arrived = (navigation_arrived(sample.position, goal, algorithm=algorithm)
                                           if door_radius is None else dist(sample.position[:2], goal[:2]) < door_radius)
                                if (not sample.on_ground
                                        or not arrived):
                                    break
                                if planned is not None:
                                    if door_radius is None:
                                        planned.confirm_arrival(goal, sample.position)
                                    else:
                                        planned.confirm_arrival(goal, sample.position, arrival_radius=door_radius)
                                    node_route.confirmed_entry = planned.confirmed_entry
                                elif abs(sample.position[2] - goal[2]) > 25:
                                    break
                                pending_arrivals.pop(0)
                            return sample, index

                        required = tuple(goal for goal, _ in pending_arrivals)
                        if node_route is None and action.get('red_doors'):
                            from .ssjj_node_route import _attach_free_red_doors
                            from .ssjj_red_door import validate_red_door
                            attached, gates, at_end, configs = _attach_free_red_doors(
                                points, points.gate_segments, points.door_at_end,
                                [validate_red_door(door) for door in action['red_doors']])
                            terminal = points.terminal
                            points = GraphPath(attached)
                            points.terminal = terminal
                            points.gate_segments, points.door_at_end = tuple(gates), at_end
                            points.door_configs = configs
                        configs = points.door_configs
                        door_nodes = {points[door] for door, _ in points.gate_segments
                                      if not (configs.get(points[door]) and configs[points[door]].mode == 'skip')}
                        if points.door_at_end and not (configs.get(points[-1]) and configs[points[-1]].mode == 'skip'):
                            door_nodes.add(points[-1])
                        overlay = navigation_overlay()
                        overlay.plan(SimpleNamespace(map_id=self.session.map_id, points=points,
                            gate_segments=points.gate_segments, door_at_end=points.door_at_end,
                            door_configs=points.door_configs),
                            None, entire_route=True)
                        if len(points) > 1:
                            self._walk_navigation_points(points, action, engage, aim_distance, target_point, algorithm,
                                                         on_progress=confirm_arrivals, required_points=required)
                        actor = self.session.player()
                        confirm_arrivals(actor, len(points) - 1)
                        if pending_arrivals:
                            raise RuntimeError('尚未确认经过所选小地图节点及其楼层')
                        result.update(arrived=True, position=actor.position)
                        result['target'] = target
                        self.player._log_event(f'已到达自定义导航目标：{target}')
                        # Recorded flag 5 ends travel, then the original program
                        # keeps combat alive until this same battle settles.
                        terminal = getattr(points, 'terminal', False)
                        if not terminal and (not action.get('target') or not action.get('attack_at_goal', True)):
                            break
                        goals = (target,)
                        # The accepted door range is not the ordinary node radius.
                        # Keep the observed same-floor arrival as the combat station.
                        station = actor.position if target in door_nodes else target
                        _aim(self.session, checkpoint=self._check, station=station,
                             aim_distance=aim_distance, target_point=target_point, station_algorithm=algorithm,
                             use_weapon_skill=action.get('use_weapon_skill', False))
                    except RouteActorDead:
                        # 与现有 navigate_and_fight 一致，在同局等待复活后重新回点。
                        navigation_overlay().discontinuity()
                        navigation_overlay().replanning()
                        self.battle._wait_for_respawn(self.session)
                    except (_MapTargetChanged, _StationDisplaced, _CursorUnlocked):
                        navigation_overlay().discontinuity()
                        navigation_overlay().replanning()
                        self.battle._wait_for_navigation_pose(self.session)
        except ChallengeBattleSettled:
            observation = self.observe()
            self.runtime.result.update(settled=True, victory=observation.victory)
        self.runtime.result['navigation'] = result
        return result

    def _walk_navigation_points(self, points, action, engage, aim_distance, target_point, algorithm,
                                *, on_progress=None, required_points=()):
        from .ssjj_navigation import NAVIGATION_CORRIDOR_TOLERANCE
        door_configs = getattr(points, 'door_configs', {}) or {}
        if not door_configs and action.get('red_doors'):
            raw_doors = normalize_red_doors(action['red_doors'])
        else:
            raw_doors = ()

        def _config_for(pos):
            cfg = door_configs.get(tuple(pos))
            if cfg is None and raw_doors:
                cfg = match_red_door_config(pos, raw_doors)
            return cfg

        default_delay = float(action.get('red_door_no_mob_delay_seconds') or 0.0)
        cursor = 0
        after_gate = False
        for door, following in getattr(points, 'gate_segments', ()):
            cfg = _config_for(points[door])
            if cfg is not None and cfg.mode == 'skip':
                overlay = navigation_overlay()
                if overlay is not None:
                    overlay.gate_state(points[door], 'skipped', config=cfg.to_dict())
                continue
            if door > cursor:
                self._arm_gate(NativePoint(points[door], 6))
                self._walk_navigation_span(points[cursor:door + 1], action, engage, aim_distance, target_point, algorithm,
                                           after_gate=after_gate, arrival_radius=action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE),
                                           on_progress=on_progress, required_points=required_points)
            gate_kwargs = {'engage_distance': engage or 0, 'target_point': target_point,
                           'arrival_radius': action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE)}
            if cfg is not None:
                gate_kwargs['door_config'] = cfg
            if default_delay > 0:
                gate_kwargs['no_mob_attack_delay_seconds'] = default_delay
            self.gate(NativePoint(points[door], 6), NativePoint(points[following]), self.runtime, **gate_kwargs)
            cursor = door
            after_gate = True
        if cursor < len(points) - 1:
            end_cfg = _config_for(points[-1]) if getattr(points, 'door_at_end', False) else None
            stop_at_end_door = bool(getattr(points, 'door_at_end', False) and not (end_cfg and end_cfg.mode == 'skip'))
            if stop_at_end_door:
                self._arm_gate(NativePoint(points[-1], 6))
            elif end_cfg and end_cfg.mode == 'skip':
                overlay = navigation_overlay()
                if overlay is not None:
                    overlay.gate_state(points[-1], 'skipped', config=end_cfg.to_dict())
            self._walk_navigation_span(points[cursor:], action, engage, aim_distance, target_point, algorithm,
                                       after_gate=after_gate,
                                       arrival_radius=action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE) if stop_at_end_door else None,
                                       on_progress=on_progress, required_points=required_points)
            if stop_at_end_door and end_cfg is not None and end_cfg.aim_target is not None:
                self.gate(NativePoint(points[-1], 6), None, self.runtime,
                          door_config=end_cfg, engage_distance=engage or 0, target_point=target_point,
                           no_mob_attack_delay_seconds=default_delay,
                           arrival_radius=action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE))

    def _walk_navigation_span(self, points, action, engage, aim_distance, target_point, algorithm,
                              *, after_gate=False, arrival_radius=None, on_progress=None, required_points=()):
        from .ssjj_navigation import Route, NAVIGATION_CORRIDOR_TOLERANCE
        from tools.ssjj_challenge_battle import _route_input, follow_combat_route
        options = {}
        if after_gate:
            from .ssjj_navigation_planner import navigation_query, _checked_leg

            if self._check():
                raise _PathChanged
            self.session.active()
            actor = self.session.player()
            if not actor.on_ground or abs(actor.position[2] - points[0][2]) > 25:
                raise RuntimeError('门后角色尚未确认在原门同层落地')
            if dist(actor.position[:2], points[0][:2]) >= action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE):
                following = points[1]
                with navigation_query(self.session.map_id, self._check) as query:
                    prefix = _checked_leg(query, self.session.map_id, actor.position, following, algorithm=algorithm)
                self.session.active()
                if self._check():
                    raise _PathChanged
                tail = points[2:]
                points = list(prefix)
                if points[-1] != following:
                    points.append(following)
                points.extend(tail)
            # The completed door or sampled live origin is an anchor, not a
            # mandatory target to revisit after combat.
            options['start_index'] = 1
        # Native running stops at its existing arrival range, never by precision pulses.
        options['terminal_arrival_radius'] = (arrival_radius if arrival_radius is not None
                                              else 35 if algorithm == 'dijkstra' else 50)
        with _route_input(self.session) as inputs:
            self.in_flight = True
            try:
                follow_combat_route(inputs, Route(self.session.map_id, points, allow_long_segments=True),
                    session=self.session, checkpoint=self._check, engage_distance=engage, on_progress=on_progress,
                    moving_combat=True,
                    aim_distance=aim_distance, target_point=target_point, strict_path=True,
                    continuous_walk=True, follow_corners_in_motion=True, advance_past_corners=True,
                    pace_steep_descents=False,
                    required_indices={index for index, point in enumerate(points) if point in required_points},
                    corridor_tolerance=action.get('corridor_tolerance', NAVIGATION_CORRIDOR_TOLERANCE),
                    planar_arrival=True, planar_arrival_algorithm=algorithm, align_initial_pitch=True, **options)
            finally:
                self.in_flight = False

    def visit(self, point, following, runtime):
        from .ssjj_navigation import Route
        from tools.ssjj_challenge_battle import _route_input, follow_combat_route
        if point.flag not in (0, 5, 6):
            raise NativeCapabilityError(f'尚未核实路径标记 {point.flag} 的完整执行语义')
        if point.role not in (None, 'walk', 'gate', 'finish'):
            raise NativeCapabilityError(f'路径节点角色无效：{point.role}')
        self._active_generation = runtime.generation
        if point.is_gate:
            self._arm_gate(point)
        actor = self.session.player()
        self._combat(runtime)
        # These are authored recorded coordinates, not a request to invent a
        # new mesh path. A confirmed gate unlocks the next authored segment;
        # live grounding, turn feedback, progress and arrival still govern it.
        points = [actor.position, point.position]
        if self._check():
            raise _PathChanged
        if dist(actor.position, point.position) > 1:
            def progress(sample, index):
                if self._check():
                    raise _PathChanged
                return sample, index
            with _route_input(self.session) as inputs:
                self.in_flight = True
                try:
                    follow_combat_route(inputs, Route(self.session.map_id, points, allow_long_segments=True),
                        session=self.session, on_progress=progress, checkpoint=self._check,
                        start_index=1,
                        engage_distance=runtime.enemy_distance if runtime.combat_enabled else None,
                        moving_combat=True, terminal_arrival_radius=50,
                        aim_distance=runtime.enemy_distance, strict_path=True, planar_arrival=True, align_initial_pitch=True)
                except _PathChanged as changed:
                    pending = getattr(changed, 'pending_turn', None)
                    if pending is not None and self.channel.turn_cancelled is not True:
                        from tools.ssjj_challenge_battle import _aim
                        _aim(self.session, navigation_turn=pending, checkpoint=lambda: True)
                    raise
                except RouteBlocked:
                    # The shared combat wrapper reports its deliberate handoff
                    # as RouteBlocked. A source command restarts this same
                    # authored target; genuine walking failures still escape.
                    if self._check():
                        raise _PathChanged from None
                    raise
                finally:
                    self.in_flight = False
            runtime._drain()
        actor = self.session.player()
        if dist(actor.position[:2], point.position[:2]) > 50 or abs(actor.position[2] - point.position[2]) > 25:
            raise RuntimeError(f'原生路线尚未确认到点 #{runtime.index + 1}：{actor.position}')
        self.player._log_event(f'原生跑图到点 #{runtime.index + 1}：{tuple(round(v, 2) for v in actor.position)}')

    def _arm_gate(self, point):
        station = self.session.map_room, point.position
        if self._gate_station != station or self.barrier is None:
            self.barrier = self._read_progress(lambda: self._door_tracker().arm(accept_current_active=True))
            self._gate_station = station
            self.player._log_event(f'原生门 phase=approach station={point.position} barrier={self.barrier}')

    def gate(
        self,
        point,
        following,
        runtime,
        *,
        door_config: RedDoorConfig | None = None,
        no_mob_attack_delay_seconds: float = 0.0,
        engage_distance=None,
        target_point='feet',
        arrival_radius=50,
    ):
        from tools.ssjj_challenge_battle import _aim
        from .ssjj_navigation import valid_navigation_distance
        if not valid_navigation_distance(arrival_radius):
            raise ValueError('红门到达范围必须大于零')
        if door_config is not None and door_config.mode == 'skip':
            overlay = navigation_overlay()
            if overlay is not None:
                overlay.gate_state(point.position, 'skipped', config=door_config.to_dict())
            self.player._log_event(f'红门 {door_config.label or point.position} 已设置为忽略并直接通过。')
            return
        if following is None and not (door_config and door_config.aim_target):
            raise RuntimeError('开门点缺少门后路点')
        actor = self.session.player()
        horizontal = dist(actor.position[:2], point.position[:2])
        height = abs(actor.position[2] - point.position[2])
        if not actor.on_ground or horizontal >= arrival_radius or height > 25:
            raise RuntimeError(
                f'尚未确认当前门口站位：实际 {tuple(round(value, 2) for value in actor.position)}，'
                f'门口 {point.position}，水平距离 {horizontal:.1f}，高度差 {height:.1f}，'
                f'已落地 {actor.on_ground}')
        overlay = navigation_overlay()
        cfg_dict = door_config.to_dict() if door_config is not None else None
        gate = overlay.gate(point.position, actor, config=cfg_dict) if overlay is not None else None
        number = gate.number if gate is not None else runtime.index + 1
        xyz = ', '.join(f'{value:.2f}' for value in actor.position)
        self.player._log_event(f'红门 {number}：门口停步，坐标 ({xyz})；原因：等待本局红门击破确认。')
        self._arm_gate(point)
        tracker = self._door_tracker()
        timeout_sec = door_config.timeout_seconds if door_config is not None else 120.0
        deadline = monotonic() + timeout_sec
        # Legacy compiled paths use the runtime radius; navigation supplies its
        # own radius, including zero when explicitly disabling encounters.
        radius = runtime.enemy_distance if engage_distance is None else engage_distance
        next_log = 0.
        last_phase = None
        last_overlay_state = None
        decision = 'wait'
        attacking_now = False

        def check():
            nonlocal next_log, last_phase, last_overlay_state, decision
            if self._check():
                return True
            now = monotonic()
            if now >= deadline:
                raise TimeoutError(f'红门 {number} 尚未确认本局可攻击和击破事件')
            counts = self._read_gate_enemies(radius, target_point)
            obs = self._read_progress(lambda: tracker.observe(
                self.session.map_room,
                mobs=counts.mobs,
                bosses=counts.bosses,
                config=door_config,
                attacking_now=attacking_now,
            ))
            decision = tracker.decide_action(
                door_config,
                obs,
                default_no_mob_delay=no_mob_attack_delay_seconds,
            )
            broken = decision == 'pass'
            if overlay is not None and (obs.state, obs.hp_ratio) != last_overlay_state:
                overlay.gate_state(point.position, obs.state, hp_ratio=obs.hp_ratio, config=cfg_dict)
                last_overlay_state = (obs.state, obs.hp_ratio)
            phase = ('broken' if broken else decision)
            signature = phase, obs.state, obs.wave
            if signature != last_phase or now >= next_log:
                self.player._log_event(f'原生门 phase={phase} station={point.position} '
                    f'door={obs.state} seq={obs.sequence} wave={obs.wave} '
                    f'mobs={counts.mobs} bosses={counts.bosses}')
                last_phase, next_log = signature, now + 5
            return broken

        aim_point = (
            door_config.aim_target if door_config and door_config.aim_target is not None else
            (*door_config.position[:2], door_config.position[2] + door_config.aim_z_offset)
            if door_config is not None and dist(door_config.position[:2], point.position[:2]) > 8.0 else
            (*following.position[:2], following.position[2] + (door_config.aim_z_offset if door_config else 35))
        )
        use_skill = bool(door_config and door_config.use_weapon_skill)
        while not check():
            if decision == 'attack_door':
                attacking_now = True
                self.in_flight = True
                try:
                    _aim(self.session, target_point='feet', fixed_target=aim_point,
                          use_weapon_skill=use_skill, checkpoint=lambda: check() or decision != 'attack_door')
                finally:
                    attacking_now = False
                    self.in_flight = False
                runtime._drain()
            elif decision == 'clear_mobs':
                self.in_flight = True
                try:
                    _aim(self.session, target_point=target_point, engage_distance=radius, aim_distance=radius,
                         checkpoint=lambda: check() or decision != 'clear_mobs')
                finally:
                    self.in_flight = False
                runtime._drain()
            else:
                self.runtime.finished.wait(.01)
        if self._check():
            raise _PathChanged
        self.barrier = self._gate_station = None
        if overlay is not None:
            overlay.gate_cleared(point.position)
        self.player._log_event(f'原生跑图红门 {number}：已确认同局击破，后续仍须确认门后到点')

    def combat_tick(self, runtime):
        from tools.ssjj_challenge_battle import _aim
        self._active_generation = runtime.generation
        self._combat(runtime)
        if runtime.stopped or not runtime.started:
            return
        if runtime.forced_queue is not None:
            from types import SimpleNamespace
            boss = runtime.forced_queue
            if self.forced_target is None:
                self.combat._ready_at[boss] = -float('inf')
                self.forced_target = SimpleNamespace(identity=-2, boss=boss)
            if not self.combat.tick_actions(self.forced_target, monotonic(), self.send_action, timed_release=False):
                runtime.forced_queue = self.forced_target = None
            return
        if runtime.fixed_target is not None:
            target = runtime.fixed_target
            self.in_flight = True
            try:
                _aim(self.session, fixed_target=target,
                     checkpoint=lambda: self._check() or runtime.fixed_target != target or runtime.path_active)
            finally:
                self.in_flight = False
            runtime._drain()
        elif runtime.combat_enabled:
            actor = self.session.player()
            observation = self.session.nearby_frame(actor.position, runtime.enemy_distance)
            if observation is not None and (runtime.auto_attack or runtime.auto_fire or
                                            runtime.normal_actions or runtime.boss_actions):
                self.in_flight = True
                try:
                    _aim(self.session, engage_distance=runtime.enemy_distance, aim_distance=runtime.enemy_distance,
                         initial_frame=observation.frame, initial_sampled_at=observation.sampled_at,
                         checkpoint=lambda: self._check() or runtime.path_active or not runtime.combat_enabled)
                finally:
                    self.in_flight = False
                runtime._drain()

    def _read_gate_enemies(self, radius, target_point):
        """Count only fresh living targets in the action's actor-centred radius."""
        from tools.ssjj_challenge_battle import _retry_memory_read, AIM_LEASE
        from .ssjj_navigation import navigation_enemy_near

        def read():
            self.session.active()
            started = perf_counter()
            frame = self.session.aim_frame(target_point, include_actor_position=True)
            self.session.active()
            if perf_counter() - started >= AIM_LEASE:
                raise self.session.pve.SnapshotChanged('门前接战快照已过期')
            nearby = [enemy for enemy in frame[4]
                      if not getattr(enemy, 'dead', False)
                      and navigation_enemy_near(frame[5], enemy, radius, include_boss=True)]
            return SimpleNamespace(mobs=sum(not enemy.boss for enemy in nearby),
                                   bosses=sum(bool(enemy.boss) for enemy in nearby))

        return _retry_memory_read('读取门前范围内怪物', read, (self.session.pve.SnapshotChanged,))

    def _read_enemy_counts(self):
        from tools.ssjj_challenge_battle import _retry_memory_read

        def read():
            self.session.active()
            fresh = self.session.pve.read_enemy_counts(self.session.reader)
            self.session.active()
            return fresh

        counts = _retry_memory_read('读取怪物计数', read, (self.session.pve.SnapshotChanged,))
        if counts.map_id != self.session.map_id:
            raise RuntimeError('目标计数地图已变化')
        return counts

    def query(self, name, args, runtime):
        if name in ('get_exit_node', 'get_boss_node'):
            if runtime.graph is None:
                raise ValueError('尚未加载原生路网')
            return runtime.graph.get('exitNode' if name == 'get_exit_node' else 'bossNode', -1)
        if name in ('has_enemy', 'has_boss', 'is_enemy_clear'):
            counts = self._read_enemy_counts()
            if name == 'is_enemy_clear':
                # The source API measures time since an in-range enemy was
                # last observed; its argument is seconds, not a count limit.
                if counts.mobs or counts.bosses:
                    map_id, enemies = self.session.pve.read_enemies(self.session.reader, include_feet=True)
                    if map_id != self.session.map_id:
                        raise RuntimeError('目标计数地图已变化')
                    position = self.position()
                    if any(enemy.feet is not None and dist(position, enemy.feet) < runtime.enemy_distance for enemy in enemies):
                        self.last_enemy_seen = monotonic()
                return self.last_enemy_seen is None or monotonic() - self.last_enemy_seen >= (int(args[0]) if args else 0)
            return counts.mobs > 0 if name == 'has_enemy' else counts.bosses > 0
        if name == 'has_exit':
            from .ssjj_rift_catalog import DRAGON_MAP_IDS
            read = self.session.reader.read_dragon_rift_exits if self.session.map_id in DRAGON_MAP_IDS else self.session.reader.read_rift_exits
            map_id, exits = read()
            if map_id != self.session.map_id:
                raise RuntimeError('撤离点地图已变化')
            if len(exits) > 1:
                raise NativeCapabilityError('已读取多个撤离标记，尚未核实 ZeusTool 的单目标选择顺序')
            if exits:
                self.last_exit = tuple(exits[0])
            return (bool(exits), *getattr(self, 'last_exit', (None, None, None)))
        raise NativeCapabilityError(f'缺少已核实的实时读取能力：{name}')

    def graph_goal(self, runtime, goal):
        if runtime.graph is None:
            raise ValueError('请先加载原生路网')
        from .ssjj_node_route import NodeRoute
        nodes = {row['id']: tuple(row[key] for key in 'xyz') for row in runtime.graph['nodes']}
        if any(edge['act'] for edge in runtime.graph['edges']):
            raise NativeCapabilityError('原生路网含尚未核实的动作边，拒绝跳过动作')
        route = NodeRoute.source((nodes, runtime.graph['edges']), goal, algorithm='astar')
        from .ssjj_navigation_planner import navigation_query
        with navigation_query(self.session.map_id, self._check) as query:
            points = route.plan(self.session.map_id, self.position(), nodes[goal], query)
        runtime.points = [NativePoint(point) for point in points[1:]]
        runtime.index, runtime.path_active = 0, bool(runtime.points)
        runtime.arrived = not runtime.points
        runtime.generation += 1

    def graph_mode(self, runtime, enabled):
        if not enabled:
            runtime.path_active = False
            runtime.generation += 1


def navigate_bound_gates(player, battle, action):
    """Reuse an already bound battle for door-aware navigation, without IO workers."""
    from .ssjj_challenge_progress import ChallengeProgress
    from .ssjj_navigation import NAVIGATION_ENGAGE_DISTANCE

    session = battle._active_session()
    driver = NativeBattleDriver(player, {})
    driver.battle, driver.session = battle, session
    driver.channel = vars(session).get('process_input')
    driver._progress_errors = tuple(session.transient_errors)
    driver.progress = ChallengeProgress(session.reader, session.map_id, session.map_room)
    runtime = driver.runtime = NativeAutorouteRuntime(driver, map_ids=(session.map_id,))
    runtime.enemy_distance = action.get('engage_distance', NAVIGATION_ENGAGE_DISTANCE)
    names = ('deadline', 'combat_room', 'native_combat', 'native_send_action')
    old = {name: vars(session)[name] for name in names if name in vars(session)}
    session.combat_room = session.map_room
    try:
        return driver.navigate(action)
    finally:
        if driver.combat is not None:
            driver.combat.cancel_actions()
        for name in names:
            if name in old:
                setattr(session, name, old[name])
            else:
                vars(session).pop(name, None)


def run_native_autoroute(path, player, *, source_globals=None, room=None):
    metadata, program = load_native_program(path)
    player._stop_mojin_aim()
    expected_room = room
    entry_pending = room is not None
    from .player.control import (PlaybackStopped, GuardJumpRequest, AdvanceToNextWorkflowStep,
        EndCurrentScriptRequest, EndCurrentScriptRepeatRequest, JumpToCurrentScriptLastAction, WorkflowStepTimedOut)
    while True:
        player.wait_while_paused()
        if player.stop_event.is_set():
            raise PlaybackStopped()
        try:
            if entry_pending:
                from .ssjj_challenge_actions import CREATE_AND_JOIN_ROOM, run_challenge_action
                from .ssjj_input_hooks import battle_pids
                if not battle_pids():
                    if player.stop_event.is_set():
                        raise PlaybackStopped()
                    # Consume only an actual attempt, before sending: an ambiguous
                    # failure must not blindly create a second room on retry.
                    entry_pending = False
                    from .adventure_bridge import NativeSendNotSent
                    try:
                        run_challenge_action(player, {**expected_room, 'type': CREATE_AND_JOIN_ROOM})
                    except NativeSendNotSent:
                        if expected_room['channel'] == 'adventure':
                            entry_pending = True
                        raise
                else:
                    if (expected_room['channel'] == 'adventure'
                            and player._created_challenge_battle is None):
                        raise RuntimeError('检测到未确认的战斗端，等待旧战斗端退出后进入所选房间')
                    player._log_event('已检测到战斗端，核对已确认的关卡与难度后再复用。')
            if expected_room is not None and expected_room['channel'] == 'adventure':
                from .ssjj_challenge_actions import native_adventure_process
                if player._created_challenge_battle is None:
                    raise RuntimeError('建房请求已尝试，但尚未取得所选房间确认；等待恢复，不重复建房')
                native_adventure_process(player, expected_room)
            entry_pending = False
            runtime = NativeAutorouteRuntime(NativeBattleDriver(player, metadata, room=expected_room), map_ids=metadata['map_ids'])
            return runtime.run(program, source_globals=source_globals)
        except (PlaybackStopped, GuardJumpRequest, AdvanceToNextWorkflowStep, EndCurrentScriptRequest,
                EndCurrentScriptRepeatRequest, JumpToCurrentScriptLastAction, WorkflowStepTimedOut):
            raise
        except Exception as exc:
            for note in getattr(exc, '__notes__', ()):
                player._log_event(note)
            locations = []
            frame = exc.__traceback__
            while frame is not None:
                code = frame.tb_frame.f_code
                locations.append(f'{Path(code.co_filename).name}:{frame.tb_lineno}({code.co_name})')
                frame = frame.tb_next
            player._log_event('原生跑图故障调用链：' + ' -> '.join(locations))
            player._log_event(f'原生跑图等待恢复：{type(exc).__name__}：{exc}')
            from .adventure_background_guard import BattleGuardCleanupPending
            if isinstance(exc, BattleGuardCleanupPending):
                # Keep the exact retirement started by close alive. No new IO
                # owner may bind until its native detach callback has completed.
                while not exc.retirement.wait(timeout=.1):
                    player.wait_while_paused()
                    if player.stop_event.wait(.1):
                        raise PlaybackStopped() from exc
            player.wait_while_paused()
            if player.stop_event.is_set():
                raise PlaybackStopped() from exc
            restart = player.on_restart_workflow_request if vars(player).get('_workflow_context') is True else None
            if restart is not None and restart({
                    'type': 'restart_workflow', 'restart_workflow_target_row': 1,
                    'restart_workflow_restore_repeats': True, 'plugin_failure_replay': True,
                    'trigger_module': '原生跑图', 'trigger_reason': str(exc)}) is True:
                raise PlaybackStopped() from exc
            # The old runtime has closed its sole IO owner. Rebind an existing
            # valid round; room creation above is never blindly repeated here.
            if player.stop_event.wait(1):
                raise PlaybackStopped() from exc
