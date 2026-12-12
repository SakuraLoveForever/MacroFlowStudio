import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.helpers.core import add_src_to_path


class PythonScriptTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'logic.py'

    def write(self, text):
        self.path.write_text(text, encoding='utf-8')

    def test_load_does_not_execute_and_save_never_overwrites_python(self):
        from macroflow.core.storage import load_script, save_script
        self.write('raise RuntimeError("do not execute while loading")\ndef main(ctx): pass\n')
        script = load_script(self.path)
        self.assertEqual(script.actions, [{'type': 'python_script', 'path': str(self.path.resolve())}])
        with self.assertRaises(ValueError):
            save_script(script, self.path)
        self.assertTrue(self.path.read_text().startswith('raise'))

    def player(self):
        from macroflow.execution.player import MacroPlayer
        player = MacroPlayer(on_log=Mock())
        player._execute_action = Mock(return_value=None)
        return player

    def run_code(self, player):
        from macroflow.execution.python_script import run_python_script
        return run_python_script(self.path, player, None, set(), 0)

    def test_code_calls_actions_and_reloads_latest_source(self):
        player = self.player()
        self.write('def main(ctx):\n    for key in "2v": ctx.press(key)\n    ctx.wait(ms=50)\n    print("done")\n')
        self.run_code(player)
        self.assertEqual([c.args[0]['type'] for c in player._execute_action.call_args_list], ['key_press', 'key_press', 'delay'])
        self.assertEqual(player._execute_action.call_args_list[0].args[0]['vk'], 50)
        player._execute_action.reset_mock()
        self.write('def main(ctx):\n    ctx.press("F2")\n')
        self.run_code(player)
        self.assertEqual(player._execute_action.call_args.args[0]['vk'], 113)

    def test_action_shorthand_and_dictionary_send_the_same_payload(self):
        player = self.player()
        self.write('def main(ctx):\n    ctx.action("delay", ms=50)\n'
                   '    ctx.action({"type": "delay", "ms": 50})\n')
        self.run_code(player)
        self.assertEqual([call.args[0] for call in player._execute_action.call_args_list],
                         [{'type': 'delay', 'ms': 50}] * 2)

    def test_navigate_sends_map_target_and_optional_waypoints_to_the_player(self):
        player = self.player()
        self.write('def main(ctx):\n'
                   '    ctx.navigate(6127, 4352, 968)\n'
                   '    ctx.navigate(4, 5, 6, map_id=109000, waypoints=((1, 2, 3),))\n')
        self.run_code(player)
        self.assertEqual([call.args[0] for call in player._execute_action.call_args_list], [
            {'algorithm': 'dijkstra', 'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [6127, 4352, 968]},
            {'algorithm': 'dijkstra', 'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': [4, 5, 6],
             'waypoints': [[1, 2, 3]]},
        ])

    def test_create_room_passes_room_selection_and_password_to_the_player(self):
        player = self.player()
        self.write('def main(ctx):\n'
                   '    ctx.create_room()\n'
                   '    ctx.create_room(channel="challenge", mode="1002:62", difficulty=2, password="abc1")\n')
        self.run_code(player)
        self.assertEqual([call.args[0] for call in player._execute_action.call_args_list], [
            {'type': 'ssjj_create_and_join_room', 'channel': 'challenge', 'mode': 'zombie_siege',
             'difficulty': 1, 'room_password': ''},
            {'type': 'ssjj_create_and_join_room', 'channel': 'challenge', 'mode': '1002:62',
             'difficulty': 2, 'room_password': 'abc1'},
        ])

    def test_aim_passes_duration_target_and_weapon_skill_to_the_player(self):
        player = self.player()
        self.write('def main(ctx):\n'
                   '    ctx.aim()\n'
                   '    ctx.aim(13, target_point="center", use_weapon_skill=False)\n')
        self.run_code(player)
        self.assertEqual([call.args[0] for call in player._execute_action.call_args_list], [
            {'type': 'ssjj_challenge_aim', 'seconds': 0, 'target_point': 'feet', 'use_weapon_skill': True},
            {'type': 'ssjj_challenge_aim', 'seconds': 13, 'target_point': 'center', 'use_weapon_skill': False},
        ])

    def test_action_shorthand_rejects_ambiguous_or_invalid_arguments(self):
        from macroflow.execution.python_script import ScriptContext

        connection = Mock()
        ctx = ScriptContext(connection, self.path.parent)
        with self.assertRaisesRegex(TypeError, 'type'):
            ctx.action('delay', type='text', ms=50)
        with self.assertRaisesRegex(TypeError, '字典'):
            ctx.action({'type': 'delay'}, ms=50)
        with self.assertRaisesRegex(TypeError, '动作类型'):
            ctx.action(50)
        connection.send.assert_not_called()

    def test_mojin_example_dispatches_four_actions_in_order(self):
        example_dir = Path(__file__).resolve().parents[1] / 'scripts' / 'python'
        example = example_dir / 'mojin_actions.py'
        (self.path.parent / 'mojin_aim.py').write_bytes((example_dir / 'mojin_aim.py').read_bytes())
        self.path.write_bytes(example.read_bytes())
        player = self.player()
        self.run_code(player)
        self.assertEqual([call.args[0] for call in player._execute_action.call_args_list], [
            {'algorithm': 'dijkstra', 'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': [6090.91, 5549.29, 1325.97],
             'attack_at_goal': False},
            {'type': 'ssjj_mojin_aim_start'},
            {'type': 'delay', 'ms': 60000},
            {'type': 'ssjj_mojin_aim_stop'},
        ])

    def test_named_mojin_script_enters_continuous_match_loop_without_a_battle_action(self):
        self.path = Path(__file__).resolve().parents[1] / 'scripts' / 'python' / '摸金战场.py'
        player = self.player()

        with patch('macroflow.execution.mojin_loop.run_mojin_loop', return_value=None) as loop:
            self.run_code(player)

        loop.assert_called_once_with(
            player, target=None, waypoints=(), protocol_matching=True,
            combat_options=dict(travel_distance=100, station_distance=8000, clear_wait=.5,
                                auto_attack=True, auto_fire=True, show_aim=True,
                                normal_actions=(('1', 100),), normal_cooldown=10,
                                boss_actions=(), boss_cooldown=10))
        player._execute_action.assert_not_called()

    def test_reloads_sibling_after_same_size_edit_with_same_cache_timestamp(self):
        import os
        import py_compile

        folder = self.path.parent
        package = folder / 'sibling_package'
        package.mkdir()
        (package / '__init__.py').write_text('', encoding='utf-8')
        for name, helper in (
            ('sibling_actions', folder / 'sibling_actions.py'),
            ('sibling_package.actions', package / 'actions.py'),
        ):
            with self.subTest(module=name):
                self.write(f'from {name} import run\ndef main(ctx):\n    run(ctx)\n')
                helper.write_text('def run(ctx):\n    ctx.wait(ms=10)\n', encoding='utf-8')
                timestamp = helper.stat()
                py_compile.compile(str(helper), doraise=True,
                                   invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
                player = self.player()
                self.run_code(player)
                self.assertEqual(player._execute_action.call_args.args[0]['ms'], 10)
                helper.write_text('def run(ctx):\n    ctx.wait(ms=20)\n', encoding='utf-8')
                os.utime(helper, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
                self.run_code(player)
                self.assertEqual(player._execute_action.call_args.args[0]['ms'], 20)

    def test_script_exception_keeps_only_the_plain_message(self):
        self.write('def main(ctx):\n    raise RuntimeError("没有找到可用结算圈")\n')
        with self.assertRaises(RuntimeError) as caught:
            self.run_code(self.player())
        self.assertEqual(str(caught.exception), '没有找到可用结算圈')

    def test_syntax_error_reports_a_chinese_label_and_line_without_source(self):
        self.write('def main(ctx):\n    private_script_marker =\n')
        with self.assertRaises(RuntimeError) as caught:
            self.run_code(self.player())
        message = str(caught.exception)
        self.assertIn('语法错误', message)
        self.assertRegex(message, r'第\s*2\s*行')
        self.assertNotIn('private_script_marker', message)
        self.assertNotIn(self.path.name, message)
        self.assertNotIn('Traceback', message)

    def test_parent_request_error_keeps_only_the_plain_reason(self):
        self.write('def main(ctx):\n    ctx.press("a")\n')
        player = self.player()
        player._execute_action.side_effect = RuntimeError('当前无法发送输入')
        with self.assertRaises(RuntimeError) as caught:
            self.run_code(player)
        self.assertEqual(str(caught.exception), '当前无法发送输入')
        player._execute_action.assert_called_once()

    def test_route_death_escapes_python_worker_for_script_restart(self):
        from macroflow.execution.ssjj_navigation import RouteActorDead

        self.write('def main(ctx):\n    ctx.navigate_mojin(1, 2, 3)\n')
        player = self.player()
        player._execute_action.side_effect = RouteActorDead('角色已死亡')
        with self.assertRaises(RouteActorDead):
            self.run_code(player)

    def test_stop_terminates_busy_loop(self):
        from macroflow.execution.player.control import PlaybackStopped
        player = self.player()
        self.write('def main(ctx):\n    while True: pass\n')
        timer = threading.Timer(0.8, player.stop)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with self.assertRaises(PlaybackStopped):
            self.run_code(player)
        self.assertLess(time.monotonic() - started, 4)

    def test_rpc_returns_results_and_relative_paths(self):
        player = self.player()
        self.write('def main(ctx):\n    assert ctx.exists("target.png")\n    assert ctx.read_text() == "hello"\n    ctx.run_script("next.json", repeats=2)\n')
        player._execute_action.return_value = None
        from unittest.mock import patch
        with patch('macroflow.core.image_match.find_template', return_value={'x': 1}), patch('macroflow.core.ocr.recognize_region', return_value='hello'):
            self.run_code(player)
        self.assertEqual(player._execute_action.call_args.args[0]['script'], str(self.path.parent / 'next.json'))

    def test_pure_code_respects_pause_and_resume(self):
        player = self.player()
        self.write('def main(ctx):\n    ctx.press("a")\n    ctx.press("b")\n')
        first = threading.Event()
        def action(*args, **kwargs):
            if not first.is_set():
                player.pause()
                first.set()
        player._execute_action.side_effect = action
        errors = []
        def work():
            try: self.run_code(player)
            except BaseException as exc: errors.append(exc)
        thread = threading.Thread(target=work)
        thread.start()
        try:
            self.assertTrue(first.wait(4))
            time.sleep(0.15)
            self.assertEqual(player._execute_action.call_count, 1)
        finally:
            player.resume()
            thread.join(4)
            if thread.is_alive(): player.stop(); thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(player._execute_action.call_count, 2)

    def test_reference_python_file_and_recursion_detection(self):
        from macroflow.execution.player import MacroPlayer
        from macroflow.execution.python_script import run_python_script
        self.write('def main(ctx):\n    ctx.log("referenced")\n')
        player = MacroPlayer()
        player._execute_action({'type': 'script_ref', 'script': str(self.path)}, None)
        with self.assertRaisesRegex(RuntimeError, '循环引用'):
            run_python_script(self.path, player, None, {str(self.path)}, 0)

    def test_export_declared_assets_and_remap_module_binding_without_executing(self):
        import json
        import zipfile
        from unittest.mock import patch
        from macroflow.core import storage
        from macroflow.core.bundles import export_bundle, import_bundle
        self.write('MACROFLOW = {"files": ["target.png", "next.json"], "modules": ["module:original"]}\ndef main(ctx):\n    raise RuntimeError("never run during import")\n')
        root = self.path.parent
        (root / 'target.png').write_bytes(b'asset')
        (root / 'next.json').write_text(json.dumps({'name': 'next', 'actions': []}), encoding='utf-8')
        with patch.object(storage, 'BASE_DIR', root), patch.object(storage, 'TEMPLATE_REGIONS_PATH', root / 'modules.json'):
            from macroflow.core.module_schema import new_action_module, new_recognition_module
            storage.save_module_objects({
                'module:original': new_action_module(name='attack', recognition_key='process'),
                'process': new_recognition_module(name='游戏', recognize='process', process_name='Game.exe'),
            })
            script = storage.load_script(self.path)
            bundle = export_bundle(root / 'export.zip', script=script)
            with zipfile.ZipFile(bundle) as archive:
                self.assertIn('python/0001/target.png', archive.namelist())
                self.assertIn('python/0001/next.json', archive.namelist())
            kind, entry = import_bundle(bundle)
            action = storage.load_script(entry).actions[0]
            self.assertNotEqual(action['module_bindings']['module:original'], 'module:original')
            self.assertEqual(storage.resolve_path(action['path']).parent.joinpath('target.png').read_bytes(), b'asset')
            # Re-export uses the imported binding, even while the old ID remains locally.
            again = export_bundle(root / 'again.zip', script=storage.load_script(entry))
            with zipfile.ZipFile(again) as archive:
                modules = json.loads(archive.read('modules.json'))
                self.assertIn(action['module_bindings']['module:original'], modules)
                self.assertNotIn('module:original', modules)

    def test_export_processes_each_entry_manifest_in_the_same_directory(self):
        import zipfile
        from unittest.mock import patch
        from macroflow.core import storage
        from macroflow.core.models import MacroScript
        from macroflow.core.bundles import export_bundle
        root = self.path.parent
        self.write('MACROFLOW = {"files": ["first.txt"]}\ndef main(ctx): pass\n')
        second = root / 'second.py'
        second.write_text('MACROFLOW = {"files": ["second.txt"]}\ndef main(ctx): pass\n', encoding='utf-8')
        for name in ('first.txt', 'second.txt'):
            (root / name).write_text(name, encoding='utf-8')
        script = MacroScript(actions=[storage.load_script(self.path).actions[0], storage.load_script(second).actions[0]])
        with patch.object(storage, 'BASE_DIR', root), patch.object(storage, 'TEMPLATE_REGIONS_PATH', root / 'modules.json'):
            bundle = export_bundle(root / 'both.zip', script=script)
        with zipfile.ZipFile(bundle) as archive:
            self.assertIn('python/0001/first.txt', archive.namelist())
            self.assertIn('python/0001/second.txt', archive.namelist())

    def test_load_rejects_missing_entry_and_discovery_includes_python(self):
        from macroflow.core.storage import load_script
        from macroflow.services.module_library import valid_scripts_in
        self.write('def main(ctx): pass\n')
        self.assertIn(self.path.resolve(), valid_scripts_in(self.path.parent))
        self.write('value = 1\n')
        with self.assertRaisesRegex(ValueError, 'main'):
            load_script(self.path)
