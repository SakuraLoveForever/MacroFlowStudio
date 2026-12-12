import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from macroflow.execution import ssjj_normal_arena as arena


def box(text, x=0, y=0):
    return {'text': text, 'center_x': x, 'center_y': y, 'score': .99}


class ArenaRecognitionTests(unittest.TestCase):
    def setUp(self):
        self.image = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.image[130:170, 805:830] = (190, 135, 80)
        self.image[130:170, 1105:1130] = (83, 90, 91)
        self.image[575:590, 1260:1366] = (95, 120, 140)
        self.image[605:682, 1260:1390] = (30, 40, 55)
        self.headers = [box('普通模式', 900, 150), box('高难模式', 1200, 150)]

    def read(self, button='扫 荡', neighbor='开始挑战'):
        ocr = Mock(side_effect=[('', self.headers), ('', [box('第1层')]),
                                ('', [box(button)]), ('', [box(neighbor)])])
        return arena.read_arena_frame(self.image, ocr)

    def test_only_normal_mode_sweep_button_resolves_to_a_point(self):
        reading = self.read()
        self.assertEqual(reading.floor, 1)
        self.assertEqual(reading.sweep_button, (1312, 581))
        self.assertIsNone(self.read(button='开始挑战').sweep_button)
        self.assertIsNone(self.read(neighbor='重置').sweep_button)

    def test_black_padding_keeps_the_button_position_relative_to_original_frame(self):
        padded = np.zeros((1200, 2120, 3), dtype=np.uint8)
        padded[:1080, :1920] = self.image
        reference = self.read()
        self.image = padded
        self.assertEqual(self.read(), reference)

    def test_hard_or_dimmed_tab_never_selects_a_button(self):
        self.image[130:170, 805:830] = (83, 90, 91)
        self.image[130:170, 1105:1130] = (190, 135, 80)
        self.assertIsNone(self.read())
        self.image[130:170, 805:830] = (135, 95, 50)
        self.image[130:170, 1105:1130] = (83, 90, 91)
        self.assertIsNone(self.read())

    def test_two_same_tabs_and_disabled_buttons_are_not_clickable(self):
        self.headers.append(box('普通模式', 880, 150))
        self.assertIsNone(self.read())
        self.headers.pop()
        self.image[575:590, 1260:1366] = (125, 125, 125)
        self.assertIsNone(self.read().sweep_button)


class ArenaRunTests(unittest.TestCase):
    def setUp(self):
        self.frame = (object(), (25, 45), 108, (25, 45, 1920, 1080))
        self.ready = (arena.ArenaReading(1, (1316, 583)), self.frame)
        self.advanced = (arena.ArenaReading(2, None), self.frame)
        self.click, self.wait = Mock(), Mock()
        self.logs = []

    def test_only_two_matching_new_reads_confirm_progress(self):
        observe = Mock(side_effect=[self.ready, self.ready, self.advanced, self.ready,
                                    self.advanced, self.advanced])
        arena.sweep_once(observe, self.click, self.wait, self.logs.append)
        self.click.assert_called_once_with((1316, 583), self.frame)
        self.assertEqual(observe.call_count, 6)
        self.assertIn('第 1 层推进到第 2 层', self.logs[-1])

    def test_stale_or_foreign_surface_does_not_confirm_and_never_repeats(self):
        other_window = (*self.frame[:2], 299, self.frame[-1])
        foreign = self.advanced[0], other_window
        with self.assertRaisesRegex(RuntimeError, '未确认楼层推进'):
            arena.sweep_once(Mock(side_effect=[self.ready, self.ready, *[foreign] * 8]),
                             self.click, self.wait, self.logs.append)
        self.click.assert_called_once_with((1316, 583), self.frame)
        self.assertTrue(all('推进到' not in line for line in self.logs))

    def test_ambiguous_preflight_or_disabled_button_does_not_click(self):
        with self.assertRaisesRegex(RuntimeError, '页面稳定'):
            arena.sweep_once(Mock(side_effect=[self.ready, None]), self.click, self.wait, self.logs.append)
        with self.assertRaisesRegex(RuntimeError, '未识别到可操作'):
            arena.sweep_once(Mock(return_value=self.advanced), self.click, self.wait, self.logs.append)
        self.click.assert_not_called()

    def test_real_entry_is_discoverable_and_uses_validated_lobby_coordinates(self):
        from macroflow.services.library import discover_library

        script = '无尽角斗场普通扫荡.py'
        self.assertTrue(any(Path(item.path).name == script and item.category == 'event'
                            for item in discover_library(studio_scripts=True)))
        ctx = Mock()
        lobby = SimpleNamespace(pid=2, create_time=lambda: 3)
        with (
            patch('macroflow.execution.ssjj_lobby_modules._require_lobby', return_value=lobby),
            patch('macroflow.execution.ssjj_lobby_modules._is_same_surface', return_value=True) as same,
            patch('macroflow.execution.adventure_entry.AdventureEntry') as entry_type,
            patch.object(arena, 'read_arena_frame', side_effect=[self.ready[0], self.ready[0],
                                                               self.advanced[0], self.advanced[0]]),
        ):
            entry = entry_type.return_value
            entry._capture.return_value = self.frame
            arena.run_normal_arena_sweep(ctx, self.logs.append)
        same.assert_called_once_with(self.frame, 2)
        entry._click.assert_called_once_with('扫荡', {'center_x': 1341, 'center_y': 628},
                                             self.frame, entry._capture.call_args.args[1], wait_for_dispatch=True)
        self.assertEqual(ctx.checkpoint.call_count, 5)


if __name__ == '__main__':
    unittest.main()
