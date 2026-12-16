import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.ssjj_rift_catalog import CHAPTER_ID
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute, OffMeshStart, RiftDepartureProof
from macroflow.execution.ssjj_rift_plugin import RiftRoomPlugin, RiftRoomPolicy


def room(difficulty_id, *, multiple=1, password=False):
    return dict(roomId=str(difficulty_id), rpgGameDifficultyId=difficulty_id,
                multipleId=multiple, capacity=6, currentUserCount=1, roomStatus=0,
                isPswRoom=password, isTeamMember=False, isFriend=False,
                isBlackList=False, bonus=0, rpgLevel=0)


class RiftRoomPolicyTests(unittest.TestCase):
    def test_dragon_uses_game_stage_order_and_its_own_five_attempt_quota(self):
        candidates = [room(1211061), room(1211071), room(1211031), room(1211041)]
        player = dict(bonus=100, lv=1, challengeNumRecord={'121104': 5},
                      completed=[1211016, 1211046, 1211051])
        self.assertEqual([entry['rpgGameDifficultyId'] for entry in RiftRoomPolicy().candidates(
            candidates, [12110], player, '')], [1211061, 1211071, 1211031])

    def test_latest_power_snapshot_can_make_a_previously_valid_room_ineligible(self):
        plugin = RiftRoomPlugin(SimpleNamespace())
        self.addCleanup(plugin.close)
        session = plugin.session
        target = dict(room(1260011), bonus=150)
        player = dict(bonus=200, lv=1, challengeNumRecord={}, normalActionPoint=300)
        session.raw_player = player
        session._refresh_player()
        self.assertTrue(session.policy.candidates([target], [CHAPTER_ID], session.player, ''))

        session.raw_player = dict(player, bonus=100)
        session._refresh_player()
        self.assertFalse(session.policy.candidates([target], [CHAPTER_ID], session.player, ''))

    def test_game_stage_order_with_exact_base_rooms_and_live_eligibility(self):
        policy = RiftRoomPolicy()
        player = dict(bonus=1, lv=1, challengeNumRecord={'126005': 10},
                      completed=[1260011, 1260041])
        rooms = [room(1260021), room(1260011), room(1260031), room(1260051),
                 room(1260061, multiple=0), room(1260061, multiple=10002),
                 room(1260061, password=True), room(1260061), room(1300061)]
        result = policy.candidates(rooms, [CHAPTER_ID], player, '')
        self.assertEqual([row['rpgGameDifficultyId'] for row in result],
                         [1260011, 1260021, 1260061])
        self.assertEqual(policy.candidates(rooms, [CHAPTER_ID],
                                          dict(player, normalActionPoint=0), ''), result)

    def test_each_map_prefers_highest_eligible_tier_then_falls_back_to_ordinary(self):
        policy = RiftRoomPolicy()
        player = dict(bonus=1, lv=1, completed=[1260011, 1260041],
                      challengeNumRecord={'126006': 5},
                      rpgExtBean={'durabilityNumRecord': {
                          '1260961': 1, '1260461': 1, '1260361': 1, '1260261': 1, '1260521': 1,
                      }})
        rooms = [room(1260021), room(1260521, multiple=10006), room(1260061),
                 room(1260961, multiple=10010), room(1260861, multiple=10009),
                 room(1260461, multiple=10005), room(1260361, multiple=10004),
                 room(1260261, multiple=10004)]
        result = policy.candidates(rooms, [CHAPTER_ID], player, '')
        self.assertEqual([row['rpgGameDifficultyId'] for row in result],
                         [1260521, 1260021, 1260461, 1260361, 1260061])

    def test_unproven_durability_or_invalid_quota_does_not_authorize_a_tier(self):
        policy = RiftRoomPolicy()
        high, ordinary = room(1260161, multiple=10002), room(1260061)
        player = dict(bonus=1, lv=1, completed=[1260041], challengeNumRecord={})
        for invalid in (None, 0, -1, True, 0.5, float('nan'), '1'):
            with self.subTest(durability=invalid):
                account = dict(player, rpgExtBean={'durabilityNumRecord': {'1260161': invalid}})
                self.assertEqual(policy.candidates([high, ordinary], [CHAPTER_ID], account, ''),
                                 [ordinary])
        for invalid in (-1, 0.5, True, float('nan'), '0'):
            with self.subTest(used=invalid):
                account = dict(player, challengeNumRecord={'126006': invalid})
                self.assertEqual(policy.candidates([ordinary], [CHAPTER_ID], account, ''), [])

    def test_unknown_room_status_and_invalid_occupancy_are_ineligible(self):
        policy = RiftRoomPolicy()
        player = dict(bonus=1, lv=1, challengeNumRecord={})
        for fields in (dict(roomStatus=3), dict(roomStatus=False), dict(currentUserCount=0.5),
                       dict(capacity=float('inf')), dict(currentUserCount=6)):
            with self.subTest(fields=fields):
                candidate = dict(room(1260011), **fields)
                self.assertEqual(policy.candidates([candidate], [CHAPTER_ID], player, ''), [])


