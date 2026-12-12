"""本地插件「微端缓存清理」：常驻声明 + 一次性清理入口；本机没装该插件时跳过。"""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins" / "微端缓存清理"


def load_plugin():
    spec = importlib.util.spec_from_file_location("microclient_cache_cleanup_plugin", PLUGIN_DIR / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeContext:
    def __init__(self):
        self.lines = []

    def log(self, message):
        self.lines.append(str(message))


@unittest.skipUnless((PLUGIN_DIR / "main.py").is_file(), "本机未安装「微端缓存清理」插件")
class MicroClientCachePluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin = load_plugin()

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.profile = self.root / "Wooduan" / "Microclient_64"

    def touch(self, relative):
        path = self.profile / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        return path

    def test_manifest_declares_the_resident_service(self):
        manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["resident"]["service"], "microclient_cache")
        self.assertEqual(manifest["type"], "script")
        self.assertEqual(self.plugin.PLUGIN["name"], "微端缓存清理")

    def test_one_shot_clean_keeps_login_state(self):
        self.touch("data_0")
        self.touch("f_000002")
        self.touch("index")
        self.touch("GPUCache/data_1")
        cookies = self.touch("Cookies")
        ctx = FakeContext()
        with mock.patch.object(self.plugin.cache_guard, 'os', SimpleNamespace(
                environ={**self.plugin.cache_guard.os.environ, 'LOCALAPPDATA': str(self.root)})):
            self.plugin.main(ctx)
        self.assertTrue(cookies.is_file())
        self.assertFalse((self.profile / "index").exists())
        self.assertFalse((self.profile / "GPUCache").exists())
        self.assertTrue(any("已清理 4 项" in line for line in ctx.lines), ctx.lines)

    def test_one_shot_on_missing_profile_says_nothing_to_clean(self):
        ctx = FakeContext()
        with mock.patch.object(self.plugin.cache_guard, 'os', SimpleNamespace(
                environ={**self.plugin.cache_guard.os.environ, 'LOCALAPPDATA': str(self.root)})):
            self.plugin.main(ctx)
        self.assertTrue(any("没有需要清理" in line for line in ctx.lines), ctx.lines)


if __name__ == "__main__":
    unittest.main()
