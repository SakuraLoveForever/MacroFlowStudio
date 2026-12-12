import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock, call, patch

from macroflow.execution import mojin_loop, mojin_route
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.python_script import ScriptContext, _request


TARGET = (6090.91, 5549.29, 1325.97)
WAYPOINTS = ((100, 200, 300), (200, 300, 400))


class MojinLoopTests(unittest.TestCase):
    def setUp(self):
        self.player = SimpleNamespace(stop_event=Event(), _log_event=Mock())
        self.order = Mock()
        self.order.match.adopt_current_battle.return_value = None
        self.order.match.resume_matching_if_returned.return_value = False
        self.session = MagicMock()
        self.session.__enter__.return_value = self.order.match
        self.factory = Mock(return_value=self.session)
        self.checkpoint = Mock()
        self.enterContext(patch.object(mojin_loop, 'MojinMatch', self.factory))
        self.enterContext(patch.object(mojin_loop, '_player_checkpoint', self.checkpoint))
        self.enterContext(patch.object(mojin_loop, 'run_mojin_plugin', self.order.battle))

    def run_loop(self, *, target=TARGET, waypoints=WAYPOINTS):
        return mojin_loop.run_mojin_loop(self.player, target=target, waypoints=waypoints)

    def test_reuses_session_and_waits_for_same_round_settlement_before_rematch(self):
        first, second = (1001, 1.25), (1002, 2.25)
        self.order.match.wait_for_battle.side_effect = [first, second, PlaybackStopped()]
        self.order.battle.return_value = True

        with self.assertRaises(PlaybackStopped):
            self.run_loop()

        self.factory.assert_called_once()
        self.assertIs(self.factory.call_args.kwargs['stopped'], self.player.stop_event)
        self.assertIs(self.factory.call_args.kwargs['log'], self.player._log_event)
        self.factory.call_args.kwargs['checkpoint']()
        self.checkpoint.assert_called_with(self.player)
        self.assertEqual(self.order.mock_calls, [
            call.match.adopt_current_battle(),
            call.match.wait_for_battle(),
            call.battle(self.player, target=TARGET, waypoints=WAYPOINTS, expected_pid=first[0], reconnect_check=ANY,
                        panel_upgrades=False, destination='二楼台子'),
            call.match.wait_for_settlement(first),
            call.match.wait_for_battle(),
            call.battle(self.player, target=TARGET, waypoints=WAYPOINTS, expected_pid=second[0], reconnect_check=ANY,
                        panel_upgrades=False, destination='二楼台子'),
            call.match.wait_for_settlement(second),
            call.match.wait_for_battle(),
        ])
        self.session.__exit__.assert_called_once()
        messages = [args[0] for args, _ in self.player._log_event.call_args_list]
        self.assertTrue(any('第 1 局' in msg and '匹配' in msg for msg in messages))
        self.assertTrue(any('第 2 局' in msg and '结算' in msg and '秒' in msg for msg in messages))

    def test_combat_settings_cross_script_rpc_and_start_a_fresh_profile_each_round(self):
        from tools import ssjj_mojin_attack as attack

        settings = dict(travel_distance=100, station_distance=8000, clear_wait=.5,
                        auto_attack=True, auto_fire=True, show_aim=True,
                        normal_actions=(('1', 100),), normal_cooldown=10,
                        boss_actions=(), boss_cooldown=10)
        connection = MagicMock()
        connection.recv.return_value = True, None
        ScriptContext(connection, None).run_mojin_loop(
            target=TARGET, waypoints=WAYPOINTS, protocol_matching=True, combat_options=settings)
        (method, data), = connection.send.call_args.args
        self.assertEqual(method, 'run_mojin_loop')
        self.assertEqual(data['combat_options'], settings)
        self.assertTrue(data['protocol_matching'])

        self.player._stop_mojin_aim = Mock()
        self.order.match.wait_for_battle.side_effect = [(1001, 1.25), (1002, 2.25), PlaybackStopped()]
        profiles = []

        def run_session(**options):
            profiles.append(options['combat'])
            return True

        with (patch.object(mojin_loop, 'run_mojin_plugin', attack.run_mojin_plugin),
              patch.object(mojin_loop, 'MojinProtocolMatch', self.factory),
              patch.object(attack, '_run_session', side_effect=run_session),
              self.assertRaises(PlaybackStopped)):
            _request(method, data, self.player, None, set(), 0, {})

        self.assertEqual(len(profiles), 2)
        self.assertIsNot(profiles[0], profiles[1])
        for profile in profiles:
            self.assertEqual((profile.travel_distance, profile.station_distance, profile.clear_wait), (100, 8000, .5))
            self.assertTrue(profile.actions_ready(SimpleNamespace(boss=False), 0))
        profiles[0].tick_actions(SimpleNamespace(identity=1, boss=False), 0, Mock(), timed_release=False)
        profiles[0].cancel_actions()
        self.assertFalse(profiles[0].actions_ready(SimpleNamespace(boss=False), 0))
        self.assertTrue(profiles[1].actions_ready(SimpleNamespace(boss=False), 0))
        self.assertEqual(self.order.match.wait_for_settlement.call_args_list,
                         [call((1001, 1.25)), call((1002, 2.25))])

    def test_invalid_combat_settings_stop_before_opening_match_or_battle(self):
        for settings in ({'travel_distance': 0}, {'normal_actions': (('1', -1),)},
                         {'boss_cooldown': float('nan')}, {'auto_fire': 'yes'}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                mojin_loop.run_mojin_loop(self.player, target=TARGET, combat_options=settings)
        self.factory.assert_not_called()
        self.order.battle.assert_not_called()

    def test_unconfirmed_combat_settlement_stops_without_rematch(self):
        identity = (1001, 1.25)
        self.order.match.wait_for_battle.return_value = identity
        self.order.battle.return_value = False

        with self.assertRaisesRegex(RuntimeError, '未确认本局结算'):
            self.run_loop()

        self.assertEqual(self.order.mock_calls, [
            call.match.adopt_current_battle(),
            call.match.wait_for_battle(),
            call.battle(self.player, target=TARGET, waypoints=WAYPOINTS, expected_pid=identity[0], reconnect_check=ANY,
                        panel_upgrades=False, destination='二楼台子'),
            call.match.check_reconnect(identity, wait=True),
            call.match.resume_matching_if_returned(identity),
        ])
        self.session.__exit__.assert_called_once()

    def test_unsettled_battle_that_returned_to_lobby_restarts_matching(self):
        identity = (1001, 1.25)
        self.order.match.wait_for_battle.side_effect = [identity, PlaybackStopped()]
        self.order.battle.return_value = False
        self.order.match.resume_matching_if_returned.return_value = True
        with self.assertRaises(PlaybackStopped):
            self.run_loop()
        self.assertEqual(self.order.match.wait_for_battle.call_count, 2)
        self.order.match.wait_for_settlement.assert_not_called()
        self.order.match.resume_matching_if_returned.assert_called_once_with(identity)
        self.assertTrue(any('返回大厅' in args[0] for args, _ in self.player._log_event.call_args_list))

    def test_combat_error_returns_to_matching_only_after_lobby_confirmation(self):
        identity = (1001, 1.25)
        self.order.match.wait_for_battle.side_effect = [identity, PlaybackStopped()]
        self.order.battle.side_effect = RuntimeError('battle disappeared')
        self.order.match.resume_matching_if_returned.return_value = True
        with self.assertRaises(PlaybackStopped):
            self.run_loop()
        self.assertEqual(self.order.match.wait_for_battle.call_count, 2)
        self.order.match.wait_for_settlement.assert_not_called()
        self.order.match.resume_matching_if_returned.assert_called_once_with(identity)

    def test_live_battle_is_adopted_before_fresh_matching_of_following_rounds(self):
        active, matched = (1001, 1.25), (1002, 2.25)
        self.order.match.adopt_current_battle.return_value = active
        self.order.match.wait_for_battle.side_effect = [matched, PlaybackStopped()]
        self.order.battle.return_value = True

        with self.assertRaises(PlaybackStopped):
            self.run_loop()

        self.assertEqual(self.order.mock_calls, [
            call.match.adopt_current_battle(),
            call.battle(self.player, target=TARGET, waypoints=WAYPOINTS, expected_pid=active[0], reconnect_check=ANY,
                        panel_upgrades=False, destination='二楼台子'),
            call.match.wait_for_settlement(active),
            call.match.wait_for_battle(),
            call.battle(self.player, target=TARGET, waypoints=WAYPOINTS, expected_pid=matched[0], reconnect_check=ANY,
                        panel_upgrades=False, destination='二楼台子'),
            call.match.wait_for_settlement(matched),
            call.match.wait_for_battle(),
        ])
        messages = [args[0] for args, _ in self.player._log_event.call_args_list]
        self.assertTrue(any('第 1 局' in msg and '接续当前摸金对局' in msg for msg in messages))
        self.assertFalse(any('第 1 局' in msg and '开始匹配' in msg for msg in messages))

    def test_confirmed_reconnect_unwinds_combat_and_waits_for_return_before_next_round(self):
        identity, next_identity = (1001, 1.25), (1002, 2.25)
        self.order.match.wait_for_battle.side_effect = [identity, next_identity, PlaybackStopped()]
        events = []

        def check(round_identity, **_):
            if round_identity == identity:
                raise mojin_loop.MojinReconnectDetected()

        def combat(*_, expected_pid, reconnect_check, **__):
            try:
                reconnect_check()
                return True
            finally:
                events.append(('release', expected_pid))

        self.order.match.check_reconnect.side_effect = check
        self.order.battle.side_effect = combat
        self.order.match.recover_reconnect.side_effect = lambda round_identity: events.append(('return', round_identity))
        self.order.match.wait_for_settlement.side_effect = lambda round_identity: events.append(('settled', round_identity))

        with self.assertRaises(PlaybackStopped):
            self.run_loop()

        self.assertEqual(events, [('release', 1001), ('return', identity),
                                  ('release', 1002), ('settled', next_identity)])

    def test_combat_failure_only_recovers_after_independent_confirmation(self):
        identity = (1001, 1.25)
        self.order.match.wait_for_battle.return_value = identity
        self.order.battle.side_effect = RuntimeError('ordinary telemetry failure')

        with self.assertRaisesRegex(RuntimeError, 'ordinary telemetry failure'):
            self.run_loop()

        self.order.match.check_reconnect.assert_called_once_with(identity, wait=True)
        self.order.match.recover_reconnect.assert_not_called()
        self.order.match.wait_for_battle.assert_called_once()

    def test_stop_during_disconnect_confirmation_does_not_close_or_rematch(self):
        self.order.match.wait_for_battle.return_value = (1001, 1.25)
        self.order.battle.return_value = False
        self.order.match.check_reconnect.side_effect = InterruptedError()

        with self.assertRaises(PlaybackStopped):
            self.run_loop()

        self.order.match.recover_reconnect.assert_not_called()
        self.order.match.wait_for_battle.assert_called_once()

    def test_invalid_route_and_stop_before_start_prevent_opening_the_session(self):
        with self.assertRaisesRegex(ValueError, '途经点'):
            self.run_loop(waypoints=((1, 2, float('nan')),))
        self.checkpoint.side_effect = PlaybackStopped()
        with self.assertRaises(PlaybackStopped):
            self.run_loop()

        self.factory.assert_not_called()

    def test_stop_during_battle_releases_match_session_without_rematch(self):
        self.order.match.wait_for_battle.return_value = (1001, 1.25)
        self.order.battle.side_effect = PlaybackStopped()

        with self.assertRaises(PlaybackStopped):
            self.run_loop()

        self.order.match.wait_for_battle.assert_called_once()
        self.order.match.wait_for_settlement.assert_not_called()
        self.session.__exit__.assert_called_once()

    def test_saved_route_is_loaded_once_before_matching_and_leaves_panel_closed(self):
        self.order.match.wait_for_battle.side_effect = [(1001, 1.25), (1002, 2.25), PlaybackStopped()]
        self.order.battle.return_value = True
        with patch.object(mojin_route, 'load_mojin_route', return_value=(*WAYPOINTS, TARGET)) as saved:
            with self.assertRaises(PlaybackStopped):
                mojin_loop.run_mojin_loop(self.player)
        saved.assert_called_once_with()
        self.assertEqual(self.order.battle.call_count, 2)
        for args in self.order.battle.call_args_list:
            self.assertEqual(args.kwargs['target'], TARGET)
            self.assertEqual(args.kwargs['waypoints'], WAYPOINTS)
            self.assertFalse(args.kwargs['panel_upgrades'])
            self.assertNotIn('direct_waypoints', args.kwargs)
            self.assertEqual(args.kwargs['destination'], '路线终点')

    def test_invalid_saved_route_never_enters_matchmaking(self):
        with patch.object(mojin_route, 'load_mojin_route', side_effect=ValueError('路线损坏')):
            with self.assertRaisesRegex(ValueError, '路线损坏'):
                mojin_loop.run_mojin_loop(self.player)
        self.factory.assert_not_called()

    def test_missing_or_cleared_route_never_enters_matchmaking(self):
        self.order.match.wait_for_battle.side_effect = PlaybackStopped()
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'route.json'
            with patch.object(mojin_route, 'MOJIN_ROUTE_PATH', path):
                for cleared in (False, True):
                    with self.subTest(cleared=cleared):
                        if cleared:
                            mojin_route.save_mojin_route([])
                        with self.assertRaisesRegex(ValueError, '请先在摸金路线编辑中选点并保存路线。'):
                            mojin_loop.run_mojin_loop(self.player)
        self.factory.assert_not_called()
        self.checkpoint.assert_not_called()

    def test_match_interruption_marks_playback_stopped_even_without_shared_event(self):
        def stop_transport():
            raise InterruptedError('匹配已停止')

        self.order.match.wait_for_battle.side_effect = stop_transport

        with self.assertRaises(PlaybackStopped):
            self.run_loop()

        self.order.battle.assert_not_called()
        self.session.__exit__.assert_called_once()

    def test_script_rpc_releases_separate_aim_before_starting_loop(self):
        connection = MagicMock()
        player = SimpleNamespace(_stop_mojin_aim=self.order.stop_aim)
        connection.recv.return_value = True, None
        ScriptContext(connection, None).run_mojin_loop(target=TARGET, waypoints=WAYPOINTS)
        (method, data), = connection.send.call_args.args

        with patch.object(mojin_loop, 'run_mojin_loop', self.order.loop):
            _request(method, data, player, None, set(), 0, {})

        self.assertEqual(self.order.mock_calls, [call.stop_aim(), call.loop(player, target=TARGET, waypoints=WAYPOINTS)])
