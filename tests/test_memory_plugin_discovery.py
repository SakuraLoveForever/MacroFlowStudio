"""Local memory packages must satisfy the directory plugin manifest contract."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.core.external_plugins import discover_plugins
from macroflow.execution import memory_plugin


class MemoryPluginDiscoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.patch = patch.object(memory_plugin, 'PLUGINS_DIR', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.environment = patch.object(memory_plugin, 'os', SimpleNamespace(
            environ=dict(memory_plugin.os.environ)))
        self.environment.start()
        self.addCleanup(self.environment.stop)
        memory_plugin.os.environ.pop('MACROFLOW_MEMORY_PLUGIN', None)
        self.original_path = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), self.original_path))

    def package(self, name, manifest):
        folder = self.root / name
        folder.mkdir()
        (folder / '__init__.py').write_text('VALUE = 7\n', encoding='utf-8')
        if manifest is not None:
            (folder / 'plugin.json').write_text(manifest, encoding='utf-8')
        self.addCleanup(sys.modules.pop, name, None)
        return folder

    def test_unmarked_or_broken_packages_do_not_shadow_valid_memory_plugin(self):
        for name, manifest in [('aaa_unmarked', None), ('aab_broken', '{')]:
            folder = self.package(name, manifest)
            (folder / '__init__.py').write_text('raise RuntimeError("unregistered package executed")\n', encoding='utf-8')
        valid = self.package('macroflow_test_manifest_valid', json.dumps({'type': 'memory'}))
        module = memory_plugin.import_plugin()
        self.assertEqual(Path(module.__file__), valid / '__init__.py')
        self.assertEqual(module.VALUE, 7)

    def test_override_does_not_bypass_missing_broken_or_script_manifest(self):
        for index, manifest in enumerate((None, '{', json.dumps({'type': 'script'}))):
            with self.subTest(manifest=manifest):
                folder = self.package(f'macroflow_test_invalid_override_{index}', manifest)
                with patch.dict(memory_plugin.os.environ, {'MACROFLOW_MEMORY_PLUGIN': str(folder)}):
                    with self.assertRaises(memory_plugin.MemoryPluginUnavailable):
                        memory_plugin.import_plugin()

    def test_memory_discovery_matches_normalized_directory_type_and_required_init(self):
        valid = self.package('macroflow_test_normalized_memory', json.dumps({'type': ' Memory '}))
        missing_init = self.package('macroflow_test_missing_memory_init', json.dumps({'type': 'memory'}))
        (missing_init / '__init__.py').unlink()
        self.assertEqual([(folder, module) for folder, module in memory_plugin.memory_plugins()],
                         [(valid, valid.name)])
        self.assertEqual([plugin.path for plugin in discover_plugins(self.root)], [valid])
