"""Python business logic in a disposable process; input stays in the player."""
from __future__ import annotations

import contextlib
from importlib.machinery import SourcelessFileLoader
import multiprocessing
import os
from pathlib import Path
import sys
import time
from traceback import extract_tb
from types import CodeType

from macroflow.core.python_source import prepare_python_source
from macroflow.core.storage import resolve_path
from macroflow.services.library import ScriptReferences

from .ssjj_navigation import NAVIGATION_CORRIDOR_TOLERANCE, NAVIGATION_ENGAGE_DISTANCE


class ScriptContext:
    def __init__(self, connection, directory: Path):
        self._connection = connection
        self._directory = directory
        self._script_references = ScriptReferences()

    def _call(self, method, **kwargs):
        self._connection.send((method, kwargs))
        ok, result = self._connection.recv()
        if not ok:
            raise RuntimeError(result)
        return result

    def action(self, action: str | dict, **fields):
        """Run an editor action by type and fields, or pass its saved dictionary."""
        if isinstance(action, str):
            if "type" in fields:
                raise TypeError("请只在第一个参数指定动作类型，不要重复传入 type。")
            action = {"type": action, **fields}
        elif not isinstance(action, dict):
            raise TypeError("第一个参数必须是动作类型字符串或动作字典。")
        elif fields:
            raise TypeError("传入动作字典时不能再指定关键字参数。")
        return self._call("action", action=action)

    def press(self, key: str | int, hold_ms: int = 30):
        from macroflow.script_code import key_code

        return self.action("key_press", vk=key_code(key), hold_ms=int(hold_ms))

    def click(self, x: int, y: int, button: str = "left"):
        return self.action("click", x=x, y=y, button=button)

    def run_zeustool_screen(self, source: str | Path, *, preset: str, sequence: str,
                            client_frame: tuple[int, int, int, int], wait_ms: int) -> int:
        """Play a preset on the bound window and return the number of click actions completed.

        Relative paths start in the Python script's directory. The source frame is
        (left, top, width, height) in the preset's coordinate system. Only wait_ms
        controls the extra time between clicks.
        """
        from .zeustool_screen import zeustool_screen_actions

        actions = zeustool_screen_actions((self._directory / source).resolve(), preset=preset, sequence=sequence,
                                         client_frame=client_frame, wait_ms=wait_ms)
        for action in actions:
            delay_ms = action.pop("delay_ms")
            if delay_ms:
                self.wait(ms=delay_ms)
            self.action(action)
        return len(actions)

    def wait(self, ms: float = 0, seconds: float = 0):
        return self.action("delay", ms=int(ms + seconds * 1000))

    def create_room(self, *, channel: str = "challenge", mode: str = "zombie_siege",
                    difficulty: int = 1, password: str = "132", multiple_id: int = 1, camp: int | None = None):
        """Create a room and enter battle through the player."""
        from .ssjj_challenge_actions import CREATE_AND_JOIN_ROOM

        options = {'multiple_id': multiple_id} if channel == 'adventure' else {}
        if channel == 'adventure' and camp is not None:
            options['camp'] = camp
        return self.action(CREATE_AND_JOIN_ROOM, channel=channel, mode=mode,
                           difficulty=difficulty, room_password=password, **options)

    def navigate(self, x: float, y: float, z: float, *, map_id: int = 47, waypoints=(), attack_at_goal: bool = True,
                 attack_on_route: bool = True,
                 engage_distance: float = NAVIGATION_ENGAGE_DISTANCE,
                 target_point: str = "feet",
                 algorithm: str = "dijkstra", corridor_tolerance: float = NAVIGATION_CORRIDOR_TOLERANCE):
        """Navigate to the target and fight there until the battle ends by default."""
        action = {"map_id": map_id, "target": [x, y, z], "algorithm": algorithm}
        if waypoints:
            action["waypoints"] = [list(point) for point in waypoints]
        if attack_at_goal is not True:
            action["attack_at_goal"] = attack_at_goal
        if attack_on_route is not True:
            action["attack_on_route"] = attack_on_route
        if engage_distance != NAVIGATION_ENGAGE_DISTANCE:
            action["engage_distance"] = engage_distance
        if target_point != "feet":
            action["target_point"] = target_point
        if corridor_tolerance != NAVIGATION_CORRIDOR_TOLERANCE:
            action["corridor_tolerance"] = corridor_tolerance
        return self.action("ssjj_mojin_navigate", **action)

    def attack_point(self, x: float, y: float, z: float, *, map_id: int, seconds: int = 0,
                     duration_ms: int | None = None, target_point: str = "feet",
                     required_origin=None, fire_mode: str = "hold", clear_ms: int | None = None):
        """定点攻击：对准地图坐标开火（对应 ZeusTool 的 mi_attackTo）。

        seconds 与 duration_ms 二选一：毫秒时长只在定点攻击下有效。required_origin 用来要求
        「站在原开火点附近」，被击离站位时不继续开火。
        """
        action = {"fixed_target": [float(x), float(y), float(z)], "map_id": int(map_id),
                  "target_point": str(target_point), "fire_mode": str(fire_mode)}
        if required_origin is not None:
            action["required_origin"] = [float(value) for value in required_origin]
        if duration_ms is not None:
            action["fixed_duration_ms"] = int(duration_ms)
        elif int(seconds) > 0:
            action["seconds"] = int(seconds)
        else:
            raise ValueError("定点攻击需要 seconds 或 duration_ms 其中之一")
        if clear_ms is not None:
            action["clear_ms"] = int(clear_ms)
        return self.action("ssjj_challenge_aim", **action)

    def stop_attack(self):
        """松开左键，停掉正在进行的攻击（对应 ZeusTool 的 mi_stopAttack）。"""
        return self.action("mouse_button", button="left", down=False)

    def mob_counts(self):
        """读一次小怪数量：{"mobs": 小怪数, "bosses": BOSS 数}；读不到返回 None。"""
        return self.action("ssjj_mob_counts", timeout=1.5)

    def wait_mobs_absent(self, duration_ms: int = 5000):
        """等到当前没有可打的小怪，最多等 duration_ms（对应 mi_isEnemyClear）。"""
        return self.action("ssjj_wait_mobs_absent", duration_ms=int(duration_ms))

    def turn(self, dx: int, dy: int, *, steps: int = 1, duration_ms: int = 10):
        """相对转动视角（对应 ZeusTool 的转向指令）。"""
        return self.action("turn", dx=int(dx), dy=int(dy), steps=int(steps),
                           duration_ms=int(duration_ms))

    def aim(self, seconds: int = 0, *, target_point: str = "feet", use_weapon_skill: bool = True):
        """Run challenge auto-aim. A duration of zero means continuous aim."""
        from .ssjj_challenge_actions import CHALLENGE_AIM

        return self.action(CHALLENGE_AIM, seconds=seconds, target_point=target_point,
                           use_weapon_skill=use_weapon_skill)

    def account_login(self, account: str = "", *, server_id: int = 0, clear_page_cache: bool = True,
                      close_existing: bool = True, wait_for_lobby: bool = True, game_dir: str = ""):
        """多账号直登：切换到指定 4399 账号会话并直登区服；account 留空使用默认账号。"""
        return self.action("ssjj_account_login", account_id=str(account or "").strip(),
                           server_id=int(server_id or 0), clear_page_cache=bool(clear_page_cache),
                           close_existing=bool(close_existing), wait_for_lobby=bool(wait_for_lobby),
                           game_dir=str(game_dir or "").strip())

    def log(self, message):
        return self._call("log", message=str(message))

    def exists(self, template: str, region=None, threshold: float = 0.85) -> bool:
        from macroflow.core import storage

        raw = str(template).strip()
        candidate = Path(raw)
        if candidate.suffix.casefold() in storage.MODULE_IMAGE_EXTENSIONS or "/" in raw or "\\" in raw:
            path = (self._directory / candidate).resolve()
        else:
            roots = {storage.IMAGES_DIR.resolve(), storage.load_module_images_dir().resolve()}
            matches = {path.resolve() for root in roots for path in root.rglob("*")
                       if path.suffix.casefold() in storage.MODULE_IMAGE_EXTENSIONS
                       and path.stem.casefold() == raw.casefold() and path.is_file()}
            if len(matches) != 1:
                raise ValueError(f"识图图片{'名称重名，请指定图片路径' if matches else '不存在'}：{raw}")
            path = matches.pop()
        return self._call("exists", template=str(path),
                          region=region, threshold=threshold)

    def get_color(self, x: int, y: int) -> str:
        """Read a pixel at recorded desktop coordinates as uppercase #RRGGBB."""
        if type(x) is not int or type(y) is not int:
            raise TypeError("像素坐标 x、y 必须是整数。")
        return self._call("get_color", x=x, y=y)

    def read_text(self, region=None) -> str:
        return self._call("read_text", region=region)

    def page(self) -> str:
        """当前游戏页面名（与 images/全屏 下的截图同名）；识别不出返回空字符串。"""
        return self._call("page")

    def page_is(self, name: str, threshold: float = 0.95) -> bool:
        """当前画面是否就是指定页面：整页截图相似度达到阈值即返回 True。"""
        return self._call("page_is", name=str(name), threshold=float(threshold))

    def in_battle(self) -> bool:
        """当前是否连上了战斗端内存（进了对局才有战斗界面状态）。"""
        return self._call("in_battle")

    def battle_uis(self) -> list[str]:
        """当前可见的战斗界面名（服务端下发的 UI 名，如“小地图UI”）。"""
        return self._call("battle_uis")

    def ui_visible(self, key: str) -> bool:
        """指定战斗界面当前是否可见。"""
        return self._call("ui_visible", key=str(key))

    def query(self, name: str, *args):
        """后台大厅查询：借自动进房/月卡领取已挂好的连接发一条只读请求。

        返回请求发出时的结果对象（尚未保证回包），用来观察 ready/reason/列表。
        只支持服务端文档里的查询类请求，例如 getRpgRoomList、getTeamInfo。
        """
        return self._call("query", name=str(name), args=list(args))

    def run_module(self, key: str):
        return self._call("module", key=key)

    def run_script(self, path: str, repeats: int = 1):
        target = self._script_references.resolve(path, self._directory)
        return self.action("script_ref", script=str(target), repeats=repeats)

    def checkpoint(self):
        return self._call("checkpoint")

    def follow_route(self, map_id: int, points, *, resume_nearby=False, final_yaw=None, final_pitch=None):
        """Follow recorded coordinates. Opt in to a nearby collision-checked start."""
        from .ssjj_navigation import Route, follow_route
        return follow_route(self, Route(map_id, list(points)), resume_nearby=resume_nearby,
                            final_yaw=final_yaw, final_pitch=final_pitch)

    def navigate_rift_exit(self, timeout_seconds: float = 1800):
        """Wait for the current rift exit, navigate there, and verify victory."""
        return self._call("navigate_rift_exit", timeout_seconds=timeout_seconds)

    def run_challenge_course(self, course: str, *, start_from_nearest: bool = False):
        """Run one installed challenge course in the room created by this script."""
        if type(start_from_nearest) is not bool:
            raise ValueError('最近路线节点开关须为布尔值')
        options = {'start_from_nearest': True} if start_from_nearest else {}
        return self._call("run_challenge_course", course=str(course), **options)

    def run_native_autoroute(self, path: str, *, source_globals=None, room=None):
        """Run one compiled autoroute through the parent's bound battle owner."""
        options = {'source_globals': source_globals} if source_globals is not None else {}
        if room is not None:
            options['room'] = room
        return self._call('run_native_autoroute', path=str((self._directory / path).resolve()), **options)

    def run_mojin_battle(self, **combat_options):
        """Run the saved route in the current battle.

        Combat options include travel_distance, station_distance, clear_wait (seconds),
        auto_attack, auto_fire, show_aim, and normal_actions/boss_actions as (key, hold_ms)
        pairs with normal_cooldown and boss_cooldown in seconds.
        """
        if combat_options:
            return self._call("run_mojin_battle", combat_options=combat_options)
        return self._call("run_mojin_battle")

    def run_mojin_loop(self, *, target=None, waypoints=(), protocol_matching=False, combat_options=None):
        """Run confirmed match cycles with the same combat options as run_mojin_battle."""
        options = {"protocol_matching": True} if protocol_matching else {}
        if combat_options is not None:
            options['combat_options'] = combat_options
        return self._call("run_mojin_loop", target=target, waypoints=waypoints, **options)

    def position(self) -> dict:
        """读当前地图号和角色坐标：{"map_id": 47, "target": [x, y, z]}。

        对应 ZeusTool 的 mi_getPos；要求角色存活并已落地，否则抛 ValueError。
        """
        return self._call("position")

    def read_mojin_position(self) -> dict:
        """Return the current Mojin map ID and grounded player coordinates."""
        return self._call("mojin_position")

    def navigate_mojin(self, x: float, y: float, z: float, *, waypoints=(), attack_at_goal: bool = True,
                       attack_on_route: bool = True,
                       engage_distance: float = NAVIGATION_ENGAGE_DISTANCE,
                       target_point: str = "feet",
                       algorithm: str = "dijkstra", corridor_tolerance: float = NAVIGATION_CORRIDOR_TOLERANCE):
        """Navigate to the target in Mojin."""
        return self.navigate(x, y, z, map_id=109000, waypoints=waypoints, attack_at_goal=attack_at_goal,
                             attack_on_route=attack_on_route,
                             engage_distance=engage_distance, target_point=target_point, algorithm=algorithm,
                             corridor_tolerance=corridor_tolerance)

    def start_mojin_aim(self):
        return self.action("ssjj_mojin_aim_start")

    def stop_mojin_aim(self):
        return self.action("ssjj_mojin_aim_stop")


