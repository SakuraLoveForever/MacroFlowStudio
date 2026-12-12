"""Navigation movement and gate dispatch regressions; no live input."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch, call

from macroflow.execution import ssjj_steering as steering
from macroflow.execution import ssjj_challenge_actions as challenge_actions
from macroflow.execution import zeustool_native_runner as native
from tests.test_ssjj_mojin_actions import actor, frame, SESSION, ORIGIN, EDGE
from tools import ssjj_mojin_actions as actions, ssjj_mojin_attack as attack


class MovementContractTests(TestCase):
    def test_late_response_stops_before_a_nonadjacent_sharp_corner(self):
        points = [(0, 0, 0), (300, 0, 0), (500, 0, 0), (500, 600, 0)]
        result = steering.ContinuousSteeringController().compute_turn_error(
            (100, 0, 0), 0, (1200, 0), points, 1, 1, response_seconds=.25)
        self.assertEqual(result.aim_point, points[2])

    def test_late_response_lookahead_never_crosses_a_required_stop(self):
        points = [(0, 0, 0), (300, 0, 0), (300, 500, 0)]
        control = steering.ContinuousSteeringController()
        result = control.compute_turn_error((0, 0, 0), 0, (1200, 0), points, 1, 1,
                                            required_indices=(1,), response_seconds=.25)
        self.assertEqual(result.aim_point, points[1])

    def test_late_response_cannot_cut_a_sharp_corner(self):
        points = [(0, 0, 0), (1000, 0, 0), (1000, 1000, 0)]
        result = steering.ContinuousSteeringController().compute_turn_error(
            (100, 0, 0), 0, (1200, 0), points, 1, 1, response_seconds=.25)
        self.assertEqual(result.aim_point, points[1])

    def test_explicit_red_door_uses_the_bound_gate_runner(self):
        self._dispatch(False, [{'position': [50, 0, 0]}])

    def test_source_gate_uses_the_bound_gate_runner(self):
        self._dispatch(True, [])

    def _dispatch(self, has_gate, doors):
        player = actor()
        battle = Mock()
        action = dict(type='ssjj_mojin_navigate', map_id=62, target=[100, 0, 0],
                      attack_at_goal=False, red_doors=doors)
        with (patch.object(actions, '_navigation_points', return_value=((100, 0, 0), ())),
              patch.object(actions, 'stop_mojin_aim'),
              patch.object(attack, '_check_player_stop'),
              patch.object(challenge_actions, 'challenge_battle_scope', return_value=nullcontext(battle)),
              patch.object(native, 'navigate_bound_gates', return_value='gate-result', create=True) as gate):
            self.assertEqual(actions._execute_mojin_action(
                player, action, expected_process=None, has_route_gates=has_gate), 'gate-result')
        gate.assert_called_once_with(player, battle, action)
        battle.navigate_route.assert_not_called()
        battle.navigate_and_fight.assert_not_called()

    def test_mojin_boss_switch_keeps_an_established_attack_pressed(self):
        mob = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        boss = SimpleNamespace(identity=2, boss=True, feet=(0, 100, 0))
        samples = iter([frame(10, enemies=(mob,)), frame(20, enemies=(boss,)),
                        frame(30, angles=(90, 0), enemies=(boss,)), frame(40, alive=False)])
        events = []
        sampled = [None]
        def read(*args, **kwargs):
            sampled[0] = next(samples)
            return sampled[0]
        def button(name, down):
            events.append((sampled[0].tick, down))
        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'send_button', side_effect=button),
              patch.object(attack, 'send_move_relative')):
            from threading import Event
            actions._aim_loop(actor(), Mock(), Mock(), SESSION, None, RuntimeError, Event())
        self.assertEqual(events, [(10, True), (40, False)])

    def test_stationary_navigation_retains_selected_body_part(self):
        for part in ('head', 'body', 'feet'):
            with self.subTest(part=part):
                feet = (ORIGIN[0] + 50, ORIGIN[1], ORIGIN[2])
                mob = SimpleNamespace(identity=1, boss=False, feet=feet,
                                      center=(feet[0], feet[1], feet[2] + 20))
                samples = [frame(10, camera=ORIGIN, enemies=(mob,)),
                           frame(20, camera=ORIGIN, enemies=(mob,)),
                           frame(30, camera=ORIGIN, playing=False)]
                with (patch.object(attack, 'read_frame', side_effect=samples) as read,
                      patch.object(attack, '_player_checkpoint', return_value=False),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(attack, 'sleep'),
                      patch.object(attack, 'aim_error', return_value=(0, 0)) as aim,
                      patch.object(attack, 'send_button') as button):
                    attack.run_attack(Mock(), Mock(), SESSION, 30, RuntimeError, player=actor(),
                                      platform=ORIGIN, panel_upgrades=False,
                                      aim_distance=100, target_point=part)
                self.assertTrue(aim.called)
                self.assertTrue(all(item.args[2] == attack.navigation_aim_point(mob, part)
                                    for item in aim.call_args_list))
                self.assertTrue(all(item.kwargs == ({} if part == 'feet' else {'target_point': part})
                                    for item in read.call_args_list))
                self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])

    def test_route_keeps_fire_if_live_nearby_mob_temporarily_lacks_selected_point(self):
        mob = SimpleNamespace(identity=1, boss=False, feet=(ORIGIN[0] + 50, *ORIGIN[1:]),
                              center=(ORIGIN[0] + 50, ORIGIN[1], ORIGIN[2] + 20))
        missing = SimpleNamespace(identity=2, boss=False, feet=mob.feet, center=None)
        samples = iter([frame(20, camera=ORIGIN, enemies=(mob,)),
                        frame(30, camera=ORIGIN, enemies=(missing,)),
                        frame(40, camera=ORIGIN, enemies=(missing,)),
                        frame(50, camera=ORIGIN), frame(60, position=EDGE)])
        tick = [None]
        events = []
        def read(*args, **kwargs):
            sample = next(samples)
            tick[0] = sample.tick
            return sample
        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack, 'aim_error', return_value=(0, 0)),
              patch.object(attack, 'send_button', side_effect=lambda name, down: events.append((tick[0], down))),
              patch.object(attack, 'follow_navigation_route')):
            attack._reach_platform(Mock(), Mock(), frame(10), EDGE, Mock(), RuntimeError, actor(),
                                   float('inf'), battle_route=True, engage_distance=100, aim_distance=100,
                                   target_point='body', algorithm='astar')
        self.assertEqual(events, [(20, True), (50, False)])
