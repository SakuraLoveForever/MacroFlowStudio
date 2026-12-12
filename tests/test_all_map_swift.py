"""Shared complete-turn and direct enemy-frame handoff contracts."""
from threading import Event
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from time import monotonic as wall_time

from tools import ssjj_challenge_battle as battle_tools
from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution import ssjj_rift_navigation as rift
from macroflow.execution import ssjj_rift_input as native
from macroflow.execution import ssjj_challenge_course as course
from macroflow.execution.python_script import ScriptContext
from tests.test_ssjj_route_precision import Movement, state


class SnapshotChanged(RuntimeError):
    pass


def enemy(identity=1, feet=(0, 100, 0), *, boss=False):
    return SimpleNamespace(identity=identity, feet=feet, center=feet, boss=boss)


def combat_frame(tick, *targets, angles=(0, 0), position=(0, 0, 0)):
    return tick, (0, 0, 0), angles, (-.12, -.12), list(targets), position


class AllMapSwiftAimTests(TestCase):
    def setUp(self):
        self.clock = 0.
        self.current_tick = None
        self.events = []
        self.session = SimpleNamespace(playback_player=None, deadline=10,
                                       reader=SimpleNamespace(), map_room=(47, 1, 2, 3, 4),
                                       pve=SimpleNamespace(SnapshotChanged=SnapshotChanged),
                                       input_guard=Mock(), has_focus=Mock(return_value=True))
        self.enterContext(patch.object(battle_tools, 'monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch.object(battle_tools, 'sleep', side_effect=self.advance))
        self.enterContext(patch.object(battle_tools, 'desktop_key_down', return_value=False))
        self.enterContext(patch('tools.ssjj_mojin_attack.desktop_key_down', return_value=False))
        self.enterContext(patch('tools.ssjj_mojin_attack.input_dispatcher', return_value=None))
        self.enterContext(patch.object(battle_tools, 'send_button', side_effect=self.record('fire')))
        self.enterContext(patch.object(battle_tools, 'send_move_relative', side_effect=self.record('turn')))
        self.enterContext(patch.object(battle_tools, 'send_key', side_effect=self.record('key')))

    def advance(self, seconds):
        self.clock += seconds

    def record(self, kind):
        return lambda *args: self.events.append((self.current_tick, self.clock, kind, *args))

    def samples(self, values):
        source = iter(values)

        def read(*_args, **_options):
            result = next(source)
            if isinstance(result, Exception):
                raise result
            self.current_tick = result[0]
            return result

        self.session.aim_frame = Mock(side_effect=read)

    def test_detected_frame_turns_immediately_without_an_extra_sample(self):
        target = enemy()
        first = combat_frame(10, target)
        self.current_tick = 10
        self.samples([combat_frame(20, target, angles=(90, 0)), combat_frame(30)])
        battle_tools._aim(self.session, engage_distance=300, aim_distance=8000, initial_frame=first)
        self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.events],
                         [(10, 'turn', -750, 0), (20, 'fire', 'left', True), (30, 'fire', 'left', False)])
        self.assertEqual(self.events[0][1], 0)

    def test_checkpoint_reset_discards_detected_enemy_frame(self):
        self.current_tick = 10
        self.samples([combat_frame(20)])
        self.session.playback_player = SimpleNamespace(_trace=Mock(), stop_event=Event())
        with patch.object(battle_tools, '_session_checkpoint', return_value=True):
            battle_tools._aim(self.session, engage_distance=300, aim_distance=8000,
                              initial_frame=combat_frame(10, enemy()))
        self.assertEqual(self.events, [])

    def test_real_pause_keeps_os_or_applied_native_turn_and_drops_only_cancelled_native_turn(self):
        for private, cancelled in ((False, False), (True, False), (True, True)):
            with self.subTest(private=private, cancelled=cancelled):
                self.events.clear()
                self.clock = 0.
                self.session.reader = SimpleNamespace()
                vars(self.session).pop('process_input', None)
                paused = False
                player = SimpleNamespace(paused=False, stop_event=Event(), _trace=Mock(),
                                         _poll_guards=Mock(return_value=False), _settle_after_guard=Mock(),
                                         _between_actions=Mock())

                def wait():
                    if player.paused:
                        self.clock += 1.2
                        player.paused = False
                        return True
                    return False

                def turn(*movement):
                    nonlocal paused
                    self.record('turn')(*movement)
                    if private:
                        channel.turn_cancelled = False
                    if not paused:
                        paused = player.paused = True
                    return True

                player.wait_while_paused = wait
                self.session.playback_player = player
                if private:
                    channel = self.session.process_input = Mock(turn_cancelled=False, turn=Mock(side_effect=turn))
                    channel.release.side_effect = lambda: setattr(channel, 'turn_cancelled', cancelled)
                self.samples([combat_frame(1, enemy()), combat_frame(1, enemy()), combat_frame(2, enemy()),
                              combat_frame(3, enemy(), angles=(90, 0)), combat_frame(4)])
                with patch.object(battle_tools, 'send_move_relative', side_effect=turn):
                    result = battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
                self.assertEqual(result['turn_requests'], 2 if cancelled else 1)
                self.assertEqual(result['turns_observed'], 1)
                self.assertFalse(any(tick in (1, 2) and kind == 'fire' for tick, _, kind, *_ in self.events))

    def test_menu_discards_cached_enemy_and_rejects_a_repeated_old_tick(self):
        self.current_tick = 1
        self.samples([combat_frame(1, enemy(feet=(100, 0, 0))), combat_frame(2)])
        self.session.input_guard.side_effect = [battle_tools._CursorUnlocked('menu'), *([None] * 8)]
        battle_tools._aim(self.session, engage_distance=300, aim_distance=8000,
                          initial_frame=combat_frame(1, enemy(feet=(100, 0, 0))))
        self.assertEqual(self.events, [])
        self.assertEqual(self.session.aim_frame.call_count, 2)

    def test_menu_preserves_issued_turn_until_feedback_or_confirmed_native_cancellation(self):
        for private, cancelled in ((False, False), (True, False), (True, True)):
            with self.subTest(private=private, cancelled=cancelled):
                self.events.clear()
                self.clock = 0.
                self.session.reader = SimpleNamespace()
                vars(self.session).pop('process_input', None)
                unlocked = False

                def guard():
                    nonlocal unlocked
                    if not unlocked and any(event[2] == 'turn' for event in self.events):
                        self.clock += 1.2
                        unlocked = True
                        raise battle_tools._CursorUnlocked('menu')

                self.session.input_guard.side_effect = guard
                if private:
                    channel = self.session.process_input = Mock(turn_cancelled=False)
                    channel.turn.side_effect = self.record('turn')
                    channel.release.side_effect = lambda: setattr(channel, 'turn_cancelled', cancelled)
                    channel.combat.side_effect = lambda **options: (
                        self.record('fire')('left', options['fire']) or True)
                second = enemy(2, (100, 0, 0))
                dead_first = SimpleNamespace(identity=1, boss=False, dead=True)
                self.samples([combat_frame(1, enemy()), combat_frame(1, dead_first, second), combat_frame(2, dead_first, second),
                              combat_frame(3, dead_first, second, angles=(0 if cancelled else 90, 0)),
                              combat_frame(4, dead_first, second), combat_frame(5)])
                with patch.object(battle_tools, 'Thread'):
                    result = battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
                self.assertEqual(result['turn_requests'], 1 if cancelled else 2)
                shots = [event[0] for event in self.events if event[2:] == ('fire', 'left', True)]
                self.assertEqual(shots[0], 2 if cancelled else 4)
                self.assertTrue(unlocked)

    def test_empty_native_applied_turn_waits_for_actual_angle_instead_of_returning_to_navigation(self):
        channel = self.session.process_input = Mock(turn_cancelled=False)
        channel.turn.side_effect = self.record('turn')
        self.samples([combat_frame(1, enemy()), *[combat_frame(tick) for tick in range(2, 70)],
                      combat_frame(70, angles=(90, 0))])
        with patch.object(battle_tools, 'sleep', side_effect=lambda _seconds: self.advance(.02)):
            result = battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
        self.assertEqual(self.current_tick, 70)
        self.assertEqual(result['turn_requests'], 1)
        self.assertEqual(result['turns_observed'], 1)
        channel.combat.assert_not_called()

    def test_empty_native_cancelled_turn_can_return_after_a_fresh_clear_frame(self):
        channel = self.session.process_input = Mock(turn_cancelled=False)
        channel.turn.side_effect = self.record('turn')
        channel.release.side_effect = lambda: setattr(channel, 'turn_cancelled', True)
        self.samples([combat_frame(1, enemy()), *[combat_frame(tick) for tick in range(2, 32)]])
        result = battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
        self.assertLess(self.current_tick, 31)
        self.assertEqual(result['turns_observed'], 0)

    def test_station_and_map_goal_changes_wait_for_feedback_before_real_navigation_reentry(self):
        for private in (False, True):
            for transition in ('displaced', 'map_goal'):
                with self.subTest(private=private, transition=transition):
                    self.clock = 0.
                    self.session.reader = SimpleNamespace()
                    self.current_tick = None
                    self.events.clear()
                    vars(self.session).pop('process_input', None)
                    if private:
                        channel = self.session.process_input = Mock(turn_cancelled=False)
                        channel.turn.side_effect = lambda *args: self.record('turn')(*args) or True
                    goal = (0, 0, 0)
                    position = (100, 0, 0) if transition == 'displaced' else goal
                    actor = lambda point: SimpleNamespace(position=point, on_ground=True)
                    frames = [(*combat_frame(1, enemy())[:5], actor(goal)),
                              (*combat_frame(2, enemy(2, (100, 0, 0)))[:5], actor(position)),
                              (*combat_frame(3, enemy(2, (100, 0, 0)), angles=(90, 0))[:5], actor(position))]
                    self.samples(frames)
                    self.session.deadline = 10
                    self.session.map_room = 47
                    battle = battle_tools.ChallengeBattle()
                    battle._session = self.session
                    entered = []

                    def route(*_args, **_options):
                        entered.append(self.current_tick)
                        if len(entered) > 1:
                            raise battle_tools.ChallengeBattleSettled('done')
                        return [{'target': goal, 'points': [goal]}]

                    map_route = Mock()
                    map_route.pending.side_effect = lambda: self.current_tick is not None and self.current_tick >= 2
                    with (patch.object(battle, '_active_session', return_value=self.session),
                          patch.object(battle, '_run_route', side_effect=route),
                          patch.object(battle, '_prepare'),
                          patch.object(battle, '_wait_for_navigation_pose', return_value=(actor(goal), False)),
                          patch.object(battle, '_route_map_scope', return_value=nullcontext(map_route)),
                          self.assertRaises(battle_tools.ChallengeBattleSettled)):
                        battle.navigate_and_fight([goal], allow_map_target=transition == 'map_goal')
                    self.assertEqual(entered, [None, 3])
                    self.assertEqual(len([event for event in self.events if event[2] == 'turn']), 1)
                    self.assertFalse(any(event[2:] == ('fire', 'left', True) for event in self.events))

    def test_unconfirmed_timeout_never_retries_or_fires_for_old_new_or_moved_targets(self):
        for private in (False, True):
            for scenario in ('old', 'new', 'moved', 'empty_then_new', 'partial_new', 'partial_moved', 'handoff'):
                with self.subTest(private=private, scenario=scenario):
                    self.clock = 0.
                    self.session.reader = SimpleNamespace()
                    self.events.clear()
                    vars(self.session).pop('process_input', None)
                    if private:
                        channel = self.session.process_input = Mock(turn_cancelled=False)
                        channel.turn.side_effect = lambda *args: self.record('turn')(*args) or True
                        channel.combat.side_effect = lambda **options: self.record('fire')('left', options['fire']) or True
                    old = enemy()
                    dead_old = SimpleNamespace(identity=1, boss=False, dead=True)
                    changed = enemy(1 if scenario in ('moved', 'partial_moved') else 2,
                                    (100, 100, 0) if scenario.startswith('partial_') else (100, 0, 0))
                    frames = [combat_frame(1, old)]
                    for tick in range(2, 80):
                        targets = (() if scenario == 'empty_then_new' and tick < 30 else
                                   (dead_old, changed) if scenario in ('new', 'empty_then_new', 'partial_new') else
                                   (changed,) if scenario in ('moved', 'partial_moved') else (old,))
                        frames.append(combat_frame(tick, *targets,
                                                   angles=(45, 0) if scenario.startswith('partial_') else (0, 0)))
                    self.samples(frames)
                    check = (lambda: self.clock > .01) if scenario == 'handoff' else None
                    with (patch.object(battle_tools, 'Thread'),
                          patch.object(battle_tools, 'sleep', side_effect=lambda _seconds: self.advance(.02)),
                          self.assertRaisesRegex(RuntimeError, '未确认.*转向')):
                        battle_tools._aim(self.session, engage_distance=300, aim_distance=8000, checkpoint=check)
                    self.assertEqual([event[3:] for event in self.events if event[2] == 'turn'], [(-750, 0)])
                    self.assertFalse(any(event[2:] == ('fire', 'left', True) for event in self.events))

    def test_native_exact_unconsumed_cancellation_can_release_late_aligned_target(self):
        channel = self.session.process_input = Mock(turn_cancelled=False)
        channel.turn.side_effect = lambda *args: self.record('turn')(*args) or True
        channel.release.side_effect = lambda: setattr(channel, 'turn_cancelled', True)
        channel.combat.side_effect = lambda **options: self.record('fire')('left', options['fire']) or True
        dead_first = SimpleNamespace(identity=1, boss=False, dead=True)
        self.samples([combat_frame(1, enemy()), *[combat_frame(tick, dead_first, enemy(2, (100, 0, 0))) for tick in range(2, 31)],
                      combat_frame(31)])
        with patch.object(battle_tools, 'sleep', side_effect=lambda _seconds: self.advance(.02)):
            battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
        channel.release.assert_called()
        self.assertTrue(channel.turn_cancelled)
        self.assertTrue(any(event[2:] == ('fire', 'left', True) for event in self.events))

    def test_real_pause_over_one_second_discards_cached_enemy_for_os_and_native(self):
        for private in (False, True):
            with self.subTest(private=private):
                self.clock = 0.
                self.session.reader = SimpleNamespace()
                self.events.clear()
                player = SimpleNamespace(paused=True, stop_event=Event(), _trace=Mock(),
                                         _poll_guards=Mock(return_value=False), _settle_after_guard=Mock(),
                                         _between_actions=Mock())

                def wait():
                    if player.paused:
                        self.clock += 1.2
                        player.paused = False
                        return True
                    return False

                player.wait_while_paused = wait
                self.session.playback_player = player
                if private:
                    self.session.process_input = Mock()
                self.samples([combat_frame(10, enemy(feet=(100, 0, 0))), combat_frame(20)])
                battle_tools._aim(self.session, engage_distance=300, aim_distance=8000,
                                  initial_frame=combat_frame(10, enemy(feet=(100, 0, 0))))
                self.assertEqual(self.events, [])
                if private:
                    self.session.process_input.combat.assert_not_called()
                    self.session.process_input.turn.assert_not_called()
                self.assertGreaterEqual(self.clock, 1.2)
                self.assertEqual(self.session.aim_frame.call_count, 2)

    def test_retry_uses_complete_remaining_angle_and_first_fire_waits_for_feedback(self):
        target = enemy()
        self.samples([*[combat_frame(tick, target) for tick in range(1, 8)],
                      combat_frame(8, target, angles=(90, 0)), combat_frame(9)])
        with patch.object(battle_tools, 'sleep', side_effect=lambda _seconds: self.advance(.2)):
            battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
        turns = [item[3:] for item in self.events if item[2] == 'turn']
        self.assertTrue(turns)
        self.assertTrue(all(turn == (-750, 0) for turn in turns), turns)
        self.assertEqual([item[0] for item in self.events if item[2:] == ('fire', 'left', True)], [8])

    def test_complete_wrapped_turn_waits_for_the_late_second_axis(self):
        target = enemy(feet=(0, -100, -100))
        self.samples([combat_frame(1, target, angles=(170, 0)),
                      *[combat_frame(tick, target, angles=(170, -45)) for tick in range(2, 9)],
                      combat_frame(9, target, angles=(270, -45)), combat_frame(10)])
        with patch.object(battle_tools, 'sleep', side_effect=lambda _seconds: self.advance(.1)):
            battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
        self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.events],
                         [(1, 'turn', -833, 375), (9, 'fire', 'left', True), (10, 'fire', 'left', False)])

    def test_torn_and_duplicate_target_change_never_forgets_the_queued_turn(self):
        first, second = enemy(), enemy(2, (100, 0, 0))
        dead_first = SimpleNamespace(identity=first.identity, boss=False, dead=True)
        self.samples([combat_frame(1, first), SnapshotChanged(), combat_frame(1, dead_first, second),
                      combat_frame(2, dead_first, second), combat_frame(3),
                      combat_frame(4, dead_first, second, angles=(90, 0)), combat_frame(5, dead_first, second), combat_frame(6)])
        battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)
        self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.events],
                         [(1, 'turn', -750, 0), (4, 'turn', 750, 0),
                          (5, 'fire', 'left', True), (6, 'fire', 'left', False)])

    def test_navigation_yield_keeps_queued_turn_until_feedback(self):
        target = enemy()
        self.samples([combat_frame(1, target), combat_frame(2, target), combat_frame(3, target, angles=(90, 0))])
        checks = Mock(side_effect=(False, True, True))
        result = battle_tools._aim(self.session, engage_distance=300, aim_distance=8000, checkpoint=checks)
        self.assertTrue(result['navigation_handoff'])
        self.assertEqual([item[2:] for item in self.events], [('turn', -750, 0)])

    def test_os_pause_releases_fire_while_the_next_memory_read_is_blocked(self):
        released = Event()
        self.session.playback_player = SimpleNamespace(paused=False, stop_event=Event(), _trace=Mock())
        calls = 0

        def read(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return combat_frame(1, enemy(feet=(100, 0, 0)))
            self.session.playback_player.paused = True
            self.assertTrue(released.wait(.12), 'Pause waited for a blocked sample or the 180ms lease')
            raise RuntimeError('sample ended')

        def button(_name, down):
            if not down:
                released.set()

        self.session.aim_frame = Mock(side_effect=read)
        with (patch.object(battle_tools, 'send_button', side_effect=button),
              patch.object(battle_tools, '_session_checkpoint', return_value=False),
              patch.object(battle_tools, 'monotonic', side_effect=wall_time)):
            self.session.deadline = wall_time() + 2
            with self.assertRaisesRegex(RuntimeError, 'sample ended'):
                battle_tools._aim(self.session, engage_distance=300, aim_distance=8000)

    def test_rift_enables_the_same_native_owner_before_calibration(self):
        player = Mock(paused=False, stop_event=Event())
        process = Mock(is_running=Mock(return_value=True))
        reader = Mock()
        context = native._ProcessRoute(player, reader, 121001, process, Mock(return_value=True), Mock())
        exports = context._exports = Mock()
        for name, reply in (('enable_combat', {'enabled': True}), ('release_combat_input', {'released': True}),
                            ('release_user_keys', {'released': True}), ('dispose', {'disposed': True, 'disarmed': True})):
            getattr(exports, name).return_value = reply

        def bind(owner, bound_reader, map_id, bound_player, deadline):
            self.assertIs(owner, context)
            self.assertIs(bound_reader, reader)
            self.assertTrue(context.combat_enabled)
            self.assertFalse(hasattr(context, '_route_pitch_sensitivity'))
            exports.enable_combat.assert_called_once_with()
            return Mock(fight=Mock(return_value=False))

        with (patch.object(rift, '_NavmeshWorker'), patch.object(rift, '_RiftCombat', side_effect=bind),
              patch.object(rift, 'navigate', return_value={'won': True}),
              patch.object(rift.shutil, 'which', return_value='node'),
              patch('pathlib.Path.is_file', return_value=True)):
            rift._drive_rift(player, reader, 121001, 10, lambda: 10, None, Mock(),
                             context_factory=lambda *_args: context)
        self.assertTrue(context._closed)

    def test_borrowed_session_keeps_every_map_dynamic_and_opens_no_second_owner(self):
        memory = SimpleNamespace(__name__='memory', GameUnavailable=RuntimeError, SnapshotChanged=SnapshotChanged,
                                 SSJJReader=Mock())
        reader = Mock()
        for map_id in (47, 100001, 62, 121001, 109000):
            for private in (False, True):
                with self.subTest(map_id=map_id, private=private):
                    context = object.__new__(native._ProcessRoute if private else navigation.RouteContext)
                    session = SimpleNamespace(active=Mock(), map_room=('same', map_id))
                    with (patch.object(battle_tools, 'import_plugin', return_value=memory),
                          patch.object(battle_tools, 'import_module') as module,
                          patch.object(battle_tools, '_BattleSession', return_value=session) as bind):
                        bound = battle_tools.bind_route_combat(reader, context, map_id, deadline=10)
                    bind.assert_called_once_with(reader, module.return_value, player=None, map_id=map_id,
                                                  transient_errors=(RuntimeError, SnapshotChanged))
                    self.assertEqual(bound.combat_room, ('same', map_id))
                    self.assertEqual('process_input' in vars(bound), private)
                    if private:
                        self.assertIs(bound.process_input, context)
        memory.SSJJReader.assert_not_called()

    def test_external_navigation_check_runs_during_combat_and_unwinds_input(self):
        target = enemy(feet=(100, 0, 0))
        self.current_tick = 10
        self.samples([combat_frame(20, target)])
        checks = Mock(side_effect=(None, RuntimeError('Rift result changed')))
        with self.assertRaisesRegex(RuntimeError, 'Rift result changed'):
            battle_tools._aim(self.session, engage_distance=300, aim_distance=8000,
                              initial_frame=combat_frame(10, target), checkpoint=checks)
        self.assertEqual([item[2:] for item in self.events], [('fire', 'left', True), ('fire', 'left', False)])

    def test_route_adapter_preserves_unfinished_indices_and_borrowed_owner(self):
        route = navigation.Route(100001, [(0, 0, 0), (100, 0, 0), (200, 0, 0)])
        context = Mock()
        self.session.reader = Mock()
        self.session.player = Mock(return_value=SimpleNamespace(position=(0, 0, 0)))
        detected = battle_tools.CombatObservation(combat_frame(10, enemy()), 0.)
        self.session.nearby_frame = Mock(side_effect=(None, None, detected, None, None))
        arrived = SimpleNamespace(position=(200, 0, 0), on_ground=True)
        walks = []

        def follow(owner, original, *, start_index, on_progress, full_turns, **kwargs):
            self.assertIs(owner, context)
            self.assertIs(original, route)
            self.assertTrue(full_turns)
            walks.append(start_index)
            if len(walks) == 1:
                on_progress(SimpleNamespace(position=(0, 0, 0)), 0)
                try:
                    on_progress(SimpleNamespace(position=(100, 0, 0)), 2)
                finally:
                    context.release()
            on_progress(arrived, 2)
            return arrived

        with (patch.object(navigation, 'follow_route', side_effect=follow),
              patch.object(battle_tools, '_aim', return_value={'navigation_handoff': False}) as aim):
            self.assertIs(battle_tools.follow_combat_route(context, route, session=self.session), arrived)
        self.assertEqual(walks, [0, 2])
        aim.assert_called_once_with(self.session, target_point='feet', engage_distance=300, aim_distance=8000,
                                    initial_frame=detected.frame, initial_sampled_at=0., checkpoint=None)
        context.close.assert_not_called()

    def test_python_navigation_can_disable_route_combat_independently_of_goal(self):
        context = object.__new__(ScriptContext)
        context.action = Mock()
        context.navigate(1, 2, 3, map_id=100001, attack_on_route=False)
        self.assertFalse(context.action.call_args.kwargs['attack_on_route'])
        self.assertNotIn('attack_at_goal', context.action.call_args.kwargs)
        context.navigate_mojin(1, 2, 3, attack_on_route=False, attack_at_goal=False)
        self.assertFalse(context.action.call_args.kwargs['attack_at_goal'])
        self.assertFalse(context.action.call_args.kwargs['attack_on_route'])

    def test_rift_borrows_one_owner_and_yields_when_exit_opens_during_combat(self):
        context, reader, player = Mock(), Mock(), Mock()
        reader.read_rift_exits.side_effect = [(121001, ()), (121001, ()), (121001, ((100, 0, 0),))]
        self.session.player = Mock(return_value=SimpleNamespace(on_ground=True, position=(0, 0, 0)))
        detected = battle_tools.CombatObservation(combat_frame(10, enemy(feet=(100, 0, 0))), 0.)
        self.session.nearby_frame = Mock(return_value=detected)
        with (patch.object(battle_tools, 'bind_route_combat', return_value=self.session) as bind,
              patch.object(rift, '_check_result'), patch.object(rift, 'read_battle_state', return_value=(900, 2)),
              patch.object(rift.time, 'monotonic', side_effect=lambda: self.clock)):
            combat = rift._RiftCombat(context, reader, 121001, player, 10)
            self.assertTrue(combat.fight(10))
        bind.assert_called_once_with(reader, context, 121001, player=player, deadline=10)
        self.assertEqual([item[2:] for item in self.events], [('fire', 'left', True), ('fire', 'left', False)])
        context.close.assert_not_called()

    def test_rift_challenge_settlement_requires_its_own_server_result(self):
        context, reader = Mock(), Mock()
        reader.read_rift_exits.return_value = (121001, ())
        self.session.player = Mock(return_value=SimpleNamespace(on_ground=True, position=(0, 0, 0)))
        self.session.nearby_frame = Mock(side_effect=battle_tools.ChallengeBattleSettled('challenge settled'))
        with (patch.object(battle_tools, 'bind_route_combat', return_value=self.session),
              patch.object(rift, '_check_result', return_value=True),
              patch.object(rift, 'read_battle_state', return_value=(900, 2)),
              patch.object(rift.time, 'monotonic', return_value=0)):
            combat = rift._RiftCombat(context, reader, 121001, Mock(), 10)
            with self.assertRaisesRegex(RuntimeError, '服务器胜利'):
                combat.fight(10)

    def test_rift_server_victory_before_binding_does_not_open_combat_memory(self):
        with (patch.object(battle_tools, 'bind_route_combat') as bind,
              patch.object(rift, '_check_result', side_effect=rift._Victory)):
            with self.assertRaises(rift._Victory):
                rift._RiftCombat(Mock(), Mock(), 121001, Mock(), 10)
        bind.assert_not_called()

    def test_rift_dead_actor_during_departure_wait_keeps_existing_result_wait(self):
        reader = Mock()
        reader.read_rift_exits.return_value = (121001, ())
        self.session.player = Mock(side_effect=rift.RouteActorDead('dead while waiting'))
        with (patch.object(battle_tools, 'bind_route_combat', return_value=self.session),
              patch.object(rift, '_check_result', return_value=True),
              patch.object(rift, 'read_battle_state', return_value=(900, 2))):
            combat = rift._RiftCombat(Mock(), reader, 121001, Mock(), 10)
            self.assertFalse(combat.fight(10))

    def test_course_ground_combat_resumes_required_points_in_order(self):
        start = SimpleNamespace(position=(0, 0, 0), on_ground=True)
        arrived = SimpleNamespace(position=(200, 0, 0), on_ground=True)
        self.session.reader = Mock()
        self.session.player = Mock(return_value=start)
        self.session.map_room = ('battle', 62)
        detected = battle_tools.CombatObservation(combat_frame(10, enemy()), 0.)
        self.session.nearby_frame = Mock(side_effect=(None, detected, None, None))
        battle = Mock()
        battle._active_session.return_value = self.session
        battle._wait_for_route_ready.return_value = start
        runner = course.CourseRunner(Mock(), battle, {'map_id': 62})
        runner._check = Mock()
        original = []
        indices = []

        def follow(context, route, *, start_index, on_progress, **options):
            original.append(route.points)
            indices.append(start_index)
            if len(indices) == 1:
                on_progress(SimpleNamespace(position=(100, 0, 0), on_ground=True), 1)
            on_progress(arrived, 3)
            return arrived

        with (patch.object(course, 'navigation_query', return_value=nullcontext(Mock())),
              patch.object(course, '_route_input', return_value=nullcontext(Mock())),
              patch.object(course, 'follow_route', side_effect=follow),
              patch.object(battle_tools, '_aim', return_value={'navigation_handoff': False}) as aim):
            runner.run_phase({'mode': 'authored', 'points': [
                {'position': [100, 0, 0]}, {'position': [200, 0, 0]}]})
        self.assertEqual(indices, [0, 1])
        self.assertEqual(original, [[(0, 0, 0), (100, 0, 0), (200, 0, 0)]] * 2)
        aim.assert_called_once()

    def test_course_interaction_phase_keeps_its_authored_input_before_enemy_probing(self):
        start = SimpleNamespace(position=(0, 0, 0), on_ground=True)
        arrived = SimpleNamespace(position=(200, 0, 0), on_ground=True)
        self.session.reader = Mock()
        self.session.player = Mock(return_value=start)
        self.session.map_room = ('battle', 62)
        self.session.nearby_frame = Mock(side_effect=AssertionError('Protected interaction must finish first'))
        battle = Mock()
        battle._active_session.return_value = self.session
        battle._wait_for_route_ready.return_value = start
        runner = course.CourseRunner(Mock(), battle, {'map_id': 62})
        runner._check = Mock()

        def follow(context, route, *, on_progress, **options):
            self.assertTrue(context.interacting)
            on_progress(arrived, 3)
            return arrived

        with (patch.object(course, 'navigation_query', return_value=nullcontext(Mock())),
              patch.object(course, '_route_input', return_value=nullcontext(Mock())),
              patch.object(course, 'follow_route', side_effect=follow)):
            runner.run_phase({'mode': 'authored', 'interact_indices': [1, 2], 'points': [
                {'position': [100, 0, 0]}, {'position': [200, 0, 0]}]})
        self.session.nearby_frame.assert_not_called()


class DelayedMouse(Movement):
    def __init__(self, *, cancel_unconsumed=False):
        super().__init__()
        self.pending = []
        self.sent_turns = []
        self._route_sensitivity = self._route_pitch_sensitivity = .2
        self.turn_cancelled = False
        self.cancel_unconsumed = cancel_unconsumed
        self.fire = None

    def move(self, *, dx=0, dy=0, **options):
        super().move(dx=0, **options)
        if dx or dy:
            self.pending.append((self.now + .1, dx, dy))
            self.sent_turns.append((dx, dy))
            self.turn_cancelled = False

    def release(self):
        self.move()
        if self.cancel_unconsumed:
            self.pending.clear()
            self.turn_cancelled = True

    def wait(self, ms=0):
        super().wait(ms=ms)
        while self.pending and self.pending[0][0] <= self.now:
            _, dx, _dy = self.pending.pop(0)
            self.yaw += dx * .2

    def turn(self, dx, dy):
        self.move(dx=dx, dy=dy)
        return True

    def combat(self, *, fire, **options):
        self.fire('left', fire)
        return True

    def release_combat(self):
        self.fire('left', False)


class AllMapSwiftNavigationHandoffTests(TestCase):
    def test_navigation_handoff_waits_for_os_or_applied_native_turn_but_not_cancelled_native_turn(self):
        for private, cancelled in ((False, False), (True, False), (True, True)):
            with self.subTest(private=private, cancelled=cancelled):
                self.check_delayed_navigation_turn(private, cancelled)

    def check_delayed_navigation_turn(self, private, cancelled):
        context = DelayedMouse(cancel_unconsumed=cancelled)
        target = SimpleNamespace(identity=1, feet=(100, 0, 0), boss=False)
        fired = False
        seen = False

        def frame():
            return (context.tick, (0, 0, 0), (context.yaw, 0), (.2, .2),
                    [] if fired else [target], tuple(context.position))

        session = SimpleNamespace(playback_player=None, reader=context, deadline=5, has_focus=lambda: True,
                                  input_guard=Mock(), pve=SimpleNamespace(SnapshotChanged=OSError),
                                  player=context.snapshot_stable, map_room=(47, 1, 2, 3, 4))
        if private:
            session.process_input = context

        def nearby(*args):
            nonlocal seen
            if context.pending:
                seen = True
                return battle_tools.CombatObservation(frame(), context.now)
            return None

        session.nearby_frame = nearby
        session.aim_frame = lambda *args, **kwargs: frame()

        def button(name, down):
            nonlocal fired
            if down:
                self.assertFalse(context.pending, 'Combat fired before the queued navigation turn was consumed')
                fired = True

        context.fire = button
        original_follow = navigation.follow_route
        calls = 0

        def walk(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls > 1:
                return state((100, 100, 0), context.yaw, context.tick)
            return original_follow(*args, **kwargs)

        with (patch.object(navigation, 'follow_route', side_effect=walk),
              patch.object(navigation.time, 'monotonic', side_effect=lambda: context.now),
              patch.object(battle_tools, 'monotonic', side_effect=lambda: context.now),
              patch.object(battle_tools, 'sleep', side_effect=lambda seconds: context.wait(ms=seconds * 1000)),
              patch.object(battle_tools, 'send_move_relative', side_effect=context.turn),
              patch.object(battle_tools, 'send_button', side_effect=button),
              patch.object(battle_tools, 'desktop_key_down', return_value=False), patch.object(battle_tools, 'Thread')):
            battle_tools.follow_combat_route(
                context, navigation.Route(126002, [(0, 0, 0), (100, 100, 0)]), session=session,
                start_index=1, strict_path=True, continuous_walk=True, align_initial_pitch=False)
        self.assertTrue(seen)
        self.assertTrue(fired)
        self.assertEqual(context.sent_turns, [(225, 0)] if cancelled else [(225, 0), (-225, 0)])
