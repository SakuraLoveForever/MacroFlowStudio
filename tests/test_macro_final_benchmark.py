"""Contracts for the final paired measurement, without running timed workloads."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from tools import benchmark_macro_final as benchmark


class FinalBenchmarkContracts(unittest.TestCase):
    def reports(self):
        return [dict(pair=i, order=benchmark.pair_order(i), rows=[
            dict(workload=w, variant=v, wall_ns=n, cpu_ns=n,
                 rss_before=1, rss_after=2, cumulative_peak_wset=3, output_sha256='same')
            for w in ('library', 'event', 'trace', 'global', 'mixed')
            for v, n in [('before', 20), ('current', 10)]]) for i in range(5)]

    def test_compare_keeps_order_and_complete_fields(self):
        expected = [('script', 'C:/x.py', 'x', 'category', 'detail'),
                    ('workflow', 'C:/y.json', 'y', 'category', 'detail')]
        benchmark.assert_equal(expected, list(expected), 'library')
        for changed in [expected[::-1], expected + [('extra',)],
                        [('script', 'C:/x.py', 'x', 'category', 'changed'), expected[1]]]:
            with self.assertRaises(AssertionError):
                benchmark.assert_equal(expected, changed, 'library')

    def test_byte_equality_catches_output_and_file_changes(self):
        base = (b'["return"]', {'a.log': b'full\nbytes\n'})
        benchmark.assert_equal(base, base, 'writer')
        for changed in [(b'[]', base[1]), (base[0], {'a.log': b'full\n'}), (base[0], {})]:
            with self.assertRaises(AssertionError):
                benchmark.assert_equal(base, changed, 'writer')

    def test_input_drift_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'input.py'
            file.write_text('original', encoding='utf-8')
            manifest = benchmark.hash_files([file])
            benchmark.assert_equal(manifest, benchmark.hash_files([file]), 'inputs')
            file.write_text('changed', encoding='utf-8')
            with self.assertRaises(AssertionError):
                benchmark.assert_equal(manifest, benchmark.hash_files([file]), 'inputs')

    def test_aggregate_rejects_missing_duplicate_or_wrong_order_samples(self):
        reports = self.reports()
        self.assertEqual(benchmark.aggregate(reports)['library']['current']['wall_median_ms'], .00001)
        for bad in [reports[:-1], reports + [reports[0]], [dict(r, pair=0) for r in reports]]:
            with self.assertRaises(AssertionError):
                benchmark.aggregate(bad)
        reports[1] = dict(reports[1], order=['before', 'current'])
        with self.assertRaises(AssertionError):
            benchmark.aggregate(reports)

    def test_child_failure_never_reads_raw_or_publishes_summary(self):
        completed = Mock(returncode=7)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            launch = Mock(return_value=completed)
            with self.assertRaisesRegex(RuntimeError, 'exit 7'):
                benchmark.run_children(target, {}, launch=launch)
            self.assertFalse((target / 'evidence.json').exists())
            self.assertEqual(launch.call_count, 1)

    def test_missing_raw_and_worker_input_drift_reject(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            def success_without_raw(*args, **kwargs):
                return Mock(returncode=0)
            with self.assertRaises(FileNotFoundError):
                benchmark.run_children(target, {}, launch=success_without_raw)
            self.assertFalse((target / 'evidence.json').exists())
            def wrong_input(*args, **kwargs):
                (target / 'raw-0.json').write_text(json.dumps({'input_sha256': 'wrong'}), encoding='utf-8')
                return Mock(returncode=0)
            with self.assertRaisesRegex(AssertionError, 'worker input identity'):
                benchmark.run_children(target, {}, launch=wrong_input)
            self.assertFalse((target / 'evidence.json').exists())

    def test_aggregate_rejects_semantic_drift(self):
        reports = self.reports()
        reports[2]['rows'][1]['output_sha256'] = 'changed'
        with self.assertRaisesRegex(AssertionError, 'semantic output differs'):
            benchmark.aggregate(reports)

    def test_aggregate_rejects_missing_workload(self):
        reports = self.reports()
        for report in reports:
            report['rows'] = [r for r in report['rows'] if r['workload'] != 'trace']
        with self.assertRaises(AssertionError):
            benchmark.aggregate(reports)


class FinalBenchmarkMeasurement(unittest.TestCase):
    @unittest.skipUnless(__import__('os').environ.get('MACRO_FINAL_RUN'), 'explicit performance run only')
    def test_pair(self):
        benchmark.measure_pair()
