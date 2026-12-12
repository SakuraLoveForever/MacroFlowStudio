"""Nonvisual guards never depend on the desktop capture device."""
import unittest
from unittest.mock import patch

from macroflow.services.guards import GuardService


class NonvisualSweepTests(unittest.TestCase):
    def module(self, mode, **extra):
        return dict(name='后台检测', recognize=mode, enabled=True,
                    on_success_actions=[{'type': 'notice', 'text': '命中'}], **extra)

    def test_unconditional_guard_does_not_capture(self):
        service = GuardService()
        service.register_module('g', self.module('none'))
        with patch('macroflow.services.guards.capture_bgr', side_effect=AssertionError('unexpected capture')) as capture:
            self.assertIsNotNone(service.poll())
        capture.assert_not_called()

    def test_process_guard_does_not_capture(self):
        service = GuardService()
        service.register_module('g', self.module('process', process_name='game.exe'))
        with patch('macroflow.services.guards.capture_bgr') as capture, \
                patch('macroflow.services.guards.running_process_names', return_value={'game.exe'}):
            self.assertIsNotNone(service.poll())
        capture.assert_not_called()

    def test_broken_capture_does_not_block_a_nonvisual_guard_in_the_same_sweep(self):
        service = GuardService()
        service.register_module('image', self.module('image', template='absent.png'))
        service.register_module('process', self.module('process', process_name='game.exe'))
        with patch('macroflow.services.guards.capture_bgr', side_effect=RuntimeError('capture unavailable')) as capture, \
                patch('macroflow.services.guards.running_process_names', return_value={'game.exe'}):
            hit = service.poll()
        self.assertIsNotNone(hit)
        self.assertEqual(hit['guard_key'], 'process')
        self.assertEqual(service.guards[0].last_error, 'capture unavailable')
        self.assertEqual(service.guards[1].last_error, '')
        capture.assert_called_once_with()
