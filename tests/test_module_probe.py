"""Observe saved screenshots through the same recognition service as Studio."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from macroflow import cli
from macroflow.core import storage
from macroflow.execution.player.row_list import RowListMixin
from macroflow.services import module_probe
from macroflow.services.guards import Guard, GuardService


class OfflineModuleProbeTests(unittest.TestCase):
    def setUp(self):
        folder = Path('.tmp/module-probe-tests')
        folder.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=folder))).resolve()
        self.repository = self.root / 'template_regions.json'
        self.enterContext(patch.multiple(storage, BASE_DIR=self.root, TEMPLATE_REGIONS_PATH=self.repository))
        for target in ('macroflow.core.image_match.capture_bgr',
                       'macroflow.core.ocr.capture_bgr',
                       'macroflow.execution.player.running_process_names'):
            self.enterContext(patch(target, side_effect=AssertionError('offline probe accessed the desktop')))

    def write_image(self, name, image):
        path = self.root / name
        ok, encoded = cv2.imencode('.png', image)
        self.assertTrue(ok)
        path.write_bytes(encoded.tobytes())
        return path

    def call(self, key, image):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            status = cli.main(['module', 'probe', key, '--image', str(image)])
        return status, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def save_modules(self, definitions):
        self.repository.write_text(json.dumps(definitions, ensure_ascii=False), encoding='utf-8')

    def test_cli_matches_template_only_within_the_saved_region(self):
        rng = np.random.default_rng(73)
        screen = rng.integers(0, 256, (40, 60, 3), dtype=np.uint8)
        template = screen[25:34, 44:54]
        self.write_image('模板.png', template)
        screenshot = self.write_image('截图.png', screen)
        match = {'module_kind': 'recognition', 'name': '目标', 'recognize': 'image',
                 'template': '模板.png', 'region': [40, 20, 50, 50], 'threshold': .99}
        self.save_modules({
            'condition': match,
            'miss': {**match, 'name': '未匹配', 'region': [0, 0, 30, 20]},
            'outside': {**match, 'region': [60, 0, 30, 20]},
            'action': {'module_kind': 'action', 'name': '调用', 'recognition_key': 'condition'},
        })
        self.assertEqual(self.call('调用', screenshot),
                         (0, {'matched': True, 'detail': '已识别到模板图片。'}, ''))
        self.assertEqual(self.call('miss', screenshot),
                         (1, {'matched': False, 'detail': '未识别到模板图片。'}, ''))
        status, result, detail = self.call('outside', screenshot)
        self.assertEqual((status, result), (2, None))
        self.assertIn('区域', detail)

    def test_text_uses_cropped_pixels_and_shared_box_matching(self):
        screen = np.arange(8 * 12 * 3, dtype=np.uint8).reshape(8, 12, 3)
        screenshot = self.write_image('ocr.png', screen)
        self.save_modules({'text': {'module_kind': 'recognition', 'recognize': 'text',
                                   'expected_text': '就绪', 'match_mode': 'equals',
                                   'region': [4, 2, 20, 20]}})
        box = [[0, 0], [2, 0], [2, 2], [0, 2]]

        def recognize(pixels):
            np.testing.assert_array_equal(pixels, screen[2:, 4:])
            print('OCR 初始化输出')
            return SimpleNamespace(txts=['就绪', '详情'], boxes=[box, box], scores=[1, 1])

        with patch('macroflow.core.ocr._get_engine', return_value=recognize):
            status, result, detail = self.call('text', screenshot)
        self.assertEqual((status, result), (0, {'matched': True, 'detail': '识别文字：就绪详情'}))
        self.assertIn('OCR 初始化输出', detail)

    def test_direct_python_probe_uses_same_integer_extraction(self):
        screenshot = self.write_image('number.png', np.zeros((10, 10, 3), dtype=np.uint8))
        box = [[0, 0], [2, 0], [2, 2], [0, 2]]
        result = SimpleNamespace(txts=['123'], boxes=[box], scores=[1])
        obj = {'recognize': 'number', 'region': [0, 0, 10, 10]}
        with patch('macroflow.core.ocr._get_engine', return_value=Mock(return_value=result)):
            self.assertEqual(module_probe.recognize_module_once(obj, image_path=screenshot),
                             (True, '读取数字：123'))

    def test_invalid_inputs_and_runtime_errors_return_status_two(self):
        self.save_modules({
            'text': {'module_kind': 'recognition', 'recognize': 'text', 'expected_text': '就绪'},
            'outside': {'module_kind': 'recognition', 'recognize': 'text',
                        'expected_text': '就绪', 'region': [10, 0, 2, 2]},
            'process': {'module_kind': 'recognition', 'recognize': 'process', 'process_name': 'client.exe'},
        })
        screenshot = self.write_image('valid.png', np.zeros((10, 10, 3), dtype=np.uint8))
        broken = self.root / 'broken.png'
        broken.write_bytes(b'invalid image')
        with patch('macroflow.core.ocr._get_engine', side_effect=RuntimeError('OCR 不可用')) as engine:
            for key, image, message in (
                ('text', self.root / 'missing.png', '截图'),
                ('text', broken, '截图'),
                ('outside', screenshot, '区域'),
                ('process', broken, '进程'),
            ):
                with self.subTest(key=key, image=image.name):
                    status, result, detail = self.call(key, image)
                    self.assertEqual((status, result), (2, None))
                    self.assertIn(message, detail)
            engine.assert_not_called()
            status, result, detail = self.call('text', screenshot)
        self.assertEqual((status, result), (2, None))
        self.assertIn('OCR 不可用', detail)
        self.assertNotIn('Traceback', detail)


class ScreenshotRegionTests(unittest.TestCase):
    def test_row_and_guard_clip_to_the_same_desktop_coordinates(self):
        screen = np.arange(8 * 12 * 3, dtype=np.uint8).reshape(8, 12, 3)
        origin = (-20, 10)
        region = (-22, 12, 10, 20)
        crop, offset = RowListMixin._row_list_snapshot_crop((screen, origin), region)
        np.testing.assert_array_equal(crop, screen[2:, :8])
        self.assertEqual(offset, (-20, 12))

        guard = Guard('text', {'recognize': 'text', 'region': region, 'expected_text': '就绪'})
        with patch('macroflow.services.guards.recognize_image_with_boxes', return_value=('就绪', [])) as ocr:
            matched, _, _ = GuardService()._recognition(guard, screen, origin)
        self.assertTrue(matched)
        np.testing.assert_array_equal(ocr.call_args.args[0], crop)
        self.assertEqual(ocr.call_args.args[1], offset)

    def test_outside_region_keeps_each_callers_error_behavior(self):
        screen = np.zeros((8, 12, 3), dtype=np.uint8)
        origin = (10, 20)
        outside = (22, 20, 10, 10)
        with self.assertRaisesRegex(RuntimeError, '超出'):
            RowListMixin._row_list_snapshot_crop((screen, origin), outside)
        with self.assertRaisesRegex(RuntimeError, '超出'):
            RowListMixin._row_list_snapshot_crop((screen, origin), (10, 20, 0, 2))

        guard = Guard('text', {'recognize': 'text', 'region': outside})
        service = GuardService()
        with patch('macroflow.services.guards.recognize_image_with_boxes') as ocr:
            self.assertEqual(service._recognition(guard, screen, origin),
                             (False, None, '识别区域不在当前执行屏幕内'))
            guard.obj['action_module'] = {}
            with self.assertRaisesRegex(ValueError, '识别区域不在'):
                service._recognition(guard, screen, origin)
        ocr.assert_not_called()
