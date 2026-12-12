"""Read-only adventure quotas can be fetched before room automation starts."""
from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.services import adventure_quotas
from macroflow.execution.adventure_sweep import AdventureSweepClient
from macroflow.ui.qt.adventure_dialog import AdventureRoomWindow
from macroflow.ui.qt.context import AppContext


class AdventureQuotaQueryTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock(pid=41)
        self.process.create_time.return_value = 4.5
        self.client = Mock(user={'challengeNumRecord': {'11': 1}})
        self.bridge = Mock(master_socket='master')
        self.enterContext(patch.object(adventure_quotas, 'game_processes', return_value=[self.process]))
        self.windows = self.enterContext(patch.object(adventure_quotas, '_windows_for', return_value={5: 41}))
        self.workspace = self.enterContext(patch.object(adventure_quotas, 'current_workspace', return_value=None))
        self.enterContext(patch.object(adventure_quotas, 'AdventureSweepClient', return_value=self.client))
        self.factory = self.enterContext(patch.object(adventure_quotas, 'AdventureBridge', return_value=self.bridge))
        self.rows = self.enterContext(patch.object(adventure_quotas, 'level_quota_rows', return_value=[{'remaining': 2}]))

    def test_read_only_query_refreshes_explicit_current_desktop_lobby_and_detaches(self):
        stopped = Event()
        self.assertEqual(adventure_quotas.query_level_quotas(stopped), [{'remaining': 2}])
        self.factory.assert_called_once_with(self.client, require_unity=False)
        self.bridge.connect.assert_called_once_with(41, expected_identity=(41, 4.5))
        self.client.refresh.assert_called_once_with()
        self.rows.assert_called_once()
        self.client.raid.assert_not_called()
        self.client.use_item.assert_not_called()
        self.client.close.assert_called_once_with()

    def test_other_desktop_lobby_is_excluded_and_no_bridge_is_started(self):
        self.windows.return_value = {}
        with self.assertRaisesRegex(RuntimeError, '当前桌面'):
            adventure_quotas.query_level_quotas(Event())
        self.factory.assert_not_called()

    def test_private_workspace_is_used_for_window_enumeration(self):
        desktop = object()
        self.workspace.return_value = SimpleNamespace(desktop=desktop)
        adventure_quotas.query_level_quotas(Event())
        self.assertTrue(all(c.args[1] is desktop for c in self.windows.call_args_list))

    def test_ambiguous_lobbies_require_selection_before_any_request(self):
        other = Mock(pid=42)
        with patch.object(adventure_quotas, 'game_processes', return_value=[self.process, other]):
            self.windows.return_value = {5: 41, 6: 42}
            with self.assertRaisesRegex(RuntimeError, '多个'):
                adventure_quotas.query_level_quotas(Event())
        self.factory.assert_not_called()

    def test_cancelled_query_sends_nothing(self):
        stopped = Event()
        stopped.set()
        with self.assertRaises(InterruptedError):
            adventure_quotas.query_level_quotas(stopped)
        self.factory.assert_not_called()

    def test_fetch_failure_detaches_and_preserves_error(self):
        self.client.refresh.side_effect = TimeoutError('receipt')
        with self.assertRaisesRegex(TimeoutError, 'receipt'):
            adventure_quotas.query_level_quotas(Event())
        self.client.close.assert_called_once_with()

    def test_real_client_sends_only_read_requests_and_uses_server_quota_record(self):
        client = AdventureSweepClient(timeout=.01)
        self.bridge.session = object()
        def reply(_role, name, _params, _stopped):
            if name == 'syncServerTime':
                client.receive({'functionName': 'callBackSyncServerTime', 'parameters': [1234567890, 0]})
            elif name == 'getClientRpgUserInfo':
                client.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgBean': {'uid': 1, 'lv': 100, 'vipExpireTimestamp': 0,
                                'challengeNumRecord': {'11': 1}, 'raidNumRecord': {}},
                    'rpgCompletedGameDifficultyIdArray': [],
                }]})
            else:
                self.fail(f'unexpected request {name}')
        self.bridge.send.side_effect = reply
        with patch.object(adventure_quotas, 'AdventureSweepClient', return_value=client):
            adventure_quotas.query_level_quotas(Event())
        self.assertEqual([c.args[1] for c in self.bridge.send.call_args_list],
                         ['syncServerTime', 'getClientRpgUserInfo'])
        self.assertEqual(self.rows.call_args.args[1]['challengeNumRecord'], {'11': 1})
        self.bridge.close.assert_called_once_with()

    def test_moved_lobby_discards_reply(self):
        self.windows.side_effect = [{5: 41}, {}]
        with self.assertRaisesRegex(RuntimeError, '已变化'):
            adventure_quotas.query_level_quotas(Event())
        self.rows.assert_not_called()

    def test_recycled_process_discards_reply(self):
        self.process.create_time.side_effect = [4.5, 5.5]
        with self.assertRaisesRegex(RuntimeError, '已变化'):
            adventure_quotas.query_level_quotas(Event())
        self.rows.assert_not_called()

    def test_missing_master_connection_has_a_deadline_and_detaches(self):
        self.bridge.master_socket = None
        with patch.object(adventure_quotas.time, 'monotonic', side_effect=[1, 17]):
            with self.assertRaisesRegex(TimeoutError, '尚未就绪'):
                adventure_quotas.query_level_quotas(Event())
        self.client.refresh.assert_not_called()
        self.client.close.assert_called_once_with()


