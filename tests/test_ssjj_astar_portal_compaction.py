"""Keep A* corridor simplification inside the verified leg boundaries."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import ssjj_challenge_battle as challenge


class AstarPortalCompactionTests(unittest.TestCase):
    def test_astar_skips_collinear_portals_but_keeps_the_requested_waypoint_and_height_changes(self):
        start = (5415, 5795.99, 390)
        waypoint = (5595, 5792.98, 390)
        floor_change = (5655, 5791.98, 390)
        landing = (5655, 5791.98, 415)
        target = (5720, 5790.89, 415)
        legs = [
            [start, (5445, 5795.49, 390), (5475, 5794.99, 390), waypoint],
            [waypoint, (5625, 5792.48, 390), floor_change, landing, (5685, 5791.48, 415), target],
        ]
        origin = SimpleNamespace(position=start, on_ground=True)
        with patch.object(challenge, '_plan', side_effect=legs):
            planned = challenge.ChallengeBattle()._plan_route([waypoint, target], origin, lambda: None,
                                                              algorithm='astar')

        self.assertEqual([leg['target'] for leg in planned], [waypoint, target])
        self.assertEqual([leg['points'] for leg in planned], [
            [start, waypoint], [waypoint, floor_change, landing, target],
        ])

    def test_astar_uses_the_validated_live_start_and_keeps_the_route_distance_limit(self):
        start, snapped = (0, 1, 0), (0, 0, 0)
        turn, middle, target = (20, 0, 0), (620, 0, 0), (1220, 0, 0)
        with patch.object(challenge, '_plan', return_value=[snapped, turn, middle, target]):
            points = challenge._plan_leg(start, target, lambda: None, algorithm='astar')

        self.assertEqual(points, [start, turn, middle, target])

    def test_dijkstra_keeps_collinear_points(self):
        points = [(0, 0, 0), (30, 0, 0), (60, 0, 0)]
        with (patch.object(challenge, 'navigation_query', return_value=nullcontext()),
              patch.object(challenge, 'plan_graph_path', return_value=points)):
            result = challenge._plan_leg(points[0], points[-1], lambda: None, algorithm='dijkstra')

        self.assertEqual(result, points)
