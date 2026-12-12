"""Verify the runnable source acts only on its known game map; use no live input."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock

from macroflow.services.actions import validate_action
from macroflow.services.library import discover_library


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / '活动' / '摸金挑战（ZeusTool路线）.py'


class ZeusToolNativeScriptTests(unittest.TestCase):
    def setUp(self):
        self.script = runpy.run_path(str(SCRIPT))
        self.ctx = Mock()
        self.ctx.in_battle.return_value = True
        self.ctx.read_mojin_position.return_value = {'map_id': 109000, 'target': [6740, 6984, 746.56]}

    def test_dispatches_native_navigation_with_a_preselected_endpoint(self):
        result = self.script['main'](self.ctx)
        points = self.script['ROUTE_POINTS']
        self.ctx.navigate_mojin.assert_called_once_with(
            *points[-1], waypoints=points[:-1], attack_at_goal=False, algorithm='astar')
        self.assertIs(result, self.ctx.navigate_mojin.return_value)
        self.assertEqual(validate_action({
            'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(points[-1]),
            'waypoints': [list(point) for point in points[:-1]], 'algorithm': 'astar',
            'attack_at_goal': False,
        }), [])

    def test_stops_before_move_when_not_in_the_right_battle(self):
        self.ctx.in_battle.return_value = False
        with self.assertRaisesRegex(RuntimeError, '先进入摸金战场'):
            self.script['main'](self.ctx)
        self.ctx.read_mojin_position.assert_not_called()
        self.ctx.in_battle.return_value = True
        self.ctx.read_mojin_position.return_value = {'map_id': 47}
        with self.assertRaisesRegex(RuntimeError, '109000'):
            self.script['main'](self.ctx)
        self.ctx.navigate_mojin.assert_not_called()

    def test_studio_discovers_the_script_in_activity(self):
        item, = [item for item in discover_library(studio_scripts=True)
                 if item.path.resolve() == SCRIPT.resolve()]
        self.assertEqual((item.kind, item.category, item.name), ('script', 'event', SCRIPT.stem))
