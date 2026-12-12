import math
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from tools import ssjj_mojin_attack as attack
from tools import ssjj_mojin_dodge as dodge_tools


class MojinAttackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("macroflow.execution.ssjj_workspace_input.workspace_battle", return_value=None))

    def frame(self, tick, *, feet=(100, 0, 0), cursor_locked=True,
              alive=True, playing=True, session=(109000, 7), angles=(0, 0), hazards=(), position=(0, 0, 0)):
        target = SimpleNamespace(identity=1, feet=feet, center=(100, 0, 0), boss=False)
        return attack.BattleFrame(session, playing, alive, tick, cursor_locked,
                                  (0, 0, 0), angles, (-0.12, -0.12),
                                  (target,),
                                  position=position, grounded=True, hazards=hazards)

    def run_frames(self, frames, *, focus=None, stop=None, interrupt_pulse=False, dodge=None, trace=None):
        reader = Mock()
        if focus is not None:
            reader.is_foreground.side_effect = lambda: focus(current)
        button = Mock()
        move = Mock()
        clock = [0.0]
        frames = iter(frames)
        current = None

        def read(*_args):
            nonlocal current
            current = next(frames)
            if isinstance(current, Exception):
                raise current
            return current

        if trace is not None:
            button.side_effect = lambda *args: trace.append((current.tick, *args))
            move.side_effect = lambda *args: trace.append((current.tick, *args))

        def advance(seconds):
            if interrupt_pulse and button.call_args and button.call_args.args == ('left', True):
                raise KeyboardInterrupt
            clock[0] += seconds

        def key_down(key):
            return key == attack.VK_F12 and stop is not None and stop(current)

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'send_button', button),
              patch.object(attack, 'send_move_relative', move),
              patch.object(attack, 'desktop_key_down', side_effect=key_down),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=advance)):
            if interrupt_pulse:
                with self.assertRaises(KeyboardInterrupt):
                    attack.run_attack(reader, Mock(), (109000, 7), 0.48, RuntimeError, dodge)
            else:
                attack.run_attack(reader, Mock(), (109000, 7), 0.48, RuntimeError, dodge)
        return [item.args for item in button.call_args_list], move.call_args_list

    def test_holds_while_reaiming_and_releases_when_target_disappears(self):
        frames = [self.frame(100), self.frame(110), self.frame(120, feet=(100, 20, 0)),
                  self.frame(130, angles=(11.31, 0), feet=(100, 20, 0)),
                  self.frame(140, feet=None), self.frame(150, playing=False)]
        button, move = self.run_frames(frames)
        self.assertEqual(button, [('left', True), ('left', False)])
        self.assertEqual(len(move), 1)
        self.assertLess(move[0].args[0], 0)

    def test_plugin_route_can_keep_going_past_45_seconds_until_battle_deadline(self):
        player = SimpleNamespace(paused=False, _log_event=Mock())
        reader = Mock()
        clock = [0]

        def reach(_reader, _pve, _frame, _target, _dodge, _snapshot_changed, _player, deadline, **_options):
            self.assertEqual(deadline, 120)
            clock[0] = 46
            self.assertLess(clock[0], deadline)

        frames = [self.frame(10), self.frame(20, position=(100, 0, 0), feet=None),
                  attack._BattleEnded('结算', settled=True)]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform', side_effect=reach) as follow):
            self.assertTrue(attack.run_attack(reader, Mock(), (109000, 7), 120, ValueError, Mock(),
                                              player=player, platform=(100, 0, 0)))
        follow.assert_called_once()

    def test_aims_down_to_feet_before_firing(self):
        feet = (100, 0, -20)
        frames = [self.frame(100, feet=feet), self.frame(110, feet=feet),
                  self.frame(120, feet=feet, angles=(0, -11.31)),
                  self.frame(130, playing=False)]
        button, move = self.run_frames(frames)
        self.assertEqual(move, [call(0, 94)])
        self.assertEqual(button, [('left', True), ('left', False)])

    def test_full_turn_waits_for_both_axes_without_adding_input_on_partial_feedback(self):
        feet = (0, -100, -100)
        trace = []
        frames = [self.frame(100, feet=feet, angles=(170, 0)),
                  self.frame(110, feet=feet, angles=(170, 0)),
                  self.frame(120, feet=feet, angles=(175, -45)),
                  self.frame(130, feet=feet, angles=(270, -45)),
                  self.frame(140, playing=False)]
        self.run_frames(frames, trace=trace)
        self.assertEqual(trace, [(100, -833, 375), (130, 'left', True), (140, 'left', False)])

    def test_waits_for_static_target_alignment_at_rounding_boundary(self):
        yaw = math.radians(90.05)
        feet = (100 * math.cos(yaw), 100 * math.sin(yaw), 0)
        trace = []
        frames = [self.frame(100, feet=feet), self.frame(110, feet=feet),
                  self.frame(120, feet=feet, angles=(89.28, 0)),
                  self.frame(130, feet=feet, angles=(90, 0)),
                  self.frame(140, playing=False)]
        self.run_frames(frames, trace=trace)
        self.assertEqual(trace, [(100, -750, 0), (130, 'left', True), (140, 'left', False)])

    def test_holds_left_across_aligned_frames_until_target_disappears(self):
        trace = []
        frames = [self.frame(tick) for tick in (100, 110, 120, 130)]
        frames += [self.frame(140, feet=None), self.frame(150, playing=False)]
        self.run_frames(frames, trace=trace)
        self.assertEqual(trace, [(100, 'left', True), (140, 'left', False)])

    def test_partial_turn_can_correct_after_both_axes_have_settled(self):
        with patch.object(attack, 'monotonic', return_value=0):
            turn = attack._turn_to_feet(self.frame(1), (90, -45), Mock())
        self.assertTrue(turn.awaiting((0, -30), .02))
        self.assertTrue(turn.awaiting((0, -30), .12))
        self.assertTrue(turn.awaiting((60, -30), .14))
        self.assertTrue(turn.awaiting((60, -30), .18))
        self.assertFalse(turn.awaiting((60, -30), .22))

    def test_turn_without_progress_keeps_the_existing_response_deadline(self):
        with patch.object(attack, 'monotonic', return_value=0):
            turn = attack._turn_to_feet(self.frame(1), (90, -45), Mock())
        for elapsed in (.02, .10, .18, .3, .9):
            self.assertTrue(turn.awaiting((0, 0), elapsed))
        with self.assertRaisesRegex(RuntimeError, '未确认鼠标转向'):
            turn.awaiting((0, 0), 1.0)

    def test_partial_turn_reaches_first_fire_within_three_tenths_of_a_second(self):
        feet = (0, 100, -100)
        trace = []
        samples = [self.frame(1, feet=feet)]
        samples += [self.frame(tick, feet=feet, angles=(60, -30)) for tick in range(2, 21)]
        samples += [self.frame(21, feet=feet, angles=(90, -45)), self.frame(22, playing=False)]
        self.run_frames(samples, trace=trace)
        self.assertEqual(trace, [(1, -750, 375), (20, -250, 125),
                                 (21, 'left', True), (22, 'left', False)])

    def test_rejected_process_turn_does_not_create_pending_feedback(self):
        route = Mock()
        route.turn.return_value = False
        self.assertIsNone(attack._turn_to_feet(self.frame(1), (90, 0), route))

    def test_rejected_process_fire_does_not_claim_held_left_button(self):
        route = Mock()
        route.combat.return_value = False
        left = attack._LeftButtonLease(lambda: True, lambda: False, route)
        try:
            left.hold()
            self.assertFalse(left.held)
        finally:
            left.close()

    def test_empty_duplicate_frame_releases_held_fire_immediately(self):
        trace = []
        self.run_frames([self.frame(100), self.frame(110), self.frame(110, feet=None),
                         self.frame(120, playing=False)], trace=trace)
        self.assertEqual(trace, [(100, 'left', True), (110, 'left', False)])

    def test_menu_stale_death_error_and_match_end_release(self):
        cases = [self.frame(120, cursor_locked=False), self.frame(120, alive=False),
                 RuntimeError('changed during read'), self.frame(120, playing=False),
                 self.frame(120, session=(109000, 9))]
        for unsafe in cases:
            with self.subTest(unsafe=unsafe):
                frames = [self.frame(100), self.frame(110), unsafe, self.frame(130, playing=False)]
                button, move = self.run_frames(frames)
                self.assertEqual(button, [('left', True), ('left', False)])
                self.assertEqual(move, [])
        button, move = self.run_frames([self.frame(100)] * 100)
        self.assertEqual(button, [('left', True), ('left', False)])
        self.assertEqual(move, [])

    def test_focus_loss_and_f12_release_held_fire(self):
        for loses_focus in (True, False):
            with self.subTest(loses_focus=loses_focus):
                trigger = lambda frame: frame is not None and frame.tick == 120
                options = {'focus': lambda frame: not trigger(frame)} if loses_focus else {'stop': trigger}
                frames = [self.frame(100), self.frame(110), self.frame(120), self.frame(130, playing=False)]
                button, move = self.run_frames(frames, **options)
                self.assertEqual(button, [('left', True), ('left', False)])
                self.assertEqual(move, [])

    def test_standalone_exact_pid_activation_checks_f12_without_player(self):
        reader = Mock(pid=123)
        reader.is_foreground.return_value = False
        reader.activate.side_effect = lambda: setattr(reader.is_foreground, 'return_value', True)
        connection = Mock(__enter__=Mock(return_value=reader), __exit__=Mock(return_value=False))
        plugin = SimpleNamespace(__name__='memory', SSJJReader=Mock(return_value=connection))

        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                reader.reset_mock()
                reader.is_foreground.return_value = False
                with (patch.object(attack, 'desktop_key_down', return_value=stopped),
                      patch.object(attack, 'import_plugin', return_value=plugin),
                      patch.object(attack, 'import_module', return_value=Mock()),
                      patch.object(attack, 'verify_input_files', side_effect=RuntimeError('input check'))):
                    if stopped:
                        attack._run_session(attack=True, seconds=60, log=Mock(), expected_pid=123)
                        reader.activate.assert_not_called()
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'input check'):
                            attack._run_session(attack=True, seconds=60, log=Mock(), expected_pid=123)
                        reader.activate.assert_called_once_with()

    def test_ctrl_c_during_pulse_releases_button(self):
        button, move = self.run_frames([self.frame(100), self.frame(110)], interrupt_pulse=True)
        self.assertEqual(button, [('left', True), ('left', False)])
        self.assertEqual(move, [])

    def test_in_range_hazard_preempts_firing_without_navigation(self):
        hazards = (dodge_tools.Hazard(39, (0, 0, 0), 1000),)
        frames = [self.frame(100, hazards=hazards), self.frame(110, hazards=hazards),
                  self.frame(120, playing=False)]
        self.assertEqual(self.run_frames(frames), ([], []))

    def test_validated_escape_preempts_aim_and_fire(self):
        hazards = (dodge_tools.Hazard(41, (0, 0, 0), 1000),)
        dodge = Mock()
        dodge.choose.return_value = dodge_tools.Escape((ord('W'),), (1250, 0, 0), 1250)
        frames = [self.frame(100, hazards=hazards), self.frame(110, hazards=hazards),
                  self.frame(120, playing=False)]
        with patch.object(dodge_tools, 'send_key') as keys:
            self.assertEqual(self.run_frames(frames, dodge=dodge), ([], []))
        self.assertEqual(keys.call_args_list, [call(ord('W'), True), call(ord('W'), False)])


if __name__ == '__main__':
    unittest.main()
