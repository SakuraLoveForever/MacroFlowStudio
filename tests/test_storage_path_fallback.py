"""兼容：单文件插件改成目录插件后，旧脚本引用仍能解析。"""
import unittest
from pathlib import Path
from unittest import mock

from macroflow.core import storage


class DirectoryPluginFallbackTests(unittest.TestCase):
    def test_old_single_file_path_falls_back_to_package_entry(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / "plugins" / "demo"
            package.mkdir(parents=True)
            (package / "main.py").write_text("def main(ctx):\n    pass\n", encoding="utf-8")
            with mock.patch.object(storage, "BASE_DIR", root):
                resolved = storage.resolve_path("plugins/demo.py")
        self.assertEqual(resolved.name, "main.py")
        self.assertEqual(resolved.parent.name, "demo")

    def test_missing_file_without_package_stays_missing(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with mock.patch.object(storage, "BASE_DIR", root):
                resolved = storage.resolve_path("plugins/nothing.py")
        self.assertEqual(resolved.name, "nothing.py")
        self.assertFalse(resolved.exists())
