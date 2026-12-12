"""Convert and execute battle inputs through an already bound battle channel."""

import math
from contextlib import contextmanager
from time import monotonic
from typing import Any

from macroflow.core.models import key_sequence_parameters, key_sequence_steps
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.timeline import PlaybackTimeline


# The existing battle channel accepts generic Shift, while the recorder reports either side.
_BATTLE_KEYS = frozenset({16, 20, 32, 49, 50, 65, 68, 69, 80, 83, 87})
_ONE_SHOT_KEYS = frozenset({49, 50, 69, 80})
_LEASE_MS = 150
_LEASE_S = _LEASE_MS / 1000
_RENEW_S = .06
_POLL_S = .01
BATTLE_ACTION_KINDS = frozenset({
    'key', 'key_press', 'key_sequence', 'turn', 'mouse_move', 'mouse_button', 'click', 'recorded_input',
})


class BattleReplayConversionError(ValueError):
    def __init__(self, path: tuple[int, ...], reason: str):
        super().__init__(f"动作 {'.'.join(map(str, path))}：{reason}")


class BattleReplayUnsupported(BattleReplayConversionError):
    """A valid desktop input has no equivalent in the battle channel."""


def convert_battle_replay(actions: list[dict[str, Any]] | dict[str, Any]) -> list[dict[str, Any]]:
    """Return a copy of the input plan, with one-based action paths on rejection.

    Keep original timing and grouping for the playback scheduler. Battle input
    steps use distinct action types so they cannot be mistaken for desktop input.
    """
    if isinstance(actions, dict):
        actions = [actions]
    return [_convert(action, (index,)) for index, action in enumerate(actions, 1)]


def _convert(action, path):
    if not isinstance(action, dict):
        raise BattleReplayConversionError(path, '需要动作对象')
    kind = action.get('type')
    if kind == 'recorded_input':
        steps = action.get('steps')
        if not isinstance(steps, list):
            raise BattleReplayConversionError(path, '录制动作缺少步骤列表')
        return {**action, 'steps': [_convert(step, (*path, i)) for i, step in enumerate(steps, 1)]}
    if kind == 'delay':
        return dict(action)
    if kind in ('key', 'key_press'):
        vk = action.get('vk')
        try:
            battle_vk = int(vk)
        except (TypeError, ValueError, OverflowError):
            raise BattleReplayConversionError(path, f'无效的按键（VK={vk}）') from None
        if not 1 <= battle_vk <= 255:
            raise BattleReplayConversionError(path, f'无效的按键（VK={vk}）')
        if battle_vk in (160, 161):
            battle_vk = 16
        if battle_vk not in _BATTLE_KEYS:
            raise BattleReplayUnsupported(path, f'战斗通道不支持按键（VK={vk}）')
        return {**action, 'type': f'battle_{kind}', 'battle_vk': battle_vk}
    if kind == 'key_sequence':
        try:
            keys, _, _ = key_sequence_parameters(action)
        except ValueError as exc:
            raise BattleReplayConversionError(path, str(exc)) from None
        return {**action, 'type': 'battle_key_sequence', 'steps': [
            _convert(step, (*path, i)) for i, step in enumerate(key_sequence_steps(keys), 1)
        ]}
    if kind == 'turn':
        return {**action, 'type': 'battle_turn'}
    if kind == 'mouse_move':
        if action.get('mode') != 'relative':
            raise BattleReplayUnsupported(path, '绝对坐标移动不能转换为战斗转向')
        return {**action, 'type': 'battle_turn', 'steps': 1, 'duration_ms': 0}
    if kind == 'mouse_button':
        mode = action.get('mode')
        if mode != 'relative' and (mode is not None or 'x' in action or 'y' in action):
            raise BattleReplayUnsupported(path, '绝对坐标按键不能转换为战斗开火')
        if action.get('button', 'left') != 'left':
            raise BattleReplayUnsupported(path, '战斗开火仅支持鼠标左键')
        return {**action, 'type': 'battle_fire'}
    if kind == 'click':
        if action.get('pos_mode') != 'current':
            raise BattleReplayUnsupported(path, '坐标点击不能转换为战斗开火')
        if action.get('button', 'left') != 'left':
            raise BattleReplayUnsupported(path, '战斗开火仅支持鼠标左键')
        return {**action, 'type': 'battle_fire_press'}
    if kind in {'scroll', 'scroll_sequence', 'repeat_click', 'text', 'comment'}:
        raise BattleReplayUnsupported(path, f'战斗回放不支持动作 {kind!r}')
    raise BattleReplayConversionError(path, f'战斗回放不支持动作 {kind!r}')


