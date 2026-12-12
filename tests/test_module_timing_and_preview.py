import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import numpy as np
from PIL import Image

from macroflow.core import module_schema as schema
from macroflow.services.actions import validate_action
from macroflow.core.image_match import find_template_in_image
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services.guards import GuardService


class ModuleTimingTests(unittest.TestCase):
    def test_new_defaults_and_persistence(self):
        obj = schema.new_action_module(name='点击')
        self.assertEqual(obj['start_delay_ms'], 500)
        self.assertEqual(obj.get('match_interval_ms'), 100)
        self.assertEqual(schema.normalize_module({'module_kind': 'action'})['start_delay_ms'], 500)
        self.assertEqual(schema.normalize_module({**obj, 'start_delay_ms': 100})['start_delay_ms'], 100)
        self.assertEqual(schema.normalize_module({**obj, 'match_interval_ms': 275})['match_interval_ms'], 275)

    def test_invalid_position_intervals_rejected(self):
        recognition = schema.new_recognition_module(name='图片', template='close.png', region=[0, 0, 100, 80])
        for value in (-1, True, '100', 86400001):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '多位置'):
                schema.validate_module(schema.new_action_module(name='点击', recognition_key='r', match_interval_ms=value), {'r': recognition}, validate_action=validate_action)

    def test_entry_wait_precedes_recognition(self):
        player = MacroPlayer()
        events = []
        player._wait = lambda ms: events.append(('wait', ms))
        player._probe_bound_recognition = lambda *a: events.append(('probe',)) or {'matched': True}
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock()
        obj = schema.new_action_module(name='点击', recognition_key='r')
        obj.pop('start_delay_ms')
        recognition = schema.new_recognition_module(name='识别')
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': obj, 'r': recognition}):
            player._execute_image({'module_ref': True, 'module_key': 'a'}, None)
        self.assertEqual(events, [('wait', 500), ('probe',)])

    def test_global_module_delays_first_probe_after_registration(self):
        clock = [10.0]
        service = GuardService(clock=lambda: clock[0])
        obj = schema.new_action_module(name='全局', recognition_key='r')
        recognition = schema.new_recognition_module(name='识别', recognize='process', process_name='game.exe')
        bound = schema.resolve_bound_module(obj, {'r': recognition})
        bound.pop('start_delay_ms')
        guard = service.register_module('a', bound)
        self.assertAlmostEqual(guard.next_due, 10.5)
        service._recognition = Mock(return_value=(True, None, ''))
        service.poll()
        service._recognition.assert_not_called()

    def player(self, interval=100):
        player = MacroPlayer()
        positions = [{'center_x': x, 'center_y': 30} for x in (20, 70, 120)]
        player._bound_match_context = {'match': {**positions[0], 'matches': positions},
                                       'module': {'match_interval_ms': interval}, 'recognition': {'recognize': 'image'}}
        player._click_module_point = Mock()
        player._wait = Mock()
        return player

    def test_all_positions_clicked_with_waits_only_between_positions(self):
        for interval in (0, 100, 275):
            with self.subTest(interval=interval):
                player = self.player(interval)
                events = Mock()
                events.attach_mock(player._wait, 'wait')
                events.attach_mock(player._click_module_point, 'click')
                player._execute_bound_match_click({'type': 'match_click', 'count': 2, 'interval_ms': 15}, None)
                self.assertEqual([c.args[0] for c in player._click_module_point.call_args_list], [20, 70, 120])
                self.assertTrue(all(c.kwargs['interval_ms'] == 15 for c in player._click_module_point.call_args_list))
                self.assertEqual(player._wait.call_args_list, [call(interval), call(interval)] if interval else [])
                self.assertEqual([c[0] for c in events.mock_calls], ['click', 'wait', 'click', 'wait', 'click'] if interval else ['click'] * 3)

    def test_cancel_during_interval_does_not_click_next_position(self):
        player = self.player()
        def stop(_):
            player.stop_event.set()
            raise PlaybackStopped()
        player._wait.side_effect = stop
        with self.assertRaises(PlaybackStopped):
            player._execute_bound_match_click({'type': 'match_click'}, None)
        self.assertEqual(player._click_module_point.call_count, 1)


class MultipleImageMatchesTests(unittest.TestCase):
    def test_uniform_template_cannot_generate_spurious_click_targets(self):
        screen = np.random.default_rng(12).integers(0, 256, (90, 210, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '纯色.png'
            Image.new('RGB', (20, 12), 'red').save(path)
            with self.assertRaisesRegex(ValueError, '图案'):
                find_template_in_image(path, screen, .85, all_matches=True)
            pattern = np.random.default_rng(18).integers(0, 256, (2, 2, 3), dtype=np.uint8)
            Image.fromarray(pattern).save(path)
            with self.assertRaisesRegex(ValueError, '图案'):
                find_template_in_image(path, screen, .85, scale=.1, all_matches=True)

    def test_all_separate_templates_in_cropped_region(self):
        template = np.random.default_rng(31).integers(0, 256, (12, 20, 3), dtype=np.uint8)
        screen = np.zeros((90, 210, 3), dtype=np.uint8)
        for x, y in ((20, 15), (70, 15), (130, 45), (180, 70)):
            screen[y:y+12, x:x+20] = template
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '模板.png'
            Image.fromarray(template[:, :, ::-1]).save(path)
            result = find_template_in_image(path, screen, .99, origin=(100, 200),
                                            region=(110, 210, 150, 60), all_matches=True)
        self.assertEqual([(m['x'], m['y']) for m in result['matches']], [(120, 215), (170, 215), (230, 245)])
        self.assertEqual(len({(m['x'], m['y']) for m in result['matches']}), 3)


class TemplatePreviewTests(unittest.TestCase):
    def test_saved_template_resolves_for_recognition_and_bound_action(self):
        from macroflow.ui.qt.image_preview import template_image_path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '模板.png'
            Image.new('RGB', (20, 10)).save(path)
            recognition = schema.new_recognition_module(template=str(path))
            self.assertEqual(template_image_path(recognition, {}), path)
            self.assertEqual(template_image_path(schema.new_action_module(recognition_key='r'), {'r': recognition}), path)
            with self.assertRaisesRegex(ValueError, '图片'):
                template_image_path({**recognition, 'recognize': 'text'}, {})
            with self.assertRaisesRegex(ValueError, '识别模块'):
                template_image_path(schema.new_action_module(recognition_key='missing'), {})
            with self.assertRaisesRegex(FileNotFoundError, '模板'):
                template_image_path({**recognition, 'template': str(path.with_name('missing.png'))}, {})
