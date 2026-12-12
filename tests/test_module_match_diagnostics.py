"""Image-module diagnostics use offline arrays; no desktop capture or input."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
from mss.exception import ScreenShotError

from macroflow.core import storage
from macroflow.core.image_match import find_template, find_template_in_image
from macroflow.core.module_schema import new_action_module, new_recognition_module, resolve_bound_module
from macroflow.core.models import Workflow
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services.guards import GuardService


class ModuleMatchDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.template = np.random.default_rng(42).integers(0, 255, (8, 10, 3), dtype=np.uint8)
        self.screen = np.zeros((40, 60, 3), dtype=np.uint8)

    def player(self):
        player = MacroPlayer()
        player._wait = Mock()
        player._click_module_point = Mock()
        player._note_capture_failure = Mock(wraps=player._note_capture_failure)
        player._trace = Mock()
        return player

    def recognition(self, **settings):
        return new_recognition_module(**{
            "name": "结算图像", "template": "images/settlement.png",
            "region": [100, 200, 60, 40], **settings,
        })

    def action_module(self, **settings):
        return new_action_module(**{
            "name": "结算关闭", "recognition_key": "r", "start_delay_ms": 0,
            "on_success_actions": [{"type": "match_click", "target": "match"}], **settings,
        })

    def execute(self, player, *, action_module=None, recognition=None, **row_settings):
        repository = {"a": action_module or self.action_module(), "r": recognition or self.recognition()}
        with patch("macroflow.execution.player.image.load_module_objects", return_value=repository):
            return player._execute_image({
                "type": "image_match", "module_ref": True, "module_key": "a", "template": "", **row_settings,
            }, None)

    def traces(self, player):
        return "\n".join(str(call.args[0]) for call in player._trace.call_args_list)

    def test_low_score_and_invalid_search_geometry_are_observable(self):
        cases = [
            (self.screen, None, "below_threshold"),
            (self.screen, (1000, 1000, 10, 10), "outside_region"),
            (np.zeros((4, 5, 3), dtype=np.uint8), None, "template_too_large"),
        ]
        for screen, region, reason in cases:
            with self.subTest(reason=reason), patch("macroflow.core.image_match.load_image", return_value=self.template):
                details = {}
                self.assertIsNone(find_template_in_image("offline.png", screen, region=region,
                                                         diagnostics=details))
                self.assertEqual(details["reason"], reason)
                self.assertEqual(details["threshold"], 0.85)
                if reason == "below_threshold":
                    self.assertEqual(details["score"], 0.0)
                else:
                    self.assertIsNone(details["score"])

    def test_bound_player_does_not_execute_failure_actions_when_template_cannot_fit(self):
        player = self.player()
        player._run_bound_action_list = Mock()
        recognition = self.recognition(region=[100, 200, 5, 4])
        action = self.action_module(on_timeout_actions=[{'type': 'restart_workflow'}])
        frame = np.zeros((4, 5, 3), dtype=np.uint8)
        with (patch('macroflow.core.image_match.capture_bgr', return_value=(frame, (100, 200))),
              patch('macroflow.core.image_match.load_image', return_value=self.template),
              self.assertRaisesRegex(ValueError, '模板.*大于')):
            self.execute(player, action_module=action, recognition=recognition)
        player._run_bound_action_list.assert_not_called()

    def test_bound_guard_distinguishes_impossible_geometry_from_observed_miss(self):
        for mode, region, reason in (
                ('image', [100, 200, 5, 4], '模板.*大于'),
                ('image', [500, 500, 60, 40], '识别区域不在'),
                ('text', [500, 500, 60, 40], '识别区域不在'),
                ('number', [500, 500, 60, 40], '识别区域不在'),
                ('image', [100, 200, 60, 40], None)):
            with self.subTest(mode=mode, region=region):
                recognition = new_recognition_module(name='识别', recognize=mode, template='offline.png',
                                                      region=region)
                action = new_action_module(name='动作', category='workflow_global', recognition_key='r',
                                           start_delay_ms=0, on_timeout_actions=[{'type': 'restart_workflow'}])
                service = GuardService(clock=lambda: 0)
                service.register_module('a', resolve_bound_module(action, {'r': recognition}))
                with patch('macroflow.services.guards.capture_bgr', return_value=(self.screen, (100, 200))), \
                        patch('macroflow.services.guards.resolve_path', return_value=Mock(is_file=lambda: True)), \
                        patch('macroflow.core.image_match.load_image', return_value=self.template):
                    if reason:
                        with self.assertRaisesRegex(RuntimeError, reason):
                            service.poll()
                    else:
                        hit = service.poll()
                        self.assertEqual(hit['kind'], 'timeout')
                        self.assertEqual(hit['actions'], [{'type': 'restart_workflow'}])

    def test_bound_player_rejects_invalid_saved_region_before_recognition_or_actions(self):
        with (TemporaryDirectory() as folder,
              patch.object(storage, "TEMPLATE_REGIONS_PATH", Path(folder) / "modules.json")):
            action = self.action_module(expected_number=7, on_timeout_actions=[{"type": "restart_workflow"}])
            for mode, region in (("image", []), ("text", [100, 200, 0, 40]),
                                 ("number", [100, 200, True, 40]), ("image", [100, 200, "60", 40])):
                with self.subTest(mode=mode, region=region):
                    storage.save_module_objects({"a": action, "r": self.recognition(recognize=mode, region=region)})
                    player = self.player()
                    player._run_bound_action_list = Mock()
                    with (patch("macroflow.execution.player.image.find_template", return_value=None) as find,
                          patch("macroflow.execution.player.image.recognize_region_with_boxes", return_value=("", [])) as ocr,
                          self.assertRaisesRegex(ValueError, "识别区域需要")):
                        player._execute_image({"module_ref": True, "module_key": "a"}, None)
                    find.assert_not_called()
                    ocr.assert_not_called()
                    player._run_bound_action_list.assert_not_called()

    def test_workflow_guard_rejects_invalid_saved_region_without_returning_restart_hit(self):
        with (TemporaryDirectory() as folder,
              patch.object(storage, "TEMPLATE_REGIONS_PATH", Path(folder) / "modules.json")):
            template = Path(folder) / "offline.png"
            template.touch()
            action = self.action_module(category="workflow_global", expected_number=7,
                                        on_timeout_actions=[{"type": "restart_workflow"}])
            workflow = Workflow(steps=[{"kind": "global_module", "config": {"module_key": "a"}}])
            for mode, region in (("image", []), ("text", [100, 200, 0, 40]),
                                 ("number", [100, 200, True, 40]), ("image", [100, 200, "60", 40])):
                with self.subTest(mode=mode, region=region):
                    recognition = self.recognition(recognize=mode, region=region, template=str(template))
                    storage.save_module_objects({"a": action, "r": recognition})
                    service = GuardService(clock=lambda: 0)
                    self.assertEqual(service.register_workflow(workflow), 1)
                    with (patch("macroflow.services.guards.capture_bgr", return_value=(self.screen, (100, 200))),
                          patch("macroflow.services.guards.find_template_in_image", return_value=None) as find,
                          patch("macroflow.services.guards.recognize_image_with_boxes", return_value=("", [])) as ocr,
                          self.assertRaisesRegex(RuntimeError, "识别区域需要")):
                        service.poll()
                    find.assert_not_called()
                    ocr.assert_not_called()

    def test_observed_miss_records_match_diagnostics_and_runs_failure_branch(self):
        player = self.player()
        player._run_bound_action_list = Mock()
        failure_actions = [{"type": "restart_workflow"}]
        with (patch("macroflow.core.image_match.capture_bgr", return_value=(self.screen, (100, 200))),
              patch("macroflow.core.image_match.load_image", return_value=self.template) as load,
              patch("macroflow.execution.player.image.find_template", wraps=find_template) as find):
            result = self.execute(player, action_module=self.action_module(on_timeout_actions=failure_actions),
                                  on_timeout="end_current_script")
        self.assertEqual(result, ("end_current_script", 0))
        self.assertEqual(load.call_args.args[0].name, "settlement.png")
        details = find.call_args.kwargs["diagnostics"]
        self.assertEqual((details["reason"], details["score"], details["threshold"], details["region"]),
                         ("below_threshold", 0.0, 0.85, (100, 200, 60, 40)))
        player._run_bound_action_list.assert_called_once()
        self.assertEqual(player._run_bound_action_list.call_args.args[0], failure_actions)
        self.assertIn("结算关闭 执行结果：失败", self.traces(player))

    def test_missing_or_corrupt_template_is_not_a_capture_failure_or_miss(self):
        with TemporaryDirectory() as folder:
            template = Path(folder) / "settlement.png"
            for exists in (False, True):
                with self.subTest(template_exists=exists):
                    if exists:
                        template.write_bytes(b"unreadable image")
                    player = self.player()
                    player._run_bound_action_list = Mock()
                    with (patch("macroflow.core.image_match.capture_bgr", return_value=(self.screen, (100, 200))),
                          patch("macroflow.execution.player.image.find_template", wraps=find_template) as find,
                          self.assertRaisesRegex(RuntimeError, "模板图片不存在或无法读取") as caught):
                        self.execute(player, recognition=self.recognition(template=str(template)),
                                     action_module=self.action_module(on_timeout_actions=[{"type": "restart_workflow"}]))
                    self.assertIn("settlement.png", str(caught.exception.__cause__))
                    self.assertEqual(find.call_args.kwargs["diagnostics"]["reason"], "template_unreadable")
                    player._note_capture_failure.assert_not_called()
                    player._run_bound_action_list.assert_not_called()

    def test_capture_failure_is_reported_and_retried_before_matching(self):
        player = self.player()
        self.screen[5:13, 7:17] = self.template
        failure = ScreenShotError("offline capture denied")
        with (patch("macroflow.core.image_match.capture_bgr",
                    side_effect=[failure, (self.screen, (100, 200))]) as capture,
              patch("macroflow.core.image_match.load_image", return_value=self.template) as load):
            self.execute(player)
        self.assertEqual(capture.call_count, 2)
        load.assert_called_once()
        player._note_capture_failure.assert_called_once_with(failure)
        self.assertIsNone(player._capture_failure_since)
        trace = self.traces(player)
        self.assertIn("屏幕截图暂时失败", trace)
        self.assertIn("offline capture denied", trace)
        self.assertNotIn("模板图片不存在或无法读取", trace)
        player._click_module_point.assert_called_once()

    def test_interrupted_hold_records_both_observations_without_clicking(self):
        player = self.player()
        hit = self.screen.copy()
        hit[5:13, 7:17] = self.template
        module = self.action_module(hold_enabled=True, hold_ms=1000, interval_ms=1000)
        player._wait.side_effect = [None, PlaybackStopped()]
        with (patch("macroflow.core.image_match.capture_bgr", side_effect=[(hit, (100, 200)), (self.screen, (100, 200))]),
              patch("macroflow.core.image_match.load_image", return_value=self.template),
              patch("macroflow.execution.player.image.find_template", wraps=find_template) as find,
              patch("macroflow.execution.player.image.time.perf_counter", side_effect=[0.0, 1.0]),
              self.assertRaises(PlaybackStopped)):
            self.execute(player, action_module=module)
        self.assertEqual([item.kwargs["diagnostics"]["reason"] for item in find.call_args_list],
                         ["matched", "below_threshold"])
        player._click_module_point.assert_not_called()

    def test_live_reference_with_empty_row_template_dispatches_registered_click(self):
        player = self.player()
        self.screen[5:13, 7:17] = self.template
        with (patch("macroflow.core.image_match.capture_bgr", return_value=(self.screen, (100, 200))),
              patch("macroflow.core.image_match.load_image", return_value=self.template)):
            self.execute(player)
        player._click_module_point.assert_called_once_with(112, 209, "left", 1, None, hold_ms=30, interval_ms=50)
        self.assertIn("结算关闭 执行结果：成功", self.traces(player))

    def test_recognition_object_is_not_a_runnable_action_module(self):
        player = self.player()
        with (patch("macroflow.core.image_match.capture_bgr") as capture,
              self.assertRaisesRegex((RuntimeError, ValueError), "动作模块不存在或类型无效")):
            self.execute(player, action_module=self.recognition())
        capture.assert_not_called()
        player._click_module_point.assert_not_called()


if __name__ == "__main__":
    unittest.main()
