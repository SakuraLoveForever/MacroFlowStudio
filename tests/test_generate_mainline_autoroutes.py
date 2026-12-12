"""Batch authorship uses the native planner and never replaces existing scripts."""
import ast
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from macroflow.core import storage
from macroflow.execution.ssjj_navigation_planner import RecordedGraphSections
from tools import generate_mainline_autoroutes as batch


TEMP = Path(__file__).resolve().parents[1] / '.tmp/test-generate-mainline-autoroutes'


def graph(*, unsupported=False):
    return ({0: (0., 0., 0.), 1: (100., 0., 0.)},
            [{'a': 0, 'b': 1, 'act': 6 if unsupported else 0, 'dir': 1, 'cost': 100}])


def constants(source):
    return {node.targets[0].id: ast.literal_eval(node.value)
            for node in ast.parse(source).body if isinstance(node, ast.Assign)}


class MainlineBatchTests(TestCase):
    def plan(self, chapters, graphs, settings=None, *, query=None):
        with patch.object(batch, 'load_catalog', return_value={'chapters': chapters}), \
                patch.object(batch, 'load_navigation_graph', side_effect=lambda key: graphs[key]), \
                patch.object(batch, 'navigation_query', return_value=nullcontext(query or (lambda _: {}))):
            return batch.plan_mainline_autoroutes(settings or {})

    def test_only_classic_and_new_mainline_are_selected_and_modes_are_deduplicated(self):
        chapters = [dict(name='工业区', map_type=1, level_ids=[1, 1]),
                    dict(name='玩具世界', map_type=27, level_ids=[91]),
                    dict(name='其它', map_type=99, level_ids=[99999])]
        items, report = self.plan(chapters, {100001: graph(), 100091: graph()})
        self.assertEqual([item.mode for item in items], ['1', '91'])
        self.assertEqual([item.difficulty for item in items], ['普通', '普通'])
        self.assertEqual(len(report), 2)
        self.assertTrue(items[1].path.name.startswith('新纪主线 玩具世界'))
        self.assertEqual([item.path.parent.name for item in items], ['工业区', '玩具世界'])

    def test_settings_are_read_only_and_only_source_geometry_is_emitted(self):
        settings = {'autoroute_defaults': {'script': {'ROOM_DIFFICULTY': '专家6'}, 'navigation': {
            'target_point': 'head', 'engage_distance': 777, 'attack_on_route': False,
            'attack_at_goal': False, 'custom_route': True, 'route_slot': 'route_2',
            'network_nodes': [[1, 2, 3]], 'network_edges': [], 'target': [1, 2, 3],
            'waypoints': [[3, 4, 5]], 'numbered_route': 'old.json',
            'route_drafts': {'old': {}}, 'red_doors': [{'old': True}],
        }}}
        before = deepcopy(settings)
        items, _ = self.plan([dict(name='工业区', map_type=1, level_ids=[1]),
                              dict(name='玩具世界', map_type=27, level_ids=[91])],
                             {100001: graph(), 100091: graph()}, settings)
        self.assertEqual(settings, before)
        self.assertEqual([item.difficulty for item in items], ['专家6', '专家'])
        for item in items:
            values = constants(item.source)
            nav = values['NAVIGATION']
            self.assertFalse(values['USE_CUSTOM_NAVIGATION'])
            self.assertTrue(nav['attack_on_route'])
            self.assertTrue(nav['attack_at_goal'])
            self.assertEqual(nav['target_point'], 'head')
            self.assertEqual(nav['engage_distance'], 777)
            self.assertEqual(nav['map_id'], item.map_id)
            self.assertEqual(nav['network_nodes'], [])
            self.assertEqual(nav['red_doors'], [])
            self.assertEqual(nav['target'], [])
            self.assertIsNone(nav['node_target'])
            self.assertEqual(nav['route_slot'], batch.get_defaults({})['navigation']['route_slot'])
            for key in ('custom_route', 'route_drafts', 'waypoints', 'numbered_route'):
                self.assertNotIn(key, nav)

    def test_missing_partial_and_unsupported_graphs_are_not_installable(self):
        chapters = [dict(name='工业区', map_type=1, level_ids=[1, 2, 3])]
        items, report = self.plan(chapters, {100001: None,
                                           100002: RecordedGraphSections(*graph()),
                                           100003: graph(unsupported=True)})
        self.assertEqual(items, [])
        self.assertEqual([row['status'] for row in report],
                         ['no_graph', 'partial_graph', 'unsupported_route'])

    def test_route_validation_and_query_failures_are_classified(self):
        chapters = [dict(name='工业区', map_type=1, level_ids=[1, 2, 3])]
        def load(map_id):
            if map_id == 100001:
                raise ValueError('bad version')
            return graph()
        with patch.object(batch, 'load_catalog', return_value={'chapters': chapters}), \
                patch.object(batch, 'load_navigation_graph', side_effect=load), \
                patch.object(batch, 'navigation_query', side_effect=RuntimeError('query unavailable')):
            items, report = batch.plan_mainline_autoroutes({})
        self.assertEqual(items, [])
        self.assertEqual([row['status'] for row in report],
                         ['invalid_graph', 'planning_failed', 'planning_failed'])

    def test_real_native_plan_rejects_duplicate_node_coordinates(self):
        duplicate = ({0: (0., 0., 0.), 1: (0., 0., 0.)},
                     [{'a': 0, 'b': 1, 'act': 0, 'dir': 1, 'cost': 100}])
        items, report = self.plan([dict(name='工业区', map_type=1, level_ids=[1])],
                                 {100001: duplicate})
        self.assertEqual(items, [])
        self.assertEqual(report[0]['status'], 'planning_failed')
        self.assertIn('不唯一', report[0]['reason'])

    def test_planning_uses_each_ordered_goal_and_stops_at_finish(self):
        chapters = [dict(name='工业区', map_type=1, level_ids=[1])]
        class Route:
            def ordered_points(self):
                return [(0., 0., 0.), (100., 0., 0.), (200., 0., 0.)]
            def plan(self, map_id, start, goal, query):
                calls.append((map_id, start, goal))
                class Leg(list):
                    terminal = goal == (100., 0., 0.)
                return Leg([start, goal])
        calls = []
        with patch.object(batch.NodeRoute, 'source', return_value=Route()):
            items, _ = self.plan(chapters, {100001: graph()})
        self.assertEqual(len(items), 1)
        self.assertEqual(calls, [(100001, (0., 0., 0.), (0., 0., 0.)),
                                 (100001, (0., 0., 0.), (100., 0., 0.))])

    def test_existing_scripts_are_preserved_and_generated_sources_are_discoverable(self):
        items, _ = self.plan([dict(name='工业区', map_type=1, level_ids=[1])], {100001: graph()})
        TEMP.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=TEMP) as folder:
            root = Path(folder)
            first = batch.install_scripts(root, items)
            self.assertEqual(first[0]['status'], 'generated')
            path = root / items[0].path
            self.assertEqual(path.stat().st_size, first[0]['bytes'])
            self.assertEqual(path.read_text('utf-8').splitlines()[0], first[0]['first_line'])
            script = storage.load_script(path)
            self.assertTrue(script.actions)
            self.assertEqual(storage.script_category_from_dir(path, {'mainline_scripts_dir': str(root)}), 'mainline')
            path.write_bytes(b'# user-owned\r\n')
            self.assertEqual(batch.install_scripts(root, items)[0]['status'], 'existing')
            self.assertEqual(path.read_bytes(), b'# user-owned\r\n')

    def test_missing_catalog_entry_is_not_inferred(self):
        items, report = self.plan([dict(name='工业区', map_type=1, level_ids=[99999])], {})
        self.assertEqual(items, [])
        self.assertEqual(report[0]['status'], 'missing_stage')