class AdventureQuotaContextTests(unittest.TestCase):
    def context(self):
        return SimpleNamespace(
            _adventure_start_lock=Lock(), _plugins_busy=Mock(return_value=False),
            _adventure_active=Mock(return_value=False), adventure_plugin=None,
            playback=SimpleNamespace(_adventure_plugin=None), adventure_sweep_service=None,
            _pending_workflow_restart=False, recovery=SimpleNamespace(phase='idle'),
        )

    def test_query_holds_existing_start_lock_and_does_not_start_room_plugin(self):
        context = self.context()
        def read(stopped):
            self.assertTrue(context._adventure_start_lock.locked())
            return [{'remaining': 2}]
        with patch.object(adventure_quotas, 'query_level_quotas', side_effect=read):
            self.assertEqual(AppContext.query_adventure_quotas(context, Event()), [{'remaining': 2}])
        self.assertFalse(context._adventure_start_lock.locked())

    def test_active_adventure_or_sweep_owner_blocks_new_query(self):
        for owner in ('adventure', 'sweep'):
            with self.subTest(owner=owner):
                context = self.context()
                if owner == 'adventure':
                    context.adventure_plugin = SimpleNamespace(owns_game_resources=True)
                else:
                    context.adventure_sweep_service = SimpleNamespace(running=False, busy=True)
                with patch.object(adventure_quotas, 'query_level_quotas') as query:
                    with self.assertRaises(RuntimeError):
                        AppContext.query_adventure_quotas(context, Event())
                query.assert_not_called()
                self.assertFalse(context._adventure_start_lock.locked())

    def test_concurrent_start_blocks_query(self):
        context = self.context()
        context._adventure_start_lock.acquire()
        with patch.object(adventure_quotas, 'query_level_quotas') as query:
            with self.assertRaises(RuntimeError):
                AppContext.query_adventure_quotas(context, Event())
        query.assert_not_called()
        self.assertTrue(context._adventure_start_lock.locked())


class AdventureQuotaDialogTests(unittest.TestCase):
    def test_fresh_standalone_query_rows_survive_idle_plugin_refresh(self):
        window = Mock(_quota_rows=[{'remaining': 2}], _quota_query=None)
        window.plugin.snapshot.return_value = {'running': False, 'level_quotas': [{'remaining': 0}]}
        AdventureRoomWindow.refresh(window)
        window.fields.update_level_quotas.assert_called_once_with([{'remaining': 2}])

    def test_query_results_are_ignored_after_dialog_disposal(self):
        token = Event()
        window = Mock(_dismissed=True, _quota_query=token)
        AdventureRoomWindow._quota_query_finished(window, token, [{'remaining': 2}], '')
        window.fields.update_level_quotas.assert_not_called()
        window.banner.show_message.assert_not_called()

    def test_running_session_replaces_earlier_manual_result(self):
        window = Mock(_quota_rows=[{'remaining': 2}], _quota_query=None)
        window.plugin.snapshot.return_value = {'running': True, 'level_quotas': [{'remaining': 0}]}
        AdventureRoomWindow.refresh(window)
        self.assertIsNone(window._quota_rows)
        window.fields.update_level_quotas.assert_called_once_with([{'remaining': 0}])

    def test_query_button_starts_one_worker_and_keeps_game_start_disabled(self):
        window = Mock(_quota_query=None)
        with patch('macroflow.ui.qt.adventure_dialog.threading.Thread') as thread:
            AdventureRoomWindow.query_quotas(window)
            AdventureRoomWindow.query_quotas(window)
        thread.assert_called_once()
        self.assertEqual(thread.call_args.kwargs['args'], (window._quota_query,))
        thread.return_value.start.assert_called_once()
        self.assertEqual(window._quota_rows, [])
        window.fields.reset_level_quotas.assert_called_once_with()

    def test_completion_updates_quota_cache_and_refreshes_existing_column(self):
        token = Event()
        window = Mock(_dismissed=False, _quota_query=token, _quota_rows=None)
        AdventureRoomWindow._quota_query_finished(window, token, [{'remaining': 2}], '')
        self.assertIsNone(window._quota_query)
        self.assertEqual(window._quota_rows, [{'remaining': 2}])
        window.refresh.assert_called_once_with()
        window.banner.show_message.assert_called_once_with('已更新各关剩余挑战次数。', 'success')

    def test_failed_refresh_keeps_old_values_cleared(self):
        token = Event()
        window = Mock(_dismissed=False, _quota_query=token, _quota_rows=[])
        AdventureRoomWindow._quota_query_finished(window, token, None, '当前桌面没有游戏大厅')
        self.assertEqual(window._quota_rows, [])
        self.assertIsNone(window._quota_query)
        window.banner.show_message.assert_called_once_with(
            '查询剩余关卡失败：当前桌面没有游戏大厅', 'warning')

    def test_disposal_cancels_pending_query(self):
        token = Event()
        window = Mock(_quota_query=token)
        window.context.playback._adventure_plugin = window.plugin
        AdventureRoomWindow.dispose_panel(window)
        self.assertTrue(token.is_set())
        window._timer.stop.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
