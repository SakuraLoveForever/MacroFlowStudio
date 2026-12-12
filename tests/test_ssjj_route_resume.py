"""Coordinate routes resume only through a validated local connector."""
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution.python_script import ScriptContext, _request


MAP = 126005
POINTS = [(0, 0, 0), (200, 0, 0), (200, 200, 0)]


def pose(position, *, ground=True):
    return SimpleNamespace(map_id=MAP, position=position, yaw=0, pitch=0,
                           dead=False, on_ground=ground, client_time=1)


class RouteResumeTests(unittest.TestCase):
    def setUp(self):
        session = SimpleNamespace(playback_player=None, input_guard=Mock(),
                                  player=Mock(return_value=pose((160, 20, 0))), nearby_frame=Mock(return_value=None), reader=None)
        self.enterContext(patch('tools.ssjj_challenge_battle.bind_route_combat', return_value=session))
        self.enterContext(patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None))
        self.player = Mock()
        self.reader = Mock()
        session.reader = self.reader
        self.reader.snapshot_stable.return_value = pose((160, 20, 0))
        reader_factory = MagicMock()
        reader_factory.return_value.__enter__.return_value = self.reader
        class GameUnavailable(RuntimeError):
            pass
        self.enterContext(patch.object(navigation, 'plugin', SimpleNamespace(
            SSJJReader=reader_factory, GameUnavailable=GameUnavailable)))
        self.context = Mock()
        self.enterContext(patch.object(navigation, 'RouteContext', return_value=self.context))
        self.follow = self.enterContext(patch.object(navigation, 'follow_route'))
        self.spawn = self.enterContext(patch('subprocess.run', return_value=subprocess.CompletedProcess(
            args=[], returncode=0, stdout='0\n', stderr='')))
        self.enterContext(patch('shutil.which', return_value='node'))
        Path('.tmp').mkdir(exist_ok=True)
        with_directory = self.enterContext(tempfile.TemporaryDirectory(prefix='route-resume-', dir='.tmp'))
        base = Path(with_directory)
        self.enterContext(patch.object(navigation, 'BASE_DIR', base, create=True))
        geometry = base / '研究' / 'SSJJ-map-analysis' / 'output' / 'maps' / f'maps_map{MAP}' / 'export'
        geometry.mkdir(parents=True)
        (geometry / 'geometry.json').touch()
        cli = base / 'tools' / 'ssjj_navmesh' / 'walk-join.mjs'
        cli.parent.mkdir(parents=True)
        cli.touch()

    def action(self, **options):
        return navigation.run_route_action(self.player, {'map_id': MAP, 'points': POINTS, **options})

    def test_validated_connector_joins_the_nearest_segment_and_preserves_final_heading(self):
        self.action(resume_nearby=True, final_yaw=72, final_pitch=-8)
        request = json.loads(self.spawn.call_args.kwargs['input'])
        self.assertEqual(request, {'start': [160, 20, 0], 'candidates': [[160, 0, 0], [200, 20, 0]]})
        connector, route = self.follow.call_args_list
        self.assertEqual(connector.args[1].points, [(160, 20, 0), (160, 0, 0)])
        self.assertTrue(connector.kwargs['strict_path'])
        self.assertEqual(route.args[1].points, [(160, 0, 0), (200, 0, 0), (200, 200, 0)])
        self.assertEqual(route.kwargs['final_yaw'], 72)
        self.assertEqual(route.kwargs['final_pitch'], -8)
        self.context.close.assert_called_once()

    def test_rejected_connectors_cannot_start_the_route(self):
        self.spawn.return_value.stdout = '-1\n'
        with self.assertRaisesRegex(navigation.RouteBlocked, '同层接入路线'):
            self.action(resume_nearby=True)
        self.follow.assert_not_called()
        self.context.close.assert_called_once()

    def test_position_changes_after_geometry_check_prevent_movement(self):
        self.reader.snapshot_stable.side_effect = [pose((160, 20, 0)), pose((169, 20, 0))]
        with self.assertRaisesRegex(navigation.RouteBlocked, '位置发生变化'):
            self.action(resume_nearby=True)
        self.follow.assert_not_called()

    def test_default_route_starts_at_the_original_point(self):
        self.action()
        self.spawn.assert_not_called()
        self.follow.assert_called_once()
        self.assertEqual(self.follow.call_args.args[1].points, POINTS)

    def test_only_same_floor_candidates_reach_collision_validation(self):
        self.reader.snapshot_stable.return_value = pose((160, 20, 80))
        with self.assertRaisesRegex(navigation.RouteBlocked, '同层接入路线'):
            self.action(resume_nearby=True)
        self.spawn.assert_not_called()
        self.follow.assert_not_called()

    def test_invalid_final_heading_is_rejected_before_movement(self):
        with self.assertRaisesRegex(ValueError, '终点朝向'):
            self.action(resume_nearby=True, final_yaw=float('nan'))
        self.spawn.assert_not_called()
        self.follow.assert_not_called()


class ScriptRouteResumeTests(unittest.TestCase):
    def test_python_api_delegates_to_the_native_route_action(self):
        connection = Mock()
        connection.recv.return_value = (True, None)
        ctx = ScriptContext(connection, Path('.'))
        ctx.follow_route(MAP, POINTS, resume_nearby=True, final_yaw=35)
        method, payload = connection.send.call_args.args[0]
        self.assertEqual(method, 'action')
        self.assertEqual(payload['action'], {
            'type': 'ssjj_route', 'map_id': MAP, 'points': POINTS,
            'resume_nearby': True, 'final_yaw': 35,
        })
        with patch.object(navigation, 'run_route_action') as run:
            from macroflow.execution.player import MacroPlayer
            player = MacroPlayer()
            _request(method, payload, player, None, (), 0, {})
        run.assert_called_once_with(player, payload['action'])

    def test_strict_routes_cannot_opt_in_even_when_delegated_to_the_player(self):
        ctx = Mock()
        with self.assertRaisesRegex(ValueError, '必经动作'):
            navigation.follow_route(ctx, navigation.Route(MAP, POINTS), resume_nearby=True,
                                    strict_path=True)
        ctx.action.assert_not_called()
