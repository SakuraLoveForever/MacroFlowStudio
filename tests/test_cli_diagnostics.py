"""Exercise the offline row diagnostic without desktop capture or input."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from macroflow import cli
from macroflow.core import modules


class ActionDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/cli-diagnostics-tests')
        root.mkdir(parents=True, exist_ok=True)
        folder = self.enterContext(TemporaryDirectory(dir=root))
        self.root = Path(folder).resolve()
        self.script = self.root / '列表脚本.json'
        self.image = self.root / '截图.png'
        self.action = {
            'type': 'row_list_condition_click',
            'list_region': [4, 4, 40, 20],
            'row_height': 10,
            'left_region': [0, 0, 12, 10],
            'right_region': [20, 0, 12, 10],
            'click_region': [32, 0, 8, 10],
            'left_condition': {'type': 'image', 'module_key': 'pattern'},
            'right_condition': {'type': 'image', 'module_key': 'pattern'},
        }
        self.capture = self.enterContext(patch('macroflow.execution.player.row_list.capture_bgr',
                                              side_effect=AssertionError('no desktop capture')))
        self.play = self.enterContext(patch('macroflow.execution.player.MacroPlayer.play',
                                           side_effect=AssertionError('no playback')))

    def save_script(self, *actions):
        self.script.write_text(json.dumps({'actions': actions}), encoding='utf-8')

    def save_image(self, pixels):
        cv2.imencode('.png', pixels)[1].tofile(self.image)

    def run_command(self, *, path=None, row='2', image=None):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                status = cli.main(['action', 'diagnose', str(path or self.script),
                                   '--row', row, '--image', str(image or self.image)])
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue(), errors.getvalue()

    def test_saved_image_reports_two_match_columns_and_never_plays_script(self):
        self.save_script({'type': 'key_press', 'vk': 65}, self.action)
        pixels = np.zeros((30, 48, 3), dtype=np.uint8)
        template = np.random.default_rng(42).integers(0, 256, (4, 5, 3), dtype=np.uint8)
        template_path = self.root / '模板.png'
        cv2.imencode('.png', template)[1].tofile(template_path)
        pixels[6:10, 6:11] = template
        pixels[6:10, 26:31] = template
        pixels[16:20, 6:11] = template
        self.save_image(pixels)
        recognition = {'module_kind': 'recognition', 'recognize': 'image',
                       'name': '模板', 'template': str(template_path), 'threshold': 0.99}
        with patch.object(modules, 'load_module_objects', return_value={'pattern': recognition}):
            status, raw, errors = self.run_command()

        self.assertEqual((status, errors), (0, ''))
        result = json.loads(raw)
        self.assertEqual(result['script_row'], 2)
        self.assertEqual(result['image_origin'], [0, 0])
        self.assertNotIn('image_array', result)
        self.assertEqual([(cell['row'], cell['column'], cell['region'], cell['matched'])
                          for cell in result['cells']], [
            (1, 1, [4, 4, 12, 10], True), (1, 2, [24, 4, 12, 10], True),
            (2, 1, [4, 14, 12, 10], True), (2, 2, [24, 14, 12, 10], False),
        ])
        self.capture.assert_not_called()
        self.play.assert_not_called()

    def test_invalid_rows_documents_and_types_exit_two(self):
        self.save_image(np.zeros((30, 48, 3), dtype=np.uint8))
        for data, row, message in [
            ({'actions': [{'type': 'delay', 'ms': 1}]}, '1', '列表行条件点击'),
            ({'actions': [self.action]}, '2', '第 2 行'),
            ({'actions': [self.action]}, '0', '正整数'),
            ({'actions': [None]}, '1', '脚本'),
            ({'actions': [{**self.action, 'row_height': 0}]}, '1', '行高'),
        ]:
            with self.subTest(row=row, data=data):
                self.script.write_text(json.dumps(data), encoding='utf-8')
                status, raw, errors = self.run_command(row=row)
                self.assertEqual((status, raw), (2, ''))
                self.assertIn(message, errors)

        marker = self.root / 'executed'
        python = self.root / 'script.py'
        python.write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\n'
                          'def main(ctx): pass\n', encoding='utf-8')
        status, raw, errors = self.run_command(path=python, row='1')
        self.assertEqual((status, raw), (2, ''))
        self.assertIn('JSON', errors)
        self.assertFalse(marker.exists())

    def test_missing_image_and_recognition_failure_return_distinct_status(self):
        self.save_script(self.action)
        status, raw, errors = self.run_command(row='1')
        self.assertEqual((status, raw), (2, ''))
        self.assertIn('图片不存在', errors)

        self.save_image(np.zeros((10, 10, 3), dtype=np.uint8))
        status, raw, errors = self.run_command(row='1')
        self.assertEqual((status, raw), (1, ''))
        self.assertIn('覆盖不到列表区域', errors)


if __name__ == '__main__':
    unittest.main()
