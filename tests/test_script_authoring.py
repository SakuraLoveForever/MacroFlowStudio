from importlib.util import find_spec, module_from_spec
from pathlib import Path
import runpy
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

from macroflow import script_source
from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.execution.python_script import ScriptContext
from macroflow.script_sidecar import save_legacy_plan
from macroflow.script_metadata import script_metadata_path


class ScriptAuthoringTests(unittest.TestCase):
    def test_saver_imports_with_an_earlier_script_source_still_loaded(self):
        cached = ModuleType(script_source.__name__)
        cached.__dict__.update({key: value for key, value in vars(script_source).items()
                                if key != "literal_keyword_nodes"})
        spec = find_spec("macroflow.script_files")
        saver = module_from_spec(spec)
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, {cached.__name__: cached}):
            spec.loader.exec_module(saver)
            source = Path(folder) / "copied.py"
            script = MacroScript(actions=[{"type": "delay", "ms": 2}])
            self.assertEqual(saver.save_action_plan(script, source), source)
            self.assertEqual(storage.load_script(source).actions, script.actions)
            self.assertFalse(script_metadata_path(source).exists())

    def test_navigation_distances_round_trip_in_json_and_python(self):
        action = {"type": "ssjj_mojin_navigate", "map_id": 47, "target": [6127, 4352, 968],
                  "algorithm": "dijkstra", "corridor_tolerance": 92.5,
                  "engage_distance": 1200, "aim_distance": 1800.5}
        with tempfile.TemporaryDirectory() as folder:
            for suffix in (".json", ".py"):
                with self.subTest(suffix=suffix):
                    path = Path(folder) / ("route" + suffix)
                    storage.save_script(MacroScript(actions=[action]), path)
                    restored, = storage.load_script(path, strict=True).actions
                    self.assertEqual(restored["corridor_tolerance"], 92.5)
                    self.assertEqual(restored["engage_distance"], 1200)
                    self.assertEqual(restored["aim_distance"], 1800.5)
                    if suffix == ".py":
                        self.assertIn("corridor_tolerance=92.5", path.read_text(encoding="utf-8"))

    def test_recorded_script_file_can_be_copied_by_itself_and_edited(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, copy = root / "任务A.py", root / "任务B.py"
            settings = {
                "record_mode": "relative",
                "recorded_screen": {"left": -1920, "top": 0, "width": 1920, "height": 1080},
                "bound_window": {"title": "测试窗口"},
            }
            actions = [
                {"type": "delay", "ms": 10, "recorded_at_ms": 283.4, "action_id": "wait"},
                {"type": "image_match", "module_ref": True, "module_key": "module:guard",
                 "region": [10, 20, 30, 40], "action_id": "guard"},
                {"type": "jump", "jump_action_id": "wait", "action_id": "jump"},
            ]
            storage.save_script(MacroScript(settings=settings, actions=actions), source)
            original = source.read_bytes()
            copy.write_bytes(original.replace(b"wait(10,", b"wait(20,", 1))
            self.assertFalse(source.with_suffix(".py.meta").exists())
            self.assertFalse(copy.with_suffix(".py.meta").exists())
            restored = storage.load_script(source, strict=True)
            modified = storage.load_script(copy, strict=True)
            self.assertEqual((restored.name, modified.name), (source.stem, copy.stem))
            self.assertEqual(restored.settings, settings)
            self.assertEqual(modified.settings, settings)
            self.assertEqual(restored.actions, actions)
            self.assertEqual(modified.actions, [actions[0] | {"ms": 20}, *actions[1:]])
            self.assertEqual(source.read_bytes(), original)

    def test_save_as_uses_latest_native_source_and_keeps_identity_after_parameter_edit(self):
        from macroflow.services.session import ScriptSession

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, copy = root / "source.py", root / "copy.py"
            storage.save_script(MacroScript(actions=[
                {"type": "delay", "ms": 10, "action_id": "workflow-start"},
            ]), source)
            session = ScriptSession.load(source)
            body = source.read_text("utf-8")
            source.write_text(body.replace("wait(10,", "wait(200,"), encoding="utf-8")
            session.save(copy)
            selected = storage.load_script(copy).actions[0]
            self.assertEqual(selected["ms"], 200)
            self.assertEqual(selected["action_id"], "workflow-start")
            self.assertIn("wait(200,", source.read_text("utf-8"))

    def test_deleting_one_identical_named_call_preserves_the_other_saved_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.py"
            actions = [
                {"type": "image_match", "module_ref": True, "module_key": "module:default",
                 "region": [0, 0, 10, 10], "action_id": "first"},
                {"type": "image_match", "module_ref": True, "module_key": "module:default",
                 "region": [10, 20, 30, 40], "action_id": "second"},
            ]
            modules = {"module:default": {"name": "准备游戏", "module_kind": "action"}}
            with patch.object(storage, "load_module_objects", return_value=modules):
                save_legacy_plan(MacroScript(actions=actions), source)
                lines = source.read_text("utf-8").splitlines(keepends=True)
                delete_at = next(i for i, line in enumerate(lines) if line.lstrip().startswith("module("))
                del lines[delete_at]
                source.write_text("".join(lines), encoding="utf-8")
                self.assertEqual(storage.load_script(source).actions, [actions[1]])

    def test_edited_label_claims_saved_binding_once_before_new_same_name_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "labeled.py"
            actions = [
                {"type": "image_match", "module_ref": True, "module_key": "module:guard",
                 "region": [1, 2, 3, 4], "action_id": "guard-id"},
                {"type": "jump", "jump_action_id": "guard-id", "action_id": "jump-id"},
            ]
            modules = {"module:guard": {"name": "Guard", "module_kind": "action", "category": "special"}}
            with patch.object(storage, "load_module_objects", return_value=modules):
                save_legacy_plan(MacroScript(actions=actions), source)
                edited = source.read_text("utf-8").replace(
                    "module('Guard', label='第 1 步'),",
                    "module('Guard', threshold=.9, label='第 1 步'),\n"
                    "        module('Guard', threshold=.8),",
                )
                source.write_text(edited, encoding="utf-8")
                old, added, jump = storage.load_script(source).actions
                self.assertEqual((old["action_id"], old["region"]), ("guard-id", [1, 2, 3, 4]))
                self.assertNotEqual(added["action_id"], old["action_id"])
                self.assertEqual(added["region"], [])
                self.assertEqual(jump["jump_action_id"], old["action_id"])

    def test_unlabeled_same_name_edits_do_not_guess_which_row_keeps_a_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "unlabeled.py"
            actions = [
                {"type": "image_match", "module_ref": True, "module_key": "module:guard",
                 "region": [1, 2, 3, 4], "action_id": "guard-id"},
            ]
            modules = {"module:guard": {"name": "Guard", "module_kind": "action", "category": "special"}}
            with patch.object(storage, "load_module_objects", return_value=modules):
                save_legacy_plan(MacroScript(actions=actions), source)
                edited = source.read_text("utf-8").replace(
                    "module('Guard'),",
                    "module('Guard', threshold=.9),\n"
                    "        module('Guard', threshold=.8),",
                )
                source.write_text(edited, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "无法确定"):
                    storage.load_script(source)

    def test_named_literal_points_and_timing_expand_to_native_rows(self):
        source = """from macroflow.script_code import attack_point, clear_enemies, navigate_to, sequence

地图 = 47
站位 = (100, 200, 300)
拐点 = (80, 90, 100)
门 = (200, 201, 300)
等待秒数 = 2

def build_script():
    return sequence(
        navigate_to(站位, map_id=地图, via=[拐点], label='到站'),
        clear_enemies(map_id=地图, stand=站位, no_target_seconds=等待秒数),
        attack_point(门, map_id=地图, stand=站位, seconds=5),
        settings={'category': 'mainline'},
    )
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'named.py'
            path.write_text(source, encoding='utf-8')
            plan = storage.load_script(path, strict=True)
            walk, clear, attack = plan.actions
            self.assertEqual([row['type'] for row in plan.actions], ['ssjj_mojin_navigate', 'ssjj_aim', 'ssjj_aim'])
            self.assertEqual(walk['waypoints'], [[80, 90, 100]])
            self.assertEqual(walk['target'], clear['required_origin'])
            self.assertEqual(walk['target'], attack['required_origin'])
            self.assertEqual((clear['clear_ms'], attack['fixed_duration_ms'], attack['fixed_target']),
                             (2000, 5000, [200, 201, 300]))
            path.write_text(source.replace('站位 = (100, 200, 300)', '站位 = (110, 200, 300)'), encoding='utf-8')
            moved, cleared, fixed = storage.load_script(path).actions
            self.assertEqual((moved['target'], cleared['required_origin'], fixed['required_origin']),
                             ([110, 200, 300],) * 3)
            self.assertEqual(moved['action_id'], walk['action_id'])

    def test_renaming_a_named_script_reference_preserves_other_use_of_constant(self):
        from macroflow.script_files import remap_action_plan_references

        source = """from macroflow.script_code import run_script, sequence

子脚本 = './before.py'

def build_script():
    return sequence(run_script(子脚本, label=子脚本), settings={})
"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plan, before, after = (root / name for name in ('parent.py', 'before.py', 'after.py'))
            after.write_text('def main(ctx):\n    pass\n', encoding='utf-8')
            plan.write_text(source, encoding='utf-8')
            self.assertEqual(remap_action_plan_references(plan, {before.resolve(): str(after)}), 1)
            self.assertIn("子脚本 = './before.py'", plan.read_text(encoding='utf-8'))
            self.assertEqual(storage.load_script(plan).actions[0]['script'], str(after.resolve()))

    def test_route_shorthand_uses_one_map_and_the_preceding_stop(self):
        source = """from macroflow.script_code import sequence, wait, 原地清怪, 定点攻击, 寻路到

地图 = 47
站位 = (100, 200, 300)
门 = (200, 201, 300)

def build_script():
    return sequence(
        寻路到(站位),
        wait(seconds=1),
        原地清怪(无目标秒数=2),
        定点攻击(门, 最多秒数=5),
        map_id=地图,
        settings={'category': 'mainline'},
    )
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'short.py'
            path.write_text(source, encoding='utf-8')
            compiled = storage.load_script(path, strict=True)
            returned = runpy.run_path(str(path))['build_script']()
            walk, _, clear, attack = compiled.actions
            self.assertEqual(compiled.settings, {'category': 'mainline'})
            self.assertEqual([walk['map_id'], clear['map_id'], attack['map_id']], [47] * 3)
            self.assertEqual(clear['required_origin'], walk['target'])
            self.assertEqual(attack['required_origin'], walk['target'])
            for loaded, constructed in zip(compiled.actions, returned, strict=True):
                self.assertEqual({k: v for k, v in loaded.items() if k != 'action_id'}, constructed)
                self.assertNotIn('_source_route_scope', loaded)

    def test_route_shorthand_requires_same_map_and_no_intervening_logic(self):
        header = 'from macroflow.script_code import action, sequence, 原地清怪, 寻路到\n'
        cases = (
            ('原地清怪(无目标秒数=2), map_id=47', '没有可沿用'),
            ('寻路到((100, 200, 300))', '请在 sequence 中声明 map_id'),
            ('寻路到((100, 200, 300), 地图=62), 原地清怪(无目标秒数=2), map_id=47', '同地图'),
            ('寻路到((100, 200, 300)), action("python_script"), 原地清怪(无目标秒数=2), map_id=47',
             '没有可沿用'),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'short.py'
            for calls, error in cases:
                with self.subTest(calls=calls):
                    path.write_text(header + f'def build_script():\n    return sequence({calls})\n', encoding='utf-8')
                    with self.assertRaisesRegex(ValueError, error):
                        storage.load_script(path, strict=True)
            path.write_text(header + 'def build_script():\n'
                            '    return sequence(原地清怪(无目标秒数=2, 站位=(100, 200, 300)), map_id=47)\n',
                            encoding='utf-8')
            clear, = storage.load_script(path, strict=True).actions
            self.assertEqual((clear['map_id'], clear['required_origin']), (47, [100, 200, 300]))

    def test_numbered_route_uses_existing_minimap_slot_and_timed_aim(self):
        source = """from macroflow.script_code import sequence, 原地自瞄, 寻路到

def build_script():
    return sequence(
        寻路到(3, 必经=[2]),
        原地自瞄(持续秒数=5),
        寻路到(4),
        map_id=47,
        route_slot=2,
    )
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'short.py'
            path.write_text(source, encoding='utf-8')
            points = ((100, 100, 10), (200, 200, 20), (300, 300, 30), (400, 400, 40))
            with patch('macroflow.execution.ssjj_numbered_route.load_route_slot', return_value=points) as load:
                approach, aim, continued = storage.load_script(path, strict=True).actions
            load.assert_called_once_with(47, 2)
        self.assertEqual(approach['numbered_visits'], [2, 3])
        self.assertEqual(approach['waypoints'], [[200, 200, 20]])
        self.assertEqual(aim['required_origin'], approach['target'])
        self.assertEqual((aim['seconds'], aim['hold_until_settle']), (5, True))
        self.assertEqual(continued['numbered_visits'], [4])

    def test_station_aim_requires_exactly_one_finish_condition(self):
        from macroflow.script_code import 原地自瞄

        for params in ({}, {'持续秒数': 5, '无目标秒数': 2}):
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, '一种结束条件'):
                原地自瞄(**params)

    def test_action_plan_constants_do_not_execute_expressions(self):
        source = """from macroflow.script_code import sequence, wait

秒数 = print('unexpected')

def build_script():
    return sequence(wait(seconds=秒数), settings={})
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'invalid.py'
            path.write_text(source, encoding='utf-8')
            with patch('builtins.print') as printed:
                with self.assertRaisesRegex(ValueError, '常量 秒数 必须是字面量'):
                    storage.load_script(path)
            printed.assert_not_called()

    def test_handwritten_actions_open_without_executing_source(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "handwritten.py"
            source.write_text(
                "from macroflow.script_code import click, jump, sequence\n"
                "def build_script():\n"
                "    return sequence(click(70, 30, label='再次尝试'), jump('再次尝试'))\n",
                encoding="utf-8",
            )
            script = storage.load_script(source, strict=True)
            self.assertEqual([(a["type"], a.get("x")) for a in script.actions],
                             [("click", 70), ("jump", None)])
            self.assertEqual(script.actions[1]["jump_action_id"], script.actions[0]["action_id"])
            self.assertEqual(runpy.run_path(str(source))["build_script"]()[0]["x"], 70)

            source.write_text("raise RuntimeError('must never execute')\n" + source.read_text("utf-8"),
                              encoding="utf-8")
            with self.assertRaises(ValueError):
                storage.load_script(source, strict=True)

    def test_conversion_preserves_recording_and_uses_source_values(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "native.py"
            original = MacroScript(
                name="录制",
                settings={"recorded_screen": {"left": -1920, "top": 0, "width": 1920, "height": 1080}},
                actions=[
                    {"type": "click", "x": 60, "y": 30, "button": "left", "action_id": "click-id"},
                    {"type": "jump", "jump_action_id": "click-id", "action_id": "jump-id"},
                    {"type": "key", "vk": 65, "down": False, "recorded_at_ms": 283.4,
                     "action_id": "recording-id"},
                ],
            )
            storage.save_script(original, source)
            body = source.read_text(encoding="utf-8")
            self.assertIn("key_up('A', at_ms=283.4,", body)
            self.assertIn("action_id='click-id'", body)
            self.assertIn("settings={'recorded_screen':", body)
            restored = storage.load_script(source)
            self.assertEqual(restored.to_dict(), original.to_dict() | {"name": source.stem})
            source.write_text(body.replace("click(60, 30", "click(90, 30"), encoding="utf-8")
            edited = storage.load_script(source)
            self.assertEqual(edited.actions[0]["x"], 90)
            self.assertEqual(edited.actions[1]["jump_action_id"], edited.actions[0]["action_id"])
            self.assertEqual(edited.actions[2]["recorded_at_ms"], 283.4)

    def test_legacy_pair_remains_editable_and_save_as_leaves_original_pair(self):
        from macroflow.services.session import ScriptSession

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, copy = root / "legacy.py", root / "copy.py"
            original = MacroScript(name="旧名称", actions=[{"type": "delay", "ms": 10, "action_id": "wait"}])
            save_legacy_plan(original, source)
            companion = script_metadata_path(source)
            session = ScriptSession.load(source)
            session.update_action(0, original.actions[0] | {"ms": 20})
            session.save()
            self.assertTrue(companion.exists())
            self.assertIn("wait(20)", source.read_text("utf-8"))
            self.assertEqual(storage.load_script(source).name, "旧名称")
            original_pair = source.read_bytes(), companion.read_bytes()
            session.save(copy)
            self.assertEqual((source.read_bytes(), companion.read_bytes()), original_pair)
            self.assertFalse(script_metadata_path(copy).exists())
            self.assertEqual(session.script.name, copy.stem)
            self.assertEqual(storage.load_script(copy).actions, session.script.actions)
            script_metadata_path(copy).write_text("stale invalid data", encoding="utf-8")
            self.assertEqual(storage.load_script(copy).actions[0]["ms"], 20)

    def test_failed_replace_leaves_a_saved_script_and_its_directory_intact(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "native.py"
            script = MacroScript(actions=[{"type": "delay", "ms": 10}])
            storage.save_script(script, source)
            original = source.read_bytes()
            script.actions[0]["ms"] = 20
            with patch("macroflow.script_source.os.replace", side_effect=OSError("test write error")):
                with self.assertRaisesRegex(OSError, "test write error"):
                    storage.save_script(script, source)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(list(root.iterdir()), [source])

    def test_named_recognition_rejects_duplicate_images(self):
        class RequestReceiver:
            def send(self, request):
                self.request = request

            def recv(self):
                return True, self.request[1]["template"]

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            images = base / "images"
            image = images / "nested" / "画面名.png"
            image.parent.mkdir(parents=True)
            image.touch()
            with patch.object(storage, "IMAGES_DIR", images), \
                    patch.object(storage, "load_module_images_dir", return_value=images):
                ctx = ScriptContext(RequestReceiver(), base)
                self.assertEqual(ctx.exists("画面名"), str(image))
                (images / "画面名.jpg").touch()
                with self.assertRaisesRegex(ValueError, "重名"):
                    ctx.exists("画面名")
                with self.assertRaisesRegex(ValueError, "不存在"):
                    ctx.exists("没有图片")

    def test_nested_python_action_plan_can_call_another_and_detect_cycle(self):
        from macroflow.execution.player import MacroPlayer

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first, second = root / "first.py", root / "second.py"
            for path, target in [(first, second), (second, first)]:
                path.write_text("from macroflow.script_code import run_script, sequence\n"
                                "def build_script():\n"
                                f"    return sequence(run_script({target.name!r}))\n", encoding="utf-8")
            player = MacroPlayer()
            with self.assertRaisesRegex(RuntimeError, "循环引用"):
                player._execute_action({"type": "script_ref", "script": str(first)}, None)
