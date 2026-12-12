"""Offline regressions for the legacy support activity; never send game input."""

from pathlib import Path
import runpy
import unittest

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / '活动' / '薪火相传.py'


def box(text, x, y, score=1.0):
    return dict(text=text, center_x=x, center_y=y, score=score)


class LegacySupportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code = runpy.run_path(str(SCRIPT))

    def simulate(self, views):
        class Client:
            def __init__(self):
                self.views = iter(views)
                self.last = None
                self.sent = []
                self.time = 0

            def observe(self, phase):
                self.last = next(self.views, self.last)
                return self.last

            def send(self, view):
                self.sent.append(view.action)

            def wait(self, seconds):
                self.time += seconds

        c = Client()
        log = []
        result = self.code['run_loop'](c, c.wait, log.append, now=lambda: c.time)
        return result, c.sent, log

    def view(self, action='', weekly=(1988, 10000), daily=(0, 400), assist=(0, 3600), battle=False):
        identity = (123, 101.0) if battle is True else battle or None
        return self.code['View'](action, (weekly, daily, assist) if action == 'ready' else None, identity)

    def test_joins_once_per_round_and_checks_fresh_caps_after_settlement(self):
        ready = self.view('ready', daily=(400, 400))
        confirm = self.view('confirm')
        exit_page = self.view('exit')
        battle = self.view(battle=True)
        refreshed = self.view('ready', weekly=(2100, 10000), daily=(400, 400), assist=(120, 3600))
        capped = self.view('ready', assist=(3600, 3600))
        result, sent, log = self.simulate([
            ready, ready, ready, battle, battle, confirm, confirm, exit_page,
            exit_page, ready, ready, refreshed, refreshed, battle, battle, exit_page, exit_page, capped, capped,
        ])
        self.assertEqual(result, 'assist_full')
        self.assertEqual(sent, ['ready', 'confirm', 'exit', 'ready', 'exit'])
        self.assertTrue(any('3600/3600' in line for line in log))

    def test_guide_subtab_is_selected_once_before_support(self):
        lobby, tab, ready = self.view('open'), self.view('tab'), self.view('ready')
        result, sent, log = self.simulate([lobby, lobby, tab, tab, ready, ready])
        self.assertEqual((result, sent), ('join_timeout', ['open', 'tab', 'ready']))
        self.assertTrue(any('页签' in line for line in log))

    def test_activity_guide_subtab_header_is_not_the_side_rail(self):
        image = np.zeros((650, 1024, 3), dtype=np.uint8)
        header = [box('游戏大厅', 512, 20), box('个人仓库', 976, 20)]
        local = [box('薪火相传', 150, 48), box('玩法指引', 426, 48),
                 box('精选商店', 714, 48), box('养成教学', 993, 48)]
        find = self.code['find_activity_tab']
        target = find(image, header, lambda crop: ('', local))
        self.assertAlmostEqual(target['center_x'], 339)
        self.assertAlmostEqual(target['center_y'], 55)
        self.assertIsNone(find(image, header, lambda crop: ('', local[:2])))

    def test_ocr_keeps_origin_when_native_capture_contains_black_padding(self):
        image = np.zeros((1300, 2048, 3), dtype=np.uint8)
        image[:650, :1024] = 24
        content = self.code['painted_content'](image)
        self.assertEqual(content.shape, (650, 1024, 3))
        self.assertTrue(np.shares_memory(image, content))
        image[400, 1800] = 1  # a visible surface at the right must be preserved
        self.assertGreater(self.code['painted_content'](image).shape[1], 1800)

    def test_weekly_limit_prevents_even_first_click(self):
        result, sent, _ = self.simulate([self.view('ready', weekly=(10000, 10000))])
        self.assertEqual((result, sent), ('weekly_full', []))

    def test_weekly_limit_can_stop_even_when_assist_reading_is_missing(self):
        result, sent, _ = self.simulate([self.view('ready', weekly=(10000, 10000), assist=None)])
        self.assertEqual((result, sent), ('weekly_full', []))

    def test_unreliable_ordinary_daily_row_does_not_block_support(self):
        result, sent, _ = self.simulate([self.view('ready'), self.view('ready', daily=None)])
        self.assertEqual((result, sent), ('join_timeout', ['ready']))

    def test_fill_caps_use_live_denominators(self):
        result, sent, _ = self.simulate([self.view('ready', assist=(4200, 4200))])
        self.assertEqual((result, sent), ('assist_full', []))

    def test_unknown_quota_never_clicks_support(self):
        result, sent, _ = self.simulate([self.view('ready', assist=None)])
        self.assertEqual((result, sent), ('activity_timeout', []))

    def test_matching_timeout_does_not_repeat_request_or_accept_idle_lobby(self):
        result, sent, log = self.simulate([self.view('ready')])
        self.assertEqual((result, sent), ('join_timeout', ['ready']))
        self.assertIn('未检测到本局战斗启动', log[-1])

    def test_return_without_settlement_does_not_queue_again(self):
        ready = self.view('ready')
        result, sent, _ = self.simulate([ready, ready, self.view(battle=True), self.view(battle=True), ready])
        self.assertEqual((result, sent), ('settlement_timeout', ['ready']))

    def test_stale_settlement_before_new_battle_does_not_begin_another_round(self):
        ready = self.view('ready')
        result, sent, _ = self.simulate([ready, ready, self.view('confirm'), self.view('exit')])
        self.assertEqual((result, sent), ('join_timeout', ['ready']))

    def test_unchanged_post_settlement_quota_does_not_send_another_request(self):
        ready = self.view('ready')
        result, sent, _ = self.simulate([ready, ready, self.view(battle=True), self.view(battle=True), self.view('exit'), ready])
        self.assertEqual((result, sent), ('quota_unchanged', ['ready', 'exit']))

    def test_transient_battle_process_does_not_unlock_settlement(self):
        ready = self.view('ready')
        result, sent, _ = self.simulate([ready, ready, self.view(battle=True), self.view('exit')])
        self.assertEqual((result, sent), ('join_timeout', ['ready']))

    def test_rolled_back_or_changed_denominator_does_not_prove_refresh(self):
        prev = self.view('ready', weekly=(9998, 10000), assist=(3598, 3600))
        for after in (self.view('ready', weekly=(9997, 10000), assist=(3597, 3600)),
                      self.view('ready', weekly=(9998, 10100), assist=(3598, 3700))):
            with self.subTest(after=after):
                battle = self.view(battle=True)
                result, sent, _ = self.simulate([prev, prev, battle, battle, self.view('exit'), after])
                self.assertEqual((result, sent), ('quota_unchanged', ['ready', 'exit']))

    def test_stops_on_weekly_full_even_if_other_quota_changes(self):
        first = self.view('ready', weekly=(10000, 10000), assist=None)
        second = self.view('ready', weekly=(10000, 10000), assist=(3598, 3600))
        result, sent, _ = self.simulate([first, second, self.view()])
        self.assertEqual((result, sent), ('weekly_full', []))

    def test_fixed_settlement_screen_never_repeats_click(self):
        ready = self.view('ready')
        result, sent, _ = self.simulate([ready, ready, self.view(battle=True), self.view(battle=True), self.view('confirm')])
        self.assertEqual((result, sent), ('settlement_timeout', ['ready', 'confirm']))

    def test_does_not_join_over_existing_battle(self):
        result, sent, _ = self.simulate([self.view(battle=True)])
        self.assertEqual((result, sent), ('battle_already_running', []))

    def test_cancel_propagates_before_action(self):
        class Cancelled(Exception):
            pass

        class Client:
            def observe(self, phase):
                raise Cancelled

            def send(self, view):
                raise AssertionError('unexpected action')

        with self.assertRaises(Cancelled):
            self.code['run_loop'](Client(), lambda seconds: None, lambda message: None)

    def test_ocr_reads_tight_row_crops_not_wrong_full_frame_digits(self):
        image = np.zeros((1200, 2000, 3), dtype=np.uint8)
        boxes = [box('每周上限：', 610, 480), box('每日上限：', 610, 555),
                 box('每日助力上限：', 628, 630), box('主线快速支援', 1160, 647),
                 box('玩法指引', 810, 90), box('精选商店', 980, 90),
                 box('0/3500', 779, 663)]
        results = iter(('1988/10000', '1988/10000', '400/400', '400/400',
                        '0/3600', '0/3600'))

        def ocr(crop):
            self.assertLess(crop.shape[0], 300)
            return '', [box(next(results), 10, 10)]

        result = self.code['read_activity'](image, boxes, ocr)
        self.assertEqual(result, (boxes[3], ((1988, 10000), (400, 400), (0, 3600))))

    def test_small_label_block_is_re_read_relative_to_the_support_button(self):
        image = np.zeros((1080, 1920, 3), dtype=np.uint8)
        support = box('主线快速支援', 1075, 414) | {'width': 104}
        # These three coordinates are local to the enlarged label crop.
        labels = [box('每周上限', 118, 106), box('每日上限', 118, 235),
                  box('每日助力上限', 141, 364)]
        reads = iter([labels, *([box('2747/10000', 10, 10)],) * 2,
                      *([box('400/400', 10, 10)],) * 2,
                      *([box('2347/3600', 10, 10)],) * 2])
        result = self.code['read_activity'](image, [support], lambda crop: ('', next(reads)))
        self.assertEqual(result, (support, ((2747, 10000), (400, 400), (2347, 3600))))

    def test_activity_right_rail_excludes_the_header_tab_and_unrecognized_windows(self):
        frame = np.zeros((1100, 1900, 3), dtype=np.uint8)
        entry = box('薪火相传', 1715, 309)
        boxes = [box('薪火相传', 620, 108), box('游戏大厅', 910, 38),
                 box('精彩活动', 1090, 38), box('个人仓库', 1710, 38),
                 box('传说铸造', 1715, 102), box('附魔工厂', 1715, 246), entry]
        find = self.code['find_activity_entry']
        self.assertIs(find(frame, boxes), entry)
        self.assertIsNone(find(frame, boxes[:3] + [entry]))
        self.assertIsNone(find(frame, boxes + [box('薪火相传', 1730, 315)]))

    def test_activity_entry_crop_recovers_small_centered_right_rail(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        boxes = [box('游戏大厅', 961, 64), box('精彩活动', 1072, 64), box('个人仓库', 1426, 64)]
        local = [box('传说铸造', 207, 69, .99), box('附魔工厂', 207, 315, .779),
                 box('薪火相传', 207, 435, .96)]
        hit = self.code['find_activity_entry'](frame, boxes, lambda crop: ('', local))
        self.assertEqual((hit['center_x'], hit['center_y']), (1434, 226))

    def test_settlement_requires_context_and_guards_exit_under_confirmation(self):
        image = np.zeros((1080, 1920, 3), dtype=np.uint8)
        ordinary = box('今日上限：0/400', 760, 661)
        progress = box('提升战斗力', 514, 663)
        recognize = self.code['settlement_control']

        def ocr(crop):
            text = '退出' if crop.shape[0] < 180 else ''
            return '', [box(text, 140, 45)]

        self.assertEqual(recognize(image, [ordinary], ocr)[0], '')
        self.assertEqual(recognize(image, [ordinary, progress], ocr)[0], 'exit')
        boxes = [ordinary, progress, box('本局获得荣耀', 960, 246), box('确定', 960, 450)]
        self.assertEqual(recognize(image, boxes, ocr)[0], 'confirm')
        self.assertEqual(recognize(image, boxes[:-1], ocr)[0], '')
        # The confirmation can cover the exit even when the heading OCR fails.
        self.assertEqual(recognize(image, [ordinary, progress],
                                   lambda crop: ('', [box('确定', 180, 70)]))[0], '')

    def test_support_uses_confirmed_dispatch_without_retry_or_input_fallback(self):
        import pywintypes
        from threading import Event
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        client = object.__new__(self.code['LobbyClient'])
        client._lobby = Mock(return_value=SimpleNamespace(pid=1))
        client._battle = Mock(return_value=None)
        client.entry = Mock()
        client.stopped = Event()
        hit, frame = box('主线快速支援', 150, 160), object()
        view = self.view('ready')._replace(hit=hit, frame=frame)
        client.entry._click.side_effect = pywintypes.error(1460, 'SendMessageTimeout', 'timeout')
        client.observe = Mock(return_value=view)
        with patch('macroflow.execution.ssjj_lobby_modules._is_same_surface', return_value=True):
            with self.assertRaisesRegex(RuntimeError, '未确认大厅已处理'):
                self.code['run_loop'](client, lambda _: None, lambda _: None)
        client.entry._click.assert_called_once_with('主线快速支援', hit, frame, client.stopped, wait_for_dispatch=True)

    def test_no_settlement_click_if_battle_identity_changed_after_capture(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        client = object.__new__(self.code['LobbyClient'])
        client._lobby = Mock(return_value=SimpleNamespace(pid=1))
        client._battle = Mock(return_value=(2, 2.0))
        client.entry = Mock()
        view = self.code['View']('exit', battle=(1, 1.0))
        with patch('macroflow.execution.ssjj_lobby_modules._is_same_surface', return_value=True):
            with self.assertRaisesRegex(RuntimeError, '战斗客户端已变化'):
                client.send(view)
        client.entry._click.assert_not_called()

    def test_script_is_discoverable_in_activity_without_custom_ui(self):
        from macroflow.services.library import discover_library
        item = next(item for item in discover_library(studio_scripts=True)
                    if Path(item.path).resolve() == SCRIPT.resolve())
        self.assertEqual(item.category, 'event')


if __name__ == '__main__':
    unittest.main()