class _LogWriter:
    def __init__(self, connection):
        self.connection = connection
        self.buffer = ""

    def write(self, text):
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self.connection.send(("print", {"message": line}))
        return len(text)

    def flush(self):
        if self.buffer:
            self.connection.send(("print", {"message": self.buffer}))
            self.buffer = ""


def _error_message(exc: BaseException) -> str:
    if isinstance(exc, SyntaxError):
        if exc.lineno is not None:
            return f"脚本语法错误，请检查第 {exc.lineno} 行。"
        return "脚本语法错误。"
    return str(exc).strip() or "脚本执行失败。"


def _error_source(exc, directory):
    source = {'error_type': type(exc).__name__}
    if (isinstance(exc, SyntaxError) and type(exc.filename) is str
            and type(exc.lineno) is int and exc.lineno > 0
            and Path(exc.filename).is_relative_to(directory)):
        return {**source, 'file': exc.filename, 'line': exc.lineno, 'function': '<module>'}
    for frame in reversed(extract_tb(exc.__traceback__)):
        if Path(frame.filename).is_relative_to(directory):
            return {**source, 'file': frame.filename, 'line': frame.lineno, 'function': frame.name}
    return source


def _code_at_path(code, path):
    return code.replace(co_filename=path, co_consts=tuple(
        _code_at_path(value, path) if isinstance(value, CodeType) else value
        for value in code.co_consts))


