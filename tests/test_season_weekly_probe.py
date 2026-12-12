import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.adventure_protocol import encode_rpc
from tests.test_season_weekly import NOW
from tools.probe_season_weekly import (READ_PACKETS, PassiveSeasonWeeklyClient, ReadOnlyBridge,
                                      refresh_waiting_rooms, watch_engine, watch_round)
from tools.unity_game_init import GameInitEvidence


def message(name, *values):
    return {'functionName': name, 'parameters': list(values)}


class PassiveWeeklyProbeTests(unittest.TestCase):
    def test_waiting_refresh_drops_started_full_wrong_mode_and_private_rooms(self):
        first = 2 * 2**38 + 5
        row = {'roomId': first, 'raceType': 3, 'status': 0, 'accessNumber': 2,
               'limitNumber': 8, 'isEncrypt': False}
        rows = [row, {**row, 'roomId': first + 1}, {**row, 'roomId': first + 2, 'status': 2},
                {**row, 'roomId': first + 3, 'isEncrypt': True}, {**row, 'roomId': first + 4, 'raceType': 6},
                {**row, 'roomId': first + 5, 'accessNumber': 8}]
        bridge = Mock()
        bridge.refresh_normal_rooms.return_value = [row, {**rows[1], 'status': 2}]
        stopped = Mock()
        result = refresh_waiting_rooms(bridge, 3, rows, stopped, expected_context='current')
        bridge.refresh_normal_rooms.assert_called_once_with(3, [first, first + 1], stopped,
                                                          expected_context='current')
        self.assertEqual(result, {'waiting_ids_requested': 2, 'rooms_returned': 2,
                                  'waiting_rooms_by_channel': {2: 1}})

    def test_read_only_refresh_rejects_mutation_even_with_query_operation_label(self):
        bridge = ReadOnlyBridge(Mock())
        stopped = Mock()
        query = encode_rpc('refreshRoomStatus', ['549755813893'])
        with patch('tools.probe_season_weekly.AdventureBridge._send_packet') as transport:
            with self.assertRaises(ValueError):
                bridge._send_packet('master', encode_rpc('completeTask', [8003535, False]), stopped,
                                    operation='refreshRoomStatus')
            transport.assert_not_called()
            bridge._send_packet('master', query, stopped, operation='refreshRoomStatus')
            transport.assert_called_once_with('master', query, stopped, operation='refreshRoomStatus')

    def test_all_area_search_allowlist_excludes_other_filters_and_room_mutations(self):
        self.assertIn(encode_rpc('searchRoomListAllChannel', [3, 0, 0]), READ_PACKETS)
        self.assertNotIn(encode_rpc('channelAvaliable', [1099]), READ_PACKETS)
        self.assertNotIn(encode_rpc('completeTask', [8003535, False]), READ_PACKETS)

    def client(self, *, arm=True):
        client = PassiveSeasonWeeklyClient(timeout=.01)
        bridge = client.bridge = SimpleNamespace(session=object(), script=object(), closed=False,
                                                 master_socket='master', normal_socket='normal',
                                                 socket_tokens={'master': 1, 'normal': 2})
        bridge._normal_account = lambda: (bridge.session, bridge.master_socket,
                                          bridge.socket_tokens.get(bridge.master_socket), 0)
        client.server_ms, client.server_at = NOW, client.clock()
        client.progress = {8003533: 0, 8003534: 0}
        client.tasks_context = client.mutation_context()
        client.bridge.send = Mock(side_effect=self.identity_send(client, operator=0, login=0, character=123))
        if arm:
            self.assertTrue(client.read_combat_identity())
            self.assertTrue(client.arm_round(6))
        return client

    @staticmethod
    def identity_send(client, *, operator, login, character):
        def send(role, name, params, stopped, **kwargs):
            if kwargs['before_post']():
                client.receive(message('callbackGetMyRankOverviewInfo', 1, 2043001,
                                       {'infoBean': {'operatorId': operator, 'loginId': login, 'charId': character}}),
                               channel_kind='master', channel_socket='master')
        return send

    @staticmethod
    def read_identity_with_clock(client):
        now = 0.0

        def wait(seconds):
            nonlocal now
            now += seconds

        with (patch('tools.probe_season_weekly.time', SimpleNamespace(monotonic=lambda: now)),
              patch.object(client.condition, 'wait', side_effect=wait)):
            return client.read_combat_identity()

    def test_self_identity_requires_current_post_exact_master_rank_and_typed_fields(self):
        client = self.client(arm=False)
        context = client.mutation_context()
        row = {'infoBean': {'operatorId': 3, 'loginId': 17, 'charId': 123}}

        def send(role, name, params, stopped, **kwargs):
            self.assertEqual((role, name, params), ('master', 'getReducedRankOverviewInfo', [2043001]))
            self.assertEqual(kwargs['expected_context'], context)
            client.receive(message('callbackGetMyRankOverviewInfo', 1, 2043001, row),
                           channel_kind='master', channel_socket='master')
            self.assertFalse(client.combat_identity_confirmed)
            self.assertTrue(kwargs['before_post']())
            for socket, code, rank_id, overview in (
                    ('other', 1, 2043001, row), ('master', 1, 2043002, row), ('master', 0, 2043001, row),
                    ('master', 1, 2043001, {'infoBean': {**row['infoBean'], 'charId': True}}),
                    ('master', 1, 2043001, {'infoBean': {**row['infoBean'], 'charId': 123.5}}),
                    ('master', 1, 2043001, {'infoBean': {**row['infoBean'], 'charId': '123'}})):
                client.receive(message('callbackGetMyRankOverviewInfo', code, rank_id, overview),
                               channel_kind='master', channel_socket=socket)
                self.assertFalse(client.combat_identity_confirmed)
            doubles = {'infoBean': {key: float(value) for key, value in row['infoBean'].items()}}
            client.receive(message('callbackGetMyRankOverviewInfo', 1.0, 2043001.0, doubles),
                           channel_kind='master', channel_socket='master')

        client.bridge.send.side_effect = send
        self.assertTrue(client.read_combat_identity())
        self.assertTrue(client.arm_round(6))
        character = 3 * 10**12 + 17 * 10**8 + 123
        self.roster(client, self.player(character))
        client.receive(message('callBackStartGame', character, 9, 'hidden', 1, '', '', ''),
                       channel_kind='normal', channel_socket='normal')
        self.assertTrue(client.combat_role_confirmed)
        client.bridge.socket_tokens['master'] += 1
        self.assertFalse(client.combat_identity_confirmed)

    def test_self_identity_retries_the_same_read_after_a_missing_reply(self):
        client = self.client(arm=False)
        fill_identity = self.identity_send(client, operator=3, login=17, character=123)
        calls = []

        def send(role, name, params, stopped, **kwargs):
            calls.append((role, name, params, kwargs['expected_context']))
            if len(calls) == 1:
                self.assertTrue(kwargs['before_post']())
                return
            fill_identity(role, name, params, stopped, **kwargs)

        client.bridge.send.side_effect = send
        self.assertTrue(self.read_identity_with_clock(client))
        expected = ('master', 'getReducedRankOverviewInfo', [2043001], client.mutation_context())
        self.assertEqual(calls, [expected, expected])

    def test_self_identity_does_not_repeat_after_the_authenticated_connection_changes(self):
        for changed in ('master', 'normal'):
            with self.subTest(changed=changed):
                client = self.client(arm=False)

                def send(_role, _name, _params, _stopped, **kwargs):
                    self.assertTrue(kwargs['before_post']())
                    client.bridge.socket_tokens[changed] += 1

                client.bridge.send.side_effect = send
                self.assertFalse(client.read_combat_identity())
                client.bridge.send.assert_called_once()

    def test_self_identity_late_reply_prevents_a_second_native_post(self):
        client = self.client(arm=False)
        posts = []

        def send(_role, _name, _params, _stopped, **kwargs):
            if posts:
                client.receive(message('callbackGetMyRankOverviewInfo', 1, 2043001,
                                       {'infoBean': {'operatorId': 3, 'loginId': 17, 'charId': 123}}),
                               channel_kind='master', channel_socket='master')
            if not kwargs['before_post']():
                return False
            posts.append(1)

        client.bridge.send.side_effect = send
        self.assertTrue(self.read_identity_with_clock(client))
        self.assertEqual(posts, [1])

    def test_ordinary_room_owner_uses_the_authenticated_self_profile(self):
        client = self.client(arm=False)
        owner = 3_001_700_000_123
        profile = message('callbackUserEtherBeanInfo', {'gCid': float(owner)})

        def send(role, name, params, stopped, **kwargs):
            self.assertEqual((role, name, params), ('master', 'onUserEtherBeanInfo', []))
            self.assertEqual(set(kwargs), {'before_post'})
            client.receive(profile, channel_kind='master', channel_socket='master')
            self.assertIsNone(client.room_owner_id)
            self.assertTrue(kwargs['before_post']())
            client.receive(profile, channel_kind='normal', channel_socket='normal')
            client.receive(profile, channel_kind='master', channel_socket='other')
            client.receive(message('callbackGetMyRankOverviewInfo', 1, 2043001,
                                   {'infoBean': {'operatorId': 3, 'loginId': 17, 'charId': 123}}),
                           channel_kind='master', channel_socket='master')
            self.assertIsNone(client.room_owner_id)
            for invalid in (0, True, 1.5, float('inf'), 2**53, str(owner)):
                client.receive(message('callbackUserEtherBeanInfo', {'gCid': invalid}),
                               channel_kind='master', channel_socket='master')
                self.assertIsNone(client.room_owner_id)
            client.receive(profile, channel_kind='master', channel_socket='master')

        client.bridge.send.side_effect = send
        self.assertTrue(client.read_room_owner_identity())
        self.assertEqual(client.room_owner_id, owner)
        self.assertFalse(client.combat_identity_confirmed)
        client.bridge.send.assert_called_once()

    def test_room_owner_is_available_without_a_channel_or_weekly_tasks(self):
        client = self.client(arm=False)
        client.bridge.normal_socket = None
        client.tasks_context = client.server_ms = None

        def send(_role, _name, _params, _stopped, *, before_post, **_context):
            self.assertTrue(before_post())
            client.receive(message('callbackUserEtherBeanInfo', {'gCid': 3001.0}),
                           channel_kind='master', channel_socket='master')
            return True

        client.bridge.send.side_effect = send
        self.assertTrue(client.read_room_owner_identity())
        self.assertEqual(client.room_owner_id, 3001)

    def test_room_owner_survives_a_channel_change_before_the_self_profile_reply(self):
        client = self.client(arm=False)

        def send(_role, _name, _params, _stopped, *, before_post, **_context):
            self.assertTrue(before_post())
            client.bridge.socket_tokens['normal'] += 1
            client.receive(message('callbackUserEtherBeanInfo', {'gCid': 3001}),
                           channel_kind='master', channel_socket='master')
            return True

        client.bridge.send.side_effect = send
        self.assertTrue(client.read_room_owner_identity())
        client.bridge.normal_socket = None
        self.assertEqual(client.room_owner_id, 3001)
        client.bridge.socket_tokens['master'] += 1
        self.assertIsNone(client.room_owner_id)

    def test_room_owner_rejects_reply_on_replaced_master_incarnation(self):
        client = self.client(arm=False)

        def send(_role, _name, _params, _stopped, *, before_post, **_context):
            self.assertTrue(before_post())
            client.bridge.socket_tokens['master'] += 1
            client.receive(message('callbackUserEtherBeanInfo', {'gCid': 3001}),
                           channel_kind='master', channel_socket='master')
            return True

        client.bridge.send.side_effect = send
        with self.assertRaisesRegex(SendContextChanged, '大厅账号连接已变化'):
            client.read_room_owner_identity()
        self.assertIsNone(client.room_owner_id)
        client.bridge.send.assert_called_once()

    def test_ordinary_room_owner_does_not_fall_back_to_ranking(self):
        client = self.client(arm=False)
        client.bridge.send.side_effect = lambda *args, **kwargs: kwargs['before_post']()
        self.assertFalse(client.read_room_owner_identity())
        self.assertFalse(client.read_room_owner_identity())
        client.bridge.send.assert_called_once()
        self.assertEqual(client.bridge.send.call_args.args[:3], ('master', 'onUserEtherBeanInfo', []))

    def test_matching_room_seat_for_a_different_start_actor_does_not_count(self):
        client = self.client()
        self.roster(client, self.player(456))
        client.receive(message('callBackStartGame', 456, 9, 'hidden', 1, '', '', ''),
                       channel_kind='normal', channel_socket='normal')
        self.assertTrue(client.start_observed)
        self.assertFalse(client.combat_role_confirmed)
        self.assertFalse(client.started)

    def test_round_watch_stops_before_arming_when_identity_read_is_unconfirmed(self):
        client = Mock()
        client.read_combat_identity.return_value = False
        with patch('tools.probe_season_weekly.AdventureBattleExit.find_battle', return_value=None):
            result = watch_round(client, 6, .1)
        self.assertEqual(result, {'round_status': 'combat_identity_unconfirmed', 'combat_identity_confirmed': False})
        client.arm_round.assert_not_called()

    def test_engine_watch_accepts_only_the_same_authenticated_master_push(self):
        client = self.client()
        config = message('onGetHallConfig', {'microUseUnityClient': '1', 'normalChannelUseUnity': 'true',
                                            'unrelated': 'discarded'})
        self.assertTrue(client.arm_engine_watch())
        client.receive(config, channel_kind='normal', channel_socket='normal')
        client.receive(config, channel_kind='master', channel_socket='other')
        self.assertIsNone(client.engine_flags)
        client.receive(config, channel_kind='master', channel_socket='master')
        self.assertEqual(client.engine_flags, {'microUseUnityClient': True, 'normalChannelUseUnity': True})
        client.bridge.socket_tokens['master'] = 4
        self.assertIsNone(client.engine_flags)
        client.receive(config, channel_kind='master', channel_socket='master')
        self.assertIsNone(client.engine_flags)

    def test_engine_watch_needs_a_fresh_read_and_bound_ordinary_room_channel(self):
        client = self.client()
        client.tasks_context = None
        self.assertFalse(client.arm_engine_watch())
        client.bridge.normal_socket = None
        client.tasks_context = client.mutation_context()
        self.assertFalse(client.arm_engine_watch())

    def test_engine_watch_reports_observed_config_without_sending_a_config_query(self):
        client = self.client()
        client.refresh = Mock()
        arm = client.arm_engine_watch

        def arm_then_push():
            ready = arm()
            client.receive(message('onGetHallConfig', {'microUseUnityClient': '1', 'normalChannelUseUnity': True}),
                           channel_kind='master', channel_socket='master')
            return ready

        client.arm_engine_watch = arm_then_push
        self.assertEqual(watch_engine(client, .01), {
            'engine_status': 'ordinary_unity_config_observed',
            'engine_flags': {'microUseUnityClient': True, 'normalChannelUseUnity': True}})
        client.refresh.assert_called_once_with()
        self.assertFalse(any(b'getHallConfig' in packet for packet in READ_PACKETS))

    def test_engine_watch_never_combines_partial_configs_or_treats_false_as_enabled(self):
        client = self.client()
        client.arm_engine_watch()
        for row in ({'microUseUnityClient': '1'}, {'normalChannelUseUnity': '1'}):
            client.receive(message('onGetHallConfig', row), channel_kind='master', channel_socket='master')
        self.assertEqual(client.engine_flags, {'microUseUnityClient': None, 'normalChannelUseUnity': True})
        client.receive(message('onGetHallConfig', {'microUseUnityClient': '0', 'normalChannelUseUnity': True}),
                       channel_kind='master', channel_socket='master')
        self.assertEqual(client.engine_flags, {'microUseUnityClient': False, 'normalChannelUseUnity': True})

    def test_bridge_dispatches_hall_config_only_for_the_verified_master(self):
        receiver = Mock(channel_receipts=True)
        bridge = ReadOnlyBridge(receiver)
        bridge.master_socket = 'master'
        config = message('onGetHallConfig', {'microUseUnityClient': '1', 'normalChannelUseUnity': '1'})
        bridge.observe('other', 'in', config, 2000)
        bridge.observe('master', 'out', config, 2000)
        receiver.receive.assert_not_called()
        bridge.observe('master', 'in', config, 2000)
        receiver.receive.assert_called_once_with(config, channel_kind='master', channel_socket='master')

    def round(self, client, *, room=9, seconds=180, character=123, socket='normal'):
        client.receive(message('callBackStartGame', 123, 9, 'hidden', 1, '', '', ''),
                       channel_kind='normal', channel_socket='normal')
        client.receive(message('callBackBattleEnd', {
            'roomId': room, 'roomData': {'raceType': 6}, 'userReportList': [
                {'characterId': character, 'dId': 0, 'operatorId': 0,
                 'duration': seconds, 'disconnectedFlag': False}]}),
            channel_kind='normal', channel_socket=socket)

    def roster(self, client, *rows, room=9, mode=6, socket='normal'):
        client.receive(message('callBackJoinRoom', 1, {'id': room, 'raceType': mode}, list(rows)),
                       channel_kind='normal', channel_socket=socket)

    @staticmethod
    def player(character=123, *, team=1, observer=False):
        return {'characterId': character, 'team': team, 'observerFlag': observer}

    def test_passive_start_and_exact_server_progress_delta(self):
        client = self.client()
        self.roster(client, self.player(), self.player(456, team=-1, observer=True))
        client.receive(message('callBackRefreshCurrentRoom', {'id': 9, 'raceType': 6}),
                       channel_kind='normal', channel_socket='normal')
        client.receive(message('callBackChangeGameToObserver', 123, False),
                       channel_kind='normal', channel_socket='normal')
        self.round(client)
        self.assertEqual(client.phase, 'finished')
        self.assertTrue(client.combat_role_confirmed)
        client.progress = {8003533: 1, 8003534: 2}
        client.sequences['tasks'] += 1
        self.assertEqual(client.progress_evidence(), [{'task': 8003533, 'before': 0, 'after': 1}])

    def test_round_does_not_credit_an_uninitialized_unity_process(self):
        client = Mock(started=True, start_observed=True, combat_role_confirmed=True, combat_identity_confirmed=True,
                      phase='battle', room_id=9, report={}, watch_context='session')
        client.connection_context.return_value = 'session'
        with patch('tools.probe_season_weekly.AdventureBattleExit.find_battle',
                   side_effect=[None, None, 17]), \
                patch('tools.probe_season_weekly.psutil.Process') as process, \
                patch('tools.probe_season_weekly.initialized_battle_launch', return_value=False) as initialized:
            result = watch_round(client, 6, .1)
        self.assertEqual(result['round_status'], 'round_not_confirmed')
        self.assertFalse(result['bound_battle_seen'])
        initialized.assert_called_once_with(process.return_value, '9')

    def test_bound_unity_launch_and_task_delta_still_need_explicit_wire_combat(self):
        for evidence, status in ((None, 'progress_observed'),
                                 (GameInitEvidence(77, 2), 'progress_observed'),
                                 (GameInitEvidence(78, 1), 'progress_observed'),
                                 (GameInitEvidence(77, 1), 'progress_confirmed')):
            with self.subTest(evidence=evidence):
                client = self.client(arm=False)
                client.bridge.pid = 19
                client.refresh = Mock()
                client.progress_evidence = Mock(return_value=[{'task': 8003533, 'before': 0, 'after': 1}])

                def find_battle(_):
                    if client.watch_context is None:
                        return None
                    if not client.start_observed:
                        client.receive(message('callBackJoinRoom', 1, {'id': 9, 'raceType': 6, 'sceneId': 77},
                                               [self.player()]), channel_kind='normal', channel_socket='normal')
                        client.receive(message('callBackStartGame', 123, 9, '192.0.2.8', 1800, '', '', ''),
                                       channel_kind='normal', channel_socket='normal')
                    return 17

                def initialized(*_):
                    self.round(client)
                    return True

                check_opening = Mock(return_value=evidence)
                with patch('tools.probe_season_weekly.AdventureBattleExit.find_battle',
                           side_effect=find_battle), \
                        patch('tools.probe_season_weekly.psutil.Process') as process, \
                        patch('tools.probe_season_weekly.initialized_battle_launch', side_effect=initialized):
                    options = {'check_opening': check_opening} if evidence is not None else {}
                    result = watch_round(client, 6, .1, **options)
                self.assertEqual(result['round_status'], status)
                self.assertEqual(result['unity_combat_confirmed'], status == 'progress_confirmed')
                if evidence is not None:
                    process_arg, start = check_opening.call_args.args
                    self.assertIs(process_arg, process.return_value)
                    self.assertEqual((start.room_id, start.mode_id, start.scene_id, start.team, start.peer),
                                     (9, 6, 77, 1, ('192.0.2.8', 1800)))

    def test_other_room_socket_player_or_short_round_never_explains_progress(self):
        for changed in ({'room': 10}, {'socket': 'other'}, {'character': 456}, {'seconds': 179}):
            with self.subTest(changed=changed):
                client = self.client()
                self.roster(client, self.player())
                self.round(client, **changed)
                client.progress = {8003533: 1}
                client.sequences['tasks'] += 1
                self.assertEqual(client.progress_evidence(), [])

    def test_conflicting_same_room_scene_invalidates_start_for_wire_checks(self):
        client = self.client()
        client.receive(message('callBackJoinRoom', 1, {'id': 9, 'raceType': 6, 'sceneId': 77}, [self.player()]),
                       channel_kind='normal', channel_socket='normal')
        client.receive(message('callBackStartGame', 123, 9, '192.0.2.8', 1800, '', '', ''),
                       channel_kind='normal', channel_socket='normal')
        self.assertEqual(client.natural_start.scene_id, 77)

        for scene in (78, 77):
            client.receive(message('callBackRefreshCurrentRoom', {'id': 9, 'raceType': 6, 'sceneId': scene}),
                           channel_kind='normal', channel_socket='normal')
            self.assertIsNone(client.natural_start)

    def test_account_or_socket_reuse_discards_previous_progress_baseline(self):
        client = self.client()
        self.roster(client, self.player())
        self.round(client)
        client.progress = {8003533: 1}
        client.sequences['tasks'] += 1
        client.bridge.socket_tokens['master'] = 3
        self.assertEqual(client.progress_evidence(), [])

    def test_start_and_report_need_the_unique_own_combat_seat_in_the_same_room(self):
        for rows, options in (([], {}), ([self.player(456)], {}), ([self.player(observer=True)], {}),
                              ([self.player(observer=0)], {}), ([self.player(team=0)], {}),
                              ([self.player(), self.player()], {}), ([self.player()], {'room': 10}),
                              ([self.player()], {'mode': 3}), ([self.player()], {'socket': 'other'})):
            with self.subTest(rows=rows, options=options):
                client = self.client()
                self.roster(client, *rows, **options)
                self.round(client)
                client.progress = {8003533: 1}
                client.sequences['tasks'] += 1
                self.assertFalse(client.started)
                self.assertIsNone(client.report)
                self.assertEqual(client.progress_evidence(), [])

    def test_role_lost_before_settlement_does_not_credit_progress(self):
        client = self.client()
        self.roster(client, self.player())
        client.receive(message('callBackStartGame', 123, 9, 'hidden', 1, '', '', ''),
                       channel_kind='normal', channel_socket='normal')
        self.assertTrue(client.combat_role_confirmed)
        client.receive(message('callBackChangeTeam', 123, 1, True),
                       channel_kind='normal', channel_socket='normal')
        client.receive(message('callBackChangeTeam', 123, 1, False),
                       channel_kind='normal', channel_socket='normal')
        self.round(client)
        client.progress = {8003533: 1}
        client.sequences['tasks'] += 1
        self.assertFalse(client.combat_role_confirmed)
        self.assertEqual(client.progress_evidence(), [])

    def test_role_change_or_departure_before_start_overrides_the_join_snapshot(self):
        for update in (message('callBackChangeTeam', 123, 1, True),
                       message('callBackChangeGameToObserver', 123, True),
                       message('callBackUserLeave', 456, 123),
                       message('callBackUserWasKicked', 123), message('callBackLeaveRoom'),
                       message('callBackRefreshUser', [self.player(observer=True)]),
                       message('callBackRefreshUser', self.player(456))):
            with self.subTest(update=update):
                client = self.client()
                self.roster(client, self.player())
                client.receive(update, channel_kind='normal', channel_socket='normal')
                self.round(client)
                self.assertFalse(client.started)
                self.assertIsNone(client.report)

    def test_bridge_forwards_native_roster_change_only_on_a_bound_room_channel(self):
        receiver = Mock(channel_receipts=True)
        bridge = ReadOnlyBridge(receiver)
        bridge.normal_socket = 'normal'
        update = message('callBackChangeTeam', 123, 1, True)
        bridge.observe('other', 'in', update, 2125)
        receiver.receive.assert_not_called()
        bridge.observe('normal', 'in', update, 2125)
        receiver.receive.assert_called_once_with(update, channel_kind='normal', channel_socket='normal')
        observer_update = message('callBackChangeGameToObserver', 123, True)
        bridge.observe('normal', 'in', observer_update, 2125)
        receiver.receive.assert_called_with(observer_update, channel_kind='normal', channel_socket='normal')
