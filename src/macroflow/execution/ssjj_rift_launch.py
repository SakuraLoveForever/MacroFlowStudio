"""Fence the exact native AIR launch and validate one private Rift startup."""

import base64
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from threading import Event, RLock
import time

import psutil

from .adventure_background_guard import BattleSessionDetach, frida_native_deadline, wait_battle_agent


_FRIDA_VERSION = '17.26.1'
_COUNTERS = ('heartbeats', 'blocked', 'refused', 'forwarded', 'foreign_tuple', 'invalid_body')
_ARGUMENTS = ('la', 'zoo', 'wm', 'u3d', 'cid', 'isGlobalRoom')
_BOOT_TOKEN = re.compile(r'(?:[A-Za-z0-8]|9[ABC]){2,8192}/?\Z')
_BOOT_ESCAPES = {'9A': '9', '9B': '+', '9C': '/'}


class AirLauncherConnectionPending(RuntimeError):
    """The current AIR launcher pair is not yet uniquely observable."""


def _absolute_path(value):
    path = Path(value)
    return path.resolve() if path.is_absolute() else None


@dataclass(frozen=True)
class _ProcessIdentity:
    process: psutil.Process = field(repr=False)
    path: Path
    created: float

    @classmethod
    def read(cls, process):
        if process is None or not process.is_running() or (path := _absolute_path(process.exe())) is None:
            raise RuntimeError('The exact Rift launcher process is unavailable')
        return cls(process, path, process.create_time())

    @property
    def pid(self):
        return self.process.pid

    def current(self):
        try:
            return (self.process.is_running() and self.process.create_time() == self.created
                    and _absolute_path(self.process.exe()) == self.path)
        except (OSError, ValueError, psutil.Error):
            return False


@dataclass(frozen=True)
class RiftInstallation:
    air: _ProcessIdentity
    micro: _ProcessIdentity
    launcher_path: Path
    unity_path: Path


def installation(lobby):
    """Identify the launcher chain and the verified Zoo 1 Unity installation."""
    air = _ProcessIdentity.read(lobby)
    root = air.path.parent.parent
    if air.path != root / 'Lobby' / 'AirLobbyPreloader.exe':
        raise RuntimeError('Expected the exact installation AIR lobby')
    launcher = root / 'WDlauncher.exe'
    unity = root / 'battle' / '1_64' / 'ssjj_battleclient_unity.exe'
    parent = _ProcessIdentity.read(air.process.parent())
    if parent.created > air.created:
        raise RuntimeError('The AIR parent process is no longer current')
    micro = _ProcessIdentity.read(parent.process.parent()) if parent.path == launcher else parent
    if micro.path != root / 'MicroClient64' / 'MicroClient.exe' or micro.created > parent.created:
        raise RuntimeError('AIR is outside the exact MicroClient64 process chain')
    if not all(path.is_file() and path.resolve() == path for path in (launcher, unity)):
        raise RuntimeError('The exact Rift launcher or Unity executable is unavailable')
    return RiftInstallation(air, micro, launcher, unity)


def exact_endpoints(installed):
    """Bind one reciprocal IPv4 loopback connection between the verified processes."""
    def pairs(identity):
        return {(row.laddr.port, row.raddr.port) for row in identity.process.net_connections(kind='tcp')
                if row.status == psutil.CONN_ESTABLISHED and row.raddr
                and row.laddr.ip == row.raddr.ip == '127.0.0.1'}

    air, micro = installed.air, installed.micro

    def current_chain():
        return air.current() and micro.current() and micro.process in air.process.parents()

    if not current_chain():
        raise RuntimeError('The exact AIR launcher process chain has changed')
    matches = pairs(air) & {(remote, local) for local, remote in pairs(micro)}
    if not current_chain():
        raise RuntimeError('The exact AIR launcher process chain has changed')
    if len(matches) != 1:
        raise AirLauncherConnectionPending('Cannot identify one reciprocal AIR launcher connection')
    (local, remote), = matches
    return {'pid': air.pid, 'local': local, 'remote': remote}


def launcher_environment(installed):
    """Copy only the three verified native launcher fields from the incumbent AIR."""
    bound = exact_endpoints(installed)
    source = installed.air.process.environ()
    if (source.get('SSJJ_PLATFORM') != '4399' or source.get('SSJJ_PORT') != str(bound['remote'])
            or _absolute_path(source.get('SSJJ_LAUNCHER_PATH', '')) != installed.launcher_path
            or exact_endpoints(installed) != bound):
        raise RuntimeError('The native launcher environment does not match the AIR connection')
    return {key: source[key] for key in ('SSJJ_PLATFORM', 'SSJJ_PORT', 'SSJJ_LAUNCHER_PATH')}


