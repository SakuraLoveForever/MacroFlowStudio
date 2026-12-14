"""Plugin settings are shared references, never workflow parameter snapshots."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services import plugin_settings
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_plugin_step, run_workflow
from macroflow.core.models import Workflow
from macroflow.ui.qt.workflow_editor import new_plugin_step, WorkflowStepDialog


class SharedPluginSettingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.object(plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder.name) / 'plugins.json')
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_blocking_and_timeout_round_trip_and_forward_to_workflow(self):
        for blocking in (True, False):
            with self.subTest(blocking=blocking):
                config = {'wait_timeout_seconds': 37, 'block_until_success': blocking,
                          'entry_wait_enabled': False, 'entry_wait_seconds': 3}
                plugin_settings.save_plugin_settings('lobby_popup_cleanup', config)
                expected = dict(config, wait_timeout_seconds=120, block_until_success=True)
                self.assertEqual(plugin_settings.get_plugin_settings('lobby_popup_cleanup'), expected)
                with patch('macroflow.services.workflow.run_background_game_action') as run:
                    _run_plugin_step(PlaybackService(), {'plugin': 'lobby_popup_cleanup'}, None, 0)
                self.assertIs(run.call_args.kwargs['block_until_success'], True)
                self.assertEqual(run.call_args.kwargs['wait_timeout_seconds'], 120)

    def test_blocking_workflow_summary_does_not_claim_timeout_skip(self):
        dialog = SimpleNamespace(plugin_combo=Mock(), plugin_hint=Mock())
        dialog.plugin_combo.currentData.return_value = 'lobby_popup_cleanup'
        plugin_settings.save_plugin_settings('lobby_popup_cleanup', {
            'wait_timeout_seconds': 37, 'block_until_success': True})
        WorkflowStepDialog._plugin_changed(dialog)
        text = dialog.plugin_hint.setText.call_args.args[0]
        self.assertIn('最多 120 秒', text)
        self.assertIn('超时报告失败', text)
        self.assertNotIn('超时未检测到则跳过', text)

    def test_existing_steps_read_updated_plugin_settings_and_ignore_snapshots(self):
        step = {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup',
                'config': {'wait_until_success': False, 'wait_timeout_seconds': 1}}
        playback = PlaybackService()
        for seconds in (35, 120):
            plugin_settings.save_plugin_settings('lobby_popup_cleanup', {
                'wait_until_success': True, 'wait_timeout_seconds': seconds,
            })
            with patch('macroflow.services.workflow.run_background_game_action') as run:
                _run_plugin_step(playback, step, None, 0)
            self.assertEqual(run.call_args.kwargs['wait_timeout_seconds'], 120)

    def test_plugin_starts_without_the_obsolete_shared_or_workflow_delay(self):
        plugin_settings.save_plugin_settings('lobby_popup_cleanup', {'before_ms': 5000})
        workflow = Workflow(steps=[{'kind': 'plugin', 'plugin': 'lobby_popup_cleanup',
                                    'before_ms': 99000}])
        with patch('macroflow.services.workflow._wait_active') as wait, \
                patch('macroflow.services.workflow._run_plugin_step'):
            run_workflow(PlaybackService(), workflow, include_global_modules=False)
        self.assertTrue(all(call.args[1] == 0 for call in wait.call_args_list))

    def test_saving_one_plugin_does_not_replace_another(self):
        plugin_settings.save_plugin_settings('lobby_popup_cleanup', {'wait_timeout_seconds': 45})
        plugin_settings.save_plugin_settings('game_server', {'server_id': 12})
        self.assertEqual(plugin_settings.get_plugin_settings('lobby_popup_cleanup')['wait_timeout_seconds'], 120)
        self.assertEqual(plugin_settings.get_plugin_settings('game_server')['server_id'], 12)

    def test_server_selection_does_not_save_login_wait_parameters(self):
        saved = plugin_settings.save_plugin_settings('game_server', {
            'server_id': 12, 'before_ms': 2000,
            'wait_until_success': True, 'wait_timeout_seconds': 180,
        })
        self.assertEqual(saved, {'server_id': 12})
        self.assertEqual(plugin_settings.get_plugin_settings('game_server'), saved)

    def test_server_step_description_does_not_require_login_wait_parameters(self):
        dialog = SimpleNamespace(plugin_combo=Mock(), plugin_hint=Mock())
        dialog.plugin_combo.currentData.return_value = 'game_server'
        plugin_settings.save_plugin_settings('game_server', {'server_id': 12})
        WorkflowStepDialog._plugin_changed(dialog)
        text = dialog.plugin_hint.setText.call_args.args[0]
        self.assertIn('服务器编号：12', text)
        self.assertNotIn('最长等待', text)

    def test_integer_minutes_never_shorten_process_absence_time(self):
        saved = plugin_settings.save_plugin_settings('process_absence_restart', {
            'process_name': 'Game.exe', 'duration_ms': 90000,
        })
        self.assertEqual(saved['duration_ms'], 120000)

    def test_plugin_page_save_updates_an_existing_workflow_reference(self):
        from macroflow.ui.qt.pages.plugins import PluginSettingsPanel
        dialog = SimpleNamespace(kind='lobby_popup_cleanup', saved_hint=Mock(),
                                 config=lambda: {'before_ms': 10000, 'wait_timeout_seconds': 45})
        self.assertTrue(PluginSettingsPanel._save(dialog))
        with patch('macroflow.services.workflow.run_background_game_action') as run:
            _run_plugin_step(PlaybackService(), {
                'plugin': 'lobby_popup_cleanup', 'config': {'wait_timeout_seconds': 1},
            }, None, 0)
        self.assertEqual(run.call_args.kwargs['wait_timeout_seconds'], 120)

    def test_workflow_reads_latest_settings_at_each_plugin_step(self):
        plugin_settings.save_plugin_settings('lobby_popup_cleanup', {
            'before_ms': 5000, 'wait_timeout_seconds': 20,
        })
        workflow = Workflow(steps=[
            {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup'},
            {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup'},
        ])

        def update_settings(_kind, **_options):
            plugin_settings.save_plugin_settings('lobby_popup_cleanup', {'wait_timeout_seconds': 45})

        with patch('macroflow.services.workflow.run_background_game_action', side_effect=update_settings) as run:
            run_workflow(PlaybackService(), workflow, include_global_modules=False)
        self.assertEqual([call.kwargs['wait_timeout_seconds'] for call in run.call_args_list], [120, 120])

    def test_process_monitor_reads_latest_shared_parameters(self):
        step = {'kind': 'plugin', 'plugin': 'process_absence_restart', 'step_id': 'monitor'}
        for process_name, duration_ms in (('Game.exe', 60000), ('Other.exe', 120000)):
            with self.subTest(process_name=process_name):
                plugin_settings.save_plugin_settings('process_absence_restart', {
                    'process_name': process_name, 'duration_ms': duration_ms,
                })
                guard_service = Mock()
                _run_plugin_step(PlaybackService(), step, guard_service, 0)
                guard_service.register_module.assert_called_once()
                guard = guard_service.register_module.call_args.args[1]
                self.assertEqual(guard['process_name'], process_name)
                self.assertEqual(guard['not_found_timeout_ms'], duration_ms)

    def test_failed_save_preserves_settings_and_prevents_immediate_run(self):
        from macroflow.ui.qt.pages import plugins

        saved = plugin_settings.save_plugin_settings('lobby_popup_cleanup', {
            'before_ms': 5000, 'wait_timeout_seconds': 20,
        })
        for error in (PermissionError('无法替换配置'), OSError('磁盘写入失败')):
            with self.subTest(error=type(error).__name__):
                dialog = SimpleNamespace(
                    kind='lobby_popup_cleanup', saved_hint=Mock(), page=Mock(),
                    config=lambda: {'before_ms': 10000, 'wait_timeout_seconds': 45},
                )
                dialog._save = lambda: plugins.PluginSettingsPanel._save(dialog)
                with patch.object(plugin_settings.storage.os, 'replace', side_effect=error):
                    plugins.PluginSettingsPanel._start(dialog)
                dialog.saved_hint.setText.assert_called_once_with(
                    f'参数未保存，工作流继续使用上次保存的配置。{error}')
                dialog.saved_hint.show.assert_called_once_with()
                dialog.page.run_background_game.assert_not_called()
                self.assertEqual(plugin_settings.get_plugin_settings(dialog.kind), saved)
                self.assertEqual(list(plugin_settings.PLUGIN_SETTINGS_PATH.parent.iterdir()),
                                 [plugin_settings.PLUGIN_SETTINGS_PATH])

    def test_workflow_editor_returns_a_reference_without_editable_plugin_settings(self):
        spin = Mock()
        spin.value.return_value = 1
        dialog = SimpleNamespace(
            _step={'kind': 'plugin', 'config': {'server_id': 12}, 'before_ms': 30000},
            kind_combo=Mock(), plugin_combo=Mock(), enabled_check=Mock(),
            unlimited_check=Mock(), repeats_spin=spin, interval_spin=spin,
            repeat_start_combo=Mock(),
        )
        dialog.kind_combo.currentData.return_value = 'plugin'
        dialog.plugin_combo.currentData.return_value = 'game_server'
        dialog.repeat_start_combo.currentData.return_value = ''
        result = WorkflowStepDialog.step(dialog)
        self.assertNotIn('config', result)
        self.assertNotIn('before_ms', result)
        self.assertNotIn('config', new_plugin_step())


if __name__ == '__main__':
    unittest.main()
