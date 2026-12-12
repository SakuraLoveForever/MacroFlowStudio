import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools import probe_ssjj_update as probe


class SSJJUpdateProbeTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)

    def put(self, name, content):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
        return file

    def test_static_report_keeps_components_and_mono_compatibility_separate(self):
        air = self.put('Lobby/AirLobbyPreloader.exe', b'known air')
        self.put('MicroClient64/MicroClient.exe', b'no reference')
        self.put('battle/12_64/UnityPlayer.dll', b'changed engine')
        self.put('battle/12_64/MonoBleedingEdge/EmbedRuntime/mono-2.0-bdwgc.dll', b'mono')
        self.put('battle/21_64/SSJJ_BattleClient_Unity.exe', b'another installed client')
        lobby_swf = self.put('extracted/Lobby.swf', b'historical lobby')
        checker = Mock(return_value=True)
        references = {
            'AirLobbyPreloader.exe': hashlib.sha256(air.read_bytes()).hexdigest(),
            'UnityPlayer.dll': hashlib.sha256(b'old engine').hexdigest(),
            'Lobby.swf': hashlib.sha256(lobby_swf.read_bytes()).hexdigest(),
        }
        with patch.dict(probe.REFERENCES, references), patch.object(
            probe, 'import_plugin', return_value=SimpleNamespace(compatible_mono=checker),
        ):
            files = probe.build_report(self.root, lobby_swf=lobby_swf)['files']

        results = {entry['file']: entry for entry in files}
        self.assertEqual(results['Lobby/AirLobbyPreloader.exe']['status'], 'matches_reference')
        self.assertEqual(results['Lobby.swf']['stage'], 'lobby_protocol_reference')
        self.assertEqual(results['Lobby.swf']['status'], 'matches_reference')
        self.assertEqual(results['MicroClient64/MicroClient.exe']['status'], 'fingerprinted')
        self.assertEqual(results['battle/12_64/UnityPlayer.dll']['status'], 'changed')
        self.assertEqual(results['battle/21_64/UnityPlayer.dll']['status'], 'missing')
        mono = results['battle/12_64/MonoBleedingEdge/EmbedRuntime/mono-2.0-bdwgc.dll']
        self.assertEqual(mono['layout_status'], 'matches_reference')
        checker.assert_called_once_with(b'mono')

    def test_installed_client_without_running_battle_reports_pending(self):
        air = self.put('Lobby/AirLobbyPreloader.exe', b'air')
        lobby = Mock(pid=123)
        lobby.exe.return_value = str(air)
        with patch.object(probe, 'named_processes', return_value=[lobby]), patch.object(
            probe, 'import_plugin',
        ) as load_plugin:
            live = probe.build_report(self.root, live=True)['live']

        self.assertEqual(live['processes']['lobby'], [{'pid': 123, 'file': 'Lobby/AirLobbyPreloader.exe'}])
        self.assertEqual(live['checks']['battle_reader']['status'], 'pending')
        self.assertEqual(live['checks']['lobby_protocol']['status'], 'not_checked')
        load_plugin.assert_not_called()

    def test_live_map_can_be_read_even_when_player_and_outcome_are_unavailable(self):
        exe = self.put('battle/12_64/SSJJ_BattleClient_Unity.exe', b'unity')
        process = Mock(pid=321)
        process.exe.return_value = str(exe)
        reader = Mock(pid=321)
        reader.map_id.return_value = 121103
        reader.snapshot_stable.side_effect = RuntimeError('未找到本人角色')
        reader.read_rift_outcome.return_value = None
        reader_context = Mock()
        reader_context.__enter__ = Mock(return_value=reader)
        reader_context.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(SSJJReader=Mock(return_value=reader_context))
        with patch.object(probe, 'named_processes', return_value=[process]), patch.object(
            probe, 'import_plugin', return_value=plugin,
        ):
            live = probe.build_report(self.root, live=True)['live']

        checks = live['checks']
        self.assertEqual(checks['battle_map'], {'status': 'observed', 'map_id': 121103})
        self.assertEqual(checks['battle_position']['status'], 'unavailable')
        self.assertEqual(checks['battle_outcome']['status'], 'pending')
        reader.read_rift_outcome.assert_called_once_with()

    def test_live_check_never_samples_reader_for_different_pid(self):
        exe = self.put('battle/12_64/SSJJ_BattleClient_Unity.exe', b'unity')
        process = Mock(pid=321)
        process.exe.return_value = str(exe)
        reader = Mock(pid=987)
        reader_context = Mock()
        reader_context.__enter__ = Mock(return_value=reader)
        reader_context.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(SSJJReader=Mock(return_value=reader_context))
        with patch.object(probe, 'named_processes', return_value=[process]), patch.object(
            probe, 'import_plugin', return_value=plugin,
        ):
            live = probe.build_report(self.root, live=True)['live']

        self.assertEqual(live['checks']['battle_reader']['status'], 'unavailable')
        reader.map_id.assert_not_called()


    def test_layout_decode_error_is_reported_at_map_stage(self):
        process = Mock(pid=321)
        reader = Mock(pid=321)
        reader.map_id.side_effect = UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'bad byte')
        context = Mock()
        context.__enter__ = Mock(return_value=reader)
        context.__exit__ = Mock(return_value=False)
        with patch.object(probe, 'import_plugin', return_value=SimpleNamespace(SSJJReader=lambda: context)):
            checks = probe._battle_checks(process)

        self.assertEqual(checks['battle_reader']['status'], 'observed')
        self.assertEqual(checks['battle_map']['status'], 'unavailable')
        self.assertEqual(checks['battle_outcome']['status'], 'not_checked')

    def test_process_exiting_during_failed_map_read_invalidates_reader(self):
        process = Mock(pid=321)
        process.is_running.side_effect = [True, True, False]
        reader = Mock(pid=321)
        reader.map_id.side_effect = OSError('process exited')
        context = Mock()
        context.__enter__ = Mock(return_value=reader)
        context.__exit__ = Mock(return_value=False)
        with patch.object(probe, 'import_plugin', return_value=SimpleNamespace(SSJJReader=lambda: context)):
            checks = probe._battle_checks(process)

        self.assertEqual(checks['battle_reader']['status'], 'unavailable')
        self.assertEqual(checks['battle_map']['status'], 'not_checked')

if __name__ == '__main__':
    unittest.main()
