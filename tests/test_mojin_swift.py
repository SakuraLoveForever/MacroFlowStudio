"""Mojin acquisition latency and complete-turn regressions."""
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.mojin_combat import MojinCombat
from tools import ssjj_mojin_actions as actions
from tools import ssjj_mojin_attack as attack
from tests.test_ssjj_mojin_actions import SnapshotChanged, actor


SESSION = (109000, 7)
CHECK_PLAYER_STOP = attack._check_player_stop
PLAYER_CHECKPOINT = attack._player_checkpoint


def enemy(identity=1, feet=(0, -100, -100), *, dead=False):
    return SimpleNamespace(identity=identity, feet=None if dead else feet, boss=False, dead=dead)


def frame(tick, *enemies, angles=(170, 0), position=(0, 0, 0), **changes):
    sample = attack.BattleFrame(SESSION, True, True, tick, True, (0, 0, 0), angles,
                               (-.12, -.12), enemies, position, True)
    return replace(sample, **changes)


class MojinSwiftTests(TestCase):
    def setUp(self):
        self.player = actor()
        self.reader = Mock()
        self.trace = []
        self.clock = 0.
        self.current = None
        self.enterContext(patch("macroflow.execution.ssjj_workspace_input.workspace_battle", return_value=None))
        self.enterContext(patch.object(attack, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(actions, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(attack, 'input_dispatcher', return_value=None))
        self.enterContext(patch.object(actions, 'input_dispatcher', return_value=None))
        self.enterContext(patch.object(attack, '_player_checkpoint', return_value=False))
        self.enterContext(patch.object(attack, '_check_player_stop'))
        self.enterContext(patch.object(attack, 'monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch.object(actions, 'monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch.object(attack, 'sleep', side_effect=self.advance))
        self.enterContext(patch.object(attack, 'send_move_relative', side_effect=self.record('turn')))
        self.enterContext(patch.object(attack, 'send_button', side_effect=self.record('button')))
        self.enterContext(patch.object(attack, 'send_key', side_effect=self.record('key')))

    def advance(self, seconds):
        self.clock += seconds

    def record(self, kind):
        return lambda *args: self.trace.append((self.current.tick, self.clock, kind, *args))

    def samples(self, values, *, interval=0):
        values = iter(values)

        def read(*_args, **_kwargs):
            sample = next(values)
            if isinstance(sample, Exception):
                raise sample
            self.clock += interval
            self.current = sample
            return self.current

        self.enterContext(patch.object(attack, 'read_frame', side_effect=read))

    def run_station(self, values, **options):
        self.samples(values)
        attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged,
                          player=self.player, combat=MojinCombat(log=Mock(), **options))

    def test_travel_empty_frame_keeps_unconfirmed_turn_until_a_new_target_is_safe(self):
        first, second = enemy(1, (0, 60, 0)), enemy(2, (60, 0, 0))
        goal = (400, 0, 0)
        self.samples([frame(10, first, angles=(0, 0)), frame(20, first, angles=(0, 0)), frame(30, angles=(0, 0)), frame(40, enemy(1, dead=True), second, angles=(0, 0)),
                      frame(50, enemy(1, dead=True), second, angles=(90, 0)), frame(60, enemy(1, dead=True), second, angles=(0, 0)),
                      *[frame(tick, position=goal, angles=(0, 0)) for tick in range(70, 440, 10)]])
        self.assertEqual(attack._reach_platform(
            self.reader, Mock(), frame(0, angles=(0, 0)), goal, Mock(), SnapshotChanged, self.player, 60,
            battle_route=True, combat=MojinCombat(log=Mock(), clear_wait=.05)), goal)
        shots = [item[0] for item in self.trace if item[2:] == ('button', 'left', True)]
        self.assertNotIn(40, shots, 'The queued 90 degree turn has no feedback on tick 40')
        self.assertIn(60, shots)

    def test_public_mojin_route_attack_switch_controls_actual_travel_firing(self):
        for attack_on_route in (False, True):
            with self.subTest(attack_on_route=attack_on_route):
                self.configure_travel_actor(False)
                target, goal = enemy(1, (100, 0, 0)), (400, 0, 0)
                initial = frame(0, angles=(0, 0))
                planner = Mock(geometry='geometry')
                planner.worker.request.return_value = {'target': list(goal), 'points': [(0, 0, 0), goal]}
                self.samples([frame(5, angles=(0, 0)), frame(8, angles=(0, 0)),
                              frame(10, target, angles=(0, 0)), frame(20, target, angles=(0, 0)),
                              *[frame(tick, position=goal, angles=(0, 0)) for tick in (30, 40, 50)]])

                def drive(context, *_args, **_kwargs):
                    while self.current.tick < 30:
                        context._check_battle()
                    return attack._map_sample(self.current)

                with (patch.object(actions, '_open_battle', return_value=(
                          self.reader, Mock(), initial, SimpleNamespace(SnapshotChanged=SnapshotChanged))),
                      patch.object(actions, 'stop_mojin_aim'),
                      patch.object(attack.DodgePlanner, 'open', return_value=planner),
                      patch.object(attack, 'follow_navigation_route', side_effect=drive)):
                    actions.execute_mojin_action(self.player, {
                        'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(goal),
                        'custom_route': True, 'attack_at_goal': False, 'attack_on_route': attack_on_route,
                        'algorithm': 'astar'})
                self.assertEqual(any(item[2:] == ('button', 'left', True) for item in self.trace), attack_on_route)

    def test_disabled_mojin_route_combat_still_allows_explicit_goal_combat(self):
        self.configure_travel_actor(False)
        target, goal = enemy(1, (100, 0, 0)), (400, 0, 0)
        planner = Mock(geometry='geometry')
        planner.worker.request.return_value = {'target': list(goal), 'points': [(0, 0, 0), goal]}
        self.samples([frame(5, angles=(0, 0)), frame(8, angles=(0, 0)),
                      frame(10, target, angles=(0, 0)), frame(20, target, angles=(0, 0)),
                      frame(30, target, position=goal, angles=(0, 0)),
                      frame(40, target, position=goal, angles=(0, 0)),
                      frame(50, playing=False, position=goal, angles=(0, 0))])

        def drive(context, *_args, **_kwargs):
            while self.current.tick < 30:
                context._check_battle()
            return attack._map_sample(self.current)

        with (patch.object(actions, '_open_battle', return_value=(
                  self.reader, Mock(), frame(0, angles=(0, 0)), SimpleNamespace(SnapshotChanged=SnapshotChanged))),
              patch.object(actions, 'stop_mojin_aim'),
              patch.object(attack.DodgePlanner, 'open', return_value=planner),
              patch.object(attack, 'follow_navigation_route', side_effect=drive)):
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(goal),
                'custom_route': True, 'attack_at_goal': True, 'attack_on_route': False, 'algorithm': 'astar'})
        self.assertEqual([item[0] for item in self.trace if item[2:] == ('button', 'left', True)], [40])

    def test_pause_preserves_sent_turn_across_station_travel_and_independent_aim(self):
        for entry in ('station', 'travel', 'independent'):
            for native, cancelled in ((False, False), (True, False), (True, True)):
                with self.subTest(entry=entry, native=native, cancelled=cancelled):
                    self.check_paused_turn(entry, native, cancelled)

    def test_travel_menu_keeps_os_and_applied_native_turn_until_real_feedback(self):
        for native, cancelled in ((False, False), (True, False), (True, True)):
            with self.subTest(native=native, cancelled=cancelled):
                route = self.configure_travel_actor(native)
                route.release.side_effect = lambda: setattr(route, 'turn_cancelled', cancelled)
                target, goal = enemy(1, (0, 100, 0)), (400, 0, 0)
                self.current = initial = frame(10, target, angles=(0, 0))
                menu = frame(30, cursor_locked=False, angles=(0, 0))
                samples = iter((frame(20, target, angles=(0, 0)), menu,
                                frame(40, target, angles=(0 if cancelled else 90, 0)),
                                frame(50, target, angles=(90, 0)), frame(60, position=goal, angles=(90, 0)),
                                frame(70, position=goal, angles=(90, 0))))

                def read(*args, **kwargs):
                    self.current = next(samples)
                    if self.current is menu:
                        self.clock += 1.2
                    return self.current

                with patch.object(attack, 'read_frame', side_effect=read):
                    self.assertEqual(attack._reach_platform(
                        self.reader, Mock(), initial, goal, Mock(), SnapshotChanged, self.player, 60,
                        battle_route=True, combat=MojinCombat(log=Mock())), goal)
                self.assertEqual([item[0] for item in self.trace if item[2] == 'turn'], [10, 40] if cancelled else [10])
                shots = [item[0] for item in self.trace if item[2:] == ('button', 'left', True)]
                self.assertEqual(shots[0], 50 if cancelled else 40)

    def test_station_displacement_and_hazard_keep_unconfirmed_input(self):
        from tools.ssjj_mojin_dodge import Hazard
        for native in (False, True):
            for transition in ('displaced', 'hazard'):
                with self.subTest(native=native, transition=transition):
                    route = self.configure_travel_actor(native)
                    route.release.side_effect = None
                    route.turn_cancelled = False
                    old, changed = enemy(1, (0, 100, 0)), enemy(2, (100, 0, 0))
                    goal = (0, 0, 0)
                    if transition == 'displaced':
                        frames = [frame(1, old, angles=(0, 0)),
                                  frame(2, changed, position=(100, 0, 0), angles=(0, 0)),
                                  frame(3, position=goal, angles=(0, 0)),
                                  frame(4, position=goal, angles=(0, 0)),
                                  frame(5, playing=False, position=goal, angles=(0, 0))]
                    else:
                        frames = [frame(1, old, angles=(0, 0)),
                                  frame(2, old, angles=(0, 0), hazards=(Hazard(39, goal, 1000),)),
                                  frame(3, changed, angles=(0, 0)), frame(4, playing=False)]
                    self.samples(frames)
                    attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged,
                                      Mock(choose=Mock(return_value=None)), player=self.player,
                                      platform=goal if transition == 'displaced' else None,
                                      panel_upgrades=False)
                    self.assertFalse(any(event[2:] == ('button', 'left', True) for event in self.trace))
                    self.assertEqual(len([event for event in self.trace if event[2] == 'turn']), 1)

    def test_infinite_mojin_timeout_never_fires_or_resends_an_unconfirmed_turn(self):
        for entry in ('station', 'travel', 'independent'):
            for native in (False, True):
                for scenario in ('old', 'new', 'moved', 'empty_then_new', 'partial_new', 'partial_moved'):
                    with self.subTest(entry=entry, native=native, scenario=scenario):
                        route = self.configure_travel_actor(native)
                        route.release.side_effect = None
                        route.turn_cancelled = False
                        old = enemy(1, (0, 100, 0))
                        changed = enemy(1 if scenario in ('moved', 'partial_moved') else 2,
                                        (100, 100, 0) if scenario.startswith('partial_') else (100, 0, 0))
                        values = [frame(1, old, angles=(0, 0))]
                        for tick in range(2, 130):
                            targets = (() if scenario == 'empty_then_new' and tick < 30 else
                                       (changed,) if scenario in ('new', 'moved', 'empty_then_new', 'partial_new', 'partial_moved') else (old,))
                            values.append(frame(tick, *targets, angles=(45, 0) if scenario.startswith('partial_') else (0, 0)))
                        if entry == 'travel':
                            self.current = initial = values.pop(0)
                        self.samples(values, interval=.02)
                        with (patch.object(attack, 'sleep', side_effect=lambda _seconds: self.advance(.02)),
                              self.assertRaisesRegex(RuntimeError, '未确认.*转向')):
                            if entry == 'travel':
                                attack._reach_platform(self.reader, Mock(), initial, (400, 0, 0), Mock(),
                                                       SnapshotChanged, self.player, float('inf'), battle_route=True)
                            elif entry == 'station':
                                attack.run_attack(self.reader, Mock(), SESSION, float('inf'), SnapshotChanged,
                                                  player=self.player, combat=MojinCombat(log=Mock()))
                            else:
                                stopped = Event()
                                with patch.object(stopped, 'wait', side_effect=lambda _seconds: self.advance(.02)):
                                    actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, stopped)
                        self.assertEqual(sum(event[2] == 'turn' for event in self.trace), 1)
                        self.assertFalse(any(event[2:] == ('button', 'left', True) for event in self.trace))

    def check_paused_turn(self, entry, native, cancelled):
        route = self.configure_travel_actor(native)
        route.turn_cancelled = False
        route.release.side_effect = lambda: setattr(route, 'turn_cancelled', cancelled)
        self.player._poll_guards = Mock(return_value=False)
        self.player._settle_after_guard = self.player._between_actions = Mock()
        paused = False

        def turn(*movement):
            nonlocal paused
            self.record('turn')(*movement)
            route.turn_cancelled = False
            if not paused:
                paused = self.player.paused = True
            return True

        def wait():
            if self.player.paused:
                self.clock += 1.2
                self.player.paused = False
                return True
            return False

        self.player.wait_while_paused = wait
        route.turn.side_effect = turn
        target, goal = enemy(1, (0, 100, 0)), (400, 0, 0)
        values = [frame(1, target, angles=(0, 0)), frame(1, target, angles=(0, 0)),
                  frame(2, target, angles=(0, 0)), frame(3, target, angles=(90, 0))]
        if entry == 'travel':
            self.current = initial = values.pop(0)
            values += [frame(4, position=goal, angles=(90, 0)), frame(5, position=goal, angles=(90, 0))]
        else:
            values += [frame(4, playing=False, angles=(90, 0))]
        self.samples(values)
        with (patch.object(attack, '_player_checkpoint', side_effect=PLAYER_CHECKPOINT),
              patch.object(attack, 'send_move_relative', side_effect=turn)):
            if entry == 'station':
                attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged,
                                  player=self.player, combat=MojinCombat(log=Mock()))
            elif entry == 'travel':
                self.assertEqual(attack._reach_platform(
                    self.reader, Mock(), initial, goal, Mock(), SnapshotChanged, self.player, 60,
                    battle_route=True, combat=MojinCombat(log=Mock())), goal)
            else:
                stopped = Event()
                pause_waits = 0
                def tick_wait(seconds):
                    nonlocal pause_waits
                    if self.player.paused:
                        pause_waits += 1
                        if pause_waits > 1:
                            wait()
                    else:
                        self.advance(seconds)
                with patch.object(stopped, 'wait', side_effect=tick_wait):
                    actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, stopped)
        turns = [event for event in self.trace if event[2] == 'turn']
        self.assertEqual(len(turns), 2 if cancelled else 1)
        self.assertFalse(any(tick in (1, 2) and kind == 'button' and args == ['left', True]
                             for tick, _, kind, *args in self.trace))

    def test_travel_handoff_distinguishes_os_applied_native_and_cancelled_native_turns(self):
        for native, cancelled in ((False, False), (True, False), (True, True)):
            with self.subTest(native=native, cancelled=cancelled):
                self.check_travel_navigation_handoff(native, cancelled)

    def check_travel_navigation_handoff(self, native, cancelled):
        from macroflow.execution.ssjj_navigation import _TurnFeedback
        route = self.configure_travel_actor(native)
        route.turn_cancelled = cancelled
        route.release.side_effect = lambda: setattr(route, 'turn_cancelled', cancelled)
        target, goal = enemy(1, (100, 0, 0)), (400, 0, 0)
        self.samples([frame(10, angles=(0, 0)), frame(20, angles=(0, 0)),
                      frame(30, angles=(0, 0)), frame(40, target, angles=(0, 0)),
                      frame(50, target, angles=(0 if cancelled else 90, 0)), frame(60, target, angles=(0, 0)),
                      frame(70, position=goal, angles=(0, 0)), frame(80, position=goal, angles=(0, 0))])
        planner = Mock(geometry='geometry')
        planner.worker.request.return_value = {'target': list(goal), 'points': [(0, 0, 0), goal]}

        def drive(context, _route, **options):
            context._check_battle()
            try:
                context._check_battle()
            except attack._RouteCombat as encounter:
                encounter.pending_turn = _TurnFeedback(SimpleNamespace(client_time=30, yaw=0, pitch=0),
                                                       'yaw', self.clock, expected=90)
                raise
            self.fail('The enemy must interrupt this route')

        with patch.object(attack, 'follow_navigation_route', side_effect=drive):
            self.assertEqual(attack._reach_platform(
                self.reader, Mock(), frame(0, angles=(0, 0)), goal, planner, SnapshotChanged, self.player, 60,
                battle_route=True, combat=MojinCombat(log=Mock(), travel_distance=200)), goal)
        shots = [tick for tick, _, kind, *args in self.trace if kind == 'button' and args == ['left', True]]
        turns = [(tick, *args) for tick, _, kind, *args in self.trace if kind == 'turn']
        self.assertEqual(shots[0], 40 if cancelled else 60)
        self.assertEqual(turns, [] if cancelled else [(50, 750, 0)])

    def test_station_uses_first_sample_for_one_complete_wrapped_two_axis_turn(self):
        target = enemy()
        self.run_station([frame(1, target), frame(2, target, angles=(270, -45)), frame(3, playing=False)])
        self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.trace],
                         [(1, 'turn', -833, 375), (2, 'button', 'left', True),
                          (3, 'button', 'left', False)])
        self.assertEqual(self.trace[0][1], 0)

    def test_independent_aim_uses_first_sample_without_a_warmup_frame(self):
        target = enemy()
        self.samples([frame(1, target), frame(2, target, angles=(270, -45)), frame(3, alive=False)])
        stopped = Event()
        with patch.object(stopped, 'wait', side_effect=self.advance):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, stopped)
        self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.trace],
                         [(1, 'turn', -833, 375), (2, 'button', 'left', True),
                          (3, 'button', 'left', False)])

    def test_action_hold_does_not_delay_first_turn_or_block_new_target(self):
        first = enemy(1, (0, 100, 0))
        second = enemy(2, (-100, 0, 0))
        self.run_station([frame(1, first, angles=(0, 0)), frame(2, first, angles=(90, 0)),
                          frame(3, enemy(1, dead=True), second, angles=(90, 0)), frame(4, enemy(1, dead=True), second, angles=(180, 0)),
                          frame(5, playing=False)], normal_actions=(('1', 100),))
        turns = [item for item in self.trace if item[2] == 'turn']
        self.assertEqual([(tick, *args) for tick, _, _, *args in turns], [(1, -750, 0), (3, -750, 0)])
        self.assertEqual(turns[0][1], 0)
        self.assertLess(turns[1][1], .1)
        self.assertEqual([(item[0], *item[3:]) for item in self.trace if item[2] == 'key'],
                         [(1, 49, True), (3, 49, False)])

    def test_travel_consumes_the_detected_enemy_frame_before_resampling(self):
        target = enemy(1, (0, 60, 0))
        goal = (400, 0, 0)
        self.samples([frame(10, target, angles=(0, 0)), frame(20, angles=(90, 0)),
                      frame(30, angles=(90, 0), position=goal)])
        reached = attack._reach_platform(
            self.reader, Mock(), frame(0), goal, Mock(), SnapshotChanged, self.player, 60,
            battle_route=True, combat=MojinCombat(log=Mock(), travel_distance=100),
        )
        self.assertEqual(reached, goal)
        self.assertEqual(self.trace, [(10, 0, 'turn', -750, 0)])

    def test_route_entry_uses_the_enemy_frame_already_read_by_run_attack(self):
        target = enemy(1, (0, 60, 0))
        goal = (400, 0, 0)
        self.samples([frame(1, target, angles=(0, 0)), frame(2, target, angles=(90, 0)),
                      frame(3, angles=(90, 0)), frame(4, angles=(90, 0), position=goal),
                      frame(5, playing=False)])
        attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                          player=self.player, platform=goal, panel_upgrades=False,
                          combat=MojinCombat(log=Mock(), travel_distance=100))
        self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.trace],
                         [(1, 'turn', -750, 0), (2, 'button', 'left', True),
                          (3, 'button', 'left', False)])

    def test_new_enemy_on_an_empty_repeated_tick_starts_aim_immediately(self):
        target = enemy(1, (0, 100, 0))
        self.run_station([frame(1, angles=(0, 0)), frame(1, target, angles=(0, 0)),
                          frame(2, target, angles=(90, 0)), frame(3, playing=False)])
        self.assertEqual(self.trace[0], (1, attack.AIM_POLL_SECONDS, 'turn', -750, 0))

    def test_new_target_replaces_a_disappeared_pending_target_on_the_same_sample(self):
        first, second = enemy(1, (0, 100, 0)), enemy(2, (-100, 0, 0))
        self.run_station([frame(1, first, angles=(0, 0)), frame(2, enemy(1, dead=True), second, angles=(90, 0)),
                          frame(3, enemy(1, dead=True), second, angles=(180, 0)), frame(4, playing=False)])
        self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.trace],
                         [(1, 'turn', -750, 0), (2, 'turn', -750, 0),
                          (3, 'button', 'left', True), (4, 'button', 'left', False)])

    def test_repeated_tick_does_not_stack_an_unconfirmed_turn_on_a_new_target(self):
        first, second = enemy(1, (0, 100, 0)), enemy(2, (-100, 0, 0))
        self.run_station([frame(1, first, angles=(0, 0)), frame(1, enemy(1, dead=True), second, angles=(0, 0)),
                          frame(2, enemy(1, dead=True), second, angles=(90, 0)), frame(3, enemy(1, dead=True), second, angles=(180, 0)),
                          frame(4, playing=False)])
        self.assertEqual([(tick, *args) for tick, _, kind, *args in self.trace if kind == 'turn'],
                         [(1, -750, 0), (2, -750, 0)])

    def test_travel_probes_enemies_on_each_movement_check(self):
        target = enemy(1, (0, 60, 0))
        goal = (400, 0, 0)
        self.samples([frame(10, angles=(0, 0)), frame(20, angles=(0, 0)),
                      frame(30, angles=(0, 0)), frame(40, target, angles=(0, 0)),
                      frame(50, target, angles=(90, 0)), frame(60, angles=(90, 0)),
                      frame(70, position=goal, angles=(90, 0))])
        planner = Mock(geometry='geometry')
        planner.worker.request.return_value = {'target': list(goal), 'points': [(0, 0, 0), goal]}

        def drive(context, _route, **_options):
            context._check_battle()
            self.clock = .01
            context._check_battle()
            self.fail('The second movement check must hand its new enemy to combat')

        with patch.object(attack, 'follow_navigation_route', side_effect=drive):
            self.assertEqual(attack._reach_platform(
                self.reader, Mock(), frame(0), goal, planner, SnapshotChanged, self.player, 60,
                battle_route=True, combat=MojinCombat(log=Mock(), travel_distance=100)), goal)
        self.assertEqual(self.trace[0], (40, .01, 'turn', -750, 0))

    def test_os_action_key_releases_on_time_while_telemetry_is_blocked(self):
        released = Event()
        blocked = Event()
        target = enemy(1, (0, 100, 0))
        samples = iter((frame(1, target, angles=(0, 0)), frame(2, playing=False)))
        releases = []

        def read(*_args, **_options):
            sample = next(samples)
            if sample.tick == 2:
                blocked.set()
                self.assertTrue(released.wait(1), 'Telemetry blocked the scheduled key release')
            self.current = sample
            return sample

        def key(vk, down):
            self.record('key')(vk, down)
            if not down:
                releases.append(blocked.is_set())
                released.set()

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'send_key', side_effect=key)):
            attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged,
                              player=self.player, combat=MojinCombat(log=Mock(), normal_actions=(('1', 30),)))
        self.assertEqual(releases, [True])
        self.assertEqual([item[3:] for item in self.trace if item[2] == 'key'], [(49, True), (49, False)])

    def test_action_key_releases_when_a_playback_checkpoint_unwinds(self):
        target = enemy(1, (0, 100, 0))
        with (patch.object(attack, '_player_checkpoint', side_effect=(False, RuntimeError('paused'))),
              self.assertRaisesRegex(RuntimeError, 'paused')):
            self.run_station([frame(1, target, angles=(0, 0))], normal_actions=(('1', 100),))
        self.assertEqual([item[3:] for item in self.trace if item[2] == 'key'], [(49, True), (49, False)])

    def test_native_action_uses_its_existing_lease_without_an_os_timer(self):
        combat = MojinCombat(log=Mock(), normal_actions=(('1', 100),))
        with patch('macroflow.execution.mojin_combat.Timer', side_effect=AssertionError('OS timer')):
            self.assertTrue(combat.tick_actions(enemy(), 0, Mock(), timed_release=False))
            combat.cancel_actions()

    def run_entry(self, entry):
        if entry == 'station':
            attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged,
                              player=self.player, combat=MojinCombat(log=Mock()))
        else:
            stopped = Event()
            with patch.object(stopped, 'wait', side_effect=self.advance):
                actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, stopped)

    def test_invalid_samples_preserve_unconfirmed_turn_until_real_angle_feedback(self):
        first, second = enemy(1, (0, 100, 0)), enemy(2, (100, 0, 0))
        for entry in ('station', 'independent'):
            for invalid in ('snapshot', 'expired', 'regressed'):
                with self.subTest(entry=entry, invalid=invalid):
                    self.trace.clear()
                    self.clock = 0.
                    bad_tick = 9 if invalid == 'regressed' else 10
                    bad = (SnapshotChanged('scene changed') if invalid == 'snapshot' else
                           frame(bad_tick, enemy(1, dead=True), second, angles=(0, 0), cursor_locked=invalid != 'unlocked'))
                    samples = iter((frame(10, first, angles=(0, 0)), bad,
                                    frame(bad_tick, enemy(1, dead=True), second, angles=(0, 0)), frame(10, enemy(1, dead=True), second, angles=(0, 0)),
                                    frame(11, enemy(1, dead=True), second, angles=(0, 0)), frame(12, enemy(1, dead=True), second, angles=(90, 0)),
                                    frame(13, enemy(1, dead=True), second, angles=(0, 0)), frame(14, playing=False)))

                    def read(*_args, **_options):
                        sample = next(samples)
                        if isinstance(sample, Exception):
                            raise sample
                        if invalid == 'expired' and sample is bad:
                            self.clock += .21
                        self.current = sample
                        return sample

                    with patch.object(attack, 'read_frame', side_effect=read):
                        self.run_entry(entry)
                    self.assertEqual([(tick, *args) for tick, _, kind, *args in self.trace if kind == 'turn'],
                                     [(10, -750, 0), (12, 750, 0)])
                    self.assertEqual([tick for tick, _, kind, *args in self.trace
                                      if kind == 'button' and args == ['left', True]], [13])

    def test_repeated_tick_retarget_waits_for_queued_turn_before_firing(self):
        first, second = enemy(1, (0, 100, 0)), enemy(2, (100, 0, 0))
        for entry in ('station', 'independent'):
            with self.subTest(entry=entry):
                self.trace.clear()
                self.clock = 0.
                self.samples([frame(1, first, angles=(0, 0)),
                              *[frame(1, enemy(1, dead=True), second, angles=(0, 0)) for _ in range(3)],
                              frame(2, enemy(1, dead=True), second, angles=(0, 0)), frame(3, enemy(1, dead=True), second, angles=(90, 0)),
                              frame(4, enemy(1, dead=True), second, angles=(0, 0)), frame(5, playing=False)])
                self.run_entry(entry)
                self.assertEqual([(tick, kind, *args) for tick, _, kind, *args in self.trace],
                                 [(1, 'turn', -750, 0), (3, 'turn', 750, 0),
                                  (4, 'button', 'left', True), (5, 'button', 'left', False)])

    def test_travel_active_key_sequence_is_not_filtered_by_its_own_cooldown(self):
        for boss in (False, True):
            for auto_fire in (False, True):
                with self.subTest(boss=boss, auto_fire=auto_fire):
                    self.trace.clear()
                    self.clock = 0.
                    target = enemy(1, (0, 60, 0))
                    target.boss = boss
                    goal = (400, 0, 0)
                    samples = iter([frame(tick, target, angles=(0, 0)) for tick in range(10, 150, 10)]
                                   + [frame(150, angles=(0, 0)), frame(160, position=goal, angles=(0, 0))])

                    def read(*_args, **_options):
                        self.current = next(samples)
                        self.clock += .02
                        return self.current

                    options = {('boss_actions' if boss else 'normal_actions'): (('1', 100), ('2', 100))}
                    with patch.object(attack, 'read_frame', side_effect=read):
                        attack._reach_platform(
                            self.reader, Mock(), frame(0), goal, Mock(), SnapshotChanged, self.player, 60,
                            battle_route=True, combat=MojinCombat(log=Mock(), auto_attack=False,
                                                                  auto_fire=auto_fire, **options))
                    keys = [item for item in self.trace if item[2] == 'key']
                    self.assertEqual([item[3:] for item in keys],
                                     [(49, True), (49, False), (50, True), (50, False)])
                    self.assertGreaterEqual(keys[1][1] - keys[0][1], .1)
                    self.assertGreaterEqual(keys[3][1] - keys[2][1], .1)

    def test_os_action_releases_on_stop_pause_or_focus_loss_while_sampling_blocks(self):
        for cause in ('stop', 'pause', 'focus'):
            with self.subTest(cause=cause):
                self.trace.clear()
                self.clock = 0.
                self.player.stop_event.clear()
                self.player.paused = False
                self.reader.is_foreground.return_value = True
                released = Event()
                target = enemy(1, (0, 100, 0))
                samples = iter((frame(1, target, angles=(0, 0)), frame(2, playing=False)))
                observed = []

                def read(*_args, **_options):
                    sample = next(samples)
                    if sample.tick == 2:
                        if cause == 'stop':
                            self.player.stop_event.set()
                        elif cause == 'pause':
                            self.player.paused = True
                        else:
                            self.reader.is_foreground.return_value = False
                        observed.append(released.wait(.25))
                    self.current = sample
                    return sample

                def key(vk, down):
                    self.record('key')(vk, down)
                    if not down:
                        released.set()

                with (patch.object(attack, 'read_frame', side_effect=read),
                      patch.object(attack, 'send_key', side_effect=key),
                      patch.object(attack, '_check_player_stop', side_effect=CHECK_PLAYER_STOP)):
                    attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged,
                                      player=self.player,
                                      combat=MojinCombat(log=Mock(), normal_actions=(('1', 1000),)))
                self.assertEqual(observed, [True])
                self.assertEqual([item[3:] for item in self.trace if item[2] == 'key'], [(49, True), (49, False)])

    def test_cancelled_os_timer_cannot_release_a_new_sequence_step(self):
        combat = MojinCombat(log=Mock(), normal_actions=(('1', 100), ('2', 100)))
        key = Mock()
        target = enemy()
        with patch('macroflow.execution.mojin_combat.Timer', side_effect=lambda *_args: Mock()) as timer:
            combat.tick_actions(target, 0, key)
            old_callback = timer.call_args.args[1]
            combat.tick_actions(target, .11, key)
            old_callback()
            self.assertEqual([item.args for item in key.call_args_list],
                             [(49, True), (49, False), (50, True)])
            combat.cancel_actions()
            self.assertEqual(key.call_args.args, (50, False))

    def test_cursor_unlock_keeps_applied_turn_and_drops_only_a_confirmed_cancelled_turn(self):
        first, second = enemy(1, (0, 100, 0)), enemy(2, (100, 0, 0))
        for entry in ('station', 'independent'):
            for native, cancelled in ((False, False), (True, False), (True, True)):
                with self.subTest(entry=entry, native=native, cancelled=cancelled):
                    self.trace.clear()
                    self.clock = 0.
                    self.reader = Mock()
                    route = Mock(turn_cancelled=False)
                    if native:
                        route.release.side_effect = lambda: setattr(route, 'turn_cancelled', cancelled)
                        self.reader._mojin_input = route
                        route.turn.side_effect = self.record('turn')
                        route.combat.side_effect = lambda **options: self.record('button')('left', options['fire'])
                        route.release_combat.side_effect = lambda: self.record('button')('left', False)
                    unlocked = frame(11, enemy(1, dead=True), second, angles=(0, 0), cursor_locked=False)
                    samples = iter((frame(10, first, angles=(0, 0)), unlocked,
                                    frame(11, enemy(1, dead=True), second, angles=(0, 0)), frame(11, enemy(1, dead=True), second, angles=(0, 0)),
                                    frame(12, enemy(1, dead=True), second, angles=(0 if cancelled else 90, 0)),
                                    frame(13, enemy(1, dead=True), second, angles=(0, 0)), frame(14, playing=False)))

                    def read(*_args, **_options):
                        self.current = next(samples)
                        if self.current is unlocked:
                            self.clock += 1.2
                        return self.current

                    with patch.object(attack, 'read_frame', side_effect=read):
                        self.run_entry(entry)
                    expected = ([(10, 'turn', -750, 0), (12, 'button', 'left', True),
                                 (14, 'button', 'left', False)] if cancelled else
                                [(10, 'turn', -750, 0), (12, 'turn', 750, 0),
                                 (13, 'button', 'left', True), (14, 'button', 'left', False)])
                    actual = [(tick, kind, *args) for tick, _, kind, *args in self.trace]
                    if native and cancelled:
                        expected.insert(2, (13, 'button', 'left', True))
                    self.assertEqual(actual, expected)
                    if native:
                        route.release.assert_called_once_with()

    def travel_seed(self, entry, target):
        goal = (400, 0, 0)
        initial = frame(10, target, angles=(0, 0)) if entry == 'initial' else frame(0, angles=(0, 0))
        self.current = initial
        prefix = ([] if entry == 'initial' else [frame(10, target, angles=(0, 0))]
                  if entry == 'navigate' else [frame(5, angles=(0, 0)), frame(8, angles=(0, 0)),
                                                frame(10, target, angles=(0, 0))])
        planner = Mock(geometry='geometry')
        planner.worker.request.return_value = {'target': list(goal), 'points': [(0, 0, 0), goal]}

        def drive(context, *_args, **_options):
            context._check_battle()
            self.fail('The movement enemy sample must enter combat immediately')

        self.enterContext(patch.object(attack, 'follow_navigation_route', side_effect=drive))
        return initial, prefix, planner, goal

    def configure_travel_actor(self, native):
        self.trace.clear()
        self.clock = 0.
        self.player = actor()
        self.player.wait_while_paused = Mock(return_value=False)
        self.reader = Mock()
        route = Mock(forward=False, backward=False, turn_cancelled=False)
        if native:
            route.release.side_effect = lambda: setattr(route, 'turn_cancelled', True)
            self.reader._mojin_input = route
            route.turn.side_effect = self.record('turn')
            route.key.side_effect = self.record('key')
            route.combat.side_effect = lambda **options: self.record('button')('left', options['fire'])
            route.release_combat.side_effect = lambda: self.record('button')('left', False)
        return route

    def test_travel_entries_share_menu_death_settlement_and_stop_recovery(self):
        for entry in ('initial', 'navigate', 'movement'):
            for native in (False, True):
                for event in ('menu', 'respawn', 'death_stop', 'settled', 'session', 'stop'):
                    with self.subTest(entry=entry, native=native, event=event):
                        self.configure_travel_actor(native)
                        target = enemy(1, (0, 60, 0))
                        initial, prefix, planner, goal = self.travel_seed(entry, target)
                        changed = frame(30, angles=(0, 0), cursor_locked=event not in ('menu', 'respawn', 'death_stop'),
                                        alive=event not in ('respawn', 'death_stop'), playing=event != 'settled',
                                        settled=event == 'settled', session=(109000, 8) if event == 'session' else SESSION)
                        recovered = (90, 0) if event == 'menu' and not native else (0, 0)
                        values = iter((*prefix, frame(20, target, angles=(0, 0)), changed,
                                       frame(40, position=goal, angles=recovered), frame(50, position=goal, angles=recovered)))

                        def read(*_args, **_options):
                            self.current = next(values)
                            if self.current is changed and event == 'stop':
                                self.player.stop_event.set()
                            return self.current

                        with (patch.object(attack, 'read_frame', side_effect=read),
                              patch.object(attack, '_check_player_stop', side_effect=CHECK_PLAYER_STOP)):
                            def run():
                                return attack._reach_platform(
                                    self.reader, Mock(), initial, goal, planner, SnapshotChanged, self.player, 60,
                                    battle_route=True, resume_after_death=event != 'death_stop',
                                    combat=MojinCombat(log=Mock(), normal_actions=(('1', 500),)))

                            if event in ('menu', 'respawn'):
                                self.assertEqual(run(), goal)
                            elif event == 'death_stop':
                                with self.assertRaises(attack.RouteActorDead):
                                    run()
                            elif event == 'stop':
                                with self.assertRaises(attack.PlaybackStopped):
                                    run()
                            else:
                                with self.assertRaises(attack._BattleEnded) as ended:
                                    run()
                                self.assertEqual(ended.exception.settled, event == 'settled')
                        self.assertEqual([item[3:] for item in self.trace if item[2] == 'key'],
                                         [(49, True), (49, False)])
                        self.assertEqual(sum(item[2] == 'turn' for item in self.trace), 1)

    def test_travel_entries_distinguish_snapshot_changes_from_native_input_revocation(self):
        for entry in ('initial', 'navigate', 'movement'):
            for native in (False, True):
                for failure in ('snapshot', 'memory'):
                    with self.subTest(entry=entry, native=native, failure=failure):
                        self.configure_travel_actor(native)
                        target = enemy(1, (0, 60, 0))
                        initial, prefix, planner, goal = self.travel_seed(entry, target)
                        error = (SnapshotChanged('enemy collection changed') if failure == 'snapshot' else
                                 attack.memory_plugin.GameUnavailable('游戏状态读取失败: action test'))
                        values = iter((*prefix, frame(20, target, angles=(0, 0)), error,
                                       frame(20, target, angles=(0, 0)), frame(30, target, angles=(0, 0)),
                                       frame(40, target, angles=(90, 0)), frame(50, angles=(90, 0)),
                                       frame(60, position=goal, angles=(90, 0))))

                        def read(*_args, **_options):
                            value = next(values)
                            if isinstance(value, Exception):
                                raise value
                            self.current = value
                            return value

                        with patch.object(attack, 'read_frame', side_effect=read):
                            self.assertEqual(attack._reach_platform(
                                self.reader, Mock(), initial, goal, planner, SnapshotChanged, self.player, 60,
                                battle_route=True, combat=MojinCombat(log=Mock())), goal)
                        expected = [10, 30] if native and failure == 'memory' else [10]
                        self.assertEqual([item[0] for item in self.trace if item[2] == 'turn'], expected)

    def test_travel_entries_cancel_paused_input_before_resuming_on_fresh_tick(self):
        for entry in ('initial', 'navigate', 'movement'):
            for native in (False, True):
                with self.subTest(entry=entry, native=native):
                    route = self.configure_travel_actor(native)
                    target = enemy(1, (0, 60, 0))
                    initial, prefix, planner, goal = self.travel_seed(entry, target)
                    self.samples([*prefix, frame(10, target, angles=(0, 0)), frame(20, target, angles=(0, 0)),
                                  frame(30, target, angles=(90, 0)), frame(40, angles=(90, 0)),
                                  frame(50, position=goal, angles=(90, 0))])
                    paused = False

                    def checkpoint(_player, *, release=None, reader=None):
                        nonlocal paused
                        if not paused and release is not None and any(item[2] == 'turn' for item in self.trace):
                            paused = True
                            if native:
                                route.release()
                            release()
                            self.clock += 1.2
                            return True
                        return False

                    with patch.object(attack, '_player_checkpoint', side_effect=checkpoint):
                        self.assertEqual(attack._reach_platform(
                            self.reader, Mock(), initial, goal, planner, SnapshotChanged, self.player, 60,
                            battle_route=True, combat=MojinCombat(log=Mock())), goal)
                    self.assertTrue(paused)
                    self.assertEqual([item[0] for item in self.trace if item[2] == 'turn'],
                                     [10, 20] if native else [10])

    def test_initial_handoff_after_real_pause_resamples_before_using_old_enemy(self):
        for native in (False, True):
            with self.subTest(native=native):
                self.configure_travel_actor(native)
                self.player.paused = True
                self.player._poll_guards = Mock(return_value=False)
                self.player._settle_after_guard = Mock()
                self.player._between_actions = Mock()

                def wait_while_paused():
                    if self.player.paused:
                        self.clock += 1.2
                        self.player.paused = False
                        return True
                    return False

                self.player.wait_while_paused = wait_while_paused
                goal = (400, 0, 0)
                self.current = initial = frame(10, enemy(1, (100, 0, 0)), angles=(0, 0))
                self.samples([frame(20, position=goal, angles=(0, 0)), frame(30, position=goal, angles=(0, 0))])
                with patch.object(attack, '_player_checkpoint', side_effect=PLAYER_CHECKPOINT):
                    self.assertEqual(attack._reach_platform(
                        self.reader, Mock(), initial, goal, Mock(), SnapshotChanged, self.player, 60,
                        battle_route=True, combat=MojinCombat(log=Mock())), goal)
                self.assertEqual(self.trace, [])

    def test_initial_handoff_after_real_guard_resamples_before_using_old_enemy(self):
        self.configure_travel_actor(False)
        guard_pending = [True]
        self.player._poll_guards = Mock(side_effect=lambda **_options: guard_pending.pop() if guard_pending else False)
        self.player._settle_after_guard = Mock()
        self.player._between_actions = Mock()
        goal = (400, 0, 0)
        self.current = initial = frame(10, enemy(1, (100, 0, 0)), angles=(0, 0))
        self.samples([frame(20, position=goal, angles=(0, 0)), frame(30, position=goal, angles=(0, 0))])
        with patch.object(attack, '_player_checkpoint', side_effect=PLAYER_CHECKPOINT):
            self.assertEqual(attack._reach_platform(
                self.reader, Mock(), initial, goal, Mock(), SnapshotChanged, self.player, 60,
                battle_route=True, combat=MojinCombat(log=Mock())), goal)
        self.assertEqual(self.trace, [])
