"""Native autoroutes own a process input channel, independent of global policy."""
from itertools import count
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import memory_plugin, ssjj_challenge_progress, ssjj_rift_input, ssjj_workspace_input
from macroflow.execution import zeustool_native_runner as native
from macroflow.execution.player.control import PlaybackStopped
from tools import ssjj_challenge_battle as challenge
from tools import ssjj_mojin_attack as attack


class NativeAutorouteBackgroundTests(unittest.TestCase):
    def setUp(self):
        self.player = SimpleNamespace(
            _background_no_focus=False, paused=False, stop_event=Event(), _total_pause_seconds=0.,
            _pause_started_at=None, wait_while_paused=Mock(return_value=0.), _log_event=Mock())
        self.before = vars(self.player).copy()
        self.map_reader = Mock(pid=211)
        self.map_reader.map_id.return_value = 47
        self.map_reader.__enter__ = Mock(return_value=self.map_reader)
        self.map_reader.__exit__ = Mock(side_effect=lambda *args: self.map_reader.close())
        self.reader = Mock(pid=211)
        self.channel = Mock()
        self.session = SimpleNamespace(reader=self.reader, map_id=47, map_room=(47, 1, 2, 3, 4),
            playback_player=self.player, active=Mock(), player=Mock(), deadline=None)
        ticks = count(1)
        self.session.player.side_effect = lambda: SimpleNamespace(client_time=next(ticks))
        class MemoryUnavailable(RuntimeError):
            pass
        self.memory = SimpleNamespace(__name__='fake_memory', GameUnavailable=MemoryUnavailable,
            SnapshotChanged=MemoryUnavailable, SSJJReader=Mock(side_effect=[self.map_reader, self.reader]))
        self.enterContext(patch.object(memory_plugin, 'import_plugin', return_value=self.memory))
        self.enterContext(patch.object(challenge, 'import_plugin', return_value=self.memory))
        self.enterContext(patch.object(challenge, 'import_module', return_value=Mock()))
        self.factory = self.enterContext(patch.object(challenge, '_BattleSession', return_value=self.session))
        self.progress = Mock()
        self.enterContext(patch.object(ssjj_challenge_progress, 'ChallengeProgress', return_value=self.progress))
        self.workspace = self.enterContext(patch.object(ssjj_workspace_input, 'workspace_battle', return_value=None))
        self.desktop = self.enterContext(patch.object(ssjj_rift_input, 'open_desktop_input', return_value=self.channel))
        self.private = self.enterContext(patch.object(ssjj_rift_input, 'open_workspace_input', return_value=self.channel))
        self.enterContext(patch.object(challenge, 'desktop_key_down', return_value=False))
        self.f12 = self.enterContext(patch.object(attack, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(challenge, 'sleep'))
        self.focus = self.enterContext(patch.object(challenge.ChallengeBattle, '_acquire_focus',
            side_effect=AssertionError('foreground focus path reached')))
        self.foreground = []
        for name in ('activate_window', '_focus_window', 'send_key', 'send_button', 'send_move_relative'):
            self.foreground.append(self.enterContext(patch.object(challenge, name,
                side_effect=AssertionError('foreground input path reached: ' + name))))
        self.driver = native.NativeBattleDriver(self.player, {'source': 'offline fixture'})
        self.runtime = native.NativeAutorouteRuntime(self.driver, map_ids=(47,))

    def assert_no_foreground_or_policy_changes(self):
        self.focus.assert_not_called()
        for function in self.foreground:
            function.assert_not_called()
        self.assertEqual(vars(self.player), self.before)

    def assert_opened(self):
        self.driver.open(self.runtime)
        self.assertIs(self.driver.channel, self.channel)
        self.channel.enable_combat.assert_called_once()
        self.assertTrue(self.session.native_single_owner)
        self.assertEqual(self.session.combat_room, self.session.map_room)
        self.assertEqual(self.driver.progress, self.progress)
        self.driver.key(0x57, True)
        self.driver.mouse(0, True)
        self.channel.key.assert_called_once_with(0x57, True)
        self.channel.combat.assert_called_once_with(fire=True)
        if self.private.called:
            self.assertTrue(self.private.call_args.kwargs['background_check']())
        self.driver.close()
        self.channel.close.assert_called_once()
        self.reader.close.assert_called_once()
        self.map_reader.close.assert_called_once()
        self.assert_no_foreground_or_policy_changes()

    def test_native_false_global_policy_opens_process_input_and_keeps_policy_unchanged(self):
        self.assert_opened()
        self.desktop.assert_called_once_with(self.player, self.reader, 47)
        self.private.assert_not_called()

    def test_native_missing_global_policy_still_opens_process_input(self):
        del self.player._background_no_focus
        self.before = vars(self.player).copy()
        self.assert_opened()
        self.desktop.assert_called_once()

    def test_native_true_global_policy_keeps_the_existing_desktop_process_channel(self):
        self.player._background_no_focus = True
        self.before = vars(self.player).copy()
        self.assert_opened()
        self.desktop.assert_called_once()

    def test_native_workspace_keeps_its_verified_workspace_channel(self):
        workspace = Mock()
        workspace.verify.return_value = True
        self.workspace.return_value = workspace
        self.assert_opened()
        self.private.assert_called_once()
        self.assertIs(self.private.call_args.kwargs['process'], workspace.process)
        self.desktop.assert_not_called()

    def test_channel_binding_failure_keeps_original_error_and_releases_reader_once(self):
        failure = RuntimeError('process input bind failed')
        self.desktop.side_effect = failure
        with self.assertRaises(RuntimeError) as caught:
            self.runtime.run(lambda runtime: runtime.start())
        self.assertIs(caught.exception, failure)
        self.reader.close.assert_called_once()
        self.assertIsNone(self.driver.battle._session)
        self.assert_no_foreground_or_policy_changes()

    def test_empty_process_channel_stops_without_a_focus_fallback(self):
        self.desktop.return_value = None
        with self.assertRaisesRegex(challenge.ChallengeStopped, '进程输入通道'):
            self.runtime.run(lambda runtime: runtime.start())
        self.reader.close.assert_called_once()
        self.assertIsNone(self.driver.battle._session)
        self.assert_no_foreground_or_policy_changes()

    def test_combat_enable_failure_closes_the_bound_channel_and_reader(self):
        self.channel.enable_combat.side_effect = RuntimeError('combat channel failed')
        with self.assertRaisesRegex(RuntimeError, 'combat channel failed'):
            self.runtime.run(lambda runtime: runtime.start())
        self.channel.close.assert_called_once()
        self.reader.close.assert_called_once()
        self.assert_no_foreground_or_policy_changes()

    def test_map_mismatch_still_stops_before_opening_battle_input(self):
        self.runtime.map_ids = (100001,)
        with self.assertRaisesRegex(RuntimeError, '地图不匹配'):
            self.driver.open(self.runtime)
        self.factory.assert_not_called()
        self.desktop.assert_not_called()
        self.map_reader.close.assert_called_once()
        self.assert_no_foreground_or_policy_changes()

    def test_native_stalled_telemetry_checks_the_process_channel_without_acquiring_focus(self):
        self.driver.open(self.runtime)
        self.session.player.side_effect = lambda: SimpleNamespace(client_time=1)
        self.channel.require_foreground.side_effect = RuntimeError('bound process channel lost')
        with (patch.object(challenge, 'monotonic', side_effect=count(0., .4)),
              self.assertRaisesRegex(RuntimeError, 'bound process channel lost')):
            self.driver.battle._wait_for_telemetry(self.session)
        self.driver.close()
        self.channel.require_foreground.assert_called_once()
        self.assert_no_foreground_or_policy_changes()

    def test_missing_runtime_channel_cannot_fall_back_to_route_keyboard_or_focus(self):
        self.driver.open(self.runtime)
        del self.session.process_input
        with (patch.object(challenge, '_ChallengeRouteContext') as foreground_route,
              self.assertRaisesRegex(challenge.ChallengeStopped, '进程输入通道')):
            with challenge._route_input(self.session):
                self.fail('foreground route was entered')
        foreground_route.assert_not_called()
        with self.assertRaises(challenge.ChallengeStopped):
            self.driver.close()
        self.reader.close.assert_called_once()
        self.assert_no_foreground_or_policy_changes()

    def test_pause_and_f12_keep_the_process_only_checkpoint(self):
        self.driver.open(self.runtime)
        self.player.paused = True
        self.driver.checkpoint(self.runtime)
        self.channel.release.assert_called()
        self.player.wait_while_paused.assert_called_once()
        self.player.paused = False
        self.f12.return_value = True
        with self.assertRaises(PlaybackStopped):
            self.driver.checkpoint(self.runtime)
        self.driver.close()
        self.assert_no_foreground_or_policy_changes()

    def test_non_native_default_with_false_global_policy_retains_its_focus_entry(self):
        self.memory.SSJJReader.side_effect = [self.reader]
        self.focus.side_effect = None
        with challenge.ChallengeBattle(player=self.player):
            self.desktop.assert_not_called()
        self.focus.assert_called_once_with(self.session, force=True)
        self.reader.close.assert_called_once()
        self.assertEqual(vars(self.player), self.before)
