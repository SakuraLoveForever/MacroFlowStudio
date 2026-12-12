"""Reject missing or changed sources actually loaded during batch scans."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path.cwd()
file = ROOT/'docs/performance/macro-startup-imports-20261202/run_pairs.py'
spec = importlib.util.spec_from_file_location('pair_driver', file)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


class SourceFreezeTests(unittest.TestCase):
    def test_each_actual_scan_source_drift_is_rejected(self):
        names = ('action_migration.py', 'text_script.py', 'script_sidecar.py')
        with tempfile.TemporaryDirectory(dir=ROOT/'.tmp/macro-startup-imports') as folder:
            root = Path(folder)
            paths = [root/'src'/name for name in names]
            paths[0].parent.mkdir()
            for path in paths:
                path.write_text('before', encoding='utf-8')
            frozen = {str(path): driver.sha(path) for path in paths}
            modules = {name: str(path) for name, path in zip(names, paths)}
            with patch.multiple(driver, ROOT=root, OUT=root/'.tmp/macro-startup-imports'):
                driver.verify_loaded_sources(modules, frozen)
                for path in paths:
                    with self.subTest(source=path.name):
                        path.write_text('after', encoding='utf-8')
                        with self.assertRaisesRegex(AssertionError, 'loaded source drift'):
                            driver.verify_loaded_sources(modules, frozen)
                        path.write_text('before', encoding='utf-8')

    def test_unfrozen_actual_loaded_source_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'.tmp/macro-startup-imports') as folder:
            root = Path(folder)
            path = root/'src'/'extra.py'
            path.parent.mkdir()
            path.write_text('extra', encoding='utf-8')
            with patch.multiple(driver, ROOT=root, OUT=root/'.tmp/macro-startup-imports'):
                with self.assertRaisesRegex(AssertionError, 'unfrozen loaded source'):
                    driver.verify_loaded_sources({'extra': str(path)}, {})


if __name__ == '__main__':
    unittest.main(verbosity=2)
