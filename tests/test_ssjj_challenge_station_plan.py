import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from macroflow.execution.ssjj_challenge_station_plan import (
    compile_station_document, load_station_document, save_station_document, seed_station_document,
)
from macroflow.execution.python_script import _request


def route(*tasks):
    return {
        'map_id': 83,
        'points': [{'number': 2, 'position': [1, 2, 3], 'required': True},
                   {'number': 5, 'position': [4, 5, 6]}],
        'targets': {'红门': [7, 8, 9]},
        'stations': [{'number': 5, 'tasks': list(tasks)}],
    }


class StationPlanTests(unittest.TestCase):
    def test_numbered_station_resolves_route_points_and_named_shot(self):
        data = route({'type': 'red_door', 'target': '红门'})
        plan = compile_station_document('jueming', data)
        station, = plan['stations']
        self.assertEqual(station['number'], 5)
        self.assertEqual(station['position'], (4, 5, 6))
        self.assertEqual([x['position'] for x in station['phase']['points']], [[1, 2, 3], [4, 5, 6]])
        self.assertEqual(station['tasks'][0]['target'], (7, 8, 9))

    def test_inserting_one_point_between_two_keeps_numbers_and_replans_in_list_order(self):
        data = route()
        data['points'].insert(1, {'number': 8, 'position': [2, 3, 4]})
        data['stations'].insert(0, {'number': 2, 'tasks': []})
        data['stations'].insert(1, {'number': 8, 'tasks': []})
        self.assertEqual([row['number'] for row in compile_station_document('jueming', data)['stations']], [2, 8, 5])

    def test_boost_is_opt_in_and_requires_selected_script_only_when_enabled(self):
        disabled = route({'type': 'boss', 'before_script': 'saved.py'})
        plan = compile_station_document('jueming', disabled)
        self.assertNotIn('before_script', plan['stations'][0]['tasks'][0])
        with self.assertRaisesRegex(ValueError, '加成脚本'):
            compile_station_document('jueming', route({'type': 'boss', 'boost_enabled': True}))
        enabled = route({'type': 'boss', 'boost_enabled': True, 'before_script': 'scripts/切换/boost.py'})
        plan = compile_station_document('jueming', enabled)
        self.assertEqual(plan['stations'][0]['tasks'][0]['before_script'], 'scripts/切换/boost.py')

    def test_rejects_wrong_map_missing_stations_and_paths_after_boss(self):
        with self.assertRaisesRegex(ValueError, '地图'):
            compile_station_document('titan', route())
        bad = route()
        bad['stations'][0]['number'] = 7
        with self.assertRaisesRegex(ValueError, '编号'):
            compile_station_document('jueming', bad)
        bad = route()
        bad['stations'].insert(0, {'number': 2, 'tasks': [{'type': 'boss'}]})
        with self.assertRaisesRegex(ValueError, 'Boss'):
            compile_station_document('jueming', bad)

    def test_seed_preserves_authored_transitions_and_leaves_boost_unchecked(self):
        seeded = seed_station_document('lost_city')
        plan = compile_station_document('lost_city', seeded)
        self.assertTrue(any(row.get('phase', {}).get('mode') == 'authored' for row in plan['stations']))
        self.assertEqual(seeded['stations'][-1]['tasks'][-1], {'type': 'boss'})

    def test_editing_an_authored_stop_predecessor_plans_from_the_new_point(self):
        document = seed_station_document('titan')
        self.assertEqual(compile_station_document('titan', document)['stations'][1]['mode'], 'authored')
        document['points'].insert(1, {'number': 100, 'position': [5330, 1030, 1051]})
        document['stations'].insert(1, {'number': 100, 'tasks': []})
        self.assertEqual(compile_station_document('titan', document)['stations'][2]['mode'], 'walk')

    def test_saved_route_preserves_order_and_observations_after_reopen(self):
        data = route()
        data['points'].insert(1, {'number': 8, 'position': [2, 3, 4]})
        data['stations'].insert(0, {'number': 8, 'tasks': []})
        data['observations'] = [{'position': [2, 3, 4], 'wave': 2}]
        with TemporaryDirectory() as folder, patch('macroflow.core.storage.BASE_DIR', Path(folder)):
            save_station_document('jueming', data, map_id=83)
            self.assertEqual(load_station_document('jueming', map_id=83), data)

    def test_long_recording_can_be_saved_and_reopened(self):
        points = [{'number': step, 'position': [step * 50, 500, 6012.26]} for step in range(1, 130)]
        document = {'map_id': 83, 'points': points, 'stations': [
            {'number': point['number'], 'tasks': []} for point in points
        ]}
        with TemporaryDirectory() as folder, patch('macroflow.core.storage.BASE_DIR', Path(folder)):
            save_station_document('jueming', document, map_id=83)
            actual = load_station_document('jueming', map_id=83)
        self.assertEqual(len(compile_station_document('jueming', actual)['stations']), 129)

    def test_long_clear_interval_survives_save_and_reopen(self):
        data = route({'type': 'clear', 'no_mobs_seconds': 7200})
        with TemporaryDirectory() as folder, patch('macroflow.core.storage.BASE_DIR', Path(folder)):
            save_station_document('jueming', data, map_id=83)
            actual = load_station_document('jueming', map_id=83)
        task = compile_station_document('jueming', actual)['stations'][0]['tasks'][0]
        self.assertEqual(task['no_mobs_seconds'], 7200)
        self.assertEqual(task['timeout_seconds'], 7500)

    def test_clear_interval_rejects_nonpositive_and_nonfinite_values(self):
        for seconds in (0, -1, float('inf'), float('nan'), True):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                compile_station_document('jueming', route({'type': 'clear', 'no_mobs_seconds': seconds}))

    def test_explicit_clear_timeout_takes_precedence_over_the_default_budget(self):
        data = route({'type': 'clear', 'no_mobs_seconds': 7200, 'timeout_seconds': 900})
        task = compile_station_document('jueming', data)['stations'][0]['tasks'][0]
        self.assertEqual(task['timeout_seconds'], 900)

    def test_script_rpc_uses_saved_numbered_plan_and_keeps_nested_script_context(self):
        data = route({'type': 'boss', 'boost_enabled': True, 'before_script': 'scripts/切换/boost.py'})
        player = Mock()

        def run(_player, course, *, numbered_plan, run_script):
            self.assertEqual(course, 'jueming')
            self.assertEqual(numbered_plan['stations'][0]['number'], 5)
            return run_script(numbered_plan['stations'][0]['tasks'][0]['before_script'])

        with (patch('macroflow.execution.ssjj_challenge_station_plan.load_station_document', return_value=data),
              patch('macroflow.execution.ssjj_challenge_course.run_challenge_course', side_effect=run)):
            _request('run_challenge_course', {'course': 'jueming'}, player, 71, ('current.py',), 2, {})
        player._execute_action.assert_called_once_with(
            {'type': 'script_ref', 'script': 'scripts/切换/boost.py', 'repeats': 1},
            71, script_stack=('current.py',), depth=3,
        )