def _worker(path: str, connection, resumed):
    script = Path(path)
    prepare_python_source(script.parent)
    directory = str(script.parent) + os.sep

    def trace(frame, event, arg):
        if frame.f_code.co_filename.startswith(directory):
            resumed.wait()
        return trace

    writer = _LogWriter(connection)
    try:
        code = (SourcelessFileLoader("macroflow_user_script", str(script)).get_code("macroflow_user_script")
                if script.suffix.lower() == ".pyc" else compile(script.read_bytes(), str(script), "exec"))
        if script.suffix.lower() == ".pyc":
            code = _code_at_path(code, str(script))
        namespace = {"__name__": "macroflow_user_script", "__file__": str(script)}
        with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
            sys.settrace(trace)
            try:
                exec(code, namespace)
                main = namespace.get("main")
                if not callable(main):
                    raise ValueError("脚本必须定义 main(ctx)")
                main(ScriptContext(connection, script.parent))
            finally:
                sys.settrace(None)
                writer.flush()
        connection.send(("done", {}))
    except BaseException as exc:
        connection.send(("error", {"message": _error_message(exc), "source": _error_source(exc, script.parent)}))
    finally:
        connection.close()


def _request(method, data, player, hwnd, stack, depth, module_bindings):
    if method == "action":
        return player._execute_action(data["action"], hwnd, script_stack=stack, depth=depth + 1)
    if method == "log":
        player._log_event(data["message"])
    elif method == "checkpoint":
        return None
    elif method == "module":
        from macroflow.core.storage import load_module_objects
        from macroflow.core.modules import action_module_key, action_module_key_for_name, module_action_for_key
        objects = load_module_objects()
        name = data["key"]
        key = (action_module_key(module_bindings[name], objects) if name in module_bindings
               else action_module_key_for_name(name, objects))
        return player._execute_action(module_action_for_key(key, objects[key]["category"], modules=objects),
                                      hwnd, script_stack=stack, depth=depth + 1)
    elif method == "query":
        return player.background_query(data.get("name", ""), list(data.get("args") or ()))
    elif method == 'run_native_autoroute':
        from .zeustool_native_runner import run_native_autoroute
        options = {'source_globals': data['source_globals']} if 'source_globals' in data else {}
        if 'room' in data:
            options['room'] = data['room']
        return run_native_autoroute(data['path'], player, **options)
    elif method == "run_challenge_course":
        from .ssjj_challenge_course import load_course, run_challenge_course
        from .ssjj_challenge_station_plan import compile_station_document, load_station_document

        course = data['course']
        nearest = data.get('start_from_nearest', False)
        if type(nearest) is not bool:
            raise ValueError('最近路线节点开关须为布尔值')
        options = {'start_from_nearest': True} if nearest else {}
        document = load_station_document(course, map_id=load_course(course)['map_id'])
        if document is None:
            return run_challenge_course(player, course, **options)

        def run_script(path):
            return player._execute_action({'type': 'script_ref', 'script': path, 'repeats': 1},
                                          hwnd, script_stack=stack, depth=depth + 1)

        return run_challenge_course(player, course, numbered_plan=compile_station_document(course, document),
                                    run_script=run_script, **options)
    elif method == "navigate_rift_exit":
        from .ssjj_rift_navigation import run_rift_navigation
        player._stop_mojin_aim()
        return run_rift_navigation(player, timeout_seconds=data["timeout_seconds"])
    elif method == "run_mojin_battle":
        from tools.ssjj_mojin_attack import run_mojin_plugin
        player._stop_mojin_aim()
        return run_mojin_plugin(player, **data)
    elif method == "run_mojin_loop":
        from .mojin_loop import run_mojin_loop
        player._stop_mojin_aim()
        return run_mojin_loop(player, **data)
    elif method == "position":
        from .mojin_position import capture_navigation_position
        return capture_navigation_position()
    elif method == "mojin_position":
        from .mojin_position import capture_mojin_position
        return capture_mojin_position()
    elif method == "page":
        return player.current_page()
    elif method == "page_is":
        from macroflow.core.page_state import PAGE_DEFAULT_THRESHOLD
        threshold = float(data.get("threshold", PAGE_DEFAULT_THRESHOLD))
        return player.page_similarity(data.get("name", "")) >= threshold
    elif method == "in_battle":
        return player.battle_ui_snapshot() is not None
    elif method == "battle_uis":
        return player.battle_ui_names()
    elif method == "ui_visible":
        return player.battle_ui_visible(data.get("key", ""))
    elif method == "get_color":
        from macroflow.core.image_match import capture_bgr, pixel_color

        left, top = player._scale_point(data["x"], data["y"])
        region = player.execution_region((left, top, 1, 1))
        image, _ = capture_bgr(region)
        return pixel_color(image, 0, 0)
    elif method in ("exists", "read_text"):
        region = data.get("region")
        if region is not None:
            if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
                raise ValueError("识别区域需要 (x, y, w, h)，宽高必须大于零")
            region = player._scale_region(tuple(region))
        if method == "exists":
            from macroflow.core.image_match import find_template
            return find_template(data["template"], float(data["threshold"]), region,
                                 scale=player._template_scale()) is not None
        from macroflow.core.ocr import recognize_region
        if player.on_ocr_engine_wait and not player.on_ocr_engine_wait():
            from .player.control import PlaybackStopped
            raise PlaybackStopped()
        return recognize_region(region)
    else:
        raise ValueError(f"未知 脚本接口：{method}")


