import base64
from contextlib import nullcontext
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_rift_launch as launch
from macroflow.execution.adventure_bridge import AGENT as LOBBY_OBSERVER


def _varint(value):
    encoded = bytearray()
    while value >= 128:
        encoded.append(value & 127 | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _body(room=77, character=3_000_800_000_009, *, zoo=1, outer_zoo=1,
          window='exclusive', extra=b''):
    wire = b'\x12\x07private' + b''.join(_varint(tag << 3) + _varint(value)
                                        for tag, value in ((5, room), (7, character), (10, zoo))) + extra
    token = base64.b64encode(wire).decode().rstrip('=').replace('9', '9A').replace('+', '9B').replace('/', '9C')
    return json.dumps({'app': 'battle', 'args': f'la={token}&zoo={outer_zoo}&wm={window}'
                                                f'&u3d=-force-d3d11&cid={character}&isGlobalRoom=false'})


def _process(pid, path, created):
    process = Mock(pid=pid)
    process.is_running.return_value = True
    process.exe.return_value = str(path)
    process.create_time.return_value = created
    return process


def _connection(local, remote, *, ip='127.0.0.1'):
    return SimpleNamespace(status='ESTABLISHED', laddr=SimpleNamespace(ip=ip, port=local),
                           raddr=SimpleNamespace(ip=ip, port=remote))


class RiftLaunchTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.lobby_path = self.root / 'Lobby/AirLobbyPreloader.exe'
        self.micro_path = self.root / 'MicroClient64/MicroClient.exe'
        self.launcher_path = self.root / 'WDlauncher.exe'
        self.unity_path = self.root / 'battle/1_64/ssjj_battleclient_unity.exe'
        for executable in (self.lobby_path, self.micro_path, self.launcher_path, self.unity_path):
            executable.parent.mkdir(parents=True, exist_ok=True)
            executable.touch()
        self.lobby = _process(90, self.lobby_path, 12)
        self.micro = _process(87, self.micro_path, 10)
        self.lobby.parent.return_value = self.micro
        self.lobby.parents.return_value = [self.micro]
        self.lobby.net_connections.return_value = [_connection(40000, 41000)]
        self.micro.net_connections.return_value = [_connection(41000, 40000)]
        self.lobby.environ.return_value = {'SSJJ_PLATFORM': '4399', 'SSJJ_PORT': '41000',
                                         'SSJJ_LAUNCHER_PATH': str(self.launcher_path), 'PRIVATE': 'value'}

    def test_resolves_exact_launcher_and_reciprocal_socket_and_rejects_replacement(self):
        installed = launch.installation(self.lobby)
        self.assertEqual((installed.launcher_path, installed.unity_path), (self.launcher_path, self.unity_path))
        self.assertEqual(launch.exact_endpoints(installed), {'pid': 90, 'local': 40000, 'remote': 41000})
        self.assertEqual(launch.launcher_environment(installed), {key: value for key, value in
                         self.lobby.environ.return_value.items() if key.startswith('SSJJ_')})
        self.micro.net_connections.return_value.append(_connection(41001, 40001))
        self.lobby.net_connections.return_value.append(_connection(40001, 41001))
        with self.assertRaises(RuntimeError):
            launch.exact_endpoints(installed)
        self.lobby.create_time.return_value = 99
        self.assertFalse(installed.air.current())

    def test_rejects_other_installation_parent_and_endpoint_environment(self):
        self.lobby.parent.return_value = _process(86, self.root / 'other/MicroClient.exe', 10)
        with self.assertRaises(RuntimeError):
            launch.installation(self.lobby)
        self.lobby.parent.return_value = self.micro
        installed = launch.installation(self.lobby)
        self.lobby.environ.return_value['SSJJ_PORT'] = '41001'
        with self.assertRaises(RuntimeError):
            launch.launcher_environment(installed)

    def test_replacement_during_socket_query_is_an_identity_failure(self):
        installed = launch.installation(self.lobby)

        def replace_air(**_):
            self.lobby.create_time.return_value = 99
            return []

        self.micro.net_connections.side_effect = replace_air
        with self.assertRaisesRegex(RuntimeError, 'AIR launcher process chain has changed'):
            launch.exact_endpoints(installed)

    def test_accepts_exact_boot_identity_without_repr_exposing_native_arguments(self):
        installed = launch.installation(self.lobby)
        body = _body()
        command = launch.owned_launch_command(body, installation=installed, room_id='77',
                                              character_id=3_000_800_000_009)
        self.assertEqual(command.argv, (str(self.launcher_path), 'http://battle?' + json.loads(body)['args'] + '&src=wd'))
        self.assertEqual(command.unity_path, self.unity_path)
        self.assertNotIn(command.boot_token, repr(command))
        self.assertNotIn('3000800000009', repr(command))

    def test_rejects_duplicate_or_mismatched_boot_fields_and_unapproved_launch_flags(self):
        installed = launch.installation(self.lobby)
        for body in (_body(room=78), _body(character=99), _body(zoo=2), _body(outer_zoo=2),
                     _body(extra=b'\x28\x4d'), _body(extra=b'\x3a\x01x'), _body(window='windowed'),
                     _body().replace('isGlobalRoom=false', 'isGlobalRoom=true'),
                     _body().replace('"app": "battle"', '"app": "battle", "app": "battle"')):
            with self.assertRaises(ValueError):
                launch.owned_launch_command(body, installation=installed, room_id=77,
                                            character_id=3_000_800_000_009)
        self.assertTrue(launch.suppressed_for_room(_body(window='windowed'), room_id=77,
                                                  character_id=3_000_800_000_009))
        self.assertFalse(launch.suppressed_for_room(_body(zoo=2), room_id=77,
                                                   character_id=3_000_800_000_009))

    def test_uncertain_native_arm_keeps_ownership_until_terminal_proof(self):
        installed = launch.installation(self.lobby)
        capture = launch.AirLaunchCapture(installed)
        session, detach = Mock(), Mock()
        session.create_script.return_value.exports_sync.status.return_value = {
            'heartbeats': 1, 'armed': False, 'transport_error': False, 'foreign_tuple': 0,
        }
        exports = session.create_script.return_value.exports_sync
        exports.arm.side_effect = TimeoutError
        exports.reset.return_value = exports.dispose.return_value = detach.wait.return_value = True
        fake_frida = SimpleNamespace(attach=Mock(return_value=session), __version__='17.26.1')
        with (patch.dict('sys.modules', frida=fake_frida),
              patch.object(launch, 'frida_native_deadline', return_value=nullcontext()),
              patch.object(launch, 'wait_battle_agent', return_value=True),
              patch.object(launch, 'BattleSessionDetach', return_value=detach)):
            self.assertTrue(capture.prepare())
            with self.assertRaises(TimeoutError):
                capture.arm()
            self.assertFalse(capture.close())
            self.assertFalse(capture.reset(terminal=False))
            exports.dispose.assert_not_called()
            self.assertTrue(capture.reset(terminal=True))
            self.assertTrue(capture.close())
            exports.dispose.assert_called_once()

    def test_start_environment_requires_same_armed_endpoint_and_status_omits_body(self):
        capture = launch.AirLaunchCapture(launch.installation(self.lobby))
        exports = Mock()
        health = {'heartbeats': 1, 'armed': False, 'transport_error': False, 'foreign_tuple': 0}
        exports.status.side_effect = lambda: dict(health)
        exports.arm.return_value = True
        exports.take.return_value = _body()
        session = Mock()
        session.create_script.return_value.exports_sync = exports
        fake_frida = SimpleNamespace(attach=Mock(return_value=session), __version__='17.26.1')
        with (patch.dict('sys.modules', frida=fake_frida),
              patch.object(launch, 'frida_native_deadline', return_value=nullcontext()),
              patch.object(launch, 'wait_battle_agent', return_value=True),
              patch.object(launch, 'BattleSessionDetach')):
            self.assertTrue(capture.prepare())
            with self.assertRaises(RuntimeError):
                capture.launch_environment()
            self.assertTrue(capture.arm())
            health.update(armed=True, captured=True, body=_body())
            self.assertEqual(capture.take(), _body())
            self.assertNotIn('body', capture.status())
            self.assertEqual(capture.launch_environment()['SSJJ_PORT'], '41000')
            self.lobby.net_connections.return_value = [_connection(40001, 41001)]
            self.micro.net_connections.return_value = [_connection(41001, 40001)]
            self.assertEqual(capture.status()['state'], 'lost')
            self.assertIsNone(capture.take())
            with self.assertRaises(RuntimeError):
                capture.launch_environment()
            self.assertFalse(capture.close())


class RiftLaunchNativeTests(TestCase):
    def _heartbeat_after(self, conn, wire, exports, command, heartbeat):
        previous = exports.status()['heartbeats']
        conn.sendall(command)
        self.assertEqual(wire.read(len(heartbeat)), heartbeat)
        deadline = time.monotonic() + 2
        while exports.status()['heartbeats'] <= previous:
            if time.monotonic() >= deadline:
                self.fail('The native heartbeat was delivered but the hook did not confirm it')
            time.sleep(.01)

    def test_fence_coexists_with_resident_observers_on_windows_x86(self):
        powershell = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'SysWOW64/WindowsPowerShell/v1.0/powershell.exe'
        if os.name != 'nt' or not powershell.is_file():
            self.skipTest('requires a Windows x86 fixture process')
        try:
            import frida
        except ImportError:
            self.skipTest('requires the optional Frida runtime')

        fixture = Path(__file__).with_name('fixtures') / 'rift_launch_sender.ps1'
        payload = Path(launch.__file__).with_suffix('.js').read_text(encoding='utf-8')
        body = b'{"app":"battle","args":"fixture"}'
        heartbeat = b'\x10\0\0\0\x0c\0airHeartBeat\0\0'
        request = struct.pack('<IH', 17 + len(body), 13) + b'startLauncher' + struct.pack('<H', len(body)) + body

        with socket.create_server(('127.0.0.1', 0)) as listener:
            listener.settimeout(30)
            with subprocess.Popen(
                [str(powershell), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(fixture),
                 str(listener.getsockname()[1])], creationflags=subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            ) as child:
                failure = None
                try:
                    conn, (_, source_port) = listener.accept()
                    with conn:
                        conn.settimeout(5)
                        with conn.makefile('rb') as wire:
                            self.assertEqual(wire.read(len(heartbeat)), heartbeat)
                            binding = {'pid': child.pid, 'path': str(powershell), 'local': source_port,
                                       'remote': listener.getsockname()[1]}
                            with launch.frida_native_deadline(15):
                                session = frida.attach(child.pid)
                                self.addCleanup(self._detach, session)
                                observers = [session.create_script(LOBBY_OBSERVER) for _ in range(4)]
                                for observer in observers:
                                    observer.load()
                                script = session.create_script(payload.replace('__EXACT_AIR_CAPTURE__',
                                                                               json.dumps(binding)))
                            self.assertTrue(launch.wait_battle_agent(script, lambda _message, _data: None))
                            with launch.frida_native_deadline(10):
                                exports = script.exports_sync
                                self._heartbeat_after(conn, wire, exports, b'\x01', heartbeat)
                                for command in (b'\x02', b'\x03'):
                                    self.assertTrue(exports.arm())
                                    self._heartbeat_after(conn, wire, exports, command, heartbeat)
                                    self.assertEqual(exports.take(), body.decode())
                                    self.assertTrue(exports.reset())
                                self._heartbeat_after(conn, wire, exports, b'\x04', heartbeat)
                                self.assertIsNone(exports.take())
                                status = exports.status()
                                self.assertEqual((status['blocked'], status['refused']), (3, 2))
                                self.assertFalse(status['transport_error'])
                                self.assertTrue(exports.dispose())
                                conn.sendall(b'\x05')
                                self.assertEqual(wire.read(len(request) + len(heartbeat)), request + heartbeat)
                                conn.sendall(b'\x00')
                except BaseException as exc:
                    failure = exc
                    raise
                finally:
                    try:
                        stdout, _ = child.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        stdout, _ = child.communicate()
                    if failure is None:
                        self.assertEqual(child.returncode, 0, stdout.decode(errors='replace'))
                    elif child.returncode or stdout:
                        failure.add_note(f'Native fixture exit {child.returncode}: {stdout.decode(errors="replace")}')

    @staticmethod
    def _detach(session):
        with launch.frida_native_deadline(3):
            session.detach()
