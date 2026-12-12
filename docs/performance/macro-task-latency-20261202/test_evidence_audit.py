"""Contracts for post-hoc derivation; the frozen measurement driver is untouched."""
import copy
import json
from pathlib import Path
import unittest

import audit_evidence as audit


def row(returned, settled, cleared):
    return {'events': [{'name': name, 'at_ns': at} for name, at in (
        ('stop_request', 0), ('stop_return', returned), ('guard_cleared', cleared),
        ('worker_settled', settled))],
        'metrics': {'stop_return_ns': returned, 'stop_settled_ns': settled}}


class EvidenceAuditContracts(unittest.TestCase):
    def test_subtracts_each_sample_before_taking_median(self):
        rows = [row(1, 101, 100), row(100, 101, 99), row(101, 201, 200)]
        result = audit.summarize_stop(rows)
        self.assertEqual(result['stop_return_to_external_settle_ns']['samples'], [100, 1, 100])
        self.assertEqual(result['stop_return_to_external_settle_ns']['median'], 100)
        self.assertEqual(result['guard_cleared_before_stop_return'], [False, True, False])

    def test_missing_or_duplicate_boundary_and_wrong_recorded_metric_fail(self):
        original = row(10, 20, 15)
        for mutation in ('missing', 'duplicate', 'metric'):
            with self.subTest(mutation=mutation):
                candidate = copy.deepcopy(original)
                if mutation == 'missing':
                    candidate['events'].pop()
                elif mutation == 'duplicate':
                    candidate['events'].append(dict(candidate['events'][-1]))
                else:
                    candidate['metrics']['stop_return_ns'] += 1
                with self.assertRaises(ValueError):
                    audit.summarize_stop([candidate])

    def test_frozen_evidence_produces_expected_separate_stages(self):
        data = json.loads((Path(__file__).parent / 'evidence.json').read_text('utf-8'))
        result = audit.summarize(data)
        expected = {'background_cancel': 300100, 'background_pause_cancel': 102400,
                    'context_stop_idle': 306800, 'context_stop_recovery_snapshot': 10300}
        self.assertEqual(result['sample_count'], 45)
        for name, median_ns in expected.items():
            self.assertEqual(result['workloads'][name]['stop_return_to_external_settle_ns']['median'], median_ns)
        self.assertEqual(result['workloads']['context_stop_recovery_snapshot']
                         ['guard_cleared_before_stop_return'], [True] * 5)

    def test_tampered_sequence_and_source_identity_fail(self):
        data = json.loads((Path(__file__).parent / 'evidence.json').read_text('utf-8'))
        for mutation in ('sequence', 'source'):
            with self.subTest(mutation=mutation):
                candidate = copy.deepcopy(data)
                if mutation == 'sequence':
                    candidate['reports'][0]['rows'][0]['events'][0]['name'] = 'changed'
                else:
                    candidate['reports'][0]['source_manifest'] = {}
                with self.assertRaises(ValueError):
                    audit.summarize(candidate)

    def test_required_stop_metrics_cannot_be_omitted_from_any_sample(self):
        data = json.loads((Path(__file__).parent / 'evidence.json').read_text('utf-8'))
        for name in ('background_cancel', 'background_pause_cancel',
                     'context_stop_idle', 'context_stop_recovery_snapshot'):
            for index in range(5):
                for metric in ('stop_return_ns', 'stop_settled_ns'):
                    with self.subTest(workload=name, round=index, metric=metric):
                        candidate = copy.deepcopy(data)
                        sample = next(row for row in candidate['reports'][index]['rows']
                                      if row['workload'] == name)
                        del sample['metrics'][metric]
                        with self.assertRaisesRegex(ValueError, 'missing required stop metric'):
                            audit.summarize(candidate)
