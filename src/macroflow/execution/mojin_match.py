"""Match Mojin through the running client's own activity button."""
from concurrent.futures import Future
from importlib import import_module
from pathlib import Path
import re
from threading import Event, Thread
from time import monotonic, time
from types import SimpleNamespace

import cv2
import psutil
import pywintypes
import win32api
import win32con
import win32gui
import win32process

from macroflow.core.image_match import find_template_in_image
from macroflow.core.ocr import recognize_image, recognize_image_with_boxes
from macroflow.input.wininput import get_window_info, user32

from .adventure_battle_exit import AdventureBattleExit, BattleProcessPending, close_disconnected_loading_battle
from .adventure_desktop import VK_F12, desktop_key_down
from .adventure_entry import AdventureEntry
from .adventure_recovery import _windows_for, game_processes
from .disconnect_monitor import TARGET_PROCESS
from .memory_plugin import import_plugin


MAP_ID = 109000
LOBBY_PROCESSES = {'airlobbypreloader.exe'}
BATTLE_PROCESSES = {TARGET_PROCESS.casefold(), 'ssjj_battleclient.exe'}
_ASSETS = Path(__file__).parents[1] / 'ui/assets/game'
_RETRY_SECONDS = 8
_MATCH_TIMEOUT = 900
_LOADING_TIMEOUT = 120
_RETURN_TIMEOUT = 120
_RECONNECT_INTERVAL = 1
_RECONNECT_EVIDENCE_AGE = 3
_RECONNECT_WAIT = 3.5
_RECONNECT_COUNT = re.compile(r'断线重连次数[:：]?[0-9]+')
_BATTLE_WINDOW_CLASS = 'UnityWndClass'
_STARTUP_ERRORS = {
    '未找到已加载的 Mono 模块',
    '尚未加载游戏类：Assets.Sources.Modules.Ui.UiEventCondition.UiIEventCondition，请进入关卡',
    '尚未加载游戏类：.Contexts，请进入关卡',
}


class MojinReconnectDetected(Exception):
    """Two fresh frames showed the reconnect counter in the confirmed battle."""


def _identity(process):
    return process.pid, process.create_time()


