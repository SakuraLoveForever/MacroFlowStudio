import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from macroflow.execution import ssjj_aim, ssjj_navigation
from macroflow.execution.motion_replay import replay_aim, replay_navigation
from macroflow.execution.ssjj_battle_replay import save_battle_replay


class MotionReplayTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/motion-replay-tests')
        root.mkdir(parents=True, exist_ok=True)
        self.path = Path(self.enterContext(TemporaryDirectory(dir=root))) / 'replay.json'

    def test_navigation_uses_live_geometry_and_preserves_recorded_gaps(self):
        timeline = ((0.0, (0, 0, 100), 90, False), (0.25, (10, 0, 100), -90, True))
        save_battle_replay(self.path, {'map_id': 47, 'battle_id': '0' * 32, 'replay': timeline})
        target = (45, 0, 0)
        result = replay_navigation(self.path, target, algorithm='dijkstra')
        self.assertEqual(result['map_id'], 47)
        self.assertEqual(result['algorithm'], 'dijkstra')
        self.assertEqual(len(result['samples']), 2)
        for (elapsed, position, yaw, gap), sample in zip(timeline, result['samples']):
            distance, yaw_error = ssjj_navigation.steering(SimpleNamespace(position=position, yaw=yaw), target)
            self.assertEqual(sample, {'elapsed_seconds': elapsed, 'position': position, 'yaw': yaw, 'gap': gap,
                                      'distance': distance, 'yaw_error': yaw_error, 'arrived': False})
        self.assertTrue(replay_navigation(self.path, target)['samples'][-1]['arrived'])

    def test_aim_uses_live_target_priority_and_angles(self):
        boss = {'identity': 1, 'boss': True, 'feet': [2, 0, 0], 'center': [2, 0, 1]}
        monster = {'identity': 2, 'boss': False, 'feet': [0, 10, 0], 'center': [0, 10, 2]}
        camera, angles = [0, 0, 0], [-170, 10]
        frames = [{'camera': camera, 'angles': angles, 'candidates': candidates}
                  for candidates in ([boss, monster], [boss], [], [monster | {'center': None}])]
        self.path.write_text(json.dumps({'target_point': 'head', 'frames': frames}), encoding='utf-8')
        result = replay_aim(self.path)
        self.assertEqual(result['target_point'], 'head')
        self.assertEqual([row['identity'] for row in result['frames']], [1, 1, None, 2])
        for index, candidate in enumerate((boss, boss)):
            point = ssjj_navigation.navigation_aim_point(SimpleNamespace(**candidate), 'head')
            self.assertEqual(result['frames'][index]['angular_error'], ssjj_aim.aim_error(camera, angles, point))
        self.assertIsNone(result['frames'][2]['angular_error'])
        self.assertEqual(result['frames'][3]['angular_error'], ssjj_aim.aim_error(camera, angles, monster['feet']))

    def test_aim_without_center_falls_back_to_feet_for_head_and_center(self):
        feet = [2, 2, -1]
        frame = {'camera': [0, 0, 0], 'angles': [0, 0], 'candidates': [
            {'identity': 7, 'boss': False, 'feet': feet},
        ]}
        feet_error = ssjj_aim.aim_error(frame['camera'], frame['angles'], feet)
        for target_point in ('head', 'center'):
            with self.subTest(target_point=target_point):
                self.path.write_text(json.dumps({'target_point': target_point, 'frames': [frame]}), encoding='utf-8')
                self.assertEqual(replay_aim(self.path)['frames'][0], {'identity': 7, 'angular_error': feet_error})

    def test_invalid_motion_records_have_source_attributed_steps(self):
        self.path.write_text('{}', encoding='utf-8')
        events = []
        with self.assertRaises(ValueError):
            replay_navigation(self.path, (1, 2, 3), on_step=events.append)
        self.assertEqual(events[-1]['step'], 'input')
        self.assertFalse(events[-1]['ok'])
        self.assertEqual(Path(events[-1]['file']).name, 'motion_replay.py')

        self.path.write_text(json.dumps({'frames': [{'camera': [0, 0, 0], 'angles': [math.inf, 0],
                                                     'candidates': []}]}), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '第 1 帧'):
            replay_aim(self.path, on_step=events.append)
        self.assertEqual(events[-1]['step'], 'aim')
        self.assertEqual(Path(events[-1]['file']).name, 'motion_replay.py')
