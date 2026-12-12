"""Five bounded driver checks; every subprocess boundary is mocked."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

path = Path(__file__).with_name('run_imports.py')
spec = importlib.util.spec_from_file_location('startup_driver', path)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
check = unittest.TestCase()
temporary_root = driver.ROOT/'.tmp/macro-startup-imports'
temporary_root.mkdir(parents=True, exist_ok=True)

for case in ('fresh', 'exit23', 'missing_raw', 'wrong_token', 'source_drift'):
    with tempfile.TemporaryDirectory(dir=temporary_root) as folder:
        root = Path(folder)
        out, logs = root/'out', root/'logs'
        out.mkdir()
        (out/'timing-fixture-1.json').write_text('{"stale":true}', encoding='utf-8')
        summary = out/'timing-fixture-summary.json'
        summary.write_text('old', encoding='utf-8')

        def fake_run(*args, **keywords):
            raw = Path(keywords['env']['STARTUP_IMPORT_RAW'])
            check.assertFalse(raw.exists(), 'previous raw survived into a new child')
            if case not in ('exit23', 'missing_raw'):
                row = dict(token=keywords['env']['STARTUP_IMPORT_TOKEN'] if case != 'wrong_token' else 'old',
                           target='fixture', before_modules={}, after_modules={}, public={}, sources={},
                           wall_ms=1, cpu_ms=1, rss_delta=1, peak_wset=1, cached_import_ms=1)
                if case == 'source_drift':
                    (root/'source.py').write_text('changed', encoding='utf-8')
                    row['sources'] = {'source.py': 'not-the-actual-sha'}
                raw.write_text(json.dumps(row), encoding='utf-8')
            return type('Result', (), dict(returncode=23 if case == 'exit23' else 0,
                                          stdout=b'', stderr=b''))()

        with patch.multiple(driver, ROOT=root, OUT=out, LOGS=logs), \
                patch.object(sys, 'argv', ['driver', 'timing', 'fixture']), \
                patch.object(driver.subprocess, 'run', side_effect=fake_run), \
                patch.object(driver.subprocess, 'check_output', return_value=b'fixture'):
            if case == 'missing_raw':
                with check.assertRaises(FileNotFoundError):
                    driver.main()
            elif case in ('wrong_token', 'source_drift'):
                message = 'raw token/target' if case == 'wrong_token' else 'source changed'
                with check.assertRaisesRegex(AssertionError, message):
                    driver.main()
            else:
                check.assertEqual(driver.main(), 23 if case == 'exit23' else 0)
            check.assertEqual(summary.exists(), case == 'fresh')
            check.assertTrue(logs.is_dir())
    print(case, 'OK')
print('5 driver contract checks passed; subprocesses were mocked.')
