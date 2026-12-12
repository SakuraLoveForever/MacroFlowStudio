"""Exercise workshop wiring with mock controls and no game I/O."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages import plugins
from macroflow.ui.qt import workshop_dialog
from tests.test_qt_shutdown import make_context


class WorkshopWiringTests(unittest.TestCase):
    def test_context_starts_power_using_the_resident_warehouse(self):
        context = SimpleNamespace(warehouse_service=object(), _append_log=Mock())
        with patch('macroflow.services.workshop.WorkshopService') as service:
            AppContext._start_workshop(context)
        self.assertEqual(service.call_args.args, (context.warehouse_service,))
        service.call_args.kwargs['on_power_status']('已满级')
        context._append_log.assert_called_once_with('超能强化：已满级')
        self.assertIs(context.workshop_service, service.return_value)
        self.assertIsNone(context.workshop_window)
        service.return_value.start_power.assert_called_once_with()
        service.return_value.start_core.assert_not_called()

    def test_regular_stop_keeps_power_and_f12_stops_both(self):
        service = Mock()
        context = SimpleNamespace(
            workshop_service=service, recovery=Mock(), playback=Mock(), interval_plugins=Mock(),
            recording=SimpleNamespace(running=False), _stop_hotkey_script=Mock(), _append_log=Mock(),
            statusChanged=Mock(),
        )
        context.stop = lambda **options: AppContext.stop(context, **options)
        AppContext.stop(context)
        service.stop_core.assert_called_once_with()
        service.stop_power.assert_not_called()

        service.reset_mock()
        AppContext.emergency_stop(context)
        service.stop_power.assert_called_once_with()
        service.stop_core.assert_called_once_with()
        service.close.assert_not_called()

    def test_shutdown_stops_workshop_before_warehouse(self):
        context = make_context(failing=set())
        context.workshop_service = Mock()
        context.workshop_service.close.side_effect = lambda: context.calls.append('workshop')
        context.close_workshop = AppContext.close_workshop.__get__(context)
        context.workshop_window = object()
        AppContext.shutdown(context)
        self.assertLess(context.calls.index('workshop'), context.calls.index('warehouse'))
        self.assertIsNone(context.workshop_service)
        self.assertIsNone(context.workshop_window)

    def test_resident_entry_opens_workshop_and_displays_live_state(self):
        service = Mock()
        service.power_snapshot.return_value = ('等待冒险大厅', False)
        service.snapshot.return_value = {'busy': True, 'status': '升级中 · 等待本次升级确认'}
        context = SimpleNamespace(workshop_service=service)
        page = SimpleNamespace(context=context, _open_resident_plugin=Mock())
        with (patch.object(plugins, '_plugin_group', return_value=(Mock(), Mock())),
              patch.object(plugins, '_PluginRow', side_effect=lambda *_: Mock()) as rows,
              patch.object(plugins, 'standard_button') as buttons):
            plugins.PluginsPage._build_resident_group(page)
        self.assertIn('改造工坊', [call.args[0] for call in rows.call_args_list])
        buttons.call_args.args[1]()
        page._open_resident_plugin.assert_called_once_with('workshop')
        with patch.object(workshop_dialog, 'open_workshop_window') as open_panel:
            plugins.PluginsPage._open_resident_plugin(page, 'workshop')
        open_panel.assert_called_once_with(context, page)

        plugins.PluginsPage._refresh_resident_plugins(page)
        self.assertIn('等待冒险大厅', page._workshop_label.setText.call_args.args[0])
        self.assertIn('等待本次升级确认', page._workshop_label.setText.call_args.kwargs['tooltip'])

    def test_window_reopens_same_panel_and_hiding_only_stops_timer(self):
        service = Mock()
        context = SimpleNamespace(workshop_service=service, workshop_window=None)
        parent = object()
        with patch.object(workshop_dialog, 'WorkshopWindow') as factory:
            first = workshop_dialog.open_workshop_window(context, parent)
            second = workshop_dialog.open_workshop_window(context, parent)
        self.assertIs(first, second)
        factory.assert_called_once_with(service, parent)
        self.assertEqual(first.show.call_count, 2)
        panel = SimpleNamespace(service=service, _timer=Mock())
        with patch.object(workshop_dialog, 'super', create=True):
            workshop_dialog.WorkshopWindow.hideEvent(panel, object())
        panel._timer.stop.assert_called_once_with()
        self.assertEqual(service.mock_calls, [])
