"""Native weekly request and round contracts; no process attachment or window input."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.adventure_protocol import FrameStream, arguments, encode_rpc
from macroflow.services.weekly_native import NativeWeeklyBridge, NativeWeeklyRounds
from macroflow.services.weekly_session import WeeklySession, _rows
from tests.test_weekly_session import CATALOG, TASKS


class NativeWeeklyTests(unittest.TestCase):
    def bridge(self):
        c = SimpleNamespace(mutation_context=lambda: 'account', catalog={'modes': [{'id': 19}]})
        b = NativeWeeklyBridge(c)
        b.normal_socket, b.master_socket = 'normal', 'master'
        b.socket_tokens = {'normal': 2, 'master': 1}
        b.session, b.script = object(), object()
        b._send_packet = Mock(side_effect=lambda *a, **k: k['before_post']())
        b.weekly_engine = b._normal_account(), True
        return c, b

    def test_only_scoped_native_bridge_can_emit_public_room_requests(self):
        c, b = self.bridge()
        for name in ('fastJoinRoom', 'startGame', 'leaveRoom'):
            params = [19, 0, 0, 0] if name == 'fastJoinRoom' else []
            self.assertTrue(b.send('normal', name, params, threading.Event(), expected_context='account'))
            packet = b._send_packet.call_args.args[1]
            message, = FrameStream().feed(packet)
            self.assertEqual(message['functionName'], name)
            if params:
                self.assertEqual(arguments(message), params)
            else:
                self.assertIsNone(message['parameters'])
            with self.assertRaises(ValueError):
                encode_rpc(name, params)

    def test_unknown_or_false_engine_flags_send_no_room_request(self):
        c, b = self.bridge()
        for flags in (None, (b._normal_account(), False), ('old-account', True)):
            b.weekly_engine = flags
            with self.assertRaises(ValueError):
                b.send('normal', 'fastJoinRoom', [19, 0, 0, 0], threading.Event(), expected_context='account')
        b._send_packet.assert_not_called()

    def test_mode_role_and_arguments_are_narrow(self):
        c, b = self.bridge()
        for role, name, args in [('master', 'startGame', []), ('normal', 'startGame', [1]),
                                  ('normal', 'fastJoinRoom', [3, 0, 0, 0]),
                                  ('normal', 'fastJoinRoom', [19, 1, 0, 0])]:
            with self.assertRaises((ValueError, SendContextChanged)):
                b.send(role, name, args, threading.Event(), expected_context='account')
        b._send_packet.assert_not_called()

    def test_account_changes_while_queued_do_not_post(self):
        c, b = self.bridge()
        def enqueue(*args, **kwargs):
            c.mutation_context = lambda: 'replacement'
            return kwargs['before_post']()
        b._send_packet.side_effect = enqueue
        with self.assertRaises(SendContextChanged):
            b.send('normal', 'startGame', [], threading.Event(), expected_context='account')

    def test_stop_and_caller_guard_are_checked_at_post(self):
        c, b = self.bridge()
        stop = threading.Event()
        stop.set()
        self.assertFalse(b.send('normal', 'startGame', [], stop, expected_context='account'))
        self.assertFalse(b.send('normal', 'startGame', [], threading.Event(), expected_context='account',
                                before_post=lambda: False))

    def owner(self):
        task = dict(id=8, period='current', targetValue=3, mode_id=19)
        c = SimpleNamespace(phase='battle', report=None, room_id=12,
                            stopped=threading.Event(), bridge=SimpleNamespace(pid=99),
                            mutation_context=lambda: 'account', tasks=lambda: [task],
                            result_qualifies=Mock(return_value=True), poll=Mock(),
                            refresh=Mock(), task_value=lambda t: 1, generation=4,
                            leave_room=Mock(), start_game=Mock())
        o = SimpleNamespace(client=c, task_rows=[], tasks_generation=4, next_refresh=9)
        rounds = NativeWeeklyRounds(o)
        rounds.round = dict(task=8, period='current', context='account', process=None,
                            initialized=False, exit_requested=False, leaving=False, started=0)
        return o, c, rounds

    def test_start_receipt_or_pid_alone_never_confirms_gameinit(self):
        o, c, r = self.owner()
        with patch('macroflow.services.weekly_native.AdventureBattleExit.find_battle', return_value=123), \
             patch('macroflow.services.weekly_native.psutil.Process', return_value='process'), \
             patch('macroflow.services.weekly_native.initialized_battle_launch', return_value=False), \
             patch('macroflow.services.weekly_native.time.monotonic', return_value=1):
            r.advance(lambda: True)
        self.assertFalse(r.round['initialized'])
        self.assertEqual(r.step, '等待Unity加载')

    def test_joined_sends_start_and_waits_for_real_battle(self):
        o, c, r = self.owner()
        c.phase = 'joined'
        r.advance(lambda: True)
        c.start_game.assert_called_once_with()
        self.assertFalse(r.round['initialized'])

    def test_natural_short_round_rereads_and_can_retry_without_workflow_restart(self):
        o, c, r = self.owner()
        c.phase, c.report = 'idle', {'natural': True}
        r.round['initialized'] = True
        with patch('macroflow.services.weekly_native.AdventureBattleExit.find_battle', return_value=None):
            r.advance(lambda: True)
        c.result_qualifies.assert_called_once_with(0)
        c.refresh.assert_called_once_with()
        self.assertIsNone(r.round)
        self.assertEqual(r.step, '核对场次')

    def test_unconfirmed_settlement_or_initialization_does_not_retry(self):
        o, c, r = self.owner()
        c.phase = 'finished'
        for report, initialized, qualifies in [(None, True, True), ({}, False, True), ({}, True, False)]:
            c.report, r.round['initialized'] = report, initialized
            c.result_qualifies.return_value = qualifies
            with self.assertRaises(RuntimeError):
                r.advance(lambda: True)
        c.leave_room.assert_not_called()
        c.refresh.assert_not_called()

    def test_channel_change_does_not_leave_or_start_replacement(self):
        o, c, r = self.owner()
        c.mutation_context = lambda: 'replacement'
        with self.assertRaises(RuntimeError):
            r.advance(lambda: True)
        c.start_game.assert_not_called()
        c.leave_room.assert_not_called()

    def test_only_confirmed_round_process_can_receive_native_exit(self):
        o, c, r = self.owner()
        c.phase, c.report = 'leaving', {'natural': True}
        r.round['initialized'] = True
        r.round['process'] = SimpleNamespace(pid=123, is_running=lambda: False)
        r.exit.request = Mock()
        with patch('macroflow.services.weekly_native.AdventureBattleExit.find_battle', return_value=456):
            r.advance(lambda: True)
        r.exit.request.assert_not_called()

    def test_every_mode_row_has_a_step_even_without_native_mode(self):
        rows, _ = _rows(CATALOG, TASKS)
        self.assertEqual(rows[0]['step'], '待同步')
        c = SimpleNamespace(task_value=lambda t: 1, claimed={7})
        rows, _ = _rows(CATALOG, TASKS, c)
        self.assertEqual(rows[0]['done'], 1)
        self.assertEqual(rows[0]['step'], '待执行')

    def test_existing_normal_channel_is_switched_only_to_server_confirmed_mode_channel(self):
        c = SimpleNamespace(stopped=threading.Event(), mutation_context=lambda: 'context')
        b = c.bridge = SimpleNamespace(pid=1, normal_socket='normal', normal_channel_id=76,
                                      rpg_socket=None, global_socket=None, _normal_joined=None,
                                      normal_catalog_context=lambda: 'catalog-context',
                                      query_normal_catalog=Mock(), normal_catalog=lambda ctx: {76: 1, 77: 2},
                                      search_normal_rooms=Mock(return_value=[{'raceType': 19, 'roomId': 77 * 2**38}]),
                                      admit_normal=Mock(), _normal_account=lambda: 'account')
        b.send = lambda *args, **kwargs: setattr(b, 'weekly_engine', ('account', True))
        r = NativeWeeklyRounds(SimpleNamespace(client=c))
        r._mutex = object()
        with patch('macroflow.services.weekly_native.AdventureBattleExit.find_battle', return_value=None):
            self.assertTrue(r.prepare(19, lambda: True))
        b.admit_normal.assert_called_once_with(77, c.stopped, expected_context='context', allow_switch=True)

    def test_empty_or_wrong_mode_search_does_not_switch_channel(self):
        c = SimpleNamespace(stopped=threading.Event(), mutation_context=lambda: 'context')
        b = c.bridge = SimpleNamespace(pid=1, normal_socket='normal', normal_channel_id=76,
                                      rpg_socket=None, global_socket=None, _normal_joined=None,
                                      normal_catalog_context=lambda: 'catalog-context',
                                      query_normal_catalog=Mock(), normal_catalog=lambda ctx: {76: 1},
                                      search_normal_rooms=Mock(return_value=[{'raceType': 3, 'roomId': 76 * 2**38}]),
                                      admit_normal=Mock())
        r = NativeWeeklyRounds(SimpleNamespace(client=c))
        r._mutex = object()
        with patch('macroflow.services.weekly_native.AdventureBattleExit.find_battle', return_value=None):
            self.assertFalse(r.prepare(19, lambda: True))
        b.admit_normal.assert_not_called()

    def test_initialized_process_exit_without_report_waits_only_bounded_interval(self):
        o, c, r = self.owner()
        r.round['initialized'] = True
        with patch.object(r.exit, 'find_battle', return_value=None), \
             patch('macroflow.services.weekly_native.time.monotonic', return_value=100):
            r.advance(lambda: True)
        self.assertEqual(r.step, '等待结算报告')
        self.assertIsNotNone(r.round)
        c.refresh.assert_not_called()
        with patch.object(r.exit, 'find_battle', return_value=None), \
             patch('macroflow.services.weekly_native.time.monotonic', return_value=131):
            with self.assertRaisesRegex(TimeoutError, '自然结算报告未确认'):
                r.advance(lambda: True)
        self.assertTrue(c.unknown)
        c.start_game.assert_not_called()

    def test_return_error_is_polled_and_exit_request_not_reissued(self):
        o, c, r = self.owner()
        c.phase, c.report = 'idle', {'natural': True}
        r.round['initialized'] = True
        r.round['exit_requested'] = True
        r.exit.request = Mock()
        r.exit.poll = Mock(side_effect=RuntimeError('native return failed'))
        with self.assertRaisesRegex(RuntimeError, 'native return failed'):
            r.advance(lambda: True)
        r.exit.poll.assert_called_once_with()
        r.exit.request.assert_not_called()

    def test_return_without_exit_or_leave_confirmation_has_deadline(self):
        o, c, r = self.owner()
        c.phase, c.report = 'leaving', {'natural': True}
        r.round.update(initialized=True, exit_requested=True, return_deadline=100)
        r.exit.request = Mock()
        with patch('macroflow.services.weekly_native.time.monotonic', return_value=101):
            with self.assertRaisesRegex(TimeoutError, '原生返厅或离房结果未确认'):
                r.advance(lambda: True)
        self.assertTrue(c.unknown)
        r.exit.request.assert_not_called()

    def test_confirmed_report_after_process_exit_can_reread_without_claiming_crash(self):
        o, c, r = self.owner()
        c.phase, c.report = 'idle', {'natural': True}
        r.round['initialized'] = True
        with patch.object(r.exit, 'find_battle', return_value=None):
            r.advance(lambda: True)
        c.refresh.assert_called_once_with()
        self.assertIsNone(r.round)

    def test_natural_disconnect_does_not_erase_proven_launch_identity(self):
        o, c, r = self.owner()
        c.report, c.phase = {'natural': True}, 'leaving'
        r.round['initialized'] = True
        process = SimpleNamespace(pid=123, is_running=lambda: True)
        r.round['process'] = process
        r.exit.request = Mock()
        with patch('macroflow.services.weekly_native.battle_launch_matches_room', return_value=True), \
             patch('macroflow.services.weekly_native.initialized_battle_launch', return_value=False):
            r.advance(lambda: True)
        r.exit.request.assert_called_once_with(99, c.stopped, expected_process=process)

    def test_reused_process_with_another_room_never_receives_return(self):
        o, c, r = self.owner()
        c.report, c.phase = {'natural': True}, 'leaving'
        r.round['initialized'] = True
        r.round['process'] = SimpleNamespace(pid=123, is_running=lambda: True)
        r.exit.request = Mock()
        with patch('macroflow.services.weekly_native.battle_launch_matches_room', return_value=False):
            with self.assertRaisesRegex(RuntimeError, '初始化身份已变化'):
                r.advance(lambda: True)
        r.exit.request.assert_not_called()

    def test_round_observer_false_keeps_round_context_and_blocks_next_join(self):
        o, c, r = self.owner()
        c.phase, c.report = 'idle', {'natural': True}
        r.round['initialized'] = True
        old = r.exit
        old.close = Mock(side_effect=[False, True])
        saved_round = r.round
        with patch.object(old, 'find_battle', return_value=None):
            r.advance(lambda: True)
            self.assertIs(r.round, saved_round)
            self.assertIs(r.exit, old)
            self.assertEqual(r.round['context'], 'account')
            self.assertEqual(r.step, '释放本轮观察器')
            c.refresh.assert_not_called()
            r.advance(lambda: True)
        self.assertEqual(old.close.call_count, 2)
        self.assertIsNot(r.exit, old)
        self.assertIsNone(r.exit.process)
        self.assertIsNone(r.round)
        c.refresh.assert_called_once_with()

    def test_two_consecutive_pids_each_use_a_new_native_return_observer(self):
        o, c, r = self.owner()
        c.phase, c.report = 'idle', {'natural': True}
        first_process = SimpleNamespace(pid=101, is_running=lambda: False)
        r.round.update(initialized=True, process=first_process)
        first_exit = r.exit
        first_exit.process, first_exit.script = first_process, Mock()
        r.advance(lambda: True)
        self.assertIsNone(r.round)
        self.assertIsNot(r.exit, first_exit)
        self.assertIsNone(first_exit.process)
        second_process = SimpleNamespace(pid=102, is_running=Mock(return_value=True))
        r.round = dict(task=8, period='current', context='account', process=second_process,
                       initialized=True, exit_requested=False, leaving=True, started=0)
        second_exit = r.exit
        second_script = Mock()
        def watch(*args, **kwargs):
            second_exit.process, second_exit.script = second_process, second_script
            return 102
        c.phase = 'leaving'
        with patch.object(second_exit, 'watch', side_effect=watch), \
             patch('macroflow.services.weekly_native.battle_launch_matches_room', return_value=True):
            r.advance(lambda: True)
            second_script.post.assert_called_once_with({'type': 'return_to_lobby'})
            r.advance(lambda: True)
            second_script.post.assert_called_once_with({'type': 'return_to_lobby'})
            second_process.is_running.return_value = False
            c.phase = 'idle'
            r.advance(lambda: True)
        self.assertIsNone(r.round)
        self.assertIsNot(r.exit, second_exit)
        self.assertIsNone(second_exit.process)
        self.assertEqual(c.refresh.call_count, 2)

    def test_channel_refresh_publishes_new_generation_and_active_mode_step(self):
        c = SimpleNamespace(phase='idle', catalog=CATALOG, tasks=lambda: TASKS,
                            generation=4, condition=threading.RLock(), tasks_context='account',
                            mutation_context=lambda: 'account', server_ms=1, claimed={7},
                            task_value=lambda task: 1, join=Mock())
        def refresh():
            c.generation, c.tasks_context = 5, 'account'
        c.refresh = refresh
        o = SimpleNamespace(client=c, tasks_generation=4, task_rows=TASKS, completed_run=False,
                            _refresh_tasks=Mock(), running=True, status='正在匹配')
        r = o.native_rounds = NativeWeeklyRounds(o)
        r.prepare = Mock(return_value=True)
        r.advance(lambda: True)
        self.assertEqual(o.tasks_generation, 5)
        self.assertEqual(o.task_rows, TASKS)
        c.join.assert_called_once_with(3)
        session = WeeklySession()
        session._publish(o)
        self.assertEqual(session.snapshot()['modes'][0]['step'], '正在匹配')


if __name__ == '__main__':
    unittest.main()
