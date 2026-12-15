"""Finite lobby operations: no startup, server switch or foreground fallback."""
import configparser
from contextlib import closing
from pathlib import Path
import time
from collections.abc import Mapping
from types import SimpleNamespace

import psutil

from macroflow.core.workflow_plugins import (
    PLUGIN_ENTRY_WAIT_DEFAULT_SECONDS, PLUGIN_WAIT_DEFAULT_SECONDS, plugin_wait_options,
)

from .adventure_bridge import AdventureBridge, GameRuntimeFailure, SendContextChanged
from .adventure_entry import AdventureEntry, BackgroundClickTimeout, BackgroundClickUnconfirmed
from .adventure_login_cache import AdventureLoginCache
from .adventure_protocol import arguments
from .adventure_recovery import game_processes, AdventureRecovery
from .background_policy import NoFocusError
from .game_network_watch import game_launch_interrupted
from .lobby_popup_windows import (
    NewsPopupCloser, SCALING_WARNING_PROCESS_NAMES, ScalingWarningCloser,
    scaling_warning_owners, scaling_warning_paths,
)

# 每次发出房间列表试探后留给应答的时间；超时再换下一个候选连接。
PROBE_ANSWER_SECONDS = 1.5
CHAT_RECHECK_REPORT_SECONDS = 10
_CHAT_RECHECK_SECONDS = 3
_CHAT_MAX_ATTEMPTS = 3


class GameConnectionLost(GameRuntimeFailure):
    """The bound game ended or its protocol connection was explicitly closed."""


def _configured_warning_paths():
    try:
        directory = AdventureLoginCache().configured_directory()
        config = configparser.ConfigParser(interpolation=None)
        config.read(directory / 'platform.ini', encoding='utf-8')
        if config.get('platform', 'name', fallback='') == '4399':
            return scaling_warning_paths(directory)
    except (OSError, RuntimeError, ValueError, configparser.Error):
        pass  # Without verified installation metadata, wait for a bound lobby.
    return set()


def _bound_warning_owners(paths, recovery):
    if not paths:
        return {}
    processes = (recovery.root, recovery.client, recovery.lobby)
    for ancestor in (recovery.root, recovery.client):
        try:
            if ancestor is not None and ancestor.is_running():
                descendants = ancestor.children(recursive=True)
                return scaling_warning_owners(paths, (*processes, *descendants))
        except (OSError, psutil.Error):
            continue
    return scaling_warning_owners(paths, processes)


def _chat_panel_expanded(frame, recovery):
    import win32con
    import win32gui
    from macroflow.input.wininput import get_window_info, user32
    from .adventure_recovery import _windows_for

    _, _, hwnd, rect = frame
    content = get_window_info(hwnd)
    root_hwnd = int(user32.GetAncestor(hwnd, 2) or hwnd)
    root = get_window_info(root_hwnd)
    pids = {recovery.lobby.pid, recovery.client.pid}
    if (content is None or content.class_name != 'ApolloRuntimeContentWindow'
            or content.window_rect != rect or root is None
            or root.class_name != 'SSJJ_MainWnd'):
        return None  # A stale frame or rebuilding wrapper is not an executable condition.
    windows = _windows_for(pids, recovery.desktop)
    if windows.get(hwnd) != recovery.lobby.pid or root_hwnd not in windows:
        return None

    try:
        chat_path = (recovery.directory / 'chat' / 'AirAloneChat.exe').resolve()
        children = []
        win32gui.EnumChildWindows(root_hwnd, lambda child, _: children.append(child), None)
        chat = None
        for child in children:
            info = get_window_info(child)
            if info is None:
                return None
            if info.class_name != 'ApolloRuntimeContentWindow':
                continue
            if not info.process_path:
                return None
            child_path = Path(info.process_path).resolve()
            if child_path == chat_path:
                if chat is not None:
                    return None
                chat = child
            elif child_path.name.casefold() == 'airalonechat.exe':
                return None
        if chat is None:
            # A running helper can be between child windows while the layout rebuilds.
            for process in game_processes({'airalonechat.exe'}):
                path = process.exe()
                if not path or Path(path).resolve() == chat_path:
                    return None
            return False
        # Inspect the child's own visibility: hiding/minimizing the parent is
        # not a chat toggle. A maximized wrapper keeps its size when chat hides.
        return bool(win32gui.GetWindowLong(chat, win32con.GWL_STYLE) & win32con.WS_VISIBLE)
    except (win32gui.error, psutil.Error, OSError):
        return None


