import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.export_zeustool_batch import build_catalog, export_catalog
from tests.test_zeustool_routes import _graph, _graph_call


class ZeusToolBatchExportTests(unittest.TestCase):
    def setUp(self):
        parent = Path(self.enterContext(TemporaryDirectory()))
        self.root = parent / '自动跑图'
        self.root.mkdir()
        self.out = parent / 'catalog.json'

    def put(self, path, body, encoding='utf-8'):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(body.encode(encoding))
        return file

    def test_coordinates_preserve_order_flags_line_numbers_and_literal_sites(self):
        source = self.put('路线/实验室.txt', '\n'.join([
            '-- sleep(9999)', 'mi_run("jiacheng.txt")', 'mi_clearPath()',
            'mi_addPoint(1, 2, 3, 0)', 'mi_addPoint(4, 5, 6, 6)', 'mi_startPath()',
            'if idx == 5 then mi_keyDown(69); sleep(50); mi_keyUp(69) end',
            'sleep(40000)', 'print("mi_secret(1337)")', 'mi_custom("PRIVATE_VALUE")',
            'if stage then mi_addPoint(7, 8, 9, 0) end',
            'mi_addPoint(x, 8, 9, 0)',
        ]), 'gb18030')
        self.put('路线/jiacheng.txt', 'mi_start()')
        previous = source.read_bytes()
        summary = export_catalog(self.root, self.out)
        self.assertEqual(summary['source_files'], 2)
        self.assertEqual((summary['coordinate_segments'], summary['coordinate_points']), (1, 2))
        self.assertEqual(summary['runnable'], 0)
        self.assertEqual(summary['loose_literal_points'], 1)
        self.assertEqual(summary['unresolved_point_references'], 1)
        output = self.out.read_text(encoding='utf-8')
        script = next(row for row in json.loads(output)['scripts'] if row['source'].endswith('实验室.txt'))
        self.assertEqual(script['segments'][0]['points'][1], {'line': 5, 'position': [4, 5, 6], 'flag': 6})
        self.assertEqual([p['value'] for p in script['literal_sites']], [69, 50, 69, 40000])
        self.assertEqual(script['loose_literal_points'][0]['position'], [7, 8, 9])
        self.assertEqual(script['dependency_candidates'][0]['candidates'], ['路线/jiacheng.txt'])
        self.assertNotIn('mi_secret', output)
        self.assertNotIn('PRIVATE_VALUE', output)
        self.assertIn('route_actions_require_mapping', script['pending'])
        self.assertFalse(script['executable'])
        self.assertEqual(previous, source.read_bytes())

    def test_graph_preserves_source_goal_direction_flags_and_zones_without_guessing_map(self):
        graph = _graph()
        graph['edges'][0]['act'] = 6
        graph['zones'] = [{'id': 1, 'type': 2, 'node': 68, 'rect': {'x': 1, 'y': 2, 'w': 3, 'h': 4}}]
        self.put('graph.lua', _graph_call(graph) + '\nmi_setGraphGoalNode(68)\n')
        entry, = build_catalog(self.root)['scripts']
        self.assertIsNone(entry['graph']['map_id'])
        self.assertEqual(entry['graph']['goal_node'], 68)
        self.assertEqual(entry['graph']['edges'], graph['edges'])
        self.assertEqual(entry['graph']['zones'], graph['zones'])
        self.assertIn('map_not_bound', entry['pending'])

    def test_dependency_ambiguity_and_invalid_source_stay_visible(self):
        self.put('a/child.lua', '')
        self.put('b/child.lua', '')
        self.put('c/main.lua', 'mi_run("child.lua")\nmi_run("../other.lua")\n')
        self.put('bad.txt', '--[[ unterminated comment')
        records = {x['source']: x for x in build_catalog(self.root)['scripts']}
        refs = records['c/main.lua']['dependency_candidates']
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]['status'], 'ambiguous')
        self.assertEqual(refs[0]['candidates'], ['a/child.lua', 'b/child.lua'])
        self.assertEqual(records['bad.txt']['status'], 'parse_error')
        self.assertFalse(records['bad.txt']['executable'])

    def test_requires_new_output_outside_the_source(self):
        original = self.put('xyz.txt', 'mi_start()')
        with self.assertRaisesRegex(ValueError, '源脚本目录之外'):
            export_catalog(self.root, self.root / 'new.json')
        self.out.write_text('keep', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            export_catalog(self.root, self.out)
        self.assertEqual(self.out.read_text(encoding='utf-8'), 'keep')
        self.assertEqual(original.read_text(encoding='utf-8'), 'mi_start()')
