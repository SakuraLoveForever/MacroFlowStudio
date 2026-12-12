"""Panel logic through plain objects; no Qt windows are constructed."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.ui.qt.rift_dispatch_dialog import RiftDispatchWindow, dispatch_rows
from macroflow.ui.qt.context import AppContext


class DispatchPanelTests(unittest.TestCase):
    def test_saved_and_confirmed_rows_show_finish_and_remaining(self):
        state = {'rows': [{'name': '章节6精英专家', 'count': 24, 'finish_at': 1000}], 'server_now': 900}
        row = dispatch_rows(state)[0]
        self.assertIn('24', row)
        self.assertIn('01:40', row[-1])
        state['server_now'] = None
        self.assertIn('等待后台同步', dispatch_rows(state)[0][-1])

    def test_toggle_and_close_panel_do_not_cancel_game_tasks(self):
        service = SimpleNamespace(snapshot=lambda: {'running': False}, start=Mock(), stop=Mock())
        panel = SimpleNamespace(service=service, refresh=Mock(), status_label=Mock())
        RiftDispatchWindow.toggle(panel)
        service.start.assert_called_once()
        service.stop.assert_not_called()
        panel._timer, panel.context = Mock(), SimpleNamespace(rift_dispatch_window=panel)
        RiftDispatchWindow.dispose_panel(panel)
        service.stop.assert_not_called()
        self.assertIsNone(panel.context.rift_dispatch_window)

    def test_context_closes_dispatch_service(self):
        service = Mock()
        context = SimpleNamespace(rift_dispatch_service=service, rift_dispatch_window=object())
        AppContext.close_rift_dispatch(context)
        service.close.assert_called_once()
        self.assertIsNone(context.rift_dispatch_service)

    def test_stopping_execution_keeps_resident_dispatch_running(self):
        dispatch, sweep = Mock(), Mock()
        context = SimpleNamespace(rift_dispatch_service=dispatch, adventure_sweep_service=sweep,
            _append_log=Mock(), recovery=Mock(), playback=Mock(), interval_plugins=Mock())
        AppContext.stop(context)
        dispatch.stop.assert_not_called()
        sweep.stop.assert_called_once()

    def test_f12_stops_dispatch_and_preserves_other_plugin_stops(self):
        dispatch, sweep = Mock(), Mock()
        context = SimpleNamespace(rift_dispatch_service=dispatch, adventure_sweep_service=sweep,
            _append_log=Mock(), recovery=Mock(), playback=Mock(), interval_plugins=Mock(),
            _stop_hotkey_script=Mock(), recording=SimpleNamespace(running=False), statusChanged=Mock())
        context.stop = lambda **options: AppContext.stop(context, **options)
        AppContext.emergency_stop(context)
        dispatch.stop.assert_called_once()
        sweep.stop.assert_called_once()


if __name__ == '__main__':
    unittest.main()
