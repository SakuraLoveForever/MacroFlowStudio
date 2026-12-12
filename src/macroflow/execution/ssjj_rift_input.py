"""Process-local input for an explicitly owned and isolated Unity battle."""

import math
from pathlib import Path
import time

from .adventure_background_guard import BattleGuardCleanupPending, BattleSessionDetach, frida_native_deadline
from .adventure_battle_exit import initialized_battle_launch
from .player.control import PlaybackStopped
from .ssjj_input_hooks import desktop_battle
from .ssjj_navigation import PULSE_MAX, RouteContext, _valid


_FRAME_PULSE_WINDOW = .06


class ProcessInputFailed(RuntimeError):
    """The collector or its receipt protocol failed; retire this input owner."""


class _ProcessRoute(RouteContext):
    single_frame_turns = True  # The collector applies each turn delta exactly once.

    def __init__(self, player, reader, map_id, process, background_check, detach, *, checkpoint_check=None):
        # Reuse the navigation protocol's waiting and logging without the desktop input watchdog.
        self.player, self.reader, self.map_id = player, reader, map_id
        self.process, self._background_check, self._detach = process, background_check, detach
        self._checkpoint_check = checkpoint_check
        self._exports = None
        self._walk_key = self._walk_command = None
        self._forward_command = None
        self._turn_command = None
        self.turn_cancelled = False
        self._key_request = None
        self._key_request_sequence = 0
        self._armed = self._closed = False
        self.combat_enabled = False

    def enable_combat(self):
        """Enable combat before route calibration so pitch keeps one convention."""
        if not self.combat_enabled:
            with frida_native_deadline(.5):
                if self._exports.enable_combat().get('enabled') is not True:
                    raise RuntimeError('战斗端未确认后台输入通道')
            self.combat_enabled = True

    def require_foreground(self, *, activate=False):
        if not self.process.is_running():
            raise RuntimeError('原战斗进程已退出，停止后台导航')
        if self._background_check() is not True:
            raise RuntimeError('未确认本局后台隔离，停止导航输入')

    def checkpoint(self):
        if self.player.paused or self.player.stop_event.is_set():
            self.release()
        try:
            if self._checkpoint_check is None:
                self.player.wait_while_paused()
            else:
                self._checkpoint_check()
            if self.player.stop_event.is_set():
                raise PlaybackStopped()
            self.require_foreground()
        except Exception:
            self.release()
            raise

    def cancel_turn(self):
        """Revoke navigation input without interrupting the independent fire lease."""
        self._walk_key = self._walk_command = None
        self._forward_command = None
        if self._armed and self.process.is_running():
            with frida_native_deadline(.5):
                result = self._exports.revoke_route_input()
                if result.get('disarmed') is not True:
                    raise RuntimeError('未收到战斗端输入取消确认')
            receipt = result.get('last')
            self.turn_cancelled = (isinstance(receipt, dict) and self._turn_command is not None
                                   and receipt.get('id') == self._turn_command
                                   and receipt.get('turnRequested') is True
                                   and receipt.get('turnApplied') is False
                                   and receipt.get('reason') in ('disarmed', 'expired'))
        self._armed = False

    def release(self):
        try:
            self.cancel_turn()
        finally:
            try:
                self.release_combat()
            finally:
                if self.combat_enabled and self.process.is_running():
                    with frida_native_deadline(.5):
                        if self._exports.release_user_keys().get('released') is not True:
                            raise RuntimeError('未收到战斗端按键释放确认')

    def move(self, *, forward=False, backward=False, jump=False, slow_walk=False, dx=0, dy=0, lease_seconds=PULSE_MAX):
        """Return True on release only for a confirmed zero-frame walk command."""
        if (any(type(flag) is not bool for flag in (forward, backward, jump, slow_walk)) or
                forward and backward or jump and not forward or slow_walk and (not forward or jump)
                or not 0 < lease_seconds <= (.24 if self.combat_enabled and forward and not jump else PULSE_MAX)
                or any(type(value) is not int or abs(value) > (32767 if self.combat_enabled else 4096) for value in (dx, dy))):
            raise ValueError('战斗端移动请求超出输入限制')
        if not (forward or backward or dx or dy):
            if self._walk_key is not None:
                command_id = self._walk_command
                self._walk_key = self._walk_command = None
                if self.process.is_running():
                    with frida_native_deadline(.5):
                        release = self._exports.release_route_keys()
                        if release.get('released') is not True:
                            raise RuntimeError('未收到战斗端方向键释放确认')
                    receipt = release.get('last')
                    if (command_id is not None and isinstance(receipt, dict)
                            and type(receipt.get('id')) is int and receipt['id'] == command_id
                            and type(receipt.get('frames')) is int and receipt['frames'] == 0
                            and receipt.get('turnRequested') is False
                            and receipt.get('reason') in ('released', 'expired')):
                        return True
            return
        keys = ['W'] if forward else ['S'] if backward else []
        if jump:
            keys.append('Space')
        if slow_walk:
            keys.append('CapsLock')
        if not keys:
            # A turn is applied once by the collector. A short walk budget can
            # expire before the next frame even though no movement is armed.
            lease_seconds = PULSE_MAX
        command_id = self._send(keys, dx, -dy if self.combat_enabled else dy, max(1, math.ceil(min(lease_seconds, .24 if self.combat_enabled else PULSE_MAX) * 1000)))
        if command_id:
            if dx or dy:
                self._turn_command, self.turn_cancelled = command_id, False
            self._walk_key = 87 if forward else 83 if backward else None
            self._walk_command = command_id if self._walk_key is not None and not (jump or dx or dy) else None
            self._forward_command = self._walk_command if forward else None

    def forward_received(self):
        command = self._forward_command
        if command is None or not self.process.is_running():
            return False
        try:
            with frida_native_deadline(.5):
                status = self._exports.status()
        except (OSError, RuntimeError):
            return False
        if not isinstance(status, dict) or status.get('failure') is not None:
            return False
        return any(isinstance(receipt, dict) and type(receipt.get('id')) is int and receipt['id'] == command
                   and receipt.get('turnRequested') is False
                   and type(receipt.get('frames')) is int and receipt['frames'] > 0
                   for receipt in (status.get('route'), status.get('last')))

    def pulse_once(self, *, backward):
        """Allow at most one collector frame to retry a released precision walk."""
        if self._walk_key is not None:
            raise RuntimeError('方向键尚未释放，不能补发单帧点按')
        command = self._send(['S' if backward else 'W'], 0, 0, None, frame_pulse=True)
        if command:
            self._walk_key = 83 if backward else 87
            self._forward_command = None if backward else command
            return _FRAME_PULSE_WINDOW
        return 0.0

    def _send(self, keys, dx, dy, lease_ms, *, frame_pulse=False):
        try:
            if frame_pulse:
                if self.player.stop_event.is_set():
                    raise PlaybackStopped()
                if self.player.paused:
                    self.release()
                    return False
                self.require_foreground()
            else:
                self.checkpoint()
            sample = self.reader.snapshot_stable()
            _valid(sample, self.map_id)
            if frame_pulse and sample.on_ground is not True:
                self.release()
                return False
            self.require_foreground()
            if self.player.stop_event.is_set():
                raise PlaybackStopped()
            if not self.player.paused:
                self._armed = True
                with frida_native_deadline(.5):
                    command_id = (self._exports.set_route_pulse(keys[0]) if frame_pulse else
                                  self._exports.set_route_input(keys, dx, dy, lease_ms))
                    if type(command_id) is not int or command_id <= 0:
                        raise RuntimeError('未收到战斗端导航输入确认')
                if not frame_pulse or not (self.player.paused or self.player.stop_event.is_set()):
                    return command_id
                if self.player.stop_event.is_set():
                    raise PlaybackStopped()
        except Exception:
            self.release()
            raise
        self.release()
        return False

    def select_backpack(self, slot, *, timeout_seconds=10):
        """后台排队换包；游戏帧内检查换包条件，并读当前背包确认。"""
        if type(slot) is not int or not 1 <= slot <= 5:
            raise ValueError('背包编号须为1至5')
        self.checkpoint()
        deadline = time.monotonic() + timeout_seconds
        try:
            while True:
                before = time.monotonic()
                self.checkpoint()
                deadline += time.monotonic() - before
                with frida_native_deadline(.5):
                    if self._exports.queue_backpack(slot).get('accepted') is not True:
                        raise RuntimeError('未收到后台换包排队确认')
                    status = self._exports.backpack_status()
                if status.get('state') == 'confirmed' and status.get('current') == slot:
                    return slot
                if status.get('error'):
                    raise RuntimeError(status['error'])
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'后台切换背包{slot}超时：{status.get("state")}')
                time.sleep(.02)
        finally:
            with frida_native_deadline(.5):
                self._exports.cancel_backpack()

    def key(self, vk, down):
        names = {87: 'W', 83: 'S', 65: 'A', 68: 'D', 32: 'Space', 16: 'Shift',
                 20: 'CapsLock', 69: 'E', 80: 'P', 49: 'One', 50: 'Two',
                 51: 'Three', 52: 'Four', 53: 'Five', 54: 'Six', 86: 'V', 67: 'C'}
        if type(vk) is not int or vk not in names or type(down) is not bool:
            raise ValueError('不支持的战斗端按键')
        if not self.process.is_running() and not down:
            return
        if down:
            self.checkpoint()
            if self.player.paused:
                self.release()
                return
        with frida_native_deadline(.5):
            if self._exports.set_user_key(names[vk], down).get('accepted') is not True:
                raise RuntimeError('未收到战斗端按键确认')

    def queue_key(self, vk):
        """Queue one AddKey on the next game collector frame, without a held key."""
        names = {49: 'One', 50: 'Two', 51: 'Three', 52: 'Four', 53: 'Five', 54: 'Six',
                 69: 'E', 80: 'P', 86: 'V', 67: 'C'}
        if type(vk) is not int or vk not in names:
            raise ValueError('不支持的战斗端单次按键')
        self.checkpoint()
        if self.player.paused:
            self.release()
            return
        if self._key_request is None:
            self._key_request_sequence += 1
            self._key_request = (vk, self._key_request_sequence)
        if self._key_request[0] != vk:
            raise RuntimeError('上一条战斗端单次按键尚未确认')
        with frida_native_deadline(.5):
            result = self._exports.queue_user_key(names[vk], self._key_request[1])
            if result.get('accepted') is not True or type(result.get('id')) is not int or result['id'] <= 0:
                raise ProcessInputFailed('未收到战斗端单次按键确认')
        self._key_request = None
        return result['id']

    def queued_key_status(self, command):
        with frida_native_deadline(.5):
            result = self._exports.queued_key_status()
        if isinstance(result, dict) and (result.get('state') == 'fault' or result.get('failure') is not None):
            raise ProcessInputFailed(f'战斗端单次按键消费失败：{result.get("failure") or "collector fault"}')
        if not isinstance(result, dict) or result.get('id') != command:
            raise ProcessInputFailed('战斗端单次按键回执与当前动作不一致')
        if result.get('state') not in ('queued', 'in-flight', 'applied', 'cancelled', 'expired'):
            raise ProcessInputFailed(f'战斗端单次按键回执状态无效：{result.get("state")}')
        return result.get('state')

    def cancel_queued_key(self, command):
        with frida_native_deadline(.5):
            result = self._exports.cancel_queued_key(command)
        if result.get('state') in ('in-flight', 'applied'):
            return result['state']
        if result.get('cancelled') is not True:
            raise ProcessInputFailed('未收到战斗端单次按键取消确认')
        return result.get('state')

    def combat(self, *, fire, skill=False, lease_ms=150):
        self.checkpoint()
        if self.player.paused:
            self.release_combat()
            return False
        with frida_native_deadline(.5):
            result = self._exports.set_combat_input(fire, skill, lease_ms)
        if not isinstance(result, dict) or result.get('armed') is not True:
            self.release()
            raise RuntimeError('未收到战斗端攻击输入确认')
        if self.player.stop_event.is_set() or self.player.paused:
            self.release()
            if self.player.stop_event.is_set():
                raise PlaybackStopped()
            return False
        return True

    def release_combat(self):
        if self.combat_enabled and self._exports is not None and self.process.is_running():
            with frida_native_deadline(.5):
                if self._exports.release_combat_input().get('released') is not True:
                    raise RuntimeError('未收到战斗端攻击释放确认')

    def turn(self, dx, dy):
        # ComputeRotate consumes collector Y with the inverse Windows mouse sign.
        command = self._send([], dx, -dy, 150)
        if command:
            self._turn_command, self.turn_cancelled = command, False
        return command

    def validate_replay(self):
        self.require_foreground()
        _valid(self.reader.snapshot_stable(), self.map_id)

    def replay_status(self):
        self.require_foreground()
        with frida_native_deadline(.5):
            status = self._exports.status()
        if status.get('failure') is not None:
            raise RuntimeError(f'战斗输入已停止：{status["failure"]}')
        return status

    def brake(self):
        self.release()
        try:
            self._send(['Shift'], 0, 0, 45)
            self.wait(ms=45)
        finally:
            self.release()

    def close(self):
        if self._closed:
            return
        try:
            try:
                self.release()
            finally:
                if self._exports is not None and self.process.is_running():
                    with frida_native_deadline(.5):
                        result = self._exports.dispose()
                        if result.get('disarmed') is not True or result.get('disposed') is not True:
                            raise RuntimeError('未收到战斗端输入脚本停止确认')
        except Exception:
            if self.process.is_running():
                raise
        finally:
            if not self._detach.wait():
                pending = BattleGuardCleanupPending('战斗端输入脚本尚未完成分离')
                pending.retirement = self._detach
                raise pending
            self._closed = True


