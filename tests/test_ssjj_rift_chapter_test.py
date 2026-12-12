from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.adventure_rooms import JOIN_CHECKS
from macroflow.execution.ssjj_private_rift_plugin import PrivateRiftRoomPlugin
from macroflow.execution.ssjj_rift_catalog import CHAPTERS, CHAPTER_ID, CHAPTER_STAGES, DRAGON_CHAPTER_ID
from macroflow.execution.ssjj_rift_plugin import RiftRoomPlugin, _Navigation
from tests.test_ssjj_rift_plugin import room


class ChapterTestTests(TestCase):
    def begin(self, chapter, *, private=False):
        plugin_type = PrivateRiftRoomPlugin if private else RiftRoomPlugin
        self.plugin = plugin_type(SimpleNamespace())
        self.addCleanup(self.plugin.close)
        self.plugin.thread = Mock()
        self.addCleanup(setattr, self.plugin, 'thread', None)
        self.enterContext(patch.object(self.plugin, '_check_navigation_assets'))
        self.plugin.start_rift([], chapter_minutes={chapter: 9}, test_chapter=chapter)
        self.session = self.plugin.session = self.plugin.restart_requested
        self.plugin.restart_requested = None
        self.session.report_shard = 1, 1
        self.messages = []
        self.plugin.on_message = self.messages.append
        self.stages = CHAPTER_STAGES[chapter]
        self.rooms = [room(stage.difficulty_id) for stage in self.stages]
        self.now = 100
        self.session.clock = lambda: self.now

    def reply(self, name, *values):
        self.session.receive({'functionName': name, 'parameters': list(values)})

    def account(self, *, used=None, completed=None):
        self.reply('callbackGetClientRpgUserInfo', {
            'rpgBean': {'bonus': 1, 'lv': 1, 'challengeNumRecord': used or {}},
            'rpgCompletedGameDifficultyIdArray': ([stage.difficulty_id for stage in self.stages]
                                                 if completed is None else completed),
        })
        self.reply('onGetTeamInfo', None)

    def select(self, stage):
        self.session.team_known = True
        self.session.team = {'rpgGameDifficultyId': stage.difficulty_id, 'multipleId': 1}
        return self.plugin._next_room_request(self.now)

    def attach_without_room_channel(self):
        bridge = self.plugin.bridge
        bridge.receiver = self.session
        bridge.session = Mock()
        bridge.master_socket = 'master'
        self.enterContext(patch.object(bridge, 'probe_rpg'))
        self.enterContext(patch.object(self.plugin, '_observe_page', return_value=False))
        self.enterContext(patch.object(self.plugin, '_network_failure', return_value=False))
        self.enterContext(patch.object(self.plugin, '_send'))

    def test_tick_skips_confirmed_zero_rows_before_the_room_channel_is_ready(self):
        self.begin(CHAPTER_ID, private=True)
        self.attach_without_room_channel()
        exhausted = {str(stage.quota_id): stage.challenge_limit for stage in self.stages[:3]}
        self.reply('callbackGetClientRpgUserInfo', {
            'rpgBean': {'bonus': 1, 'lv': 1, 'challengeNumRecord': exhausted},
            'rpgCompletedGameDifficultyIdArray': [stage.difficulty_id for stage in self.stages],
        })
        self.assertIsNone(self.session.guild)
        self.assertEqual([self.plugin.snapshot()['remaining_by_map'][stage.map_id]
                          for stage in self.stages[:3]], [0, 0, 0])

        self.plugin.tick(self.now)

        self.assertEqual(self.session.test_results, ['未测'] * 3)
        self.assertEqual(self.session.test_stage, self.stages[3])
        self.assertTrue(self.session.join_sync_pending)
        self.assertEqual(self.messages, [
            f'本章测试 · 星际漫游 · {stage.name} · 未测 · 挑战次数已用完' for stage in self.stages[:3]
        ])
        self.assertIn('等待游戏自己的冒险频道及房间列表', self.session.status)
        self.assertFalse(any(call.args[0] == 'rpg' for call in self.plugin._send.call_args_list))

        self.reply('onGetTeamInfo', None)
        self.reply('callbackAddRpgRoom', self.rooms[3])
        self.assertIsNone(self.select(self.stages[3]))
        self.reply('callbackGetRpgRoomList', self.rooms)
        self.assertEqual(self.select(self.stages[3]), (
            'rpg', 'joinRpgRoom', [str(self.stages[3].difficulty_id), ''],
        ))

    def test_tick_does_not_skip_unknown_or_paused_rows_then_stops_when_all_zero(self):
        self.begin(DRAGON_CHAPTER_ID, private=True)
        self.attach_without_room_channel()
        self.session.report_shard = None
        self.session.team_known = True
        self.session.team = {'rpgGameDifficultyId': self.stages[0].difficulty_id, 'multipleId': 1}
        exhausted = {str(stage.quota_id): stage.challenge_limit for stage in self.stages}
        self.account(used={**exhausted, str(self.stages[0].quota_id): None})
        self.plugin.tick(self.now)
        self.assertFalse(self.session.test_results)
        self.account(used=exhausted)
        self.plugin.set_paused(True)
        self.plugin.tick(self.now)
        self.assertFalse(self.session.test_results)

        self.plugin.set_paused(False)
        self.plugin.tick(self.now)

        self.assertFalse(self.session.running)
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertEqual(self.session.test_results, ['未测'] * 6)
        self.assertEqual(self.messages[-1], self.session.test_progress)
        self.assertIn('未测 6', self.session.test_progress)

    def test_tick_skips_after_return_only_with_the_new_profile(self):
        self.begin(CHAPTER_ID)
        self.attach_without_room_channel()
        played, exhausted = self.stages[:2]
        self.reply('callbackGetRpgRoomList', self.rooms)
        self.account(used={str(exhausted.quota_id): exhausted.challenge_limit})
        self.assertEqual(self.select(played)[1], 'joinRpgRoom')
        self.reply('callbackJoinRpgRoom', 1)
        self.reply('callBackStartRpgGame', str(played.difficulty_id))
        self.plugin._navigation = _Navigation(self.session, self.session.target, 17, Mock(),
                                              Mock(pid=17), won=True)
        self.session.confirm_battle_process_end()
        self.assertIsNone(self.plugin._next_room_request(self.now))

        self.plugin.tick(self.now)
        self.assertEqual(self.session.test_results, ['成功'])

        self.account(used={str(exhausted.quota_id): exhausted.challenge_limit})
        self.plugin.tick(self.now)
        self.assertEqual(self.session.test_results, ['成功', '未测'])
        self.assertEqual(self.session.test_stage, self.stages[2])
        self.assertTrue(self.session.join_sync_pending)

    def test_both_chapter_tests_request_navigation_as_soon_as_the_circle_opens(self):
        for chapter in (CHAPTER_ID, DRAGON_CHAPTER_ID):
            with self.subTest(chapter=chapter):
                self.begin(chapter)
                stage = self.stages[0]
                self.reply('callbackGetRpgRoomList', self.rooms)
                self.account()
                self.select(stage)
                self.reply('callbackJoinRpgRoom', 1)
                player = Mock()
                player.stop_event.is_set.return_value = False
                job = _Navigation(self.session, self.session.target, 17, player, Mock(pid=17))

                with patch('macroflow.execution.ssjj_rift_plugin.run_rift_navigation',
                           return_value={'map_id': stage.map_id, 'won': True}) as run:
                    self.plugin._run_navigation(job, stage.map_id, 9 * 60)

                self.assertIs(run.call_args.kwargs.get('prefer_open_circle'), True)
                self.assertTrue(job.won)
                stage_name = f'{CHAPTERS[chapter]} · {stage.name}'
                self.assertEqual(self.messages, [f'{stage_name} · 服务器已确认本局胜利，等待返回冒险大厅'])
                self.assertEqual(self.session.target_name(), f'{stage_name} · 普通')

    def test_runs_six_table_rows_in_order_then_stops_after_safe_return(self):
        self.begin(DRAGON_CHAPTER_ID, private=True)
        self.assertEqual(self.session.room_stay_seconds(), 9 * 60)
        self.plugin._check_navigation_assets.assert_called_once_with(tuple(stage.map_id for stage in self.stages))
        retire = self.enterContext(patch.object(self.plugin, '_retire_finished_visit', return_value=True))
        for index, stage in enumerate(self.stages, start=1):
            self.reply('callbackGetRpgRoomList', list(reversed(self.rooms)))
            self.account()
            self.assertIn(f'{index} / 6 · 龙岭迷窟 · {stage.name}', self.plugin.snapshot()['test_progress'])
            request = self.select(stage)
            self.assertEqual(request, ('rpg', 'joinRpgRoom', [str(stage.difficulty_id), '']))
            self.reply('callbackJoinRpgRoom', 1)
            self.reply('callBackStartRpgGame', str(stage.difficulty_id))
            job = self.plugin._navigation = _Navigation(self.session, self.session.target, 17, Mock(),
                                                        Mock(pid=17), won=index != 2)
            job.ready.set()
            if index == 2:
                job.error = '测试路线失败'
            self.assertIsNone(self.plugin._next_room_request(self.now))
            self.now += 1
            self.session.confirm_battle_process_end()
            self.reply('callbackJoinRpgRoom', 1)  # Duplicate after the round is ignored.
            retire.return_value = False
            self.assertIsNone(self.plugin._next_room_request(self.now))
            self.assertIn(f'{index} / 6', self.plugin.snapshot()['test_progress'])
            retire.return_value = True
            self.assertIsNone(self.plugin._next_room_request(self.now))

        self.assertEqual(list(self.session.room_visits.values()), [1] * 6)
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertFalse(self.session.running)
        self.assertIn('成功 5', self.plugin.snapshot()['test_progress'])
        self.assertIn('失败 1', self.plugin.snapshot()['test_progress'])
        self.assertIn('龙岭迷窟', self.plugin.snapshot()['test_progress'])
        self.assertIn('本章测试 · 龙岭迷窟 · 龙岭迷窟2 · 失败 · 测试路线失败', self.messages)

    def test_room_push_does_not_prove_empty_stage_but_full_list_and_account_do(self):
        self.begin(CHAPTER_ID)
        self.reply('callbackAddRpgRoom', self.rooms[-1])
        self.account(completed=[])
        self.assertIsNone(self.plugin._next_room_request(self.now))
        self.assertIn('1 / 6', self.plugin.snapshot()['test_progress'])
        self.assertFalse(self.messages)

        self.reply('callbackGetRpgRoomList', [])
        for _ in self.stages:
            self.assertIsNone(self.plugin._next_room_request(self.now))
        self.assertIn('未测 6', self.plugin.snapshot()['test_progress'])
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertTrue(any('未解锁' in message and '机库' in message for message in self.messages))
        self.assertIn('本章测试 · 星际漫游 · 能源核心 · 未测 · 没有符合条件的可用房间', self.messages)

    def test_test_wait_timeout_names_the_pending_chapter_and_stage(self):
        self.begin(CHAPTER_ID)
        self.session.test_wait_deadline = self.now
        self.plugin._wait_for_test_stage(self.session, self.now, '等待最新房间列表')
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertIn('星际漫游 · 能源核心', self.messages[-1])

    def test_pending_join_and_rejected_start_cannot_advance_or_reset_the_test(self):
        self.begin(CHAPTER_ID)
        self.attach_without_room_channel()
        self.reply('callbackGetRpgRoomList', self.rooms)
        self.account()
        self.assertEqual(self.select(self.stages[0])[1], 'joinRpgRoom')
        with self.assertRaises(RuntimeError):
            self.plugin.start_rift(test_chapter=DRAGON_CHAPTER_ID)
        self.account(used={str(self.stages[0].quota_id): self.stages[0].challenge_limit})
        self.plugin.tick(self.now)
        self.assertIn('1 / 6', self.plugin.snapshot()['test_progress'])
        self.assertEqual(self.session.phase, 'joining')
        self.assertFalse(self.messages)

    def test_confirmed_play_failure_requests_owned_return_instead_of_stopping(self):
        self.begin(CHAPTER_ID)
        self.reply('callbackGetRpgRoomList', self.rooms)
        self.account()
        self.select(self.stages[0])
        self.reply('callbackJoinRpgRoom', 1)
        process = Mock(pid=17)
        job = self.plugin._navigation = _Navigation(self.session, self.session.target, 17, Mock(), process,
                                                    error='测试导航失败')
        job.ready.set()
        job.player.stop_event.is_set.return_value = False
        with patch.object(self.plugin, '_send') as send:
            self.plugin._advance_battle_navigation(self.now, 17)
        send.assert_called_once_with('battle', 'return_to_lobby', [])
        self.assertEqual(self.session.phase, 'exiting')
        self.assertFalse(self.plugin.stop_event.is_set())
        self.assertIn('1 / 6', self.plugin.snapshot()['test_progress'])

    def test_reconciled_unknown_join_does_not_post_a_second_visit_to_the_stage(self):
        self.begin(CHAPTER_ID)
        self.reply('callbackGetRpgRoomList', self.rooms)
        self.account()
        self.assertEqual(self.select(self.stages[0])[1], 'joinRpgRoom')
        bridge = self.plugin.bridge
        bridge.receiver = self.session
        bridge.pid, bridge.session = 42, Mock()
        bridge.master_socket, bridge.rpg_socket = 'master', 'old'
        bridge.socket_tokens['master'] = 1
        self.plugin.recovery.lobby = SimpleNamespace(pid=42, is_running=lambda: True)
        self.plugin.battle_exit.find_battle = Mock(return_value=None)
        self.plugin._send = Mock()
        for _ in range(JOIN_CHECKS):
            self.now = self.session.pending[1]
            self.assertEqual(self.plugin._next_room_request(self.now), ('rpg', 'getRpgRoomList', []))
        self.now = self.session.pending[1]
        self.assertIsNone(self.plugin._next_room_request(self.now))
        self.plugin._unconfirmed_request()
        self.assertIsNotNone(self.plugin._room_recovery)

        bridge.socket_closed('old')
        bridge.observe('new', 'in', {'functionName': 'callbackGetRpgRoomList', 'parameters': [[]]}, 2400)
        self.plugin._recover_room(self.now)
        self.assertIn('1 / 6', self.plugin.snapshot()['test_progress'])
        bridge.observe('new', 'in', {'functionName': 'callbackEnterRpgServerSuccess', 'parameters': [False]}, 2400)
        self.plugin._recover_room(self.now)
        self.assertIsNone(self.plugin._room_recovery)
        self.assertIsNone(self.plugin._next_room_request(self.now))
        self.assertIn('2 / 6', self.plugin.snapshot()['test_progress'])
        self.assertIn('未测', self.messages[-1])
        self.reply('callbackJoinRpgRoom', 1)
        self.reply('callbackGetRpgRoomList', self.rooms)
        self.account()
        self.assertEqual(self.select(self.stages[1]), ('rpg', 'joinRpgRoom', [str(self.stages[1].difficulty_id), '']))

    def test_missing_full_list_times_out_without_skipping_and_pauses_the_deadline(self):
        self.begin(CHAPTER_ID)
        self.account()
        with patch('macroflow.execution.ssjj_rift_plugin.time.monotonic', side_effect=lambda: self.now):
            self.assertIsNone(self.plugin._next_room_request(self.now))
            self.now = 120
            self.plugin.set_paused(True)
            self.now = 180
            self.assertIsNone(self.plugin._next_room_request(self.now))
            self.assertTrue(self.session.running)
            self.plugin.set_paused(False)
            self.assertIsNone(self.plugin._next_room_request(self.now))
            self.assertTrue(self.session.running)
            self.now = 205
            self.assertIsNone(self.plugin._next_room_request(self.now))
        self.assertTrue(self.plugin.stop_event.is_set())
        self.assertFalse(self.session.skipped_rooms)
        self.assertIn('已处理 0 / 6', self.plugin.snapshot()['test_progress'])
        self.assertIn('等待最新房间列表', self.session.status)