class ScuffleReply:
    def __init__(self):
        self.code = None
        self.running = False
        self.error = ''

    def receive(self, message):
        name = message.get('functionName')
        if name not in ('callbackStartKingScuffleAfk', 'callbackSyncUserKingScuffle', 'callbackGetClientRpgUserInfo'):
            return
        try:
            values = arguments(message)
        except ValueError:
            return  # 单条推送缺参数不该把整个后台操作判成失败。
        if name == 'callbackStartKingScuffleAfk':
            self.code = values[0] if values else -1
        else:
            bean = values[0] if values else None
            if name == 'callbackGetClientRpgUserInfo' and isinstance(bean, Mapping):
                bean = bean.get('kingScuffleBean')
            if isinstance(bean, Mapping) and 'timeStartAfk' in bean:
                timestamp = bean['timeStartAfk']
                try:
                    self.running = not isinstance(timestamp, bool) and int(timestamp) > 0
                except (TypeError, ValueError, OverflowError):
                    self.running = False

    def stop(self):
        pass  # Bridge failures are reported through invalidate/error.

    def invalidate(self, reason, *, preserve_account=False):
        self.error = str(reason)


def run_background_game_action(kind, *, stopped, wait, progress,
                               wait_timeout_seconds=PLUGIN_WAIT_DEFAULT_SECONDS,
                               block_until_success=False,
                               entry_wait_enabled=False,
                               entry_wait_seconds=PLUGIN_ENTRY_WAIT_DEFAULT_SECONDS,
                               paused_seconds=lambda: 0.0, runtime_options=None,
                               workflow_context=False, guard_context=None, background=True):
    if kind not in ('king_scuffle_afk', 'lobby_popup_cleanup', 'lobby_chat_collapse',
                    'lobby_adventure_open'):
        raise ValueError('未知后台游戏插件')
    if stopped():
        return
    options = plugin_wait_options({"wait_timeout_seconds": wait_timeout_seconds,
                                   "block_until_success": block_until_success,
                                   'entry_wait_enabled': entry_wait_enabled,
                                   'entry_wait_seconds': entry_wait_seconds})
    if options['entry_wait_enabled']:
        if not wait(0) or stopped():
            return
        progress(f"进入插件时等待：{options['entry_wait_seconds']} 秒")
        if not wait(options['entry_wait_seconds']) or stopped():
            return
    wait_timeout_seconds = options["wait_timeout_seconds"]
    def active_now():
        return time.monotonic() - paused_seconds()

    started_at = active_now()
    deadline = started_at + min(PLUGIN_WAIT_DEFAULT_SECONDS, wait_timeout_seconds)
    retry_chat = workflow_context and kind == 'lobby_chat_collapse'
    chat_attempts = 0
    popup_cleanup_replay = workflow_context and kind == 'lobby_popup_cleanup'
    progress(f'开始持续检测及结果确认，时限 {min(PLUGIN_WAIT_DEFAULT_SECONDS, wait_timeout_seconds)} 秒；成功提前结束')

    def refresh_options():
        nonlocal deadline, wait_timeout_seconds
        if runtime_options is None:
            return
        try:
            latest = plugin_wait_options(runtime_options())
        except (OSError, ValueError, TypeError):
            return  # Retain the last valid settings during an incomplete external save.
        wait_timeout_seconds = latest['wait_timeout_seconds']
        deadline = started_at + min(PLUGIN_WAIT_DEFAULT_SECONDS, wait_timeout_seconds)

    recovery = None
    click_attempted = False

    def operation_deadline():
        return deadline

    def wait_active(seconds):
        refresh_options()
        seconds = min(seconds, max(0, operation_deadline() - active_now()))
        result = wait(seconds)
        if not result or stopped():
            return False
        if background and (recovery is None or recovery.desktop is None):
            from .background_policy import minimize_native_game_windows
            minimize_native_game_windows()
        if recovery is not None and recovery.lobby is not None and not recovery.lobby.is_running():
            raise GameConnectionLost('本次游戏大厅进程已关闭')
        if recovery is not None and recovery.client is not None and not recovery.client.is_running():
            raise GameConnectionLost('本次游戏微端进程已关闭')
        return True

    def timed_out():
        refresh_options()
        return active_now() >= operation_deadline()

    def finish_timeout(reason, *, sent=False):
        if sent or click_attempted or options['block_until_success'] or popup_cleanup_replay:
            raise GameRuntimeFailure(
                f'检测等待超时（{min(PLUGIN_WAIT_DEFAULT_SECONDS, wait_timeout_seconds)} 秒）：结果未确认；{reason}；已发送 {int(sent)} 次'
            )
        progress(f'检测等待超时（{wait_timeout_seconds} 秒）：未检测到，已跳过；{reason}')
        return False

    warning = ScalingWarningCloser() if kind == 'lobby_popup_cleanup' else None
    starting_warning_paths = None

    def warning_interrupted():
        return stopped() or game_launch_interrupted() or active_now() >= deadline

    def dismiss_warning(owners, desktop):
        already_pending = warning.pending is not None
        closed = warning.step(owners, desktop, warning_interrupted)
        if warning.pending is not None and not already_pending:
            progress('已发送显示比例警告后台关闭消息，等待窗口消失')
        if closed:
            progress('已确认显示比例警告关闭')
            warning.pending = None  # Continue polling for a later warning from the lobby.
        return warning.pending is not None

    while wait_active(0):
        if timed_out():
            return finish_timeout('未检测到游戏大厅')
        if warning is None:
            pids = [process.pid for process in game_processes({'airlobbypreloader.exe'})]
        else:
            candidates = game_processes(SCALING_WARNING_PROCESS_NAMES)
            pids = []
            for process in candidates:
                try:
                    if process.name().casefold() == 'airlobbypreloader.exe':
                        pids.append(process.pid)
                except psutil.Error:
                    continue
        if stopped():
            return
        if len(pids) > 1:
            raise RuntimeError('检测到多个大厅；插件已停止，未发送操作')
        if pids:
            break
        if warning is not None and not warning_interrupted():
            if warning.pending is not None:
                dismiss_warning({}, None)
            elif candidates:
                if starting_warning_paths is None:
                    starting_warning_paths = _configured_warning_paths()
                if starting_warning_paths:
                    dismiss_warning(scaling_warning_owners(starting_warning_paths, candidates), None)
        if not wait_active(.25):
            return
    else:
        return
    with closing(AdventureRecovery()) as recovery:
        try:
            recovery.bind(pids[0])
        except psutil.NoSuchProcess as exc:
            raise GameConnectionLost('绑定时游戏大厅进程已关闭') from exc
        if not recovery.platform_supported:
            raise RuntimeError('未确认 4399 大厅，未执行后台操作')

        def release_wait(seconds):
            # Mouse-up must be sent before observing pause or executing global guards.
            remaining = max(0., seconds)
            while remaining > 0 and not stopped():
                delay = min(.05, remaining)
                time.sleep(delay)
                remaining -= delay
            return stopped()

        token = SimpleNamespace(is_set=stopped, wait=release_wait)
        if guard_context is not None:
            guard_context.bind(recovery, token, foreground=not background)

        def click(entry, name, hit, frame):
            import pywintypes
            nonlocal click_attempted
            click_attempted = True
            try:
                if background:
                    sent = entry._click(name, hit, frame, token)
                    if not sent and (recovery is None or recovery.desktop is None):
                        try:
                            import win32gui
                            from .foreground_fallback import foreground_click_surface
                            hwnd = frame[2]
                            local = win32gui.ScreenToClient(hwnd, (int(hit['center_x']), int(hit['center_y'])))
                            sent = foreground_click_surface(hwnd, local, token, hold_ms=50)
                        except (OSError, TypeError):
                            sent = False
                else:
                    import win32gui
                    from .foreground_fallback import foreground_click_surface
                    hwnd = frame[2]
                    local = win32gui.ScreenToClient(hwnd, (int(hit['center_x']), int(hit['center_y'])))
                    sent = foreground_click_surface(hwnd, local, token, hold_ms=50)
                return sent
            except InterruptedError:
                raise
            except (OSError, pywintypes.error) as exc:
                raise GameRuntimeFailure(f'{name}后台操作失败：{exc}') from exc

        if kind == 'king_scuffle_afk':
            reply = ScuffleReply()
            bridge = AdventureBridge(reply)
            sent = False
            next_probe = 0.0
            last_discovery_status = None
            discovery_started = time.monotonic()
            try:
                if not wait_active(0):
                    return
                bridge.connect(pids[0])
                progress('正在后台识别账号连接；已进入冒险大厅时无需重复进入，F12 停止')
                while wait_active(0):
                    if bridge.connection_lost is True:
                        raise GameConnectionLost('账号大厅连接已断开')
                    if bridge.error or reply.error:
                        raise GameRuntimeFailure(bridge.error or reply.error)
                    if timed_out():
                        return finish_timeout('未确认账号大厅连接或托管结果', sent=sent)
                    if reply.code is not None:
                        if reply.code != 1 or isinstance(reply.code, bool):
                            # 托管只是后台增益：服务器明确拒绝就跳过这一项，继续后面的工作流。
                            progress(f'服务器拒绝开启乱斗托管（返回码 {reply.code}），已跳过；未重发')
                            return False
                        progress('服务器已确认开启乱斗托管')
                        return True
                    if reply.running:
                        progress('服务器同步确认乱斗托管已在运行')
                        return True
                    if bridge.master_socket is not None and not sent:
                        if stopped():
                            return
                        progress(f'已确认账号连接，识别耗时 {time.monotonic() - discovery_started:.1f} 秒')
                        sent = True
                        bridge.send('master', 'kingScuffleStartAfk', [], token)
                        progress('已发送一次后台托管请求，等待服务器确认')
                    elif not sent:
                        if time.monotonic() >= next_probe:
                            # Wait for this account query before trying another candidate.
                            bridge.probe_master(token)
                            next_probe = time.monotonic() + PROBE_ANSWER_SECONDS
                        status = bridge.master_probe_status
                        if status != last_discovery_status:
                            progress(status)
                            last_discovery_status = status
                    if not wait_active(.25):
                        return
            except (SendContextChanged, psutil.NoSuchProcess) as exc:
                if not stopped():
                    raise GameConnectionLost(f'账号大厅连接已变化：{exc}') from exc
            finally:
                bridge.close()
            return

        if kind == 'lobby_chat_collapse':
            entry = AdventureEntry(template_reference_width=1024, capture_timeout=2)
            if recovery.desktop is not None:
                entry.capture_desktop = recovery.desktop.name
            collapsed_frames = 0
            click_sent_at = None
            last_status = None
            next_status_at = started_at
            progress('仅后台收起右侧聊天面板；不会切前台或进入其他板块')
            while wait_active(0):
                if timed_out():
                    if chat_attempts == _CHAT_MAX_ATTEMPTS:
                        raise GameRuntimeFailure(f'聊天后台收起已尝试 {chat_attempts} 次，结果未确认；{entry.status}')
                    return finish_timeout(str(entry.status), sent=chat_attempts)
                frame = entry._capture(recovery, token)
                if stopped():
                    return
                if timed_out():
                    continue
                if frame is None:
                    collapsed_frames = 0
                else:
                    expanded = _chat_panel_expanded(frame, recovery)
                    if stopped():
                        return
                    if timed_out():
                        continue
                    if expanded is None:
                        collapsed_frames = 0
                        entry.status = '等待绑定游戏窗口及聊天布局稳定，暂不发送点击'
                    elif not expanded:
                        collapsed_frames += 1
                        if collapsed_frames >= 2:
                            progress('连续两次确认右侧聊天面板已收起，后台操作完成')
                            return True
                        entry.status = '检测到聊天面板已收起，等待第二次确认'
                    elif click_sent_at is not None and not retry_chat:
                        collapsed_frames = 0
                        entry.status = '聊天面板仍展开，等待后台收起结果确认；未重发切换点击'
                    else:
                        collapsed_frames = 0
                        if chat_attempts == _CHAT_MAX_ATTEMPTS:
                            entry.status = f'聊天后台收起已尝试 {chat_attempts} 次，持续确认结果；未重发'
                            if not wait_active(1.5):
                                return
                            continue
                        hit = entry._match('聊天', frame)
                        if stopped():
                            return
                        if timed_out():
                            continue
                        if hit is not None:
                            if not click(entry, '聊天', hit, frame):
                                if stopped():
                                    return
                                raise GameRuntimeFailure(f'聊天后台操作未发送：{entry.status}')
                            chat_attempts += 1
                            click_sent_at = active_now()
                            if retry_chat:
                                progress(f'已发送第 {chat_attempts}/{_CHAT_MAX_ATTEMPTS} 次聊天后台收起消息，'
                                         f'{_CHAT_RECHECK_SECONDS} 秒后复查')
                                if not wait_active(max(0, click_sent_at + _CHAT_RECHECK_SECONDS - active_now())):
                                    return
                            else:
                                progress('已发送聊天入口后台收起消息')
                            continue
                        entry.status = '聊天面板仍展开，等待识别聊天入口'
                now = active_now()
                if entry.status != last_status:
                    progress(entry.status)
                    last_status = entry.status
                    next_status_at = now + CHAT_RECHECK_REPORT_SECONDS
                elif click_sent_at is not None and now >= next_status_at:
                    progress(f'{entry.status}；点击后已持续复查 {int(now - click_sent_at)} 秒')
                    next_status_at = now + CHAT_RECHECK_REPORT_SECONDS
                if not wait_active(1.5):
                    return
            return

        if kind == 'lobby_adventure_open':
            import pywintypes

            entry = AdventureEntry(template_reference_width=1024, capture_timeout=2)
            if recovery.desktop is not None:
                entry.capture_desktop = recovery.desktop.name
            move_timeouts = 0
            confirmation_deadline = None
            home_frames = 0
            progress('等待大厅内容窗口，后台点击右侧冒险模式入口')
            while wait_active(0):
                if timed_out():
                    return finish_timeout(str(entry.status), sent=confirmation_deadline is not None)
                surface = entry.find_surface(recovery) if confirmation_deadline is None else None
                if confirmation_deadline is None and surface is None:
                    if not wait_active(1.5):
                        return
                    continue
                if timed_out():
                    continue
                frame = entry._capture(recovery, token)
                if not wait_active(0):
                    return
                home = entry._match('主线关卡', frame) if frame is not None else None
                if not wait_active(0):
                    return
                if timed_out() or confirmation_deadline is not None and active_now() >= confirmation_deadline:
                    continue
                home_frames = home_frames + 1 if home is not None else 0
                if home_frames >= 2:
                    progress('连续两帧确认冒险首页，后台点击结果已确认')
                    return True
                if home is not None or confirmation_deadline is not None:
                    if not wait_active(1.5):
                        return
                    continue
                if surface is not None:
                    # AIR's 1024×650 stage places the right-hand adventure tile here.
                    width, height = surface.client_size
                    local = (round(780 * width / 1024), round(330 * height / 650))
                    if timed_out():
                        return finish_timeout(str(entry.status))
                    try:
                        if background:
                            sent = entry.click_surface(surface, local, token)
                        else:
                            from .foreground_fallback import foreground_click_surface
                            sent = foreground_click_surface(surface.hwnd, local, token, hold_ms=50)
                    except InterruptedError:
                        raise
                    except InterruptedError:
                        raise
                    except BackgroundClickTimeout as exc:
                        if not exc.press_attempted:
                            from .foreground_fallback import foreground_click_surface
                            if background and foreground_click_surface(surface.hwnd, local, token, hold_ms=50):
                                confirmation_deadline = deadline
                                entry.status = '冒险入口后台移动超时，已切到前台点击一次，等待冒险首页确认'
                                progress(entry.status)
                                if not wait_active(1.5):
                                    return
                                continue
                            move_timeouts += 1
                            if move_timeouts == 1 or move_timeouts % 10 == 0:
                                progress(f'冒险入口后台移动消息超时，未发送按下；重新查找窗口后重试（{move_timeouts} 次）')
                        else:
                            confirmation_deadline = deadline
                            phase = '按下' if exc.phase == 'down' else '松开'
                            entry.status = f'冒险入口后台{phase}响应超时，正在确认冒险首页'
                            progress(entry.status)
                        if not wait_active(1.5):
                            return
                        continue
                    except BackgroundClickUnconfirmed as exc:
                        confirmation_deadline = deadline
                        entry.status = f'冒险入口按下已尝试，结果未确认；持续确认首页，未重复点击。{exc}'
                        progress(entry.status)
                        if not wait_active(1.5):
                            return
                        continue
                    except (OSError, pywintypes.error) as exc:
                        raise GameRuntimeFailure(f'冒险模式入口后台操作失败：{exc}') from exc
                    if sent:
                        confirmation_deadline = deadline
                        entry.status = '已发送一次冒险模式入口后台点击，等待冒险首页确认'
                        progress(entry.status)
                if not wait_active(1.5):
                    return
            return

        # These crops are native AIR sprites recorded inside a 1920px desktop,
        # not a 1920px game viewport. AIR's logical stage is 1024px wide.
        # Bound native painting so a stalled renderer cannot block the replay deadline.
        entry = AdventureEntry(template_reference_width=1024, capture_timeout=2)
        private_lobby = recovery.desktop is not None
        if private_lobby:
            entry.capture_desktop = recovery.desktop.name
            progress('已绑定私有桌面大厅，在同一桌面后台读取内容帧')
        frame_seen = False
        clean_lobby_key = None
        news = NewsPopupCloser()
        attempts = {}
        pending_news = False
        native_news_pending = False
        last_capture_status = None
        activity_sent_at = None
        bound_warning_paths = scaling_warning_paths(recovery.directory)
        progress('后台关闭可选资讯，等待精彩活动出现；确认精彩活动关闭后完成')
        while wait_active(0):
            if timed_out():
                if private_lobby and not frame_seen and getattr(entry, 'last_window_sizes', None):
                    raise NoFocusError(f'私有桌面大厅持续未返回有效内容帧，已停止当前步骤：{entry.status}')
                return finish_timeout(f'尚未确认精彩活动关闭；{entry.status}',
                                      sent=attempts.get('精彩活动叉叉', 0) or pending_news or native_news_pending)
            owners = {}
            if warning.pending is None and not warning_interrupted():
                owners = _bound_warning_owners(bound_warning_paths, recovery)
            if dismiss_warning(owners, recovery.desktop) or warning_interrupted():
                clean_lobby_key = None
                if not wait_active(.25):
                    return
                continue
            if not attempts.get('精彩活动叉叉'):
                native_found = news.step(recovery, token, expired=timed_out)
                if timed_out():
                    native_news_pending = native_news_pending or native_found
                    continue
                native_news_pending = native_found
            if native_news_pending:
                clean_lobby_key = None
                progress('已发送独立资讯窗口后台关闭消息，等待窗口消失')
                if not wait_active(1.5):
                    return
                continue
            frame = entry._capture(recovery, token)
            if stopped():
                return
            if timed_out():
                continue
            if frame is not None:
                frame_seen = True
                targets = ('精彩活动叉叉',) if attempts.get('精彩活动叉叉') else ('资讯叉叉', '精彩活动叉叉')
                for name in targets:
                    hit = entry._match(name, frame)
                    if stopped():
                        return
                    if timed_out():
                        break
                    if hit is None:
                        if name == '资讯叉叉':
                            pending_news = False
                        continue
                    clean_lobby_key = None
                    if attempts.get(name):
                        if name != '精彩活动叉叉' or active_now() - activity_sent_at < 5:
                            break
                        # Closing is idempotent, unlike chat/entry toggles. Only
                        # retry against a newly captured and matched close button.
                        if attempts[name] >= 3:
                            entry.status = '精彩活动后台关闭已尝试 3 次仍未关闭，持续确认消失；未继续发送'
                            break
                    if click(entry, name, hit, frame):
                        attempts[name] = attempts.get(name, 0) + 1
                        if name == '精彩活动叉叉':
                            activity_sent_at = active_now()
                        if name == '资讯叉叉':
                            pending_news = True
                        progress(f'已发送{name}后台关闭消息，等待画面确认')
                    else:
                        if stopped():
                            return
                        entry.status = f'{name}后台操作尚未发送，等待重新识别：{entry.status}'
                    break
                else:
                    if attempts.get('精彩活动叉叉'):
                        progress('已确认精彩活动关闭，后台清理完成')
                        return True
                    # Another global handler may already have closed the popup.
                    # A missing cross alone is not proof: require two readable
                    # frames of the same lobby with its existing entry anchor.
                    image = frame[0] if isinstance(frame, tuple) and len(frame) == 4 else None
                    lobby_key = None
                    if image is not None and getattr(image, 'size', 0) and image.std() > 2:
                        try:
                            ready = entry._match('板块_冒险模式', frame) is not None
                        except ValueError:
                            ready = False  # Optional readiness cue is not configured.
                        if stopped():
                            return
                        if timed_out():
                            continue
                        if ready:
                            lobby_key = (frame[2], frame[3], image.shape)
                    if lobby_key is not None and lobby_key == clean_lobby_key:
                        progress('已确认大厅无目标弹窗，后台清理完成')
                        return True
                    clean_lobby_key = lobby_key
                    entry.status = '等待精彩活动关闭或干净大厅确认'
                    if entry.status != last_capture_status:
                        progress(entry.status)
                        last_capture_status = entry.status
            else:
                clean_lobby_key = None
                if entry.status != last_capture_status:
                    progress(entry.status)
                    last_capture_status = entry.status
            if not wait_active(1.5):
                return
