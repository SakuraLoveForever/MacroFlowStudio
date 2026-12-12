import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import AdventureRoomPlugin, save_selection
from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from tests.test_adventure_rooms import catalog, player, room


class AdventureRuntimeSettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'settings.json'
        patcher = patch('macroflow.execution.adventure_plugin.selection_path', return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_saved_settings_apply_to_active_and_pending_session_without_restart(self):
        save_selection([1, 2], [1], stay_minutes=7)
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], stay_minutes=3)
        plugin._refresh_config()
        self.assertEqual(plugin.restart_requested.stay_seconds, 180)
        save_selection([1, 2], [2], stay_minutes=4, min_peer_level=90,
                       peer_level_enabled=False, peer_vip_enabled=False, stall_seconds=40,
                       server_id=12, hide_after_battle=True, difficulty_ids=[26])
        plugin._refresh_config()
        candidate = plugin.restart_requested
        self.assertEqual(candidate.chapters, [2])
        self.assertEqual(candidate.difficulty_ids, [26])
        self.assertEqual(candidate.stay_seconds, 240)
        self.assertEqual(candidate.min_peer_level, 90)
        self.assertFalse(candidate.peer_level_enabled)
        self.assertFalse(candidate.peer_vip_enabled)
        self.assertEqual(plugin.stall_seconds, 40)
        self.assertEqual(plugin.recovery.target_server_id, 12)
        self.assertTrue(plugin.hide_after_battle)
        self.assertFalse(plugin.stop_event.is_set())

    def test_private_battle_mode_keeps_supported_target_across_live_settings_edit(self):
        save_selection([1, 2], [1], private_desktop=True, server_id=1)
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], private_desktop=True, server_id=1)
        save_selection([1, 2], [2], private_desktop=True, server_id=12, stay_minutes=4)
        plugin._refresh_config()
        self.assertEqual(plugin.recovery.target_server_id, 1)
        self.assertEqual(plugin.restart_requested.chapters, [2])
        self.assertEqual(plugin.restart_requested.stay_seconds, 240)

    def test_private_battle_refuses_unsupported_restart_and_pending_launch_targets(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], private_desktop=True, server_id=1)
        plugin.recovery.target_server_id = 12  # An invalid target cannot reach either launch path.
        with (patch('macroflow.execution.adventure_plugin.game_processes') as processes,
              patch.object(plugin.login_cache, 'configured_directory', side_effect=AssertionError)):
            with self.assertRaisesRegex(RuntimeError, '双线一区'):
                plugin._begin_start(plugin.restart_requested)
        processes.assert_not_called()
        with patch.object(plugin.recovery, 'restart') as restart:
            plugin._restart_game('需要重启', plugin.restart_requested)
        restart.assert_not_called()
        self.assertTrue(plugin.stop_event.is_set())
        self.assertIn('双线一区', plugin.workflow_terminal_failure)

    def test_power_baseline_is_fixed_while_quota_still_refreshes(self):
        session = RoomSession(RoomPolicy(catalog()))
        session.start([1])
        first = player()
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{'rpgBean': first}]})
        later = dict(first, bonus=10, challengeNumRecord={'11': 4})
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{'rpgBean': later}]})
        self.assertEqual(session.player['bonus'], 1000)
        self.assertEqual(session.player['challengeNumRecord'], {'11': 4})
        session.start([1])
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{'rpgBean': later}]})
        self.assertEqual(session.player['bonus'], 10)

    def test_unchecking_all_stages_live_stops_future_joins_without_stopping_workflow(self):
        save_selection([1, 2], [1])
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1])
        save_selection([1, 2], [], difficulty_ids=[])
        plugin._refresh_config()
        self.assertEqual(plugin.restart_requested.chapters, [])
        self.assertEqual(plugin.restart_requested.difficulty_ids, [])
        self.assertTrue(plugin.restart_requested.running)
        save_selection([1, 2], [2], difficulty_ids=[26])
        plugin._refresh_config()
        self.assertEqual(plugin.restart_requested.chapters, [2])
        save_selection([1, 2], [1], difficulty_ids=[16])
        plugin._refresh_config()
        self.assertEqual(set(plugin.restart_requested.difficulty_ids), {16, 19})

    def test_stage_selection_tries_highest_eligible_difficulty_and_excludes_other_stages(self):
        data = catalog()
        data['difficulties']['29'] = dict(data['difficulties']['19'], id=29, level_id=2)
        for flight_eligible, expected in [(True, 19), (False, 16)]:
            with self.subTest(flight_eligible=flight_eligible):
                session = RoomSession(RoomPolicy(data))
                session.start([1], difficulty_ids=[16])
                session.rooms = {'1': room('1', 16), '2': room('2', 19), '3': room('3', 29)}
                session.rooms['1']['multipleId'] = 99
                session.rooms['2']['isPswRoom'] = not flight_eligible
                session.rooms_ready, session.guild = True, ''
                session.player = player()
                self.assertEqual(session.next_request(10)[1], 'createMultipleRpgTeam')
                self.assertEqual(session.target['rpgGameDifficultyId'], expected)

    def test_difficulties_on_same_stage_expose_shared_quota(self):
        session = RoomSession(RoomPolicy(catalog()))
        session.start([1], difficulty_ids=[19])
        session.player = dict(player(), challengeNumRecord={'11': 3})
        quotas = {row['difficulty_id']: row for row in session.snapshot()['level_quotas']}
        self.assertEqual(quotas[16]['remaining'], 7)
        self.assertEqual(quotas[19]['remaining'], 7)
        self.assertFalse(quotas[19]['unlimited'])
        self.assertEqual(quotas[19]['maximum'], 10)

    def test_unchanged_quota_snapshots_reuse_calculation_and_keep_private_rows(self):
        from macroflow.execution import adventure_rooms
        session = RoomSession(RoomPolicy(catalog()))
        session.player = player()
        with patch.object(adventure_rooms, 'level_quota_rows', wraps=adventure_rooms.level_quota_rows) as calculate:
            first = session.snapshot()['level_quotas']
            first[0]['remaining'] = -1
            self.assertEqual(session.snapshot()['level_quotas'][0]['remaining'], 10)
            self.assertEqual(calculate.call_count, 1)
            session.player['challengeNumRecord']['11'] = 10
            self.assertEqual(session.snapshot()['level_quotas'][0]['remaining'], 0)
            session.player = None
            self.assertIsNone(session.snapshot()['level_quotas'][0]['remaining'])
            self.assertEqual(calculate.call_count, 3)

    def test_quota_snapshot_distinguishes_invalid_boolean_from_numeric_usage(self):
        session = RoomSession(RoomPolicy(catalog()))
        session.player = dict(player(), challengeNumRecord={'11': True})
        self.assertIsNone(session.snapshot()['level_quotas'][0]['remaining'])
        session.player['challengeNumRecord']['11'] = 1
        self.assertEqual(session.snapshot()['level_quotas'][0]['remaining'], 9)

    def test_async_close_does_not_wait_for_worker_or_recovery_on_caller(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.thread = Mock()
        plugin.recovery.close = Mock()
        with patch('threading.Thread') as thread:
            plugin.close(wait=False)
        self.assertTrue(plugin.closed.is_set())
        self.assertTrue(plugin.stop_event.is_set())
        self.assertTrue(plugin.abandon_event.is_set())
        plugin.thread.join.assert_not_called()
        plugin.recovery.close.assert_not_called()
        thread.assert_called_once()

    def test_async_close_disarms_an_inflight_cleanup_send(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.restore_pending = True
        plugin.restore_stage = 'battle'
        plugin.bridge = Mock(pid=17, rpg_socket='rpg')
        plugin.battle_exit = Mock(process=None)
        plugin.battle_exit.find_battle.return_value = None
        plugin.abandon_event.set()
        plugin._restore_lobby(100)
        plugin.bridge.send.assert_not_called()
        self.assertFalse(plugin.restore_pending)

    def test_workflow_state_retains_power_until_verified_account_changes(self):
        state = {}
        session = RoomSession(RoomPolicy(catalog()), run_state=state)
        session.start([1])
        session.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{'characterId': 1}]})
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{'rpgBean': player()}]})
        later = RoomSession(session.policy, run_state=state)
        later.start([1])
        smaller = dict(player(), bonus=10)
        later.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{'rpgBean': smaller}]})
        self.assertEqual(later.player['bonus'], 1000)
        later.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{'characterId': 2}]})
        later.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{'rpgBean': smaller}]})
        self.assertEqual(later.player['bonus'], 10)
        self.assertEqual(state['identity'], 2)


if __name__ == '__main__':
    unittest.main()
