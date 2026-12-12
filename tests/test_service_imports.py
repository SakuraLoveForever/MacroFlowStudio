"""The services namespace is a lightweight, discoverable entry point."""
import importlib
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ServiceImportTests(unittest.TestCase):
    def probe(self, source):
        result = subprocess.run([sys.executable, '-c', source], cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_namespace_and_discovery_do_not_load_service_children(self):
        loaded = self.probe('''
import json, sys
import macroflow.services as services
assert set(services.__all__).issubset(dir(services))
try:
    services.not_a_service
except AttributeError as error:
    assert "not_a_service" in str(error)
else:
    raise AssertionError("unknown attribute accepted")
print(json.dumps(sorted(name for name in sys.modules if name.startswith("macroflow.services."))))
''')
        self.assertEqual(loaded, [])

    def test_pure_public_values_do_not_load_service_implementations(self):
        loaded = self.probe('''
import json, sys
from macroflow.services import ACTION_GROUPS, ACTION_SPECS, LibraryItem, action_defaults, action_spec
from macroflow.core import action_catalog, library_model
assert ACTION_SPECS is action_catalog.ACTION_SPECS
assert ACTION_GROUPS is action_catalog.ACTION_GROUPS
assert action_defaults is action_catalog.action_defaults
assert action_spec is action_catalog.action_spec
assert LibraryItem is library_model.LibraryItem
print(json.dumps(sorted(name for name in sys.modules if name.startswith(("macroflow.services.", "macroflow.execution.", "macroflow.input.", "macroflow.ui.")))))
''')
        self.assertEqual(loaded, [])

    def test_public_exports_retain_owner_identity_and_normal_submodule_imports(self):
        import macroflow.services as services

        owners = {
            'ACTION_GROUPS': 'core.action_catalog', 'ACTION_SPECS': 'core.action_catalog',
            'LibraryItem': 'core.library_model', 'ScriptSession': 'services.session',
            'WorkflowSession': 'services.session', 'action_defaults': 'core.action_catalog',
            'action_spec': 'core.action_catalog', 'action_summary': 'services.actions',
            'discover_library': 'services.library', 'recognize_module_once': 'services.module_probe',
            'validate_action': 'services.actions',
        }
        self.assertEqual(set(services.__all__), set(owners))
        for name, owner in owners.items():
            with self.subTest(name=name):
                module = importlib.import_module('macroflow.' + owner)
                self.assertIs(getattr(services, name), getattr(module, name))
                self.assertIs(getattr(services, name), getattr(module, name))
        from macroflow.services import library, source_buffer
        self.assertIs(library, importlib.import_module('macroflow.services.library'))
        self.assertIs(source_buffer, importlib.import_module('macroflow.services.source_buffer'))

    def test_discovery_has_no_execution_preview_alias(self):
        from macroflow.services import library
        from macroflow.services.execution_preview import execution_preview

        self.assertFalse(hasattr(library, 'execution_preview'))
        self.assertEqual(execution_preview.__module__, 'macroflow.services.execution_preview')

    def test_real_python_library_metadata_scan_stays_cold(self):
        result = self.probe(r"""
import json, sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from macroflow.core import storage
from macroflow.core.script_paths import ScriptCategoryIndex
from macroflow.services.library import discover_library
with TemporaryDirectory() as folder, ExitStack() as stack:
    root = Path(folder).resolve()
    scripts, workflows = root / 'scripts', root / 'workflows'
    scripts.mkdir()
    workflows.mkdir()
    for key, value in {'BASE_DIR': root, 'SCRIPTS_DIR': scripts,
                       'WORKFLOWS_DIR': workflows, 'SETTINGS_PATH': root / 'settings.json'}.items():
        stack.enter_context(patch.object(storage, key, value))
    stack.enter_context(patch.object(storage, 'script_category_index',
                                    return_value=ScriptCategoryIndex((), ())))
    prefix = 'from macroflow.script_code import sequence\ndef build_script():\n    return '
    (scripts / 'inline.py').write_text(prefix + "sequence(settings={'category':'event'})\n", encoding='utf8')
    for name, metadata in [('legacy', {'format':'macroflow-script-1', 'script':{'settings':{'category':'mainline'}}}),
                           ('broken', {'format':'not-a-plan'})]:
        (scripts / (name+'.py')).write_text(prefix+'sequence()\n', encoding='utf8')
        (scripts / (name+'.py.meta')).write_text(json.dumps(metadata), encoding='utf8')
    (scripts / 'poison.py').write_text('raise RuntimeError("source executed")\ndef main(ctx): pass\n', encoding='utf8')
    entries = {item.name: item.category for item in discover_library({}, studio_scripts=True)}
    assert entries['inline'] == 'event', entries
    assert entries['legacy'] == 'mainline', entries
    assert 'poison' in entries and 'broken' not in entries, entries
    forbidden = ('macroflow.script_source', 'macroflow.script_sidecar', 'macroflow.execution',
                 'macroflow.input', 'macroflow.ui', 'PySide6', 'tkinter', 'cv2', 'numpy', 'mss')
    loaded = [name for name in sys.modules
              if any(name == prefix or name.startswith(prefix+'.') for prefix in forbidden)]
    assert loaded == [], loaded
    print(json.dumps(entries))
""")
        self.assertEqual(result['inline'], 'event')
        self.assertEqual(result['legacy'], 'mainline')


if __name__ == '__main__':
    unittest.main()
