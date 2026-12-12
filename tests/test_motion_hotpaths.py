"""Pure routing/aim math regressions; no game process or input backend is used."""
import math
import random
import unittest

from hypothesis import example, given, settings, strategies as st

from macroflow.execution.motion_geometry import aim_error
from macroflow.execution.zeustool_routes import _NoGraphWalk, _shortest_walk


def scan_walk(adjacency, start, end):
    pending = dict.fromkeys(adjacency, math.inf)
    pending[start] = 0
    previous = {}
    while pending:
        node = min(pending, key=pending.__getitem__)
        cost = pending.pop(node)
        if cost == math.inf:
            break
        if node == end:
            path = [end]
            while path[-1] != start:
                path.append(previous[path[-1]])
            return path[::-1]
        for step, weight in adjacency[node]:
            total = cost + weight
            if step in pending and total < pending[step]:
                pending[step] = total
                previous[step] = node
    raise _NoGraphWalk(start, end)


class ShortestWalkHotPathTests(unittest.TestCase):
    def test_equal_cost_uses_source_order_not_node_id_or_discovery_order(self):
        graph = {10: [(3, 1), (20, 1)], 20: [(99, 1)], 3: [(99, 1)], 99: []}
        self.assertEqual(_shortest_walk(graph, 10, 99), [10, 20, 99])

    def test_stale_heap_entry_does_not_settle_the_longer_path(self):
        graph = {0: [(1, 9), (2, 1)], 1: [(3, 1)], 2: [(1, 1)], 3: []}
        self.assertEqual(_shortest_walk(graph, 0, 3), [0, 2, 1, 3])

    def test_zero_cost_cycles_and_self_route(self):
        graph = {8: [(4, 0)], 4: [(8, 0), (2, 1)], 2: []}
        self.assertEqual(_shortest_walk(graph, 8, 2), [8, 4, 2])
        self.assertEqual(_shortest_walk(graph, 4, 4), [4])

    def test_disconnected_route_keeps_exception_leg(self):
        with self.assertRaises(_NoGraphWalk) as raised:
            _shortest_walk({0: [], 1: []}, 0, 1)
        self.assertEqual(raised.exception.leg, (0, 1))

    def test_seeded_graphs_match_scan_node_sequences_exactly(self):
        randomizer = random.Random(20261127)
        for _ in range(12):
            keys = randomizer.sample(range(1000), 30)
            graph = {node: [(other, randomizer.randrange(5)) for other in keys
                            if other != node and randomizer.random() < .14] for node in keys}
            for start, end in zip(keys[:10], reversed(keys[-10:])):
                with self.subTest(start=start, end=end):
                    try:
                        expected = scan_walk(graph, start, end)
                    except _NoGraphWalk:
                        with self.assertRaises(_NoGraphWalk):
                            _shortest_walk(graph, start, end)
                    else:
                        self.assertEqual(_shortest_walk(graph, start, end), expected)


class AimMathHotPathTests(unittest.TestCase):
    @settings(max_examples=120, deadline=None, derandomize=True)
    @example(camera=(0, 0, 0), yaw=1, pitch=0, dz=1)
    @given(camera=st.tuples(*(st.integers(-10000, 10000) for _ in range(3))),
           yaw=st.integers(-180, 180), pitch=st.integers(-89, 89),
           dz=st.one_of(st.integers(-10000, -1), st.integers(1, 10000)))
    def test_78df660f_vertical_noncoincident_target_preserves_yaw(self, camera, yaw, pitch, dz):
        # Exact bounded coordinates: strict vertical, never coincident, no overflow premise.
        point = (camera[0], camera[1], camera[2] + dz)
        expected_pitch = (90 if dz > 0 else -90) - pitch
        self.assertEqual(aim_error(camera, (yaw, pitch), point), (0, expected_pitch))

    def test_nondegenerate_vectors_match_previous_math_exactly(self):
        randomizer = random.Random(20261127)
        for _ in range(1000):
            camera = tuple(randomizer.uniform(-10000, 10000) for _ in range(3))
            point = tuple(randomizer.uniform(-10000, 10000) for _ in range(3))
            angles = (randomizer.uniform(-180, 180), randomizer.uniform(-90, 90))
            x, y, z = (target - origin for origin, target in zip(camera, point))
            yaw = math.degrees(math.atan2(y, x))
            pitch = math.degrees(math.atan2(z, math.hypot(x, y)))
            expected = ((yaw-angles[0]+180)%360-180, (pitch-angles[1]+180)%360-180)
            self.assertEqual(aim_error(camera, angles, point), expected)

    def test_vertical_target_does_not_invent_yaw_toward_zero(self):
        self.assertEqual(aim_error((4, 5, 6), (123, 20), (4, 5, 20)), (0, 70))
        self.assertEqual(aim_error((4, 5, 6), (-135, -20), (4, 5, -20)), (0, -70))

    def test_coincident_point_preserves_legacy_result_not_new_alignment(self):
        self.assertEqual(aim_error((4, 5, 6), (123, 20), (4, 5, 6)), (-123, -20))

    def test_yaw_wrap_takes_short_turn(self):
        radians = math.radians(-179)
        yaw, pitch = aim_error((0, 0, 0), (179, 0), (math.cos(radians), math.sin(radians), 0))
        self.assertAlmostEqual(yaw, 2)
        self.assertEqual(pitch, 0)

    def test_combo_and_generic_aim_share_the_same_math(self):
        from macroflow.execution import ssjj_aim
        from tools import ssjj_mojin_attack
        self.assertIs(ssjj_aim.aim_error, aim_error)
        self.assertIs(ssjj_mojin_attack.aim_error, aim_error)
