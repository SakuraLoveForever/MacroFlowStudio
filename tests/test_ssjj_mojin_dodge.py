import unittest
from unittest.mock import Mock, call, patch

from tools import ssjj_mojin_dodge as dodge


class MojinDodgeTests(unittest.TestCase):
    def test_direction_leaves_overlapping_warnings(self):
        first = dodge.Hazard(39, (0, 0, 0), 1000)
        second = dodge.Hazard(41, (1000, 0, 0), 1000)
        candidates = dodge.escape_candidates((300, 0, 0), 0, (first, second))
        self.assertEqual(candidates[0].keys, (ord('D'),))
        self.assertTrue(all(not dodge.in_danger(candidate.end, (first, second))
                            for candidate in candidates))

    def test_will_not_enter_warning_currently_outside(self):
        warnings = (dodge.Hazard(39, (0, 0, 0), 1000),
                    dodge.Hazard(41, (2200, 0, 0), 1000))
        candidates = dodge.escape_candidates((900, 0, 0), 0, warnings)
        self.assertNotIn((ord('W'),), [item.keys for item in candidates])
        self.assertIn((ord('D'),), [item.keys for item in candidates])

    def test_path_requires_straight_same_floor_progress(self):
        start, end = (0, 0, 0), (500, 0, 0)
        self.assertTrue(dodge.straight_route([[0, 0, 3], [150, 0, 3], [500, 0, 3]], start, end))
        for points in ([[0, 0, 0], [300, 40, 0], [500, 0, 0]],
                       [[0, 0, 0], [300, 0, 30], [500, 0, 0]],
                       [[0, 0, 0], [300, 0, 0], [200, 0, 0], [500, 0, 0]],
                       [[0, 0, 0], [460, 0, 0]]):
            with self.subTest(points=points):
                self.assertFalse(dodge.straight_route(points, start, end))

    def test_key_release_on_interruption_and_no_input_if_guard_fails(self):
        keys = (ord('W'), ord('D'))
        with patch.object(dodge, 'send_key') as send:
            dodge.pulse(keys, lambda: False, lambda _: None)
            send.assert_not_called()
            with self.assertRaises(KeyboardInterrupt):
                dodge.pulse(keys, lambda: True, Mock(side_effect=KeyboardInterrupt))
            self.assertEqual(send.call_args_list, [call(keys[0], True), call(keys[1], True),
                                                   call(keys[1], False), call(keys[0], False)])

    def test_navigation_checks_prefix_for_short_pulse_and_coasting(self):
        worker = Mock()
        planner = dodge.DodgePlanner(worker, 'geometry')
        warning = (dodge.Hazard(39, (0, 0, 0), 1000),)

        def request(options, checkpoint, *, timeout):
            if 'exits' in options:
                end, = options['exits']
                return {'points': [[0, 0, 3], [end[0], end[1], 3]], 'target': list(end)}
            return {'clear': True}

        worker.request.side_effect = request
        escape = planner.choose((0, 0, 0), 0, warning, lambda: None)
        self.assertEqual(escape.keys, (ord('W'),))
        checks = [entry.args[0]['shortcut'] for entry in worker.request.call_args_list[1:]]
        self.assertEqual(checks, [((0, 0, 3), (120, 0, 3)), ((120, 0, 3), (240, 0, 3)),
                                  ((240, 0, 3), (360, 0, 3))])
        self.assertTrue(dodge.still_on_escape((0, 0, 0), (24, 1, 0), escape))
        self.assertFalse(dodge.still_on_escape((0, 0, 0), (24, 14, 0), escape))


if __name__ == '__main__':
    unittest.main()
