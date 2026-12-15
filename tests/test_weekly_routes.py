"""Native route validation and cancellation with no game input."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import weekly_routes as routes


class WeeklyRoutesTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'routes.json'
        self.data = {'version': 1, 'client_size': [1024, 650], 'modes': {
            '3': [{'x': 20, 'y': 30, 'wait': 0}, {'x': 50, 'y': 60, 'wait': 0}]}}
        self.surface = SimpleNamespace(hwnd=99, client_size=(1024, 650), process_path='air.exe')
        self.identity = (7, 123.)

    def load(self):
        self.path.write_text(json.dumps(self.data), encoding='utf-8')
        return routes.WeeklyRoutes(self.path)

    def test_schema_rejects_bad_coordinates_delays_modes_and_extra_fields(self):
        for update in ({'x': True}, {'x': 1024}, {'y': -1}, {'wait': float('nan')},
                       {'wait': 301}, {'wait': False}, {'other': 1}):
            with self.subTest(update=update):
                original = self.data['modes']['3'][0].copy()
                self.data['modes']['3'][0].update(update)
                with self.assertRaises(ValueError):
                    self.load()
                self.data['modes']['3'][0] = original
        for key in ('0', '03', '-1', '３'):
            with self.subTest(key=key):
                self.data['modes'] = {key: [{'x': 1, 'y': 1, 'wait': 0}]}
                with self.assertRaises(ValueError):
                    self.load()

    def test_play_reuses_background_click_without_capture(self):
        runner, stop = self.load(), Event()
        self.assertEqual(runner.modes, {3})
        with patch.object(routes, '_surface', return_value=(self.identity, self.surface)) as find, \
                patch.object(routes, '_click') as click:
            runner.play(7, 3, stop)
            self.assertEqual(click.call_count, 2)
            self.assertEqual(find.call_count, 3)
            self.assertEqual(click.call_args.args[3:5], (50, 60))

    def test_stop_before_lookup_and_during_lookup_never_clicks(self):
        runner, stop = self.load(), Event()
        with patch.object(routes, '_surface') as find, patch.object(routes, '_click') as click:
            stop.set()
            with self.assertRaises(InterruptedError):
                runner.play(7, 3, stop)
            find.assert_not_called()
            stop.clear()

            def lookup(*args, **kwargs):
                stop.set()
                return self.identity, self.surface

            find.side_effect = lookup
            with self.assertRaises(InterruptedError):
                runner.play(7, 3, stop)
            click.assert_not_called()

    def test_cancel_after_click_stops_next_step_but_permits_owned_release(self):
        runner, stop = self.load(), Event()
        with patch.object(routes, '_surface', return_value=(self.identity, self.surface)), \
                patch.object(routes.win32gui, 'SendMessageTimeout') as send:
            def sent(hwnd, message, *args):
                if message == 0x0201:
                    stop.set()
                return 0
            send.side_effect = sent
            with self.assertRaises(InterruptedError):
                runner.play(7, 3, stop)
            self.assertEqual([c.args[1] for c in send.call_args_list], [0x0200, 0x0201, 0x0202])

    def test_changed_window_and_unconfirmed_dispatch_never_retry(self):
        runner = self.load()
        for error in (OSError('dispatch timeout'), RuntimeError('changed')):
            with self.subTest(error=error), \
                    patch.object(routes, '_surface', return_value=(self.identity, self.surface)) as find, \
                    patch.object(routes, '_click') as click:
                if isinstance(error, RuntimeError):
                    find.side_effect = [(self.identity, self.surface), error]
                else:
                    click.side_effect = error
                with self.assertRaises(type(error)):
                    runner.play(7, 3, Event())
                self.assertLessEqual(click.call_count, 1)

    def test_surface_enumerates_top_and_child_and_requires_unique_identity(self):
        process = Mock(pid=7, **{'create_time.return_value': 123.})
        def tops(callback, arg):
            callback(99, arg)
        with patch.object(routes, 'game_processes', return_value=[process]), \
                patch.object(routes.win32gui, 'EnumWindows', side_effect=tops), \
                patch.object(routes.win32gui, 'EnumChildWindows', side_effect=lambda h, cb, arg: cb(99, arg)), \
                patch.object(routes.win32gui, 'IsWindowVisible', return_value=True), \
                patch.object(routes.win32gui, 'GetClassName', return_value='ApolloRuntimeContentWindow'), \
                patch.object(routes.win32process, 'GetWindowThreadProcessId', return_value=(1, 7)), \
                patch.object(routes, 'get_window_info', return_value=self.surface):
            self.assertEqual(routes._surface(7, self.identity, 99, (1024, 650)),
                             (self.identity, self.surface))
            for identity, hwnd, size in (((7, 124), 99, (1024, 650)),
                                         (self.identity, 100, (1024, 650)),
                                         (self.identity, 99, (800, 600))):
                with self.assertRaises(RuntimeError):
                    routes._surface(7, identity, hwnd, size)
            process.pid = 8
            with self.assertRaises(RuntimeError):
                routes._surface(7)

    def test_calibration_reads_only_submitted_cursor_and_never_clicks(self):
        process = Mock(pid=7)
        with patch.object(routes, 'game_processes', return_value=[process]), \
                patch.object(routes, '_surface', return_value=(self.identity, self.surface)), \
                patch('builtins.input', side_effect=['2.5', 'done']), \
                patch.object(routes.win32gui, 'GetCursorPos', return_value=(120, 130)) as cursor, \
                patch.object(routes.win32gui, 'ScreenToClient', return_value=(20, 30)), \
                patch.object(routes, '_click') as click:
            loaded = routes.calibrate(self.path, {3: '经典团队'})
            self.assertEqual(loaded.modes, {3})
            self.assertEqual(loaded._routes[3][0]['wait'], 2.5)
            cursor.assert_called_once()
            click.assert_not_called()
            before = self.path.read_bytes()
            with self.assertRaises(FileExistsError):
                routes.calibrate(self.path, {3: 'renamed'})
            self.assertEqual(self.path.read_bytes(), before)

    def test_timeout_does_not_repeat_down_and_still_releases(self):
        with patch.object(routes, '_surface', return_value=(self.identity, self.surface)), \
                patch.object(routes.win32gui, 'SendMessageTimeout') as send:
            def sent(hwnd, message, *args):
                if message == 0x0201:
                    raise OSError('timeout')
                return 0
            send.side_effect = sent
            with self.assertRaises(OSError):
                routes._click(7, self.identity, self.surface, 20, 30, Event())
            self.assertEqual([c.args[1] for c in send.call_args_list], [0x0200, 0x0201, 0x0202])

    def test_replaced_window_after_down_never_receives_up(self):
        with patch.object(routes, '_surface', side_effect=[None, None, RuntimeError('replaced')]), \
                patch.object(routes.win32gui, 'SendMessageTimeout') as send:
            with self.assertRaises(RuntimeError):
                routes._click(7, self.identity, self.surface, 20, 30, Event())
            self.assertEqual([c.args[1] for c in send.call_args_list], [0x0200, 0x0201])

    def test_cancel_at_final_down_validation_never_sends_orphan_up(self):
        stop = Event()
        def lookup(*args):
            if find.call_count == 2:
                stop.set()
        with patch.object(routes, '_surface', side_effect=lookup) as find, \
                patch.object(routes.win32gui, 'SendMessageTimeout') as send:
            with self.assertRaises(InterruptedError):
                routes._click(7, self.identity, self.surface, 20, 30, stop)
            self.assertEqual([c.args[1] for c in send.call_args_list], [0x0200])


if __name__ == '__main__':
    unittest.main()