def _mojin_title_scales(image, origin):
    height, width = image.shape[:2]
    ox, oy = origin
    title_region = (ox + width // 6, oy, width // 2, height // 3)
    # The template scale differs between the AIR stage and frames that include
    # its margins and footer. 2222 is the width of a full frame with the footer.
    candidates = (width / 2316, width / 2080, height / 1599, height / 1310, width / 2222)
    for scale in dict.fromkeys(round(s, 2) for s in candidates):
        if find_template_in_image(_ASSETS / 'mojin_title.png', image, .86, origin, title_region, scale) is not None:
            yield scale


def _find_matching_button(image, origin):
    height, width = image.shape[:2]
    ox, oy = origin
    button_region = (ox + width // 3, oy + height // 2, width // 2, height // 3)
    for scale in _mojin_title_scales(image, origin):
        hit = find_template_in_image(_ASSETS / 'mojin_start_match.png', image, .9, origin, button_region, scale)
        if hit is None:
            continue
        # Normalized matching alone can accept a desaturated disabled button.
        x, y = hit['x'] - ox, hit['y'] - oy
        blue, green, red = image[y:y + hit['height'], x:x + hit['width']].mean(axis=(0, 1))
        if red > 135 and green > 95 and green - blue > 45 and red - green > 15:
            return hit
    return None


def _find_lobby_mojin_entry(image, origin):
    if next(_mojin_title_scales(image, origin), None) is not None:
        return None
    height, width = image.shape[:2]
    scale = 1.6 if width < 1100 else 1.0
    screen = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale != 1 else image
    try:
        _, boxes = recognize_image_with_boxes(screen)
    except RuntimeError:
        return None
    labels = [(''.join(box['text'].split()), round(box['center_x'] / scale), round(box['center_y'] / scale))
              for box in boxes if box['score'] >= .85]
    if any('玩法说明' in label or '开始匹配' in label for label, _, _ in labels):
        return None
    header = {label for label, x, y in labels if 0 <= x < width and 0 <= y < height * .15}
    if '游戏大厅' not in header or not header.intersection({'战队信息', '精彩活动', '个人仓库'}):
        return None
    entries = [(x, y) for label, x, y in labels if label == '摸金战场'
               and 0 <= x < width and height * .15 <= y < height]
    if len(entries) != 1:
        return None
    (x, y), = entries
    return {'center_x': origin[0] + x, 'center_y': origin[1] + y}


def _playing(process, *, expected_map=MAP_ID):
    memory = import_plugin()
    pve = import_module(memory.__name__ + '.ssjj_pve')
    try:
        with memory.SSJJReader() as reader:
            if reader.pid != process.pid:
                return False

            def sample(entities, check):
                components = {}
                for entity in entities:
                    components.update(pve.component_map(reader, entity))
                state = components.get('GameStateComponent')
                result = components.get('GameOverComponent')
                playing = bool(state and result and reader.u32(reader.field(state, 'State')) == 4
                               and reader.read(reader.field(state, 'LoadingFinish'), 1) == b'\x01'
                               and reader.read(reader.field(result, 'IsGameOver'), 1) == b'\x00')
                check()
                return playing

            map_id, playing = reader._read_rift_context('battleRoom', sample)
            if map_id == 0:
                return False
            if map_id != expected_map:
                target = '摸金战场' if expected_map == MAP_ID else f'预期地图 {expected_map}'
                raise RuntimeError(f'新战斗地图 {map_id} 不是{target}')
            return playing and process.is_running()
    except (memory.GameUnavailable, memory.SnapshotChanged, OSError, psutil.NoSuchProcess):
        return False
    except KeyError as exc:
        if exc.args not in (('Assembly-CSharp',), ('SSJJEntitas_Library',)):
            raise
        return False
    except RuntimeError as exc:
        if str(exc) not in _STARTUP_ERRORS:
            raise
        return False


class _Stop:
    def __init__(self, external):
        self.local = Event()
        self.external = external

    def is_set(self):
        return self.local.is_set() or (self.external is not None and self.external.is_set()) or desktop_key_down(VK_F12)

    def wait(self, seconds):
        return self.local.wait(seconds)


class MojinMatch:
    """Click only the recognized Mojin button in a single lobby."""

    _return_destination = '摸金匹配页'

    def __init__(self, *, stopped=None, checkpoint=lambda: None, log=lambda message: None):
        self._stopped = _Stop(stopped)
        self._checkpoint = checkpoint
        self._log = log
        self._entry = AdventureEntry(capture_timeout=0.5)
        self._battle_capture = AdventureEntry(capture_timeout=0.5)
        self._lobby = None
        self._battle_identity = None
        self._reconnect_probe = self._reconnect_previous = self._reconnect_confirmed = None
        self._reconnect_after = 0.0
        self._next_entry_probe = 0.0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._stopped.local.set()

    def _check(self):
        self._checkpoint()
        self._check_stop()

    def _check_stop(self):
        if self._stopped.is_set():
            raise InterruptedError('摸金匹配已停止')

    def _wait(self):
        self._stopped.wait(0.5)

    def _require_lobby(self):
        lobbies = game_processes(LOBBY_PROCESSES)
        if len(lobbies) != 1:
            raise RuntimeError('需要且只能有一个运行中的游戏大厅')
        lobby, = lobbies
        identity = _identity(lobby)
        if self._lobby is None:
            self._lobby = identity
        elif identity != self._lobby:
            raise RuntimeError('摸金大厅进程已变化')
        return lobby

    def _lobby_frame(self):
        lobby = self._require_lobby()
        try:
            return self._entry._capture(SimpleNamespace(lobby=lobby, desktop=None), self._stopped)
        except InterruptedError:
            raise
        except (OSError, pywintypes.error):
            return None

    def _matching_page(self):
        frame = self._lobby_frame()
        if frame is None:
            return None, False
        hit = _find_matching_button(frame[0], frame[1])
        return ((hit, frame) if hit is not None else None), True

    def _maybe_open_mojin_entry(self):
        if monotonic() < self._next_entry_probe:
            return
        self._next_entry_probe = monotonic() + _RETRY_SECONDS
        frame = self._lobby_frame()
        if frame is None:
            return
        hit = _find_lobby_mojin_entry(frame[0], frame[1])
        if hit is not None:
            self._check_stop()
            if self._click_matching((hit, frame), label='摸金战场'):
                self._log('已在游戏大厅打开“摸金战场”，等待可用的“开始匹配”按钮。')

    def _click_matching(self, target, *, label='开始匹配'):
        hit, frame = target
        image, origin, hwnd, rect = frame
        lobby = self._require_lobby()
        try:
            window = get_window_info(hwnd)
            if (window is None or window.class_name != 'ApolloRuntimeContentWindow'
                    or not user32.IsWindowVisible(hwnd)
                    or window.window_rect != rect or window.client_size != image.shape[1::-1]
                    or win32process.GetWindowThreadProcessId(hwnd)[1] != lobby.pid
                    or win32gui.ClientToScreen(hwnd, (0, 0)) != origin
                    or game_processes(BATTLE_PROCESSES)):
                return False
            return self._entry._click(label, hit, frame, self._stopped)
        except pywintypes.error:
            return False

    def adopt_current_battle(self) -> tuple[int, float] | None:
        """Bind an already playing Mojin battle owned by this lobby."""
        self._check()
        if self._battle_identity is not None:
            raise RuntimeError('上局尚未完成摸金结算')
        battles = game_processes(BATTLE_PROCESSES)
        if not battles:
            return None
        if len(battles) != 1:
            raise RuntimeError('无法唯一确认摸金战斗进程')
        battle, = battles
        try:
            lobby = self._require_lobby()
            identity = _identity(battle)
            if AdventureBattleExit.find_battle(lobby.pid) != identity[0] or not _playing(battle):
                raise RuntimeError('已有战斗进程，但未确认当前摸金对局')
            self._check()
            self._require_lobby()
            if (self._current_battle(identity) is None
                    or AdventureBattleExit.find_battle(lobby.pid) != identity[0]):
                raise RuntimeError('摸金战斗进程已变化')
        except psutil.NoSuchProcess as exc:
            raise RuntimeError('摸金战斗进程已变化') from exc
        self._battle_identity = identity
        return identity

    def wait_for_battle(self) -> tuple[int, float]:
        self._check()
        if self._battle_identity is not None:
            raise RuntimeError('上局尚未完成摸金结算')
        if game_processes(BATTLE_PROCESSES):
            raise RuntimeError('已有未确认的战斗进程')
        self._require_lobby()
        self._log('等待大厅显示摸金战场和可用的“开始匹配”按钮。')
        deadline = monotonic() + _MATCH_TIMEOUT
        next_click = clicked_since = loading = None
        frame_seen = button_seen = logged_missing_button = False
        click_count = 0
        while monotonic() < deadline:
            self._check()
            battles = game_processes(BATTLE_PROCESSES)
            if len(battles) > 1:
                raise RuntimeError('无法唯一确认摸金战斗进程')
            if battles:
                self._require_lobby()
                process, = battles
                try:
                    identity = _identity(process)
                except psutil.NoSuchProcess:
                    self._wait()
                    continue
                if clicked_since is None or identity[1] < clicked_since or loading not in (None, identity):
                    raise RuntimeError('发现非本次匹配启动的战斗进程')
                if loading is None:
                    loading = identity
                    deadline = monotonic() + _LOADING_TIMEOUT
                    self._log(f'检测到新战斗进程（PID {identity[0]}），等待摸金战场加载。')

                def current_battle():
                    lobby = self._require_lobby()
                    try:
                        if AdventureBattleExit.find_battle(lobby.pid) == identity[0]:
                            return self._current_battle(identity)
                    except (BattleProcessPending, psutil.Error):
                        pass
                    return None

                reason = close_disconnected_loading_battle(
                    process, None, self._stopped, still_owned=lambda: current_battle() is not None,
                    check_stop=self._check_stop, checkpoint=self._checkpoint)
                if reason is not None:
                    raise RuntimeError(f'摸金匹配：{reason}')
                current = current_battle()
                if current is not None and _playing(current):
                    self._check()
                    if current_battle() is None:
                        raise RuntimeError('摸金战斗进程已变化')
                    self._battle_identity = identity
                    self._reconnect_previous = self._reconnect_confirmed = None
                    self._reconnect_after = 0.0
                    self._log(f'已确认摸金战场加载完成（PID {identity[0]}）。')
                    return identity
            elif loading is not None:
                raise RuntimeError(f'战斗进程在确认进入摸金战场前已退出（PID {loading[0]}）')
            elif next_click is None or monotonic() >= next_click:
                target, has_frame = self._matching_page()
                frame_seen |= has_frame
                if target is not None:
                    self._check_stop()
                    attempted_at = time()
                    if self._click_matching(target):
                        if clicked_since is None:
                            clicked_since = attempted_at
                            self._log('已后台投递“开始匹配”点击，等待客户端状态变化或新战斗进程。')
                        click_count += 1
                        next_click = monotonic() + _RETRY_SECONDS
                    elif not button_seen:
                        self._log('识别到可用的“开始匹配”按钮，未能投递点击，等待重新识别。')
                    button_seen = True
                else:
                    if has_frame and click_count and not logged_missing_button:
                        self._log('点击后，当前大厅画面未识别到可用的“开始匹配”按钮。')
                        logged_missing_button = True
                    self._maybe_open_mojin_entry()
            self._wait()
        if loading is not None:
            raise TimeoutError(f'等待摸金战场加载超时（PID {loading[0]}）')
        if click_count:
            raise TimeoutError(f'已后台投递“开始匹配”点击 {click_count} 次，未确认启动新的摸金战斗进程')
        if button_seen:
            raise TimeoutError('识别到可用的“开始匹配”按钮，未能投递点击')
        if frame_seen:
            raise TimeoutError('已取得大厅后台画面，未识别到摸金战场可用的“开始匹配”按钮')
        raise TimeoutError('未能取得大厅后台画面')

    def _require_round(self, identity):
        if identity != self._battle_identity or identity is None:
            raise RuntimeError('摸金等待与当前对局不符')

    def _current_battle(self, identity):
        battles = game_processes(BATTLE_PROCESSES)
        if len(battles) == 1:
            battle, = battles
            if _identity(battle) == identity and battle.is_running():
                return battle
        return None

    @staticmethod
    def _owned_window(hwnd, pid):
        thread, owner = win32process.GetWindowThreadProcessId(hwnd)
        return thread if owner == pid else 0

    def _sample_reconnect(self, identity):
        if self._current_battle(identity) is None:
            return None
        pid = identity[0]
        windows = [get_window_info(hwnd) for hwnd in _windows_for({pid})]
        windows = [w for w in windows if w and w.class_name == _BATTLE_WINDOW_CLASS
                   and w.client_size[0] >= 640 and w.client_size[1] >= 400]
        if len(windows) != 1:
            return None
        window, = windows
        hwnd = window.hwnd
        thread = self._owned_window(hwnd, pid)
        if not thread:
            return None
        frame = self._battle_capture._paint(hwnd, *window.client_size)
        if frame is None or frame.shape[1::-1] != window.client_size:
            return None
        h, w = frame.shape[:2]
        text = recognize_image(frame[h//4:3*h//4, w//5:4*w//5])
        if (_RECONNECT_COUNT.search(''.join(text.split()))
                and self._owned_window(hwnd, pid) == thread and self._current_battle(identity) is not None):
            return hwnd, thread, window.client_size
        return None

    def _poll_reconnect(self, identity):
        if self._reconnect_probe is None and monotonic() >= self._reconnect_after:
            result = Future()
            self._reconnect_probe = identity, monotonic(), result

            def sample():
                try:
                    window = self._sample_reconnect(identity)
                except Exception:
                    # Offscreen capture/OCR errors mean no evidence, never disconnect.
                    window = None
                result.set_result(window)

            Thread(target=sample, name='MacroFlowMojinReconnect', daemon=True).start()
        if self._reconnect_probe is None:
            return
        observed_round, started, result = self._reconnect_probe
        if not result.done():
            return
        self._reconnect_probe = None
        self._reconnect_after = started + _RECONNECT_INTERVAL
        now = monotonic()
        window = result.result() if observed_round == identity and now - started <= _RECONNECT_EVIDENCE_AGE else None
        previous = self._reconnect_previous
        self._reconnect_previous = (window, started) if window is not None else None
        if window is not None and previous is not None and previous[0] == window and now - previous[1] <= _RECONNECT_EVIDENCE_AGE:
            self._check_stop()
            self._reconnect_confirmed = identity, window, started
            raise MojinReconnectDetected()

    def check_reconnect(self, identity, *, wait=False):
        """Poll during playback; after playback unwinds, allow a bounded confirmation window."""
        self._require_round(identity)
        deadline = monotonic() + _RECONNECT_WAIT
        while True:
            self._check_stop()
            self._poll_reconnect(identity)
            if not wait or monotonic() >= deadline:
                return
            self._stopped.wait(.1)

    def recover_reconnect(self, identity):
        self._require_round(identity)
        self._check()
        confirmed, self._reconnect_confirmed = self._reconnect_confirmed, None
        if confirmed is None or confirmed[0] != identity or monotonic() - confirmed[2] > _RECONNECT_EVIDENCE_AGE:
            raise RuntimeError('没有当前摸金战斗的断线重连确认')
        self._require_lobby()
        try:
            if self._current_battle(identity) is None:
                raise RuntimeError('摸金战斗进程已变化，取消断线恢复')
            pid = identity[0]
            hwnd, thread, size = confirmed[1]
            handle = win32api.OpenProcess(win32con.PROCESS_TERMINATE, False, pid)
            try:
                # Prove the identity again after acquiring the handle. The handle
                # cannot move to a replacement process even if the PID is reused.
                window = get_window_info(hwnd)
                if (not window or window.class_name != _BATTLE_WINDOW_CLASS or window.client_size != size
                        or self._owned_window(hwnd, pid) != thread or self._current_battle(identity) is None):
                    raise RuntimeError('摸金战斗进程或窗口已变化，取消断线恢复')
                self._require_lobby()
                if monotonic() - confirmed[2] > _RECONNECT_EVIDENCE_AGE:
                    raise RuntimeError('摸金断线证据已过期，取消断线恢复')
                self._check_stop()
                win32api.TerminateProcess(handle, 1)
            finally:
                handle.Close()
        except (psutil.Error, pywintypes.error) as exc:
            raise RuntimeError('无法关闭已确认断线的摸金战斗进程') from exc
        self._log(f'已关闭断线重连中的摸金战斗进程，等待返回{self._return_destination}。')
        self._wait_for_return(identity)

    def wait_for_settlement(self, identity):
        """After combat confirms settlement, wait for the old process and page transition."""
        self._require_round(identity)
        self._log(f'已读到局内结算，等待原战斗进程退出并返回{self._return_destination}。')
        self._wait_for_return(identity, reconnect=True)

    def resume_matching_if_returned(self, identity):
        """Release a bound round only after its battle has left the original lobby."""
        self._require_round(identity)
        self._check()
        self._require_lobby()
        try:
            original = psutil.Process(identity[0])
            if _identity(original) == identity and original.is_running():
                return False
        except psutil.NoSuchProcess:
            pass
        if game_processes(BATTLE_PROCESSES) or not self._return_ready():
            return False
        self._check()
        self._require_lobby()
        if game_processes(BATTLE_PROCESSES):
            return False
        self._battle_identity = None
        return True

    def _wait_for_return(self, identity, *, reconnect=False):
        deadline = monotonic() + _RETURN_TIMEOUT
        while monotonic() < deadline:
            self._check()
            self._require_lobby()
            try:
                original = psutil.Process(identity[0])
                original_running = _identity(original) == identity and original.is_running()
            except psutil.NoSuchProcess:
                original_running = False
            if reconnect and original_running:
                self.check_reconnect(identity)
            if not original_running and not game_processes(BATTLE_PROCESSES) and self._return_ready():
                self._check()
                self._battle_identity = None
                return
            self._wait()
        raise TimeoutError(f'未确认原战斗进程退出并返回{self._return_destination}')

    def _return_ready(self):
        target, _ = self._matching_page()
        if target is not None:
            return True
        self._maybe_open_mojin_entry()
        return False


class MojinProtocolMatch(MojinMatch):
    """Match through a confirmed activity channel in the original lobby."""

    _return_destination = '原大厅'

    def wait_for_battle(self):
        from tools.ssjj_create_room import create_and_enter_activity
        from .ssjj_room_catalog import room_entries
        from .ssjj_room_create import FestivalMatchBusy

        self._check()
        if self._battle_identity is not None:
            raise RuntimeError('上局尚未完成摸金结算')
        if game_processes(BATTLE_PROCESSES):
            raise RuntimeError('已有未确认的战斗进程')
        lobby = _identity(self._require_lobby())
        entry, = (item for item in room_entries('activity') if item.map_id == MAP_ID
                  and item.transport == 'festival')
        (difficulty, _), = entry.options

        def report(event):
            if 'started_room_id' in event:
                self._log('收到活动开局回执，等待摸金战场加载。')

        while True:
            self._check()
            self._require_lobby()
            if game_processes(BATTLE_PROCESSES):
                raise RuntimeError('已有未确认的战斗进程')
            try:
                battle = create_and_enter_activity(festival_id=entry.group_id, difficulty_id=difficulty,
                                                   scene_id=MAP_ID, stopped=self._stopped, report=report,
                                                   checkpoint=self._check, expected_lobby=lobby, progress=self._log)
                break
            except FestivalMatchBusy:
                self._log(f'匹配服务繁忙，{_RETRY_SECONDS} 秒后继续请求。')
                retry_at = monotonic() + _RETRY_SECONDS
                while monotonic() < retry_at:
                    self._check()
                    self._require_lobby()
                    if game_processes(BATTLE_PROCESSES):
                        raise RuntimeError('已有未确认的战斗进程')
                    self._wait()
        self._check()
        self._require_lobby()
        identity = _identity(battle)
        self._battle_identity = identity
        self._reconnect_previous = self._reconnect_confirmed = None
        self._reconnect_after = 0.0
        return identity

    def _return_ready(self):
        # _wait_for_return has already verified the original lobby and battle exit.
        return True
