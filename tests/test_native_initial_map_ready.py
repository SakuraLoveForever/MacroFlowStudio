"""Initial native map probing retries only the observed typed readiness error."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from plugins.ssjj_memory_plugin.ssjj_state import GameUnavailable, SnapshotChanged, SSJJReader
from macroflow.execution import background_policy, memory_plugin
from macroflow.execution.zeustool_native_runner import NativeBattleDriver
from tools import ssjj_challenge_battle as battle


class ProbeReader:
    def __init__(self, result, before_read):
        self.result, self.before_read = result, before_read
        self.closed = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed += 1

    def map_id(self):
        self.before_read()
        if self.result is None:
            # Same real failing boundary as010: an unpublished pointer reaches
            # SSJJReader.read's address check. No kernel/process access occurs.
            return SSJJReader.read(self, 0, 4)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class NativeInitialMapReadyTests(TestCase):
    def setUp(self):
        self.channel = Mock()
        self.session = SimpleNamespace(process_input=self.channel, reader=Mock(), map_room=(100002, 1, 2, 3, 4))
        self.bound = Mock()
        self.bound.__enter__ = Mock(return_value=self.bound)
        self.bound._active_session.return_value = self.session
        self.bind = self.enterContext(patch.object(battle, 'ChallengeBattle', return_value=self.bound))
        self.sleep = self.enterContext(patch.object(battle, 'sleep'))
        self.enterContext(patch.object(background_policy, 'player_no_focus', return_value=True))
        self.plugin = SimpleNamespace(GameUnavailable=GameUnavailable, SSJJReader=Mock())
        self.enterContext(patch.object(memory_plugin, 'import_plugin', return_value=self.plugin))
        self.driver = NativeBattleDriver(Mock(), {})
        self.runtime = SimpleNamespace(map_ids=(100002,))

    def reader(self, result):
        def before_read():
            self.bind.assert_not_called()
            self.channel.enable_combat.assert_not_called()
        return ProbeReader(result, before_read)

    def test_unpublished_map_then_ready_closes_each_probe_before_input_binding(self):
        unavailable, ready = self.reader(None), self.reader(100002)
        self.plugin.SSJJReader.side_effect = [unavailable, ready]
        self.driver.open(self.runtime)
        self.assertEqual((unavailable.closed, ready.closed), (1, 1))
        self.assertEqual(self.plugin.SSJJReader.call_count, 2)
        self.sleep.assert_called_once_with(battle.MEMORY_RETRY_PAUSE)
        self.bind.assert_called_once_with(player=self.driver.player, map_id=100002,
                                          background_only=True, expected_process=None)
        self.channel.enable_combat.assert_called_once()

    def test_reader_open_error_uses_the_same_whole_probe_retry(self):
        ready = self.reader(100002)
        self.plugin.SSJJReader.side_effect = [GameUnavailable('opening not ready'), ready]
        self.driver.open(self.runtime)
        self.assertEqual(ready.closed, 1)
        self.assertEqual(self.plugin.SSJJReader.call_count, 2)

    def test_continuously_unpublished_map_stops_after_five_closed_probes(self):
        readers = [self.reader(None) for _ in range(battle.MEMORY_READ_ATTEMPTS)]
        self.plugin.SSJJReader.side_effect = readers
        with self.assertRaisesRegex(battle._MemoryReadFailed, '读取原生跑图地图失败') as caught:
            self.driver.open(self.runtime)
        self.assertIsInstance(caught.exception.__cause__, GameUnavailable)
        self.assertEqual(self.plugin.SSJJReader.call_count, battle.MEMORY_READ_ATTEMPTS)
        self.assertTrue(all(reader.closed == 1 for reader in readers))
        self.assertEqual(self.sleep.call_count, battle.MEMORY_READ_ATTEMPTS - 1)
        self.bind.assert_not_called()
        self.channel.enable_combat.assert_not_called()

    def test_ready_map_has_no_delay_and_other_failures_stay_strict(self):
        for result in (100002, 100001, RuntimeError('bad memory'), SnapshotChanged('unproven boundary'),
                       battle.ChallengeStopped('stop'), battle.ChallengeBattleSettled('settled')):
            with self.subTest(result=result):
                self.bind.reset_mock()
                self.channel.reset_mock()
                self.sleep.reset_mock()
                reader = self.reader(result)
                self.plugin.SSJJReader.side_effect = [reader]
                self.plugin.SSJJReader.reset_mock()
                if result == 100002:
                    self.driver.open(self.runtime)
                else:
                    with self.assertRaises(type(result) if isinstance(result, Exception) else RuntimeError) as caught:
                        self.driver.open(self.runtime)
                    if isinstance(result, Exception):
                        self.assertIs(caught.exception, result)
                    self.bind.assert_not_called()
                    self.channel.enable_combat.assert_not_called()
                self.assertEqual(reader.closed, 1)
                self.assertEqual(self.plugin.SSJJReader.call_count, 1)
                self.sleep.assert_not_called()
