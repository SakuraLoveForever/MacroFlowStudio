"""Pure geometry for the execution mini edge tab (no Tk, no Qt)."""
import unittest

from macroflow.ui.edge_geometry import hidden_rect

AREA = {"left": 0, "top": 0, "width": 1920, "height": 1080}


class HiddenRectTests(unittest.TestCase):
    def test_floating_window_has_no_tab(self) -> None:
        self.assertIsNone(hidden_rect((400, 300, 400, 148), AREA))

    def test_left_edge_tab(self) -> None:
        self.assertEqual(hidden_rect((0, 400, 400, 148), AREA), (0, 458, 8, 32))

    def test_bottom_right_corner_tab(self) -> None:
        self.assertEqual(hidden_rect((1520, 932, 400, 148), AREA), (1902, 1062, 18, 18))

    def test_top_edge_tab(self) -> None:
        self.assertEqual(hidden_rect((700, 0, 400, 148), AREA), (884, 0, 32, 8))


if __name__ == "__main__":
    unittest.main()