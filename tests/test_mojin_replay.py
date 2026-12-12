from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow import cli
from macroflow.execution import ssjj_battle_replay


class MojinReplayCliTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/mojin-replay-tests')
        root.mkdir(parents=True, exist_ok=True)
        self.directory = Path(self.enterContext(TemporaryDirectory(dir=root)))
        self.general_path = self.directory / 'last_battle_replay.json'
        self.mojin_path = self.directory / 'last_mojin_replay.json'
        self.enterContext(patch.object(ssjj_battle_replay, 'LAST_BATTLE_REPLAY_PATH', self.general_path))

    def save(self, path, samples, *, map_id=109000):
        ssjj_battle_replay.save_battle_replay(path, {
            'map_id': map_id,
            'battle_id': '0123456789abcdef0123456789abcdef',
            'replay': [(seconds, point, 0, gap) for seconds, point, gap in samples],
        })

    def inspect(self, *args):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = cli.main(['mojin', 'inspect-replay', *map(str, args)])
            except SystemExit as exc:
                code = exc.code  # argparse rejects invalid flags before invoking the command.
        return code, stdout.getvalue(), stderr.getvalue()

    def test_explicit_replay_uses_3d_radius_and_preserves_gap_boundaries(self):
        path = self.directory / 'other_map.json'
        self.save(path, [
            (0, (0, 0, 0), False), (1, (0, 0, 12), False), (3, (0, 0, 2), False),
            (4, (0, 0, 14), False), (9, (1000, 0, 0), True), (13, (1003, 4, 0), False),
        ], map_id=100014)
        status, output, error = self.inspect(path)
        self.assertEqual((status, error), (0, ''))
        report = json.loads(output)
        self.assertEqual((report['map_id'], report['sample_count'], report['duration_seconds'],
                          report['path_length_3d']), (100014, 6, 13, 39))
        self.assertEqual(report['gaps'], [{'start_seconds': 4, 'end_seconds': 9, 'duration_seconds': 5}])
        self.assertEqual(report['stops'], [
            {'start_seconds': 0, 'end_seconds': 3, 'duration_seconds': 3,
             'sample_count': 3, 'position': [0, 0, 0]},
            {'start_seconds': 9, 'end_seconds': 13, 'duration_seconds': 4,
             'sample_count': 2, 'position': [1000, 0, 0]},
        ])
        status, output, error = self.inspect(path, '--min-stop', '4', '--radius', '5')
        self.assertEqual((status, error), (0, ''))
        self.assertEqual(json.loads(output)['stops'], report['stops'][1:])

    def test_disconnect_at_same_position_does_not_count_as_a_stop(self):
        point = (1, 2, 3)
        self.save(self.mojin_path, [(0, point, False), (2, point, False),
                                    (90, point, True), (92, point, False)])
        original = self.mojin_path.read_bytes()
        status, output, error = self.inspect()
        self.assertEqual((status, error), (0, ''))
        report = json.loads(output)
        self.assertEqual(report['map_id'], 109000)
        self.assertEqual(report['stops'], [])
        self.assertEqual(report['gaps'], [{'start_seconds': 2, 'end_seconds': 90, 'duration_seconds': 88}])
        self.assertEqual(self.mojin_path.read_bytes(), original)

    def test_default_requires_mojin_archive_and_one_sample_is_valid(self):
        self.save(self.general_path, [(0, (10, 20, 30), False)])
        status, output, error = self.inspect()
        self.assertEqual((status, output), (2, ''))
        self.assertIn('last_mojin_replay.json', error)
        self.save(self.mojin_path, [(0, (10, 20, 30), False)], map_id=100014)
        self.assertEqual(self.inspect()[:2], (2, ''))
        self.save(self.mojin_path, [(0, (10, 20, 30), False)])
        status, output, error = self.inspect()
        self.assertEqual((status, error), (0, ''))
        report = json.loads(output)
        self.assertEqual((report['duration_seconds'], report['sample_count'], report['path_length_3d'],
                          report['gaps'], report['stops']), (0, 1, 0, [], []))

    def test_rejects_empty_replay_and_non_positive_or_non_finite_thresholds(self):
        path = self.directory / 'bad.json'
        path.write_text(json.dumps({'version': 1, 'map_id': 109000, 'replay': [],
                                    'battle_id': '0123456789abcdef0123456789abcdef'}), encoding='utf-8')
        status, output, error = self.inspect(path)
        self.assertEqual((status, output), (2, ''))
        self.assertIn('格式', error)
        self.save(path, [(0, (1, 2, 3), False)])
        for option, token in (('--radius', '0'), ('--radius', 'inf'), ('--min-stop', '-1'), ('--min-stop', 'nan')):
            with self.subTest(option=option, token=token):
                self.assertEqual(self.inspect(path, option, token)[:2], (2, ''))
