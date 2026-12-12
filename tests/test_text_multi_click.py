"""All matching OCR boxes reach module clicks; no screen capture or real input."""
import unittest
from unittest.mock import Mock, patch

import numpy as np

from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services.guards import Guard, GuardService


class TextMultiClickTests(unittest.TestCase):
    def setUp(self):
        self.player = MacroPlayer()
        self.boxes = [
            {'text': '关闭', 'center_x': 760, 'center_y': 300},
            {'text': '开启', 'center_x': 810, 'center_y': 240},
            {'text': '关闭', 'center_x': 760, 'center_y': 240},
            {'text': '关闭', 'center_x': 760, 'center_y': 300},
        ]
        self.recognition = {'recognize': 'text', 'expected_text': '关闭', 'match_mode': 'equals',
                            'region': [100, 200, 800, 400]}

    def probe(self):
        with patch('macroflow.execution.player.image.recognize_region_with_boxes',
                   return_value=('关闭 开启 关闭', self.boxes)):
            return self.player._probe_bound_recognition(self.recognition, None)

    def test_probe_keeps_all_matching_positions_in_reading_order_without_duplicates(self):
        result = self.probe()
        self.assertTrue(result['matched'])
        self.assertEqual([(m['center_x'], m['center_y']) for m in result['match']['matches']],
                         [(760, 240), (760, 300)])

    def test_click_visits_each_position_and_preserves_count_and_offsets(self):
        self.player._bound_match_context = {'recognition': self.recognition,
                                           'match': self.probe()['match']}
        self.player._click_module_point = Mock()
        self.player._execute_bound_match_click({'offset_x': 4, 'offset_y': -2,
                                               'count': 2, 'hold_ms': 60}, None)
        calls = self.player._click_module_point.call_args_list
        self.assertEqual([c.args[:4] for c in calls],
                         [(764, 238, 'left', 2), (764, 298, 'left', 2)])
        self.assertTrue(all(c.kwargs['hold_ms'] == 60 for c in calls))

    def test_stop_interrupts_before_the_next_position(self):
        self.player._bound_match_context = {'recognition': self.recognition,
                                           'match': self.probe()['match']}
        self.player._click_module_point = Mock(side_effect=lambda *a, **k: self.player.stop_event.set())
        with self.assertRaises(PlaybackStopped):
            self.player._execute_bound_match_click({}, None)
        self.assertEqual(self.player._click_module_point.call_count, 1)

    def test_explicit_region_center_still_clicks_once(self):
        self.player._scale_region = lambda region: region
        self.player._bound_match_context = {
            'recognition': {**self.recognition, 'region': [10, 20, 100, 80]},
            'match': self.probe()['match'],
        }
        self.player._click_module_point = Mock()
        self.player._execute_bound_match_click({'target': 'region'}, None)
        self.player._click_module_point.assert_called_once()
        self.assertEqual(self.player._click_module_point.call_args.args[:2], (60, 60))

    def test_global_text_recognition_preserves_box_coordinates(self):
        guard = Guard('text', self.recognition)
        with patch('macroflow.services.guards.recognize_image_with_boxes',
                   return_value=('关闭 开启 关闭', self.boxes)):
            present, match, _ = GuardService()._recognition(
                guard, np.zeros((400, 800, 3), dtype=np.uint8), (100, 200))
        self.assertTrue(present)
        self.assertEqual(len(match['matches']), 2)
        self.assertEqual(match['center_y'], 240)

    def test_nonmatching_text_does_not_create_click_targets(self):
        self.recognition['expected_text'] = '不存在'
        result = self.probe()
        self.assertFalse(result['matched'])
        self.assertIsNone(result['match'])

    def test_merged_button_labels_target_the_matching_part_of_each_line(self):
        from macroflow.core.ocr import find_expected_match_group
        rows = [{'text': '关闭开启', 'x': 747, 'width': 78,
                 'center_x': 786, 'center_y': y} for y in (214, 244, 276, 306, 337, 368, 399)]
        match = find_expected_match_group(rows, '关闭', 'contains')
        self.assertEqual(len(match['matches']), 7)
        self.assertTrue(all(m['center_x'] == 766 for m in match['matches']))

    def test_repeated_matching_text_in_one_box_has_separate_targets(self):
        from macroflow.core.ocr import find_expected_match_group
        match = find_expected_match_group([
            {'text': '关闭关闭', 'x': 100, 'width': 80, 'center_x': 140, 'center_y': 50},
        ], '关闭', 'contains')
        self.assertEqual([m['center_x'] for m in match['matches']], [120, 160])


if __name__ == '__main__':
    unittest.main()
