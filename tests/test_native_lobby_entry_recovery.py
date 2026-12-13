"""Offline room-entry state tests; no game, network or input is opened."""
from contextlib import ExitStack
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution import ssjj_challenge_actions as rooms, ssjj_input_hooks
from macroflow.execution.player.control import PlaybackStopped


class NativeLobbyEntryRecoveryTests(TestCase):
    def fixture(self, pids):
        player = SimpleNamespace(stop_event=Event(), wait_while_paused=Mock(),
            _stop_mojin_aim=Mock(), _log_event=Mock(), _created_challenge_battle=None)
        player.stop_event.wait = Mock(return_value=False)
        room = dict(channel='adventure', mode='1', difficulty=1016,
                    multiple_id=101601, camp=1, room_password='')
        process = object()
        receipt = SimpleNamespace(map_id=100001, adventure_difficulty=(1016, 101601),
                                  process=process, room_id='fixture')
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(runner, 'load_native_program',
            return_value=({'map_ids': (100001,)}, Mock())))
        stack.enter_context(patch.object(ssjj_input_hooks, 'battle_pids', side_effect=pids))
        stack.enter_context(patch('macroflow.execution.adventure_battle_exit.initialized_battle_launch', return_value=True))
        create = stack.enter_context(patch.object(rooms, 'run_challenge_action',
            side_effect=lambda *args: setattr(player, '_created_challenge_battle', receipt)))
        bind = stack.enter_context(patch.object(runner, 'NativeBattleDriver'))
        runtime = stack.enter_context(patch.object(runner, 'NativeAutorouteRuntime'))
        runtime.return_value.run.return_value = 'finished'
        return player, room, receipt, create, bind, runtime

    def test_unknown_pid_does_not_consume_entry_and_lobby_retries_create(self):
        player, room, receipt, create, bind, runtime = self.fixture([[211], []])
        def create_after_wait(*args):
            self.assertEqual(player.stop_event.wait.call_count, 1)
            bind.assert_not_called()
            player._created_challenge_battle = receipt
        create.side_effect = create_after_wait
        self.assertEqual(runner.run_native_autoroute('fixture', player, room=room), 'finished')
        create.assert_called_once_with(player, {**room, 'type': rooms.CREATE_AND_JOIN_ROOM})
        bind.assert_called_once()
        self.assertTrue(any('未确认的战斗端' in c.args[0] for c in player._log_event.call_args_list))

    def test_unknown_pid_wait_can_be_stopped_without_starting_runtime(self):
        player, room, _, create, bind, runtime = self.fixture([[211]])
        player.stop_event.wait.return_value = True
        with self.assertRaises(PlaybackStopped):
            runner.run_native_autoroute('fixture', player, room=room)
        create.assert_not_called()
        bind.assert_not_called()
        runtime.assert_not_called()

    def test_ambiguous_create_is_not_repeated_and_never_launches_without_receipt(self):
        player, room, _, create, bind, runtime = self.fixture([[]])
        create.side_effect = RuntimeError('ambiguous send')
        player.stop_event.wait.side_effect = [False, True]
        with self.assertRaises(PlaybackStopped):
            runner.run_native_autoroute('fixture', player, room=room)
        create.assert_called_once()
        bind.assert_not_called()
        runtime.assert_not_called()
        self.assertTrue(any('建房请求已尝试' in c.args[0] for c in player._log_event.call_args_list))

    def test_proven_unsent_adventure_rechecks_then_creates_once(self):
        from macroflow.execution.adventure_bridge import NativeSendNotSent
        player, room, receipt, create, bind, runtime = self.fixture([[], []])
        def attempt(*args):
            if create.call_count == 1:
                raise NativeSendNotSent('not posted')
            self.assertEqual(player.stop_event.wait.call_count, 1)
            bind.assert_not_called()
            player._created_challenge_battle = receipt
        create.side_effect = attempt
        self.assertEqual(runner.run_native_autoroute('fixture', player, room=room), 'finished')
        self.assertEqual(create.call_count, 2)
        bind.assert_called_once()

    def test_proven_unsent_adventure_wait_can_be_stopped(self):
        from macroflow.execution.adventure_bridge import NativeSendNotSent
        player, room, _, create, bind, runtime = self.fixture([[]])
        create.side_effect = NativeSendNotSent('not posted')
        player.stop_event.wait.return_value = True
        with self.assertRaises(PlaybackStopped):
            runner.run_native_autoroute('fixture', player, room=room)
        create.assert_called_once()
        bind.assert_not_called()
        runtime.assert_not_called()

    def test_proven_unsent_rechecks_new_unowned_battle_before_retry(self):
        from macroflow.execution.adventure_bridge import NativeSendNotSent
        player, room, _, create, bind, runtime = self.fixture([[], [211]])
        create.side_effect = NativeSendNotSent('not posted')
        player.stop_event.wait.side_effect = [False, True]
        with self.assertRaises(PlaybackStopped):
            runner.run_native_autoroute('fixture', player, room=room)
        create.assert_called_once()
        bind.assert_not_called()
        runtime.assert_not_called()
        self.assertTrue(any('未确认的战斗端' in c.args[0] for c in player._log_event.call_args_list))

    def test_untyped_interruption_never_retries_create(self):
        player, room, _, create, bind, runtime = self.fixture([[]])
        create.side_effect = InterruptedError('interrupted without delivery evidence')
        player.stop_event.wait.side_effect = [False, True]
        with self.assertRaises(PlaybackStopped):
            runner.run_native_autoroute('fixture', player, room=room)
        create.assert_called_once()
        bind.assert_not_called()
        runtime.assert_not_called()

    def test_create_return_without_receipt_does_not_start_runtime(self):
        player, room, _, create, bind, runtime = self.fixture([[]])
        create.side_effect = None
        player.stop_event.wait.return_value = True
        with self.assertRaises(PlaybackStopped):
            runner.run_native_autoroute('fixture', player, room=room)
        create.assert_called_once()
        bind.assert_not_called()
        runtime.assert_not_called()

    def test_matching_owned_battle_can_be_reused(self):
        player, room, receipt, create, bind, runtime = self.fixture([[211]])
        player._created_challenge_battle = receipt
        self.assertEqual(runner.run_native_autoroute('fixture', player, room=room), 'finished')
        create.assert_not_called()
        bind.assert_called_once()

    def test_mismatched_battle_does_not_start_or_create(self):
        player, room, receipt, create, bind, runtime = self.fixture([[211]])
        receipt.adventure_difficulty = (1016, 2)
        player._created_challenge_battle = receipt
        player.stop_event.wait.return_value = True
        with self.assertRaises(PlaybackStopped):
            runner.run_native_autoroute('fixture', player, room=room)
        create.assert_not_called()
        bind.assert_not_called()
        runtime.assert_not_called()
