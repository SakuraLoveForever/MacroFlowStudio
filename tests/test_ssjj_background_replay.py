import copy
import io
import json
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.execution.ssjj_background_replay import (
    BattleReplayConversionError,
    convert_battle_replay,
)
from macroflow.execution.player.control import PlaybackStopped
from tools.ssjj_background_replay import main


class BattleReplayConversionTests(unittest.TestCase):
    def test_flat_recording_preserves_timeline_and_inputs(self):
        actions = [
            {'type': 'key', 'vk': 160, 'down': True, 'recorded_at_ms': 0.0},
            {'type': 'mouse_move', 'mode': 'relative', 'dx': 7, 'dy': -2,
             'recorded_at_ms': 11.75, 'delay_ms': 12},
            {'type': 'mouse_button', 'mode': 'relative', 'button': 'left', 'down': True,
             'x': 640, 'y': 480, 'recorded_at_ms': 25.25},
            {'type': 'mouse_button', 'mode': 'relative', 'button': 'left', 'down': False,
             'x': 640, 'y': 480, 'recorded_at_ms': 140.5},
            {'type': 'key', 'vk': 160, 'down': False, 'recorded_at_ms': 155.75},
        ]
        original = copy.deepcopy(actions)

        converted = convert_battle_replay(actions)

        self.assertEqual(actions, original)
        self.assertEqual([step['type'] for step in converted], [
            'battle_key', 'battle_turn', 'battle_fire', 'battle_fire', 'battle_key',
        ])
        self.assertEqual([step['recorded_at_ms'] for step in converted],
                         [step['recorded_at_ms'] for step in original])
        self.assertEqual((converted[0]['vk'], converted[0]['battle_vk']), (160, 16))
        self.assertEqual((converted[1]['dx'], converted[1]['dy'], converted[1]['delay_ms']),
                         (7, -2, 12))
        self.assertEqual((converted[1]['steps'], converted[1]['duration_ms']), (1, 0))
        self.assertEqual([converted[index]['down'] for index in (0, 2, 3, 4)],
                         [True, True, False, False])

    def test_folded_recording_keeps_group_and_press_durations(self):
        group = {'type': 'recorded_input', 'action_id': 'group-id', 'delay_ms': 5, 'steps': [
            {'type': 'key_press', 'vk': 87, 'hold_ms': 400},
            {'type': 'delay', 'ms': 65},
            {'type': 'turn', 'dx': -36, 'dy': 8, 'steps': 4, 'duration_ms': 50,
             'pulse_started_at_ms': 420.5, 'pulse_duration_ms': 47.25},
            {'type': 'click', 'pos_mode': 'current', 'button': 'left', 'hold_ms': 120},
        ]}

        converted, = convert_battle_replay(group)
        steps = converted['steps']

        self.assertEqual((converted['type'], converted['action_id'], converted['delay_ms']),
                         ('recorded_input', 'group-id', 5))
        self.assertEqual([step['type'] for step in steps], [
            'battle_key_press', 'delay', 'battle_turn', 'battle_fire_press',
        ])
        self.assertEqual((steps[0]['battle_vk'], steps[0]['hold_ms'], steps[1]['ms']), (87, 400, 65))
        self.assertEqual((steps[2]['steps'], steps[2]['pulse_started_at_ms'],
                          steps[2]['pulse_duration_ms'], steps[3]['hold_ms']), (4, 420.5, 47.25, 120))
        self.assertEqual(group['steps'][0]['type'], 'key_press')

    def test_key_sequence_retains_explicit_wait_and_settings(self):
        action = {'type': 'key_sequence', 'keys': 'W[延时:20][左键]2',
                  'interval_enabled': True, 'interval_ms': 25,
                  'cycle_interval_enabled': True, 'cycle_interval_s': 1.5}

        converted, = convert_battle_replay([action])

        self.assertEqual((converted['interval_ms'], converted['cycle_interval_s']), (25, 1.5))
        self.assertEqual([step['type'] for step in converted['steps']], [
            'battle_key_press', 'delay', 'battle_fire_press', 'battle_key_press',
        ])
        self.assertEqual(converted['steps'][1]['ms'], 20)

    def test_unsupported_input_reports_original_location_without_converting_it(self):
        inputs = [
            ({'type': 'mouse_move', 'mode': 'absolute', 'x': 32, 'y': 44}, '绝对坐标'),
            ({'type': 'mouse_button', 'mode': 'absolute', 'button': 'left'}, '绝对坐标'),
            ({'type': 'mouse_button', 'mode': 'relative', 'button': 'right'}, '左键'),
            ({'type': 'click', 'pos_mode': 'fixed', 'button': 'left'}, '坐标点击'),
            ({'type': 'key_press', 'vk': 13}, '13'),
            ({'type': 'scroll', 'dy': 1}, 'scroll'),
            (None, '动作对象'),
        ]
        for action, reason in inputs:
            with self.subTest(action=action):
                sequence = [{'type': 'delay', 'ms': 10}, {'type': 'recorded_input', 'steps': [
                    {'type': 'key', 'vk': 87}, action,
                ]}]
                before = copy.deepcopy(sequence)
                with self.assertRaisesRegex(BattleReplayConversionError, rf'动作 2\.2：.*{reason}'):
                    convert_battle_replay(sequence)
                self.assertEqual(sequence, before)

    def test_unsupported_key_sequence_token_reports_token_index(self):
        with self.assertRaisesRegex(BattleReplayConversionError, r'动作 1\.2：.*左键'):
            convert_battle_replay([{'type': 'key_sequence', 'keys': 'W[右键]'}])

    def test_preview_rejects_unsupported_source_row_before_later_rows(self):
        with TemporaryDirectory() as folder:
            script = Path(folder, 'recording.json')
            script.write_text(json.dumps({'actions': [
                {'type': 'key', 'vk': 87},
                {'type': 'ssjj_mojin_aim_stop'},
                {'type': 'click', 'pos_mode': 'fixed', 'x': 20, 'y': 30},
            ]}), encoding='utf-8')
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr), self.assertRaises(SystemExit) as exc:
                main([str(script)])
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(stdout.getvalue(), '')
            self.assertIn('动作 2：战斗回放不支持动作 \'ssjj_mojin_aim_stop\'', stderr.getvalue())


