"""Tests for concise run_autoroute execution orchestration and rendered scripts."""
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import autoroute_actions as actions
from macroflow.execution.ssjj_navigation_slots import ROUTE_SLOT_1


class ConciseAutorouteTests(TestCase):
    def test_run_autoroute_orchestrates_combat_boost_and_navigation_concisely(self):
        runtime = Mock()
        runtime.position.return_value = (120.0, 80.0, 10.0)
        runtime.boost_ready.return_value = True
        nav = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': [200, 0, 0], 'network_nodes': [[0, 0, 0], [200, 0, 0]]}

        res = actions.run_autoroute(
            runtime,
            backpack=2,
            boost_keys='3e',
            boost_key_interval_ms=150,
            boost_loop_interval_seconds=18,
            boost_cooldown_driven=True,
            navigation=nav,
            use_custom_navigation=True,
            map_id=100001,
        )
        runtime.select_backpack.assert_called_once_with(2)
        runtime.configure_boost.assert_called_once_with('3e', 150, 18, cooldown_driven=True)
        runtime.set_auto_attack.assert_any_call(True)
        runtime.set_auto_fire.assert_any_call(True)
        runtime.navigate.assert_called_once_with(nav)
        runtime.shutdown.assert_called_once()
        self.assertIs(res, runtime.navigate.return_value)

    def test_run_autoroute_clears_custom_nodes_when_use_custom_false_and_always_shuts_down(self):
        runtime = Mock()
        runtime.position.return_value = (1, 1, 1)
        runtime.boost_ready.return_value = True
        runtime.navigate.side_effect = RuntimeError('boom')
        nav = {
            'type': 'ssjj_mojin_navigate',
            'map_id': 999,
            'target': [1, 2, 3],
            'node_target': 0,
            'network_nodes': [[1, 2, 3]],
            'network_edges': [],
            'red_doors': [{'id': 'd1', 'position': [1, 2, 3]}],
            'route_slot': 2,
        }
        with self.assertRaisesRegex(RuntimeError, 'boom'):
            actions.run_autoroute(runtime, navigation=nav, use_custom_navigation=False, map_id=100001)
        passed = runtime.navigate.call_args.args[0]
        self.assertEqual(passed['map_id'], 100001)
        self.assertEqual(passed['route_slot'], ROUTE_SLOT_1)
        self.assertEqual(passed['network_nodes'], [])
        self.assertEqual(passed['red_doors'], [])
        runtime.shutdown.assert_called_once()
