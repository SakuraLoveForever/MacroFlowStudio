from datetime import datetime, timezone, timedelta
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.season_weekly import SeasonWeeklyClient, active_tasks, load_catalog, qualified_report
from macroflow.services.season_weekly import SeasonWeeklyService


NOW = datetime(2026, 11, 7, 12, tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000


class SeasonWeeklyTests(unittest.TestCase):
    def client(self):
        client = SeasonWeeklyClient(clock=lambda: 10, timeout=.01)
        client.bridge = Mock(session=object(), master_socket='master', normal_socket='normal',
                             socket_tokens={'master': 1, 'normal': 2})
        client.server_ms, client.server_at = NOW, 10
        return client

    def test_active_catalog_selects_real_current_week_and_five_minute_knife(self):
        rows = active_tasks(load_catalog(), NOW)
        ids = {row['id'] for row in rows}
        self.assertIn(8003533, ids)
        self.assertNotIn(8003518, ids)
        self.assertEqual({row['min_seconds'] for row in rows if row['mode_id'] == 15}, {300})
        self.assertTrue(all(row['type'] in (104, 803, 804) for row in rows))

    def report(self, seconds=180, *, disconnected=False, room_id=9):
        return {'roomId': room_id, 'roomData': {'raceType': 6}, 'userReportList': [
            {'characterId': 123, 'dId': 0, 'operatorId': 0,
             'duration': seconds, 'disconnectedFlag': disconnected}]}

    def test_qualified_report_uses_server_seconds_and_identity_and_expected_room(self):
        report = self.report()
        self.assertTrue(qualified_report(report, mode_id=6, room_id=9, character_id=123, min_seconds=180))
        for change in ('short', 'disconnected', 'oldroom', 'wrongmode', 'wrongplayer'):
            report = self.report()
            if change == 'short': report['userReportList'][0]['duration'] = 179
            if change == 'disconnected': report['userReportList'][0]['disconnectedFlag'] = True
            if change == 'oldroom': report['roomId'] = 8
            if change == 'wrongmode': report['roomData']['raceType'] = 3
            if change == 'wrongplayer': report['userReportList'][0]['characterId'] = 124
            self.assertFalse(qualified_report(report, mode_id=6, room_id=9, character_id=123, min_seconds=180), change)

    def test_battle_never_exits_just_because_three_minutes_passed(self):
        client = self.client()
        client.phase = 'battle'
        client.mode_id, client.room_id, client.character_id = 6, 9, 123
        client.poll(now=999999)
        self.assertEqual(client.phase, 'battle')
        client.bridge.send.assert_not_called()

    def test_join_start_and_natural_report_use_normal_channel_and_matching_ids(self):
        client = self.client()
        client.join(6)
        client.bridge.send.assert_called_once_with('normal', 'fastJoinRoom', [6, 0, 0, 0], client.stopped,
                                                  expected_context=client.round_context)
        client.receive({'functionName': 'callBackJoinRoom', 'parameters': [1, {'id': 9, 'raceType': 6}, []]})
        self.assertEqual(client.phase, 'joined')
        client.start_game()
        client.receive({'functionName': 'callBackStartGame', 'parameters': [123, 9, 'redacted', 1, '', '', '']})
        self.assertEqual(client.phase, 'battle')
        client.receive({'functionName': 'callBackBattleEnd', 'parameters': [self.report()]})
        self.assertEqual(client.phase, 'finished')
        self.assertTrue(client.result_qualifies(180))

    def test_unconfirmed_mutation_times_out_without_resending(self):
        client = self.client()
        client.join(6)
        with self.assertRaises(TimeoutError):
            client.poll(now=100)
        self.assertTrue(client.unknown)
        with self.assertRaises(RuntimeError):
            client.join(6)
        self.assertEqual(client.bridge.send.call_count, 1)

    def test_task_progress_requires_matching_task_info_and_completed_ids_are_claimed(self):
        client = self.client()
        client.receive({'functionName': 'callbackGetActivityDrawTasks', 'parameters': [
            {'8003533': {'taskInfo': {'id': 8003533, 'targetValue': 1}, 'value': 1}}, []]})
        self.assertIn(8003533, client.claimable_tasks())
        client.receive({'functionName': 'callbackGetActivityDrawTasks', 'parameters': [
            {'8003533': {'taskInfo': {'id': 8003533, 'targetValue': 1}, 'value': 1}}, [8003533]]})
        self.assertNotIn(8003533, client.claimable_tasks())

    def test_service_never_treats_a_timer_as_a_completed_round(self):
        client = Mock(unknown=False, phase='battle')
        client.catalog = load_catalog()
        service = SeasonWeeklyService(client=client)
        service.start({6: 3}, auto_read=False, listen=False)
        service._attach = Mock(return_value=True)
        service.tick()
        self.assertEqual(service.snapshot()['modes'][2]['completed'], 0)
        client.join.assert_not_called()
        client.leave_room.assert_not_called()

    def test_manual_round_count_ignores_repeated_same_room_report(self):
        client = self.client()
        client.phase, client.mode_id, client.room_id, client.character_id = 'finished', 6, 9, 123
        client.report = self.report()
        service = SeasonWeeklyService(client=client)
        service.start({6: 3}, auto_read=False, listen=False)
        service._attach = Mock(return_value=True)
        client.refresh = Mock()
        client.claim_ready = Mock()
        client.leave_room = Mock()
        service.tick()
        service.tick()
        self.assertEqual(service.completed[6], 1)

    def test_duplicate_old_report_during_next_battle_cannot_end_current_round(self):
        client = self.client()
        client.phase, client.mode_id, client.room_id, client.character_id = 'battle', 6, 9, 123
        message = {'functionName': 'callBackBattleEnd', 'parameters': [self.report()]}
        client.receive(message)
        client.phase = 'battle'
        client.round_token += 1
        client.receive(message)
        self.assertEqual(client.phase, 'battle')

    def test_login_change_discards_old_account_report_and_room(self):
        client = self.client()
        client.phase, client.room_id, client.character_id = 'finished', 9, 123
        client.report, client.report_token = self.report(), (1, 9)
        client.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{}]})
        self.assertIsNone(client.report)
        self.assertIsNone(client.room_id)
        self.assertTrue(client.unknown)

    def test_start_and_leave_are_noops_if_natural_transition_already_happened(self):
        client = self.client()
        client.phase = 'battle'
        self.assertFalse(client.start_game())
        self.assertFalse(client.leave_room())
        self.assertEqual(client.phase, 'battle')
        client.bridge.send.assert_not_called()

    def test_missing_disconnect_evidence_does_not_count(self):
        report = self.report()
        del report['userReportList'][0]['disconnectedFlag']
        self.assertFalse(qualified_report(report, mode_id=6, room_id=9, character_id=123, min_seconds=180))

    def test_auto_milestones_use_maximum_not_sum_and_wait_for_online_task(self):
        client = self.client()
        client.progress = {8003533: 1, 8003534: 3, 8003535: 1, 8003536: 3,
                           8003537: 1, 8003538: 3, 8003539: 1, 8003540: 3}
        client.refresh, client.claim_ready = Mock(), Mock()
        service = SeasonWeeklyService(client=client)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)
        service.tick()
        row = next(row for row in service.snapshot()['modes'] if row['id'] == 6)
        self.assertEqual((row['target'], row['completed']), (3, 3))
        self.assertTrue(service.running)
        self.assertIn('在线时长', service.status)
        client.bridge.send.assert_not_called()

    def test_auto_does_not_hide_an_unfinished_milestone_in_a_completed_mode(self):
        client = self.client()
        client.claimed = {task['id'] for task in client.tasks()} - {8003533}
        client.refresh, client.claim_ready, client.join = Mock(), Mock(), Mock(return_value=True)
        service = SeasonWeeklyService(client=client, clock=lambda: 10)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)

        service.tick()

        client.join.assert_called_once_with(6)
        self.assertTrue(service.running)
        self.assertFalse(service.completed_run)
        row = next(row for row in service.snapshot()['modes'] if row['id'] == 6)
        self.assertEqual((row['target'], row['completed']), (1, 0))

    def test_auto_waits_for_last_claim_during_refresh_cooldown(self):
        client = self.client()
        completed = {task['id'] for task in client.tasks()} - {8003533}

        def receive_tasks(claimed):
            client.receive({'functionName': 'callbackGetActivityDrawTasks', 'parameters': [
                {'8003533': {'taskInfo': {'id': 8003533, 'targetValue': 1}, 'value': 1}}, sorted(claimed),
            ]}, channel_kind='master', channel_socket='master')

        client.refresh = Mock()
        client.claim_ready = Mock(side_effect=lambda **kwargs: receive_tasks(completed | {8003533}))
        service = SeasonWeeklyService(client=client, clock=lambda: 10)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)
        service.task_rows, service.tasks_generation = client.tasks(), client.generation
        service.next_refresh = 11
        receive_tasks(completed)

        service.tick()

        self.assertTrue(service.running)
        self.assertFalse(service.completed_run)
        client.claim_ready.assert_not_called()
        service.next_refresh = 0
        service.tick()
        client.claim_ready.assert_called_once()
        self.assertTrue(callable(client.claim_ready.call_args.kwargs['before_post']))
        self.assertIn(8003533, client.claimed)
        self.assertTrue(service.completed_run)

    def test_auto_server_progress_is_not_replaced_by_local_natural_report(self):
        client = self.client()
        client.phase, client.mode_id, client.room_id, client.character_id = 'finished', 6, 9, 123
        client.report = self.report()
        client.refresh, client.claim_ready, client.leave_room = Mock(), Mock(), Mock()
        service = SeasonWeeklyService(client=client)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)
        service.tick()
        row = next(row for row in service.snapshot()['modes'] if row['id'] == 6)
        self.assertEqual(row['completed'], 0)

    def test_auto_refreshes_after_leave_receipt_before_deciding_to_join_again(self):
        client = self.client()
        client.phase, client.mode_id, client.room_id, client.character_id = 'finished', 6, 9, 123
        client.round_context = client.mutation_context()
        client.report = self.report()
        task_id = 8003533
        client.claimed = {task['id'] for task in client.tasks()} - {task_id}
        client.join = Mock(return_value=True)
        service = SeasonWeeklyService(client=client, clock=lambda: 10)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)
        claimed = set(client.claimed)

        def send(role, name, params, stopped, **kwargs):
            if name == 'syncServerTime':
                client.receive({'functionName': 'callBackSyncServerTime', 'parameters': [NOW, 0]},
                               channel_kind='master', channel_socket='master')
            elif name == 'getActivityDrawTasks':
                progress = {str(task_id): {'taskInfo': {'id': task_id, 'targetValue': 1},
                                           'value': int(client.phase == 'idle')}}
                client.receive({'functionName': 'callbackGetActivityDrawTasks', 'parameters': [progress, sorted(claimed)]},
                               channel_kind='master', channel_socket='master')
            elif name == 'completeTask':
                self.assertEqual(params, [task_id, False])
                self.assertEqual(client.phase, 'idle')
                client.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, task_id, []]},
                               channel_kind='master', channel_socket='master')
                claimed.add(task_id)
            elif name != 'leaveRoom':
                self.fail(f'Unexpected request {name}')

        client.bridge.send.side_effect = send
        service.tick()
        service.tick()
        self.assertEqual(client.phase, 'leaving')
        before_leave = [call.args[1] for call in client.bridge.send.call_args_list]
        self.assertEqual(before_leave, ['syncServerTime', 'getActivityDrawTasks', 'leaveRoom'])
        client.receive({'functionName': 'callBackLeaveRoom', 'parameters': None},
                       channel_kind='normal', channel_socket='normal')

        service.tick()

        client.join.assert_not_called()
        self.assertIn(task_id, client.claimed)
        self.assertTrue(service.completed_run)
        self.assertFalse(service.running)
        after_leave = [call.args[1] for call in client.bridge.send.call_args_list[len(before_leave):]]
        self.assertEqual(after_leave, ['syncServerTime', 'getActivityDrawTasks', 'completeTask', 'getActivityDrawTasks'])

    def test_auto_does_not_rejoin_using_pre_leave_tasks_during_sync_retry(self):
        client = self.client()
        client.phase, client.mode_id, client.room_id, client.character_id = 'finished', 6, 9, 123
        client.round_context = client.mutation_context()
        client.report = self.report()
        client.refresh = Mock(side_effect=[None, TimeoutError('Test sync timeout'), None])
        client.claim_ready = Mock()
        client.join = Mock(return_value=True)
        clock = Mock(return_value=10)
        service = SeasonWeeklyService(client=client, clock=clock)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)
        service.tick()
        client.receive({'functionName': 'callBackLeaveRoom', 'parameters': None},
                       channel_kind='normal', channel_socket='normal')

        service.tick()
        service.tick()

        self.assertIn('重试', service.status)
        client.join.assert_not_called()
        self.assertTrue(service.running)
        clock.return_value = 15
        service.tick()
        client.join.assert_called_once_with(6)

    def test_claim_waits_for_actual_wire_callback_and_matching_task(self):
        client = self.client()
        client.progress = {8003533: 1}
        client.tasks_context = client.mutation_context()
        sent = []
        def send(role, name, params, stopped, **kwargs):
            sent.append((role, name, params))
            self.assertEqual(kwargs['expected_context'], client.tasks_context)
            if name == 'completeTask':
                client.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 8003533, []]},
                               channel_kind='master', channel_socket='master')
                self.assertNotIn(8003533, client.claimed)
            else:
                client.receive({'functionName': 'callbackGetActivityDrawTasks', 'parameters': [
                    {'8003533': {'taskInfo': {'id': 8003533, 'targetValue': 1}, 'value': 1}}, [8003533]]},
                    channel_kind='master', channel_socket='master')
        client.bridge.send.side_effect = send
        client.claim_ready()
        self.assertIn(8003533, client.claimed)
        self.assertEqual(sent, [('master', 'completeTask', [8003533, False]),
                                ('master', 'getActivityDrawTasks', [])])

    def test_claim_cannot_follow_a_recycled_master_socket(self):
        client = self.client()
        client.progress = {8003533: 1}
        client.tasks_context = client.mutation_context()
        client.bridge.socket_tokens['master'] += 1
        with self.assertRaises(InterruptedError):
            client.claim_ready()
        client.bridge.send.assert_not_called()

    def test_constructor_does_not_start_matches_and_busy_adventure_prevents_join(self):
        client = self.client()
        service = SeasonWeeklyService(client=client, settings={'auto_read': False, 'counts': {'6': 3}},
                                      busy_provider=lambda: True)
        self.assertFalse(service.running)
        service.start({6: 3}, auto_read=False, listen=False)
        service._attach = Mock(return_value=True)
        service.tick()
        self.assertIn('等待冒险', service.status)
        client.bridge.send.assert_not_called()

    def test_adventure_start_during_room_task_sync_prevents_claim_and_join(self):
        client = self.client()
        client.claim_ready = Mock()
        client.join = Mock(return_value=True)
        busy = Mock(return_value=False)

        def refresh():
            busy.return_value = True

        client.refresh = Mock(side_effect=refresh)
        service = SeasonWeeklyService(client=client, clock=lambda: 10, busy_provider=busy)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)

        service.tick()

        client.refresh.assert_called_once_with()
        client.claim_ready.assert_not_called()
        client.join.assert_not_called()
        self.assertIn('等待冒险', service.status)
        self.assertEqual(service.tasks_generation, client.generation)

    def test_busy_adventure_defers_leave_after_natural_settlement(self):
        client = self.client()
        client.phase, client.mode_id, client.room_id, client.character_id = 'finished', 6, 9, 123
        client.report = self.report()
        client.refresh, client.claim_ready, client.leave_room = Mock(), Mock(), Mock()
        busy = Mock(return_value=True)
        service = SeasonWeeklyService(client=client, clock=lambda: 10, busy_provider=busy)
        service.start({}, auto_read=True, listen=False)
        service._attach = Mock(return_value=True)
        service.tick()

        client.refresh.assert_called_once_with()
        client.claim_ready.assert_not_called()
        client.leave_room.assert_not_called()
        self.assertIn('等待冒险', service.status)
        busy.return_value = False
        service.tick()
        client.leave_room.assert_called_once_with()

    def test_stop_releases_background_guard_off_calling_thread_without_leave(self):
        client = self.client()
        client.phase = 'battle'
        service = SeasonWeeklyService(client=client)
        service.start({6: 3}, auto_read=False, listen=False)
        guard = service.background = Mock()
        with patch('macroflow.services.season_weekly.threading.Thread') as thread:
            service.stop()
            guard.close.assert_not_called()
            thread.return_value.start.assert_called_once()
            self.assertIsNone(service.background)
        client.bridge.send.assert_not_called()

    def test_stop_then_quick_start_during_refresh_cannot_continue_old_tick(self):
        client = self.client()
        service = SeasonWeeklyService(client=client)
        service.start({6: 3}, auto_read=False, listen=False)
        service._attach = Mock(return_value=True)
        def restart():
            service.stop()
            service.start({3: 1}, auto_read=False, listen=False)
        client.refresh, client.claim_ready = Mock(side_effect=restart), Mock()
        service.tick()
        self.assertTrue(service.running)
        self.assertEqual(service.counts, {3: 1})
        client.claim_ready.assert_not_called()
        client.bridge.send.assert_not_called()
