import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from macroflow import cli


class DetectImageCliTests(unittest.TestCase):
    def setUp(self):
        scratch = Path('.tmp/detect-image')
        scratch.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        self.frame_path = Path(directory.name) / '截图.png'
        self.template_path = Path(directory.name) / '模板.png'
        template = np.random.default_rng(37).integers(0, 256, (4, 5, 3), dtype=np.uint8)
        frame = np.zeros((32, 40, 3), dtype=np.uint8)
        frame[5:9, 24:29] = template
        frame[19:23, 9:14] = template
        Image.fromarray(frame).save(self.frame_path)
        Image.fromarray(template).save(self.template_path)

    def detect(self, *options):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([
                'script', 'detect-image', str(self.frame_path), str(self.template_path),
                *options,
            ])
        return code, out.getvalue(), err.getvalue()

    def test_lists_all_hits_in_frame_coordinates_and_reading_order(self):
        code, out, err = self.detect('--all', '--threshold', '0.98')
        self.assertEqual((code, err), (0, ''))
        hits = json.loads(out)['matches']
        self.assertEqual([(hit['x'], hit['y']) for hit in hits], [(24, 5), (9, 19)])
        self.assertEqual((hits[0]['width'], hits[0]['height']), (5, 4))
        self.assertEqual((hits[1]['center_x'], hits[1]['center_y']), (11, 21))

    def test_roi_preserves_offsets_and_miss_has_empty_matches(self):
        code, out, err = self.detect('--region', '8', '18', '10', '8')
        self.assertEqual((code, err), (0, ''))
        hits = json.loads(out)['matches']
        self.assertEqual([(hit['x'], hit['y']) for hit in hits], [(9, 19)])
        code, out, err = self.detect('--all', '--region', '0', '0', '10', '10')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(json.loads(out)['matches'], [])

    def test_scale_applies_to_template_without_scaling_result_coordinates(self):
        with Image.open(self.template_path) as image:
            template = np.asarray(image)
        resized = cv2.resize(template, (10, 8), interpolation=cv2.INTER_LINEAR)
        frame = np.zeros((32, 40, 3), dtype=np.uint8)
        frame[14:22, 23:33] = resized
        Image.fromarray(frame).save(self.frame_path)

        code, out, err = self.detect('--scale', '2', '--threshold', '0.98')
        self.assertEqual((code, err), (0, ''))
        hit, = json.loads(out)['matches']
        self.assertEqual((hit['x'], hit['y'], hit['width'], hit['height']), (23, 14, 10, 8))

    def test_flat_template_is_rejected_in_both_matching_modes(self):
        code, out, err = self.detect('--scale', '0.1')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('没有可识别的图案', err)

        Image.new('RGB', (5, 4), (20, 40, 60)).save(self.template_path)
        for options in [(), ('--all',)]:
            with self.subTest(options=options):
                code, out, err = self.detect(*options)
                self.assertEqual((code, out), (2, ''))
                self.assertIn('没有可识别的图案', err)

    def test_invalid_arguments_geometry_and_file_fail_without_output(self):
        for options in [
            ('--threshold', 'nan'),
            ('--threshold', '1.1'),
            ('--scale', 'inf'),
            ('--scale', '0'),
            ('--scale', '1e100'),
            ('--region', '0', '0', '0', '5'),
            ('--region', '400', '0', '10', '5'),
        ]:
            with self.subTest(options=options):
                code, out, err = self.detect(*options)
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(err.strip())
        for path in (self.template_path, self.frame_path):
            with self.subTest(path=path):
                data = path.read_bytes()
                path.unlink()
                try:
                    code, out, err = self.detect()
                    self.assertEqual((code, out), (2, ''))
                    self.assertIn(str(path), err)
                finally:
                    path.write_bytes(data)
