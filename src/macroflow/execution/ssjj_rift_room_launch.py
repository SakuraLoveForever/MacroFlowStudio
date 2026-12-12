"""Bind private Unity startup to one authenticated Rift room visit."""

from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

import psutil

from .adventure_battle_exit import AdventureBattleExit, BattleProcessPending
from .adventure_rooms import JOIN_REQUESTS, _account_number
from .ssjj_rift_background import RiftBackground


class OwnedRiftProcessPending(BattleProcessPending):
    """The exact private launch or its native exit is still being resolved."""


class BorrowedBattleProtection:
    """Let the room launcher retain startup protection through physical exit."""

    def __init__(self, launch):
        self.launch = launch

    @property
    def process(self):
        return self.launch.process

    def protect(self, pid):
        return self.launch.protect(pid)

    def close(self):
        return True


def _account(session):
    return _account_number(session.identity), _account_number((session.raw_player or {}).get('uid'))


def _character(session, local):
    shard = session.report_shard
    if local is None or local >= 100_000_000 or shard is None:
        return None
    region, operator = (_account_number(value, minimum=0) for value in shard)
    if region is None or region >= 10_000 or operator is None:
        return None
    value = operator * 1_000_000_000_000 + region * 100_000_000 + local
    return value if value < 2**63 else None


@dataclass(frozen=True)
class LeftoverLaunch:
    air: object
    micro: object
    launcher: object
    unity: object
    desktop_name: str
    room: int
    character: int

    def current(self, session, desktop):
        from .ssjj_private_desktop import owns_private_unity_windows

        local = self.character % 100_000_000
        return (desktop.name == self.desktop_name and _account(session)[0] in (None, local)
                and (session.report_shard is None or _character(session, local) == self.character)
                and all(member.current() for member in (self.air, self.micro, self.launcher, self.unity))
                and self.unity.process.parent() == self.launcher.process and self.launcher.process.parent() is None
                and owns_private_unity_windows(self.unity.process, desktop))


def leftover_launch(process, lobby, desktop):
    """Identify an abandoned launcher and its exact private Unity boot."""
    from .adventure_recovery import _windows_for
    from .ssjj_rift_launch import _boot_identity, _ProcessIdentity, installation

    installed = installation(lobby)
    unity = _ProcessIdentity.read(process)
    launcher = _ProcessIdentity.read(process.parent())
    if (unity.path != installed.unity_path or launcher.path != installed.launcher_path
            or not installed.air.created <= launcher.created <= unity.created
            or launcher.process.parent() is not None or not _windows_for({launcher.pid}, desktop)):
        return None
    args = process.cmdline()
    if args.count('--la') != 1 or args.index('--la') == len(args) - 1:
        return None
    room, character, zoo = _boot_identity(args[args.index('--la') + 1])
    if zoo != 1 or not character % 100_000_000:
        return None
    return LeftoverLaunch(installed.air, installed.micro, launcher, unity, desktop.name, room, character)


def _connection(bridge):
    master, rpg = bridge.master_socket, bridge.rpg_socket
    return bridge.session, master, bridge.socket_tokens.get(master), rpg, bridge.socket_tokens.get(rpg)


@dataclass(frozen=True)
class _Attempt:
    bridge: object = field(repr=False)
    session: object = field(repr=False)
    target: dict = field(repr=False)
    native: object = field(repr=False)
    master: str = field(repr=False)
    master_token: int = field(repr=False)
    rpg: str = field(repr=False)
    rpg_token: int = field(repr=False)
    account: tuple[int, int] = field(repr=False)
    character: int = field(repr=False)
    room: str
    previous_return: float | None

    @property
    def connection(self):
        return self.native, self.master, self.master_token, self.rpg, self.rpg_token


