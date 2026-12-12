"""Native directory selection and UI commands without constructing any widget."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from macroflow.ui.qt.collection_vouchers_dialog import (CollectionVouchersWindow,
    secondary_directories, selected_directory)

class CollectionUiBindingTests(unittest.TestCase):
    def test_each_level_can_be_unspecified_and_root_all_lists_all_secondary(self):
        rows=[dict(id=2,parentDirectory=1),dict(id=3,parentDirectory=1),
              dict(id=201,parentDirectory=2),dict(id=202,parentDirectory=2),dict(id=301,parentDirectory=3)]
        self.assertEqual([r['id'] for r in secondary_directories(rows,0)],[201,202,301])
        self.assertEqual([r['id'] for r in secondary_directories(rows,2)],[201,202])
        self.assertEqual(selected_directory(0,0),0)
        self.assertEqual(selected_directory(2,0),2)
        self.assertEqual(selected_directory(0,301),301)
        self.assertEqual(selected_directory(2,201),201)

    def test_start_calls_actual_service_with_fixed_effective_directory(self):
        service=Mock();window=SimpleNamespace(service=service,_scope=lambda:201,refresh=Mock(),status_label=Mock())
        CollectionVouchersWindow._start(window)
        service.start.assert_called_once_with(directory=201);window.refresh.assert_called_once()

    def test_failed_start_does_not_report_running(self):
        service=Mock();service.start.side_effect=RuntimeError('waiting live inventory')
        window=SimpleNamespace(service=service,_scope=lambda:0,refresh=Mock(),status_label=Mock())
        CollectionVouchersWindow._start(window)
        window.status_label.setText.assert_called_once_with('waiting live inventory');window.refresh.assert_not_called()

    def test_refresh_only_requests_read_refresh_and_never_start(self):
        window=SimpleNamespace(service=Mock(),status_label=Mock())
        CollectionVouchersWindow._request_refresh(window)
        window.service.request_refresh.assert_called_once();window.service.start.assert_not_called()

    def test_context_shutdown_releases_collection_service(self):
        from macroflow.ui.qt.context import AppContext
        service=Mock();context=SimpleNamespace(collection_vouchers_service=service,collection_vouchers_window=object())
        AppContext.close_collection_vouchers(context)
        service.close.assert_called_once();self.assertIsNone(context.collection_vouchers_service);self.assertIsNone(context.collection_vouchers_window)


class CollectionRealtimeLogBindingTests(unittest.TestCase):
    def window(self, *, value=0, maximum=0):
        output=Mock()
        bar=output.verticalScrollBar.return_value
        bar.value.return_value=value; bar.maximum.return_value=maximum
        return SimpleNamespace(log_output=output,log_sequence=0),bar

    def test_log_widget_configuration_is_readonly_bounded_and_never_wraps(self):
        from macroflow.ui.qt import collection_vouchers_dialog as module
        with patch.object(module,'QPlainTextEdit') as edit:
            widget=module.realtime_log_output()
        self.assertIs(widget,edit.return_value)
        widget.setReadOnly.assert_called_once_with(True)
        widget.setLineWrapMode.assert_called_once_with(edit.LineWrapMode.NoWrap)
        widget.setMaximumBlockCount.assert_called_once_with(500)
        self.assertTrue(widget.setPlaceholderText.call_args.args[0])
        self.assertEqual(widget.setAccessibleName.call_args.args[0],'藏品实时日志')

    def test_poll_appends_only_new_sequences_and_does_not_rewrite_history(self):
        window,bar=self.window()
        entries=[dict(sequence=1,text='[10:10:01] 合成已确认：工业区 / 专家 / 藏品1 ×1')]
        CollectionVouchersWindow._append_logs(window,entries)
        CollectionVouchersWindow._append_logs(window,entries)
        entries.append(dict(sequence=2,text='[10:10:02] 激活已确认：工业区 / 专家 / 藏品1 ×1'))
        CollectionVouchersWindow._append_logs(window,entries)
        self.assertEqual([c.args[0] for c in window.log_output.appendPlainText.call_args_list],
                         [entries[0]['text'],entries[1]['text']])
        window.log_output.setPlainText.assert_not_called()
        self.assertEqual(window.log_sequence,2)

    def test_reading_older_entries_keeps_position_and_bottom_view_follows(self):
        for value,maximum,expected in ((3,20,3),(20,20,25)):
            with self.subTest(value=value):
                window,bar=self.window(value=value,maximum=maximum)
                bar.maximum.side_effect=[maximum,25] if value==maximum else [maximum]
                CollectionVouchersWindow._append_logs(window,[dict(sequence=7,text='新结果')])
                bar.setValue.assert_called_once_with(expected)

    def test_reopened_window_replays_retained_session_once_then_only_new_rows(self):
        window,_=self.window()
        entries=[dict(sequence=501,text='保留的第501条'),dict(sequence=502,text='保留的第502条')]
        CollectionVouchersWindow._append_logs(window,entries)
        window.log_output.appendPlainText.assert_called_once_with('保留的第501条\n保留的第502条')
        CollectionVouchersWindow._append_logs(window,entries)
        self.assertEqual(window.log_output.appendPlainText.call_count,1)

    def test_empty_poll_has_no_append_or_scroll_side_effect(self):
        window,_=self.window()
        CollectionVouchersWindow._append_logs(window,[])
        window.log_output.appendPlainText.assert_not_called()
        window.log_output.verticalScrollBar.assert_not_called()


    def test_existing_refresh_passes_service_session_entries_to_incremental_view(self):
        from tests.test_collection_vouchers_ui import context_fixture
        state=context_fixture().collection_vouchers_service.snapshot.return_value
        state['logs']=[dict(sequence=23,text='[10:10:01] 合成已确认：工业区 / 专家 / 藏品1 ×1')]
        window=Mock()
        window.service.snapshot.return_value=state
        window.primary_combo.currentData.return_value=0
        window.model.snapshot.return_value=dict(provenance='',status='',next_step='',rows=[])
        with patch('macroflow.ui.qt.collection_vouchers_dialog._fill_combo'), \
             patch('macroflow.ui.qt.collection_vouchers_dialog.update_history'):
            CollectionVouchersWindow.refresh(window)
        window._append_logs.assert_called_once_with(state['logs'])
