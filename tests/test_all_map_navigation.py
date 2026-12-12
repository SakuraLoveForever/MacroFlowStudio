import os
import base64
import json
import tempfile
from pathlib import Path
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from macroflow.execution.ssjj_navigation_maps import NAVIGATION_MAPS
from macroflow.services.actions import validate_action


class AllMapNavigationTests(TestCase):
    def test_explicit_import_publishes_the_generic_registry_binding_atomically(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution.ssjj_navigation_resources import RESOURCE_INDEX

        raw = json.dumps({'version': 2, 'map': '', 'upAxis': 'z', 'zones': [],
                          'nodes': [{'id': 1, 'x': 0, 'y': 0, 'z': 20}], 'edges': []}).encode()
        mask = b'MiniInject2026'
        encoded = base64.b64encode(bytes(value ^ mask[i % len(mask)] for i, value in enumerate(raw))).decode()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source.lua'
            source.write_text(f'mi_loadGraphStr("{encoded}")\nerror("must not execute")', encoding='utf-8')
            old = root / '.deps/ssjj-navgraphs/old.json'
            old.parent.mkdir(parents=True)
            old.write_bytes(b'previous graph')
            index = {'version': 1, 'maps': {'100001': {'map_version': 'a' * 32,
                                                     'graph_file': old.relative_to(root).as_posix()}}}
            (root / RESOURCE_INDEX).write_text(json.dumps(index), encoding='utf-8')
            with patch.object(planner, '_resource_hashes', return_value=['mesh', 'geometry']):
                result = planner.prepare_navigation_graph(source, map_id=100001, map_version='a' * 32, root=root)
                self.assertEqual(planner.load_navigation_graph(100001, root=root)[0], {1: (0, 0, 20)})
            self.assertEqual(old.read_bytes(), b'previous graph')
            published = json.loads((root / RESOURCE_INDEX).read_text(encoding='utf-8'))['maps']['100001']
            self.assertEqual(root / published['graph_file'], Path(result['path']))
            self.assertNotEqual(root / published['graph_file'], old)

    def test_rebake_uses_a_new_content_destination_before_publishing_index(self):
        from tools import prepare_ssjj_navigation_resources as prepare
        from macroflow.execution.ssjj_navigation_resources import MAP_EXPORTS, RESOURCE_INDEX, file_hash

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            version = 'a' * 32
            geometry = root / MAP_EXPORTS / 'maps_map100001' / version
            geometry.mkdir(parents=True)
            (geometry / 'geometry.json').write_bytes(b'geometry')
            (geometry / 'metadata.json').write_text(json.dumps({'bundle': 'maps/map100001',
                                                               'cache_hash': version}), encoding='utf-8')
            old_mesh = root / '.deps/ssjj-navmesh/old.navmesh'
            old_mesh.parent.mkdir(parents=True)
            old_mesh.write_bytes(b'old mesh')
            old_index = {'version': 1, 'maps': {'100001': {'map_version': version,
                         'geometry_sha256': 'old geometry', 'mesh_file': old_mesh.relative_to(root).as_posix(),
                         'mesh_sha256': file_hash(old_mesh)}}}
            (root / RESOURCE_INDEX).write_text(json.dumps(old_index), encoding='utf-8')
            manifest = root / 'manifest.xml'
            manifest.write_text(f'<root><AssetBundle name="maps/map100001" md5="{version}"/></root>', encoding='utf-8')

            def bake(command, **_kwargs):
                self.assertEqual(json.loads((root / RESOURCE_INDEX).read_text(encoding='utf-8')), old_index)
                self.assertEqual(old_mesh.read_bytes(), b'old mesh')
                Path(command[-1]).write_bytes(b'new mesh')
                return SimpleNamespace(returncode=0, stdout='{}', stderr='')

            with patch.object(prepare.subprocess, 'run', side_effect=bake):
                rows = prepare.prepare_resources(root, manifest, None, map_ids=[100001], workers=1)
            self.assertTrue(rows[0]['ready'])
            published = json.loads((root / RESOURCE_INDEX).read_text(encoding='utf-8'))['maps']['100001']
            self.assertNotEqual(root / published['mesh_file'], old_mesh)
            self.assertEqual(old_mesh.read_bytes(), b'old mesh')
            self.assertEqual((root / published['mesh_file']).read_bytes(), b'new mesh')

    def test_versioned_mesh_is_used_for_source_graph_resource_hash(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution.ssjj_navigation_resources import file_hash, MAP_EXPORTS, RESOURCE_INDEX

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            version = 'a' * 32
            mesh = root / '.deps/ssjj-navmesh/maps/100001' / version / '100001.navmesh'
            geometry = root / MAP_EXPORTS / 'maps_map100001' / version / 'geometry.json'
            mesh.parent.mkdir(parents=True)
            geometry.parent.mkdir(parents=True)
            mesh.write_bytes(b'versioned mesh')
            geometry.write_bytes(b'geometry')
            (root / RESOURCE_INDEX).write_text(json.dumps({'version': 1, 'maps': {'100001': {
                'map_version': version, 'mesh_file': mesh.relative_to(root).as_posix()}}}), encoding='utf-8')
            self.assertEqual(planner._resource_hashes(root, 100001), [file_hash(mesh), file_hash(geometry)])

    def test_bound_source_graph_missing_or_import_failed_is_an_explicit_error(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution.ssjj_navigation_resources import RESOURCE_INDEX

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / '.deps').mkdir()
            for failure in ({'graph_file': '.deps/ssjj-navgraphs/missing.json'},
                            {'graph_error': 'source hash changed'}):
                spec = {'map_version': 'a' * 32, **failure}
                (root / RESOURCE_INDEX).write_text(json.dumps({'version': 1, 'maps': {'100001': spec}}),
                                                  encoding='utf-8')
                with self.assertRaisesRegex(ValueError, '100001'):
                    planner.load_navigation_graph(100001, root=root)

    def test_coordinate_import_preserves_segments_direction_and_action_flags(self):
        from tools.prepare_ssjj_navigation_resources import prepare_source_graph
        from macroflow.execution.ssjj_navigation_resources import file_hash

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, mesh = root / 'source.lua', root / 'mesh'
            source.write_text('mi_clearPath()\nmi_addPoint(0, 0, 20, 0)\n'
                              'mi_addPoint(10, 0, 20, 4)\nmi_startPath()\n'
                              'mi_clearPath()\nmi_addPoint(11, 0, 20, 0)\n'
                              'mi_addPoint(20, 0, 20, 0)\nmi_startPath()\n'
                              'error("must not execute")', encoding='utf-8')
            mesh.write_bytes(b'mesh')
            (root / 'geometry.json').write_bytes(b'geometry')
            output = root / 'graph.json'
            prepare_source_graph([{'path': str(source), 'source_sha256': file_hash(source)}],
                                 100001, 'a' * 32, root, mesh, output)
            envelope = json.loads(output.read_text(encoding='utf-8'))
            self.assertIs(envelope['partial'], True)
            graph = envelope['graph']
            self.assertEqual([(edge['a'], edge['b'], edge['dir'], edge['act']) for edge in graph['edges']],
                             [(0, 1, 1, 4), (2, 3, 1, 0)])
            self.assertEqual(len(graph['nodes']), 4)

    def test_source_graph_coverage_tracks_added_recordings_across_all_sources(self):
        from tools import prepare_ssjj_navigation_resources as prepare
        from macroflow.execution.ssjj_navigation_resources import file_hash

        original = {'version': 2, 'map': 100001, 'upAxis': 'z', 'zones': [],
                    'nodes': [{'id': 9, 'x': 1.25, 'y': 2.5, 'z': 30},
                              {'id': 14, 'x': 40.5, 'y': 50.25, 'z': 30}],
                    'edges': [{'a': 9, 'b': 14, 'dir': 1, 'act': 4, 'cost': 7.5}]}
        raw, mask = json.dumps(original).encode(), b'MiniInject2026'
        encoded = base64.b64encode(bytes(value ^ mask[i % len(mask)]
                                        for i, value in enumerate(raw))).decode()
        scripts = {
            'graph': f'mi_loadGraphStr("{encoded}")\n',
            'recorded': 'mi_clearPath()\nmi_addPoint(100, 200, 30, 0)\n'
                        'mi_addPoint(110, 200, 30, 4)\nmi_startPath()\n',
            'single': 'mi_clearPath()\nmi_addPoint(100, 200, 30, 0)\nmi_startPath()\n',
            'empty': 'mi_clearPath()\nmi_startPath()\n',
        }
        scripts['mixed'] = scripts['graph'] + scripts['recorded']
        cases = ((('graph',), False), (('recorded',), True), (('single',), True),
                 (('graph', 'recorded'), True), (('recorded', 'graph'), True),
                 (('mixed',), True), (('graph', 'empty'), False), (('empty', 'graph'), False),
                 (('empty',), None))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mesh = root / 'mesh'
            mesh.write_bytes(b'mesh')
            (root / 'geometry.json').write_bytes(b'geometry')
            sources = {}
            for name, script in scripts.items():
                path = root / f'{name}.lua'
                path.write_text(script + 'error("must not execute")', encoding='utf-8')
                sources[name] = {'path': str(path), 'source_sha256': file_hash(path)}
            for index, (names, expected) in enumerate(cases):
                with self.subTest(sources=names):
                    output = root / f'graph-{index}.json'
                    result = prepare.prepare_source_graph([sources[name] for name in names],
                                                          100001, 'a' * 32, root, mesh, output)
                    if expected is None:
                        self.assertIsNone(result)
                        self.assertFalse(output.exists())
                        continue
                    envelope = json.loads(output.read_text(encoding='utf-8'))
                    self.assertIs(envelope['partial'], expected)
                    if 'graph' in names or 'mixed' in names:
                        offset = 2 if names[0] == 'recorded' else 0
                        for node_index, node in enumerate(original['nodes']):
                            self.assertIn({**node, 'id': offset + node_index}, envelope['graph']['nodes'])
                        self.assertIn({**original['edges'][0], 'a': offset, 'b': offset + 1},
                                      envelope['graph']['edges'])
            # Defensive boundary: an empty points list contributes no recorded nodes,
            # even if a segment producer returns it alongside a real loaded graph.
            output = root / 'empty-segment.json'
            with patch.object(prepare, '_point_segments', return_value=[{'points': []}]):
                prepare.prepare_source_graph([sources['graph']], 100001, 'a' * 32, root, mesh, output)
            self.assertIs(json.loads(output.read_text(encoding='utf-8'))['partial'], False)

    def test_catalog_maps_can_be_saved_without_navigation_resources(self):
        choices = dict(NAVIGATION_MAPS)
        self.assertGreaterEqual(len(choices), 297)
        for map_id in choices:
            with self.subTest(map_id=map_id):
                self.assertIn(map_id, choices)
                self.assertEqual(validate_action({'type': 'ssjj_mojin_navigate', 'map_id': map_id,
                                                 'target': [1, 2, 3], 'algorithm': 'dijkstra'}), [])
        for invalid in (True, 1.0, '47', 0, -1, 99999999):
            self.assertTrue(validate_action({'type': 'ssjj_mojin_navigate', 'map_id': invalid,
                                             'target': [1, 2, 3]}))
        self.assertIn('99999999', validate_action({'type': 'ssjj_mojin_navigate', 'map_id': 99999999,
                                                 'target': [1, 2, 3]})[0])

    def test_generic_map_capture_and_script_roundtrip_keep_the_real_identity(self):
        from macroflow import script_code
        from macroflow.core import storage
        from macroflow.core.models import MacroScript
        from macroflow.execution import mojin_position

        plugin = MagicMock()
        state = plugin.SSJJReader.return_value.__enter__.return_value.snapshot_stable.return_value
        state.dead, state.on_ground, state.position = False, True, (100.25, 200.5, 30)
        with tempfile.TemporaryDirectory() as folder, patch.object(mojin_position, 'import_plugin', return_value=plugin):
            for map_id in (1, 100001, 126001, 17500):
                state.map_id = map_id
                captured = mojin_position.capture_navigation_position()
                self.assertEqual(captured['map_id'], map_id)
                action = script_code.navigate(*captured['target'], map_id=map_id)
                for suffix in ('.py', '.json'):
                    path = Path(folder) / f'{map_id}{suffix}'
                    storage.save_script(MacroScript(name='generic', actions=[action]), path)
                    self.assertEqual(storage.load_script(path).actions[0]['map_id'], map_id)

    def test_generic_battle_plans_and_publishes_the_bound_map(self):
        from tools import ssjj_challenge_battle as battle

        instance = battle.ChallengeBattle(map_id=100001, dry_run=True)
        start, goal = (1000, 1000, 100), (2000, 1000, 100)
        origin = SimpleNamespace(position=start, on_ground=True)
        with patch.object(battle, '_plan_leg', return_value=[start, goal]) as plan:
            instance._plan_route([goal], origin, lambda: None)
        self.assertEqual(plan.call_args.kwargs['map_id'], 100001)

    def test_source_empty_map_uses_native_dijkstra(self):
        from macroflow.execution import ssjj_navigation_planner as planner

        query = Mock(return_value={'points': [[1, 2, 3], [40, 50, 3]], 'target': [40, 50, 3]})
        with (patch.object(planner, 'navigation_query') as scope,
              patch.object(planner, 'load_navigation_graph', return_value=None)):
            scope.return_value.__enter__.return_value = query
            result = planner.plan_navigation_path(100001, (1, 2, 3), (40, 50, 3), lambda: None)
        self.assertEqual(result[-1], (40, 50, 3))
        self.assertEqual(query.call_args.args[0]['algorithm'], 'dijkstra')

    def test_action_only_source_keeps_its_flags_and_uses_native_walking_dijkstra(self):
        from macroflow.execution import ssjj_navigation_planner as planner

        start, middle, goal = (1, 2, 3), (20, 25, 3), (40, 50, 3)
        nodes = {0: start, 1: middle, 2: goal}
        edges = [{'a': 0, 'b': 1, 'dir': 1, 'act': 4, 'cost': 7},
                 {'a': 1, 'b': 2, 'dir': 1, 'act': 2, 'cost': 9}]
        query = Mock(return_value={'points': [list(start), list(middle), list(goal)], 'target': list(goal)})
        with patch.object(planner, 'load_navigation_graph', return_value=(nodes, edges)):
            self.assertEqual(planner.plan_graph_path(100002, start, goal, query), [start, middle, goal])
        self.assertEqual(query.call_args.args[0]['algorithm'], 'dijkstra')
        self.assertEqual([edge['act'] for edge in edges], [4, 2])

    def test_source_graph_unreachable_does_not_switch_to_navmesh(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute

        query = Mock()
        with (patch.object(planner, 'navigation_query') as scope,
              patch.object(planner, 'load_navigation_graph', return_value=({1: (1, 2, 3)}, [])),
              patch.object(planner, 'plan_graph_path', side_effect=NoCompleteRoute('source graph blocked')),
              self.assertRaisesRegex(NoCompleteRoute, 'source graph blocked')):
            scope.return_value.__enter__.return_value = query
            planner.plan_navigation_path(100001, (1, 2, 3), (40, 50, 3), lambda: None)
        query.assert_not_called()

    def test_graph_does_not_replace_disconnected_nearest_node(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute

        nodes = {0: (0, 0, 20), 1: (5, 0, 20), 2: (95, 0, 20)}
        edges = [{'a': 1, 'b': 2, 'dir': 1, 'act': 0, 'cost': 1}]

        query = Mock(side_effect=AssertionError('source graph planning must not query geometry'))
        with (patch.object(planner, 'load_navigation_graph', return_value=(nodes, edges)),
              self.assertRaisesRegex(NoCompleteRoute, '从节点 0 到 2')):
            planner.plan_graph_path(100001, nodes[0], (100, 0, 20), query)

    def test_recorded_sections_use_raw_nodes_only_when_both_endpoints_are_covered(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution.ssjj_navigation_resources import MAP_EXPORTS, RESOURCE_INDEX, file_hash

        map_id, version = 100001, 'a' * 32
        entry, bend, exit_node, other_a, other_b = (
            (0, 0, 20), (90, 10, 22), (180, 0, 20), (540, 0, 20), (650, 0, 20))
        nodes = dict(enumerate((entry, bend, exit_node, other_a, other_b)))
        graph = {'version': 2, 'upAxis': 'z', 'map': map_id, 'zones': [],
                 'nodes': [{'id': node, 'x': x, 'y': y, 'z': z} for node, (x, y, z) in nodes.items()],
                 'edges': [{'a': a, 'b': b, 'dir': 1, 'act': 0, 'cost': -1}
                           for a, b in ((0, 1), (1, 2), (3, 4))]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            spec = {'map_version': version, 'graph_file': '.deps/ssjj-navgraphs/recorded.json'}
            graph_file = root / spec['graph_file']
            mesh = root / '.deps/ssjj-navmesh/100001.navmesh'
            geometry = root / MAP_EXPORTS / 'maps_map100001' / version / 'geometry.json'
            for path in (graph_file, mesh, geometry):
                path.parent.mkdir(parents=True, exist_ok=True)
            mesh.write_bytes(b'mesh fixture')
            geometry.write_bytes(b'geometry fixture')
            (root / RESOURCE_INDEX).write_text(json.dumps({'version': 1, 'maps': {str(map_id): spec}}),
                                              encoding='utf-8')
            envelope = {'map_id': map_id, 'map_version': version, 'graph': graph, 'partial': True,
                        'resource_hashes': [file_hash(mesh), file_hash(geometry)]}
            graph_file.write_text(json.dumps(envelope), encoding='utf-8')

            start, target = (-34, 0, 60), (214, 0, 60)
            query = Mock()
            planned = planner.plan_graph_path(map_id, start, target, query, root=root)
            self.assertIsInstance(planned, planner.GraphPath)
            self.assertEqual(planned, [start, entry, bend, exit_node])
            query.assert_not_called()

            for start, target in ((exit_node, entry), (entry, other_a), (entry, (1, 0, 20)),
                                  ((-35, 0, 20), exit_node), (entry, (215, 0, 20)),
                                  ((0, 0, 61), exit_node), (entry, (180, 0, 61))):
                with self.subTest(start=start, target=target):
                    query = Mock(return_value={'points': [start, target], 'target': list(target)})
                    self.assertEqual(planner.plan_graph_path(map_id, start, target, query, root=root), [start, target])
                    query.assert_called_once_with({'start': start, 'exits': (target,),
                                                   'groundedStart': True, 'algorithm': 'dijkstra'})

            graph_file.write_text(json.dumps(envelope | {'partial': 'true'}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '标记'):
                planner.load_navigation_graph(map_id, root=root)
            graph_file.write_text(json.dumps(envelope), encoding='utf-8')
            mesh.write_bytes(b'changed mesh')
            with self.assertRaisesRegex(ValueError, '资源版本'):
                planner.load_navigation_graph(map_id, root=root)

    def test_generic_session_stops_if_bound_map_or_race_changes(self):
        from tools import ssjj_challenge_battle as battle

        session = object.__new__(battle._BattleSession)
        session.map_id, session.race_type = 100001, 3
        session.map_route_room = session.combat_room = session.expected_process = None
        session.shared_slot, session.room_slot, session.data_slot = 1, 2, 3
        session.shared, session.room, session.data = 10, 20, 30
        session.game, session.result, session.room_data = 40, 50, 60
        session.check_room = session.check_control = session.check_camera = Mock()
        session.reader = Mock()
        session.reader.map_id.return_value = 100001
        session.reader.ptr.side_effect = {1: 10, 2: 20, 3: 30}.__getitem__
        session.reader.read.return_value = b'\x00'
        with (patch.object(battle, '_int', return_value=3) as race,
              patch.object(battle, '_battle_status', return_value=(True, False))):
            session._active_once()
            session.reader.map_id.return_value = 47
            with self.assertRaises(battle.ChallengeStopped):
                session._active_once()
            session.reader.map_id.return_value = 100001
            race.return_value = 4
            with self.assertRaises(battle.ChallengeStopped):
                session._active_once()

    def test_generic_action_forwards_the_real_map_to_the_shared_battle_scope(self):
        from macroflow.execution import ssjj_challenge_actions
        from tools import ssjj_mojin_actions as actions

        player = Mock(_held_keys=set(), _held_buttons=set(), _created_challenge_battle=None)
        player.stop_event.is_set.return_value = False
        with (patch.object(actions, 'stop_mojin_aim'),
              patch.object(actions.attack, 'desktop_key_down', return_value=False),
              patch.object(ssjj_challenge_actions, 'challenge_battle_scope') as scope):
            actions.execute_mojin_action(player, {'type': 'ssjj_mojin_navigate', 'map_id': 100001,
                                                 'target': [1000, 2000, 100], 'attack_at_goal': False})
        scope.assert_called_once_with(player, expected_process=None, map_id=100001)
        scope.return_value.__enter__.return_value.navigate_route.assert_called_once_with(
            ((1000, 2000, 100),), allow_map_target=True, algorithm='dijkstra', engage_distance=300,
            aim_distance=300, target_point='feet', corridor_tolerance=65,
            start_from_nearest=True, replan_on_displacement=True)
        scope.reset_mock()
        with (patch.object(actions, 'stop_mojin_aim'),
              patch.object(actions.attack, 'desktop_key_down', return_value=False),
              patch.object(ssjj_challenge_actions, 'challenge_battle_scope', scope)):
            actions.execute_mojin_action(player, {'type': 'ssjj_mojin_navigate', 'map_id': 100001,
                                                 'target': [1000, 2000, 100], 'attack_at_goal': False,
                                                 'engage_distance': 525, 'target_point': 'body'})
        options = scope.return_value.__enter__.return_value.navigate_route.call_args.kwargs
        self.assertEqual(options['engage_distance'], 525)
        self.assertEqual(options['aim_distance'], 525)
        self.assertEqual(options['target_point'], 'body')

    def test_default_map_cannot_be_replaced_by_a_created_room_without_process_argument(self):
        from macroflow.execution import ssjj_challenge_actions
        from tools import ssjj_mojin_actions as actions

        player = Mock(_held_keys=set(), _held_buttons=set(),
                      _created_challenge_battle=SimpleNamespace(map_id=100001))
        with (patch.object(ssjj_challenge_actions, 'challenge_battle_scope') as scope,
              self.assertRaisesRegex(RuntimeError, '地图')):
            actions.execute_mojin_action(player, {'type': 'ssjj_mojin_navigate', 'map_id': 47,
                                                 'target': [1000, 2000, 100], 'attack_at_goal': False})
        scope.assert_not_called()

    def test_missing_map_chart_clears_old_target_and_range_offscreen(self):
        code = textwrap.dedent('''
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem, QGraphicsRectItem
            from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor
            from macroflow.services.actions import action_defaults
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            action = action_defaults('ssjj_mojin_navigate')
            action.update(map_id=47, target=[8073.49, 5857.09, 388.91], node_target=55)
            editor = MojinPositionEditor(action)
            wait_for_qt(editor.valid)
            assert editor.map_view.chart is not None
            editor.circle_button.click()
            assert any(isinstance(item, QGraphicsEllipseItem) and item.brush().color().alpha() < 255
                       for item in editor.map_view.scene().items())
            with patch('macroflow.ui.qt.mojin_position_editor.load_navigation_minimap',
                       side_effect=ValueError('地图 17500 缺少官方资源')):
                editor.map_field.setCurrentIndex(editor.map_field.findData(17500))
                wait_for_qt(lambda: not editor._map_loading)
            assert editor.map_view.chart is None
            assert '17500' in editor.map_view.toolTip()
            assert not any(isinstance(item, (QGraphicsEllipseItem, QGraphicsRectItem))
                           for item in editor.map_view.scene().items())
            assert not editor.valid() and not editor.start_button.isEnabled() and not editor.circle_button.isEnabled()
            editor._click_map(100, 200)
            assert editor.value()['map_id'] == 17500 and editor.value()['target'] == []
            assert not editor.isVisible()
            with patch('macroflow.ui.qt.mojin_position_editor.load_navigation_minimap',
                       side_effect=OSError('missing image')):
                editor.map_field.setCurrentIndex(editor.map_field.findData(109000))
                wait_for_qt(lambda: not editor._map_loading)
            assert editor.map_view.chart is None
            assert editor.map_view.toolTip() == 'missing image'
            editor._click_map(100, 200)
            assert editor.value()['map_id'] == 109000 and editor.value()['target'] == []
            assert not editor._looking_up and not editor.valid()
            editor.finish()
        ''')
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], capture_output=True,
                                encoding='utf-8', timeout=30,
                                env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_live_map_missing_chart_discards_old_map_and_keeps_current_identity_offscreen(self):
        code = textwrap.dedent('''
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.battle_map_dialog import _BattleMapView

            app = QApplication([])
            view = _BattleMapView()
            snapshot = dict(map_id=47, battle_id=1, position=(8195.79, 5865.86, 388.62),
                            trail=(), plan=())
            view.render_snapshot(snapshot)
            original = view.map_data
            assert view.calibrated
            for map_id in (17500, 910, 99999999):
                current = dict(snapshot, map_id=map_id, position=(100, 200, 300),
                               trail=(((100, 200, 300), (200, 300, 300)),))
                with patch('macroflow.ui.qt.battle_map_dialog.load_navigation_map',
                           side_effect=ValueError('missing chart')):
                    view.render_snapshot(current)
                assert view._identity == (map_id, 1)
                assert not view.calibrated
                assert view.map_data is not original and view.map_data.image_path is None
                assert not view.isVisible()
            with patch('macroflow.ui.qt.battle_map_dialog.read_navigation_map_image',
                       side_effect=OSError('missing image')):
                view.render_snapshot(dict(snapshot, map_id=109000))
            assert view._identity == (109000, 1) and not view.calibrated
            assert view.map_data.image_path is None
        ''')
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code], capture_output=True,
                                encoding='utf-8', timeout=30,
                                env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
