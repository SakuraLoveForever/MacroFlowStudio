"""Background tests for the pure module-to-script helpers used by the Qt page."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macroflow.core.models import MacroScript, ensure_action_ids
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.core.storage import _normalize_object, load_script, save_script
from macroflow.execution.player import MacroPlayer
from macroflow.services import module_library
from macroflow.ui.qt.pages.modules import ModulesPage

MODULE = {
    "name": "测试模块", "category": "switch", "enabled": True,
    "recognize": "image", "template": "templates/a.png", "region": [10, 20, 30, 40],
}


class ModuleLibraryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.scripts = self.root / "关卡"
        self.scripts.mkdir()
        self.empty = self.root / "empty"
        self.empty.mkdir()
        self.script_path = self.scripts / "测试脚本.json"
        script = MacroScript(name="测试脚本", actions=[
            {"type": "delay", "ms": 100},
            {"type": "click", "x": 1, "y": 2},
        ])
        ensure_action_ids(script.actions)
        save_script(script, self.script_path)
        self.objects = {
            'module_a': new_action_module(name='测试模块', recognition_key='recognition'),
            'recognition': new_recognition_module(**MODULE),
        }
        self.patcher = mock.patch(
            "macroflow.services.module_library.load_module_objects", return_value=self.objects)
        self.patcher.start()
        self.core_patcher = mock.patch(
            "macroflow.core.modules.load_module_objects", return_value=self.objects)
        self.core_patcher.start()

    def tearDown(self) -> None:
        self.core_patcher.stop()
        self.patcher.stop()
        self.temp.cleanup()

    def _settings(self) -> dict:
        return {
            "challenge_scripts_dir": str(self.empty),
            "mainline_scripts_dir": str(self.empty),
            "event_scripts_dir": str(self.empty),
            "level_scripts_dir": str(self.scripts),
            "level_pack_scripts_dir": str(self.empty),
            "switch_scripts_dir": str(self.empty),
            "direction_scripts_dir": str(self.empty),
        }

    def test_configured_script_files_filters_invalid_json(self) -> None:
        (self.scripts / "broken.json").write_text("{", encoding="utf-8")
        self.assertEqual(module_library.configured_script_files(self._settings()), [self.script_path])

    def test_both_editors_discover_the_same_configured_scripts(self) -> None:
        from macroflow.ui.dialogs.module_objects import TemplateRegionManagerDialog

        settings = self._settings()
        with mock.patch.object(module_library, "load_app_settings", return_value=settings):
            qt_paths = ModulesPage._script_files(SimpleNamespace(context=SimpleNamespace(settings=settings)))
            tk_paths = TemplateRegionManagerDialog._reference_paths(SimpleNamespace())
        self.assertEqual(qt_paths, [self.script_path])
        self.assertEqual(tk_paths, qt_paths)

    def test_prepend_adds_reference_at_first_row(self) -> None:
        added, skipped, errors = module_library.prepend_module_to_scripts(
            "module_a", "switch", [self.script_path])
        self.assertEqual((added, skipped, errors), (1, [], []))
        actions = load_script(self.script_path).actions
        self.assertEqual(actions[0]["type"], "image_match")
        self.assertTrue(actions[0]["module_ref"])
        self.assertEqual(actions[0]["module_key"], "module_a")
        self.assertEqual(len(actions), 3)

    def test_prepend_skips_global_scripts_for_global_category(self) -> None:
        self.objects['module_a']['category'] = 'script_global'
        global_path = self.scripts / "全局.json"
        save_script(MacroScript(name="全局", actions=[], is_global=True), global_path)
        added, skipped, errors = module_library.prepend_module_to_scripts(
            "module_a", "script_global", [global_path])
        self.assertEqual((added, errors), (0, []))
        self.assertEqual(skipped, [global_path])
        self.assertEqual(load_script(global_path).actions, [])

    def test_prepend_rejects_number_and_disabled_modules(self) -> None:
        self.objects['recognition']['recognize'] = 'number'
        added, skipped, errors = module_library.prepend_module_to_scripts(
            "module_a", "switch", [self.script_path])
        self.assertEqual(added, 0)
        self.assertIn("读取数字", errors[0][1])
        self.objects['recognition']['recognize'] = 'image'
        self.objects['module_a']['enabled'] = False
        added, skipped, errors = module_library.prepend_module_to_scripts(
            "module_a", "switch", [self.script_path])
        self.assertEqual(added, 0)
        self.assertIn("模块已禁用", errors[0][1])
        self.assertEqual(len(load_script(self.script_path).actions), 2)

    def test_find_and_remove_specific_references(self) -> None:
        module_library.prepend_module_to_scripts("module_a", "switch", [self.script_path])
        module_library.prepend_module_to_scripts("module_a", "switch", [self.script_path])
        references = module_library.find_module_references("module_a", [self.script_path])
        self.assertEqual([reference["index"] for reference in references], [0, 1])
        self.assertTrue(references[0]["action"]["module_ref"])

        changed, untouched, errors = module_library.remove_module_references(references[:1])
        self.assertEqual((changed, untouched, errors), (1, [], []))
        remaining = module_library.find_module_references("module_a", [self.script_path])
        self.assertEqual([reference["index"] for reference in remaining], [0])
        self.assertEqual(len(load_script(self.script_path).actions), 3)

        removed, untouched, errors = module_library.remove_module_from_scripts(
            "module_a", [self.script_path, self.scripts / "missing.json"])
        self.assertEqual((removed, untouched), (1, []))
        self.assertEqual(len(errors), 1)
        self.assertEqual(load_script(self.script_path).actions[0]["type"], "delay")

    def test_usage_counts_per_script(self) -> None:
        module_library.prepend_module_to_scripts("module_a", "switch", [self.script_path])
        module_library.prepend_module_to_scripts("module_a", "switch", [self.script_path])
        counts = module_library.module_usage_counts("module_a", [self.script_path])
        self.assertEqual(counts, {self.script_path: 2})
        self.assertEqual(module_library.module_usage_counts("module_b", [self.script_path]), {})

    def test_remove_module_references_skips_stale_indices(self) -> None:
        changed, untouched, errors = module_library.remove_module_references(
            [{"path": self.script_path, "index": 99, "action": {}}])
        self.assertEqual((changed, untouched, errors), (0, [self.script_path], []))
        self.assertEqual(len(load_script(self.script_path).actions), 2)


class ModuleExecutionTestTests(unittest.TestCase):
    def test_busy_single_module_test_does_not_start_playback(self):
        from macroflow.services.module_test import start_module_test
        playback = mock.Mock(running=True)
        self.assertFalse(start_module_test(playback, new_action_module(), {}, key='module:test'))
        playback.play_actions.assert_not_called()

    def test_single_text_module_test_clicks_only_when_expected_text_is_found(self):
        from macroflow.services.module_test import start_module_test
        for recognized, expected_clicks in (("关闭", 1), ("开启", 0)):
            with self.subTest(recognized=recognized):
                recognition = new_recognition_module(
                    name='结算识别', recognize='text', expected_text='关闭',
                    region=[1181, 238, 113, 226])
                obj = new_action_module(name='结算的开启跳过', recognition_key='text',
                                         on_success_actions=[{'type': 'match_click', 'target': 'match',
                                            'button': 'left', 'count': 1, 'hold_ms': 0,
                                            'offset_x': 0, 'offset_y': 0}])
                objects = {'module:test': obj, 'text': recognition}
                player = MacroPlayer()
                player._wait = mock.Mock()
                player.park_cursor_after_click = False
                found = {
                    "text": recognized, "x": 1200, "y": 250, "width": 40,
                    "height": 20, "center_x": 1220, "center_y": 260,
                }

                def play_actions(actions, *, repeats, **kwargs):
                    self.assertIsInstance(actions, list)
                    self.assertTrue(actions[0]["action_id"])
                    with kwargs['guard_scope']():
                        for repeat in range(repeats):
                            for action in actions:
                                player._execute_image(action, None)
                    return True

                playback = mock.Mock(running=False)
                playback.play_actions.side_effect = play_actions
                caller = SimpleNamespace(
                    context=SimpleNamespace(
                        module_objects=objects, playback=playback,
                        recording=SimpleNamespace(running=False), bound_hwnd=None,
                    ),
                    banner=mock.Mock(),
                )
                with mock.patch("macroflow.execution.player.image.recognize_region_with_boxes",
                                   return_value=(recognized, [found])), \
                        mock.patch("macroflow.execution.player.modules.send_move_absolute") as move, \
                        mock.patch("macroflow.execution.player.modules.send_button") as button:
                    start_module_test(playback, obj, objects, key='module:test')
                self.assertEqual(move.call_args_list,
                                 [mock.call(1220, 260)] * expected_clicks)
                self.assertEqual(button.call_args_list,
                                 [mock.call("left", True), mock.call("left", False)]
                                 * expected_clicks)
                playback.play_actions.assert_called_once()


if __name__ == "__main__":
    unittest.main()
