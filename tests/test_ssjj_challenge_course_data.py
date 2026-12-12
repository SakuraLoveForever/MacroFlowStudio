import json
from pathlib import Path
from unittest import TestCase



ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'src/macroflow/execution/ssjj_challenge_courses.json'
SOURCES = {
    'titan': ('泰坦实验室', 62, 1002, '1abe585293b48416b03980f8c110e06cdd1b59a7a539e9fa6f4f47dd8e1af02b',
              ((15, 16), (25, 26), (35, 53), (70, 85), (102, 121), (138, 162), (179, 194))),
    'jueming': ('绝命突袭', 83, 1003, 'acfd16add44ed0ec27a442be0dec440bbd48acce1f19f4eb77419453c18d0773',
                ((15, 52), (65, 66))),
    'lost_city': ('失落之城', 100, 1004, '5fcc0caaa154ec95c774a53b6421550f68dac0e9429e6520d519cd52f1c8e726',
                  ((15, 55),)),
}


class ChallengeCourseDataTests(TestCase):
    def setUp(self):
        self.courses = json.loads(DATA.read_text(encoding='utf-8'))

    def test_course_catalog_preserves_all_source_points_in_order(self):
        self.assertEqual(self.courses.keys(), SOURCES.keys())
        for key, (title, map_id, race_type, fingerprint, source_ranges) in SOURCES.items():
            with self.subTest(course=key):
                course = self.courses[key]
                self.assertEqual((course['title'], course['map_id'], course['race_type'], course['source_sha256']),
                                 (title, map_id, race_type, fingerprint))
                lines = [point['source_line'] for phase in course['phases'] for point in phase['points']]
                self.assertEqual(lines, [line for a, b in source_ranges for line in range(a, b + 1)])
                self.assertTrue(all(phase['points'][-1]['grounded'] for phase in course['phases']))

    def test_authored_crossings_include_source_doors_and_jump_points(self):
        for key, door_lines in (('jueming', [21, 29, 39, 46]), ('lost_city', [24, 28, 40, 53])):
            with self.subTest(course=key):
                door_points = [point['source_line'] for phase in self.courses[key]['phases']
                               for point in phase['points'] if point['flag'] == 6]
                self.assertEqual(door_points, door_lines)
                for phase in self.courses[key]['phases']:
                    if any(point['flag'] == 6 for point in phase['points']):
                        self.assertEqual(phase['mode'], 'authored')

        lost = self.courses['lost_city']
        jump_lines = [phase['points'][index - 1]['source_line'] for phase in lost['phases']
                      for index in phase.get('jump_indices', ())]
        self.assertEqual(jump_lines, [28, 29, 30, 31, 32])
        titan = self.courses['titan']
        drops = {point['source_line'] for phase in titan['phases'] if phase['mode'] == 'authored'
                 for point in phase['points']}
        self.assertTrue({16, 25, 72}.issubset(drops))

    def test_automatic_launch_pads_are_distinct_from_manual_double_jump(self):
        lost = self.courses['lost_city']
        pads = [(point['source_line'], point['transition_entry'])
                for phase in lost['phases'] for point in phase['points']
                if point.get('transition') == 'launch_pad']
        self.assertEqual(pads, [(22, [10134, 25968, 5605]), (55, [33157, 11638, 8163])])
        manual_jump_lines = [phase['points'][index - 1]['source_line'] for phase in lost['phases']
                             for index in phase.get('jump_indices', ())]
        self.assertTrue({22, 55}.isdisjoint(manual_jump_lines))

    def test_lost_city_records_proven_gaps_and_descents_without_extra_jump_keys(self):
        phases = self.courses['lost_city']['phases']
        points = {point['source_line']: point for phase in phases for point in phase['points']}
        transitions = {20: 'short_gap', 25: 'drop', 26: 'short_gap', 27: 'short_gap', 39: 'drop', 50: 'short_gap'}
        self.assertEqual({line: points[line].get('transition') for line in transitions}, transitions)
        self.assertEqual([line for line, point in points.items() if not point['grounded']], [34, 49, 54])
        jump_lines = {phase['points'][index - 1]['source_line'] for phase in phases
                      for index in phase.get('jump_indices', ())}
        self.assertTrue(transitions.keys().isdisjoint(jump_lines))

    def test_route_planner_handles_verified_drops_and_the_lost_city_ramp(self):
        for key, lines in (('jueming', [43, 66]), ('lost_city', [33])):
            phases = self.courses[key]['phases']
            drops = [phase for phase in phases if any(point.get('transition') == 'planned_drop'
                                                     for point in phase['points'])]
            self.assertEqual([[point['source_line'] for point in phase['points']] for phase in drops],
                             [[line] for line in lines])
        ramp, = [phase for phase in self.courses['lost_city']['phases']
                 if phase['points'][0]['source_line'] == 36]
        self.assertEqual(ramp['mode'], 'walk')

    def test_source_interactions_waits_and_fixed_shot_are_kept(self):
        titan = self.courses['titan']
        interact_lines = [phase['points'][index - 1]['source_line'] for phase in titan['phases']
                          for index in phase.get('interact_indices', ())]
        self.assertEqual(interact_lines, [38, 42, 52, 79, 84, 115, 120, 148, 154, 184, 193])
        self.assertEqual([phase['wait_ms'] for phase in titan['phases'] if phase.get('wait_ms')],
                         [40000, 40000, 40000, 50000])
        shot, = [phase for phase in self.courses['jueming']['phases'] if 'fire' in phase]
        self.assertEqual(shot['wait_ms'], 20000)
        self.assertEqual(shot['fire'], {'position': [18330.91, 20580.75, 4056.45], 'duration_ms': 3000,
                                        'required_origin': [16871.9, 20809.07, 4056.45]})
        phases = self.courses['jueming']['phases']
        after_shot = phases[phases.index(shot) + 1]
        self.assertEqual(after_shot['mode'], 'authored')
        self.assertEqual((after_shot['points'][0]['source_line'], after_shot['points'][0]['transition']),
                         (65, 'post_shot_gate'))
