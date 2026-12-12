import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.ui.qt.context import AppContext


class HomelandPluginTests(unittest.TestCase):
    def test_recipe_start_saves_selection_and_queues_background_worker(self):
        from macroflow.ui.qt.homeland_dialog import HomelandWindow
        service = Mock()
        service.snapshot.return_value = {'running': False, 'busy': False}
        combo = Mock()
        combo.currentData.return_value = 113
        window = SimpleNamespace(service=service, recipe_combos=[combo, SimpleNamespace(currentData=lambda: None)],
                                 context=SimpleNamespace(settings={}, save_settings=Mock()),
                                 status_label=Mock(), refresh=Mock())
        HomelandWindow.start(window)
        service.start.assert_called_once_with()
        service.start_listening.assert_called_once()
        service.client.make.assert_not_called()
        service.client.claim.assert_not_called()

    def test_workflow_stop_keeps_resident_homeland_running(self):
        context = SimpleNamespace(_pending_workflow_restart=3, recovery=Mock(),
            interval_plugins=Mock(), warehouse_service=Mock(), reward_service=Mock(),
            homeland_service=Mock(), playback=Mock())
        AppContext.stop(context)
        context.homeland_service.stop.assert_not_called()

    def test_workflow_restart_keeps_resident_homeland_running(self):
        context = SimpleNamespace(warehouse_service=Mock(), reward_service=Mock(),
                                  homeland_service=Mock(), adventure_plugin=Mock())
        AppContext._reset_workflow_local_effects(context)
        context.homeland_service.stop.assert_not_called()

    def test_f12_keeps_resident_homeland_running_and_stops_execution(self):
        from macroflow.ui.qt.context import VK_F12

        context = SimpleNamespace(stop=Mock(), _stop_hotkey_script=Mock(),
            homeland_service=Mock(), recording=SimpleNamespace(running=True),
            stop_recording=Mock(), statusChanged=Mock(), _append_log=Mock(),
            _hotkey_pressed=set())
        context.emergency_stop = lambda: AppContext.emergency_stop(context)
        AppContext._on_hotkey_pressed(context, VK_F12)
        context.homeland_service.stop.assert_not_called()
        context.stop.assert_called_once_with(stop_rift_dispatch=True)
        context._stop_hotkey_script.assert_called_once_with()
        context.stop_recording.assert_called_once_with(discard_recent=False)
        context.statusChanged.emit.assert_called_once_with('已发送停止指令')

    def test_f12_stops_standalone_adventure_and_returns_to_hall(self):
        context = SimpleNamespace(_pending_workflow_restart=0, recovery=Mock(),
            interval_plugins=Mock(), warehouse_service=Mock(), reward_service=Mock(),
            homeland_service=Mock(), playback=Mock(), adventure_plugin=Mock())
        AppContext.stop(context)
        context.adventure_plugin.stop.assert_called_once_with()
        context.adventure_plugin.stop_without_return.assert_not_called()

    def test_close_panel_does_not_stop_background_loop(self):
        from macroflow.ui.qt.homeland_dialog import HomelandWindow
        window = Mock()
        window.context.homeland_window = window
        HomelandWindow.dispose_panel(window)
        self.assertIsNone(window.context.homeland_window)
        window.service.stop.assert_not_called()
        window.service.close.assert_not_called()

    def test_recipe_label_distinguishes_same_named_material_variants(self):
        from macroflow.ui.qt.homeland_dialog import recipe_label
        row = {'id': 113, 'name': '穿梭机制造礼包 * 2', 'unlocked': True,
               'materials': [{'name': '资质宝石Lv.2.英雄', 'amount': 1}, {'name': '银币', 'amount': 300000}]}
        label = recipe_label(row)
        self.assertIn('#113', label)
        self.assertIn('银币 × 300000', label)

    def test_selecting_recipe_starts_claim_and_continue_without_start_button(self):
        from macroflow.ui.qt.homeland_dialog import HomelandWindow
        from macroflow.execution.homeland import HomelandClient
        from macroflow.services.homeland import HomelandService
        from tests.test_homeland_crafting import Clock, Lobby
        from unittest.mock import patch
        clock = Clock()
        client = HomelandClient(clock=clock, timeout=.02)
        lobby = Lobby(client, clock)
        saved = {}
        service = HomelandService(client=client, clock=clock, persist_state=saved.update)
        self.addCleanup(service.close)
        lobby.cooldowns[113] = {'tid': 113, 'dateline': lobby.server_time() - 3660000}
        lobby.making = [113]
        window = SimpleNamespace(service=service,
            recipe_combos=[SimpleNamespace(currentData=lambda: 112), SimpleNamespace(currentData=lambda: None)],
            context=SimpleNamespace(settings={}, save_settings=Mock()),
            status_label=Mock(), refresh=lambda: None)
        window.start = lambda: HomelandWindow.start(window)
        with patch.object(service, 'start_listening'):
            HomelandWindow.save_selection(window, 1)
        service.tick()
        self.assertEqual([row[:2] for row in lobby.mutations()], [
            ('onGameCoolDownCompleted', [113]), ('makeHomelandFormula', [112])])
        HomelandWindow.save_selection(window, 1)
        self.assertTrue(service.running)
        self.assertEqual(saved['recipe_ids'], [112])

    def test_window_declares_independent_recipes_and_history_without_start_button(self):
        import ast
        import inspect
        from macroflow.ui.qt.homeland_dialog import HomelandWindow
        source = inspect.getsource(HomelandWindow)
        tree = ast.parse(source)
        attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        self.assertIn('recipe_combos', attrs)
        self.assertIn('history_table', attrs)
        self.assertIn('locked_combo', attrs)
        self.assertNotIn('start_button', attrs)
        self.assertIn('for slot in range(1, 3)', source)

    def test_unknown_busy_window_keeps_controls_enabled_and_explains_deferred_recipe(self):
        from macroflow.ui.qt.homeland_dialog import HomelandWindow
        service = Mock()
        service.snapshot.return_value = {
            'unknown': True, 'running': False, 'busy': True, 'recipes': [],
            'selected_recipe_ids': [None, 112], 'chest': {}, 'status': '上次操作结果不明',
            'history': [],
            'workbench': [{'slot': 2, 'recipe_id': 113, 'name': '旧配方',
                          'phase': 'stopped', 'status': '', 'started_at': None,
                          'ready_at': None, 'next_action_in': None,
                          'cycles': 0, 'last_claimed_at': None}],
        }
        window = SimpleNamespace(service=service, _recipe_states=((), frozenset(), (None, 112)),
            recipe_combos=[Mock(), Mock()], summary_labels=[Mock(), Mock()],
            chest_panel=Mock(), pause_button=Mock(), refresh_button=Mock(),
            status_label=Mock(), workbench_status_cards=[Mock(), Mock()],
            history_table=Mock(), _update_run_indicator=Mock())
        window.recipe_combos[0].currentData.return_value = None
        window.recipe_combos[1].currentData.return_value = 112
        HomelandWindow.refresh(window)
        self.assertTrue(all(combo.setEnabled.call_args.args == (True,) for combo in window.recipe_combos))
        window.pause_button.setEnabled.assert_called_with(True)
        window.pause_button.setText.assert_called_with('恢复制作')
        summary = window.summary_labels[1].setText.call_args.args[0]
        self.assertIn('已保存', summary)
        self.assertIn('领取', summary)

        service.snapshot.return_value['persistence_error'] = '荣光号状态保存失败：磁盘不可写'
        HomelandWindow.refresh(window)
        failed_summary = window.summary_labels[1].setText.call_args.args[0]
        self.assertIn('保存失败', failed_summary)
        self.assertNotIn('已保存', failed_summary)

    def test_shutdown_closes_service(self):
        service = Mock()
        context = SimpleNamespace(homeland_service=service, homeland_window=object(), _append_log=Mock())
        AppContext.close_homeland(context)
        service.close.assert_called_once()
        self.assertIsNone(context.homeland_service)
        self.assertIsNone(context.homeland_window)


if __name__ == '__main__':
    unittest.main()
