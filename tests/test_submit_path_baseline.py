"""Contracts for the submit-path diagnostic; no widgets are constructed."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import benchmark_submit_paths as driver


class SubmitDiagnosticContracts(unittest.TestCase):
    def test_normalizes_every_path_without_dropping_fields(self):
        root = Path('C:/fixture').resolve()
        self.assertEqual(driver.normalize({'path': str(root / 'scripts/x.py'), 'values': [1, False]}, root),
                         {'path': '<DATA>/scripts/x.py', 'values': [1, False]})

    def test_nonpath_text_is_not_normalized_or_dropped(self):
        root = Path('C:/fixture').resolve()
        self.assertEqual(driver.normalize({'regex': r'\\w+\\d', 'source': 'x=1'}, root),
                         {'regex': r'\\w+\\d', 'source': 'x=1'})

    def test_aggregate_rejects_missing_workload(self):
        rows = self.reports()
        rows[0]['samples'].pop()
        with self.assertRaisesRegex(AssertionError, 'workloads'):
            driver.aggregate(rows)

    def test_aggregate_rejects_cross_round_semantic_drift(self):
        rows = self.reports()
        rows[3]['samples'][0]['output_sha256'] = 'changed'
        with self.assertRaisesRegex(AssertionError, 'output'):
            driver.aggregate(rows)

    def test_aggregate_keeps_all_wall_cpu_and_memory_samples(self):
        stats = driver.aggregate(self.reports())
        self.assertEqual(set(stats), set(driver.WORKLOADS))
        self.assertEqual(stats[driver.WORKLOADS[0]]['wall_median_ms'], 3)
        self.assertEqual(stats[driver.WORKLOADS[0]]['stages']['discover']['calls'], [1]*5)

    def test_changed_file_is_rejected(self):
        with TemporaryDirectory() as raw:
            path = Path(raw)/'input.py'
            path.write_text('before')
            expected = driver.hash_files([path])
            path.write_text('after')
            with self.assertRaisesRegex(AssertionError, 'input'):
                driver.equal(expected, driver.hash_files([path]), 'input')

    def test_sandbox_mapping_rejects_an_external_configured_root(self):
        with TemporaryDirectory() as raw:
            with self.assertRaises(ValueError):
                driver.relative_input(Path(raw))

    def test_real_save_failure_does_not_refresh_or_persist(self):
        from macroflow.core import storage
        from macroflow.services.session import ScriptSession
        from macroflow.services.script_document_save import save_script_document
        session = ScriptSession.new('failure')
        persist, refresh = Mock(), Mock()
        with TemporaryDirectory() as raw, patch.object(storage, 'save_script', side_effect=OSError('write failed')):
            with self.assertRaisesRegex(OSError, 'write failed'):
                save_script_document(session, Path(raw)/'failed.json', current_document=True,
                    separate_document=False, settings={}, library=[], source_changed=Mock(),
                    persist_settings=persist, refresh_library=refresh, finish_move=Mock())
        persist.assert_not_called()
        refresh.assert_not_called()

    def reports(self):
        return [dict(round=i, input_sha256='inputs', loaded_module_manifest={'a':'same'},
            samples=[dict(workload=name, output_sha256=name, wall_ns=(i+1)*1000000,
                cpu_ns=1000000, rss_before=100, rss_after=200, peak_wset=300,
                stages={'discover':dict(calls=1,wall_ns=500000)}, events=['persist','library'])
                for name in driver.WORKLOADS]) for i in range(5)]


class SubmitPathMeasurement(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('MACRO_SUBMIT_RUN'), 'explicit diagnostic sampling only')
    def test_measure(self):
        driver.measure_worker()