class ReplayChannel:
    def __init__(self, *, accept=True, pause_at=None):
        self.now = 0.
        self.events = []
        self.accept, self.pause_at = accept, pause_at
        self.player = SimpleNamespace(paused=False, stop_event=self)
        self.turn_id = 0
        self.turn_ready_at = 0.
        self.last_turn = None
        self.stopped = False

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.now += seconds
        if self.pause_at is not None and self.now >= self.pause_at:
            self.player.paused = True
        return False

    def replay_status(self):
        frames = int(self.now / .01) if self.accept else 0
        if self.accept and self.turn_id and self.now >= self.turn_ready_at:
            self.last_turn = self.turn_id
        return {'frames': frames, 'lastTurn': self.last_turn}

    def validate_replay(self):
        pass

    def key(self, vk, down):
        self.events.append((round(self.now, 3), 'key', vk, down))

    def combat(self, *, fire, lease_ms):
        self.events.append((round(self.now, 3), 'fire', fire))
        return True

    def release_combat(self):
        self.events.append((round(self.now, 3), 'fire', False))

    def turn(self, dx, dy):
        self.turn_id += 1
        self.turn_ready_at = self.now + .02
        self.events.append((round(self.now, 3), 'turn', dx, dy))
        return self.turn_id

    def release(self):
        self.events.append((round(self.now, 3), 'release'))