def run_battle_replay(actions, channel):
    """Replay one preflighted action list, then release all of its input."""
    plan = convert_battle_replay(actions)
    replay = BattleReplay(channel)
    try:
        replay.run(plan)
    finally:
        replay.release()


def bound_battle_pid(hwnd):
    """Identify an explicitly bound battle window without searching for other targets."""
    if not hwnd:
        return None
    import psutil
    import pywintypes
    import win32gui
    import win32process
    from .ssjj_input_hooks import BATTLE_EXE

    try:
        if win32gui.GetClassName(hwnd) == 'UnityWndClass':
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if psutil.Process(pid).name().casefold() == BATTLE_EXE.casefold():
                return pid
    except (pywintypes.error, psutil.Error):
        return None
    return None


@contextmanager
def open_player_battle_replay(player, hwnd, pid):
    """Keep the reader and input session together for one player sequence."""
    from .background_policy import background_binding
    from .memory_plugin import import_plugin
    from .ssjj_rift_input import open_desktop_input

    with background_binding(player, '战斗键鼠回放'), import_plugin().SSJJReader() as reader:
        if reader.pid != pid:
            raise RuntimeError('绑定窗口与 SSJJ 战斗进程不一致')
        channel = open_desktop_input(player, reader, reader.snapshot_stable().map_id, expected_hwnd=hwnd)
        try:
            yield BattleReplay(channel)
        finally:
            channel.close()


