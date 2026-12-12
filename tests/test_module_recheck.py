"""动作模块的持续识别和独立守卫的复查计时。"""
import unittest
from unittest.mock import Mock, call, patch

from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.core.storage import DEFAULT_MODULE_RECHECK_DELAY_MS, _normalize_object
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from tests.test_global_detect import GuardTestHelpers
from tests.helpers.patches import package_patch


def match(x):
    return dict(x=x, y=20, width=30, height=40, center_x=x + 15, center_y=40, score=0.95)


class ModuleRecheckTests(GuardTestHelpers, unittest.TestCase):
    def _execute_module(self, player, recognition=None, **settings):
        recognition = recognition or new_recognition_module(template='images/x.png', region=[0, 0, 300, 100])
        action = new_action_module(name='动作', recognition_key='r', start_delay_ms=0, **settings)
        with patch('macroflow.execution.player.image.load_module_objects', return_value={'a': action, 'r': recognition}):
            return player._execute_image({'module_ref': True, 'module_key': 'a'}, None)

    def test_module_defaults_keep_pre_recognition_wait(self):
        obj = _normalize_object({'start_delay_ms': 8000, 'delay_ms': 9000}, 'module:x')
        self.assertFalse(obj['recheck_enabled'])
        self.assertEqual(obj['recheck_delay_ms'], 5000)
        self.assertEqual(DEFAULT_MODULE_RECHECK_DELAY_MS, 5000)
        self.assertEqual(obj['start_delay_ms'], 8000)
        self.assertNotIn('delay_ms', obj)

    def test_obsolete_fixed_three_second_flag_is_dropped_without_migration(self):
        obj = _normalize_object(
            {'recheck_after_3s': True, 'recheck_delay_ms': 9000}, 'module:x',
        )
        self.assertNotIn('recheck_after_3s', obj)
        self.assertFalse(obj['recheck_enabled'])
        self.assertEqual(obj['recheck_delay_ms'], 9000)

    def test_module_recheck_delay_is_clamped_to_one_to_six_hundred_seconds(self):
        self.assertEqual(
            _normalize_object({'recheck_delay_ms': 0}, 'module:x')['recheck_delay_ms'], 1000,
        )
        self.assertEqual(
            _normalize_object({'recheck_delay_ms': 999999}, 'module:x')['recheck_delay_ms'], 600000,
        )
        self.assertEqual(
            _normalize_object({'recheck_delay_ms': 12500}, 'module:x')['recheck_delay_ms'], 12500,
        )

    def test_held_image_click_uses_the_current_observation_after_an_initial_miss(self):
        for observations in ((None, match(10), match(200)), (match(10), match(200))):
            with self.subTest(initial_match=observations[0] is not None):
                player = MacroPlayer()
                player._clamp_click_point = lambda x, y, _hwnd: (x, y)
                events = []
                clock = [0]
                results = iter(observations)

                def wait(ms):
                    events.append(('wait', ms))
                    clock[0] += ms / 1000

                player._wait = Mock(side_effect=wait)

                def probe(*args, **kwargs):
                    events.append(('recognize', None))
                    return next(results)

                with (patch('macroflow.execution.player.image.find_template', side_effect=probe),
                      patch('macroflow.execution.player.image.time.perf_counter', side_effect=lambda: clock[0]),
                      patch('macroflow.execution.player.modules.send_move_absolute') as move,
                      patch('macroflow.execution.player.modules.send_button') as button):
                    self._execute_module(player, hold_enabled=True, hold_ms=1000, interval_ms=1000,
                                         on_success_actions=[{'type': 'match_click', 'target': 'match'}])
                expected = [('recognize', None), ('wait', 1000)] * (len(observations) - 1) + [('recognize', None)]
                self.assertEqual(events[:len(expected)], expected)
                move.assert_called_once_with(215, 40)
                self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])

    def test_image_hold_uses_configured_duration_and_probe_interval(self):
        player = MacroPlayer()
        clock = [0]
        player._wait = Mock(side_effect=lambda ms: clock.__setitem__(0, clock[0] + ms / 1000))
        with (patch('macroflow.execution.player.image.find_template', side_effect=[match(10)] * 5) as probe,
              patch('macroflow.execution.player.image.time.perf_counter', side_effect=lambda: clock[0])):
            self._execute_module(player, hold_enabled=True, hold_ms=8000, interval_ms=2000)
        self.assertEqual(probe.call_count, 5)
        self.assertEqual(player._wait.call_args_list, [call(2000)] * 4)

    def test_stop_during_hold_wait_prevents_second_read_and_click(self):
        player = MacroPlayer()
        player._wait = Mock(side_effect=PlaybackStopped())
        player._click_module_point = Mock()
        with (patch('macroflow.execution.player.image.find_template', return_value=match(10)) as probe,
              self.assertRaises(PlaybackStopped)):
            self._execute_module(player, hold_enabled=True, hold_ms=5000, interval_ms=1000,
                                 on_success_actions=[{'type': 'match_click', 'target': 'match'}])
        self.assertEqual(probe.call_count, 1)
        player._wait.assert_called_once_with(1000)
        player._click_module_point.assert_not_called()

    def test_global_recheck_does_not_block_other_guards_and_uses_fresh_result(self):
        for first in (False, True):
            app = self._make_guard_app()
            guard = self._make_guard('images/x.png', recheck_enabled=True)
            app._guard_image_detect = Mock(side_effect=[(first, match(10) if first else None), (True, match(200)), (True, match(200))])
            self.assertIsNone(app._evaluate_one_guard(guard, None, None, 100))
            # 同一轮里第二次评估不再识别：起点写成 now 时差 0，够不着复查延迟。
            # 首轮没看到目标时起点还没写，这一轮必须真识别一次。
            self.assertIsNone(app._evaluate_one_guard(guard, None, None, 100))
            self.assertEqual(app._guard_image_detect.call_count, 1 if first else 2)
            # 下一轮（5 秒后）才重新识别，并当场按新结果判定。
            hit = app._evaluate_one_guard(guard, None, None, 105)
            self.assertEqual(hit['click'], (215, 40))
            self.assertEqual(app._guard_image_detect.call_count, 2 if first else 3)

    def test_global_recheck_uses_module_configured_delay(self):
        app = self._make_guard_app()
        guard = self._make_guard('images/x.png', recheck_enabled=True, recheck_delay_ms=7000)
        app._guard_image_detect = Mock(return_value=(True, match(10)))
        self.assertIsNone(app._evaluate_one_guard(guard, None, None, 100))
        self.assertIsNone(app._evaluate_one_guard(guard, None, None, 106.9))
        self.assertIsNotNone(app._evaluate_one_guard(guard, None, None, 107))

    def test_global_recheck_window_counts_from_the_first_detection(self):
        app = self._make_guard_app()
        guard = self._make_guard('images/x.png', recheck_enabled=True)
        app._guard_image_detect = Mock(return_value=(True, match(10)))
        # 起点就是首次识别那一轮的 now，之后按同一个时钟比，不掺系统时钟。
        self.assertIsNone(app._evaluate_one_guard(guard, None, None, 100))
        self.assertEqual(guard['recheck_started_at'], 100)
        # 窗口没到时同轮的重复评估既不重新识别，也不把起点挪走。
        self.assertIsNone(app._evaluate_one_guard(guard, None, None, 104.9))
        self.assertEqual(app._guard_image_detect.call_count, 1)
        self.assertEqual(guard['recheck_started_at'], 100)
        # 到点后这一轮识别就是复查本身：当场命中。
        self.assertIsNotNone(app._evaluate_one_guard(guard, None, None, 105))
        self.assertEqual(app._guard_image_detect.call_count, 2)

    def test_global_second_miss_prevents_click(self):
        app = self._make_guard_app()
        guard = self._make_guard('images/x.png', recheck_enabled=True)
        app._guard_image_detect = Mock(side_effect=[(True, match(10)), (False, None)])
        self.assertIsNone(app._evaluate_one_guard(guard, None, None, 100))
        self.assertIsNone(app._evaluate_one_guard(guard, None, None, 105))
        self.assertEqual(app.global_detect_trigger_count, 0)

    def test_default_bound_module_recognizes_once_without_hold_wait(self):
        player = MacroPlayer()
        player._wait = Mock()
        with patch('macroflow.execution.player.image.find_template', return_value=match(10)) as probe:
            self._execute_module(player)
        probe.assert_called_once()
        player._wait.assert_not_called()

    def test_held_text_recognition_clicks_the_current_ocr_result(self):
        player = MacroPlayer()
        player._click_module_point = Mock()
        clock = [0]
        player._wait = Mock(side_effect=lambda ms: clock.__setitem__(0, clock[0] + ms / 1000))
        recognition = new_recognition_module(recognize='text', expected_text='确认', region=[0, 0, 300, 100])
        with (patch('macroflow.execution.player.image.recognize_region_with_boxes',
                    side_effect=[('取消', []), ('确认', []), ('确认', [])]) as probe,
              patch('macroflow.execution.player.image.ocr_match_center', side_effect=[match(10), match(200)]),
              patch('macroflow.execution.player.image.time.perf_counter', side_effect=lambda: clock[0])):
            self._execute_module(player, recognition, hold_enabled=True, hold_ms=1000, interval_ms=1000,
                                 on_success_actions=[{'type': 'match_click', 'target': 'match'}])
        self.assertEqual(probe.call_count, 3)
        player._click_module_point.assert_called_once_with(215, 40, 'left', 1, None, hold_ms=30, interval_ms=50)

    def test_global_wait_leaves_other_guards_ready_and_ignores_long_interval_for_recheck(self):
        app = self._make_guard_app()
        # 复查窗口（5 秒）优先于轮询间隔：延迟按 interval_ms 会超过窗口，但窗口一到期就该放行。
        delayed = self._make_guard('images/x.png', key='delayed', recheck_enabled=True, interval_ms=1000)
        immediate = self._make_guard('images/y.png', key='immediate')
        app.global_guards = {'delayed': delayed, 'immediate': immediate}
        app._guard_image_detect = Mock(return_value=(True, match(200)))
        with package_patch('app', 'capture_bgr', return_value=(None, None)), \
             patch('macroflow.ui.app.guards.time.perf_counter', return_value=100):
            first = app._evaluate_global_guards_sync()
        self.assertEqual(first.hit['guard_key'], 'immediate')
        app.global_guards.pop('immediate')
        with package_patch('app', 'capture_bgr', return_value=(None, None)), \
             patch('macroflow.ui.app.guards.time.perf_counter', return_value=105):
            second = app._evaluate_global_guards_sync()
        self.assertEqual(second.hit['guard_key'], 'delayed')