class RiftRoomPluginTests(unittest.TestCase):
    def test_only_workflow_rift_replays_after_a_stalled_client_or_channel(self):
        for waiting_for in ('client', 'channel'):
            for workflow_owned in (False, True):
                with self.subTest(waiting_for=waiting_for, workflow_owned=workflow_owned):
                    plugin = RiftRoomPlugin(SimpleNamespace(), **({'workflow_owned': True} if workflow_owned else {}))
                    self.addCleanup(plugin.close)
                    plugin.stall_seconds = 30
                    self.assertFalse(plugin.room_only)
                    if waiting_for == 'client':
                        plugin.recovery.record_page('client_loading', 100)
                        recover = plugin._recover_stalled_workflow_client
                    else:
                        recover = plugin._recover_missing_adventure_channel
                    self.assertIs(recover(100), workflow_owned)
                    self.assertIsNone(plugin.workflow_restart_reason)
                    self.assertIs(recover(130), workflow_owned)
                    if workflow_owned:
                        self.assertIn('持续停在加载' if waiting_for == 'client' else '30 秒未连接',
                                      plugin.workflow_restart_reason)
                    else:
                        self.assertIsNone(plugin.workflow_restart_reason)

    def test_remaining_by_map_shows_unknown_until_current_profile_then_both_quotas(self):
        plugin = self.make_plugin()
        self.assertEqual(plugin.snapshot()['remaining_by_map'], {})
        plugin.session.player = {'challengeNumRecord': {'126006': 2, '121103': 5, '121104': 'invalid'}}
        counts = plugin.snapshot()['remaining_by_map']
        self.assertEqual((counts[126006], counts[121103], counts[121106]), (8, 0, 5))
        self.assertNotIn(121104, counts)

    def test_running_log_retains_navigation_and_room_state_with_stable_order(self):
        plugin = self.make_plugin()
        messages = []
        plugin.on_message = messages.append
        plugin._cleanup_message('战斗状态暂时不可读，正在重新读取本局状态')
        plugin._cleanup_message('服务器已确认本局胜利')
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin.tick',
                   side_effect=lambda _now: setattr(plugin.session, 'status', '已停止')):
            plugin.tick(1)
            plugin.tick(2)
        entries = plugin.log_entries()
        self.assertEqual([entry[0] for entry in entries], [1, 2, 3])
        self.assertTrue(all(len(entry[1]) == 8 for entry in entries))
        self.assertEqual([entry[2] for entry in entries], ['重试', '成功', '停止'])
        self.assertEqual([entry[3] for entry in entries], messages + ['已停止'])

    def make_plugin(self):
        plugin = RiftRoomPlugin(SimpleNamespace())
        plugin._initialized_process = Mock(side_effect=lambda pid, _: SimpleNamespace(pid=pid, is_running=lambda: True))
        self.addCleanup(plugin.close)
        return plugin

    def occupy(self, plugin, difficulty_id=1260021, *, multiple=1):
        session = plugin.session
        if not session.running:
            session.start([CHAPTER_ID], stay_minutes=30)
        session.target = room(difficulty_id, multiple=multiple)
        session._accept_join(1)
        return session

    def test_current_account_durability_selects_high_team_without_a_card_request(self):
        plugin = self.make_plugin()
        session = plugin.session
        session.start([CHAPTER_ID], stay_minutes=30, difficulty_ids=[1260021])
        high, ordinary = room(1260321, multiple=10004), room(1260021)
        session.rooms = {r['roomId']: r for r in (high, ordinary, room(1260061))}
        session.rooms_ready = True
        session.guild = ''
        profile = dict(rpgBean=dict(bonus=1, lv=1, challengeNumRecord={}),
                       rpgCompletedGameDifficultyIdArray=[1260011, 1260041])
        profile_response = dict(functionName='callbackGetClientRpgUserInfo', parameters=[
            dict(profile, rpgExtBean={'durabilityNumRecord': {'1260321': 1}})])
        session.receive(profile_response)
        self.assertEqual(session.next_request(1), ('rpg', 'createMultipleRpgTeam', [1260321, 10004]))
        self.assertEqual(session.target, high)

        session.receive(dict(profile_response, parameters=[profile]))
        self.assertEqual(session.policy.candidates([high, ordinary], [CHAPTER_ID], session.player, ''),
                         [ordinary])

    def test_high_tier_navigates_using_the_selected_stage_map(self):
        plugin = self.make_plugin()
        self.occupy(plugin, 1260321, multiple=10004)
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', return_value={'won': True}) as run:
            plugin._advance_battle_navigation(1, 17)
            self.assertIsNotNone(plugin._navigation)
            plugin._navigation.thread.join(1)
        self.assertEqual(run.call_args.kwargs['expected_map_id'], 126002)

    def test_start_preflights_only_selected_maps_and_disables_unrelated_automation(self):
        plugin = self.make_plugin()
        with patch.object(plugin, '_check_navigation_assets') as check, \
                patch('macroflow.execution.ssjj_rift_plugin.AdventureRoomPlugin.start') as start:
            plugin.start_rift([1260031, 1260011])
            check.assert_called_once_with((126001, 126003))
            self.assertEqual(start.call_args.args, ([CHAPTER_ID],))
            self.assertEqual(start.call_args.kwargs['difficulty_ids'], [1260011, 1260031])
            for option in ('auto_restart', 'peer_level_enabled', 'peer_vip_enabled'):
                self.assertIs(start.call_args.kwargs[option], False)
            self.assertTrue(plugin.current_lobby_only)

    def test_each_joined_chapter_uses_its_wait_for_loading_navigation_and_expiry(self):
        plugin = self.make_plugin()
        previous_session = plugin.session
        minutes = {12600: 2, 12110: 9}
        with patch.object(plugin, '_check_navigation_assets'), \
                patch('macroflow.execution.adventure_plugin.threading.Thread'):
            plugin.start_rift([1260011, 1211061], chapter_minutes=minutes)
        session = plugin.restart_requested
        plugin._activate(session, fresh=False)
        plugin.restart_requested = None
        minutes[12600] = 60
        self.assertEqual(previous_session.stay_seconds, 7 * 60)
        session.clock = lambda: 31

        for difficulty_id, seconds in ((1260011, 120), (1211061, 540)):
            with self.subTest(difficulty_id=difficulty_id), \
                    patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation',
                          return_value={'won': True}) as run:
                self.occupy(plugin, difficulty_id)
                self.assertFalse(session.loading_expired(seconds, timeout=600))
                self.assertTrue(session.loading_expired(seconds + 1, timeout=600))
                plugin._advance_battle_navigation(2, 17)
                plugin._navigation.thread.join(1)
                self.assertEqual(run.call_args.kwargs['timeout_seconds'], seconds)
                self.assertFalse(run.call_args.kwargs.get('prefer_open_circle', False))
                session.battle_loaded = True
                self.assertEqual(session.snapshot()['remaining_seconds'], seconds - 30)
                self.assertIsNone(session.next_request(seconds))
                self.assertEqual(session.next_request(seconds + 1)[1], 'return_to_lobby')

    def test_waits_for_join_ack_and_starts_one_bound_worker_through_pause_and_stop(self):
        plugin = self.make_plugin()
        session = self.occupy(plugin)
        started = threading.Event()

        def navigate(player, **options):
            options['on_ready']()
            started.set()
            player.stop_event.wait(2)
            return {'won': True}

        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=navigate) as run:
            session.join_ack_missing = True
            plugin._advance_battle_navigation(1, 17)
            run.assert_not_called()
            session.join_ack_missing = False
            plugin._advance_battle_navigation(2, 17)
            self.assertTrue(started.wait(1))
            self.assertFalse(session.battle_loaded)
            plugin._advance_battle_navigation(3, 17)
            self.assertTrue(session.battle_loaded)
            self.assertTrue(plugin.owns_game_resources)
            player = run.call_args.args[0]
            self.assertEqual(run.call_args.kwargs['expected_pid'], 17)
            self.assertEqual(run.call_args.kwargs['expected_map_id'], 126002)
            plugin.set_paused(True)
            self.assertTrue(player.paused)
            plugin.set_paused(False)
            self.assertFalse(player.paused)
            plugin.stop()
            self.assertTrue(player.stop_event.is_set())
            run.assert_called_once()

    def test_stale_worker_is_cancelled_before_next_round_can_start(self):
        plugin = self.make_plugin()
        session = self.occupy(plugin)
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def navigate(player, **_options):
            started.set()
            release.wait(2)
            return {'won': True}

        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=navigate) as run:
            plugin._advance_battle_navigation(1, 17)
            self.assertTrue(started.wait(1))
            old_job = plugin._navigation
            session.phase = 'idle'
            session.joined_room = None

            def base_tick(_now):
                self.assertTrue(old_job.player.stop_event.is_set())
                self.assertFalse(plugin._can_select_room())

            with patch('macroflow.execution.ssjj_rift_plugin.AdventureRoomPlugin.tick', side_effect=base_tick):
                plugin.tick(2)
            session.target = room(1260031)
            session._accept_join(3)
            plugin._advance_battle_navigation(3, 18)
            self.assertTrue(old_job.player.stop_event.is_set())
            run.assert_called_once()
            release.set()
            old_job.thread.join(1)
            self.assertTrue(plugin._can_select_room())
            plugin._advance_battle_navigation(4, 18)
            plugin._navigation.thread.join(1)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.kwargs['expected_map_id'], 126003)

    def test_unowned_battle_is_left_to_the_user(self):
        plugin = self.make_plugin()
        session = self.occupy(plugin)
        session.joined_room = None
        plugin.bridge.pid = 7
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation') as run:
            plugin._advance_battle_navigation(1, 17)
            run.assert_not_called()
        plugin.stop()
        self.assertTrue(plugin.stop_event.is_set())
        self.assertFalse(plugin.restore_pending)

    def test_deferred_stop_never_returns_an_unbound_battle(self):
        plugin = self.make_plugin()
        self.occupy(plugin)
        plugin.bridge.pid = 7
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', return_value={'won': True}):
            plugin._advance_battle_navigation(1, 17)
            plugin._navigation.thread.join(1)
        plugin.stop()
        self.assertTrue(plugin.restore_pending)
        plugin._navigation = None
        plugin.battle_exit = Mock(process=None)
        plugin.battle_exit.find_battle.return_value = 18

        plugin._restore_lobby(2)

        self.assertTrue(plugin.restore_pending)
        self.assertIn('房间归属未确认', plugin.session.status)
        plugin.battle_exit.protect.assert_not_called()
        plugin.battle_exit.request.assert_not_called()

    def test_missing_join_confirmation_stops_instead_of_waiting_forever(self):
        plugin = self.make_plugin()
        session = self.occupy(plugin)
        session.join_ack_missing = True
        with patch.object(plugin, '_finish_battle_return', return_value=False):
            plugin.tick(session.entered_at + plugin.stall_seconds)
        self.assertTrue(plugin.stop_event.is_set())
        self.assertFalse(plugin.restore_pending)
        self.assertIn('未收到进房确认', session.status)

    def test_return_without_a_win_is_reported_once(self):
        messages = []
        plugin = self.make_plugin()
        plugin.on_message = messages.append
        session = self.occupy(plugin)
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation',
                   side_effect=RuntimeError('战斗进程已退出')):
            plugin._advance_battle_navigation(1, 17)
            plugin._navigation.thread.join(1)
        with patch('macroflow.execution.ssjj_rift_plugin.AdventureRoomPlugin.tick',
                   side_effect=lambda _now: session.confirm_battle_process_end()):
            plugin.tick(2)
            plugin.tick(3)
        self.assertEqual(messages, ['星际漫游 · 通讯室 · 战斗端已返回大厅。战斗进程已退出。'])

    def test_navigation_failure_stops_with_plain_status(self):
        plugin = self.make_plugin()
        self.occupy(plugin)
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation',
                   side_effect=RuntimeError('角色偏离导航通路')):
            plugin._advance_battle_navigation(1, 17)
            plugin._navigation.thread.join(1)
            plugin._advance_battle_navigation(2, 17)
        self.assertTrue(plugin.stop_event.is_set())
        self.assertIn('角色偏离导航通路', plugin.snapshot()['navigation_status'])

    def test_confirmed_route_failure_returns_then_selects_a_different_room(self):
        for difficulty, error in ((1260021, OffMeshStart), (1211061, NoCompleteRoute)):
            with self.subTest(difficulty=difficulty):
                plugin = self.make_plugin()
                session = self.occupy(plugin, difficulty)
                session.chapters = [session.policy.info(session.target)['chapter_id']]
                failed_room = session.target
                next_room = dict(failed_room, roomId='9988')
                session.rooms = {r['roomId']: r for r in (failed_room, next_room)}
                session.rooms_ready = True
                session.guild = ''
                session.battle_started = True

                def fail_navigation(_player, *, on_ready, **_kwargs):
                    on_ready()
                    raise error('本局没有经校验的撤离路线')

                with (patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=fail_navigation),
                      patch.object(plugin, '_send') as send):
                    plugin._advance_battle_navigation(1, 17)
                    plugin._navigation.thread.join(1)
                    plugin._advance_battle_navigation(2, 17)
                    plugin._advance_battle_navigation(3, 17)

                send.assert_called_once_with('battle', 'return_to_lobby', [])
                self.assertEqual(session.phase, 'exiting')
                self.assertIsNone(session.next_request(3))
                self.assertIn(session.room_key(failed_room), session.skipped_rooms)
                self.assertFalse(plugin.stop_event.is_set())

                session.confirm_exit_process()
                self.assertIsNone(session.next_request(4))
                session.player = {'bonus': 1, 'lv': 1, 'challengeNumRecord': {}, 'completed': [1260011]}
                self.assertIsNotNone(session.next_request(5))
                self.assertEqual(session.target, next_room)

    def test_no_circle_departure_returns_only_the_bound_room_then_matches_again(self):
        plugin = self.make_plugin()
        session = self.occupy(plugin)
        session.chapters = [CHAPTER_ID]
        old_room = session.target
        next_room = dict(old_room, roomId='9988')
        session.rooms = {r['roomId']: r for r in (old_room, next_room)}
        session.rooms_ready = session.battle_started = True
        session.guild = ''

        def decide(_player, *, on_ready, room_departure, **_kwargs):
            on_ready()
            proof = RiftDepartureProof('战斗中只剩本人且撤离点未开放', time.monotonic(), room_departure())
            return {'map_id': 126002, 'departure': proof}

        with (patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=decide) as navigate,
              patch.object(plugin, '_send') as send):
            plugin._advance_battle_navigation(1, 17)
            plugin._navigation.thread.join(1)
            plugin._advance_battle_navigation(2, 17)
            plugin._advance_battle_navigation(3, 17)

        send.assert_called_once_with('battle', 'return_to_lobby', [])
        self.assertTrue(navigate.call_args.kwargs['room_departure'])
        self.assertEqual(session.phase, 'exiting')
        self.assertEqual(session.skipped_rooms, {session.room_key(old_room)})
        self.assertIn('只剩本人', session.status)
        self.assertFalse(plugin.stop_event.is_set())
        self.assertIsNone(session.next_request(3))
        session.confirm_exit_process()
        self.assertIsNone(session.next_request(4))
        session.player = {'bonus': 1, 'lv': 1, 'challengeNumRecord': {}, 'completed': [1260011]}
        self.assertIsNotNone(session.next_request(5))
        self.assertEqual(session.target, next_room)

    def test_no_circle_departure_is_ignored_after_stop_or_ownership_change(self):
        for change in ('stop', 'room', 'process', 'result'):
            with self.subTest(change=change):
                plugin = self.make_plugin()
                session = self.occupy(plugin)

                def decide(_player, *, on_ready, room_departure, **_kwargs):
                    on_ready()
                    proof = RiftDepartureProof('战斗中只剩本人且撤离点未开放', time.monotonic(), room_departure())
                    return {'map_id': 126002, 'departure': proof}

                with (patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=decide),
                      patch.object(plugin, '_send') as send):
                    plugin._advance_battle_navigation(1, 17)
                    plugin._navigation.thread.join(1)
                    pid = 17
                    if change == 'stop':
                        plugin.stop_event.set()
                    elif change == 'room':
                        session.joined_room = dict(session.target)
                    elif change == 'process':
                        pid = 18
                    else:
                        session.ended = True
                    plugin._advance_battle_navigation(2, pid)
                send.assert_not_called()
                self.assertFalse(session.skipped_rooms)

    def test_stale_departure_restarts_only_the_bound_reader_with_remaining_room_time(self):
        for change in ('pause', 'delay', 'cleanup', 'room deadline'):
            with self.subTest(change=change):
                plugin = self.make_plugin()
                session = self.occupy(plugin)
                room = session.target
                clock = 1.0
                def decide(_player, *, on_ready, room_departure, **_kwargs):
                    nonlocal clock
                    on_ready()
                    if navigate.call_count > 1:
                        return {'map_id': 126002, 'won': True}
                    proof = RiftDepartureProof('战斗中只剩本人且撤离点未开放', clock, room_departure())
                    if change == 'cleanup':
                        clock = 10.0
                    return {'map_id': 126002, 'departure': proof}

                with (patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', side_effect=lambda: clock),
                      patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', side_effect=decide) as navigate,
                      patch.object(plugin, '_send') as send):
                    plugin._advance_battle_navigation(clock, 17)
                    original = plugin._navigation
                    original.thread.join(1)
                    if change == 'pause':
                        clock = 1.1
                        plugin.set_paused(True)
                        clock = 1.2
                        plugin.set_paused(False)
                    elif change == 'delay':
                        clock = 10.0
                    elif change == 'room deadline':
                        clock = 1 + session.room_stay_seconds(room)
                    plugin._advance_battle_navigation(1, 17)
                    plugin._navigation.thread.join(1)

                send.assert_not_called()
                self.assertEqual(session.phase, 'occupied')
                self.assertFalse(session.skipped_rooms)
                self.assertIsNone(original.departure)
                if change == 'room deadline':
                    navigate.assert_called_once()
                else:
                    self.assertEqual(navigate.call_count, 2)
                    self.assertIs(plugin._navigation.process, original.process)
                    self.assertIs(plugin._navigation.target, room)
                    self.assertLess(navigate.call_args.kwargs['timeout_seconds'], session.room_stay_seconds(room))

    def test_bound_reader_load_timeout_uses_normal_room_recovery(self):
        plugin = self.make_plugin()
        session = self.occupy(plugin)
        room_key = session.room_key(session.target)
        plugin.stall_seconds = 30
        process = Mock(pid=17)
        process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
        process.is_running.return_value = True
        plugin._initialized_process.side_effect = None
        plugin._initialized_process.return_value = process
        factory = Mock(side_effect=RuntimeError('尚未加载游戏类：示例'))
        memory = SimpleNamespace(SSJJReader=factory, GameUnavailable=OSError, SnapshotChanged=ValueError)
        clock = SimpleNamespace(monotonic=Mock(side_effect=(0, 0, 60, 60)))

        with (patch('macroflow.execution.ssjj_rift_navigation.plugin', memory),
              patch('macroflow.execution.ssjj_rift_navigation.time', clock)):
            plugin._advance_battle_navigation(1, 17)
            job = plugin._navigation
            job.thread.join(1)
        self.assertFalse(job.thread.is_alive())
        self.assertFalse(job.ready.is_set())
        factory.assert_called_once_with()

        plugin.bridge.pid = 7
        plugin.bridge.session = Mock()
        plugin.bridge.send = Mock()
        plugin.battle_exit = Mock(process=None, close_process=None)
        plugin.battle_exit.find_battle.return_value = 17
        plugin.battle_exit.request.return_value = 17
        with (patch.object(plugin, '_network_failure', return_value=False),
              patch.object(plugin, '_observe_page', return_value=False),
              patch.object(plugin, '_keep_game_minimized')):
            plugin.tick(30)
            self.assertTrue(session.running)
            self.assertEqual(session.phase, 'occupied')
            self.assertIs(plugin._navigation, job)
            plugin.battle_exit.request.assert_not_called()
            plugin.tick(31)

        self.assertTrue(session.running)
        self.assertFalse(plugin.stop_event.is_set())
        self.assertEqual(session.phase, 'exiting')
        self.assertIn(room_key, session.skipped_rooms)
        plugin.battle_exit.request.assert_called_once_with(7, plugin.stop_event, expected_process=process)
        plugin.bridge.send.assert_not_called()

    def test_victory_does_not_request_return_before_lobby_confirms_it(self):
        plugin = self.make_plugin()
        session = self.occupy(plugin)
        with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation', return_value={'won': True}) as run:
            plugin._advance_battle_navigation(1, 17)
            plugin._navigation.thread.join(1)
            plugin._advance_battle_navigation(2, 17)
            run.assert_called_once()
        self.assertFalse(plugin.stop_event.is_set())
        self.assertEqual(session.phase, 'occupied')
        self.assertFalse(session.ended)
        self.assertIn('胜利', plugin.snapshot()['navigation_status'])
