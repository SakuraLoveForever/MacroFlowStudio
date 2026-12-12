import copy
import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession, load_catalog


def catalog():
    base = dict(chapter_id=1, level_id=1, difficulty_type=6, challenge_type=11,
                challenge_max=10, action_point=0, limit_lv=0, min_fighting_value=0,
                room_players=6, no_look=1, name='工业区01', map_type=1,
                multiples=[{'id': 2, 'ordinal': 1, 'multipleCost': 1},
                           {'id': 99, 'ordinal': 7, 'multipleCost': 1}])
    diffs = {'16': dict(base, id=16), '19': dict(base, id=19, difficulty_type=9),
             '26': dict(base, id=26, chapter_id=2, map_type=27)}
    return {'multiple_unlock_nodes': [{'id': 7, 'mapId': 2, 'round': 1, 'lmtNodeList': '7',
                                      'difficulty_multiples': {'26': 500}},
                                     {'id': 8, 'mapId': 2, 'round': 1, 'lmtNodeList': '7',
                                      'difficulty_multiples': {'26': 501}},
                                     {'id': 9, 'mapId': 2, 'round': 1, 'lmtNodeList': '7',
                                      'difficulty_multiples': {'26': 2}}],
            'chapters': [{'id': 1, 'name': '工业区', 'map_type': 1},
                         {'id': 2, 'name': '荒漠边城', 'map_type': 27}], 'difficulties': diffs}


def room(key='1', diff=16, **values):
    return dict(roomId=key, rpgGameDifficultyId=diff, multipleId=2, capacity=6,
                currentUserCount=2, roomStatus=0, isPswRoom=False, isTeamMember=False,
                isFriend=False, isBlackList=False, bonus=0, rpgLevel=0, ownerTeamName='', **values)


def player():
    return dict(bonus=1000, lv=100, normalActionPoint=500, challengeNumRecord={'11': 0}, active_nodes=[7])


class RoomPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = RoomPolicy(catalog())

    def test_chapter_priority_precedes_difficulty_then_multiplier(self):
        rooms = [room('1'), room('2'), room('3', 19), room('4', 26)]
        rooms[1]['multipleId'] = 99
        actual = self.policy.candidates(rooms, [2, 1], player(), '')
        self.assertEqual([r['roomId'] for r in actual], ['4', '3', '2', '1'])
        ascending = self.policy.candidates(rooms, [1, 2], player(), '')
        self.assertEqual([r['roomId'] for r in ascending], ['3', '2', '1', '4'])

    def test_password_foreign_guild_power_level_full_and_unknown_are_excluded(self):
        overrides = [{'isPswRoom': True}, {'isTeamMember': True, 'ownerTeamName': '别人'},
                     {'bonus': 1001}, {'rpgLevel': 101}, {'currentUserCount': 6},
                     {'roomStatus': -1}, {'isFriend': True}, {'isPswRoom': None}]
        for fields in overrides:
            entry = room()
            entry.update(fields)
            with self.subTest(fields=fields):
                self.assertEqual(self.policy.candidates([entry], [1], player(), '自己'), [])
        own = room()
        own.update(isTeamMember=True, ownerTeamName='自己', bonus=1000)
        self.assertEqual(len(self.policy.candidates([own], [1], player(), '自己')), 1)

    def test_no_quota_and_unknown_quota_do_not_join(self):
        for used in (10, 11, None):
            who = player()
            who['challengeNumRecord'] = None if used is None else {'11': used}
            self.assertEqual(self.policy.candidates([room()], [1], who, ''), [])

    def test_exhausted_classic_stage_excludes_ordinary_hard_and_nightmare_rooms(self):
        policy = RoomPolicy(load_catalog())
        who = dict(player(), challengeNumRecord={
            '100081600': 100, '100082600': 100, '100087600': 100,
        }, completed=[1000811, 1000812, 1000813, 1000821, 1000822, 1000823,
                      1000871, 1000872, 1000873])
        for difficulty in who['completed']:
            with self.subTest(difficulty=difficulty):
                entry = dict(room(diff=difficulty), multipleId=1)
                self.assertEqual(policy.candidates([entry], [8], who, ''), [])

    def test_classic_fallback_uses_its_own_stage_quota_and_keeps_difficulty_order(self):
        policy = RoomPolicy(load_catalog())
        entries = [dict(room(str(index), difficulty), multipleId=1)
                   for index, difficulty in enumerate((1000813, 1000821, 1000822, 1000823), 1)]
        who = dict(player(), challengeNumRecord={'100081600': 100, '100082600': 99},
                   completed=[1000813, 1000821, 1000822, 1000823])
        self.assertEqual([row['rpgGameDifficultyId'] for row in
                          policy.candidates(entries, [8], who, '')],
                         [1000823, 1000822, 1000821])

    def test_stage_without_a_finite_quota_still_accepts_unlimited_rooms(self):
        data = catalog()
        data['difficulties'] = {'13': dict(data['difficulties']['16'], id=13,
                                         difficulty_type=3, challenge_type=0, challenge_max=0)}
        self.assertEqual([row['roomId'] for row in
                          RoomPolicy(data).candidates([room(diff=13)], [1], player(), '')], ['1'])

    def test_only_occupied_existing_rooms_are_candidates(self):
        entries = [room('1'), room('2'), room('3')]
        entries[0]['currentUserCount'] = 0
        entries[1]['currentUserCount'] = 1
        entries[2]['currentUserCount'] = 6
        self.assertEqual([r['roomId'] for r in self.policy.candidates(entries, [1], player(), '')], ['2'])

    def test_new_mainline_cost_must_fit_challenges_but_ignores_energy(self):
        data = catalog()
        data['difficulties']['26']['action_point'] = 50
        data['difficulties']['26']['multiples'] = [{'id': 500, 'ordinal': 2, 'multipleCost': 3},
                                                 {'id': 501, 'ordinal': 3, 'multipleCost': 5}]
        policy = RoomPolicy(data)
        rows = [room('1', 26), room('2', 26)]
        rows[0]['multipleId'], rows[1]['multipleId'] = 500, 501
        who = player()
        self.assertEqual([r['roomId'] for r in policy.candidates(rows, [2], who, '')], ['2', '1'])
        who['normalActionPoint'] = 200
        self.assertEqual([r['roomId'] for r in policy.candidates(rows, [2], who, '')], ['2', '1'])
        who['challengeNumRecord']['11'] = 8
        self.assertEqual(policy.candidates(rows, [2], who, ''), [])

    def test_locked_new_mainline_multiplier_is_not_a_candidate(self):
        who = player()
        who['active_nodes'] = []
        self.assertEqual(self.policy.candidates([room('1', 26)], [2], who, ''), [])

    def test_nonfinite_or_unknown_combat_power_is_not_eligible(self):
        for bonus in (float('nan'), float('inf'), None, True):
            who = player()
            who['bonus'] = bonus
            self.assertEqual(self.policy.candidates([room()], [1], who, ''), [])

    def test_new_mainline_does_not_require_any_energy_data(self):
        data = catalog()
        data['difficulties']['26']['action_point'] = 50
        who = player()
        for energy in (None, 0, -1, float('nan')):
            with self.subTest(energy=energy):
                who['normalActionPoint'] = energy
                self.assertEqual(len(RoomPolicy(data).candidates([room('1', 26)], [2], who, '')), 1)
        del who['normalActionPoint']
        self.assertEqual(len(RoomPolicy(data).candidates([room('1', 26)], [2], who, '')), 1)


