"""Weekly GUI contracts using controls as plain doubles; no QApplication."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.qt import participation_weekly_dialog as ui


def row(done=None, mode=3):
    return dict(id=mode, label='经典团队', target=3, done=done, min_seconds=180,
                reward='待同步' if done is None else '未达成')


class WeeklyDialogTests(unittest.TestCase):
    def fields(self, automatic=False):
        session = Mock()
        session.snapshot.return_value = dict(running=False, status='待同步', period='', modes=[row()])
        return NS(session=session, automatic=NS(isChecked=lambda: automatic), routes=None,
                  notice=Mock(), refresh=Mock(), calibration=None)

    def test_missing_server_progress_is_not_rendered_as_zero(self):
        self.assertEqual(ui.table_values(row(), None)[2:4], ('待同步', '待同步'))
        self.assertEqual(ui.table_values(row(1), None)[2], '1 / 3')

    def test_route_coverage_requires_all_unfinished_modes(self):
        routes = NS(modes={3})
        self.assertTrue(ui.route_ready(routes, [row()]))
        self.assertFalse(ui.route_ready(routes, [row(), row(0, 15)]))
        self.assertTrue(ui.route_ready(routes, [row(), row(3, 15)]))
        self.assertFalse(ui.route_ready(None, [row()]))
        self.assertFalse(ui.route_ready(routes, []))

    def test_tracking_start_never_supplies_imported_click_routes(self):
        fields = self.fields()
        fields.routes = object()
        ui.ParticipationWeeklyWindow.start(fields)
        fields.session.start.assert_called_once_with(routes=None)

    def test_automatic_without_routes_cannot_start_or_fall_back(self):
        fields = self.fields(True)
        ui.ParticipationWeeklyWindow.start(fields)
        fields.session.start.assert_not_called()
        fields.notice.setText.assert_called_once()

    def test_explicit_automatic_passes_route_and_surfaces_start_failure(self):
        fields = self.fields(True)
        fields.routes = NS(modes={3})
        fields.session.start.side_effect = RuntimeError('后台仍在清理')
        ui.ParticipationWeeklyWindow.start(fields)
        fields.session.start.assert_called_once_with(routes=fields.routes)
        fields.notice.setText.assert_called_with('后台仍在清理')

    def test_sync_is_only_read_only_sync_and_stop_cancels_calibration(self):
        fields = self.fields()
        ui.ParticipationWeeklyWindow.sync(fields)
        fields.session.sync.assert_called_once()
        fields.session.start.assert_not_called()
        fields.calibration = Mock()
        ui.ParticipationWeeklyWindow.stop(fields)
        fields.session.stop.assert_called_once()
        fields.calibration.reject.assert_called_once()
        fields.session.close.assert_not_called()

    def test_route_restore_does_not_persist_and_explicit_import_does(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'route.json'
            path.write_text(json.dumps(dict(version=1, client_size=[100, 80],
                modes={'3': [dict(x=10, y=20, wait=1)]})), encoding='utf8')
            fields = self.fields()
            fields.route_label = Mock()
            fields.context = NS(settings={}, save_settings=Mock())
            ui.ParticipationWeeklyWindow.set_route(fields, path, persist=False)
            fields.context.save_settings.assert_not_called()
            ui.ParticipationWeeklyWindow.set_route(fields, path)
            fields.context.save_settings.assert_called_once()
            self.assertEqual(fields.context.settings['participation_weekly']['route_path'], str(path.resolve()))

    def test_capture_reads_cursor_only_explicitly_and_never_sends_input(self):
        surface = NS(hwnd=8, client_size=(100, 80))
        fields = NS(identity=(22, 100.), surface=surface, steps=[],
                    delay=NS(value=lambda: 2.5), notice=Mock(), refresh=Mock())
        with patch.object(ui, '_surface', return_value=((22, 100.), surface)), \
             patch('win32gui.GetCursorPos', return_value=(55, 66)) as cursor, \
             patch('win32gui.ScreenToClient', return_value=(10, 20)), \
             patch('win32gui.SendMessageTimeout') as send:
            ui.WeeklyRouteCalibration.capture(fields)
        cursor.assert_called_once()
        send.assert_not_called()
        self.assertEqual(fields.steps, [dict(x=10, y=20, wait=2.5)])

    def test_capture_outside_lobby_or_replaced_window_cannot_record(self):
        surface = NS(hwnd=8, client_size=(100, 80))
        for failure in (False, True):
            fields = NS(identity=(22, 100.), surface=surface, steps=[],
                        delay=Mock(), notice=Mock(), refresh=Mock())
            with patch.object(ui, '_surface', side_effect=RuntimeError('changed') if failure else None,
                              return_value=((22, 100.), surface)), \
                 patch('win32gui.GetCursorPos', return_value=(500, 600)), \
                 patch('win32gui.ScreenToClient', return_value=(500, 600)):
                ui.WeeklyRouteCalibration.capture(fields)
            self.assertEqual(fields.steps, [])
            fields.delay.value.assert_not_called()

    def test_save_calibration_never_overwrites_file(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'route.json'
            path.write_bytes(b'existing')
            fields = NS(steps=[dict(x=1, y=2, wait=1)], modes=[row()], index=0,
                        recorded={}, surface=NS(client_size=(100, 80)), notice=Mock(), accept=Mock())
            with patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(str(path), '')):
                ui.WeeklyRouteCalibration.next_mode(fields)
            self.assertEqual(path.read_bytes(), b'existing')
            fields.accept.assert_not_called()

    def test_completed_calibration_roundtrips_as_real_route(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'route.json'
            fields = NS(steps=[dict(x=1, y=2, wait=1)], modes=[row()], index=0,
                        recorded={}, surface=NS(client_size=(100, 80)), notice=Mock(), accept=Mock())
            with patch.object(ui.QFileDialog, 'getSaveFileName', return_value=(str(path), '')):
                ui.WeeklyRouteCalibration.next_mode(fields)
            self.assertEqual(ui.WeeklyRoutes(path).modes, {3})
            fields.accept.assert_called_once()

    def test_open_reuses_single_existing_window(self):
        window = Mock()
        context = NS(participation_weekly_window=window)
        with patch.object(ui, 'ParticipationWeeklyWindow') as create:
            self.assertIs(ui.open_participation_weekly_window(context), window)
        create.assert_not_called()
        window.show.assert_called_once()
        window.refresh.assert_called_once()

    def test_cleanup_is_idempotent_and_clears_context_without_closing_session(self):
        fields = NS(_closed=False, timer=Mock(), stop=Mock(), playback_event=Mock())
        fields.context = NS(participation_weekly_window=fields, playbackEvent=Mock())
        ui.ParticipationWeeklyWindow.cleanup(fields)
        ui.ParticipationWeeklyWindow.cleanup(fields)
        fields.timer.stop.assert_called_once()
        fields.stop.assert_called_once()
        self.assertIsNone(fields.context.participation_weekly_window)
        fields.context.playbackEvent.disconnect.assert_called_once_with(fields.playback_event)

    def test_queued_playback_stop_cancels_calibration_but_ignores_unrelated_events(self):
        fields = NS(_closed=False, stop=Mock())
        ui.ParticipationWeeklyWindow.playback_event(fields, {'kind': 'progress'})
        fields.stop.assert_not_called()
        ui.ParticipationWeeklyWindow.playback_event(fields, {'kind': 'stopped'})
        fields.stop.assert_called_once()
        fields._closed = True
        ui.ParticipationWeeklyWindow.playback_event(fields, {'kind': 'stopped'})
        self.assertEqual(fields.stop.call_count, 1)

    def test_refresh_respects_busy_and_keeps_unsynced_rows_unknown(self):
        fields = self.fields()
        fields.session.snapshot.return_value['busy'] = True
        fields.status, fields.period, fields.table = Mock(), Mock(), Mock()
        fields.table.item.return_value = Mock()
        for name in ['sync_button', 'import_button', 'calibrate_button', 'tracking',
                     'stop_button', 'start_button']:
            setattr(fields, name, Mock())
        fields.automatic = Mock()
        fields.automatic.isChecked.return_value = False
        ui.ParticipationWeeklyWindow.refresh(fields)
        fields.sync_button.setEnabled.assert_called_with(False)
        fields.start_button.setEnabled.assert_called_with(False)
        fields.stop_button.setEnabled.assert_called_with(True)

    def test_done_and_close_event_both_use_the_same_cleanup(self):
        import inspect
        self.assertIn('self.cleanup()', inspect.getsource(ui.ParticipationWeeklyWindow.done))
        self.assertIn('self.cleanup()', inspect.getsource(ui.ParticipationWeeklyWindow.closeEvent))


if __name__ == '__main__':
    unittest.main()
