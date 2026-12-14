import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from macroflow.core import module_schema as schema
from macroflow.services.actions import validate_action
from macroflow.core import storage
from macroflow.core.models import Workflow
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.execution.recovery import CaptureUnavailable
from macroflow.services.guards import GuardService


class ModuleRedesignTests(unittest.TestCase):
    def setUp(self):
        self.recognition = schema.new_recognition_module(
            name='识别', template='test.png', region=[10, 20, 100, 60])
        self.module = schema.new_action_module(name='动作', recognition_key='r', start_delay_ms=0)

    def test_action_and_recognition_are_loaded_from_one_repository_snapshot(self):
        original = {'a': self.module, 'r': self.recognition}
        edited = {'a': {**self.module, 'name': '新动作'},
                  'r': {**self.recognition, 'template': 'new.png'}}
        read = Mock(side_effect=[original, edited])
        player = MacroPlayer()
        player._probe_bound_recognition = Mock(return_value={'matched': True})
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock()

        with patch.object(storage, 'load_module_objects', read), \
                patch('macroflow.execution.player.image.load_module_objects', read):
            player._execute_image({'module_ref': True, 'module_key': 'a'}, None)

        read.assert_called_once_with(key='a')
        player._probe_bound_recognition.assert_called_once_with(self.recognition, None)
        self.assertEqual(player._run_bound_action_list.call_args.kwargs['module']['name'], '动作')

    def execute(self, observations, *, first_pause_seconds=0, **settings):
        module = {**self.module, **settings}
        player = MacroPlayer()
        clock = [0.0]
        def wait(milliseconds):
            if clock[0] == 0 and first_pause_seconds:
                player.pause()
                clock[0] += first_pause_seconds
                player.resume()
            clock[0] = round(clock[0] + milliseconds / 1000, 6)
        player._wait = wait
        player._probe_bound_recognition = Mock(side_effect=observations)
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock()
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': module, 'r': self.recognition}), \
                patch('macroflow.execution.player.image.time.perf_counter', side_effect=lambda: clock[0]):
            player._execute_image({'module_ref': True, 'module_key': 'a'}, None)
        return player

    def test_noncontinuous_miss_runs_failure_once_immediately(self):
        player = self.execute([{'matched': False}], on_timeout_actions=[{'type': 'delay', 'ms': 1}])
        self.assertEqual(player._probe_bound_recognition.call_count, 1)
        self.assertEqual(player._run_bound_action_list.call_args.args[0], [{'type': 'delay', 'ms': 1}])

    def test_continuous_match_restarts_after_interruption(self):
        observations = [{'matched': value, 'match': None} for value in
                        (True, True, False, True, True, True, True)]
        player = self.execute(observations, hold_enabled=True, hold_ms=3000,
                              interval_ms=1000)
        self.assertEqual(player._probe_bound_recognition.call_count, 7)
        self.assertTrue(player._module_result_route.call_args.kwargs['succeeded'])

    def test_pause_does_not_satisfy_continuous_recognition(self):
        player = self.execute([{'matched': True}] * 4, hold_enabled=True, hold_ms=3000,
                              interval_ms=1000, first_pause_seconds=30)
        self.assertEqual(player._probe_bound_recognition.call_count, 4)

    def test_probe_interrupted_by_pause_does_not_publish_its_observation(self):
        player = MacroPlayer()
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock()
        clock = [0.0]

        def probe(*_args):
            if player._probe_bound_recognition.call_count == 1:
                player.pause()
                clock[0] = 5.0
                player.resume()
                return {'matched': True}
            return {'matched': False}

        player._probe_bound_recognition = Mock(side_effect=probe)
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': self.module, 'r': self.recognition}), \
                patch('macroflow.execution.player.image.time.perf_counter', side_effect=lambda: clock[0]):
            player._execute_image({'module_ref': True, 'module_key': 'a'}, None)
        self.assertEqual(player._probe_bound_recognition.call_count, 2)
        self.assertFalse(player._module_result_route.call_args.kwargs['succeeded'])

    def test_temporary_capture_failure_retries_without_running_the_failure_branch(self):
        success = [{'type': 'delay', 'ms': 7}]
        player = self.execute([OSError('截图暂时失败'), {'matched': True}],
                              on_success_actions=success,
                              on_timeout_actions=[{'type': 'restart_workflow'}])
        player._run_bound_action_list.assert_called_once()
        self.assertEqual(player._run_bound_action_list.call_args.args[0], success)
        self.assertIsNone(player._capture_failure_since)

    def test_capture_failure_breaks_the_continuous_recognition_streak(self):
        observations = [{'matched': True}] * 2 + [OSError('截图暂时失败')] + [{'matched': True}] * 4
        player = self.execute(observations, hold_enabled=True, hold_ms=3000, interval_ms=1000)
        self.assertEqual(player._probe_bound_recognition.call_count, 7)

    def test_persistent_capture_failure_is_reported_without_running_a_branch(self):
        player = MacroPlayer()
        player._probe_bound_recognition = Mock(side_effect=OSError('截图失败'))
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock()
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': self.module, 'r': self.recognition}), \
                patch('macroflow.execution.player.core.CAPTURE_FAILURE_GRACE_S', 0):
            with self.assertRaises(CaptureUnavailable):
                player._execute_image({'module_ref': True, 'module_key': 'a'}, None)
        player._run_bound_action_list.assert_not_called()
        player._module_result_route.assert_not_called()

    def test_stop_during_capture_failure_takes_precedence_over_recovery(self):
        player = MacroPlayer()

        def interrupted_probe(*_args):
            player.stop_event.set()
            raise OSError('截图失败')

        player._probe_bound_recognition = interrupted_probe
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': self.module, 'r': self.recognition}), \
                patch('macroflow.execution.player.core.CAPTURE_FAILURE_GRACE_S', 0), \
                self.assertRaises(PlaybackStopped):
            player._execute_image({'module_ref': True, 'module_key': 'a'}, None)

    def test_continuous_match_waits_for_late_target_without_failure_actions(self):
        observations = [{'matched': value, 'match': None} for value in
                        ([False] * 8 + [True] * 4)]
        success = [{'type': 'delay', 'ms': 7}]
        player = self.execute(observations, hold_enabled=True, hold_ms=3000,
                              interval_ms=1000, on_success_actions=success,
                              on_timeout_actions=[{'type': 'delay', 'ms': 9}])
        self.assertEqual(player._probe_bound_recognition.call_count, 12)
        player._run_bound_action_list.assert_called_once()
        self.assertEqual(player._run_bound_action_list.call_args.args[0], success)
        self.assertTrue(player._module_result_route.call_args.kwargs['succeeded'])

    def test_stopping_continuous_detection_after_long_wait_has_no_result_actions(self):
        player = MacroPlayer()
        clock = [0.0]

        def wait(milliseconds):
            clock[0] += milliseconds / 1000
            if clock[0] >= 12:
                player.stop_event.set()

        player._wait = wait
        player._probe_bound_recognition = Mock(return_value={'matched': False})
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock()
        module = {**self.module, 'hold_enabled': True, 'interval_ms': 1000,
                  'on_timeout_actions': [{'type': 'delay', 'ms': 9}]}
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': module, 'r': self.recognition}), \
                patch('macroflow.execution.player.image.time.perf_counter', side_effect=lambda: clock[0]):
            with self.assertRaises(PlaybackStopped):
                player._execute_image({'module_ref': True, 'module_key': 'a'}, None)
        player._run_bound_action_list.assert_not_called()
        player._module_result_route.assert_not_called()

    def test_noncontinuous_match_runs_success_once_immediately(self):
        success = [{'type': 'delay', 'ms': 7}]
        player = self.execute([{'matched': True}], on_success_actions=success)
        self.assertEqual(player._probe_bound_recognition.call_count, 1)
        self.assertEqual(player._run_bound_action_list.call_args.args[0], success)
        self.assertTrue(player._module_result_route.call_args.kwargs['succeeded'])

    def test_recognition_exception_never_executes_failure_branch(self):
        for error in (FileNotFoundError('模板丢失'), RuntimeError('OCR 异常')):
            with self.subTest(error=error):
                with self.assertRaises((OSError, RuntimeError)):
                    self.execute([error], on_timeout_actions=[{'type': 'delay', 'ms': 1}])

    def test_region_center_click_works_without_a_match_and_honors_interval(self):
        player = MacroPlayer()
        player._bound_match_context = {'recognition': self.recognition, 'match': None}
        player._scale_region = lambda region: region
        player._click_module_point = Mock()
        player._execute_bound_match_click({'type': 'match_click', 'target': 'region',
                                          'offset_x': -3, 'offset_y': 7,
                                          'count': 4, 'interval_ms': 125}, None)
        self.assertEqual(player._click_module_point.call_args.args[:4], (57, 57, 'left', 4))
        self.assertEqual(player._click_module_point.call_args.kwargs['interval_ms'], 125)

    def test_hold_default_and_validation(self):
        self.assertFalse(self.module['hold_enabled'])
        self.assertEqual(self.module['hold_ms'], 3000)
        schema.validate_module({**self.module, 'hold_enabled': True, 'hold_ms': 6000},
                               {'r': self.recognition}, validate_action=validate_action)
        for duration in (0, 1500, True, '3000', 86401000):
            with self.subTest(duration=duration), self.assertRaisesRegex(ValueError, '持续'):
                schema.validate_module({**self.module, 'hold_enabled': True, 'hold_ms': duration},
                                       {'r': self.recognition}, validate_action=validate_action)

    def test_saved_action_has_no_detection_limit(self):
        module = {**self.module, 'hold_enabled': True, 'hold_ms': 6000, 'timeout_ms': 5000}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path):
                storage.save_module_objects({'a': module, 'r': self.recognition})
                saved = json.loads(path.read_text(encoding='utf-8'))['a']
                loaded = storage.load_module_objects()['a']
        self.assertNotIn('timeout_ms', saved)
        self.assertNotIn('timeout_ms', loaded)
        self.assertEqual(loaded['hold_ms'], 6000)
        schema.validate_module(loaded, {'r': self.recognition}, validate_action=validate_action)

    def test_failure_can_click_region_but_process_cannot(self):
        action = {**self.module, 'on_timeout_actions': [{'type': 'match_click', 'target': 'region',
                    'count': 1, 'hold_ms': 30, 'offset_x': 0, 'offset_y': 0}]}
        schema.validate_module(action, {'r': self.recognition}, validate_action=validate_action)
        with self.assertRaisesRegex(ValueError, '识别位置|区域'):
            schema.validate_module(action, {'r': schema.new_recognition_module(
                name='进程', recognize='process', process_name='game.exe')}, validate_action=validate_action)

    def test_only_special_module_can_execute_without_recognition(self):
        with self.assertRaisesRegex(ValueError, '识别模块'):
            schema.validate_module(schema.new_action_module(name='未绑定', recognition_enabled=False), {}, validate_action=validate_action)
        special = schema.new_action_module(name='重启', category='special',
            on_success_actions=[{'type': 'restart_workflow'}])
        schema.validate_module(special, {}, validate_action=validate_action)
        self.assertIsNone(schema.resolve_recognition(special, {}))

    def test_global_continuous_condition_resets_and_passes_bound_context(self):
        clock = [0.0]
        service = GuardService(clock=lambda: clock[0])
        module = {**self.module, 'hold_enabled': True, 'hold_ms': 3000,
                  'on_success_actions': [{'type': 'delay', 'ms': 1}]}
        bound = schema.resolve_bound_module(module, {'r': self.recognition})
        service.register_module('a', bound, interval_ms=1000)
        service._recognition = Mock(side_effect=[(matched, None, '') for matched in
                                                (True, True, False, True, True, True, True)])
        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))):
            for now in range(6):
                clock[0] = now
                self.assertIsNone(service.poll())
            clock[0] = 6
            hit = service.poll()
        self.assertEqual(hit['kind'], 'success')
        self.assertEqual(hit['recognition']['region'], [10, 20, 100, 60])
        self.assertNotIn('click', hit)

    def test_global_hold_excludes_pause_and_discards_a_probe_that_crossed_it(self):
        recognition = schema.new_recognition_module(
            name='进程', recognize='process', process_name='game.exe')
        actions = [{'type': 'restart_workflow', 'restart_workflow_target_row': 1}]
        module = {**self.module, 'category': 'workflow_global', 'hold_enabled': True,
                  'hold_ms': 3000, 'interval_ms': 1000, 'on_success_actions': actions}
        for during_probe in (False, True):
            with self.subTest(during_probe=during_probe):
                clock = [0.0]
                service = GuardService(clock=lambda: clock[0])
                service.register_module('a', schema.resolve_bound_module(module, {'r': recognition}))

                def pause():
                    service.paused = True
                    clock[0] += 100
                    service.paused = False

                def pause_then_match():
                    pause()
                    return ['game.exe']

                with patch('macroflow.services.guards.running_process_names',
                           return_value=['game.exe']) as probe:
                    self.assertIsNone(service.poll())
                    if during_probe:
                        clock[0] = 3
                        probe.side_effect = pause_then_match
                    else:
                        clock[0] = 1
                        pause()
                    self.assertIsNone(service.poll())
                    probe.side_effect = None
                    clock[0] = 104
                    hit = service.poll()

                self.assertEqual(hit['actions'], actions)

    def test_global_hold_uses_the_configured_detection_interval(self):
        recognition = schema.new_recognition_module(
            name='进程', recognize='process', process_name='game.exe')
        module = {**self.module, 'category': 'workflow_global', 'hold_enabled': True,
                  'hold_ms': 3000, 'interval_ms': 1000,
                  'on_success_actions': [{'type': 'delay', 'ms': 1}]}
        clock = [0.0]
        observed = []
        service = GuardService(clock=lambda: clock[0])
        service.register_module('a', schema.resolve_bound_module(module, {'r': recognition}))

        def process_names():
            observed.append(clock[0])
            return ['game.exe']

        with patch('macroflow.services.guards.running_process_names', side_effect=process_names):
            for timestamp in (0, .25, .5, 1, 1.25, 2, 3):
                clock[0] = timestamp
                hit = service.poll()

        self.assertEqual(observed, [0, 1, 2, 3])
        self.assertEqual(hit['kind'], 'success')

    def test_global_ocr_action_clicks_the_match_or_actual_captured_crop_center(self):
        frame = np.zeros((60, 80, 3), dtype=np.uint8)
        first_character = {'text': '关', 'center_x': -27, 'center_y': 45}
        second_character = {'text': '闭', 'center_x': -22, 'center_y': 45}
        complete_text = {**first_character, 'text': '关闭'}
        for mode, reading, boxes, point in (
            ('number', '18', [], (-20, 50)),
            ('text', '关闭', [first_character, second_character], (-20, 50)),
            ('text', '关闭', [complete_text], (-27, 45)),
            ('number', '19', [], None),
        ):
            with self.subTest(mode=mode, reading=reading, boxes=boxes):
                recognition = schema.new_recognition_module(
                    name='OCR', recognize=mode, region=[-50, 30, 40, 30], expected_text='关闭')
                module = {**self.module, 'category': 'workflow_global', 'expected_number': 18,
                          'on_success_actions': [{'type': 'match_click', 'count': 1, 'hold_ms': 30,
                                                  'offset_x': 0, 'offset_y': 0}]}
                modules = {'a': module, 'r': recognition}
                schema.validate_module(module, modules, validate_action=validate_action)
                workflow = Workflow(steps=[{'kind': 'global_module', 'config': {'module_key': 'a'}}])
                service = GuardService(clock=lambda: 0)
                with patch('macroflow.services.guards.load_module_objects', return_value=modules), \
                        patch('macroflow.services.guards.capture_bgr', return_value=(frame, (-30, 40))), \
                        patch('macroflow.services.guards.recognize_image_with_boxes', return_value=(reading, boxes)):
                    self.assertEqual(service.register_workflow(workflow), 1)
                    hit = service.poll()

                if point is None:
                    self.assertIsNone(hit)
                    continue
                self.assertEqual(hit['kind'], 'success')
                player = MacroPlayer(guard_settle_ms=0)
                with patch.object(player, '_click_module_point') as click:
                    player.handle_guard_hit(hit)
                self.assertEqual(click.call_args.args[:2], point)

    def test_global_continuous_waits_for_late_target_without_failure_hit(self):
        clock = [0.0]
        service = GuardService(clock=lambda: clock[0])
        success = [{'type': 'delay', 'ms': 7}]
        module = {**self.module, 'hold_enabled': True, 'hold_ms': 3000,
                  'interval_ms': 1000,
                  'on_success_actions': success, 'on_timeout_actions': [{'type': 'delay', 'ms': 9}]}
        service.register_module('a', schema.resolve_bound_module(module, {'r': self.recognition}))
        service._recognition = Mock(side_effect=[(matched, None, '') for matched in
                                                ([False] * 8 + [True, True, False] + [True] * 4)])
        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))):
            for now in range(14):
                clock[0] = now
                self.assertIsNone(service.poll(), f'unexpected hit at {now} seconds')
            clock[0] = 14
            hit = service.poll()
        self.assertEqual(hit['kind'], 'success')
        self.assertEqual(hit['actions'], success)

    def test_pending_global_continuous_detection_does_not_block_other_guards(self):
        service = GuardService(clock=lambda: 0)
        pending = {**self.module, 'hold_enabled': True, 'hold_ms': 3000}
        ready = {**self.module, 'on_success_actions': [{'type': 'delay', 'ms': 7}]}
        for key, module in (('pending', pending), ('ready', ready)):
            service.register_module(key, schema.resolve_bound_module(module, {'r': self.recognition}))
        service._recognition = lambda guard, screen, origin: (guard.key == 'ready', None, '')
        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))):
            hit = service.poll()
        self.assertEqual(hit['guard_key'], 'ready')
        self.assertEqual(hit['kind'], 'success')

    def test_workspace_global_guard_waits_through_transient_frame_unreadiness(self):
        clock = [0.0]
        service = GuardService(clock=lambda: clock[0])
        module = schema.resolve_bound_module(self.module, {'r': self.recognition})
        service.register_module('a', module)
        service._recognition = Mock(return_value=(False, None, ''))
        screen = (np.zeros((60, 100, 3), np.uint8), (10, 20))
        workspace = object()
        with patch('macroflow.execution.workspace_instance.current_workspace', return_value=workspace), \
                patch('macroflow.services.guards.capture_bgr', side_effect=[OSError('尚未返回有效内容帧'), screen]) as capture:
            self.assertIsNone(service.poll())
            clock[0] = 0.2
            self.assertIsNone(service.poll())
        self.assertEqual(capture.call_count, 2)

    def test_workspace_global_guard_still_fails_after_persistent_unreadiness(self):
        clock = [0.0]
        service = GuardService(clock=lambda: clock[0])
        module = schema.resolve_bound_module(self.module, {'r': self.recognition})
        service.register_module('a', module)
        with patch('macroflow.execution.workspace_instance.current_workspace', return_value=object()), \
                patch('macroflow.services.guards.capture_bgr', side_effect=OSError('尚未返回有效内容帧')):
            self.assertIsNone(service.poll())
            clock[0] = 60.1
            with self.assertRaisesRegex(RuntimeError, '截图异常'):
                service.poll()

    def test_global_exception_aborts_without_failure_actions(self):
        service = GuardService(clock=lambda: 0)
        module = schema.resolve_bound_module(self.module, {'r': self.recognition})
        service.register_module('a', module)
        with patch('macroflow.services.guards.capture_bgr', side_effect=OSError('截图错误')):
            with self.assertRaisesRegex(RuntimeError, '截图异常'):
                service.poll()


if __name__ == '__main__':
    unittest.main()
