"""Generated 61a6ba442 cancellation and 7397b8ca TCP/absence regressions.

All process, room and IO boundaries are inert fixtures; the owner functions run.
"""
from collections import namedtuple
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hypothesis import given, settings, strategies as st
import psutil

from macroflow.execution import adventure_battle_exit as battle_exit
from macroflow.execution import ssjj_challenge_actions as rooms, ssjj_input_hooks
from macroflow.execution import zeustool_native_runner as native
from macroflow.execution.player.control import PlaybackStopped

Address = namedtuple('addr', 'ip port')
ROOM = {'channel': 'adventure', 'mode': '1', 'difficulty': 1016,
        'multiple_id': 101601, 'room_password': '132'}


def connection(index, ip, port, status):
    return SimpleNamespace(fd=index, status=status,
                           raddr=() if ip is None else Address(ip, port))


IPS = st.sampled_from([None, '127.0.0.1', '127.0.0.2', '::1', '198.51.100.7', '203.0.113.9'])
PORTS = st.sampled_from([0, 80, 443, 5024])
STATUSES = st.sampled_from([psutil.CONN_ESTABLISHED, psutil.CONN_CLOSE_WAIT, psutil.CONN_LISTEN])
CONNECTIONS = st.lists(st.tuples(IPS, PORTS, STATUSES), max_size=30)
UNRELATED_CONNECTIONS = st.lists(st.one_of(
    st.tuples(st.sampled_from([None, '127.0.0.1']), PORTS, STATUSES),
    st.tuples(IPS, st.just(80), STATUSES),
    st.tuples(IPS, PORTS, st.sampled_from([psutil.CONN_CLOSE_WAIT, psutil.CONN_LISTEN]))), max_size=30)


class NativeAdmissionProperties(unittest.TestCase):
    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(room_requested=st.booleans(), stop_before_checkpoint=st.booleans(),
           source_globals=st.one_of(st.none(), st.dictionaries(st.text(max_size=8), st.integers(), max_size=3)))
    def test_61a6ba442_cancelled_entry_never_probes_creates_binds_or_executes(self, room_requested,
                                                                          stop_before_checkpoint, source_globals):
        stopped = Event()
        player = Mock(stop_event=stopped)
        if stop_before_checkpoint:
            stopped.set()
        else:
            player.wait_while_paused.side_effect = stopped.set
        program = Mock()
        metadata = {'map_ids': [100001]}
        with (patch.object(native, 'load_native_program', return_value=(metadata, program)) as load,
              patch.object(ssjj_input_hooks, 'battle_pids') as probe,
              patch.object(rooms, 'run_challenge_action') as create,
              patch.object(rooms, 'native_adventure_process') as admission,
              patch.object(native, 'NativeBattleDriver') as driver,
              patch.object(native, 'NativeAutorouteRuntime') as runtime):
            with self.assertRaises(PlaybackStopped):
                native.run_native_autoroute('fixture.py', player, room=dict(ROOM) if room_requested else None,
                                            source_globals=source_globals)
        load.assert_called_once_with('fixture.py')
        player._stop_mojin_aim.assert_called_once_with()
        player.wait_while_paused.assert_called_once_with()
        for boundary in (probe, create, admission, driver, runtime, program):
            boundary.assert_not_called()

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(reason=st.text(min_size=1, max_size=30))
    def test_invalid_source_is_validated_before_cancellation(self, reason):
        stopped = Event()
        stopped.set()
        player = Mock(stop_event=stopped)
        with (patch.object(native, 'load_native_program', side_effect=ValueError(reason)),
              patch.object(native, 'NativeBattleDriver') as driver,
              patch.object(ssjj_input_hooks, 'battle_pids') as probe):
            with self.assertRaises(ValueError) as error:
                native.run_native_autoroute('invalid.py', player, room=dict(ROOM))
        self.assertEqual(str(error.exception), reason)
        player._stop_mojin_aim.assert_not_called()
        player.wait_while_paused.assert_not_called()
        driver.assert_not_called()
        probe.assert_not_called()

    def test_runtime_error_then_cancellation_does_not_create_another_room(self):
        stopped = Event()
        player = Mock(stop_event=stopped, _created_challenge_battle=None)
        pauses = []

        def pause():
            pauses.append(None)
            if len(pauses) == 2:
                stopped.set()

        def create_room(*args):
            player._created_challenge_battle = SimpleNamespace(process='fixture')

        player.wait_while_paused.side_effect = pause
        runtime = Mock()
        runtime.run.side_effect = RuntimeError('fixture runtime rejected map')
        program = Mock()
        with (patch.object(native, 'load_native_program', return_value=({'map_ids': [100001]}, program)),
              patch.object(ssjj_input_hooks, 'battle_pids', return_value=[]),
              patch.object(rooms, 'run_challenge_action', side_effect=create_room) as create,
              patch.object(rooms, 'native_adventure_process', return_value='fixture') as admission,
              patch.object(native, 'NativeBattleDriver') as driver,
              patch.object(native, 'NativeAutorouteRuntime', return_value=runtime)):
            with self.assertRaises(PlaybackStopped) as error:
                native.run_native_autoroute('fixture.py', player, room=dict(ROOM))
        self.assertIsInstance(error.exception.__cause__, RuntimeError)
        self.assertEqual(str(error.exception.__cause__), 'fixture runtime rejected map')
        create.assert_called_once_with(player, {**ROOM, 'type': rooms.CREATE_AND_JOIN_ROOM})
        admission.assert_called_once_with(player, ROOM)
        driver.assert_called_once_with(player, {'map_ids': [100001]}, room=ROOM)
        runtime.run.assert_called_once_with(program, source_globals=None)
        program.assert_not_called()
        self.assertEqual(len(pauses), 2)
        self.assertTrue(any('fixture runtime rejected map' in call.args[0] for call in player._log_event.call_args_list))