class RoomSessionTests(unittest.TestCase):
    def setUp(self):
        self.session = RoomSession(RoomPolicy(catalog()))
        self.session.player = player()
        self.session.guild = ''
        self.session.rooms = {'1': room()}
        self.session.rooms_ready = True
        self.session.team_known = True
        self.session.start([1])

    def receive(self, name, *params):
        self.session.receive({'functionName': name, 'parameters': list(params)})

    def test_exhausted_stage_waits_until_account_refresh_restores_quota(self):
        session = RoomSession(RoomPolicy(load_catalog()))
        session.start([8], difficulty_ids=[1000816])
        session.rooms = {'1': dict(room(diff=1000813), multipleId=1)}
        session.rooms_ready, session.guild = True, ''
        account = dict(player(), challengeNumRecord={'100081600': 100})
        profile = {'rpgBean': account, 'rpgCompletedGameDifficultyIdArray': [1000813]}
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [profile]})
        self.assertIsNone(session.next_request(0))
        self.assertIsNone(session.pending)
        account['challengeNumRecord'] = {'100081600': 99}
        session.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [profile]})
        self.assertEqual(session.next_request(1), ('rpg', 'createRpgTeam', [1000813]))

    def test_malformed_push_is_dropped_without_touching_state(self):
        # 缺 parameters 的回包会让 arguments() 抛 ValueError；bridge 会把逃出去的
        # 异常记成插件失败并 stop()，所以接收端必须自己吞掉这一条。
        before = (self.session.phase, self.session.rooms_ready, dict(self.session.rooms))
        self.session.receive({'functionName': 'callbackGetRpgRoomList'})
        self.session.receive({'functionName': 'callbackAddRpgRoom', 'parameters': {'1': {}}})
        self.assertEqual((self.session.phase, self.session.rooms_ready, self.session.rooms), before)

    def test_null_leave_ack_confirms_departure_without_stopping_or_rejoining_early(self):
        self.session.clock = Mock(return_value=10)
        self.session.phase = 'leaving_team'
        self.assertEqual(self.session.next_request(0), ('rpg', 'leaveRpgTeam', []))
        self.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': None})
        self.assertTrue(self.session.running)
        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNone(self.session.pending)
        self.assertIsNone(self.session.player)
        self.assertIsNone(self.session.next_request(11))
        self.assertIsNone(self.session.next_request(12))
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertEqual(self.session.next_request(13)[1], 'createMultipleRpgTeam')

    def test_null_leave_ack_during_return_still_waits_for_battle_process_exit(self):
        self.session.phase = 'exiting'
        self.session.pending = ('return_to_lobby', 30)
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.receive({'functionName': 'callbackLeaveRpgTeam'})
        self.assertTrue(self.session.running)
        self.assertIsNone(self.session.team)
        self.assertEqual(self.session.phase, 'exiting')
        self.assertIsNone(self.session.next_request(1))
        self.session.confirm_exit_process()
        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNone(self.session.pending)

    def test_live_added_room_is_usable_without_initial_full_list(self):
        self.session.rooms.clear()
        self.session.rooms_ready = False
        self.receive('callbackAddRpgRoom', room())
        self.assertTrue(self.session.rooms_ready)
        self.assertEqual(self.session.next_request(0), ('rpg', 'createMultipleRpgTeam', [16, 2]))

    def test_live_room_removal_and_empty_update_prevent_join_without_full_list(self):
        self.session.rooms.clear()
        self.session.rooms_ready = False
        self.receive('callbackAddRpgRoom', room())
        changed = room()
        changed['currentUserCount'] = 0
        self.receive('callbackUpdateRpgRoom', changed)
        self.assertEqual(self.session.rooms['1']['currentUserCount'], 0)
        self.assertIsNone(self.session.next_request(0))
        self.receive('callbackDeleteRpgRoom', '1')
        self.assertEqual(self.session.rooms, {})

    def test_partial_updates_do_not_invent_unknown_room_eligibility(self):
        self.session.rooms.clear()
        self.session.rooms_ready = False
        self.receive('callbackUpdateRpgRoom', room())
        self.assertEqual(self.session.rooms, {})
        self.assertIsNone(self.session.next_request(0))

    def test_later_full_list_replaces_accumulated_live_rooms(self):
        self.session.rooms.clear()
        self.session.rooms_ready = False
        self.receive('callbackAddRpgRoom', room())
        self.receive('callbackGetRpgRoomList', [room('2')])
        self.assertEqual(set(self.session.rooms), {'2'})

    def test_waiting_status_identifies_only_missing_data(self):
        self.session.rooms.clear()
        self.session.rooms_ready = False
        self.session.next_request(0)
        self.assertIn('房间', self.session.status)
        self.assertNotIn('战力', self.session.status)
        self.receive('callbackAddRpgRoom', room())
        self.session.player = None
        self.session.next_request(1)
        self.assertIn('战力', self.session.status)
        self.assertNotIn('房间', self.session.status)

    def test_prepares_team_waits_for_confirmation_then_joins(self):
        self.assertEqual(self.session.next_request(0), ('rpg', 'createMultipleRpgTeam', [16, 2]))
        self.assertIsNone(self.session.next_request(1))
        self.receive('callbackCreateRpgTeam', 1, {'teamId': 10, 'rpgGameDifficultyId': 16, 'multipleId': 2})
        self.assertEqual(self.session.next_request(2), ('rpg', 'joinRpgRoom', ['1', '']))
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertIsNone(self.session.next_request(3))
        self.assertEqual(self.session.phase, 'occupied')

    def test_empty_room_does_not_trigger_team_preparation_or_join(self):
        self.session.rooms['1']['currentUserCount'] = 0
        self.assertIsNone(self.session.next_request(0))
        self.assertIsNone(self.session.pending)

    def test_room_becoming_empty_while_preparing_is_not_joined(self):
        self.session.next_request(0)
        changed = room()
        changed['currentUserCount'] = 0
        self.receive('callbackUpdateRpgRoom', changed)
        self.receive('callbackCreateRpgTeam', 1, {'rpgGameDifficultyId': 16, 'multipleId': 2})
        self.assertIsNone(self.session.next_request(1))

    def test_timeout_never_retries_unknown_join(self):
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertEqual(self.session.next_request(0)[1], 'joinRpgRoom')
        for now in (20, 25, 30):
            self.assertEqual(self.session.next_request(now), ('rpg', 'getRpgRoomList', []))
            self.assertTrue(self.session.running)
            self.assertIsNone(self.session.next_request(now + 1))
        self.assertIsNone(self.session.next_request(35))
        self.assertFalse(self.session.running)
        self.assertIn('结果', self.session.status)
        self.assertIsNone(self.session.next_request(40))

    def test_unacknowledged_battle_exit_resyncs_the_channel_before_another_join(self):
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertEqual(self.session.next_request(0)[1], 'joinRpgRoom')
        self.session.confirm_join_from_battle(self.session.pending, 5)
        self.session.confirm_battle_process_end()
        self.session.player = player()
        self.receive('callbackJoinRpgRoom', 1)
        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNone(self.session.next_request(6))
        self.receive('callbackGetRpgRoomList', [room()])
        self.assertEqual(self.session.next_request(7)[1], 'joinRpgRoom')

    def test_matching_server_battle_start_records_room_without_accepting_pending_join(self):
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertEqual(self.session.next_request(0)[1], 'joinRpgRoom')
        target, pending = self.session.target, self.session.pending
        self.receive('callBackStartRpgGame', 1.0, '', 1, '', '')
        self.assertIs(self.session.battle_start_target, target)
        self.assertIs(self.session.pending, pending)
        self.assertIsNone(self.session.joined_room)
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertIs(self.session.battle_start_target, self.session.joined_room)

    def test_matching_server_battle_start_also_records_process_only_join(self):
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertEqual(self.session.next_request(0)[1], 'joinRpgRoom')
        self.session.confirm_join_from_battle(self.session.pending, 5)
        self.receive('callBackStartRpgGame', '1', '', 1, '', '')
        self.assertIs(self.session.battle_start_target, self.session.target)
        self.assertTrue(self.session.join_ack_missing)

    def test_server_battle_start_cannot_bind_a_different_or_unselected_room(self):
        self.assertEqual(self.session.next_request(0)[1], 'createMultipleRpgTeam')
        self.receive('callBackStartRpgGame', '1', '', 1, '', '')
        self.assertIsNone(self.session.battle_start_target)

        self.session.phase = 'idle'
        self.receive('callbackCreateRpgTeam', 1, {'rpgGameDifficultyId': 16, 'multipleId': 2})
        self.assertEqual(self.session.next_request(1)[1], 'joinRpgRoom')
        for value in ('2', None, True, 'invalid'):
            with self.subTest(value=value):
                self.receive('callBackStartRpgGame', value, '', 1, '', '')
                self.assertIsNone(self.session.battle_start_target)

    def test_old_server_battle_start_does_not_bind_a_room_after_return(self):
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertEqual(self.session.next_request(0)[1], 'joinRpgRoom')
        self.receive('callbackJoinRpgRoom', 1, [])
        self.receive('callBackStartRpgGame', '1', '', 1, '', '')
        self.assertIs(self.session.battle_start_target, self.session.target)
        self.session.confirm_battle_process_end()
        self.assertIsNone(self.session.battle_start_target)

        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertEqual(self.session.next_request(1)[1], 'joinRpgRoom')
        self.receive('callBackStartRpgGame', '1', '', 1, '', '')
        self.assertIsNone(self.session.battle_start_target)
        self.assertEqual(self.session.phase, 'joining')

        self.receive('callbackJoinRpgRoom', 1, [])
        self.receive('callBackStartRpgGame', '1', '', 1, '', '')
        self.assertIs(self.session.battle_start_target, self.session.target)
        self.session.invalidate('频道断开')
        self.assertIsNone(self.session.battle_start_target)

    def test_stop_blocks_sends_and_late_callbacks_do_not_restart(self):
        self.session.next_request(0)
        self.session.stop()
        self.receive('callbackCreateRpgTeam', 1, {'rpgGameDifficultyId': 16, 'multipleId': 2})
        self.assertIsNone(self.session.next_request(1))

    def test_disconnect_invalidates_all_account_state(self):
        self.session.invalidate('连接断开')
        self.assertFalse(self.session.rooms_ready)
        self.assertIsNone(self.session.player)
        self.assertFalse(self.session.team_known)
        self.assertIsNone(self.session.next_request(1))

    def test_restriction_join_uses_separate_rpc(self):
        self.session.rooms['1']['bonus'] = 900
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertEqual(self.session.next_request(0)[1], 'joinRpgRestrictionRoom')

    def test_full_list_and_deltas_preserve_restriction_flags(self):
        locked = room()
        locked['bonus'] = 900
        self.receive('callbackGetRpgRoomList', [locked])
        changed = room()
        changed['currentUserCount'] = 4
        self.receive('callbackUpdateRpgRoom', changed)
        self.assertEqual(self.session.rooms['1']['bonus'], 900)
        self.assertEqual(self.session.rooms['1']['currentUserCount'], 4)
        self.receive('callbackDeleteRpgRoom', 1)
        self.assertEqual(self.session.rooms, {})

    def test_returns_only_after_battle_end_and_exit_then_requires_fresh_quota(self):
        self.session.clock = Mock(return_value=10)
        self.session.phase = 'occupied'
        self.receive('callBackStartRpgGame', '', '', 1, '', '')
        self.receive('callbackRpgTeamChangeStatus', 0)
        self.assertEqual(self.session.phase, 'occupied')
        self.receive('callBackBattleEnd', {})
        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNone(self.session.player)
        self.assertEqual(self.session.quota_wait_started, 10)
        self.assertIsNone(self.session.next_request(1000))
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertIsNone(self.session.quota_wait_started)

    def test_confirmed_team_leave_starts_quota_refresh_wait(self):
        self.session.clock = Mock(return_value=10)
        self.session.phase = 'leaving_team'
        self.assertEqual(self.session.next_request(9), ('rpg', 'leaveRpgTeam', []))
        self.receive('callbackLeaveRpgTeam')
        self.assertIsNone(self.session.player)
        self.assertEqual(self.session.quota_wait_started, 10)
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': {}})
        self.assertEqual(self.session.quota_wait_started, 10)
        self.assertIsNone(self.session.player)

    def test_late_leave_reply_does_not_interrupt_the_next_room(self):
        self.occupy()
        team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.team = team
        self.session.confirm_battle_process_end()
        self.receive('callbackLeaveRpgTeam')
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertIs(self.session.team, team)
        self.assertEqual(self.session.next_request(15)[1], 'joinRpgRoom')
        self.receive('callbackLeaveRpgTeam')
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertEqual(self.session.phase, 'occupied')
        self.receive('callbackLeaveRpgTeam')
        self.assertEqual(self.session.phase, 'occupied')
        self.assertIsNotNone(self.session.player)
        self.assertIsNone(self.session.quota_wait_started)

    def test_confirmed_timed_return_starts_quota_refresh_wait(self):
        self.session.clock = Mock(return_value=10)
        self.session.phase = 'exiting'
        self.session.returned = True
        self.session.confirm_exit_process()
        self.assertEqual(self.session.phase, 'idle')
        self.assertEqual(self.session.quota_wait_started, 10)

    def test_quota_refresh_wait_is_cleared_with_session_lifecycle(self):
        for method in (lambda: self.session.start([1]), self.session.stop,
                       lambda: self.session.invalidate('disconnected')):
            self.session.quota_wait_started = 10
            method()
            self.assertIsNone(self.session.quota_wait_started)

    def test_confirmed_early_process_end_stops_timer_and_only_requires_fresh_quota(self):
        self.occupy()
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.clock = Mock(return_value=12)
        self.session.confirm_battle_process_end()
        self.assertIsNone(self.session.snapshot()['remaining_seconds'])
        self.assertIsNone(self.session.next_request(12.1))
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertEqual(self.session.next_request(12.2), ('rpg', 'joinRpgRoom', ['1', '']))

    def test_late_report_for_returned_room_records_reward_without_interrupting_next_join(self):
        session = self.session
        session.target = room('1')
        session.identity = 7
        session.clock = Mock(return_value=12)
        session._accept_join(0)
        session.confirm_battle_process_end()
        session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.receive('callbackGetRpgRoomList', [room('2')])
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertEqual(session.next_request(13), ('rpg', 'joinRpgRoom', ['2', '']))
        pending = session.pending
        report = {'roomId': 1.0, 'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 25}},
        ]}
        session.notify = Mock()
        self.receive('callBackBattleEnd', report)
        self.receive('callBackBattleEnd', report)
        self.assertEqual(session.phase, 'joining')
        self.assertIs(session.pending, pending)
        self.assertFalse(session.ended)
        self.assertIn('银币 +25', session.settlement)
        session.notify.assert_called_once_with('late_settlement', {
            'room_id': '1', 'message': '工业区 · 工业区01 · 本局结算：银币 +25',
        })

    def test_previous_room_report_cannot_finish_new_occupied_battle(self):
        session = self.session
        session.target = room('2')
        session._accept_join(10)
        session.battle_started = True
        session.battle_loaded = True
        self.receive('callBackBattleEnd', {'roomId': 1.0})
        self.assertFalse(session.ended)
        self.assertIsNotNone(session.snapshot()['remaining_seconds'])
        self.receive('callBackBattleEnd', {'roomId': 2.0})
        self.assertTrue(session.ended)
        self.assertIsNone(session.snapshot()['remaining_seconds'])

    def test_returned_room_reward_is_logged_even_after_the_next_join_is_accepted(self):
        session = self.session
        session.identity = 7
        session.target = room('1')
        session._accept_join(0)
        session.confirm_battle_process_end()
        session.target = room('2', diff=26)
        session._accept_join(10)
        session.battle_started = True
        session.notify = Mock()
        self.receive('callBackBattleEnd', {'roomId': 1.0, 'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 25}},
        ]})
        session.notify.assert_called_once_with('late_settlement', {
            'room_id': '1', 'message': '工业区 · 工业区01 · 本局结算：银币 +25',
        })
        self.assertEqual(session.settlement, '')
        self.assertFalse(session.ended)

    def test_natural_return_can_still_receive_enriched_reward_before_process_exit(self):
        session = self.session
        session.target = room('1')
        session.identity = 7
        session._accept_join(0)
        session.battle_started = True
        self.receive('callbackRpgUserChangeInGameServer', False)
        self.receive('callBackBattleEnd', {'roomId': 1.0})
        self.assertTrue(session.battle_return_pending)
        self.receive('callBackBattleEnd', {'roomId': 1.0, 'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 25}},
        ]})
        self.assertIn('银币 +25', session.settlement)
        self.assertTrue(session.battle_return_pending)
        self.assertFalse(session.ended)
        session.confirm_battle_process_end()
        session._accept_join(300)
        session.battle_started = True
        self.receive('callBackBattleEnd', {'roomId': 1.0})
        self.assertFalse(session.ended)

    def test_replayed_report_does_not_end_new_battle_in_reused_room(self):
        session = self.session
        session.target = room('1')
        session._accept_join(0)
        session.battle_started = True
        report = {'roomId': 1.0, 'battleTime': 270}
        self.receive('callBackBattleEnd', report)
        session.confirm_battle_process_end()
        session._accept_join(300)
        session.battle_started = True
        self.receive('callBackBattleEnd', report)
        self.assertFalse(session.ended)
        self.receive('callBackBattleEnd', dict(report, battleTime=280))
        self.assertTrue(session.ended)

    def test_battle_end_callback_hides_countdown_while_waiting_for_return(self):
        self.occupy()
        self.session.battle_started = True
        self.receive('callBackBattleEnd', {})
        self.assertIsNone(self.session.snapshot()['remaining_seconds'])
        self.assertEqual(self.session.phase, 'occupied')
        self.assertIsNone(self.session.next_request(10))

    def test_natural_completed_return_can_select_as_soon_as_quota_is_current(self):
        self.occupy()
        self.session.clock = Mock(return_value=10)
        self.session.battle_started = True
        self.receive('callbackRpgUserChangeInGameServer', False)
        self.receive('callBackBattleEnd', {})
        self.assertIsNone(self.session.next_request(10.1))
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertIsNone(self.session.next_request(10.2))
        self.session.confirm_battle_process_end()
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertIsNotNone(self.session.next_request(10.3))

    def test_channel_reconnect_keeps_identity_until_account_connection_changes(self):
        self.receive('callBackLoginSuccess', {'characterId': 1})
        self.session.invalidate('冒险频道重连', preserve_account=True)
        self.assertEqual(self.session.identity, 1)
        self.session.invalidate('账号断开')
        self.assertIsNone(self.session.identity)

    def test_wire_talent_ids_match_client_constructing_its_own_node_beans(self):
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player(),
                    'rpgLevelTelnetNodeList': [7]})
        self.assertEqual(self.session.player['active_nodes'], [7])

    def test_new_mainline_can_prepare_without_login_or_energy_snapshot(self):
        data = catalog()
        data['difficulties']['26']['action_point'] = 50
        self.session.policy = RoomPolicy(data)
        self.session.start([2])
        self.session.rooms = {'1': room('1', 26)}
        who = player()
        del who['normalActionPoint']
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': who, 'rpgLevelTelnetNodeList': [7]})
        self.assertEqual(self.session.next_request(0), ('rpg', 'createMultipleRpgTeam', [26, 2]))

    def test_no_candidates_never_asks_for_energy_or_relogin(self):
        self.session.start([2])
        self.session.player['normalActionPoint'] = None
        self.assertIsNone(self.session.next_request(0))
        self.assertNotIn('体力', self.session.status)
        self.assertNotIn('登录', self.session.status)

    def test_unknown_team_can_prepare_but_cannot_join_before_server_confirmation(self):
        self.session.team_known = False
        self.assertEqual(self.session.next_request(0), ('rpg', 'createMultipleRpgTeam', [16, 2]))
        self.assertFalse(self.session.team_known)
        self.assertIsNone(self.session.next_request(1))
        self.receive('callbackCreateRpgTeam', 1, {'rpgGameDifficultyId': 16, 'multipleId': 2})
        self.assertTrue(self.session.team_known)
        self.assertEqual(self.session.next_request(2)[1], 'joinRpgRoom')

    def test_unknown_team_with_stale_cached_team_cannot_join_or_change_it(self):
        self.session.team_known = False
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertIsNone(self.session.next_request(0))

    def test_create_refusal_does_not_claim_team_is_known_or_send_join(self):
        self.session.team_known = False
        self.session.next_request(0)
        self.receive('callbackCreateRpgTeam', -3, None)
        self.assertFalse(self.session.team_known)
        self.assertFalse(self.session.running)
        self.assertIsNone(self.session.next_request(1))

    def test_existing_team_is_confirmed_by_change_before_join(self):
        self.session.next_request(0)
        self.receive('callbackCreateRpgTeam', -2, None)
        self.assertTrue(self.session.running)
        self.assertFalse(self.session.team_known)
        self.assertEqual(self.session.next_request(1), ('rpg', 'changeMultipleRpgTeam', [16, 2]))
        self.assertIsNone(self.session.next_request(2))
        self.receive('callbackChangeRpgTeam', 1, 16, 2)
        self.assertTrue(self.session.team_known)
        self.assertEqual(self.session.next_request(3), ('rpg', 'joinRpgRoom', ['1', '']))

    def test_recovery_rechecks_room_before_change_and_join(self):
        self.session.next_request(0)
        self.receive('callbackCreateRpgTeam', -2, None)
        self.session.rooms['1']['currentUserCount'] = 0
        self.assertIsNone(self.session.next_request(1))
        self.session.rooms['1']['currentUserCount'] = 1
        self.assertEqual(self.session.next_request(2)[1], 'changeMultipleRpgTeam')
        self.session.rooms.clear()
        self.receive('callbackChangeRpgTeam', 1, 16, 2)
        self.assertIsNone(self.session.next_request(3))

    def test_recovery_change_refusal_stops_without_retries(self):
        self.session.next_request(0)
        self.receive('callbackCreateRpgTeam', -2, None)
        self.session.next_request(1)
        self.receive('callbackChangeRpgTeam', -7, 16, 2)
        self.assertFalse(self.session.running)
        self.assertFalse(self.session.team_known)
        self.assertIn('-7', self.session.status)
        self.assertIsNone(self.session.next_request(2))

    def test_unrelated_create_refusal_does_not_begin_recovery(self):
        self.receive('callbackCreateRpgTeam', -2, None)
        self.assertEqual(self.session.phase, 'idle')

    def test_recovery_uses_regular_change_for_single_multiple(self):
        self.session.rooms['1']['multipleId'] = 1
        self.assertEqual(self.session.next_request(0), ('rpg', 'createRpgTeam', [16]))
        self.receive('callbackCreateRpgTeam', -2, None)
        self.assertEqual(self.session.next_request(1), ('rpg', 'changeRpgTeam', [16]))
        self.receive('callbackChangeRpgTeam', 1, 16, 1)
        self.assertEqual(self.session.next_request(2), ('rpg', 'joinRpgRoom', ['1', '']))

    def test_recovery_timeout_never_retries_or_joins(self):
        self.session.next_request(0)
        self.receive('callbackCreateRpgTeam', -2, None)
        self.session.next_request(1)
        self.receive('callbackCreateRpgTeam', -2, None)
        self.assertEqual(self.session.pending[0], 'changeMultipleRpgTeam')
        self.assertIsNone(self.session.next_request(32))
        self.assertFalse(self.session.running)
        self.assertEqual(self.session.phase, 'uncertain')
        self.assertIsNone(self.session.next_request(40))

    def test_stop_during_recovery_does_not_resume_on_change_ack(self):
        self.session.next_request(0)
        self.receive('callbackCreateRpgTeam', -2, None)
        self.session.next_request(1)
        self.session.stop()
        self.receive('callbackChangeRpgTeam', 1, 16, 2)
        self.assertFalse(self.session.running)
        self.assertIsNone(self.session.next_request(2))

    def test_join_callback_restores_team_information(self):
        self.session.team_known = False
        self.receive('callbackJoinRpgTeam', 1, {'teamId': 10, 'rpgGameDifficultyId': 16, 'multipleId': 2})
        self.assertEqual(self.session.next_request(1)[1], 'joinRpgRoom')

    def test_master_disconnect_with_inflight_join_preserves_uncertain_outcome(self):
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.next_request(0)
        self.session.invalidate('大厅连接断开')
        self.assertEqual(self.session.phase, 'uncertain')
        self.assertFalse(self.session.running)
        with self.assertRaises(RuntimeError):
            self.session.start([1])
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertEqual(self.session.phase, 'occupied')
        self.assertFalse(self.session.running)

    def test_new_confirmed_rpg_session_resolves_uncertainty_but_does_not_autostart(self):
        self.session.next_request(0)
        self.session.invalidate('解析失败')
        self.receive('callbackEnterRpgServerSuccess', False)
        self.assertIsNone(self.session.pending)
        self.assertEqual(self.session.phase, 'idle')
        self.assertFalse(self.session.running)

    def test_game_initiated_team_change_updates_cache_while_plugin_is_stopped(self):
        self.session.team = {'teamId': 10, 'rpgGameDifficultyId': 19, 'multipleId': 2}
        self.session.stop()
        self.receive('callbackChangeRpgTeam', 1, 16, 2)
        self.assertEqual(self.session.team['rpgGameDifficultyId'], 16)
        self.session.start([1])
        self.assertEqual(self.session.next_request(1)[1], 'joinRpgRoom')

    def test_login_confirms_no_guild_without_waiting_for_a_team_callback(self):
        self.session.guild = None
        self.receive('callBackGetUserDataByLogin', {'characterId': 1, 'teamId': 0})
        self.assertEqual(self.session.guild, '')

    def test_seven_minute_timer_starts_on_join_success_and_exits_only_once(self):
        self.session.clock = Mock(return_value=100)
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.next_request(99)
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertIsNone(self.session.next_request(519.9))
        self.assertEqual(self.session.next_request(520), ('battle', 'return_to_lobby', []))
        self.assertIsNone(self.session.next_request(521))

    def test_join_ack_does_not_claim_a_loaded_unity_battle_or_show_countdown(self):
        self.session.clock = Mock(return_value=100)
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.next_request(99)
        self.assertIn('工业区 · 工业区01 · 专家1', self.session.status)
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertIn('等待 Unity', self.session.status)
        self.assertIn('工业区 · 工业区01 · 专家1', self.session.status)
        self.assertNotIn('已加入', self.session.status)
        self.assertIsNone(self.session.snapshot()['remaining_seconds'])
        self.session.update_peer_levels([60], 105)
        self.assertTrue(self.session.snapshot()['battle_loaded'])
        self.assertIn('Unity 战斗已就绪', self.session.status)
        self.assertIn('工业区 · 工业区01 · 专家1', self.session.status)
        self.assertIsNotNone(self.session.snapshot()['remaining_seconds'])

    def test_attaching_to_a_running_game_resumes_the_stay_timer_from_now(self):
        self.session.clock = Mock(return_value=100)
        self.session.phase = 'idle'
        self.receive('callbackEnterRpgServerSuccess', True)
        self.assertEqual(self.session.phase, 'occupied')
        self.assertEqual(self.session.entered_at, 100)
        self.assertTrue(self.session.battle_started)
        self.assertIn('当前进度', self.session.status)
        self.assertIsNone(self.session.next_request(519))
        self.assertIn('自然结算', self.session.status)
        self.receive('callBackBattleEnd', {})
        self.receive('callbackRpgUserChangeInGameServer', False)
        self.assertEqual(self.session.phase, 'idle')
        self.assertIn('已结束战斗', self.session.status)

    def test_expired_stay_returns_to_the_lobby_even_mid_battle(self):
        self.occupy()
        self.session.battle_started = True
        self.assertEqual(self.session.next_request(420), ('battle', 'return_to_lobby', []))
        self.assertEqual(self.session.phase, 'exiting')
        self.assertIn('已达到停留时限', self.session.status)
        self.assertIn('不会结算本局奖励', self.session.status)

    def test_battle_end_summary_reports_player_eligibility_from_the_server_report(self):
        self.occupy()
        self.session.battle_started = True
        self.session.identity = 7
        reports = [{'characterId': 7, 'canGetAward': False},
                   {'characterId': 8, 'canGetAward': True, 'rpgUserReport': {'exp': 120}}]
        self.receive('callBackBattleEnd', {'userReportList': reports})
        self.assertIn('未获得奖励', self.session.settlement)
        self.assertIn('未获得奖励', self.session.status)

    def test_battle_end_summary_shows_grants_for_this_account(self):
        self.occupy()
        self.session._accept_join(0)
        self.session.battle_started = True
        self.session.identity = '7'
        self.receive('callBackBattleEnd', {'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'exp': 120, 'silver': 300,
                                                                    'multipleRwd': 3}}]})
        self.assertIn('经验 +120', self.session.settlement)
        self.assertIn('工业区 · 工业区01 · 本局结算', self.session.status)
        self.assertIn('银币 +300', self.session.settlement)
        self.assertIn('奖励 ×3', self.session.settlement)
        self.assertIn('settlement', self.session.snapshot())

    def test_battle_report_with_pack_only_records_the_reward_payload(self):
        self.session.identity = 7
        summary = self.session._settlement_text({'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'packId': 510002}}]})
        self.assertIn('礼包', summary)
        self.assertNotIn('未确认', summary)

    def test_battle_report_counts_only_valid_own_drop_rows_as_report_evidence(self):
        self.session.identity = 7
        summary = self.session._settlement_text({'userReportList': [
            {'characterId': 8, 'canGetAward': True,
             'rpgUserReport': {'dropItemList': [{'type': 3, 'tid': 99, 'num': 4}]}},
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {
                'exp': 120, 'silver': 300, 'packId': 510002,
                'dropItemList': [{'type': 3, 'tid': 11, 'num': 8}, {'tid': 12, 'num': 0}, 'invalid'],
                'dropItemBeanList': {'0': {'type': 4, 'tid': 13, 'num': 1}, '1': {'tid': True, 'num': 1}},
            }},
        ]})
        self.assertEqual(summary, '本局结算：经验 +120、银币 +300、礼包 #510002、掉落战报 2 条')

    def test_battle_report_distinguishes_explicit_zero_rewards_from_missing_amounts(self):
        self.session.identity = 7
        own = {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {
            'exp': 0, 'silver': 0, 'packId': 0, 'dropItemList': [],
        }}
        data = {'userReportList': [own]}
        self.assertEqual(self.session._settlement_text(data), '本局结算：战报显示银币和经验均为 0，未列出礼包或掉落')
        del own['rpgUserReport']['silver']
        self.assertIn('战报未提供奖励数量', self.session._settlement_text(data))

    def test_reward_report_matches_current_login_shard_and_role(self):
        self.receive('callBackGetUserDataByLogin', {
            'characterId': 7, 'userId': 55, 'loginId': 12, 'pluginReporter': {'operatorId': 3},
        })
        summary = self.session._settlement_text({'userReportList': [
            {'characterId': 7, 'dId': 12, 'operatorId': 3, 'canGetAward': True,
             'rpgUserReport': {'silver': 50}},
            {'characterId': 7, 'dId': 24, 'operatorId': 3, 'canGetAward': False},
            {'characterId': 55, 'canGetAward': True, 'rpgUserReport': {'silver': 1000}},
        ]})
        self.assertIn('银币 +50', summary)

    def test_late_attach_uses_only_uid_matched_profile_character_for_local_report(self):
        self.receive('callbackGetClientRpgUserInfo', {
            'rpgBean': dict(player(), uid=55), 'kingScuffleBean': {'uid': 55, 'charId': 7},
        })
        summary = self.session._settlement_text({'userReportList': [
            {'characterId': 7, 'canGetAward': True, 'rpgUserReport': {'silver': 50}},
            {'characterId': 7, 'dId': 24, 'operatorId': 3, 'canGetAward': False},
        ]})
        self.assertIn('银币 +50', summary)

    def test_reward_amount_is_unconfirmed_without_explicit_eligibility(self):
        self.session.identity = 7
        summary = self.session._settlement_text({'userReportList': [
            {'characterId': 7, 'rpgUserReport': {'silver': 25, 'packId': 510002}},
        ]})

        self.assertIn('奖励未确认', summary)
        self.assertNotIn('银币 +25', summary)
        self.assertNotIn('礼包 #510002', summary)

    def test_own_team_creation_recovers_late_attach_character_and_shard_from_wire(self):
        import pyamf
        from macroflow.execution.adventure_protocol import FrameStream

        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': dict(player(), uid=55)})
        self.session.pending = ('createMultipleRpgTeam', 20)
        owner = pyamf.TypedObject('lobby.model.rpg.remote.RpgUserInfo')
        owner.update(uid=55, gCid=3001200000007.0)
        team = pyamf.TypedObject('lobby.model.rpg.remote.RpgTeamInfo')
        team.update(owner=owner, teamId='10', rpgGameDifficultyId=16, multipleId=2)
        message = pyamf.TypedObject('common.net.APC')
        message.update(functionName='callbackCreateRpgTeam', parameters=[1, team])
        body = pyamf.encode(message, encoding=pyamf.AMF3).getvalue()
        [receipt] = FrameStream().feed((len(body) + 1).to_bytes(4, 'big') + b'\0' + body)
        self.session.receive(receipt)

        summary = self.session._settlement_text({'userReportList': [
            {'characterId': 7, 'dId': 12, 'operatorId': 3, 'canGetAward': True,
             'rpgUserReport': {'silver': 50}},
            {'characterId': 7, 'dId': 24, 'operatorId': 3, 'canGetAward': False},
        ]})
        self.assertIn('银币 +50', summary)

    def test_confirmed_joined_team_recovers_only_the_current_accounts_identity(self):
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': dict(player(), uid=55)})
        for code, uid in ((-1, 55), (0, 55), (1, 54)):
            with self.subTest(code=code, uid=uid):
                self.receive('callbackJoinRpgTeam', code, {'owner': {'uid': uid, 'gCid': 3001200000007}})
                self.assertIsNone(self.session.identity)

        self.receive('callbackJoinRpgTeam', 1, {'owner': {'uid': 55, 'gCid': 3001200000007}})
        self.assertEqual((self.session.identity, self.session.report_shard), (7, (12, 3)))
        summary = self.session._settlement_text({'userReportList': [
            {'characterId': 7, 'dId': 12, 'operatorId': 3, 'canGetAward': True,
             'rpgUserReport': {'silver': 50}},
        ]})
        self.assertIn('银币 +50', summary)

    def test_team_owner_cannot_replace_login_or_fill_identity_without_matching_own_create(self):
        for pending, uid, g_cid in ((None, 55, 3001200000007),
                                    (('createRpgTeam', 20), 54, 3001200000007),
                                    (('createRpgTeam', 20), 55, '3001200000007')):
            with self.subTest(pending=pending, uid=uid, g_cid=g_cid):
                session = RoomSession(self.session.policy)
                session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                 'parameters': [{'rpgBean': dict(player(), uid=55)}]})
                session.pending = pending
                session.receive({'functionName': 'callbackCreateRpgTeam',
                                 'parameters': [1, {'owner': {'uid': uid, 'gCid': g_cid}}]})
                self.assertIsNone(session.identity)
                self.assertIsNone(session.report_shard)

        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': dict(player(), uid=55)})
        self.receive('callBackGetUserDataByLogin', {'characterId': 7, 'loginId': 12, 'operatorId': 3})
        self.session.pending = ('createRpgTeam', 20)
        self.receive('callbackCreateRpgTeam', 1, {'owner': {'uid': 55, 'gCid': 3002400000007}})
        self.assertEqual((self.session.identity, self.session.report_shard), (7, (12, 3)))

    def test_battle_report_without_my_award_does_not_claim_rewards_received(self):
        for reports in (
                [{'characterId': 8, 'rpgUserReport': {'exp': 120}}],
                [{'characterId': 7}],
                [{'characterId': 7, 'rpgUserReport': {}}],
                [{'characterId': 7, 'canGetAward': True, 'rpgUserReport': {}}]):
            with self.subTest(reports=reports):
                self.session.identity = 7
                summary = self.session._settlement_text({'userReportList': reports})
                self.assertNotIn('已发放', summary)
                self.assertNotIn('已下发', summary)
                self.assertIn('未确认', summary)

    def occupy(self, threshold=60):
        self.session.start([1], min_peer_level=threshold)
        self.session.phase = 'occupied'
        self.session.entered_at = 0
        self.session.target = room()

    def test_all_other_players_below_threshold_exit_without_waiting_for_timeout(self):
        self.occupy()
        self.session.update_peer_levels([59, 40], 10)
        self.assertEqual(self.session.next_request(10), ('battle', 'return_to_lobby', []))
        self.assertIn('60', self.session.status)
        self.assertIn(self.session.room_key(room()), self.session.skipped_rooms)
        self.assertIsNone(self.session.next_request(11))

    def test_equal_or_higher_peer_stays_and_custom_threshold_applies(self):
        for levels in ([59, 60], [80, 40]):
            with self.subTest(levels=levels):
                self.occupy()
                self.session.update_peer_levels(levels, 10)
                self.assertIsNone(self.session.next_request(10))
        self.occupy(90)
        self.session.update_peer_levels([80, 40], 10)
        self.assertEqual(self.session.next_request(10)[0], 'battle')

    def test_low_vip_roster_does_not_exit_the_next_room_before_sampling_its_players(self):
        session = self.session
        session.clock = Mock(return_value=1)
        session.rooms['2'] = room('2')
        session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.assertEqual(session.next_request(0), ('rpg', 'joinRpgRoom', ['1', '']))
        self.receive('callbackJoinRpgRoom', 1, [])
        session.update_peer_levels([80], 10, vips=[6])
        self.assertEqual(session.next_request(10), ('battle', 'return_to_lobby', []))

        session.clock.return_value = 12
        session.confirm_exit_process()
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertEqual(session.next_request(13), ('rpg', 'joinRpgRoom', ['2', '']))
        session.clock.return_value = 14
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertIsNone(session.next_request(14))
        session.update_peer_levels([80], 15, vips=[7])
        self.assertIsNone(session.next_request(15))

    def test_unknown_or_stale_peer_data_never_exits_for_levels(self):
        for levels in (None, [None], [40, None], [False], [0]):
            with self.subTest(levels=levels):
                self.occupy()
                self.session.update_peer_levels(levels, 10)
                self.assertIsNone(self.session.next_request(10))
        self.occupy()
        self.session.update_peer_levels([40], 10)
        self.assertIsNone(self.session.next_request(14))

    def test_solo_requires_more_than_ten_seconds_of_continuously_confirmed_roster(self):
        self.occupy()
        for now in (10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20):
            self.session.update_peer_levels([], now)
            self.assertIsNone(self.session.next_request(now))
        self.session.update_peer_levels([], 20.01)
        self.assertEqual(self.session.next_request(20.01), ('battle', 'return_to_lobby', []))
        self.assertIn('10', self.session.status)
        self.assertIn(self.session.room_key(room()), self.session.skipped_rooms)
        self.assertIsNone(self.session.next_request(21))

    def test_any_joiner_or_unknown_snapshot_cancels_solo_countdown(self):
        for arrival in ([80], [None], None):
            with self.subTest(arrival=arrival):
                self.occupy()
                self.session.update_peer_levels([], 10)
                self.session.update_peer_levels(arrival, 13)
                self.session.update_peer_levels([], 14)
                self.session.update_peer_levels([], 16)
                self.assertIsNone(self.session.next_request(16))

    def test_stale_solo_snapshot_does_not_count_as_waiting_ten_seconds(self):
        self.occupy()
        self.session.update_peer_levels([], 10)
        self.session.update_peer_levels([], 16)
        self.assertIsNone(self.session.next_request(16))

    def test_brief_join_between_polls_resets_solo_countdown(self):
        self.occupy()
        for now in (10, 11, 12, 13, 14):
            self.session.update_peer_levels([], now, activity=0)
        # Another player joined and left between observations, as recorded by the native handler.
        self.session.update_peer_levels([], 14.5, activity=1)
        self.session.update_peer_levels([], 15, activity=1)
        self.assertIsNone(self.session.next_request(15))
        for now in (16, 17, 18, 19, 20, 21, 22, 23, 24, 24.5):
            self.session.update_peer_levels([], now, activity=1)
            self.assertIsNone(self.session.next_request(now))
        self.session.update_peer_levels([], 24.51, activity=1)
        self.assertEqual(self.session.next_request(24.51)[0], 'battle')

    def test_roster_does_not_exit_unowned_battle_or_when_stopped(self):
        self.session.phase = 'occupied'
        self.session.update_peer_levels([1], 10)
        self.assertIsNone(self.session.next_request(10))
        self.occupy()
        self.session.update_peer_levels([1], 10)
        self.session.stop()
        self.assertIsNone(self.session.next_request(10))

    def test_skipped_low_level_room_is_not_rejoined_after_refresh(self):
        self.session.skipped_rooms.add(self.session.room_key(room()))
        self.session.player = player()
        self.assertIsNone(self.session.next_request(10))
        self.session.start([1])
        self.assertEqual(self.session.next_request(11)[1], 'createMultipleRpgTeam')

    def test_custom_timeout_waits_for_battle_exit_then_reuses_team(self):
        self.session.clock = Mock(return_value=100)
        self.session.start([1], stay_minutes=2)
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.next_request(99)
        self.receive('callbackJoinRpgRoom', 1, [])
        self.assertEqual(self.session.next_request(220)[0], 'battle')
        self.receive('callbackRpgUserChangeInGameServer', False)
        self.assertIsNone(self.session.next_request(221))
        self.session.confirm_exit_process()
        self.assertEqual(self.session.phase, 'idle')
        self.assertIsNone(self.session.player)
        self.assertIsNone(self.session.next_request(222))
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': player()})
        self.assertEqual(self.session.next_request(223), ('rpg', 'joinRpgRoom', ['1', '']))

    def test_early_team_callback_does_not_allow_rejoin_before_battle_process_exits(self):
        self.session.clock = Mock(return_value=0)
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.next_request(0)
        self.receive('callbackJoinRpgRoom', 1, [])
        self.session.next_request(420)
        self.receive('callbackLeaveRpgTeam')
        self.assertIsNone(self.session.next_request(421))
        self.session.confirm_exit_process()
        self.assertEqual(self.session.phase, 'idle')

    def test_stop_prevents_timeout_exit(self):
        self.session.clock = Mock(return_value=0)
        self.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        self.session.next_request(0)
        self.receive('callbackJoinRpgRoom', 1, [])
        self.session.stop()
        self.assertIsNone(self.session.next_request(1000))

    def test_exit_confirmation_timeout_stops_without_repeating_the_native_call(self):
        self.session.entered_at = 0
        self.session.phase = 'occupied'
        self.assertEqual(self.session.next_request(420)[0], 'battle')
        self.assertIsNone(self.session.next_request(451))
        self.assertEqual(self.session.phase, 'uncertain')
        self.assertFalse(self.session.running)


if __name__ == '__main__':
    unittest.main()
