"""Repeated image clicks respect fast polling; observations do not interrupt playback."""
import unittest
from unittest.mock import Mock, patch, call
from macroflow.core import storage
from macroflow.execution.player import MacroPlayer
from macroflow.services.guards import GuardService
from tests.helpers.patches import package_patch


class ModuleClickLatencyTests(unittest.TestCase):
    def test_image_polling_keeps_200ms_and_ocr_keeps_its_lower_bound(self):
        for mode, expected in [('image', 200), ('text', 1000), ('number', 1000)]:
            obj = storage._normalize_object({'name': 'test', 'recognize': mode, 'interval_ms': 200}, 'module:test')
            self.assertEqual(obj['interval_ms'], expected)

    def test_empty_guard_does_not_interrupt_or_hide_a_real_hit(self):
        events = []
        service = GuardService(clock=lambda: 100, emit=events.append)
        service.register_module('noop', {'name': 'process present', 'recognize': 'process', 'after_action': 'continue'})
        service.register_module('button', {'name': 'button', 'after_action': 'click_match'})
        match = {'center_x': 120, 'center_y': 210}
        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))), \
                patch.object(service, '_recognition', return_value=(True, match, '')):
            hit = service.poll()
        self.assertEqual(hit['guard_key'], 'button')
        self.assertFalse(any('process present' in str(event) for event in events))

    def test_repeated_image_click_waits_200ms_instead_of_a_forced_second(self):
        player = MacroPlayer()
        player._wait = Mock()
        player._after_module_success = Mock(return_value=None)
        module = {'name': 'close', 'recognize': 'image', 'template': 'images/close.png',
                  'region': [0, 0, 300, 400], 'interval_ms': 200, 'wait_text_absent': True,
                  'threshold': 0.95, 'after_action': 'click_match'}
        found = {'x': 100, 'y': 200, 'width': 40, 'height': 20,
                 'center_x': 120, 'center_y': 210, 'score': 0.98}
        with package_patch('player', 'registered_module_object', return_value=module), \
                package_patch('player', 'find_template', side_effect=[found, found, None]), \
                package_patch('player', 'show_overlay'):
            player._execute_image({'type': 'image_match', 'module_ref': True,
                                   'module_key': 'module:close', 'region_mode': 'template'}, None)
        self.assertEqual(player._after_module_success.call_count, 2)
        self.assertEqual(player._wait.call_args_list, [call(200), call(200)])