class BattleTcpProperties(unittest.TestCase):
    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(rows=CONNECTIONS)
    def test_7397b8ca_exact_filter_preserves_order_and_connection_result(self, rows):
        records = [connection(index, *row) for index, row in enumerate(rows)]
        process = Mock()
        process.net_connections.return_value = records
        expected_indices = [index for index, (ip, port, status) in enumerate(rows)
                            if ip is None or (ip != '127.0.0.1' and port != 80)]
        actual = battle_exit.battle_tcp_connections(process)
        self.assertEqual([item.fd for item in actual], expected_indices)
        for item, index in zip(actual, expected_indices):
            self.assertIs(item, records[index])
        process.net_connections.assert_called_once_with(kind='tcp')
        expected_connected = any(ip is not None and ip != '127.0.0.1' and port != 80
                                 and status == psutil.CONN_ESTABLISHED for ip, port, status in rows)
        self.assertIs(battle_exit.battle_process_connected(process), expected_connected)
        self.assertEqual(process.net_connections.call_count, 2)

    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(samples=st.lists(UNRELATED_CONNECTIONS, min_size=3, max_size=3))
    def test_7397b8ca_unrelated_connections_do_not_reset_confirmed_absence(self, samples):
        process = Mock(pid=42)
        process.net_connections.side_effect = [
            [connection(index, *row) for index, row in enumerate(rows)] for rows in samples]
        process.is_running.return_value = True
        process.kill.side_effect = lambda: setattr(process.is_running, 'return_value', False)
        waits = []
        stopped = SimpleNamespace(wait=waits.append)
        stop_check = Mock()
        checkpoint = Mock()
        still_owned = Mock(return_value=True)
        with patch.object(battle_exit, 'battle_loading_tcp_eof', return_value=('login', 'eof')):
            result = battle_exit.close_disconnected_loading_battle(
                process, 'confirmed-room', stopped, still_owned=still_owned,
                check_stop=stop_check, checkpoint=checkpoint)
        self.assertIsNotNone(result)
        self.assertIn('已确认退出', result)
        self.assertEqual(waits, [.5, .5])
        self.assertEqual(process.net_connections.call_count, 3)
        self.assertEqual(still_owned.call_count, 2)
        self.assertEqual(stop_check.call_count, 3)
        self.assertEqual(checkpoint.call_count, 2)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)

    def test_ipv6_loopback_is_counterexample_to_filtering_all_loopback_addresses(self):
        process = Mock()
        ipv6 = connection(1, '::1', 5024, psutil.CONN_ESTABLISHED)
        process.net_connections.return_value = [ipv6]
        self.assertEqual(battle_exit.battle_tcp_connections(process), [ipv6])
        self.assertIs(battle_exit.battle_process_connected(process), True)


if __name__ == '__main__':
    unittest.main()
