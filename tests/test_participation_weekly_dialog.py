"""Weekly GUI contracts using controls as plain doubles; no QApplication."""
import ast
import inspect
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.qt import participation_weekly_dialog as ui


def row(done=None, mode=3):
    return dict(id=mode, label='经典团队', target=3, done=done, min_seconds=180,
                reward='待同步' if done is None else '未达成',
                step='待同步' if done is None else '已达成' if done >= 3 else '待执行')


class WeeklyDialogTests(unittest.TestCase):
    def fields(self, automatic=False):
        session = Mock()
        session.snapshot.return_value = dict(running=False, status='待同步', period='', modes=[row()])
        return NS(session=session, automatic=NS(isChecked=lambda: automatic),
                  notice=Mock(), refresh=Mock())

    def test_missing_server_progress_is_not_rendered_as_zero(self):
        self.assertEqual(ui.table_values(row())[2:],
                         ('待同步', '待同步', '待同步'))
        self.assertEqual(ui.table_values(row(1))[2], '1 / 3')

    def test_step_is_provided_by_backend_for_only_the_active_mode(self):
        for phase in ['正在匹配', '准备参战', '等待Unity加载', '挂机等自然结算',
                      '等待返厅', '核对场次', '领取奖励', '失败']:
            with self.subTest(phase=phase):
                active = row(1)
                active['step'] = phase
                self.assertEqual(ui.table_values(active)[4], phase)
                self.assertEqual(ui.table_values(row(1, 15))[4], '待执行')
        completed = row(3)
        completed['step'] = '领取奖励'
        self.assertEqual(ui.table_values(completed)[4], '领取奖励')

    def test_sync_only_rows_keep_backend_idle_progress_steps(self):
        self.assertEqual(ui.table_values(row(1))[4], '待执行')
        self.assertEqual(ui.table_values(row(3))[4], '已达成')
        self.assertEqual(ui.table_values(row())[4], '待同步')

    def test_tracking_start_is_only_sync_and_claim_without_native_or_routes(self):
        fields = self.fields()
        ui.ParticipationWeeklyWindow.start(fields)
        fields.session.start.assert_called_once_with()
        fields.refresh.assert_called_once()

    def test_native_automatic_start_does_not_require_routes(self):
        fields = self.fields(True)
        ui.ParticipationWeeklyWindow.start(fields)
        fields.session.start.assert_called_once_with(native=True)

    def test_native_failure_is_shown_and_never_falls_back_or_retries(self):
        for error in (RuntimeError('后台仍在清理'), ValueError('普通频道未确认'),
                      OSError('连接已关闭')):
            with self.subTest(error=type(error).__name__):
                fields = self.fields(True)
                fields.session.start.side_effect = error
                ui.ParticipationWeeklyWindow.start(fields)
                fields.session.start.assert_called_once_with(native=True)
                fields.notice.setText.assert_called_once_with(str(error))
                fields.refresh.assert_called_once()

    def test_sync_is_only_read_only_and_stop_does_not_close_session(self):
        fields = self.fields()
        ui.ParticipationWeeklyWindow.sync(fields)
        fields.session.sync.assert_called_once_with()
        fields.session.start.assert_not_called()
        ui.ParticipationWeeklyWindow.stop(fields)
        fields.session.stop.assert_called_once_with()
        fields.session.close.assert_not_called()

    def test_obsolete_routes_calibration_and_input_dependencies_are_removed(self):
        source = Path(ui.__file__).read_text('utf8')
        tree = ast.parse(source)
        self.assertNotIn('WeeklyRouteCalibration', source)
        self.assertNotIn('weekly_routes', source)
        self.assertNotIn('route_path', source)
        self.assertNotIn('QFileDialog', source)
        self.assertNotIn('GetCursorPos', source)
        self.assertNotIn('SendMessage', source)
        self.assertNotIn('calibrate', source)
        self.assertFalse(any(isinstance(node, ast.Import) and
                             any(alias.name in ('psutil', 'pywintypes') for alias in node.names)
                             for node in ast.walk(tree)))

    def test_constructor_retains_sync_default_and_approved_layout_contract(self):
        source = inspect.getsource(ui.ParticipationWeeklyWindow.__init__)
        self.assertIn('self.tracking.setChecked(True)', source)
        self.assertNotIn('self.automatic.setChecked(True)', source)
        self.assertIn('自动进房并领奖（原生通信）', source)
        self.assertIn("'当前步骤'", source)
        self.assertIn('不识图、不发送键鼠，不回退到坐标点击', source)
        self.assertIn('真实结算和服务端进度', source)
        self.assertIn('F12', source)
        self.assertIn('self.status.setTextFormat(Qt.PlainText)', source)
        self.assertIn('self.notice.setTextFormat(Qt.PlainText)', source)
        self.assertIn('width=660, height=454',
                      inspect.getsource(ui.open_participation_weekly_window))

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

    def test_queued_playback_stop_ignores_unrelated_and_closed_events(self):
        fields = NS(_closed=False, stop=Mock())
        ui.ParticipationWeeklyWindow.playback_event(fields, {'kind': 'progress'})
        fields.stop.assert_not_called()
        ui.ParticipationWeeklyWindow.playback_event(fields, {'kind': 'stopped'})
        fields.stop.assert_called_once()
        fields._closed = True
        ui.ParticipationWeeklyWindow.playback_event(fields, {'kind': 'stopped'})
        self.assertEqual(fields.stop.call_count, 1)

    def test_refresh_respects_running_busy_idle_and_empty_states(self):
        for running, busy, modes in [(False, True, [row()]), (True, False, [row()]),
                                     (False, False, [row()]), (False, False, [])]:
            with self.subTest(running=running, busy=busy, count=len(modes)):
                fields = self.fields()
                fields.session.snapshot.return_value.update(running=running, busy=busy, modes=modes)
                fields.status, fields.period, fields.table = Mock(), Mock(), Mock()
                fields.table.item.return_value = Mock()
                for name in ['sync_button', 'tracking', 'automatic', 'stop_button', 'start_button']:
                    setattr(fields, name, Mock())
                ui.ParticipationWeeklyWindow.refresh(fields)
                occupied = running or busy
                fields.sync_button.setEnabled.assert_called_with(not occupied)
                fields.tracking.setEnabled.assert_called_with(not occupied)
                fields.automatic.setEnabled.assert_called_with(not occupied)
                fields.start_button.setEnabled.assert_called_with(not occupied and bool(modes))
                fields.stop_button.setEnabled.assert_called_with(occupied)
                fields.table.setRowCount.assert_called_once_with(len(modes))

    def test_refresh_creates_missing_items_and_sets_plain_text_and_tooltip(self):
        fields = self.fields()
        fields.status, fields.period, fields.table = Mock(), Mock(), Mock()
        fields.table.item.return_value = None
        for name in ['sync_button', 'tracking', 'automatic', 'stop_button', 'start_button']:
            setattr(fields, name, Mock())
        with patch.object(ui, 'QTableWidgetItem') as create:
            ui.ParticipationWeeklyWindow.refresh(fields)
        self.assertEqual(create.call_count, 5)
        self.assertEqual(fields.table.setItem.call_count, 5)
        texts = [call.args[0] for call in create.return_value.setText.call_args_list]
        self.assertEqual(texts, list(ui.table_values(row())))
        self.assertEqual(create.return_value.setToolTip.call_args_list,
                         create.return_value.setText.call_args_list)

    def test_done_and_close_event_both_use_the_same_cleanup(self):
        self.assertIn('self.cleanup()', inspect.getsource(ui.ParticipationWeeklyWindow.done))
        self.assertIn('self.cleanup()', inspect.getsource(ui.ParticipationWeeklyWindow.closeEvent))


if __name__ == '__main__':
    unittest.main()
