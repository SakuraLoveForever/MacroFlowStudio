"""Source-free built-in plugin packaging and the real script entry boundary."""
import argparse
import ast
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import shutil
import sys
import threading
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core import external_plugins, storage
from macroflow.execution import python_script
from tools import release_protection


ROOT = Path(__file__).resolve().parents[1]


class BuiltinPluginReleaseTests(unittest.TestCase):
    def staged_plugins(self, directory):
        self.assertTrue(hasattr(release_protection, "builtin_plugin_data"))
        entries = release_protection.builtin_plugin_data(
            ROOT / "src/macroflow/builtin_plugins", directory / "compiled")
        bundle = directory / "bundle"
        for source, target in entries:
            destination = bundle / target / Path(source).name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        return bundle / "macroflow/builtin_plugins", entries

    def test_protected_data_contains_valid_bytecode_and_no_project_source_or_cache(self):
        with TemporaryDirectory() as folder:
            root, entries = self.staged_plugins(Path(folder))
            self.assertEqual({p.name for p in root.iterdir()}, {"microclient_cache", "microclient_tools"})
            self.assertFalse(any(p.suffix == ".py" or "__pycache__" in p.parts for p in root.rglob("*")))
            for package in root.iterdir():
                manifest = json.loads((package / "plugin.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["entry"], "main.pyc")
                entry = package / manifest["entry"]
                self.assertEqual(entry.read_bytes()[:4], importlib.util.MAGIC_NUMBER)
                code = importlib.machinery.SourcelessFileLoader("plugin", str(entry)).get_code("plugin")
                self.assertEqual(code.co_filename, f"macroflow/builtin_plugins/{package.name}/main.pyc")
                self.assertIn("main", code.co_names)
                self.assertEqual(code, compile(
                    (ROOT / "src/macroflow/builtin_plugins" / package.name / "main.py").read_bytes(),
                    code.co_filename, "exec"))
                original = json.loads((ROOT / "src/macroflow/builtin_plugins" / package.name / "plugin.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest, {**original, "entry": "main.pyc"})
            self.assertEqual((root / "microclient_tools/config.json").read_bytes(),
                             (ROOT / "src/macroflow/builtin_plugins/microclient_tools/config.json").read_bytes())
            first = {str(Path(target) / Path(source).name): Path(source).read_bytes() for source, target in entries}
            self.assertEqual(first, {str(Path(target) / Path(source).name): Path(source).read_bytes()
                                     for source, target in release_protection.builtin_plugin_data(
                                         ROOT / "src/macroflow/builtin_plugins", Path(folder) / "compiled")})

    def test_same_version_compiled_entry_upgrade_keeps_config_and_custom_files(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            compiled, _ = self.staged_plugins(root)
            plugins = root / "plugins"
            renamed = plugins / "自定义目录"
            renamed.mkdir(parents=True)
            original = ROOT / "src/macroflow/builtin_plugins/microclient_tools"
            for name in ("plugin.json", "main.py"):
                shutil.copy2(original / name, renamed / name)
            old_source = 'def main(ctx):\n    ctx.log("old customized entry")\n'
            (renamed / "main.py").write_text(old_source, encoding="utf-8")
            (renamed / "config.json").write_text('{"scaling_guard":false}', encoding="utf-8")
            (renamed / "custom.py").write_text("CUSTOM = True", encoding="utf-8")
            with patch.object(external_plugins, "BUILTIN_PLUGINS_DIR", compiled):
                seeded = external_plugins.seed_builtin_plugins(plugins)
            self.assertIn(("microclient_tools", "updated"), seeded)
            self.assertEqual((renamed / "main.py").read_text(encoding="utf-8"), old_source)
            self.assertTrue((renamed / "main.pyc").is_file())
            self.assertEqual((renamed / "config.json").read_text(encoding="utf-8"), '{"scaling_guard":false}')
            self.assertEqual((renamed / "custom.py").read_text(encoding="utf-8"), "CUSTOM = True")
            plugin = next(p for p in external_plugins.discover_plugins(plugins) if p.path == renamed)
            self.assertEqual(plugin.entry, renamed / "main.pyc")
            with patch.object(external_plugins, "BUILTIN_PLUGINS_DIR", compiled):
                self.assertEqual(external_plugins.seed_builtin_plugins(plugins), [])
            old_action = storage.load_script(renamed / "main.py").actions[0]
            self.assertEqual(old_action["path"], str((renamed / "main.py").resolve()))
            connection, resumed = Mock(), Mock()
            connection.recv.return_value = (True, None)
            cwd, old_path, old_meta = Path.cwd(), sys.path[:], sys.meta_path[:]
            try:
                python_script._worker(old_action["path"], connection, resumed)
            finally:
                os.chdir(cwd)
                sys.path[:] = old_path
                sys.meta_path[:] = old_meta
            self.assertIn((("log", {"message": "old customized entry"}),),
                          [call.args for call in connection.send.call_args_list])
            self.assertIn((("done", {}),), [call.args for call in connection.send.call_args_list])
            with patch.object(external_plugins, "BUILTIN_PLUGINS_DIR", original.parent):
                external_plugins.seed_builtin_plugins(plugins)
            self.assertTrue((renamed / "main.py").is_file())
            self.assertTrue((renamed / "main.pyc").exists())
            self.assertEqual((renamed / "config.json").read_text(encoding="utf-8"), '{"scaling_guard":false}')
            self.assertEqual((renamed / "custom.py").read_text(encoding="utf-8"), "CUSTOM = True")

    def compile_entry(self, root, text):
        source = root / "main.py"
        source.write_text(text, encoding="utf-8")
        target = source.with_suffix(".pyc")
        py_compile.compile(str(source), cfile=str(target), dfile="macroflow/builtin_plugins/test/main.pyc", doraise=True)
        source.unlink()
        return target

    def test_compiled_load_is_read_only_requires_main_and_does_not_evaluate(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            entry = self.compile_entry(root, 'def main(ctx): pass\nraise RuntimeError("not during load")\n')
            script = storage.load_script(entry, strict=True)
            self.assertEqual(script.actions, [{"type": "python_script", "path": str(entry.resolve())}])
            before = entry.read_bytes()
            with self.assertRaises(ValueError):
                storage.save_script(script, entry)
            self.assertEqual(entry.read_bytes(), before)
            self.compile_entry(root, "VALUE = 1\n")
            with self.assertRaisesRegex(ValueError, "main"):
                storage.load_script(entry)
            entry.write_bytes(b"invalid bytecode")
            with self.assertRaises(ValueError):
                storage.load_script(entry)

    def test_compiled_worker_keeps_config_file_context_and_pause_trace(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            entry = self.compile_entry(root, 'from pathlib import Path\n'
                'def main(ctx):\n    def inner():\n        return Path(__file__).with_name("config.json").read_text()\n'
                '    ctx.log(inner())\n')
            (root / "config.json").write_text("user settings", encoding="utf-8")
            published_bytes = entry.read_bytes()
            connection = Mock()
            connection.recv.return_value = (True, None)
            frames = []
            def wait():
                frame = sys._getframe(1).f_locals["frame"]
                frames.append((frame.f_code.co_name, frame.f_code.co_filename))
            resumed = SimpleNamespace(wait=wait)
            cwd, old_path, old_meta = Path.cwd(), sys.path[:], sys.meta_path[:]
            try:
                python_script._worker(str(entry), connection, resumed)
            finally:
                os.chdir(cwd)
                sys.path[:] = old_path
                sys.meta_path[:] = old_meta
            self.assertIn((("log", {"message": "user settings"}),), [call.args for call in connection.send.call_args_list])
            self.assertIn((("done", {}),), [call.args for call in connection.send.call_args_list])
            self.assertTrue({"main", "inner"}.issubset({name for name, _ in frames}))
            self.assertEqual({filename for _, filename in frames}, {str(entry)})
            self.assertEqual(entry.read_bytes(), published_bytes)
            published_code = importlib.machinery.SourcelessFileLoader("plugin", str(entry)).get_code("plugin")
            self.assertEqual(published_code.co_filename, "macroflow/builtin_plugins/test/main.pyc")
            connection.close.assert_called_once()
            self.assertIsNone(sys.gettrace())

    def test_compiled_entry_pauses_nested_work_then_can_resume_or_stop(self):
        from macroflow.execution.player import MacroPlayer
        from macroflow.execution.player.control import PlaybackStopped

        with TemporaryDirectory() as folder:
            entry = self.compile_entry(Path(folder), 'def main(ctx):\n'
                '    def inner():\n        ctx.press("b")\n'
                '    ctx.press("a")\n    inner()\n')
            for cancel in (False, True):
                with self.subTest(cancel=cancel):
                    player = MacroPlayer(on_log=Mock())
                    first = threading.Event()
                    def action(*args, **kwargs):
                        if not first.is_set():
                            player.pause()
                            first.set()
                    player._execute_action = Mock(side_effect=action)
                    errors = []
                    def work():
                        try:
                            python_script.run_python_script(entry, player, None, set(), 0)
                        except BaseException as exc:
                            errors.append(exc)
                    thread = threading.Thread(target=work)
                    thread.start()
                    try:
                        self.assertTrue(first.wait(6))
                        time.sleep(0.1)
                        self.assertEqual(player._execute_action.call_count, 1)
                        player.stop() if cancel else player.resume()
                        thread.join(6)
                    finally:
                        if thread.is_alive():
                            player.stop()
                            thread.join(2)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(player._execute_action.call_count, 1 if cancel else 2)
                    self.assertEqual(len(errors), 1 if cancel else 0)
                    if cancel:
                        self.assertIsInstance(errors[0], PlaybackStopped)

    def test_compiled_worker_error_releases_trace_and_connection_without_done(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            entry = self.compile_entry(root, 'def main(ctx):\n    def inner():\n        raise ValueError("entry failed")\n    inner()\n')
            connection, resumed = Mock(), Mock()
            cwd, old_path, old_meta = Path.cwd(), sys.path[:], sys.meta_path[:]
            try:
                python_script._worker(str(entry), connection, resumed)
            finally:
                os.chdir(cwd)
                sys.path[:] = old_path
                sys.meta_path[:] = old_meta
            messages = [call.args[0] for call in connection.send.call_args_list]
            self.assertEqual([name for name, _ in messages], ["error"])
            self.assertIn("entry failed", messages[0][1]["message"])
            self.assertEqual(messages[0][1]["source"], {
                "error_type": "ValueError", "file": str(entry), "line": 3, "function": "inner",
            })
            self.assertGreater(resumed.wait.call_count, 0)
            connection.close.assert_called_once()
            self.assertIsNone(sys.gettrace())

    def test_actual_builtin_functions_keep_cache_and_tools_config_behavior_without_source(self):
        with TemporaryDirectory() as folder:
            root, _ = self.staged_plugins(Path(folder))
            for name in ("microclient_cache", "microclient_tools"):
                entry = root / name / "main.pyc"
                spec = importlib.util.spec_from_file_location("builtin_test", entry)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                if name == "microclient_cache":
                    context = Mock()
                    with patch.object(module.cache_guard, "profile_directory", return_value=Path("profile")), \
                            patch.object(module.cache_guard, "clear_cache", return_value=["index"]):
                        module.main(context)
                    self.assertIn("已清理 1 项", context.log.call_args.args[0])
                else:
                    (entry.parent / "config.json").write_text('{"scaling_guard": false}', encoding="utf-8")
                    self.assertFalse(module.load_config()["scaling_guard"])
                    with patch.object(module, "run") as run:
                        context = Mock()
                        module.main(context)
                    run.assert_called_once_with(context)

    def test_cli_and_qt_plugin_callers_keep_the_compiled_entry(self):
        from macroflow.cli_documents import _run_plugin
        from macroflow import cli
        from macroflow.services.session import ScriptSession
        from macroflow.ui.qt.context import AppContext
        from macroflow.ui.qt.pages.plugins import PluginsPage
        with TemporaryDirectory() as folder:
            root = Path(folder)
            compiled, _ = self.staged_plugins(root)
            with patch.multiple(external_plugins, PLUGINS_DIR=root / "plugins", BUILTIN_PLUGINS_DIR=compiled):
                args = SimpleNamespace(plugin="微端窗口助手")
                observed = []
                def run_script(value):
                    observed.append(ScriptSession.load(value.path))
                    return 0
                self.assertEqual(_run_plugin(args, run_script), 0)
                entry = root / "plugins/microclient_tools/main.pyc"
                self.assertEqual(observed[0].actions[0]["path"], str(entry.resolve()))
                loaded, errors = cli._load_script(entry)
                self.assertEqual(errors, [])
                self.assertEqual(loaded.actions[0]["path"], str(entry.resolve()))
                args.rows = None
                with patch.object(cli, "_run_script_session", return_value=0) as execute:
                    self.assertEqual(cli._run_script(args), 0)
                self.assertEqual(execute.call_args.args[0].actions[0]["path"], str(entry.resolve()))
                owner = SimpleNamespace(workflow_session=None, script_globals_enabled=False,
                                        playback=Mock(), _apply_background_policy=Mock())
                owner.playback.play_actions.return_value = True
                self.assertTrue(AppContext.run_external_plugin(owner, entry, "助手"))
                self.assertEqual(owner.playback.play_actions.call_args.args[0],
                                 [{"type": "python_script", "path": str(entry)}])
                owner.run_external_plugin = lambda reference, label: AppContext.run_external_plugin(owner, reference, label)
                page = SimpleNamespace(context=owner, _external_label={}, _external_status={}, _reload_external=Mock())
                plugin = next(p for p in external_plugins.discover_plugins() if p.entry == entry)
                PluginsPage._run_external(page, plugin)
                self.assertEqual(owner.playback.play_actions.call_args.args[0],
                                 [{"type": "python_script", "path": str(entry)}])
                self.assertEqual(owner.playback.play_actions.call_args.kwargs["label"], "插件 · 微端窗口助手")
                page._reload_external.assert_called_once()

    def test_run_python_script_accepts_compiled_entry_and_retains_stop_cleanup(self):
        from macroflow.execution.player import MacroPlayer
        from macroflow.execution.player.control import PlaybackStopped
        with TemporaryDirectory() as folder:
            entry = self.compile_entry(Path(folder), "def main(ctx): pass\n")
            player = MacroPlayer()
            player.stop_event.set()
            spawn = Mock()
            parent, child = Mock(), Mock()
            spawn.Pipe.return_value = parent, child
            process = spawn.Process.return_value
            process.pid = 1
            process.is_alive.side_effect = [True, False]
            with patch.object(python_script.multiprocessing, "get_context", return_value=spawn):
                with self.assertRaises(PlaybackStopped):
                    python_script.run_python_script(entry, player, None, set(), 0)
            self.assertEqual(spawn.Process.call_args.kwargs["args"][0], str(entry.resolve()))
            process.join.assert_called_once_with(timeout=2)
            process.terminate.assert_called_once()
            process.kill.assert_not_called()
            process.close.assert_called_once()
            parent.close.assert_called_once()
            self.assertEqual(child.close.call_count, 2)  # after spawn and again during final cleanup

    def test_spec_and_verifier_select_compiled_assets_only_for_protected_builds(self):
        spec = (ROOT / "MacroFlowStudio.spec").read_text(encoding="utf-8")
        self.assertIn("builtin_plugin_data", spec)
        source = (ROOT / "verify_build.py").read_text(encoding="utf-8")
        self.assertIn('builtin_entry = "main.pyc" if args.protected else "main.py"', source)
        tree = ast.parse(source)
        start = next(i for i, node in enumerate(tree.body) if isinstance(node, ast.Assign)
                     and any(isinstance(t, ast.Name) and t.id == "builtin_entry" for t in node.targets))
        nodes = tree.body[start:start + 2]
        code = compile(ast.Module(body=nodes, type_ignores=[]), "verify-asset-contract", "exec")
        for protected in (False, True):
            entry = "main.pyc" if protected else "main.py"
            files = {"macroflow/assets/native/version_proxy.dll", "macroflow/builtin_plugins/microclient_tools/config.json"}
            files.update(f"macroflow/builtin_plugins/{name}/{part}" for name in ("microclient_tools", "microclient_cache")
                         for part in ("plugin.json", entry))
            env = {"args": argparse.Namespace(protected=protected), "available_files": files, "ERRORS": []}
            exec(code, env)
            self.assertEqual(env["ERRORS"], [])
            files.remove(f"macroflow/builtin_plugins/microclient_tools/{entry}")
            exec(code, env)
            self.assertEqual(len(env["ERRORS"]), 1)
