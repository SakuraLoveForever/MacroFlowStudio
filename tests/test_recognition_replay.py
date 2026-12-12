"""Check on-disk OCR replay through the production recognition functions."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from macroflow.core import ocr
from macroflow.execution.recognition_replay import replay_ocr


class RecognitionReplayTests(unittest.TestCase):
    def setUp(self):
        scratch = Path('.tmp/recognition-replay')
        scratch.mkdir(parents=True, exist_ok=True)
        directory = TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        self.image_path = Path(directory.name) / '本地图片.png'
        Image.new('RGB', (24, 20), (255, 0, 0)).save(self.image_path)
        capture = self.enterContext(patch.object(ocr, 'capture_bgr', side_effect=AssertionError('screen read')))
        self.addCleanup(capture.assert_not_called)

    def test_saved_region_uses_live_recognition_and_full_image_coordinates(self):
        output = SimpleNamespace(
            boxes=np.array([[[1.2, 2.1], [5.6, 2.0], [6.0, 4.4], [1.0, 4.4]]]),
            txts=('Ｏ1',),
            scores=(0.95,),
        )
        engine = Mock(return_value=output)
        trace = []
        with patch.object(ocr, '_get_engine', return_value=engine):
            result = replay_ocr(self.image_path, region=(4, 7, 9, 10), expected='01',
                                match_mode='equals', on_step=trace.append)

        self.assertEqual(json.loads(json.dumps(result)), {
            'text': 'Ｏ1',
            'matched': True,
            'boxes': [{
                'text': 'Ｏ1', 'x': 5, 'y': 9, 'width': 5, 'height': 3,
                'center_x': 7, 'center_y': 10, 'score': 0.95,
            }],
        })
        engine.assert_called_once()
        frame, = engine.call_args.args
        self.assertEqual(frame.shape, (10, 9, 3))
        self.assertEqual(frame[0, 0].tolist(), [0, 0, 255])
        self.assertEqual([step['step'] for step in trace],
                         ['validate_options', 'load_image', 'crop_region', 'recognize', 'match_text'])
        self.assertTrue(all(step['ok'] and step['elapsed_ms'] >= 0 for step in trace))

    def test_empty_expectation_uses_live_ocr_match_semantics(self):
        with patch.object(ocr, '_get_engine') as get_engine:
            get_engine.return_value.return_value = SimpleNamespace(boxes=None, txts=('文字',), scores=None)
            self.assertEqual(replay_ocr(self.image_path), {'text': '文字', 'matched': True, 'boxes': []})
            self.assertFalse(replay_ocr(self.image_path, expected='其他')['matched'])
            get_engine.return_value.return_value = SimpleNamespace(boxes=None, txts=None, scores=None)
            self.assertFalse(replay_ocr(self.image_path)['matched'])

    def test_invalid_region_and_match_mode_fail_before_inference(self):
        cases = [
            ('crop_region', {'region': (0, 0, 0, 1)}),
            ('crop_region', {'region': (0, 0, 5)}),
            ('crop_region', {'region': (True, 0, 5, 5)}),
            ('crop_region', {'region': (-1, 0, 5, 5)}),
            ('crop_region', {'region': (22, 0, 5, 5)}),
            ('validate_options', {'match_mode': 'invalid'}),
        ]
        with patch.object(ocr, '_get_engine') as get_engine:
            for step, options in cases:
                with self.subTest(options=options):
                    trace = []
                    with self.assertRaises(ValueError):
                        replay_ocr(self.image_path, **options, on_step=trace.append)
                    self.assertEqual(trace[-1]['step'], step)
                    self.assertFalse(trace[-1]['ok'])
            get_engine.assert_not_called()

    def test_unreadable_image_reports_load_failure(self):
        self.image_path.write_bytes(b'not an image')
        trace = []
        with self.assertRaises(FileNotFoundError):
            replay_ocr(self.image_path, on_step=trace.append)
        self.assertEqual(trace[-1]['step'], 'load_image')
        self.assertFalse(trace[-1]['ok'])
        self.assertGreater(trace[-1]['line'], 0)
        self.assertTrue(Path(trace[-1]['file']).is_file())

    def test_engine_failure_reports_origin_and_preserves_exception(self):
        trace = []
        with patch.object(ocr, '_get_engine', side_effect=ValueError('bad model')):
            with self.assertRaisesRegex(RuntimeError, 'OCR 识别失败'):
                replay_ocr(self.image_path, on_step=trace.append)
        step = trace[-1]
        self.assertEqual(step['step'], 'recognize')
        self.assertFalse(step['ok'])
        self.assertIn('bad model', step['error'])
        self.assertGreater(step['line'], 0)
        self.assertTrue(Path(step['file']).is_file())