def _varint(data, start):
    value = 0
    for shift in range(0, 70, 7):
        part = data[start]
        start += 1
        value |= (part & 127) << shift
        if part < 128 and value < 2**64:
            return value, start
    raise ValueError('Invalid native boot varint')


def _boot_identity(token):
    if not _BOOT_TOKEN.fullmatch(token):
        raise ValueError('Invalid native boot encoding')
    encoded = re.sub(r'9[ABC]', lambda match: _BOOT_ESCAPES[match[0]], token.removesuffix('/'))
    try:
        data = base64.b64decode(encoded + '=' * (-len(encoded) % 4), validate=True)
        position, identity = 0, {}
        while position < len(data):
            key, position = _varint(data, position)
            tag, wire = divmod(key, 8)
            if not 0 < tag < 2**29:
                raise ValueError
            if tag in (5, 7, 10):  # RoomId, global CharacterId, Zoo.
                if tag in identity or wire != 0:
                    raise ValueError
                identity[tag], position = _varint(data, position)
                continue
            if wire == 0:
                _, position = _varint(data, position)
            elif wire == 2:
                length, position = _varint(data, position)
                position += length
            elif wire in (1, 5):
                position += 8 if wire == 1 else 4
            else:
                raise ValueError
            if position > len(data):
                raise ValueError
        if len(identity) != 3 or not all(0 < value < 2**63 for value in identity.values()):
            raise ValueError
    except (IndexError, ValueError):
        raise ValueError('Invalid native boot identity') from None
    return identity[5], identity[7], identity[10]


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate native launcher fields')
    return result