def run_python_script(path, player, hwnd, script_stack, depth, module_bindings=None):
    from .background_policy import NoFocusError
    from .player.control import (
        PlaybackStopped, EndCurrentScriptRequest, EndCurrentScriptRepeatRequest,
        AdvanceToNextWorkflowStep, GuardJumpRequest, JumpToCurrentScriptLastAction,
        WorkflowStepTimedOut,
    )
    from .player.base import MAX_SCRIPT_REF_DEPTH
    from .ssjj_navigation import RouteActorDead
    script = resolve_path(path).resolve()
    if not script.is_file() or script.suffix.lower() not in {".py", ".pyc"}:
        raise ValueError(f"脚本不存在或扩展名不是 .py / .pyc：{script}")
    stack = set(script_stack or ())
    if str(script) in stack or depth >= MAX_SCRIPT_REF_DEPTH:
        raise RuntimeError(f"脚本循环引用或嵌套过深：{script}")
    stack.add(str(script))
    spawn = multiprocessing.get_context("spawn")
    parent, child = spawn.Pipe()
    resumed = spawn.Event()
    resumed.set()
    process = spawn.Process(target=_worker, args=(str(script), child, resumed), daemon=True)
    try:
        process.start()
        child.close()
        while True:
            if player.stop_event.is_set():
                raise PlaybackStopped()
            if player.paused:
                resumed.clear()
            player.wait_while_paused()
            resumed.clear()
            player._poll_guards()
            player._settle_after_guard()
            # 子进程在跑的时候播放器没有别的动作边界：把这一轮让出去，到点的
            # 定时插件才有机会插进来（它自己那一块会在收尾后把控制权还回来）。
            player._between_actions()
            resumed.set()
            if not parent.poll(0.02):
                if not process.is_alive() and not parent.poll():
                    raise RuntimeError(f"脚本进程异常退出（{process.exitcode}）：{script}")
                continue
            try:
                method, data = parent.recv()
            except EOFError as exc:
                raise RuntimeError(f"脚本连接中断：{script}") from exc
            if method == "done":
                return None
            if method == "error":
                failure = RuntimeError(data["message"])
                failure._macroflow_source = data["source"]
                raise failure
            if method == "print":
                player._log_event(data["message"])
                continue
            try:
                result = _request(method, data, player, hwnd, stack, depth, module_bindings or {})
            except (PlaybackStopped, RouteActorDead, EndCurrentScriptRequest, EndCurrentScriptRepeatRequest,
                    AdvanceToNextWorkflowStep, GuardJumpRequest, JumpToCurrentScriptLastAction,
                    WorkflowStepTimedOut, NoFocusError):
                raise
            except Exception as exc:
                parent.send((False, _error_message(exc)))
                continue
            if isinstance(result, tuple) and method in ("action", "module"):
                return result
            parent.send((True, result))
    finally:
        try:
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=2)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=2)
                process.close()
        finally:
            parent.close()
            child.close()
