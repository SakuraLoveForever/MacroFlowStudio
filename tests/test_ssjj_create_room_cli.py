import io
import json
from itertools import count
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import get_context
from threading import Event, RLock, Thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import ANY, Mock, call, patch

from hypothesis import example, given, settings, strategies as st
from uuid import uuid4

from macroflow.execution.adventure_bridge import (
    AdventureBridge, LobbyDetachPending, NativeSendNotSent, NativeSendUncertain, SendContextChanged,
)
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.ssjj_room_create import NormalRoomLeftBeforeStart, NormalRoomRelease
from tools import ssjj_create_room as cli
from tools.probe_season_weekly import PassiveSeasonWeeklyClient


def _acquire_normal_room_lock_in_child(name, waiting, acquired):
    with (patch.object(cli, '_NORMAL_ROOM_MUTEX', name),
          patch.object(cli, 'desktop_key_down', return_value=False),
          cli._normal_room_mutex(Event(), checkpoint=waiting.set)):
        acquired.set()


class RoomCLITests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(cli, '_NORMAL_ROOM_MUTEX', rf'Local\MacroFlowNormalRoomTest-{uuid4().hex}'))
        self.stop = Mock()
        self.stop.is_set.return_value = False
        self.room = SimpleNamespace(
            room_id='90001', channel_id=431, race_type=1001, scene_id=47, password_protected=True)
        self.client = Mock()
        self.client.mutation_context.return_value = 'verified channel'
        self.client.room_owner_id = 101
        self.bridge = self.client.bridge
        self.bridge.error = ''
        self.bridge.pid = 73
        self.bridge.lock = RLock()
        self.bridge.normal_channels = {}
        self.bridge.create_normal_room.return_value = self.room
        self.bridge.normal_room_context.return_value = SimpleNamespace(joined_at=cli.monotonic())

    def test_mutex_serializes_and_releases_between_processes(self):
        ctx = get_context('spawn')
        waiting, acquired = ctx.Event(), ctx.Event()
        child = ctx.Process(target=_acquire_normal_room_lock_in_child,
                            args=(cli._NORMAL_ROOM_MUTEX, waiting, acquired))
        with patch.object(cli, 'desktop_key_down', return_value=False):
            try:
                with cli._normal_room_mutex(Event()):
                    child.start()
                    self.assertTrue(waiting.wait(8))
                    self.assertFalse(acquired.is_set())
                self.assertTrue(acquired.wait(8))
                child.join(8)
                self.assertEqual(child.exitcode, 0)
            finally:
                if child.is_alive():
                    child.terminate()
                    child.join(5)
                child.close()

    def test_waiting_mutex_honors_pause_and_can_be_cancelled(self):
        stopped, paused, release_pause = Event(), Event(), Event()

        def checkpoint():
            paused.set()
            if not release_pause.wait(5):
                raise AssertionError('Test did not release its paused waiter')

        def wait_for_lock():
            with cli._normal_room_mutex(stopped, checkpoint=checkpoint):
                self.fail('Cancelled waiter acquired the lock')

        with (patch.object(cli, 'desktop_key_down', return_value=False),
              ThreadPoolExecutor(max_workers=1) as executor,
              cli._normal_room_mutex(Event())):
            waiting = executor.submit(wait_for_lock)
            try:
                self.assertTrue(paused.wait(3))
            finally:
                stopped.set()
                release_pause.set()
            with self.assertRaisesRegex(InterruptedError, '已停止'):
                waiting.result(timeout=3)

    def test_normal_attempt_waits_before_attaching_while_another_room_is_loading(self):
        first_stop, second_stop = Event(), Event()
        first_in_game, allow_first, second_at_checkpoint, second_connected = (Event() for _ in range(4))
        prior_battle_seen, prior_battle_ended = Event(), Event()
        playable = object()

        def connect(stopped):
            if stopped is second_stop:
                second_connected.set()
            return self.client, 73

        def create(*args, checkpoint=None, **kwargs):
            if checkpoint is not None:
                checkpoint()
            return self.room

        def wait_for_battle(_pid, _room, _started_at, stopped, _report, **_options):
            if stopped is first_stop:
                first_in_game.set()
                if not allow_first.wait(5):
                    raise AssertionError('Test did not release its first room')
            return playable

        def find_battle(pid):
            self.assertEqual(pid, 73)
            prior_battle_seen.set()
            return None if prior_battle_ended.is_set() else 211

        with (patch.object(cli, '_connect', side_effect=connect),
              patch.object(cli, '_create_normal', side_effect=create),
              patch.object(cli, '_start_normal', return_value=(1, 2, object())),
              patch.object(cli, '_confirm_battle_entry', side_effect=wait_for_battle),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli.AdventureBattleExit, 'find_battle', side_effect=find_battle),
              patch.object(cli, 'desktop_key_down', return_value=False),
              ThreadPoolExecutor(max_workers=2) as executor):
            first = executor.submit(cli.create_and_enter_zombie, password='', stopped=first_stop, report=Mock())
            try:
                self.assertTrue(first_in_game.wait(3))
                second = executor.submit(cli.create_and_enter_zombie, password='', stopped=second_stop,
                                         report=Mock(), checkpoint=second_at_checkpoint.set)
                self.assertTrue(second_at_checkpoint.wait(3))
                self.assertFalse(second_connected.is_set())
                allow_first.set()
                self.assertIs(first.result(timeout=3), playable)
                self.assertTrue(prior_battle_seen.wait(3))
                self.assertFalse(second_connected.is_set())
            finally:
                allow_first.set()
                prior_battle_ended.set()
            self.assertIs(second.result(timeout=3), playable)
            self.assertTrue(second_connected.is_set())

    def test_zombie_siege_create_only_prompts_and_reports_no_password(self):
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel') as confirm,
              patch.object(cli, '_require_no_battle') as no_battle,
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli.sys, 'stdin', io.StringIO('secret-test-value\n')),
              patch.object(cli.sys, 'stdout', io.StringIO()) as output):
            self.assertEqual(cli.main(['zombie-siege', '--password-stdin']), 0)
        confirm.assert_called_once_with(self.client, 431, checkpoint=None)
        no_battle.assert_called_once_with(73)
        request = self.bridge.create_normal_room.call_args
        self.assertEqual(request.args[:1], (431,))
        options = request.args[1]
        self.assertEqual((options.name, options.race_type, options.scene_id, options.rule_type,
                          options.rule_value, options.limit_number), ('丧尸围城', 1001, 47, 4, 1, 6))
        self.assertEqual(options.password, 'secret-test-value')
        self.assertNotIn('secret-test-value', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['room_id'], '90001')
        self.bridge.start_normal_room.assert_not_called()
        self.client.close.assert_called_once()

    def test_existing_target_channel_is_identified_before_switching(self):
        bridge = Mock()
        bridge.normal_catalog.return_value = {431: 2303}
        bridge.normal_channel_id = None
        probes = []

        def probe(_stopped, *, channel_id=None):
            self.assertEqual(channel_id, 431)
            probes.append(1)
            if len(probes) == 2:
                bridge.normal_channel_id = 431
            return True

        bridge.probe_normal.side_effect = probe
        client = Mock(bridge=bridge, stopped=Event())
        client.read_combat_identity.return_value = False
        client.read_room_owner_identity.return_value = True
        with patch.object(cli, 'desktop_key_down', return_value=False):
            cli._confirm_normal_channel(client, 431)

        self.assertEqual(len(probes), 2)
        bridge.query_normal_catalog.assert_not_called()
        client.refresh.assert_not_called()
        bridge.admit_normal.assert_not_called()
        client.read_room_owner_identity.assert_called_once_with()
        client.read_combat_identity.assert_not_called()

    def test_unbound_lobby_probes_then_requests_channel_once(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = {431: 2303}
        self.bridge.normal_channel_id = None
        actions = Mock()

        def admit(channel_id, _stopped, **_options):
            self.bridge.normal_channel_id = channel_id

        actions.attach_mock(self.bridge.admit_normal, 'admit')
        actions.attach_mock(self.client.read_room_owner_identity, 'read_owner')
        actions.admit.side_effect = admit
        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_probe_normal_channel', actions.probe),
              patch.object(cli, '_require_no_battle', actions.require_no_battle)):
            cli._confirm_normal_channel(self.client, 431, checkpoint=actions.checkpoint)

        self.assertEqual(actions.mock_calls, [call.checkpoint(), call.read_owner(), call.probe(self.bridge, self.stop, 431),
                                              call.checkpoint(), call.require_no_battle(self.bridge.pid),
                                              call.admit(431, self.stop, expected_context='verified channel')])
        self.client.read_room_owner_identity.assert_called_once_with()
        self.client.refresh.assert_not_called()

    def test_existing_target_channel_reuses_server_membership_without_opening_the_lobby(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = {431: 2303}
        self.bridge.normal_channel_id = 431

        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_open_normal_channel_view', create=True,
                           side_effect=AssertionError('建房不得依赖大厅画面'))):
            cli._confirm_normal_channel(self.client, 431)

        self.client.read_room_owner_identity.assert_called_once_with()
        self.bridge.probe_normal.assert_not_called()
        self.bridge.admit_normal.assert_not_called()

    def test_channel_probe_rejects_a_replacement_account(self):
        self.client.stopped = self.stop
        for changed_at in ('probe', 'checkpoint'):
            with self.subTest(changed_at=changed_at):
                account = ['account A']
                self.bridge.normal_channel_id = None
                self.client.read_room_owner_identity.reset_mock()
                self.bridge.normal_catalog_context.side_effect = lambda: account[0]

                def catalog(context):
                    if context != account[0]:
                        raise cli.SendContextChanged('读取区服频道目录时，大厅账号连接已变化')
                    return {431: 2303}

                def probe(_stopped, *, channel_id=None):
                    if changed_at == 'checkpoint':
                        return False
                    account[0] = 'account B'
                    self.bridge.normal_channel_id = channel_id
                    return True

                def checkpoint():
                    if changed_at == 'checkpoint' and clock[0] >= 5:
                        account[0] = 'account B'

                clock = [0.0]
                self.stop.wait.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
                self.bridge.normal_catalog.side_effect = catalog
                self.bridge.probe_normal.side_effect = probe
                with (patch.object(cli, 'desktop_key_down', return_value=False),
                      patch.object(cli, 'monotonic', side_effect=lambda: clock[0])):
                    with self.assertRaisesRegex(cli.SendContextChanged, '大厅账号连接已变化'):
                        cli._confirm_normal_channel(self.client, 431, checkpoint=checkpoint)
                self.bridge.admit_normal.assert_not_called()
                self.client.read_room_owner_identity.assert_called_once_with()
                self.bridge.create_normal_room.assert_not_called()

    def test_native_channel_confirmed_during_checkpoint_is_not_reentered(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = {431: 2303}
        self.bridge.normal_channel_id = None
        self.bridge.probe_normal.return_value = False
        clock = [0.0]
        self.stop.wait.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        def checkpoint():
            if clock[0] >= 5:
                self.bridge.normal_channel_id = 431

        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'monotonic', side_effect=lambda: clock[0])):
            cli._confirm_normal_channel(self.client, 431, checkpoint=checkpoint)

        self.bridge.admit_normal.assert_not_called()
        self.client.refresh.assert_not_called()

    def test_unconfirmed_admission_is_not_repeated_or_used_to_create_a_room(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = {431: 2303}
        self.bridge.normal_channel_id = None
        self.bridge.admit_normal.side_effect = TimeoutError('普通频道切换结果未确认，未重发')
        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_probe_normal_channel'),
              patch.object(cli, '_require_no_battle')):
            with self.assertRaisesRegex(TimeoutError, '普通频道切换结果未确认，未重发'):
                cli._confirm_normal_channel(self.client, 431)

        self.bridge.admit_normal.assert_called_once_with(431, self.stop, expected_context='verified channel')
        self.client.read_room_owner_identity.assert_called_once_with()
        self.bridge.create_normal_room.assert_not_called()

    def test_expired_owner_proof_is_rechecked_after_pause_before_room_create(self):
        def pause():
            self.client.room_owner_id = None

        with (patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaisesRegex(cli.SendContextChanged, '原房主资料已失效')):
            cli._create_normal(self.client, 73, 431, cli._zombie_settings('sample', 1, 47, 6, 4),
                               self.stop, Mock(), checkpoint=pause)

        self.bridge.create_normal_room.assert_not_called()

    def test_channel_catalog_retries_a_missing_reply_before_proceeding(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = None
        self.bridge.normal_channel_id = 431
        clock, reads = [0.0], []

        def wait(seconds):
            clock[0] += seconds

        def query(_stopped, _account):
            reads.append(clock[0])
            if len(reads) == 2:
                self.bridge.normal_catalog.return_value = {431: 2303}

        self.stop.wait.side_effect = wait
        self.bridge.query_normal_catalog.side_effect = query
        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'monotonic', side_effect=lambda: clock[0])):
            cli._confirm_normal_channel(self.client, 431)

        self.assertEqual(len(reads), 2)
        self.assertGreaterEqual(reads[1] - reads[0], 4)
        self.assertLess(clock[0], 20)
        self.bridge.query_normal_catalog.assert_has_calls(
            [call(self.stop, self.bridge.normal_catalog_context.return_value)] * 2)
        self.bridge.admit_normal.assert_not_called()
        self.client.read_room_owner_identity.assert_called_once_with()

    def test_exhausted_catalog_reads_prevent_room_creation(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = {}
        clock = [0.0]

        def wait(seconds):
            clock[0] += seconds

        self.stop.wait.side_effect = wait
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'monotonic', side_effect=lambda: clock[0])):
            with self.assertRaisesRegex(cli.RoomEntryError, '区服频道目录超时.*3.*目录为空'):
                cli.create_and_enter_zombie(password='', stopped=self.stop, report=Mock())

        self.assertEqual(self.bridge.query_normal_catalog.call_count, 3)
        self.assertAlmostEqual(clock[0], 20)
        self.bridge.admit_normal.assert_not_called()
        self.bridge.create_normal_room.assert_not_called()

    def test_unconfirmed_native_catalog_send_is_not_retried(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = None
        self.bridge.query_normal_catalog.side_effect = NativeSendUncertain('发送结果未知')
        with patch.object(cli, 'desktop_key_down', return_value=False):
            with self.assertRaisesRegex(NativeSendUncertain, '发送结果未知'):
                cli._confirm_normal_channel(self.client, 431)

        self.bridge.query_normal_catalog.assert_called_once()
        self.bridge.admit_normal.assert_not_called()

    def test_confirmed_catalog_without_requested_channel_is_not_retried(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = {432: 2304}
        with patch.object(cli, 'desktop_key_down', return_value=False):
            with self.assertRaisesRegex(ValueError, '当前区服目录未包含指定频道'):
                cli._confirm_normal_channel(self.client, 431)

        self.bridge.query_normal_catalog.assert_not_called()
        self.bridge.admit_normal.assert_not_called()

    def test_stop_while_waiting_for_catalog_prevents_another_query(self):
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = None
        self.stop.wait.side_effect = lambda _seconds: setattr(self.stop.is_set, 'return_value', True)
        with patch.object(cli, 'desktop_key_down', return_value=False):
            with self.assertRaisesRegex(InterruptedError, '已停止'):
                cli._confirm_normal_channel(self.client, 431)

        self.bridge.query_normal_catalog.assert_called_once()
        self.bridge.admit_normal.assert_not_called()

    def test_room_size_override_and_error_output_hide_password(self):
        self.bridge.create_normal_room.side_effect = RuntimeError('拒绝: sample')
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli.sys, 'stdin', io.StringIO('sample\n')),
              patch.object(cli.sys, 'stderr', io.StringIO()) as output):
            self.assertEqual(cli.main(['zombie-siege', '--rule-value', '2', '--limit', '10', '--password-stdin']), 1)
        settings = self.bridge.create_normal_room.call_args.args[1]
        self.assertEqual((settings.rule_value, settings.limit_number), (2, 10))
        self.assertEqual(output.getvalue(), '拒绝: ***\n')
        self.bridge.start_normal_room.assert_not_called()

    def test_detach_error_hides_password_and_retains_room_receipt(self):
        self.client.close.side_effect = RuntimeError('分离失败: sample')
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli.sys, 'stdin', io.StringIO('sample\n')),
              patch.object(cli.sys, 'stdout', io.StringIO()) as report,
              patch.object(cli.sys, 'stderr', io.StringIO()) as errors):
            self.assertEqual(cli.main(['zombie-siege', '--password-stdin']), 1)
        self.assertEqual(json.loads(report.getvalue())['room_id'], '90001')
        self.assertEqual(errors.getvalue(), '分离失败: ***\n')
        self.bridge.create_normal_room.assert_called_once()

    def test_adventure_cli_uses_difficulty_and_verified_channel(self):
        receipt = SimpleNamespace(room_id='917', difficulty_id=115, password_protected=True, multiple_id=1, camp=None)
        self.bridge.create_adventure_room.return_value = receipt
        order = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)) as connect,
              patch.object(cli, '_confirm_adventure_channel', order.confirm),
              patch.object(cli, '_require_no_battle', order.no_battle),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_password', return_value='example-password'),
              patch.object(cli.sys, 'stdout', io.StringIO()) as output):
            self.assertEqual(cli.main(['adventure', '--difficulty', '115', '--password-stdin']), 0)
        self.assertEqual(order.mock_calls, [call.no_battle(73), call.confirm(self.client), call.no_battle(73)])
        self.bridge.create_adventure_room.assert_called_once_with(
            115, 'example-password', connect.call_args.args[0], multiple_id=1, camp=None, expected_context='verified channel')
        self.bridge.create_normal_room.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), {
            'room_id': '917', 'difficulty_id': 115, 'password_protected': True, 'multiple_id': 1, 'camp': None,
        })

    def test_start_mismatch_never_takes_over_a_battle(self):
        self.bridge.start_normal_room.return_value = SimpleNamespace(room_id='90002')
        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_require_no_battle'),
              self.assertRaisesRegex(RuntimeError, '开局回执')):
            cli._start_normal(self.client, 73, self.room, self.stop)

    def test_join_deadline_elapsed_after_checkpoint_does_not_send_start(self):
        self.bridge.normal_room_context.return_value = SimpleNamespace(joined_at=100)
        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'monotonic', return_value=150),
              self.assertRaisesRegex(TimeoutError, '已满 50 秒，未发送开局请求')):
            cli._start_normal(self.client, 73, self.room, self.stop, checkpoint=lambda: None)
        self.bridge.start_normal_room.assert_not_called()

    def test_normal_entry_starts_the_created_room_and_uses_its_configured_map(self):
        room = SimpleNamespace(room_id='90003', channel_id=27, race_type=3,
                               scene_id=36, password_protected=True)
        self.bridge.create_normal_room.return_value = room
        self.bridge.start_normal_room.return_value = SimpleNamespace(room_id=room.room_id)
        settings = cli.NormalRoomSettings('竞技房', 'sample', 3, 36, 8)
        process = Mock(pid=211)
        lobby = Mock(pid=73)
        on_lobby_bound = Mock()
        report = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli.psutil, 'Process', return_value=lobby) as lobby_process,
              patch.object(cli, '_confirm_normal_channel') as confirm,
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', return_value=process) as wait):
            self.assertIs(cli.create_and_enter_normal(
                channel_id=27, settings=settings, stopped=self.stop, report=report,
                on_lobby_bound=on_lobby_bound), process)
        lobby_process.assert_called_once_with(73)
        on_lobby_bound.assert_called_once_with(lobby)
        confirm.assert_called_once_with(self.client, 27, checkpoint=None)
        self.bridge.start_normal_room.assert_called_once_with(room, self.stop, expected_context='verified channel',
                                                               deadline=ANY)
        wait.assert_called_once_with(73, '90003', ANY, self.stop, scene_id=36, race_type=3, deadline=ANY,
                                     checkpoint=None)
        self.assertEqual(report.mock_calls, [
            call({'room_id': '90003', 'channel_id': 27, 'race_type': 3, 'scene_id': 36,
                  'password_protected': True}),
            call({'started_room_id': '90003'}),
            call({'joined_room_id': '90003', 'battle_pid': 211}),
        ])
        self.client.close.assert_called_once_with()

    def test_wrong_map_receipt_is_rejected_before_start(self):
        self.bridge.create_normal_room.return_value = SimpleNamespace(
            room_id='90003', channel_id=27, race_type=3, scene_id=35, password_protected=True)
        settings = cli.NormalRoomSettings('竞技房', 'sample', 3, 36, 8)
        report = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaisesRegex(cli.RoomEntryError, '建房回执')):
            cli.create_and_enter_normal(channel_id=27, settings=settings, stopped=self.stop, report=report)
        self.bridge.start_normal_room.assert_not_called()
        self.client.close.assert_called_once_with()
        report.assert_not_called()

    def test_enter_only_uses_the_same_room_without_combat_actions(self):
        self.bridge.start_normal_room.return_value = SimpleNamespace(room_id=self.room.room_id)
        process = Mock(pid=211)
        with (patch.object(cli, '_connect', return_value=(self.client, 73)) as connect,
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', return_value=process) as wait,
              patch.object(cli, 'ChallengeBattle') as combat,
              patch.object(cli.sys, 'stdin', io.StringIO('sample\n')),
              patch.object(cli.sys, 'stdout', io.StringIO()) as output):
            self.assertEqual(cli.main(['zombie-siege', '--enter-only', '--password-stdin']), 0)
        stopped = connect.call_args.args[0]
        self.assertEqual(self.bridge.create_normal_room.call_args.args[2], stopped)
        self.bridge.start_normal_room.assert_called_once_with(self.room, stopped, expected_context='verified channel',
                                                               deadline=ANY)
        wait.assert_called_once_with(73, '90001', ANY, stopped, scene_id=47, race_type=1001, deadline=ANY,
                                     checkpoint=None)
        created, started, joined = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(created['room_id'], '90001')
        self.assertEqual(started, {'started_room_id': '90001'})
        self.assertEqual(joined, {'joined_room_id': '90001', 'battle_pid': 211})
        self.client.close.assert_called_once()
        combat.assert_not_called()


    def test_start_without_playable_room_does_not_continue_and_masks_errors(self):
        self.bridge.start_normal_room.return_value = SimpleNamespace(room_id=self.room.room_id)
        report = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', side_effect=TimeoutError('未加载 sample')),
              self.assertRaisesRegex(cli.RoomEntryError, r'开局并进入战斗失败：未加载 \*\*\*')):
            cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report)
        self.assertEqual(report.call_count, 2)
        self.assertEqual(report.call_args.args[0], {'started_room_id': '90001'})
        self.client.close.assert_called_once()

    def test_load_timeout_includes_start_receipt_time_and_retries_after_release(self):
        room_two = SimpleNamespace(**(vars(self.room) | {'room_id': '90002'}))
        self.bridge.create_normal_room.side_effect = [self.room, room_two]
        self.bridge.normal_room_release.side_effect = [cli.NormalRoomRelease.PENDING, cli.NormalRoomRelease.RELEASED]
        report = Mock()
        clock = 0
        process = Mock(pid=211)
        process.create_time.return_value = 101

        def start(room, *_args, **_kwargs):
            nonlocal clock
            if room is self.room:
                clock += 7
            return room

        def wait(seconds):
            nonlocal clock
            clock += seconds

        def find_battle(pid):
            return process.pid if self.bridge.start_normal_room.call_count == 2 else None

        self.stop.wait.side_effect = wait
        self.bridge.normal_room_context.side_effect = lambda _: SimpleNamespace(joined_at=clock)
        self.bridge.start_normal_room.side_effect = start
        with (patch.object(cli, '_connect', return_value=(self.client, 73)) as connect,
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'monotonic', side_effect=lambda: clock),
              patch.object(cli, 'time', return_value=100),
              patch.object(cli.AdventureBattleExit, 'find_battle', side_effect=find_battle),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'initialized_battle_launch', return_value=True),
              patch.object(cli, 'ChallengeBattle')):
            self.assertIs(cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report),
                          process)
        connect.assert_called_once_with(self.stop)
        self.assertLess(clock, 51)
        self.assertGreaterEqual(clock, 50)
        self.assertEqual(self.bridge.start_normal_room.call_args_list, [
            call(self.room, self.stop, expected_context='verified channel', deadline=50),
            call(room_two, self.stop, expected_context='verified channel', deadline=ANY),
        ])
        self.assertEqual(report.call_args_list[2], call({'timed_out_room_id': '90001', 'timeout_seconds': 50}))
        self.assertEqual(report.call_args, call({'joined_room_id': '90002', 'battle_pid': 211}))

    def test_failed_launch_requests_native_return_once_and_waits_for_exit_and_release(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.side_effect = [cli.NormalRoomRelease.PENDING] * 3 + [cli.NormalRoomRelease.RELEASED] * 2
        with (patch.object(cli.AdventureBattleExit, 'find_battle', side_effect=[211, 211, 211, None]),
              patch.object(cli, 'close_windows', create=True) as old_close,
              patch.object(cli.AdventureBattleExit, 'watch', return_value=211) as watch,
              patch.object(cli.AdventureBattleExit, 'request', return_value=211) as request,
              patch.object(cli.AdventureBattleExit, 'close') as close,
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True) as failed):
            process.is_running.side_effect = [True, True, False]
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)

        watch.assert_called_once_with(73, self.stop, expected_process=process)
        request.assert_called_once_with(73, self.stop, expected_process=process, ready_only=True)
        close.assert_called_once_with()
        old_close.assert_not_called()
        self.assertEqual(self.stop.wait.call_count, 2)
        self.assertEqual(failed.call_args_list, [call(process, '90001')] * 2)

    def test_checkpoint_rechecks_context_before_preparing_native_return(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.side_effect = [cli.NormalRoomRelease.PENDING, InterruptedError('房间已变化')]
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              patch.object(cli.AdventureBattleExit, 'watch') as watch,
              patch.object(cli.AdventureBattleExit, 'request') as request,
              self.assertRaisesRegex(InterruptedError, '房间已变化')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop,
                                              checkpoint=Mock())
        watch.assert_not_called()
        request.assert_not_called()

    def test_room_change_while_preparing_native_return_aborts_the_request(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.side_effect = [cli.NormalRoomRelease.PENDING] * 2 + [InterruptedError('房间已变化')]
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli, 'close_windows', create=True) as old_close,
              patch.object(cli.AdventureBattleExit, 'watch', return_value=211),
              patch.object(cli.AdventureBattleExit, 'request') as request,
              patch.object(cli.AdventureBattleExit, 'close') as close,
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              self.assertRaisesRegex(InterruptedError, '房间已变化')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)

        request.assert_not_called()
        close.assert_called_once_with()
        old_close.assert_not_called()

    def test_release_received_during_preparation_does_not_send_a_return_request(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        process.is_running.side_effect = [True, False]
        self.bridge.normal_room_release.side_effect = [cli.NormalRoomRelease.PENDING] * 2 + [cli.NormalRoomRelease.RELEASED] * 2
        with (patch.object(cli.AdventureBattleExit, 'find_battle', side_effect=[211, None]),
              patch.object(cli.AdventureBattleExit, 'watch', return_value=211),
              patch.object(cli.AdventureBattleExit, 'request') as request,
              patch.object(cli.AdventureBattleExit, 'close') as close,
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True)):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)

        request.assert_not_called()
        close.assert_called_once_with()

    def test_unverified_launch_does_not_request_native_return(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=False),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 11]),
              patch.object(cli.AdventureBattleExit, 'watch') as watch,
              patch.object(cli.AdventureBattleExit, 'request') as request,
              self.assertRaisesRegex(TimeoutError, '未确认当前战斗端属于超时的旧对局')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)
        watch.assert_not_called()
        request.assert_not_called()
        process.kill.assert_not_called()

    def test_pid_reuse_at_force_close_barrier_does_not_close_either_process(self):
        process, replacement = Mock(pid=211), Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        observer = Mock(error='')
        observer.find_battle.return_value = 211
        observer.watch.return_value = observer.request.return_value = 211
        with (patch.object(cli, 'AdventureBattleExit', return_value=observer),
              patch.object(cli.psutil, 'Process', side_effect=[process, process, process, replacement]),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 2, 3, 11]),
              self.assertRaisesRegex(TimeoutError, '未创建新对局')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)
        process.kill.assert_not_called()
        replacement.kill.assert_not_called()

    def test_stop_during_final_process_check_prevents_force_close(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        observer = Mock(error='')
        observer.find_battle.return_value = 211
        observer.watch.return_value = observer.request.return_value = 211
        stopped = Event()

        def lookup(_process, _room_id):
            if observer.request.called:
                stopped.set()
            return True

        with (patch.object(cli, 'AdventureBattleExit', return_value=observer),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', side_effect=lookup),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 2, 3, 11]),
              self.assertRaisesRegex(InterruptedError, '已停止')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, stopped)
        process.kill.assert_not_called()

    def test_unavailable_native_return_forces_close_once_then_waits_for_exit(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli, 'close_windows', create=True) as old_close,
              patch.object(cli.AdventureBattleExit, 'watch', return_value=None) as watch,
              patch.object(cli.AdventureBattleExit, 'request') as request,
              patch.object(cli.AdventureBattleExit, 'close') as close,
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 2, 3, 4, 11, 11, 17]),
              self.assertRaisesRegex(TimeoutError, '已请求强制关闭，本局 Unity 战斗端仍在运行')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)

        self.assertEqual(watch.call_args_list, [call(73, self.stop, expected_process=process)] * 2)
        request.assert_not_called()
        close.assert_called_once_with()
        old_close.assert_not_called()
        self.assertEqual(self.stop.wait.call_count, 2)
        process.terminate.assert_not_called()
        process.kill.assert_called_once_with()

    def test_retries_readiness_but_not_an_uncertain_native_request(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        battle_exit = Mock(error='')
        battle_exit.find_battle.return_value = 211
        battle_exit.watch.side_effect = [None, 211]
        battle_exit.request.side_effect = RuntimeError('返厅请求提交状态不明')
        with (patch.object(cli, 'AdventureBattleExit', return_value=battle_exit),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 2, 3, 4, 5, 6, 11, 11, 17]),
              self.assertRaisesRegex(TimeoutError, '已请求强制关闭，本局 Unity 战斗端仍在运行')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)

        self.assertEqual(battle_exit.watch.call_args_list, [call(73, self.stop, expected_process=process)] * 2)
        battle_exit.request.assert_called_once_with(73, self.stop, expected_process=process, ready_only=True)
        battle_exit.close.assert_called_once_with()
        process.kill.assert_called_once_with()

    def test_native_return_error_and_force_permission_failure_stop_without_retry(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        process.kill.side_effect = cli.psutil.AccessDenied(pid=211)
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        battle_exit = Mock(error='无法执行原生返厅')
        battle_exit.find_battle.return_value = 211
        battle_exit.watch.return_value = battle_exit.request.return_value = 211
        with (patch.object(cli, 'AdventureBattleExit', return_value=battle_exit),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 2, 3, 4, 11]),
              self.assertRaisesRegex(RuntimeError, '无法强制关闭本局 Unity 战斗端（AccessDenied）')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)

        battle_exit.request.assert_called_once_with(73, self.stop, expected_process=process, ready_only=True)
        battle_exit.close.assert_called_once_with()
        process.kill.assert_called_once_with()

    def test_battle_disappearance_alone_does_not_release_the_room(self):
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=None),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 11]),
              self.assertRaisesRegex(TimeoutError, r'未收到普通频道离房回执（callBackLeaveRoom / callBackWasKickedRoom）')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, self.stop)

    def test_stop_during_checkpoint_never_requests_old_battle_return(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        stopped = Event()
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              patch.object(cli.AdventureBattleExit, 'watch') as watch,
              patch.object(cli.AdventureBattleExit, 'request') as request,
              self.assertRaisesRegex(InterruptedError, '已停止')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, stopped,
                                              checkpoint=stopped.set)
        watch.assert_not_called()
        request.assert_not_called()

    def test_pause_during_observer_start_checks_for_stop_before_native_return(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        stopped = Event()
        self.bridge.normal_room_release.return_value = cli.NormalRoomRelease.PENDING
        paused = Event()

        def watch(*_args, **_kwargs):
            paused.set()
            return 211

        def checkpoint():
            if paused.is_set():
                stopped.set()

        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.AdventureBattleExit, 'watch', side_effect=watch),
              patch.object(cli.AdventureBattleExit, 'request', return_value=211) as request,
              patch.object(cli.AdventureBattleExit, 'close') as close,
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'battle_launch_matches_room', return_value=True),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 2, 3, 11]),
              self.assertRaisesRegex(InterruptedError, '已停止')):
            cli._wait_for_normal_room_release(self.client, 73, self.room, 'same room', 100, stopped,
                                              checkpoint=checkpoint)

        request.assert_not_called()
        close.assert_called_once_with()

    def test_missing_start_receipt_never_enters_recovery(self):
        self.bridge.start_normal_room.side_effect = TimeoutError('没有收到服务器回执')
        report = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_normal_room_release') as recover,
              self.assertRaisesRegex(cli.RoomEntryError, '开局并进入战斗失败：没有收到服务器回执')):
            cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report)
        self.bridge.start_normal_room.assert_called_once()
        self.bridge.create_normal_room.assert_called_once()
        recover.assert_not_called()

    def test_terminal_leave_starts_one_new_room_through_existing_release_fence(self):
        replacement = SimpleNamespace(**(vars(self.room) | {'room_id': '90002'}))
        context = self.bridge.normal_room_context.return_value
        self.bridge.create_normal_room.side_effect = [self.room, replacement]
        self.bridge.start_normal_room.side_effect = [NormalRoomLeftBeforeStart(self.room, context), replacement]
        self.bridge.normal_room_release.return_value = NormalRoomRelease.RELEASED
        process = Mock(pid=211)
        report = Mock()

        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel') as confirm_channel,
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', return_value=process) as wait_for_battle):
            self.assertIs(cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report), process)

        confirm_channel.assert_called_once()
        self.bridge.normal_room_release.assert_called_once_with(self.room, context)
        self.assertEqual(self.bridge.create_normal_room.call_count, 2)
        self.assertEqual(self.bridge.create_normal_room.call_args.kwargs['retry_room'], (self.room, context))
        self.assertEqual([attempt.args[0] for attempt in self.bridge.start_normal_room.call_args_list],
                         [self.room, replacement])
        self.assertEqual(wait_for_battle.call_args.args[1], replacement.room_id)
        report.assert_any_call({'left_room_id': self.room.room_id})

    def test_unsent_recreate_retries_once_after_confirmed_leave(self):
        replacement = SimpleNamespace(**(vars(self.room) | {'room_id': '90002'}))
        context = self.bridge.normal_room_context.return_value
        self.bridge.create_normal_room.side_effect = [self.room, NativeSendNotSent('未发送'), replacement]
        self.bridge.start_normal_room.side_effect = [NormalRoomLeftBeforeStart(self.room, context), replacement]
        self.bridge.normal_room_release.return_value = NormalRoomRelease.RELEASED
        process, report = Mock(pid=211), Mock()

        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel') as confirm_channel,
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', return_value=process)):
            self.assertIs(cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report), process)

        confirm_channel.assert_called_once()
        first, unsent, retried = self.bridge.create_normal_room.call_args_list
        self.assertNotIn('retry_room', first.kwargs)
        self.assertEqual(unsent, retried)
        self.assertEqual(retried.kwargs['retry_room'], (self.room, context))
        self.assertEqual([attempt.args[0] for attempt in self.bridge.start_normal_room.call_args_list],
                         [self.room, replacement])
        self.assertEqual(
            [item.args[0] for item in report.call_args_list][1:4], [
                {'left_room_id': self.room.room_id},
                {'retrying_normal_room_create': True, 'reason': '重新建房请求尚未发送，正在重试一次。'},
                {'room_id': replacement.room_id, 'channel_id': 431, 'race_type': 1001, 'scene_id': 47,
                 'password_protected': True},
            ])
        report.assert_any_call({'joined_room_id': replacement.room_id, 'battle_pid': process.pid})

    def test_unsent_recreate_revalidates_replacement_channel_using_old_room_proof(self):
        old_context = self.bridge.normal_room_context.return_value
        old_room = (self.room, old_context)
        replacement = SimpleNamespace(**(vars(self.room) | {'room_id': '90002'}))
        self.client.stopped = self.stop
        self.bridge.normal_catalog.return_value = {431: 2303}
        self.bridge.normal_channel_id = 431
        self.bridge.normal_room_release.return_value = NormalRoomRelease.RELEASED

        def create(*_args, expected_context, **options):
            if expected_context == 'verified channel':
                self.client.mutation_context.return_value = 'replacement channel'
                self.bridge.normal_room_release.return_value = NormalRoomRelease.RECONNECTED
                raise NativeSendNotSent('未发送')
            self.assertEqual(options['retry_room'], (*old_room, 'replacement channel'))
            return replacement

        self.bridge.create_normal_room.side_effect = create
        with (patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False)):
            self.assertIs(cli._create_normal(
                self.client, 73, 431, cli._zombie_settings('sample', 1, 47, 6, 4),
                self.stop, Mock(), retry_room=old_room), replacement)

        self.assertEqual([item.kwargs['expected_context'] for item in self.bridge.create_normal_room.call_args_list],
                         ['verified channel', 'replacement channel'])
        self.assertEqual(self.bridge.normal_room_release.call_args_list, [call(*old_room), call(*old_room)])
        self.bridge.admit_normal.assert_not_called()
        self.client.read_room_owner_identity.assert_not_called()

    def test_unsent_create_retries_at_most_once_and_reports_stage_on_failure(self):
        self.bridge.create_normal_room.side_effect = NativeSendNotSent('未发送 sample')
        report = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaisesRegex(InterruptedError, r'创建并加入房间失败：未发送 \*\*\*')):
            cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report)
        self.assertEqual(self.bridge.create_normal_room.call_count, 2)
        report.assert_called_once_with(
            {'retrying_normal_room_create': True, 'reason': '建房请求尚未发送，正在重试一次。'})
        self.bridge.start_normal_room.assert_not_called()

    def test_uncertain_and_context_errors_do_not_retry_create(self):
        settings = cli._zombie_settings('sample', 1, 47, 6, 4)
        with (patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False)):
            for error in (TimeoutError('缺少回执'), NativeSendUncertain('写入结果未知'),
                          SendContextChanged('账号已变化')):
                with self.subTest(error=error):
                    self.bridge.create_normal_room.reset_mock(side_effect=True)
                    self.bridge.create_normal_room.side_effect = error
                    report = Mock()
                    with self.assertRaises(type(error)):
                        cli._create_normal(self.client, 73, 431, settings, self.stop, report)
                    self.bridge.create_normal_room.assert_called_once()
                    report.assert_not_called()

    def test_unsent_create_stops_before_retry_if_cancelled_or_binding_changes(self):
        settings = cli._zombie_settings('sample', 1, 47, 6, 4)
        with (patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False)):
            for reason in ('已停止', '房主角色已变化', '频道连接已变化'):
                with self.subTest(reason=reason):
                    stopped = Event()
                    self.client.room_owner_id = 101
                    self.client.mutation_context.return_value = 'verified channel'

                    def create(*_args, **_options):
                        if reason == '已停止':
                            stopped.set()
                        elif reason == '房主角色已变化':
                            self.client.room_owner_id = 202
                        else:
                            self.client.mutation_context.return_value = 'unconfirmed channel'
                        raise NativeSendNotSent('未发送')

                    self.bridge.create_normal_room.reset_mock(side_effect=True)
                    self.bridge.create_normal_room.side_effect = create
                    report = Mock()
                    with self.assertRaisesRegex(InterruptedError, reason):
                        cli._create_normal(self.client, 73, 431, settings, stopped, report)
                    self.bridge.create_normal_room.assert_called_once()
                    report.assert_not_called()

    def test_two_confirmed_leaves_continue_until_a_third_room_is_ready(self):
        room_two = SimpleNamespace(**(vars(self.room) | {'room_id': '90002'}))
        room_three = SimpleNamespace(**(vars(self.room) | {'room_id': '90003'}))
        first_context, second_context = object(), self.bridge.normal_room_context.return_value
        self.bridge.create_normal_room.side_effect = [
            NormalRoomLeftBeforeStart(self.room, first_context), room_two, room_three]
        self.bridge.start_normal_room.side_effect = [
            NormalRoomLeftBeforeStart(room_two, second_context), room_three]
        self.bridge.normal_room_release.return_value = NormalRoomRelease.RELEASED
        report = Mock()
        process = Mock(pid=211)

        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', return_value=process) as wait_for_battle):
            self.assertIs(cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report), process)

        self.assertEqual(self.bridge.normal_room_release.call_args_list,
                         [call(self.room, first_context), call(room_two, second_context)])
        self.assertEqual([attempt.kwargs.get('retry_room') for attempt in self.bridge.create_normal_room.call_args_list],
                         [None, (self.room, first_context), (room_two, second_context)])
        self.assertEqual([attempt.args[0] for attempt in self.bridge.start_normal_room.call_args_list],
                         [room_two, room_three])
        self.assertEqual(wait_for_battle.call_args.args[1], room_three.room_id)
        self.assertEqual([item for item in report.call_args_list if 'left_room_id' in item.args[0]], [
            call({'left_room_id': '90001'}), call({'left_room_id': '90002'}),
        ])

    def test_stop_after_second_confirmed_departure_prevents_another_create(self):
        second = SimpleNamespace(**(vars(self.room) | {'room_id': '90002'}))
        first_context, second_context = object(), object()
        self.bridge.create_normal_room.side_effect = [
            NormalRoomLeftBeforeStart(self.room, first_context), NormalRoomLeftBeforeStart(second, second_context)]
        self.bridge.normal_room_release.return_value = NormalRoomRelease.RELEASED
        stopped = Event()

        def report(receipt):
            if receipt.get('left_room_id') == second.room_id:
                stopped.set()

        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaisesRegex(InterruptedError, '已停止')):
            cli.create_and_enter_zombie(password='sample', stopped=stopped, report=report)

        self.assertEqual(self.bridge.create_normal_room.call_count, 2)
        self.assertEqual(self.bridge.normal_room_release.call_args_list,
                         [call(self.room, first_context), call(second, second_context)])
        self.bridge.start_normal_room.assert_not_called()

    def test_each_load_timeout_releases_its_room_before_the_next_attempt(self):
        room_two = SimpleNamespace(**(vars(self.room) | {'room_id': '90002'}))
        room_three = SimpleNamespace(**(vars(self.room) | {'room_id': '90003'}))
        self.bridge.create_normal_room.side_effect = [self.room, room_two, room_three]
        self.bridge.start_normal_room.side_effect = [self.room, room_two, room_three]
        process = Mock(pid=211)
        report = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle',
                           side_effect=[cli._BattleLoadTimeout('未加载')] * 2 + [process]),
              patch.object(cli, '_wait_for_normal_room_release') as recover):
            self.assertIs(cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report), process)
        self.assertEqual(self.bridge.start_normal_room.call_count, 3)
        self.assertEqual(self.bridge.create_normal_room.call_count, 3)
        self.assertEqual([item.args[2] for item in recover.call_args_list], [self.room, room_two])
        self.assertEqual(report.call_args_list[2::3], [
            call({'timed_out_room_id': '90001', 'timeout_seconds': 50}),
            call({'timed_out_room_id': '90002', 'timeout_seconds': 50}),
            call({'joined_room_id': '90003', 'battle_pid': 211}),
        ])

    def test_early_disconnect_does_not_adopt_replacement_during_room_release(self):
        old_battle = Mock(pid=211)
        old_battle.is_running.return_value = False
        replacement = Mock(pid=212)
        replacement.create_time.return_value = 102
        self.bridge.start_normal_room.return_value = self.room
        self.bridge.normal_room_release.return_value = NormalRoomRelease.PENDING
        battle_exit = Mock()
        battle_exit.find_battle.return_value = replacement.pid
        failure = cli._BattleLoadingDisconnected(old_battle, '加载时收到 TCP EOF，已确认退出')
        report = Mock()
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'AdventureBattleExit', return_value=battle_exit),
              patch.object(cli.psutil, 'Process', return_value=replacement),
              patch.object(cli, '_wait_for_new_battle', side_effect=failure),
              self.assertRaisesRegex(InterruptedError, '战斗端进程已变化')):
            cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=report)
        self.bridge.create_normal_room.assert_called_once()
        self.bridge.start_normal_room.assert_called_once()
        replacement.kill.assert_not_called()
        battle_exit.request.assert_not_called()
        self.assertEqual(report.call_args.args[0], {
            'loading_disconnected_room_id': '90001', 'battle_pid': 211, 'reason': str(failure)})

    def test_recycled_room_receipt_is_rejected_before_retry_start(self):
        self.bridge.start_normal_room.return_value = self.room
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', side_effect=cli._BattleLoadTimeout('未加载')),
              patch.object(cli, '_wait_for_normal_room_release'),
              self.assertRaisesRegex(cli.RoomEntryError, '建房回执仍是上一个房间')):
            cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=Mock())
        self.bridge.start_normal_room.assert_called_once()

    def test_room_rejection_identifies_stage_and_preserves_numeric_code(self):
        self.bridge.create_normal_room.side_effect = RuntimeError('服务器拒绝普通建房（12）')
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli.sys, 'stdin', io.StringIO('12\n')),
              patch.object(cli.sys, 'stderr', io.StringIO()) as output):
            self.assertEqual(cli.main(['zombie-siege', '--enter-only', '--password-stdin']), 1)
        self.assertEqual(output.getvalue(), '创建并加入房间失败：服务器拒绝普通建房（12）\n')
        self.bridge.start_normal_room.assert_not_called()

    def test_closing_the_lobby_does_not_stop_the_enclosing_script(self):
        stopped = Event()
        self.client.stopped = stopped
        self.client.close.side_effect = lambda: self.client.stopped.set()
        self.bridge.start_normal_room.return_value = SimpleNamespace(room_id=self.room.room_id)
        process = Mock(pid=211)
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel'),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', return_value=process)):
            self.assertIs(cli.create_and_enter_zombie(password='sample', stopped=stopped, report=Mock()), process)
        self.assertFalse(stopped.is_set())

    def test_playback_checkpoints_gate_create_and_start(self):
        order = Mock()
        order.create.return_value = self.room
        cancelled = PlaybackStopped()
        order.checkpoint.side_effect = [None, cancelled]
        self.bridge.create_normal_room = order.create
        with (patch.object(cli, '_connect', return_value=(self.client, 73)),
              patch.object(cli, '_confirm_normal_channel', order.confirm),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaises(PlaybackStopped) as caught):
            cli.create_and_enter_zombie(password='sample', stopped=self.stop, report=order.report,
                                        checkpoint=order.checkpoint)
        self.assertIs(caught.exception, cancelled)
        self.assertEqual([name for name, _, _ in order.mock_calls],
                         ['confirm', 'checkpoint', 'create', 'report', 'checkpoint'])
        self.bridge.start_normal_room.assert_not_called()
        self.client.close.assert_called_once()

    def test_early_loading_eof_closes_only_the_receipted_battle_and_reports_it(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        process.is_running.return_value = True
        process.wait.side_effect = lambda **_: setattr(process.is_running, 'return_value', False)
        process.net_connections.return_value = [
            SimpleNamespace(status='CLOSE_WAIT', raddr=SimpleNamespace(ip='203.0.113.1', port=1803)),
            SimpleNamespace(status='ESTABLISHED', raddr=SimpleNamespace(ip='127.0.0.1', port=443)),
            SimpleNamespace(status='ESTABLISHED', raddr=SimpleNamespace(ip='203.0.113.1', port=80)),
        ]
        report = Mock()
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', side_effect={73: Mock(pid=73), 211: process}.__getitem__),
              patch.object(cli, 'initialized_battle_launch', return_value=False),
              patch('macroflow.execution.adventure_battle_exit.battle_loading_tcp_eof',
                    return_value=('05:37:59,355', '05:38:04,489')) as eof,
              patch.object(cli, 'monotonic', side_effect=count(20, .2)),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False)):
            with self.assertRaisesRegex(RuntimeError, r'90003.*211.*TCP EOF'):
                cli._confirm_battle_entry(73, '90003', 100, self.stop, report, scene_id=36, deadline=22)
        process.kill.assert_called_once_with()
        process.wait.assert_called_once()
        self.assertGreaterEqual(eof.call_count, 3)
        self.assertTrue(all(item.args == (process, '90003') for item in eof.call_args_list))
        self.assertEqual(report.call_args_list[0], call({'started_room_id': '90003'}))
        self.assertEqual(report.call_args_list[1].args[0]['loading_disconnected_room_id'], '90003')
        self.assertEqual(report.call_count, 2)

    def test_new_battle_requires_the_same_room_with_active_telemetry(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        process.exe.return_value = 'SSJJ_BattleClient_Unity.exe'
        process.cmdline.return_value = []
        process.is_running.return_value = True
        dry = Mock()
        dry.__enter__ = Mock(return_value=Mock())
        dry.__exit__ = Mock()
        dry.__enter__.return_value.verify_playable.side_effect = [RuntimeError('未载入人物'), None]
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'initialized_battle_launch', side_effect=[False, True, True, True]) as initialized,
              patch.object(cli, 'ChallengeBattle', return_value=dry) as challenge,
              patch.object(cli, 'monotonic', return_value=20),
              patch.object(cli, 'lobby_pid', return_value=73)):
            self.assertIs(cli._wait_for_new_battle(73, '90001', 100, self.stop, scene_id=47, race_type=1001),
                          process)
        self.assertEqual(initialized.call_args_list, [call(process, '90001')] * 4)
        self.assertEqual(challenge.call_args_list, [call(dry_run=True, expected_process=process)] * 2)

    def test_launch_wait_ignores_a_battle_that_predates_the_server_request(self):
        process = Mock(pid=211)
        process.create_time.return_value = 99
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'initialized_battle_launch') as initialized,
              patch.object(cli, 'ChallengeBattle') as challenge,
              patch.object(cli, 'monotonic', side_effect=[0, 1, 91]),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaisesRegex(TimeoutError, '未确认本房间')):
            cli._wait_for_new_battle(73, '90001', 100, self.stop, scene_id=47, race_type=1001)
        initialized.assert_not_called()
        challenge.assert_not_called()

    def test_other_mode_waits_for_matching_room_loaded_on_expected_map(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        process.exe.return_value = 'SSJJ_BattleClient_Unity.exe'
        process.cmdline.return_value = []
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'initialized_battle_launch', side_effect=[False, True, True, True]) as initialized,
              patch.object(cli, '_playing', side_effect=[False, True]) as playing,
              patch.object(cli, 'ChallengeBattle') as challenge,
              patch.object(cli, 'monotonic', return_value=20),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False)):
            self.assertIs(cli._wait_for_new_battle(73, '90003', 100, self.stop, scene_id=36, race_type=3), process)
        self.assertEqual(initialized.call_args_list, [call(process, '90003')] * 4)
        self.assertEqual(playing.call_args_list, [call(process, expected_map=36)] * 2)
        challenge.assert_not_called()

    def test_launch_wait_rejects_a_room_replaced_during_the_loading_check(self):
        process = Mock(pid=211)
        process.create_time.return_value = 101
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=211),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'initialized_battle_launch', side_effect=[True, False]) as initialized,
              patch.object(cli, '_playing', return_value=True),
              patch.object(cli, 'monotonic', side_effect=[0, 1, 91]),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaisesRegex(TimeoutError, '未确认本房间')):
            cli._wait_for_new_battle(73, '90003', 100, self.stop, scene_id=36, race_type=3)
        self.assertEqual(initialized.call_args_list, [call(process, '90003')] * 2)

    def test_adventure_unsent_type_survives_only_before_room_receipt_and_is_redacted(self):
        receipt = SimpleNamespace(room_id='917', difficulty_id=3056, password_protected=True,
                                  multiple_id=1, camp=None)
        for stage in ('create', 'battle', 'detach', 'ambiguous'):
            with self.subTest(stage=stage):
                self.bridge.create_adventure_room.reset_mock(side_effect=True)
                self.bridge.create_adventure_room.return_value = receipt
                error = NativeSendNotSent('unsent sample')
                if stage == 'create':
                    self.bridge.create_adventure_room.side_effect = error
                elif stage == 'ambiguous':
                    self.bridge.create_adventure_room.side_effect = TimeoutError('no receipt sample')
                with (patch.object(cli, 'lobby_pid', return_value=73),
                      patch.object(cli, '_connect', return_value=(self.client, 73)),
                      patch.object(cli, '_confirm_adventure_channel'),
                      patch.object(cli, '_require_no_battle'),
                      patch.object(cli, 'desktop_key_down', return_value=False),
                      patch.object(cli, '_confirm_battle_entry', side_effect=error if stage == 'battle' else None),
                      patch.object(cli, '_close_client', side_effect=error if stage == 'detach' else None)):
                    with self.assertRaises(Exception) as raised:
                        cli.create_and_enter_adventure(difficulty_id=3056, scene_id=100028,
                            password='sample', stopped=self.stop, report=Mock())
                self.assertNotIn('sample', str(raised.exception))
                if stage == 'create':
                    self.assertIsInstance(raised.exception, NativeSendNotSent)
                else:
                    self.assertNotIsInstance(raised.exception, NativeSendNotSent)
                self.bridge.create_adventure_room.assert_called_once()

    def test_adventure_room_uses_authenticated_channel_without_lobby_ui(self):
        receipt = SimpleNamespace(room_id='917', difficulty_id=3056, password_protected=True, multiple_id=1, camp=None)
        self.bridge.create_adventure_room.return_value = receipt
        process = Mock(pid=211)
        order = Mock()
        order.channel.side_effect = [TimeoutError('等待冒险频道登录超时'), None]
        order.connect.return_value = self.client, 73
        order.wait_for_battle.return_value = process
        with (patch.object(cli, 'lobby_pid', return_value=73),
              patch('macroflow.execution.background_game_actions.run_background_game_action') as ui,
              patch.object(cli, '_connect', order.connect),
              patch.object(cli, '_confirm_adventure_channel', order.channel),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_wait_for_new_battle', order.wait_for_battle)):
            args = dict(difficulty_id=3056, scene_id=100028, password='sample', stopped=self.stop, report=order.report)
            with self.assertRaisesRegex(cli.RoomEntryError, '确认冒险频道失败.*登录超时'):
                cli.create_and_enter_adventure(**args)
            order.connect.assert_called_once_with(self.stop)
            self.bridge.create_adventure_room.assert_not_called()
            order.wait_for_battle.assert_not_called()
            self.assertIs(cli.create_and_enter_adventure(**args), process)
        ui.assert_not_called()
        self.assertEqual(order.channel.call_args_list, [
            call(self.client, checkpoint=None, progress=ANY),
            call(self.client, checkpoint=None, progress=ANY),
        ])
        self.bridge.create_adventure_room.assert_called_once_with(
            3056, 'sample', self.stop, multiple_id=1, camp=None, expected_context='verified channel')
        self.bridge.start_normal_room.assert_not_called()
        order.wait_for_battle.assert_called_once_with(73, '917', ANY, self.stop, scene_id=100028,
                                                    race_type=None, deadline=None, checkpoint=None)
        self.assertEqual(order.report.call_args_list, [
            call({'room_id': '917', 'difficulty_id': 3056, 'password_protected': True, 'multiple_id': 1, 'camp': None}),
            call({'started_room_id': '917'}),
            call({'joined_room_id': '917', 'battle_pid': 211}),
        ])

    def test_adventure_rejects_wrong_authoritative_map_before_contacting_lobby(self):
        with (patch.object(cli, 'lobby_pid', return_value=None) as lobby,
              patch.object(cli, '_connect') as connect,
              self.assertRaisesRegex(ValueError, '冒险难度.*地图')):
            cli.create_and_enter_adventure(
                difficulty_id=1012, scene_id=199, password='sample', stopped=self.stop, report=Mock())
        lobby.assert_not_called()
        connect.assert_not_called()

    def test_adventure_rejects_missing_or_ambiguous_catalog_mapping_before_contacting_lobby(self):
        entry = SimpleNamespace(map_id=100001, options=((1012, '困难'),), transport='rpg')
        for entries in ((), (entry, entry)):
            with (self.subTest(entries=entries),
                  patch('macroflow.execution.ssjj_room_catalog.room_entries', return_value=entries),
                  patch.object(cli, 'lobby_pid', return_value=None) as lobby,
                  self.assertRaisesRegex(ValueError, '冒险难度.*地图')):
                cli.create_and_enter_adventure(
                    difficulty_id=1012, scene_id=100001, password='sample', stopped=self.stop, report=Mock())
            lobby.assert_not_called()


class RoomDetachHandoffTests(TestCase):
    @settings(max_examples=120, deadline=None, derandomize=True)
    @example(pending=4, completed_retries=2, mode='outer_stop', pause_units=400)
    @example(pending=4, completed_retries=2, mode='cancel', pause_units=400)
    @given(pending=st.integers(1, 8), completed_retries=st.integers(0, 7),
           mode=st.sampled_from(['pause', 'outer_stop', 'cancel']), pause_units=st.integers(0, 400))
    def test_bb80f641_checkpoints_pause_or_cancel_after_bounded_retries(
            self, pending, completed_retries, mode, pause_units):
        client = PassiveSeasonWeeklyClient()
        outer = client.stopped = Event()
        calls, events, checkpoints, clock = [], [], [], [100.0]
        cancel_at = min(completed_retries, pending - 1) + 1
        cancelled = PlaybackStopped()
        def close(*, detach_timeout=None):
            calls.append(detach_timeout)
            events.append(('close', len(calls)))
            self.assertIsNone(client.bridge)
            if len(calls) <= pending:
                raise LobbyDetachPending('pending')
        def checkpoint():
            checkpoints.append(clock[0])
            events.append(('checkpoint', len(checkpoints)))
            clock[0] += pause_units / 4
            if len(checkpoints) == cancel_at:
                if mode == 'outer_stop':
                    outer.set()
                elif mode == 'cancel':
                    raise cancelled
        client.bridge = SimpleNamespace(close=close)
        with patch.object(cli, 'desktop_key_down', return_value=False):
            if mode == 'pause':
                cli._close_client(client, stopped=outer, checkpoint=checkpoint)
            else:
                with self.assertRaises(InterruptedError if mode == 'outer_stop' else PlaybackStopped) as caught:
                    cli._close_client(client, stopped=outer, checkpoint=checkpoint)
                if mode == 'cancel':
                    self.assertIs(caught.exception, cancelled)
        expected_checkpoints = pending if mode == 'pause' else cancel_at
        expected_calls = pending + 1 if mode == 'pause' else cancel_at
        expected_events = []
        for index in range(1, expected_calls + 1):
            expected_events.append(('close', index))
            if index <= expected_checkpoints:
                expected_events.append(('checkpoint', index))
        self.assertEqual(events, expected_events)
        self.assertEqual(calls, [None] + [.1] * (expected_calls - 1))
        self.assertEqual(len(checkpoints), expected_checkpoints)
        self.assertEqual(clock[0], 100.0 + expected_checkpoints * pause_units / 4)
        self.assertEqual(outer.is_set(), mode == 'outer_stop')
        self.assertIsNot(client.stopped, outer)
        self.assertTrue(client.stopped.is_set())

    @settings(max_examples=150, deadline=None, derandomize=True)
    @example(pending=2, body='value', cleanup_error=True, checkpoint_mode='cancel', diagnostic=False)
    @given(pending=st.integers(0, 6), body=st.sampled_from(['success', 'value', 'playback', 'interrupted']),
           cleanup_error=st.booleans(), checkpoint_mode=st.sampled_from(['none', 'pause', 'cancel']),
           diagnostic=st.booleans())
    def test_bb80f641_room_context_preserves_body_identity_and_cleanup_order(
            self, pending, body, cleanup_error, checkpoint_mode, diagnostic):
        client = PassiveSeasonWeeklyClient()
        outer = client.stopped = Event()
        calls, checkpoints, clock = [], [], [100.0]
        failed_close = RuntimeError('detach failed')
        cancelled = PlaybackStopped()
        body_error = {'success': None, 'value': ValueError('room body failed'),
                      'playback': PlaybackStopped(), 'interrupted': InterruptedError('body stopped')}[body]
        def close(*, detach_timeout=None):
            calls.append(detach_timeout)
            self.assertIsNone(client.bridge)
            if len(calls) <= pending:
                raise LobbyDetachPending('pending')
            if cleanup_error:
                raise failed_close
        def checkpoint():
            checkpoints.append(clock[0])
            clock[0] += 100.0
            if checkpoint_mode == 'cancel':
                raise cancelled
        client.bridge = SimpleNamespace(close=close, error='bridge failed' if diagnostic else '')
        observed = None
        with (patch.object(cli, '_connect', return_value=(client, 73)) as connect,
              patch.object(cli, 'lobby_pid', side_effect=AssertionError('unexpected host discovery')) as host_probe,
              patch.object(cli, 'desktop_key_down', return_value=False)):
            try:
                with cli._room_connection(outer, checkpoint=None if checkpoint_mode == 'none' else checkpoint) as bound:
                    self.assertIs(bound[0], client)
                    self.assertEqual(bound[1], 73)
                    self.assertEqual(calls, [])
                    if body_error is not None:
                        raise body_error
            except Exception as error:
                observed = error
        connect.assert_called_once_with(outer)
        host_probe.assert_not_called()
        active_checkpoint = body == 'success' and checkpoint_mode != 'none'
        checkpoint_cancel = active_checkpoint and checkpoint_mode == 'cancel' and pending > 0
        expected_calls = 1 if checkpoint_cancel else pending + 1
        expected_checkpoints = (1 if checkpoint_cancel else pending) if active_checkpoint else 0
        if body_error is not None:
            if body in ('playback', 'interrupted') and diagnostic:
                self.assertIs(type(observed), RuntimeError)
                self.assertEqual(str(observed), 'bridge failed')
                self.assertIs(observed.__cause__, body_error)
            else:
                self.assertIs(observed, body_error)
        else:
            self.assertIs(observed, cancelled if checkpoint_cancel else failed_close if cleanup_error else None)
        self.assertEqual(calls, [None] + [.1] * (expected_calls - 1))
        self.assertEqual(len(checkpoints), expected_checkpoints)
        self.assertEqual(clock[0], 100.0 + 100.0 * expected_checkpoints)
        self.assertFalse(outer.is_set())
        self.assertIsNot(client.stopped, outer)
        self.assertTrue(client.stopped.is_set())
        self.assertIsNone(client.bridge)

    @settings(max_examples=100, deadline=None, derandomize=True)
    @example(pending=1, outcome='success')
    @example(pending=1, outcome='stop')
    @given(pending=st.integers(0, 8), outcome=st.sampled_from(['success', 'error', 'stop']))
    def test_bb80f641_pending_detach_keeps_bridge_and_outer_stop_identity(self, pending, outcome):
        client = PassiveSeasonWeeklyClient()
        outer = client.stopped = Event()
        calls = []
        failure = RuntimeError('native detach failed')
        def close(*, detach_timeout=None):
            calls.append(detach_timeout)
            self.assertIsNone(client.bridge)
            if len(calls) <= pending:
                if outcome == 'stop' and len(calls) == 1:
                    outer.set()
                raise LobbyDetachPending('pending')
            if outcome == 'error':
                raise failure
        bridge = client.bridge = SimpleNamespace(close=close)
        with patch.object(cli, 'desktop_key_down', return_value=False):
            if outcome == 'error':
                with self.assertRaises(RuntimeError) as caught:
                    cli._close_client(client)
                self.assertIs(caught.exception, failure)
            elif outcome == 'stop' and pending:
                with self.assertRaises(InterruptedError):
                    cli._close_client(client)
            else:
                cli._close_client(client)
        count = 1 if outcome == 'stop' and pending else pending + 1
        self.assertEqual(calls, [None] + [.1] * (count - 1))
        self.assertIsNot(client.stopped, outer)
        self.assertTrue(client.stopped.is_set())
        self.assertEqual(outer.is_set(), outcome == 'stop' and pending > 0)
        self.assertIsNone(client.bridge)
        self.assertIs(bridge.close, close)

    def setUp(self):
        self.stopped = Event()
        self.client = PassiveSeasonWeeklyClient()
        self.bridge = Mock(error='')
        self.client.bridge = self.bridge
        self.client.stopped = self.stopped
        self.close = self.enterContext(patch.object(self.client, 'close', wraps=self.client.close))
        self.connect = self.enterContext(patch.object(cli, '_connect', return_value=(self.client, 73)))
        self.enterContext(patch.object(cli, 'desktop_key_down', return_value=False))

    def test_pending_detach_finishes_before_room_handoff_without_reconnecting(self):
        self.bridge.close.side_effect = [LobbyDetachPending('pending'), LobbyDetachPending('pending'), None]
        process = object()
        with cli._room_connection(self.stopped):
            joined = process
        self.assertIs(joined, process)
        self.close.assert_called_once_with()
        self.assertEqual(self.bridge.close.call_args_list, [call(), call(detach_timeout=.1), call(detach_timeout=.1)])
        self.connect.assert_called_once_with(self.stopped)
        self.assertFalse(self.stopped.is_set())

    def test_pending_detach_calls_playback_checkpoint_without_forwarding_it_to_connect(self):
        self.bridge.close.side_effect = [LobbyDetachPending('pending'), None]
        checkpoint = Mock()
        with cli._room_connection(self.stopped, checkpoint=checkpoint):
            pass
        checkpoint.assert_called_once_with()
        self.connect.assert_called_once_with(self.stopped)

    def test_stop_during_pending_detach_cancels_handoff(self):
        def pending():
            self.stopped.set()
            raise LobbyDetachPending('pending')
        self.bridge.close.side_effect = pending
        with self.assertRaisesRegex(InterruptedError, '已停止'):
            with cli._room_connection(self.stopped):
                pass
        self.close.assert_called_once_with()
        self.bridge.close.assert_called_once_with()

    def test_f12_during_pending_detach_cancels_handoff(self):
        self.bridge.close.side_effect = LobbyDetachPending('pending')
        with (patch.object(cli, 'desktop_key_down', return_value=True),
              self.assertRaisesRegex(InterruptedError, '已停止')):
            with cli._room_connection(self.stopped):
                pass
        self.close.assert_called_once_with()
        self.bridge.close.assert_called_once_with()

    def test_playback_cancellation_during_pending_detach_is_preserved(self):
        self.bridge.close.side_effect = LobbyDetachPending('pending')
        stopped = PlaybackStopped()
        checkpoint = Mock(side_effect=stopped)
        with self.assertRaises(PlaybackStopped) as caught:
            with cli._room_connection(self.stopped, checkpoint=checkpoint):
                pass
        self.assertIs(caught.exception, stopped)
        self.bridge.close.assert_called_once_with()

    def test_native_detach_failure_after_pending_is_not_treated_as_success(self):
        failed = RuntimeError('native detach failed')
        self.bridge.close.side_effect = [LobbyDetachPending('pending'), failed]
        with self.assertRaises(RuntimeError) as caught:
            with cli._room_connection(self.stopped):
                pass
        self.assertIs(caught.exception, failed)
        self.assertEqual(self.bridge.close.call_count, 2)

    def test_body_failure_survives_pending_cleanup_and_does_not_run_pause_checkpoint(self):
        failed = ValueError('room failed')
        self.bridge.close.side_effect = [LobbyDetachPending('pending'), RuntimeError('cleanup failed')]
        checkpoint = Mock(side_effect=PlaybackStopped())
        with self.assertRaises(ValueError) as caught:
            with cli._room_connection(self.stopped, checkpoint=checkpoint):
                raise failed
        self.assertIs(caught.exception, failed)
        checkpoint.assert_not_called()

    def test_real_native_retirement_waits_past_first_timeout_for_one_callback(self):
        bridge = AdventureBridge(Mock())
        bridge.session = session = Mock()
        bridge._process_identity = (73, 100.0)
        bridge._retired_process_exited = Mock(return_value=False)
        release = Event()
        workers = []

        def detach(callback, cancellable):
            def complete():
                release.wait(2)
                callback(None, None)
            worker = Thread(target=complete, daemon=True)
            workers.append(worker)
            worker.start()

        session._impl.detach.side_effect = detach
        self.client.bridge = bridge
        checkpoint = Mock(side_effect=release.set)
        try:
            with patch('macroflow.execution.adventure_background_guard.BATTLE_DETACH_WAIT_SECONDS', .02):
                with cli._room_connection(self.stopped, checkpoint=checkpoint):
                    pass
            checkpoint.assert_called()
            self.assertIsNone(bridge._retiring_session)
            session._impl.detach.assert_called_once()
            session.detach.assert_not_called()
            self.close.assert_called_once_with()
            self.assertFalse(self.stopped.is_set())
        finally:
            release.set()
            for worker in workers:
                worker.join(2)

    def test_adventure_action_preserves_confirmed_battle_after_pending_detach(self):
        from macroflow.execution import ssjj_challenge_actions as challenge
        from macroflow.execution.player import MacroPlayer
        from macroflow.services.actions import action_defaults

        self.bridge.pid = 73
        self.bridge.create_adventure_room.return_value = SimpleNamespace(
            room_id='917', difficulty_id=3056, password_protected=True, multiple_id=1, camp=None)
        self.bridge.close.side_effect = [LobbyDetachPending('pending'), None]
        self.client.mutation_context = Mock(return_value='same account')
        player = MacroPlayer()
        player.wait_while_paused = Mock()
        player._log_event = Mock()
        process, lobby = Mock(pid=211), Mock(pid=73)
        action = {**action_defaults(challenge.CREATE_AND_JOIN_ROOM), 'channel': 'adventure',
                  'mode': '27', 'difficulty': 3056, 'room_password': 'sample'}
        with (patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli.psutil, 'Process', return_value=lobby),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, '_confirm_adventure_channel'),
              patch.object(cli, '_wait_for_new_battle', return_value=process)):
            challenge.run_challenge_action(player, action)
        confirmed = player._created_challenge_battle
        self.assertEqual((confirmed.room_id, confirmed.map_id, confirmed.adventure_difficulty),
                         ('917', 100028, (3056, 1)))
        self.assertIs(confirmed.process, process)
        self.assertIs(confirmed.lobby, lobby)
        self.bridge.create_adventure_room.assert_called_once()
        self.connect.assert_called_once_with(player.stop_event)
        self.close.assert_called_once_with()
        self.assertFalse(player.stop_event.is_set())