def _checked_arguments(body, room_id, character_id):
    if type(body) is not str or not 0 < len(body) <= 17000:
        raise ValueError('Invalid native launcher request size')
    try:
        message = json.loads(body, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ValueError('Invalid native launcher request object') from None
    if (type(message) is not dict or set(message) != {'app', 'args'} or message['app'] != 'battle'
            or type(message['args']) is not str or not message['args'].isascii()):
        raise ValueError('Unexpected native battle startup request')
    arguments = message['args']
    pieces = [value.partition('=') for value in arguments.split('&')]
    if any(not separator for _, separator, _ in pieces) or tuple(key for key, _, _ in pieces) != _ARGUMENTS:
        raise ValueError('Unexpected native battle launch fields')
    values = {key: value for key, _, value in pieces}
    room, character, zoo = _boot_identity(values['la'])
    if str(room) != str(room_id) or str(character) != str(character_id) or str(character) != values['cid']:
        raise ValueError('Native launch does not match the verified room and global character')
    if zoo != 1 or values['zoo'] != '1':
        raise ValueError('Native launch does not match the verified server')
    return arguments, values


def suppressed_for_room(body, *, room_id, character_id):
    """Recognize one captured exact attempt for the caller's leave-only cleanup."""
    try:
        _checked_arguments(body, room_id, character_id)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class RiftLaunchCommand:
    argv: tuple[str, str] = field(repr=False)
    boot_token: str = field(repr=False)
    unity_path: Path


def owned_launch_command(body, *, installation, room_id, character_id):
    """Construct the validated command without executing or logging it."""
    arguments, values = _checked_arguments(body, room_id, character_id)
    if (values['wm'] not in ('borderless', 'exclusive') or values['u3d'] not in ('', '-force-d3d11')
            or values['isGlobalRoom'] != 'false'):
        raise ValueError('Unsupported native Rift launch options')
    return RiftLaunchCommand((str(installation.launcher_path), 'http://battle?' + arguments + '&src=wd'),
                             values['la'], installation.unity_path)


class AirLaunchCapture:
    """Own one exact process's outbound launch fence across terminal returns."""

    def __init__(self, installation):
        self.installation = installation
        self._lock = RLock()
        self._bound = self._script = self._detach = None
        self._ready = self._active = self._terminal = self._closed = self._disposed = False
        self._agent_failed = Event()

    def _binding(self):
        return {**exact_endpoints(self.installation), 'path': str(self.installation.air.path)}

    def _current(self):
        try:
            return self._binding() == self._bound
        except (OSError, ValueError, RuntimeError, psutil.Error):
            return False

    def _call(self, method):
        try:
            with frida_native_deadline(3, 'Native AIR capture RPC timed out'):
                return getattr(self._script.exports_sync, method)()
        except TimeoutError:
            raise
        except Exception:
            raise RuntimeError('Native AIR capture RPC failed') from None

    def prepare(self):
        """Pin the reciprocal socket, install pass-through hooks and await a fresh heartbeat."""
        import frida

        with self._lock:
            if self._closed or self._detach is not None:
                raise RuntimeError('AIR capture is already initialized or closed')
            if frida.__version__ != _FRIDA_VERSION:
                raise RuntimeError('Expected the pinned Frida runtime for AIR capture')
            self._bound = self._binding()
            if launcher_environment(self.installation)['SSJJ_PORT'] != str(self._bound['remote']):
                raise RuntimeError('The AIR launcher connection changed before attachment')
            source = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
            marker = '__EXACT_AIR_CAPTURE__'
            if source.count(marker) != 1:
                raise RuntimeError('Cannot pin native AIR capture to an exact endpoint')
            with frida_native_deadline(8):
                session = frida.attach(self._bound['pid'])
            self._detach = BattleSessionDetach(session, self.installation.air.process)
            try:
                if not self._current():
                    raise RuntimeError('Exact AIR endpoint changed during attach')
                with frida_native_deadline(3):
                    self._script = session.create_script(source.replace(marker, json.dumps(self._bound)))

                def receive(message, _data):
                    if message.get('type') == 'error':
                        self._agent_failed.set()

                if not wait_battle_agent(self._script, receive, timeout=4):
                    raise RuntimeError('AIR capture hooks were not confirmed')
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    health = self._call('status')
                    if self._agent_failed.is_set() or health['transport_error']:
                        break
                    if health['heartbeats'] and self._current():
                        self._ready = True
                        return True
                    time.sleep(.05)
                raise RuntimeError('Fresh exact AIR heartbeat not confirmed')
            except Exception:
                if not self.close():
                    raise RuntimeError('AIR capture preparation failed and detach is pending') from None
                raise RuntimeError('AIR capture preparation was not confirmed') from None

    def arm(self):
        """Enable interception immediately before one host-validated native join."""
        with self._lock:
            if (not self._ready or self._disposed or self._closed or self._active or
                    self._agent_failed.is_set() or not self._current()):
                return False
            self._active = True  # An uncertain RPC retains ownership of a possibly armed fence.
            armed = self._call('arm')
            if armed is False:
                self._active = False
            if armed is not True:
                return False
            self._terminal = False
            return self._current() and not self._agent_failed.is_set()

    @property
    def arm_may_be_active(self):
        """Include an arm that was issued without a definitive native reply."""
        with self._lock:
            return self._active

    def take(self):
        """Consume at most one primary request, keeping the launch fence active."""
        with self._lock:
            if not self._active or self._agent_failed.is_set() or not self._current():
                return None
            value = self._call('take')
            return value if type(value) is str and self._current() and not self._agent_failed.is_set() else None

    def launch_environment(self):
        """Read the selected launch fields only while the active native fence is current."""
        with self._lock:
            if self.status()['state'] != 'armed':
                raise RuntimeError('Exact native AIR launch fence is no longer armed')
            environment = launcher_environment(self.installation)
            if not self._current() or self._agent_failed.is_set():
                raise RuntimeError('Exact native AIR launch connection changed')
            return environment

    def reset(self, *, terminal):
        """Accept a host-proven terminal return or unsent join, retaining the late-launch fence."""
        with self._lock:
            if terminal is not True or not self._ready or self._disposed or self._closed:
                return False
            if self._call('reset') is not True:
                return False
            self._active = False
            self._terminal = True
            return True

    def status(self):
        """Report fence health without the captured request or endpoint identities."""
        with self._lock:
            state = 'closed' if self._closed else 'idle'
            health = {}
            if self._script is not None and not self._disposed and not self._closed:
                state = 'lost'
                if not self._agent_failed.is_set():
                    try:
                        health = self._call('status')
                    except (RuntimeError, TimeoutError):
                        pass
                    if (self._ready and health and self._current() and not health['transport_error']
                            and not health['foreign_tuple'] and self._active == health['armed']):
                        state = 'armed' if self._active else 'terminal' if self._terminal else 'prepared'
            return {'state': state, 'armed': self._active, 'captured': health.get('captured', False),
                    'transport_error': self._agent_failed.is_set() or health.get('transport_error', False),
                    **{key: health.get(key, 0) for key in _COUNTERS}}

    def close(self):
        """Detach only after the owner attests terminal state or the exact AIR has exited."""
        with self._lock:
            if self._closed:
                return True
            if self._detach is not None:
                try:
                    alive = self.installation.air.process.is_running()
                except psutil.Error:
                    return False
                if alive and self._active:
                    return False
                if alive and self._ready and not self._disposed:
                    try:
                        if self._call('dispose') is not True:
                            return False
                    except (RuntimeError, TimeoutError):
                        return False
                    self._disposed = True
                if not self._detach.wait():
                    return False
            self._active = False
            self._closed = True
            return True
