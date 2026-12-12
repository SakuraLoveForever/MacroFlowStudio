"""Continuous challenge recording preserves geometry and observed event sites."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_challenge_recording as recording
from macroflow.execution.ssjj_challenge_progress import ChallengeObservation


def pose(tick, xyz, grounded=True, **values):
    return SimpleNamespace(map_id=83, client_time=tick, position=xyz, on_ground=grounded,
                           yaw=0, dead=False, **values)


def point(tick, xyz, grounded=True, markers=()):
    return recording.RecordedPoint(tuple(xyz), tick, grounded, None, markers)


class SimplifiedRecordingTests(TestCase):
    def test_keeps_first_and_last_and_removes_near_flat_straight_points(self):
        points = [point(i * 100, (i * 10, 0, 10.125)) for i in range(6)]
        result = recording.simplify_recording(points, 50)
        self.assertEqual(result, (points[0], points[-1]))
        self.assertEqual(result[-1].position[2], 10.125)

    def test_preserves_every_vertical_transition_and_takeoff_landing(self):
        points = [point(0, (0, 0, 10)), point(100, (1, 0, 10)),
                  point(200, (2, 0, 10), False), point(300, (3, 0, 90), False),
                  point(400, (4, 0, 30)), point(500, (5, 0, 30))]
        self.assertEqual(recording.simplify_recording(points, 50), tuple(points))

    def test_keeps_short_corner_and_explicit_markers(self):
        marker = recording.RecordedMarker('gate_station', 'manual')
        points = [point(0, (0, 0, 10)), point(100, (10, 0, 10)),
                  point(200, (10, 10, 10)), point(300, (10, 20, 10), markers=(marker,)),
                  point(400, (10, 30, 10))]
        result = recording.simplify_recording(points, 50)
        self.assertIn(points[1], result)
        self.assertIn(points[3], result)
        self.assertEqual(result[0], points[0])
        self.assertEqual(result[-1], points[-1])


class ChallengeRecorderTests(TestCase):
    room = (83, 101, 102, 103, 104)
    process = (500, 1.25, *room)

    def recorder(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.reader = Mock(pid=500)
        self.reader.snapshot_stable.return_value = pose(100, (1.2345, 2.3456, 300.125))
        self.battle = self.stack.enter_context(patch.object(recording, '_read_battle', return_value=(self.room, None)))
        self.identity = self.stack.enter_context(patch.object(recording, 'battle_route_identity', return_value=self.process))
        self.progress = Mock()
        self.progress.sample.return_value = ChallengeObservation(0, None, 'unknown', False, None, None)
        self.stack.enter_context(patch.object(recording, 'ChallengeProgress', return_value=self.progress))
        return recording.ChallengeRecorder(self.reader, Mock(), 83, min_distance=50)

    def test_construction_has_no_read_and_explicit_start_captures_first_stable_pose(self):
        recorder = self.recorder()
        self.battle.assert_not_called()
        self.reader.snapshot_stable.assert_not_called()
        recorder.start()
        self.assertTrue(recorder.active)
        self.assertEqual(recorder.points[0].position, (1.2345, 2.3456, 300.125))
        self.reader.snapshot_stable.assert_called_once_with()

    def test_sampling_uses_fresh_game_ticks_and_preserves_latest_stop_endpoint(self):
        recorder = self.recorder()
        recorder.start()
        self.assertIsNone(recorder.sample())
        self.reader.snapshot_stable.return_value = pose(140, (10, 2, 300.125))
        self.assertIsNone(recorder.sample())
        self.reader.snapshot_stable.return_value = pose(200, (20, 2, 300.125))
        self.assertIsNotNone(recorder.sample())
        self.reader.snapshot_stable.return_value = pose(250, (25, 2, 300.125))
        self.assertIsNone(recorder.sample())
        result = recorder.stop()
        self.assertFalse(recorder.active)
        self.assertEqual(result[-1].client_time, 250)
        self.assertEqual(result[-1].position, (25, 2, 300.125))
        self.assertEqual(recorder.stop(), result)

    def test_automatic_markers_use_observed_player_position_and_fresh_message(self):
        recorder = self.recorder()
        recorder.start()
        self.progress.sample.return_value = ChallengeObservation(1, 3, 'unknown', False, 'door_active', None)
        self.reader.snapshot_stable.return_value = pose(200, (10, 20, 300))
        sample = recorder.sample()
        self.assertEqual(sample.wave, 3)
        self.assertEqual(sample.position, (10, 20, 300))
        self.assertEqual(sample.markers, (recording.RecordedMarker('door_active', 'PveMessageData'),))
        self.assertEqual(recorder.door_state, 'active')
        self.assertEqual(recorder.wave, 3)
        self.progress.sample.return_value = ChallengeObservation(1, 3, 'unknown', False, None, None)
        self.reader.snapshot_stable.return_value = pose(300, (15, 20, 300))
        self.assertEqual(recorder.sample().markers, ())

    def test_explicit_marker_keeps_exact_position_inside_sample_interval(self):
        recorder = self.recorder()
        recorder.start()
        self.reader.snapshot_stable.return_value = pose(125, (5, 2, 300.125))
        marked = recorder.sample(mark='boss_station')
        self.assertEqual(marked.markers, (recording.RecordedMarker('boss_station', 'manual'),))
        self.assertIn(marked, recorder.stop())

    def test_observed_airborne_and_height_changes_survive_inside_interval(self):
        recorder = self.recorder()
        recorder.start()
        self.reader.snapshot_stable.return_value = pose(140, (5, 2, 320), False)
        self.assertIsNotNone(recorder.sample())
        self.reader.snapshot_stable.return_value = pose(170, (7, 2, 330))
        self.assertIsNotNone(recorder.sample())
        self.assertEqual([p.on_ground for p in recorder.stop()], [True, False, True])

    def test_room_replacement_during_sampling_discards_the_unverified_pose(self):
        recorder = self.recorder()
        recorder.start()
        self.reader.snapshot_stable.return_value = pose(200, (8, 2, 300))
        self.battle.side_effect = [(self.room, None), ((83, 1, 2, 3, 9), None)]
        with self.assertRaisesRegex(RuntimeError, '变化'):
            recorder.sample()
        self.assertFalse(recorder.active)
        self.assertEqual(len(recorder.stop()), 1)

    def test_mark_at_the_current_tick_merges_without_duplicating_the_point(self):
        recorder = self.recorder()
        recorder.start()
        marked = recorder.sample(mark='door_station')
        self.assertEqual(len(recorder.points), 1)
        self.assertEqual(marked.markers[0].kind, 'door_station')

    def test_room_process_map_change_and_tick_reversal_stop_recording(self):
        for change in ('room', 'process', 'map', 'tick'):
            with self.subTest(change=change):
                recorder = self.recorder()
                recorder.start()
                if change == 'room':
                    self.battle.return_value = ((83, 1, 2, 3, 9), None)
                elif change == 'process':
                    self.identity.return_value = (500, 2.5, *self.room)
                elif change == 'map':
                    self.reader.snapshot_stable.return_value = SimpleNamespace(**vars(pose(200, (2, 2, 3))) | {'map_id': 62})
                else:
                    self.reader.snapshot_stable.return_value = pose(50, (2, 2, 3))
                with self.assertRaisesRegex(RuntimeError, '变化|回退'):
                    recorder.sample()
                self.assertFalse(recorder.active)
                self.assertEqual(len(recorder.stop()), 1)

    def test_inactive_battle_is_rejected_without_recording(self):
        recorder = self.recorder()
        self.battle.return_value = (None, None)
        with self.assertRaisesRegex(RuntimeError, '对局'):
            recorder.start()
        self.assertFalse(recorder.active)

    def test_dead_pose_stops_before_appending_a_respawn_route(self):
        recorder = self.recorder()
        recorder.start()
        self.reader.snapshot_stable.return_value = SimpleNamespace(**vars(pose(200, (0, 0, 0))) | {'dead': True})
        with self.assertRaisesRegex(RuntimeError, '死亡'):
            recorder.sample()
        self.assertFalse(recorder.active)
        self.assertEqual(len(recorder.stop()), 1)
