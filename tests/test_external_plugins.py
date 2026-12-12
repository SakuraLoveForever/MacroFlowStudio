"""外部插件发现 / 移除的检查（不启动界面）。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.helpers.core import add_src_to_path

add_src_to_path()

from macroflow.core.external_plugins import ExternalPlugin, discover_plugins, remove_plugin


VALID_PLUGIN = '''"""测试用插件。"""
PLUGIN = {"name": "测试插件", "description": "只是测试"}


def main(ctx):
    ctx.log("hi")
'''

NO_ENTRY = '"""没有入口的插件。"""\nVALUE = 1\n'
BROKEN = 'def main(ctx):\n    return 1\nbroken(\n'


class ExternalPluginTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.plugins = self.root / "plugins"

    def write(self, name, text, folder=None):
        path = (folder or self.plugins) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_discover_reads_metadata_and_skips_invalid_files(self):
        source = self.write("valid.py", VALID_PLUGIN)
        self.write("no_entry.py", NO_ENTRY)
        self.write("broken.py", BROKEN)
        plugins = discover_plugins(self.plugins)
        self.assertEqual([(plugin.name, plugin.description) for plugin in plugins], [("测试插件", "只是测试")])
        self.assertEqual(plugins[0].path, source)
        self.assertEqual(plugins[0].entry, source)

    def test_remove_plugin_only_deletes_inside_plugin_directory(self):
        self.write("tool.py", VALID_PLUGIN)
        plugin, = discover_plugins(self.plugins)
        remove_plugin(plugin, self.plugins)
        self.assertFalse(plugin.path.exists())
        outside = self.write("outside.py", VALID_PLUGIN, self.root)
        with self.assertRaises(ValueError):
            remove_plugin(ExternalPlugin(outside, "外部", ""), self.plugins)
        self.assertTrue(outside.is_file())

    def write_package(self, name, manifest, files=("__init__.py",)):
        package = self.plugins / name
        package.mkdir(parents=True, exist_ok=True)
        (package / "plugin.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        for filename in files:
            (package / filename).write_text("", encoding="utf-8")
        return package

    def test_discover_reads_directory_plugin_manifest(self):
        package = self.write_package("ssjj_memory_plugin", {
            "name": "SSJJ 内存插件", "description": "本机读取", "type": "memory"})
        plugins = discover_plugins(self.plugins)
        self.assertEqual([(plugin.name, plugin.description, plugin.kind) for plugin in plugins],
                         [("SSJJ 内存插件", "本机读取", "memory")])
        self.assertEqual(plugins[0].path, package)
        self.assertIsNone(plugins[0].entry)

    def test_discover_reads_script_package_entry(self):
        package = self.write_package("tool", {
            "name": "目录脚本", "description": "", "type": "script", "entry": "main.py"},
            files=("main.py",))
        plugins = discover_plugins(self.plugins)
        self.assertEqual(plugins[0].kind, "script")
        self.assertEqual(plugins[0].entry, package / "main.py")

    def test_discover_skips_invalid_manifests_and_packages(self):
        self.write_package("bad_type", {"name": "坏类型", "type": "native"})
        self.write_package("bad_json", {"name": "坏 JSON", "type": "memory"})
        (self.plugins / "bad_json" / "plugin.json").write_text("{", encoding="utf-8")
        self.write_package("missing_entry", {"name": "缺入口", "type": "script"})
        self.write_package("missing_init", {"name": "缺初始化", "type": "memory"}, files=())
        self.write_package("plain_folder", {"name": "没有清单", "type": "memory"}, files=())
        (self.plugins / "plain_folder" / "plugin.json").unlink()
        self.assertEqual(discover_plugins(self.plugins), [])

    def test_remove_plugin_deletes_directory_plugin(self):
        package = self.write_package("ssjj_memory_plugin", {
            "name": "SSJJ 内存插件", "description": "", "type": "memory"})
        plugin = discover_plugins(self.plugins)[0]
        remove_plugin(plugin, self.plugins)
        self.assertFalse(package.exists())


if __name__ == "__main__":
    unittest.main()


class BuiltinPluginTests(unittest.TestCase):
    """随软件发布的内置插件：首次落地到 plugins/，升级只换代码不动配置。"""

    def test_missing_builtin_is_copied_with_defaults(self):
        import tempfile
        from pathlib import Path
        from macroflow.core.external_plugins import seed_builtin_plugins

        with tempfile.TemporaryDirectory() as folder:
            seeded = seed_builtin_plugins(Path(folder))
            ids = {name for name, _state in seeded}
            self.assertIn("microclient_tools", ids)
            target = Path(folder) / "microclient_tools"
            self.assertTrue((target / "plugin.json").is_file())
            self.assertTrue((target / "main.py").is_file())
            self.assertTrue((target / "config.json").is_file())
            self.assertFalse((target / "__pycache__").exists())

    def test_upgrade_refreshes_code_and_keeps_user_config(self):
        import json
        import tempfile
        from pathlib import Path
        from macroflow.core.external_plugins import seed_builtin_plugins

        with tempfile.TemporaryDirectory() as folder:
            seed_builtin_plugins(Path(folder))
            target = Path(folder) / "microclient_tools"
            config = target / "config.json"
            config.write_text(json.dumps({"scaling_guard": False}), encoding="utf-8")
            manifest = json.loads((target / "plugin.json").read_text(encoding="utf-8"))
            manifest["version"] = "old"
            (target / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
            (target / "main.py").write_text("stale", encoding="utf-8")

            seeded = seed_builtin_plugins(Path(folder))
            self.assertIn(("microclient_tools", "updated"), seeded)
            self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"scaling_guard": False})
            self.assertNotEqual((target / "main.py").read_text(encoding="utf-8"), "stale")


    def test_renamed_local_copy_is_updated_in_place(self):
        import json
        import tempfile
        from pathlib import Path
        from macroflow.core.external_plugins import seed_builtin_plugins

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            custom = root / "我自己改的名字"
            custom.mkdir()
            (custom / "plugin.json").write_text(json.dumps({
                "name": "微端窗口助手", "type": "script", "entry": "main.py", "version": "old",
            }, ensure_ascii=False), encoding="utf-8")
            (custom / "main.py").write_text("stale", encoding="utf-8")
            (custom / "config.json").write_text('{"keep": true}', encoding="utf-8")

            seeded = seed_builtin_plugins(root)
            self.assertIn(("microclient_tools", "updated"), seeded)
            self.assertFalse((root / "microclient_tools").exists())   # 不会多出一份
            self.assertNotEqual((custom / "main.py").read_text(encoding="utf-8"), "stale")
            self.assertEqual((custom / "config.json").read_text(encoding="utf-8"), '{"keep": true}')

    def test_packaged_proxy_is_shipped_and_resolvable(self):
        from macroflow.execution.microclient_tools_guard import packaged_proxy_path, resolve_proxy_dll

        asset = packaged_proxy_path()
        self.assertTrue(asset.is_file(), asset)
        self.assertGreater(asset.stat().st_size, 40_000)
        self.assertEqual(resolve_proxy_dll({}, None), asset)