class BattleReplay:
    def __init__(self, channel):
        self.channel = channel
        self.player = channel.player
        self.held_keys = {}
        self.firing = False
        self.renew_at = math.inf

    @property
    def holding(self):
        return bool(self.held_keys or self.firing)

    def release(self):
        self.held_keys.clear()
        self.firing = False
        self.renew_at = math.inf
        self.channel.release()

    def _check(self):
        if self.player.paused:
            self.player.stop_event.set()
        if self.player.stop_event.is_set():
            raise PlaybackStopped()
        now = monotonic()
        if now < self.renew_at:
            return
        if now >= self.renew_at + _LEASE_S - _RENEW_S:
            raise RuntimeError('战斗输入续期已超时')
        self.channel.validate_replay()
        for vk in dict.fromkeys(self.held_keys.values()):
            if vk not in _ONE_SHOT_KEYS:
                self.channel.key(vk, True)
        if self.firing and not self.channel.combat(fire=True, lease_ms=_LEASE_MS):
            raise PlaybackStopped()
        self.renew_at = now + _RENEW_S

    def wait(self, seconds):
        deadline = monotonic() + max(0., seconds)
        while True:
            self._check()
            now = monotonic()
            if now >= deadline:
                return
            self.player.stop_event.wait(min(_POLL_S, deadline - now, self.renew_at - now))

    def _await_receipt(self, received, started, message):
        deadline = started + _LEASE_S
        while monotonic() < deadline:
            self._check()
            status = self.channel.replay_status()
            if monotonic() < deadline and received(status):
                return
            self.player.stop_event.wait(min(_POLL_S, max(0., deadline - monotonic())))
        self._check()
        raise RuntimeError(message)

    def _await_press_frame(self, started):
        # The collector counts at frame entry. The next frame after that entry
        # establishes that a whole frame ran after the press was armed.
        first_frame = self.channel.replay_status()['frames']
        self._await_receipt(lambda status: status['frames'] >= first_frame + 2, started,
                            '战斗输入帧未确认按键或开火')

    def _key(self, source_vk, battle_vk, down):
        if down:
            if source_vk in self.held_keys:
                return
            already_down = battle_vk in self.held_keys.values()
            self.held_keys[source_vk] = battle_vk
            if already_down:
                return
            self.channel.validate_replay()
            started = monotonic()
            self.channel.key(battle_vk, True)
            if battle_vk not in _ONE_SHOT_KEYS:
                self.renew_at = min(self.renew_at, started + _RENEW_S)
            self._await_press_frame(started)
        else:
            self.held_keys.pop(source_vk, None)
            if battle_vk not in self.held_keys.values():
                self.channel.key(battle_vk, False)
            self._reset_idle_renewal()

    def _fire(self, down):
        if down == self.firing:
            return
        if down:
            self.channel.validate_replay()
            started = monotonic()
            if not self.channel.combat(fire=True, lease_ms=_LEASE_MS):
                raise PlaybackStopped()
            self.firing = True
            self.renew_at = min(self.renew_at, started + _RENEW_S)
            self._await_press_frame(started)
        else:
            self.channel.release_combat()
            self.firing = False
            self._reset_idle_renewal()

    def _reset_idle_renewal(self):
        if not self.firing and not any(vk not in _ONE_SHOT_KEYS for vk in self.held_keys.values()):
            self.renew_at = math.inf

    def _turn(self, action):
        dx, dy = int(action.get('dx', 0)), int(action.get('dy', 0))
        count = max(1, min(500, int(action.get('steps', 1))))
        duration = _seconds(action.get('pulse_duration_ms', action.get('duration_ms', 10)))
        started = monotonic()
        previous_x = previous_y = 0
        for index in range(1, count + 1):
            self._check()
            x, y = round(dx * index / count), round(dy * index / count)
            if (x, y) != (previous_x, previous_y):
                sent = monotonic()
                command = self.channel.turn(x - previous_x, y - previous_y)
                if type(command) is not int or command <= 0:
                    raise RuntimeError('战斗转向未收到输入确认')
                self._await_receipt(lambda status: status['lastTurn'] == command, sent,
                                    '战斗输入帧未确认转向')
            previous_x, previous_y = x, y
            self.wait(started + duration * index / count - monotonic())

    def _key_sequence(self, action):
        _, interval, cycle = key_sequence_parameters(action)
        while True:
            started = monotonic()
            previous = None
            for step in action['steps']:
                if previous and previous != 'delay' and step['type'] != 'delay':
                    self.wait(interval / 1000)
                self.execute(step)
                previous = step['type']
            if not cycle:
                return
            self.wait(started + cycle - monotonic())

    def execute(self, action):
        """Dispatch one converted action, with held inputs kept across rows."""
        self._check()
        kind = action['type']
        if kind == 'battle_key':
            self._key(int(action['vk']), action['battle_vk'], bool(action.get('down', True)))
        elif kind == 'battle_key_press':
            source_vk, battle_vk = int(action['vk']), action['battle_vk']
            started = monotonic()
            self._key(source_vk, battle_vk, True)
            self.wait(started + _seconds(action.get('hold_ms', 30)) - monotonic())
            self._key(source_vk, battle_vk, False)
        elif kind == 'battle_fire':
            self._fire(bool(action.get('down', True)))
        elif kind == 'battle_fire_press':
            started = monotonic()
            self._fire(True)
            self.wait(started + _seconds(action.get('hold_ms', 30)) - monotonic())
            self._fire(False)
        elif kind == 'battle_turn':
            self._turn(action)
        elif kind == 'delay':
            self.wait(_seconds(action.get('ms', 100)))
        elif kind == 'recorded_input':
            self.run(action['steps'])
        elif kind == 'battle_key_sequence':
            self._key_sequence(action)

    def run(self, plan):
        if not plan:
            return
        timeline = PlaybackTimeline(monotonic, self.wait)
        timeline.start(_seconds(plan[0].get('recorded_at_ms') or 0) * 1000)
        for action in plan:
            self._check()
            if 'recorded_at_ms' in action:
                timeline.wait_until(_seconds(action['recorded_at_ms'] or 0) * 1000)
            else:
                self.wait(_seconds(action.get('delay_ms', 0)))
            self.execute(action)
            if action['type'] in ('delay', 'recorded_input'):
                timeline.mark_boundary()


def _seconds(milliseconds):
    value = float(milliseconds) / 1000
    if not math.isfinite(value):
        raise ValueError('战斗回放时间必须为有限数值')
    return max(0., value)