class BattleReplayExecutionTests(unittest.TestCase):
    @staticmethod
    def run_replay(channel, actions):
        from macroflow.execution import ssjj_background_replay as replay
        with patch.object(replay, 'monotonic', new=lambda: channel.now):
            replay.run_battle_replay(actions, channel)

    def test_hold_is_renewed_and_release_keeps_recorded_deadline(self):
        channel = ReplayChannel()
        self.run_replay(channel, [
            {'type': 'key', 'vk': 87, 'down': True, 'recorded_at_ms': 0},
            {'type': 'key', 'vk': 87, 'down': False, 'recorded_at_ms': 460},
        ])
        downs = [event[0] for event in channel.events if event[1:] == ('key', 87, True)]
        self.assertGreaterEqual(len(downs), 4)
        self.assertTrue(all(0 < b - a < .15 for a, b in zip(downs, downs[1:])))
        self.assertEqual(channel.events[-2:], [(0.46, 'key', 87, False), (0.46, 'release')])

    def test_short_fire_and_consecutive_turns_are_dispatched_in_order(self):
        channel = ReplayChannel()
        self.run_replay(channel, {'type': 'recorded_input', 'steps': [
            {'type': 'turn', 'dx': 12, 'dy': 0, 'duration_ms': 0, 'recorded_at_ms': 0},
            {'type': 'turn', 'dx': -3, 'dy': -2, 'duration_ms': 0, 'recorded_at_ms': 1},
            {'type': 'click', 'pos_mode': 'current', 'hold_ms': 1, 'recorded_at_ms': 2},
        ]})
        self.assertEqual([event[1:] for event in channel.events], [
            ('turn', 12, 0), ('turn', -3, -2), ('fire', True), ('fire', False), ('release',),
        ])
        self.assertGreaterEqual(round(channel.events[1][0] - channel.events[0][0], 3), .02)
        self.assertGreaterEqual(round(channel.events[3][0] - channel.events[2][0], 3), .02)

    def test_stalled_replay_and_pause_both_release(self):
        press = {'type': 'key_press', 'vk': 87, 'hold_ms': 1500}
        no_frames = ReplayChannel(accept=False)
        with self.assertRaisesRegex(RuntimeError, '战斗输入帧'):
            self.run_replay(no_frames, [press])
        self.assertEqual(no_frames.events[-1][1:], ('release',))

        pausing = ReplayChannel(pause_at=.05)
        with self.assertRaises(PlaybackStopped):
            self.run_replay(pausing, [press])
        self.assertEqual(pausing.events[-1][1:], ('release',))
        self.assertTrue(pausing.is_set())

    def test_player_keeps_a_flat_hold_through_delay_and_plays_folded_turn(self):
        from macroflow.execution import ssjj_background_replay as replay
        from macroflow.execution.background_policy import apply_policy
        from macroflow.execution.player import MacroPlayer, core

        channel = ReplayChannel()
        player = MacroPlayer()
        apply_policy(player, {'background_no_focus': True})
        sequence_states = []
        player.on_key_sequence_state = lambda active, cycle: sequence_states.append((active, cycle))
        guard_polls = []

        def poll_guard():
            guard_polls.append(round(channel.now, 3))
            channel.wait(.2)

        player.on_guard_poll = poll_guard

        def clock():
            # Core's long-wait loop can check sub-float residuals as it measures slices.
            channel.now += .000001
            return channel.now

        @contextmanager
        def open_replay(owner, hwnd, pid):
            self.assertEqual((owner, hwnd, pid), (player, 70, 71))
            channel.wait(.4)
            runner = replay.BattleReplay(channel)
            try:
                yield runner
            finally:
                runner.release()

        with (patch('macroflow.execution.private_execution.private_execution_requested', return_value=False),
              patch.object(core, 'is_window', return_value=True),
              patch.object(core, 'activate_window') as activate,
              patch.object(core, 'send_key') as os_key,
              patch.object(core, 'send_move_relative') as os_move,
              patch.object(core.time, 'perf_counter', new=clock),
              patch.object(player, '_track_page', side_effect=lambda: channel.wait(.2)) as track_page,
              patch.object(replay, 'bound_battle_pid', return_value=71),
              patch.object(replay, 'open_player_battle_replay', side_effect=open_replay) as opener,
              patch.object(replay, 'monotonic', new=lambda: channel.now)):
            player.play([
                {'type': 'key', 'vk': 87, 'down': True, 'recorded_at_ms': 0},
                {'type': 'key', 'vk': 87, 'down': False, 'recorded_at_ms': 325},
                {'type': 'recorded_input', 'steps': [
                    {'type': 'mouse_move', 'mode': 'relative', 'dx': 4, 'dy': -2},
                ]},
                {'type': 'key_sequence', 'keys': 'A'},
            ], hwnd=70)

        pressed_at = next(event[0] for event in channel.events if event[1:] == ('key', 87, True))
        released_at = next(event[0] for event in channel.events if event[1:] == ('key', 87, False))
        self.assertAlmostEqual(released_at - pressed_at, .325, places=3)
        self.assertGreaterEqual(sum(event[1:] == ('key', 87, True) for event in channel.events), 3)
        self.assertEqual([event[1:] for event in channel.events[-5:]], [
            ('key', 87, False), ('turn', 4, -2), ('key', 65, True), ('key', 65, False), ('release',),
        ])
        self.assertEqual(sequence_states, [(True, 0.0), (False, 0.0)])
        self.assertFalse(any(pressed_at < instant < released_at for instant in guard_polls))
        self.assertTrue(any(instant >= released_at for instant in guard_polls))
        opener.assert_called_once()
        activate.assert_not_called()
        os_key.assert_not_called()
        os_move.assert_not_called()
        track_page.assert_not_called()

    def test_player_mixes_background_keys_with_one_foreground_coordinate_click(self):
        from unittest.mock import Mock
        from macroflow.execution import ssjj_background_replay as replay
        from macroflow.execution.background_policy import apply_policy, player_no_focus
        from macroflow.execution.player import MacroPlayer, core, window

        events = []
        player = MacroPlayer()
        apply_policy(player, {'background_no_focus': True})
        front = False

        @contextmanager
        def open_replay(*_):
            events.append('background-open')
            try:
                yield SimpleNamespace(holding=False, wait=Mock(),
                                      execute=lambda row: events.append(('background-key', row['battle_vk'])))
            finally:
                events.append('background-close')

        def activate(hwnd):
            nonlocal front
            events.append(('foreground', hwnd))
            front = True
            return True

        actions = [{'type': 'recorded_input', 'steps': [
            {'type': 'key_press', 'vk': 87, 'hold_ms': 0},
            {'type': 'click', 'x': 100, 'y': 200, 'hold_ms': 0},
            {'type': 'key_press', 'vk': 65, 'hold_ms': 0},
        ]}]
        with (patch('macroflow.execution.private_execution.private_execution_requested', return_value=False),
              patch.object(core, 'is_window', return_value=True),
              patch.object(window, 'is_window', return_value=True),
              patch.object(window, 'activate_window', side_effect=activate),
              patch.object(window, 'is_window_process_foreground', side_effect=lambda _hwnd: front),
              patch.object(replay, 'bound_battle_pid', return_value=71),
              patch.object(replay, 'open_player_battle_replay', side_effect=open_replay),
              patch.object(core, 'send_key') as os_key,
              patch.object(core, 'send_move_absolute', side_effect=lambda x, y: events.append(('move', x, y))),
              patch.object(core, 'send_button', side_effect=lambda button, down: events.append((button, down))),
              patch.object(player, '_park_mouse_after_click')):
            player.play(actions, hwnd=70)
        self.assertEqual(events, ['background-open', ('background-key', 87), 'background-close',
                                  ('foreground', 70), ('move', 100, 200), ('left', True), ('left', False),
                                  'background-open', ('background-key', 65), 'background-close'])
        self.assertTrue(player_no_focus(player))
        os_key.assert_not_called()

    def test_player_receipt_failure_is_terminal(self):
        from macroflow.execution import ssjj_background_replay as replay
        from macroflow.execution.background_policy import NoFocusError, apply_policy
        from macroflow.execution.player import MacroPlayer, core

        channel = ReplayChannel(accept=False)
        player = MacroPlayer()
        apply_policy(player, {'background_no_focus': True})

        @contextmanager
        def open_replay(*_):
            runner = replay.BattleReplay(channel)
            try:
                yield runner
            finally:
                runner.release()

        with (patch('macroflow.execution.private_execution.private_execution_requested', return_value=False),
              patch.object(core, 'is_window', return_value=True),
              patch.object(core, 'send_key') as os_key,
              patch.object(replay, 'bound_battle_pid', return_value=71),
              patch.object(replay, 'open_player_battle_replay', side_effect=open_replay),
              patch.object(replay, 'monotonic', new=lambda: channel.now)):
            with self.assertRaisesRegex(NoFocusError, '战斗输入帧'):
                player.play([{'type': 'key_press', 'vk': 87, 'hold_ms': 100}], hwnd=70)

        self.assertEqual(channel.events[-1][1:], ('release',))
        self.assertFalse(player.running)
        os_key.assert_not_called()
