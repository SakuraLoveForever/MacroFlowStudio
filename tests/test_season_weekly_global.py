"""GlobalRoom wire contracts and scheduling, using only local fake connections."""
import threading
import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.season_weekly import SeasonWeeklyClient
from macroflow.services.season_weekly import SeasonWeeklyService
from tests.helpers.adventure_transport import mock_packet_send


def message(name, *values):
    return {'functionName': name, 'parameters': list(values)}


def room(key=9000000001, **changes):
    result = dict(roomId=key, raceType=6, status=2, isJoin=True, isEncrypt=False,
                accessNumber=3, limitNumber=16, isGmCreated=False,
                onlyGMJoinObserver=False, observerFlag=False)
    result.update(changes)
    return result


class GlobalWeeklyTests(unittest.TestCase):
    def bridge(self, receiver=None):
        bridge = AdventureBridge(receiver or Mock())
        bridge.session, bridge.script, bridge.master_socket = object(), Mock(), 'master'
        mock_packet_send(bridge)
        return bridge

    def client(self, rooms):
        client = SeasonWeeklyClient(timeout=.01)
        bridge = self.bridge(client)
        bridge.global_socket = 'global'
        client.bridge = bridge
        sent = []

        def send(role, name, values, stopped, **kwargs):
            sent.append((role, name, values))
            if name == 'roomList':
                client.receive(message('callBackShowRoomList', rooms, 99),
                               channel_kind='global', channel_socket='global')
        bridge.send = Mock(side_effect=send)
        return client, sent

    def test_global_table_and_room_list_do_not_claim_normal_socket(self):
        bridge, stopped = self.bridge(), threading.Event()
        self.assertTrue(bridge.discover_global(stopped))
        bridge.observe('master', 'in', message('callbackGetGlobalRoomChannel',
                       [{'id': 99, 'port': 2400}]), 2000)
        bridge.observe('global', 'out', message('heartBeat'), 2400)
        self.assertTrue(bridge.probe_global(stopped))
        bridge.observe('global', 'in', message('callBackShowRoomList', {}, 98), 2400)
        self.assertIsNone(bridge.global_socket)
        bridge.observe('global', 'in', message('callBackShowRoomList', {}, 99), 2400)
        self.assertEqual(bridge.global_socket, 'global')
        self.assertIsNone(bridge.normal_socket)
        for role, name, args in (('global', 'fastJoinRoom', [6, 0, 0, 0]),
                                 ('normal', 'joinRoom', [1.0, '']),
                                 ('master', 'joinRoom', [1.0, ''])):
            with self.assertRaises(ValueError):
                bridge.send(role, name, args, stopped)

    def test_global_join_queries_rooms_then_joins_only_a_matching_safe_room(self):
        rows = [room(1, raceType=3), room(2, isEncrypt=True),
                room(3, accessNumber=16), room(4, isJoin=False),
                room(5, onlyGMJoinObserver=True), room()]
        client, sent = self.client({str(row['roomId']): row for row in rows})
        self.assertTrue(client.join(6))
        self.assertEqual(sent, [('global', 'roomList', []),
                                ('global', 'joinRoom', [9000000001.0, ''])])
        self.assertEqual(client.phase, 'joining')
        client.receive(message('callBackJoinRoom', 1, {'roomId': 9000000002, 'raceType': 6}, []),
                       channel_kind='global', channel_socket='global')
        self.assertEqual(client.phase, 'joining')
        client.receive(message('callBackJoinRoom', 1, {'roomId': 9000000001, 'raceType': 6}, []),
                       channel_kind='normal', channel_socket='normal')
        self.assertEqual(client.phase, 'joining')
        client.receive(message('callBackJoinRoom', 1, {'roomId': 9000000001, 'raceType': 6}, []),
                       channel_kind='global', channel_socket='global')
        self.assertEqual(client.phase, 'joined')

    def test_no_global_candidate_is_a_read_only_wait(self):
        client, sent = self.client([room(isEncrypt=True)])
        self.assertFalse(client.join(6))
        self.assertEqual(sent, [('global', 'roomList', [])])
        self.assertEqual(client.phase, 'idle')
        self.assertFalse(client.unknown)

    def test_global_timeout_is_read_only_and_does_not_retry_a_mutation(self):
        client, sent = self.client([])
        client.bridge.send.side_effect = lambda role, name, values, stopped, **kw: sent.append((role, name, values))
        with self.assertRaises(TimeoutError):
            client.join(6)
        self.assertEqual(sent, [('global', 'roomList', [])])
        self.assertFalse(client.unknown)
        self.assertEqual(client.phase, 'idle')

    def test_existing_global_channel_attaches_and_no_candidate_keeps_service_running(self):
        client, sent = self.client([])
        client.refresh, client.claim_ready = Mock(), Mock()
        client.tasks = Mock(return_value=[])
        service = SeasonWeeklyService(client=client, clock=lambda: 0)
        service.background = Mock()
        service.background.find_battle.return_value = None
        service.start({6: 1}, auto_read=False, listen=False)
        service.tick()
        self.assertTrue(service.running)
        self.assertEqual(sent, [('global', 'roomList', [])])
        self.assertIn('等待', service.status)
        service.tick()
        self.assertEqual(len(sent), 1)

    def test_channel_change_before_start_cannot_send_on_replacement_connection(self):
        client, sent = self.client([room()])
        client.join(6)
        client.receive(message('callBackJoinRoom', 1, {'roomId': 9000000001, 'raceType': 6}, []),
                       channel_kind='global', channel_socket='global')
        client.bridge.global_socket = 'replacement'
        with self.assertRaises(InterruptedError):
            client.start_game()
        self.assertEqual([name for _, name, _ in sent], ['roomList', 'joinRoom'])
        self.assertFalse(client.unknown)

    def test_stop_and_resume_a_confirmed_room_retains_its_connection_context(self):
        client, sent = self.client([room()])
        client.join(6)
        client.receive(message('callBackJoinRoom', 1, {'roomId': 9000000001, 'raceType': 6}, []),
                       channel_kind='global', channel_socket='global')
        client.stop()
        client.stopped.clear()
        self.assertTrue(client.start_game())
        self.assertEqual(sent[-1], ('global', 'startGame', []))

    def test_claim_cannot_use_a_different_account_session_or_master_socket(self):
        for field, replacement in (('session', object()), ('master_socket', 'replacement')):
            client, _ = self.client([])
            client.server_ms = 1794024000000
            client.receive(message('callbackGetActivityDrawTasks', {
                '8003533': {'taskInfo': {'id': 8003533, 'targetValue': 1}, 'value': 1}}, []))
            setattr(client.bridge, field, replacement)
            with self.assertRaises(InterruptedError):
                client.claim_ready()
            client.bridge.send.assert_not_called()
            self.assertFalse(client.unknown)

    def test_global_six_argument_start_and_qualified_natural_report(self):
        client, sent = self.client([room()])
        client.join(6)
        client.receive(message('callBackJoinRoom', 1, {'roomId': 9000000001, 'raceType': 6}, []),
                       channel_kind='global', channel_socket='global')
        client.start_game()
        client.receive(message('callBackStartGame', 123, 9000000001, 'hidden', 1, '', ''),
                       channel_kind='normal', channel_socket='normal')
        self.assertEqual(client.phase, 'starting')
        client.receive(message('callBackStartGame', 123, 9000000001, 'hidden', 1, '', ''),
                       channel_kind='global', channel_socket='global')
        self.assertEqual(client.phase, 'battle')
        report = {'roomId': 9000000001, 'roomData': {'raceType': 6}, 'userReportList': [
            {'characterId': 123, 'operatorId': 0, 'dId': 0,
             'duration': 180, 'disconnectedFlag': False}]}
        client.receive(message('callBackBattleEnd', report),
                       channel_kind='global', channel_socket='global')
        self.assertTrue(client.result_qualifies(180))
        client.leave_room()
        self.assertEqual(sent[-2:], [('global', 'startGame', []), ('global', 'leaveRoom', [])])


if __name__ == '__main__':
    unittest.main()
