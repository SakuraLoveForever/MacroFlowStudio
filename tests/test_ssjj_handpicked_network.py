from contextlib import nullcontext
from math import hypot
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_handpicked_network as network
from macroflow.execution.ssjj_navigation_maps import resolve_navigation_surface
from macroflow.execution.ssjj_rift_navigation import LocalPlanTimeout, NoCompleteRoute


A = (0, 0, 10)
B = (100, 0, 10)
C = (200, 0, 10)
UPSTAIRS = (100, 0, 200)


class WalkingLinkResourceTests(unittest.TestCase):
    def test_picks_the_stair_tread_above_an_overlapping_lower_floor(self):
        start, = resolve_navigation_surface(47, (3635.73, 7117.91))
        middle_lower, middle_upper = resolve_navigation_surface(47, (4961.81, 7157.13))
        end_lower, end_upper = resolve_navigation_surface(47, (6015.50, 7145.81))
        self.assertAlmostEqual(middle_lower[2], 439.42, places=2)
        self.assertAlmostEqual(middle_upper[2], 796.55, places=2)
        self.assertAlmostEqual(end_upper[2], 967.74, places=2)
        nodes, links = network.build_handpicked_network(47, [start, middle_upper, end_upper], lambda: None)
        directions = {(link.source, link.target) for link in links}
        self.assertTrue({(0, 1), (1, 0), (1, 2), (2, 1)} <= directions, (nodes, directions))
        _, lower_links = network.build_handpicked_network(47, [start, middle_lower, end_lower], lambda: None)
        self.assertEqual(lower_links, ())

    def test_straight_stairway_joins_upper_floor_but_not_lower_floor_at_the_same_xy(self):
        start = (3767.28, 7130.73, 388.62)
        upper = (5874.09, 7181.60, 967.74)
        lower = (*upper[:2], 439.42)
        dx, dy = upper[0] - start[0], upper[1] - start[1]
        length = hypot(dx, dy)
        with network.navigation_query(47, lambda: None) as query:
            for preview in (False, True):
                for a, b in ((start, upper), (upper, start)):
                    with self.subTest(preview=preview, start=a):
                        points = network.checked_walking_link(query, 47, a, b, preview=preview)
                        self.assertGreater(len(points), 2)
                        self.assertEqual((points[0], points[-1]), (a, b))
                        self.assertTrue(all(abs((x - start[0]) * dy - (y - start[1]) * dx) / length < .012
                                            for x, y, _ in points))
                self.assertFalse(network.checked_walking_link(query, 47, start, lower, preview=preview))
                self.assertFalse(network.checked_walking_link(query, 47, lower, start, preview=preview))


class HandpickedNetworkTests(unittest.TestCase):
    def setUp(self):
        self.checkpoint = Mock()
        self.worker = Mock()
        self.query = self.enterContext(patch.object(network, 'navigation_query', return_value=nullcontext(self.worker)))
        self.leg = self.enterContext(patch.object(network, '_checked_leg'))

    def provide_straight_links(self, link):
        self.worker.side_effect = lambda options: {'points': link(*options['walkingLink'])}

    def build(self, points):
        return network.build_handpicked_network(47, points, self.checkpoint)

    def test_unsorted_picks_form_one_chain_without_redundant_links(self):
        self.provide_straight_links(lambda start, end: [start, end])
        expected, links = self.build([C, A, B, B])
        self.assertEqual(expected, (A, B, C))
        self.assertEqual({(edge.source, edge.target) for edge in links}, {(0, 1), (1, 0), (1, 2), (2, 1)})
        self.assertEqual(self.build([A, B, C]), (expected, links))
        self.query.assert_called_with(47, self.checkpoint)

    def test_only_a_manually_selected_corner_connects_two_straight_legs(self):
        corner = (100, 60, 10)
        self.provide_straight_links(lambda start, end: None if {start, end} == {A, C} else [start, end])
        self.leg.side_effect = lambda query, map_id, start, end: [start, corner, end]
        self.assertEqual(self.build([A, C]), ((A, C), ()))
        nodes, links = self.build([C, A, corner])
        self.assertEqual(nodes, (A, corner, C))
        self.assertEqual({link.points for link in links}, {(A, corner), (corner, A), (corner, C), (C, corner)})
        self.leg.assert_not_called()  # A path around an obstacle may not become a graph edge.

    def test_two_leg_alternative_does_not_remove_a_distinct_viable_direct_line(self):
        corner = (100, 60, 10)
        self.provide_straight_links(lambda start, end: [start, end])
        _, links = self.build([A, corner, C])
        self.assertEqual(len(links), 6)
        self.assertIn((A, C), {link.points for link in links})

    def test_missing_directions_are_not_inferred_and_unreachable_nodes_remain(self):
        self.provide_straight_links(lambda start, end: [start, end] if (start, end) == (A, B) else None)
        nodes, links = self.build([UPSTAIRS, B, A])
        self.assertEqual(nodes, (A, B, UPSTAIRS))
        link, = links
        self.assertEqual((link.source, link.target), (0, 1))
        self.assertEqual(link.points, (A, B))
        self.assertEqual(self.worker.call_count, 6)
        self.worker.assert_any_call({'walkingLink': (A, B), 'linkPreview': False})

    def test_planner_follows_directions_and_keeps_collinear_height_samples(self):
        sample = (30, 0, 18)
        graph = ((A, B, C), (network.WalkingLink(0, 1, (A, sample, B), 110),
                             network.WalkingLink(1, 2, (B, C), 100)))
        start, goal = (-20, 0, 10), (220, 0, 10)
        self.leg.side_effect = lambda query, map_id, a, b: [a, b] if a != b else [a]
        query = Mock()
        self.assertEqual(network.plan_handpicked_route(graph, 47, start, goal, query),
                         [start, A, sample, B, C, goal])
        with self.assertRaises(NoCompleteRoute):
            network.plan_handpicked_route(graph, 47, goal, start, query)
        with self.assertRaises(NoCompleteRoute):
            network.plan_handpicked_route(graph, 47, start, goal, query, blocked_walks=((A, B),))

    def test_query_timeout_and_cancellation_are_not_treated_as_no_path(self):
        self.worker.side_effect = LocalPlanTimeout('timed out')
        with self.assertRaises(LocalPlanTimeout):
            self.build([A, B])
        self.worker.reset_mock()
        self.checkpoint.side_effect = InterruptedError
        with self.assertRaises(InterruptedError):
            self.build([A, B])
        self.worker.assert_not_called()

    def test_empty_invalid_and_oversized_input_does_not_open_the_worker(self):
        self.assertEqual(self.build([]), ((), ()))
        self.assertEqual(self.build([A, (0.004, 0, 10)]), ((A,), ()))
        for points in ([A, (1, 2, True)], [(1, float('inf'), 3)],
                       [(i, 0, 0) for i in range(network.MAX_NETWORK_NODES + 1)]):
            with self.assertRaises(ValueError):
                self.build(points)
        self.query.assert_not_called()