def open_desktop_input(player, reader, map_id, *, expected_hwnd=None, checkpoint_check=None):
    """Normal-desktop background navigation for one verified battle instance.

    The live client keeps running while its window is unfocused, and the proven
    Mono input channel still moves the character there, so this path uses that
    channel. The Windows keyboard-state hooks were tested and could not drive
    this client's movement; they remain a diagnostic tool, not an input backend.
    """
    if player.stop_event.is_set():
        raise PlaybackStopped()
    process, hwnd = desktop_battle(reader.pid)
    if expected_hwnd is not None and hwnd != expected_hwnd:
        raise RuntimeError('后台战斗窗口与脚本绑定窗口不一致')

    def same_window():
        if expected_hwnd is None:
            return process.is_running()
        import pywintypes
        import win32gui
        import win32process

        try:
            return (win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid
                    and win32gui.GetClassName(hwnd) == 'UnityWndClass')
        except pywintypes.error:
            return False

    context = _open_process_input(player, reader, map_id, process, same_window,
                                  checkpoint_check=checkpoint_check)
    try:
        context.enable_combat()
        return context
    except BaseException:
        context.close()
        raise


def open_unity_route_input(player, reader, map_id, *, process, room, background_check):
    """Build a Rift navigation context only for the initialized, isolated room process."""
    if player.stop_event.is_set():
        raise PlaybackStopped()
    if not process.is_running() or reader.pid != process.pid or not initialized_battle_launch(process, room):
        raise RuntimeError('无法确认本局后台导航的房间和战斗进程')
    if background_check() is not True:
        raise RuntimeError('未确认本局后台隔离，停止导航输入')
    return _open_process_input(player, reader, map_id, process, background_check)


