"""Observe a death and respawn in the same Mojin battle for script playback."""
from importlib import import_module
from time import monotonic

from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
from macroflow.execution.memory_plugin import MemoryPluginUnavailable, import_plugin
from macroflow.execution.ssjj_navigation import RouteActorDead
from tools.ssjj_mojin_attack import MAP_ID, _BattleEnded, read_frame

from .control import PlaybackStopped


POLL_SECONDS = .1
REATTACH_SECONDS = 1
RESPAWN_TIMEOUT_SECONDS = 90


class MojinRespawn:
    def __init__(self):
        self.reader = None
        self.session = None
        self.tick = None
        self._memory = None
        self._pve = None
        self._next_poll = 0.0

    def close(self):
        if self.reader is not None:
            reader, self.reader = self.reader, None
            reader.close()

    def _sample(self):
        if self._memory is None:
            try:
                self._memory = import_plugin()
            except MemoryPluginUnavailable:
                self._next_poll = monotonic() + REATTACH_SECONDS
                return None
            self._pve = import_module('.ssjj_pve', self._memory.__name__)
        try:
            if self.reader is None:
                self.reader = self._memory.SSJJReader()
            if self.reader.map_id() != MAP_ID:
                raise _BattleEnded('地图已变化')
            return read_frame(self.reader, self._pve, include_enemies=False)
        except self._memory.SnapshotChanged:
            pass
        except (self._memory.GameUnavailable, OSError, _BattleEnded) as exc:
            if self.session is not None:
                raise RuntimeError('摸金战斗状态已变化，停止当前脚本') from exc
            self.close()
            self._next_poll = monotonic() + REATTACH_SECONDS
        return None

    def _check_bound_battle(self, frame):
        if frame.session != self.session or not frame.playing:
            raise RuntimeError('摸金战斗已结束或切换，停止当前脚本')

    def _check_foreground(self):
        if not self.reader.is_foreground():
            raise RuntimeError('摸金战斗窗口已离开前台，停止当前脚本')

    @staticmethod
    def _check_stop(player):
        if desktop_key_down(VK_F12):
            player.stop()
            raise PlaybackStopped()

    def checkpoint(self, player):
        now = monotonic()
        if now < self._next_poll:
            return
        self._next_poll = now + POLL_SECONDS
        self._check_stop(player)
        frame = self._sample()
        if frame is None:
            return
        if self.session is None:
            if not frame.playing or not frame.session[-1] or not self.reader.is_foreground():
                return
            self.session = frame.session
        self._check_bound_battle(frame)
        self._check_foreground()
        if self.tick is not None and frame.tick < self.tick:
            raise RuntimeError('摸金战斗状态已变化，停止当前脚本')
        self.tick = frame.tick
        if not frame.alive:
            raise RouteActorDead('摸金角色已死亡')

    def wait_for_respawn(self, player):
        until = monotonic() + RESPAWN_TIMEOUT_SECONDS
        tick = self.tick
        player._log_event('摸金角色已死亡，等待本局复活。')
        while monotonic() < until:
            player.wait_while_paused()
            if monotonic() >= until:
                break
            self._check_stop(player)
            self._check_foreground()
            frame = self._sample()
            if frame is not None:
                self._check_bound_battle(frame)
                if frame.tick < tick:
                    raise RuntimeError('摸金战斗状态已变化，停止当前脚本')
                if frame.tick > tick:
                    tick = frame.tick
                    if frame.alive and frame.grounded and frame.cursor_locked:
                        self._check_foreground()
                        self.tick = tick
                        player._log_event('摸金角色已复活，从当前脚本第一条重跑。')
                        return
            if player.stop_event.wait(POLL_SECONDS):
                raise PlaybackStopped()
        raise RuntimeError('等待摸金角色复活超时')
