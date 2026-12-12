import math
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from macroflow.execution.mojin_combat import MojinCombat
from macroflow.execution.player import MacroPlayer
from macroflow.execution.python_script import ScriptContext, _request
from tools import ssjj_mojin_attack as attack


SESSION = (109000, 7)
ORIGIN = (0, 0, 0)


def enemy(identity, feet, *, boss=False):
    return SimpleNamespace(identity=identity, feet=feet, boss=boss)


def frame(tick, *enemies, position=ORIGIN, angles=(0, 0), playing=True):
    return attack.BattleFrame(SESSION, playing, True, tick, True, ORIGIN, angles,
                              (-.12, -.12), enemies, position, True, settled=not playing)


class MojinCombatProfileTests(TestCase):
    def test_named_options_cross_existing_player_request(self):
        settings = dict(travel_distance=100, station_distance=8000, clear_wait=.5,
                        auto_attack=False, auto_fire=True, show_aim=True,
                        normal_actions=(('1', 100),), boss_actions=(('2', 50),))
        connection = Mock()
        connection.recv.return_value = True, True
        self.assertTrue(ScriptContext(connection, None).run_mojin_battle(**settings))
        request = {'combat_options': settings}
        connection.send.assert_called_once_with(('run_mojin_battle', request))

        player = Mock()
        with patch.object(attack, 'run_mojin_plugin', return_value=True) as run:
            self.assertTrue(_request('run_mojin_battle', request, player, None, set(), 0, {}))
        player._stop_mojin_aim.assert_called_once()
        run.assert_called_once_with(player, **request)

    def run_attack_frames(self, frames, *, events=None, **options):
        player = SimpleNamespace(paused=False, _log_event=Mock())
        combat = MojinCombat(log=player._log_event, **options)
        events = Mock() if events is None else events
        buttons, turn, key = events.button, events.turn, events.key
        clock = [0.0]

        def advance(seconds):
            clock[0] += seconds

        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'send_button', buttons),
              patch.object(attack, 'send_move_relative', turn),
              patch.object(attack, 'send_key', key),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=advance)):
            self.assertTrue(attack.run_attack(Mock(), Mock(), SESSION, 60, ValueError,
                                              player=player, combat=combat))
        return buttons, turn, key, player._log_event

    def test_station_obeys_three_independent_switches(self):
        inside = enemy(1, (100, 20, 0))
        beyond = enemy(2, (8001, 0, 0))
        settle = frame(50, playing=False)
        run = [frame(10, beyond), frame(20, beyond), frame(30, inside), frame(40, inside), settle]
        buttons, turn, _, log = self.run_attack_frames(
            run, station_distance=8000, auto_attack=False, auto_fire=True, show_aim=True,
        )
        buttons.assert_not_called()
        turn.assert_not_called()
        self.assertEqual(sum('瞄准目标' in item.args[0] for item in log.call_args_list), 1)

        aligned = enemy(1, (100, 0, 0))
        buttons, turn, _, log = self.run_attack_frames(
            [frame(10, aligned), frame(20, aligned), settle],
            station_distance=8000, auto_attack=False, auto_fire=True, show_aim=False,
        )
        self.assertEqual(buttons.call_args_list, [call('left', True), call('left', False)])
        turn.assert_not_called()
        self.assertFalse(any('瞄准目标' in item.args[0] for item in log.call_args_list))

        buttons, turn, _, _ = self.run_attack_frames(
            [frame(10, inside), frame(20, inside), settle],
            auto_attack=True, auto_fire=False, show_aim=False,
        )
        turn.assert_called_once()
        buttons.assert_not_called()

    def test_moving_target_waits_for_fresh_alignment_after_each_turn_ack(self):
        def at_bearing(angle):
            radians = math.radians(angle)
            return enemy(1, (100 * math.cos(radians), 100 * math.sin(radians), 0))

        events = Mock()
        self.run_attack_frames([
            frame(10, at_bearing(10)), frame(20, at_bearing(10)), frame(30, at_bearing(20), angles=(10, 0)),
            frame(40, at_bearing(30), angles=(20, 0)), frame(50, at_bearing(40), angles=(30, 0)),
            frame(55, at_bearing(40), angles=(40, 0)), frame(60, playing=False),
        ], events=events, station_distance=200)
        self.assertEqual(events.mock_calls, [call.turn(-83, 0)] * 4
                         + [call.button('left', True), call.button('left', False)])

    def test_turn_confirmation_ignores_repeated_ticks_and_target_that_left_range(self):
        near = enemy(1, (100, 100, 0))
        outside = enemy(1, (300, 300, 0))
        events = Mock()
        self.run_attack_frames([
            frame(10, near), frame(20, near), frame(20, near, angles=(45, 0)),
            frame(30, outside, angles=(45, 0)), frame(40, playing=False),
        ], events=events, station_distance=200)
        self.assertEqual(events.mock_calls, [call.turn(-375, 0)])

    def test_station_selects_cooldowns_by_enemy_kind(self):
        ordinary = enemy(1, (100, 0, 0))
        boss = enemy(2, (100, 0, 0), boss=True)
        frames = ([frame(tick, ordinary) for tick in range(1, 30)]
                  + [frame(tick, boss) for tick in range(30, 40)] + [frame(40, playing=False)])
        buttons, turn, key, _ = self.run_attack_frames(
            frames, auto_attack=False, auto_fire=False, normal_actions=(('1', 100), ('2', 50)),
            boss_actions=(('E', 40),), normal_cooldown=10, boss_cooldown=10,
        )
        self.assertEqual(key.call_args_list, [call(49, True), call(49, False),
                                             call(50, True), call(50, False),
                                             call(69, True), call(69, False)])
        buttons.assert_not_called()
        turn.assert_not_called()

    def test_range_is_three_dimensional_and_checks_actual_attack_capability(self):
        inside, high = enemy(1, (60, 0, 20)), enemy(2, (60, 0, 90))
        sample = frame(1, inside, high)
        combat = MojinCombat(log=Mock(), travel_distance=100, station_distance=8000)
        self.assertEqual(combat.enemies(sample, travelling=True), (inside,))
        self.assertEqual(combat.enemies(sample, travelling=False), (inside, high))
        self.assertTrue(combat.can_interrupt(inside, aligned=False, now=0))
        passive = MojinCombat(log=Mock(), travel_distance=100, auto_attack=True, auto_fire=False)
        self.assertFalse(passive.can_interrupt(inside, aligned=True, now=0))

    def test_queue_cancel_releases_the_current_key_without_starting_the_next(self):
        combat = MojinCombat(log=Mock(), normal_actions=(('1', 100), ('2', 100)))
        key = Mock()
        self.assertTrue(combat.tick_actions(enemy(1, (70, 0, 0)), 0, key, timed_release=False))
        combat.cancel_actions()
        self.assertEqual(key.call_args_list, [call(49, True), call(49, False)])

    def test_travel_enemy_handoff_resumes_only_the_unfinished_route_after_clear(self):
        waypoint, resumed, goal = (200, 0, 0), (215, 0, 0), (400, 0, 0)
        near = enemy(1, (240, 0, 0))
        moving = enemy(1, (240, 40, 0))
        moved = enemy(1, (240, 50, 0))
        confirmed_yaw = math.degrees(math.atan2(40, 240))
        moved_yaw = math.degrees(math.atan2(50, 240))
        beyond = enemy(2, (330, 0, 0))
        profile = MojinCombat(log=Mock(), travel_distance=100, station_distance=8000, clear_wait=.06)
        reader, events = Mock(), Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(map_id=109000, dead=False, position=ORIGIN, yaw=0, pitch=0)
        player = MacroPlayer()
        times = []
        clock = [0.0]

        def plan(request, _checkpoint):
            start, (target,) = request['start'], request['exits']
            return {'target': list(target), 'points': [start, target]}

        def drive(context, route, **options):
            times.append(clock[0])
            events.walk(tuple(route.points))
            context.move(forward=True)
            if events.walk.call_count == 1:
                options['on_progress'](SimpleNamespace(position=waypoint), 2)
                clock[0] += .11
                context.move(forward=True)
            return SimpleNamespace(client_time=130)

        samples = [frame(10), frame(20), frame(25, beyond),
                   frame(30, near, beyond, position=waypoint), frame(40, moving, beyond, position=resumed),
                   frame(45, moved, beyond, position=resumed, angles=(confirmed_yaw, 0)),
                   frame(46, moved, beyond, position=resumed, angles=(moved_yaw, 0)),
                   frame(50, beyond, position=resumed), frame(60, near, beyond, position=resumed),
                   frame(70, beyond, position=resumed), frame(80, beyond, position=resumed),
                   *[frame(tick, beyond, position=resumed) for tick in range(90, 171, 10)],
                   frame(180), frame(190, position=goal)]

        def advance(seconds):
            clock[0] += seconds

        def fire(*args):
            self.assertNotIn(87, player._held_keys)
            events.button(*args)

        dodge = Mock(geometry='geometry')
        dodge.worker.request.side_effect = plan
        with (patch.object(attack, 'read_frame', side_effect=samples),
              patch.object(attack, 'follow_navigation_route', side_effect=drive),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=advance),
              patch.object(attack, 'send_button', side_effect=fire),
              patch.object(attack, 'send_move_relative', events.turn),
              patch('macroflow.input.wininput.send_key', events.key)):
            self.assertEqual(attack._reach_platform(
                reader, Mock(), frame(0), goal, dodge, ValueError, player, 20,
                waypoints=(waypoint,), battle_route=True, algorithm='astar', combat=profile,
            ), goal)

        self.assertGreaterEqual(times[1], .11 + .06)
        self.assertEqual(events.mock_calls, [call.walk((ORIGIN, waypoint, goal)),
                                             call.key(87, True), call.key(87, False),
                                             call.button('left', True),
                                             call.turn(round(confirmed_yaw / -.12), 0),
                                             call.turn(round((moved_yaw - confirmed_yaw) / -.12), 0),
                                             call.button('left', False),
                                             call.button('left', True), call.button('left', False),
                                             call.walk((resumed, goal)), call.key(87, True), call.key(87, False)])

    def test_display_only_reports_nearest_travel_target_without_taking_over(self):
        goal = (400, 0, 0)
        near, farther = enemy(1, (80, 0, 0)), enemy(2, (90, 0, 0))
        log = Mock()
        profile = MojinCombat(log=log, travel_distance=100, auto_attack=False, auto_fire=False, show_aim=True)
        reader, events = Mock(), Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(map_id=109000, dead=False, position=ORIGIN, yaw=0, pitch=0)
        player = MacroPlayer()
        clock = [0.0]

        def drive(context, route, **_options):
            events.walk(tuple(route.points))
            context.move(forward=True)
            clock[0] += .11
            context.move(forward=True)
            return SimpleNamespace(client_time=100)

        samples = [frame(10), frame(20), frame(30, farther, near), frame(40), frame(110, position=goal)]
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(goal), 'points': [ORIGIN, goal]}
        with (patch.object(attack, 'read_frame', side_effect=samples),
              patch.object(attack, 'follow_navigation_route', side_effect=drive),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'send_button', events.button),
              patch.object(attack, '_turn_to_feet', events.turn),
              patch.object(attack, 'send_key', events.combat_key),
              patch('macroflow.input.wininput.send_key', events.key)):
            self.assertEqual(attack._reach_platform(
                reader, Mock(), frame(0), goal, dodge, ValueError, player, 20,
                battle_route=True, algorithm='astar', combat=profile,
            ), goal)

        self.assertEqual(log.call_args_list, [call('赶路瞄准目标：小怪 1，距离 80。'), call('赶路瞄准目标已清空。')])
        self.assertEqual(events.mock_calls, [call.walk((ORIGIN, goal)), call.key(87, True), call.key(87, False)])
