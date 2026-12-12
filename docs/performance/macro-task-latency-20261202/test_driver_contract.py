"""Fail-closed contracts for this diagnostic's subprocess driver, not product tests."""
import json
from pathlib import Path
import tempfile
import unittest

import run_benchmark as driver


class DriverContracts(unittest.TestCase):
    def test_failure_does_not_accept_old_raw_or_leave_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'round-0.json').write_text('{"old":true}')
            (root / 'summary.json').write_text('{"old":true}')
            seen = []
            def fail(raw, nonce, index):
                seen.append(raw.exists())
                return 7
            self.assertEqual(driver.collect(root, fail, lambda: {'a': '1'}, 1), 7)
            self.assertEqual(seen, [False])
            self.assertFalse((root / 'summary.json').exists())

    def test_success_without_fresh_raw_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                driver.collect(Path(directory), lambda *args: 0, lambda: {}, 1)

    def test_wrong_nonce_and_input_drift_fail(self):
        for changed in ('nonce', 'inputs'):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                def stale(raw, nonce, index):
                    report = {'nonce': nonce, 'index': index, 'source_manifest': {'a': '1'}, 'rows': []}
                    if changed == 'nonce':
                        report['nonce'] = 'old'
                    else:
                        report['source_manifest'] = {'a': 'changed'}
                    raw.write_text(json.dumps(report))
                    return 0
                with self.assertRaises(ValueError):
                    driver.collect(Path(directory), stale, lambda: {'a': '1'}, 1)

    def test_changed_source_during_child_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            stamp = {'a': 'before'}
            def child(raw, nonce, index):
                raw.write_text(json.dumps({'nonce': nonce, 'index': index,
                    'source_manifest': dict(stamp), 'rows': []}))
                stamp['a'] = 'after'
                return 0
            with self.assertRaises(ValueError):
                driver.collect(Path(directory), child, lambda: dict(stamp), 1)