def _open_process_input(player, reader, map_id, process, background_check, *, checkpoint_check=None):
    import frida

    source = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
    with frida_native_deadline(4):
        session = frida.attach(process.pid)
    # Until revalidated, detach even if the original PID has disappeared.
    detach = BattleSessionDetach(session, None)
    context = _ProcessRoute(player, reader, map_id, process, background_check, detach,
                            checkpoint_check=checkpoint_check)
    try:
        context.checkpoint()
        detach.process = process
        with frida_native_deadline(3):
            script = session.create_script(source)
            script.load()
            context._exports = script.exports_sync
        deadline = time.monotonic() + 2
        while True:
            context.checkpoint()
            with frida_native_deadline(.5):
                status = context._exports.status()
            if status.get('failure') is not None:
                raise RuntimeError(f'战斗端输入脚本初始化失败：{status["failure"]}')
            if type(status.get('frames')) is int and status['frames'] > 0:
                return context
            if time.monotonic() >= deadline:
                raise RuntimeError('未收到本局战斗端输入帧确认')
            context.wait(ms=25)
    except BaseException:
        context.close()
        raise


def open_workspace_input(player, reader, map_id, *, process, background_check, checkpoint_check=None):
    if reader.pid != process.pid or background_check() is not True:
        raise RuntimeError('无法确认私有桌面的战斗进程')
    from .ssjj_workspace_input import protect_workspace_cursor
    guard = protect_workspace_cursor(process)

    def protected():
        return guard.valid() and background_check() is True

    context = _open_process_input(player, reader, map_id, process, protected,
                                  checkpoint_check=checkpoint_check)
    try:
        context.enable_combat()
        return context
    except BaseException:
        context.close()
        raise
