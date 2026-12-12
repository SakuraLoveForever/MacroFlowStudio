"""A real typed cursor-unlock probe must yield the native IO controller."""
from threading import Event, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st

from macroflow.execution import autoroute_actions, zeustool_native_runner as native
from macroflow.execution.player.control import PlaybackStopped
from tools import ssjj_challenge_battle as challenge
from tools import ssjj_mojin_attack as attack


class _MemoryUnavailable(RuntimeError):
    pass


class _SnapshotChanged(RuntimeError):
    pass


class NativeCursorUnlockTests(unittest.TestCase):
    @settings(max_examples=100, deadline=None, derandomize=True)
    @example(unlocked=[True], failures=0, terminal='none')
    @example(unlocked=[False], failures=0, terminal='fatal')
    @given(unlocked=st.lists(st.booleans(), min_size=1, max_size=8),
           failures=st.integers(0, challenge.MEMORY_READ_ATTEMPTS - 1),
           terminal=st.sampled_from(['none', 'fatal', 'release']))
    def test_f58a1cfd_cursor_transitions_yield_without_spending_read_budget(self, unlocked, failures, terminal):
        # unittest setUp runs once, not once per generated draw.
        self.events.clear()
        self.channel.release.reset_mock()
        self.aim.reset_mock()
        self.session.active.side_effect = None
        self.player.stop_event.clear()
        self.session._nearby_read_failures = failures
        self.held_move = self.held_fire = True
        before = (self.session.map_id, self.session.shared, self.session.room, self.session.game,
                  self.session.process_input, self.runtime.normal_actions[:])
        releases, counter = 0, failures
        with patch.object(challenge, 'monotonic', return_value=100.0):
            for cursor in [*unlocked, False]:
                self.cursor = int(cursor)
                observed = self.session.nearby_frame(self.actor.position)
                if cursor:
                    releases += 1
                    self.assertIsNone(observed)
                else:
                    counter = 0
                    self.assertIs(observed.frame, self.frame)
                self.assertEqual(self.channel.release.call_count, releases)
                self.assertEqual(self.session._nearby_read_failures, counter)
            if terminal == 'fatal':
                failure = challenge.ChallengeStopped('same-room identity changed')
                self.session.active.side_effect = failure
                with self.assertRaises(challenge.ChallengeStopped) as caught:
                    self.session.nearby_frame(self.actor.position)
                self.assertIs(caught.exception, failure)
            elif terminal == 'release':
                self.cursor = 1
                failure = RuntimeError('release not confirmed')
                with patch.object(self.channel, 'release', side_effect=failure):
                    with self.assertRaises(RuntimeError) as caught:
                        self.session.nearby_frame(self.actor.position)
                self.assertIs(caught.exception, failure)
        self.assertEqual((self.session.map_id, self.session.shared, self.session.room, self.session.game,
                          self.session.process_input, self.runtime.normal_actions), before)
        self.aim.assert_not_called()
        self.sleep.assert_not_called()

    def setUp(self):
        self.cursor = 1
        self.events = []
        self.player = SimpleNamespace(paused=False, stop_event=Event(), _total_pause_seconds=0.,
            _pause_started_at=None, wait_while_paused=Mock(return_value=0.), _log_event=Mock(),
            _background_no_focus=False)
        self.actor = SimpleNamespace(position=(1., 0., 0.), client_time=1, dead=False)
        self.enemy = SimpleNamespace(identity=7, boss=False, feet=(20., 0., 0.))
        self.frame = (1, (1., 0., 0.), (0., 0.), (-.1, -.1), [self.enemy], self.actor.position)
        self.held_move = self.held_fire = True
        self.channel = Mock()
        def release():
            self.held_move = self.held_fire = False
            self.record('release')
        self.channel.release.side_effect = release
        self.session = object.__new__(challenge._BattleSession)
        self.session.map_id = 47
        self.session.shared, self.session.room, self.session.game, self.session.data = 1, 2, 3, 4
        self.session.reader = Mock()
        self.session.control = object()
        self.session.pve = SimpleNamespace(SnapshotChanged=_SnapshotChanged)
        self.session.transient_errors = (_MemoryUnavailable,)
        self.session._nearby_read_failures = 0
        self.session.background_only = True
        self.session.process_input = self.channel
        self.session.playback_player = self.player
        self.session.deadline = float('inf')
        self.session.active = Mock()
        self.session.player = Mock(return_value=self.actor)
        self.session._player_snapshot = Mock(return_value=self.actor)
        self.reads = 0
        def frame(*args, **kwargs):
            # Keep real aim_frame -> input_guard -> _input_guard_once, while
            # replacing only the native memory/frame acquisition boundary.
            self.reads += 1
            self.session.input_guard()
            return self.frame
        self.session._aim_frame_once = frame
        self.enterContext(patch.object(challenge, '_int', side_effect=lambda *args: self.cursor))
        self.f12 = self.enterContext(patch.object(challenge, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(attack, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(challenge, 'input_dispatcher', return_value=None))
        self.sleep = self.enterContext(patch.object(challenge, 'sleep',
            side_effect=AssertionError('probe must not wait')))
        self.driver = native.NativeBattleDriver(self.player, {})
        self.driver.session, self.driver.channel = self.session, self.channel
        self.driver._progress_errors = (_MemoryUnavailable,)
        self.driver.progress = SimpleNamespace(sample=Mock())
        self.runtime = native.NativeAutorouteRuntime(self.driver, map_ids=(47,))
        self.driver.runtime = self.runtime
        self.aim = self.enterContext(patch.object(challenge, '_aim', side_effect=lambda *args, **kwargs: self.record('attack')))

    def record(self, name):
        self.events.append((current_thread().name, name))

    def test_unlocked_probe_releases_input_and_returns_without_a_wait_or_attack(self):
        self.assertIsNone(self.session.nearby_frame(self.actor.position))
        self.assertEqual(self.reads, 1)
        self.channel.release.assert_called_once()
        self.assertFalse(self.held_move)
        self.assertFalse(self.held_fire)
        self.aim.assert_not_called()
        self.sleep.assert_not_called()

    def test_relocked_next_frame_immediately_resumes_native_enemy_probe_and_attack(self):
        self.runtime.started = True
        self.driver.combat_tick(self.runtime)
        self.aim.assert_not_called()
        self.cursor = 0
        self.driver.combat_tick(self.runtime)
        self.aim.assert_called_once()
        self.assertIs(self.aim.call_args.kwargs['initial_frame'], self.frame)
        self.assertEqual(self.reads, 2)
        self.assertFalse(self.runtime.stopped)
        self.assertIsNone(self.runtime.error)

    def test_controller_can_process_setup_commands_while_cursor_is_unlocked(self):
        self.runtime.started = True
        self.runtime.controller_tick()
        self.runtime.invoke('key_seq_add', ord('E'), 200)
        self.runtime.invoke('set_auto_attack', False)
        self.runtime.controller_tick()
        self.assertEqual(self.runtime.normal_actions, [(ord('E'), 200.)])
        self.assertFalse(self.runtime.auto_attack)
        self.assertEqual(self.reads, 2)
        self.aim.assert_not_called()
        self.assertIsNone(self.runtime.error)

    def test_real_prepare_adventure_finishes_on_one_io_owner_after_backpack_unlock(self):
        self.driver.open = Mock()
        self.driver.close = Mock()
        def backpack(slot):
            self.record('backpack')
            self.cursor = 1
            return slot
        def key(code, down):
            self.record('key')
            if code == ord('1') and down:
                self.cursor = 0
        self.channel.select_backpack.side_effect = backpack
        self.channel.key.side_effect = key
        self.channel.combat.side_effect = lambda **kwargs: self.record('manual-fire')
        def program(runtime):
            autoroute_actions.prepare_adventure(runtime, backpack=3, boost_keys='',
                boost_key_interval_ms=0, boost_loop_interval_seconds=0)
            runtime.shutdown()
        self.runtime.run(program)
        names = [name for thread, name in self.events]
        self.assertIn('backpack', names)
        self.assertIn('release', names)
        self.assertIn('attack', names)
        self.assertLess(names.index('release'), names.index('attack'))
        self.assertEqual({thread for thread, name in self.events}, {'native-autoroute-battle-io'})
        self.driver.close.assert_called_once()
        self.assertIsNone(self.runtime.error)
        self.assertEqual(self.runtime.normal_actions, [])

    def test_unlocked_death_escapes_as_actor_dead_instead_of_becoming_no_enemy(self):
        self.session.player.side_effect = challenge._ChallengeActorDead('dead')
        with self.assertRaises(challenge.RouteActorDead):
            self.session.nearby_frame(self.actor.position)
        self.channel.release.assert_not_called()

    def test_settlement_map_process_room_and_stop_errors_keep_their_original_identity(self):
        for failure in (challenge.ChallengeBattleSettled('same-room settlement'),
                        challenge.ChallengeStopped('map changed'), challenge.ChallengeStopped('process changed'),
                        challenge.ChallengeStopped('room changed'), PlaybackStopped(), RuntimeError('other failure')):
            with self.subTest(failure=type(failure).__name__):
                self.session.active.side_effect = failure
                with self.assertRaises(type(failure)) as caught:
                    self.session.nearby_frame(self.actor.position)
                self.assertIs(caught.exception, failure)
        self.channel.release.assert_not_called()

    def test_f12_and_player_stop_still_leave_the_probe_immediately(self):
        self.f12.return_value = True
        with self.assertRaises(PlaybackStopped):
            self.session.nearby_frame(self.actor.position)
        self.f12.return_value = False
        self.player.stop_event.set()
        with self.assertRaises(PlaybackStopped):
            self.session.nearby_frame(self.actor.position)
        self.channel.release.assert_not_called()

    def test_release_failure_is_not_silenced_as_a_cursor_transition(self):
        self.channel.release.side_effect = RuntimeError('release not confirmed')
        with self.assertRaisesRegex(RuntimeError, 'release not confirmed'):
            self.session.nearby_frame(self.actor.position)

    def test_cursor_unlock_is_not_counted_as_a_transient_memory_read_failure(self):
        self.session._nearby_read_failures = challenge.MEMORY_READ_ATTEMPTS - 1
        for _ in range(3):
            self.assertIsNone(self.session.nearby_frame(self.actor.position))
        self.cursor = 0
        self.assertIsNotNone(self.session.nearby_frame(self.actor.position))
        self.assertEqual(self.session._nearby_read_failures, 0)
