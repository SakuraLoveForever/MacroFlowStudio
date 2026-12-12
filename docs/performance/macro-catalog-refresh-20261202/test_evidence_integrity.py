"""Recompute the persisted evidence, not a replacement timing run."""
import hashlib
import json
from pathlib import Path
import statistics
import unittest

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())
HERE = Path(__file__).resolve().parent


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf8')).hexdigest()


class EvidenceIntegrity(unittest.TestCase):
    def test_all_inputs_and_complete_outputs_match_the_recorded_final_candidate(self):
        result = json.loads((HERE / 'results.json').read_text(encoding='utf8'))
        profile = json.loads((HERE / 'profile.json').read_text(encoding='utf8'))
        self.assertTrue(result['fixture_verified'] and profile['fixture_verified'])
        self.assertEqual(len(result['inputs']), 1046)
        self.assertEqual(profile['inputs'], result['inputs'])
        self.assertEqual(digest(result['inputs']), result['input_sha256'])
        for name, expected in result['inputs'].items():
            self.assertEqual(hashlib.sha256((ROOT / name).read_bytes()).hexdigest(), expected, name)
        reference = result['reference']
        self.assertEqual(len(reference['library']), 258)
        self.assertEqual(len(reference['catalog']), 147)
        originals = [path for stage in reference['catalog'] for path in stage['originals']]
        self.assertEqual(len(originals), 184)
        for path in originals + [item['path'] for item in reference['library']]:
            self.assertIn(str(Path(path).relative_to(ROOT)), result['inputs'])
        for kind in ('library', 'catalog'):
            self.assertEqual(digest(reference[kind]), result[f'{kind}_sha256'])
        self.assertEqual(len(result['samples']), 10)
        for pair in range(5):
            self.assertEqual({s['variant'] for s in result['samples'] if s['pair'] == pair}, {'old', 'new'})
        for sample in result['samples']:
            for kind in ('library', 'catalog'):
                self.assertEqual(sample[f'{kind}_sha256'], result[f'{kind}_sha256'])
        for variant, summary in result['summary'].items():
            for key, values in summary.items():
                samples = [s[key] for s in result['samples'] if s['variant'] == variant]
                self.assertEqual(values, dict(median=statistics.median(samples), minimum=min(samples), maximum=max(samples)))
        for variant, calls in profile['profiles'].items():
            self.assertEqual(sum(call['calls'] for call in calls if call['function'] == 'parse' and call['file'].endswith('ast.py')), 184)
        bundle = ROOT / 'docs/performance/macro-catalog-refresh-20261202'
        for name in ('results.json', 'profile.json', 'test_catalog_benchmark.py'):
            self.assertEqual((bundle / name).read_bytes(), (HERE / name).read_bytes())
        for path in (HERE / 'baseline').glob('*.py'):
            self.assertEqual((bundle / 'baseline' / path.name).read_bytes(), path.read_bytes())