class RiftRoomLaunch:
    def __init__(self, lobby):
        self.lobby = lobby
        self.background = RiftBackground(lobby)
        self._lock = RLock()
        self.attempt = self._bound_process = None
        self._started = False

    def prepare(self):
        if not self.background.prepare():
            raise RuntimeError('次元裂隙后台启动保护未就绪')
        return True

    def arm(self, bridge, session, target):
        """Pin one validated join immediately before the native post."""
        with self._lock:
            connection = _connection(bridge)
            account = _account(session)
            character = _character(session, account[0])
            if (self.attempt is not None or bridge.pid != self.lobby.pid or not bridge.rpg_authenticated
                    or None in (*connection, *account, character) or not session.running
                    or session.phase != 'joining' or session.target is not target or session.pending is None
                    or session.pending[0] not in JOIN_REQUESTS):
                return False
            self.attempt = _Attempt(bridge, session, target, *connection, account, character, target['roomId'],
                                    session.battle_returned_at)
            bridge.battle_engine = None
            try:
                return self.background.arm(self.attempt.room, character)
            finally:
                if self.background.has_attempt is False:
                    self.attempt = None

    def same_connection(self, bridge, session, *, returning=False):
        """Check the pinned incarnation without taking the bridge or session lock."""
        attempt = self.attempt
        if (attempt is None or attempt.bridge is not bridge or attempt.session is not session
                or bridge.pid != self.lobby.pid or not bridge.rpg_authenticated):
            return False
        local, uid = _account(session)
        native, *sockets = _connection(bridge)
        if (native is not attempt.native or tuple(sockets) != attempt.connection[1:]
                or session.report_shard is not None and _character(session, local) != attempt.character):
            return False
        exact = (local, uid) == attempt.account
        owned_return = (session.phase in ('exiting', 'leaving_team') and session.target is attempt.target
                        or session.phase == 'idle' and session.battle_returned_at is not None
                        and (session.target is None or session.target is attempt.target)
                        and session.battle_returned_at != attempt.previous_return)
        return ((exact or returning and owned_return and local == attempt.account[0] and uid is None)
                and self.attempt is attempt)

    def _may_start(self, bridge, session, attempt):
        return (attempt is not None and not self._started and self.attempt is attempt
                and session.running and session.phase == 'occupied' and session.pending is None
                and not session.join_ack_missing and not session.returned and not session.ended
                and session.joined_room is session.target is session.battle_start_target is attempt.target
                and attempt.target.get('roomId') == attempt.room and bridge.battle_engine == 1
                and session.report_shard is not None
                and self.same_connection(bridge, session))

    def advance(self, bridge, session, *, allowed):
        with bridge.lock, session.lock:
            attempt = self.attempt
            if not allowed() or not self._may_start(bridge, session, attempt):
                return False

        def still_current():
            return allowed() and self._may_start(bridge, session, attempt)

        with self._lock:
            if not still_current():
                return False
            self._started = self.background.start(attempt.room, attempt.character, before_start=still_current)
            return self._started

    @property
    def bound_process(self):
        return self._bound_process

    @property
    def process(self):
        with self._lock:
            if self.attempt is None or not self._started:
                return None
            current = self.background.guarded_process
            if current is None:
                return None
            if self._bound_process is None:
                self._bound_process = current
            if current == self._bound_process and current.is_running():
                return current
            return None

    def protect(self, pid):
        process = self.process
        if process is None or process.pid != pid:
            raise BattleProcessPending('本局 Unity 后台保护尚未确认')

    def _reject_foreign_unity(self, process):
        root = self.background.installation.unity_path.parent.parent
        for candidate in psutil.process_iter():
            try:
                name = candidate.name().casefold()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if name != 'ssjj_battleclient_unity.exe' or candidate == process:
                continue
            try:
                if not Path(candidate.exe()).resolve().is_relative_to(root):
                    continue
            except psutil.NoSuchProcess:
                continue
            except (OSError, psutil.Error):
                raise BattleProcessPending('无法确认候选 Unity 进程的安装及归属') from None
            raise BattleProcessPending('检测到本局后台启动范围外的 Unity 进程')

    def find_battle(self, lobby_pid):
        if lobby_pid != self.lobby.pid:
            raise BattleProcessPending('当前大厅与次元裂隙后台启动的绑定不同')
        with self._lock:
            if self.attempt is None:
                return AdventureBattleExit.find_battle(lobby_pid)
            process = self.process
            if process is not None:
                self._reject_foreign_unity(process)
                return process.pid
            if self.background.suppressed_without_child:
                self._reject_foreign_unity(None)
                if AdventureBattleExit.find_battle(lobby_pid) is None:
                    return None
            raise OwnedRiftProcessPending('本局后台启动或战斗进程收尾尚未确认')

    def confirm_suppressed_without_child(self):
        """Use exact suppression evidence only under the original return connection."""
        with self._lock:
            attempt = self.attempt
            return (attempt is not None and self.same_connection(attempt.bridge, attempt.session, returning=True)
                    and self.background.confirm_suppressed_without_child(attempt.room, attempt.character)
                    and AdventureBattleExit.find_battle(self.lobby.pid) is None
                    and self.same_connection(attempt.bridge, attempt.session, returning=True))

    def reset_terminal(self):
        """Caller has confirmed this visit's terminal result or proven-unsent join."""
        with self._lock:
            if self.attempt is not None and not self.background.reset(terminal=True):
                return False
            self.attempt = self._bound_process = None
            self._started = False
            return True

    def close(self):
        with self._lock:
            if not self.background.close():
                return False
            self.attempt = self._bound_process = None
            self._started = False
            return True
