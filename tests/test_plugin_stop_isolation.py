"""Plugin cleanup errors must not prevent emergency cancellation; no GUI."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.execution.interval_plugin import IntervalConditionPlugin
from macroflow.services.interval_plugins import IntervalPluginService
from macroflow.ui.app.execution import ExecutionMixin
from macroflow.ui.app.recovery import RecoveryMixin
from macroflow.ui.qt.context import AppContext


class PluginStopIsolationTests(unittest.TestCase):
    def tk_app(self):
        app = SimpleNamespace(
            _hotkey_pressed=set(), _emergency_stop_lock=threading.Lock(),
            _cancel_workflow_recovery=Mock(), workflow_stop=threading.Event(),
            player=Mock(), _stop_hotkey_script=Mock(), _log=Mock(), stop_all=Mock(),
            recorder=SimpleNamespace(running=False), worker=None,
        )
        app._ui = lambda callback, *args: callback(*args)
        for name in ('_refresh_execution_pause_controls', '_clear_global_detect_cooldowns',
                     '_clear_global_guards', '_leave_focus_mode', '_finish_execution_visibility',
                     '_set_status', '_sound'):
            setattr(app, name, Mock())
        return app

    def test_hook_cancels_before_plugins_and_continues_after_each_failure(self):
        app = self.tk_app()
        attempted = []
        stopped_before_cleanup = []

        def fail(name):
            attempted.append(name)
            stopped_before_cleanup.append((app.workflow_stop.is_set(),
                                           app.player.stop.call_count,
                                           app._cancel_workflow_recovery.call_count))
            raise RuntimeError(name)

        app._adventure_room_plugin = SimpleNamespace(stop_without_return=lambda: fail('adventure'))
        app._warehouse_plugin = SimpleNamespace(stop=lambda: fail('warehouse'))
        remaining = IntervalConditionPlugin()
        remaining.configure({'enabled': True})
        self.assertTrue(remaining.armed)
        previous_generation = remaining.generation
        app._interval_plugins = {
            'broken': SimpleNamespace(disable=lambda: fail('interval')),
            'remaining': remaining,
        }
        RecoveryMixin._emergency_stop_from_hook(app)
        self.assertEqual(attempted, ['adventure', 'warehouse', 'interval'])
        self.assertEqual(stopped_before_cleanup, [(True, 1, 1)] * 3)
        self.assertFalse(remaining.armed)
        self.assertGreater(remaining.generation, previous_generation)
        app._stop_hotkey_script.assert_called_once_with()
        app.stop_all.assert_called_once_with()
        self.assertEqual(app._log.call_count, 3)
        for name in attempted:
            self.assertTrue(any(name in call.args[0] for call in app._log.call_args_list))

    def test_manual_stop_still_unlocks_after_plugin_failure(self):
        app = self.tk_app()
        stopped_before_cleanup = []

        def fail():
            stopped_before_cleanup.append((app.workflow_stop.is_set(), app.player.stop.call_count))
            raise RuntimeError('adventure stop failed')

        app._adventure_room_plugin = SimpleNamespace(stop_without_return=fail)
        app._warehouse_plugin = SimpleNamespace(stop=Mock())
        ExecutionMixin.stop_all(app)
        self.assertEqual(stopped_before_cleanup, [(True, 1)])
        app._warehouse_plugin.stop.assert_called_once_with()
        app._leave_focus_mode.assert_called_once_with()
        app._finish_execution_visibility.assert_called_once_with()
        self.assertFalse(app.workflow_restart_requested)

    def test_qt_stops_playback_before_failing_interval_notification(self):
        context = SimpleNamespace(
            recovery=Mock(), playback=Mock(), playbackEvent=Mock(),
            warehouse_service=Mock(), reward_service=Mock(), adventure_plugin=Mock(),
            _append_log=Mock(),
        )
        stopped_before_cleanup = []

        def state_changed():
            stopped_before_cleanup.append((context.playback.stop.call_count,
                                           context.recovery.cancel.call_count))
            raise RuntimeError('interval state receiver deleted')

        # Use the real disarm path: plugin state changes before the UI callback fails.
        context.interval_plugins = IntervalPluginService(
            {'interval_condition_plugins': [{'id': 'active', 'name': '已武装', 'enabled': True}]},
            save_settings=Mock(), recognize=Mock(), perform=Mock(), busy=lambda: False,
            on_state=state_changed,
        )
        self.assertEqual(len(context.interval_plugins._plugins), 1)
        plugin = context.interval_plugins._plugins[0]
        self.assertTrue(plugin.armed)
        AppContext.stop(context)
        self.assertFalse(plugin.armed)
        self.assertEqual(stopped_before_cleanup, [(1, 1)])
        context.warehouse_service.stop.assert_called_once_with()
        context.reward_service.stop_loop.assert_called_once_with()
        context.adventure_plugin.stop.assert_called_once_with()
        context._append_log.assert_called_once()
        self.assertIn('interval state receiver deleted', context._append_log.call_args.args[0])
        self.assertEqual(context._pending_workflow_restart, 0)

    def test_qt_attempts_every_plugin_even_when_failure_logging_is_unavailable(self):
        for failed in ('warehouse', 'rewards', 'adventure'):
            for broken_log in (False, True):
                with self.subTest(failed=failed, broken_log=broken_log):
                    context = SimpleNamespace(
                        recovery=Mock(), playback=Mock(), playbackEvent=Mock(),
                        interval_plugins=Mock(), warehouse_service=Mock(),
                        reward_service=Mock(), adventure_plugin=Mock(),
                        _append_log=Mock(side_effect=RuntimeError('log receiver deleted')
                                         if broken_log else None),
                    )
                    stops = {'warehouse': context.warehouse_service.stop,
                             'rewards': context.reward_service.stop_loop,
                             'adventure': context.adventure_plugin.stop}
                    stops[failed].side_effect = RuntimeError(f'{failed} stop failed')
                    AppContext.stop(context)
                    context.playback.stop.assert_called_once_with()
                    context.interval_plugins.disarm_all.assert_called_once_with()
                    for stop in stops.values():
                        stop.assert_called_once_with()
                    context._append_log.assert_called_once()


if __name__ == '__main__':
    unittest.main()
