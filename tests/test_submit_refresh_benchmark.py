"""No-measurement contracts and explicit opt-in paired worker."""
import copy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import benchmark_submit_refresh as driver


class BenchmarkContracts(unittest.TestCase):
    def rows(self):
        return [dict(round=i, input_sha256='same', loaded={'module':'same'}, samples=[dict(
            workload=name, variant=variant, output_sha256=name, owner_ns=1, total_ns=2,
            owner_process_cpu_ns=3, total_process_cpu_ns=4)
            for name in driver.WORKLOADS for variant in ('before','current')]) for i in range(5)]

    def test_complete_pairs_and_all_durations_are_kept(self):
        result = driver.aggregate(self.rows())
        self.assertEqual(set(result), set(driver.WORKLOADS))
        self.assertEqual(result['native_same_path']['current']['total_ns'], 2)

    def test_missing_or_duplicate_pair_is_rejected(self):
        for duplicate in (False, True):
            rows = self.rows()
            if duplicate:
                rows[0]['samples'][-1] = copy.deepcopy(rows[0]['samples'][0])
            else:
                rows[0]['samples'].pop()
            with self.assertRaisesRegex(AssertionError, 'complete paired workloads'):
                driver.aggregate(rows)

    def test_output_source_or_dependency_drift_is_rejected(self):
        for field in ('output', 'input_sha256', 'loaded'):
            rows = self.rows()
            if field == 'output':
                rows[2]['samples'][0]['output_sha256'] = 'changed'
            else:
                rows[2][field] = 'changed'
            with self.assertRaises(AssertionError):
                driver.aggregate(rows)

    def test_total_cannot_precede_owner_return(self):
        rows = self.rows()
        rows[0]['samples'][0]['total_ns'] = 0
        with self.assertRaisesRegex(AssertionError, 'duration'):
            driver.aggregate(rows)

    def test_disk_comparison_preserves_every_document_byte_and_backup_content(self):
        with TemporaryDirectory() as raw:
            root = Path(raw)
            (root/'doc.py').write_bytes(b'print("\\\\w")\r\n')
            folder = root/'backups/overwritten/scripts'
            folder.mkdir(parents=True)
            (folder/'20261202_101020_random01_doc.py').write_bytes(b'original\x00bytes')
            (root/'app_settings.json').write_text(json.dumps({'path':str(root/'doc.py'),'regex':r'\w+'}))
            result = driver.disk_output(root)
            self.assertEqual(result['files']['doc.py'], b'print("\\\\w")\r\n'.hex())
            self.assertEqual(result['files']['app_settings.json']['path'], '<DATA>/doc.py')
            self.assertEqual(result['files']['app_settings.json']['regex'], r'\w+')
            self.assertEqual(next(iter(result['backups'].values())), [b'original\x00bytes'.hex()])
            (root/'doc.py').write_bytes(b'changed')
            self.assertNotEqual(result, driver.disk_output(root))

    def test_random_backup_filename_underscores_do_not_change_content_comparison(self):
        with TemporaryDirectory() as raw:
            root = Path(raw)
            folder = root/'backups/overwritten/scripts'
            folder.mkdir(parents=True)
            first = folder/'20261202_101020_a_b_cdef_doc.py'
            first.write_bytes(b'original bytes')
            expected = driver.disk_output(root)
            first.rename(folder/'20261202_101020_xyzabcde_doc.py')
            self.assertEqual(expected, driver.disk_output(root))


@unittest.skipUnless(os.environ.get('MACRO_SUBMIT_REFRESH_RUN'), 'explicit paired measurement only')
class MeasurementWorker(unittest.TestCase):
    def test_real_submit_pair(self):
        driver.worker()


if __name__ == '__main__':
    unittest.main()
