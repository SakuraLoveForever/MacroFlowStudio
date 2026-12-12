import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import numpy as np
from PIL import Image

from macroflow import cli
from macroflow.execution.player import MacroPlayer
from macroflow.execution.python_script import run_python_script


class PixelColorTests(unittest.TestCase):
    def setUp(self):
        scratch = Path('.tmp/pixel-color')
        scratch.mkdir(parents=True, exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)

    def make_image(self):
        path = self.directory / '测试截图.png'
        image = Image.new('RGB', (4, 3))
        image.putpixel((0, 0), (0xA3, 0x21, 0x0B))
        image.putpixel((3, 2), (0x05, 0x8B, 0xDE))
        image.save(path)
        return path

    def detect_color(self, path, x, y):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(['script', 'detect-color', str(path), str(x), str(y)])
        return code, out.getvalue(), err.getvalue()

    def test_cli_reads_rgb_at_first_and_last_pixels(self):
        path = self.make_image()
        for x, y, expected in [(0, 0, '#A3210B'), (3, 2, '#058BDE')]:
            with self.subTest(x=x, y=y):
                code, out, err = self.detect_color(path, x, y)
                self.assertEqual((code, err), (0, ''))
                self.assertEqual(json.loads(out), {'x': x, 'y': y, 'color': expected})

    def test_cli_rejects_out_of_bounds_without_json(self):
        path = self.make_image()
        for x, y in [(-1, 0), (0, -1), (4, 0), (0, 3)]:
            with self.subTest(x=x, y=y):
                code, out, err = self.detect_color(path, x, y)
                self.assertEqual((code, out), (2, ''))
                self.assertTrue(err.strip())

    def test_cli_rejects_missing_and_undecodable_images(self):
        invalid = self.directory / '损坏.png'
        invalid.write_bytes(b'not a PNG')
        for path in [self.directory / 'missing.png', invalid]:
            with self.subTest(path=path):
                code, out, err = self.detect_color(path, 0, 0)
                self.assertEqual((code, out), (2, ''))
                self.assertIn(str(path), err)

    def run_script(self, source):
        script = self.directory / 'read_pixel.py'
        script.write_text(dedent(source), encoding='utf-8')
        player = MacroPlayer(execution_display='DISPLAY2')
        player._source_screen = {'left': -100, 'top': 20, 'width': 100, 'height': 100}
        player._target_screen = {'left': -400, 'top': 10, 'width': 200, 'height': 300}
        with patch('macroflow.execution.player.window.display.get_display_rect',
                   return_value=player._target_screen):
            run_python_script(script, player, None, set(), 0)

    def test_python_script_scales_negative_desktop_coordinate_and_captures_one_pixel(self):
        pixel = np.array([[[0x0B, 0x21, 0xA3]]], dtype=np.uint8)
        with patch('macroflow.core.image_match.capture_bgr', return_value=(pixel, (-380, 25))) as capture:
            self.run_script("""
                def main(ctx):
                    assert ctx.get_color(-90, 25) == '#A3210B'
            """)
        capture.assert_called_once_with((-380, 25, 1, 1))

    def test_python_script_rejects_point_outside_execution_display(self):
        with patch('macroflow.core.image_match.capture_bgr') as capture:
            with self.assertRaisesRegex(RuntimeError, '不在运行显示器内'):
                self.run_script("""
                    def main(ctx):
                        ctx.get_color(-101, 20)
                """)
        capture.assert_not_called()

    def test_python_script_rejects_boolean_and_float_coordinates(self):
        with patch('macroflow.core.image_match.capture_bgr') as capture:
            self.run_script("""
                def main(ctx):
                    for x, y in [(True, 0), (0, False), (1.0, 0), (0, 1.0)]:
                        try:
                            ctx.get_color(x, y)
                        except TypeError:
                            continue
                        raise AssertionError((x, y))
            """)
        capture.assert_not_called()
