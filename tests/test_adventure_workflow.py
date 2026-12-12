import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.ui.app.workflow import WorkflowMixin
from macroflow.ui.app.runtime.workflow import RuntimeWorkflowMixin
from macroflow.ui.app.adventure_plugin import run_adventure_workflow
from macroflow.ui.dialogs.helpers import workflow_step_label


class AdventureWorkflowTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from macroflow.execution.adventure_plugin import save_selection
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patcher = patch('macroflow.execution.adventure_plugin.selection_path',
                        return_value=Path(temporary.name) / 'adventure.json')
        patcher.start()
        self.addCleanup(patcher.stop)
        save_selection([9, 10], [9])

    def test_step_is_serializable_and_is_not_a_global_guard(self):
        settings = {'chapters': [9, 10], 'server_id': 1}
        step = WorkflowMixin._new_adventure_workflow_step(settings)
        settings['chapters'].append(11)
        restored = Workflow.from_dict(Workflow(steps=[step]).to_dict()).steps[0]
        self.assertNotIn('config', restored)
        self.assertEqual(restored['kind'], 'plugin')
        self.assertEqual(restored['plugin'], 'adventure_rooms')
        self.assertIn('冒险自动进房', workflow_step_label(restored))
        self.assertIn('冒险自动进房', RuntimeWorkflowMixin._workflow_step_name(None, restored))

    def app(self):
        return SimpleNamespace(workflow_stop=threading.Event(), player=Mock(stop_event=threading.Event()),
                               _ui=Mock(), _set_execution_progress=Mock(), _workflow_heartbeat=Mock(),
                               _evaluate_global_guards=Mock(return_value=None))

    def test_stop_before_execution_never_starts_the_plugin(self):
        app = self.app()
        app.workflow_stop.set()
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin') as get:
            run_adventure_workflow(app, {'chapters': [9]})
        get.assert_not_called()

    def test_workflow_waits_until_stop_and_then_stops_the_plugin(self):
        app, plugin = self.app(), Mock()
        observed = []
        def snapshot():
            observed.append(1)
            app.workflow_stop.set()
            return {'running': True, 'status': 'Unity 战斗中'}
        plugin.snapshot.side_effect = snapshot
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin', return_value=plugin):
            run_adventure_workflow(app, {'chapters': [9], 'server_id': 1})
        self.assertEqual(observed, [1])
        plugin.start.assert_called_once_with(chapters=[9], stay_minutes=7, min_peer_level=60,
                                             peer_level_enabled=True, peer_vip_enabled=True, min_peer_vip=7,
                                             room_only=True, auto_restart=False,
                                             stall_seconds=20, server_id=1,
                                             private_desktop=False, hide_after_battle=False)
        plugin.stop.assert_called_once()
        app._workflow_heartbeat.assert_called()
        app._evaluate_global_guards.assert_called_once_with()

    def test_progress_text_reports_the_loaded_room_count(self):
        app, plugin = self.app(), Mock()
        calls = []

        def snapshot():
            calls.append(1)
            if len(calls) == 2:
                app.workflow_stop.set()
            return {'running': True, 'status': '暂无有次数且符合条件的房间，等待更新', 'room_count': 6}

        plugin.snapshot.side_effect = snapshot
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin', return_value=plugin):
            run_adventure_workflow(app, {'chapters': [9]})
        texts = [str(item.args[1]) for item in app._ui.call_args_list if len(item.args) > 1]
        self.assertTrue(any('已加载 6 个房间' in text for text in texts), texts)

    def test_plugin_failure_fails_workflow_instead_of_advancing(self):
        app, plugin = self.app(), Mock()
        plugin.snapshot.return_value = {'running': False, 'status': '实际选择了 Flash', 'room_count': 4}
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin', return_value=plugin), \
                self.assertRaisesRegex(RuntimeError, 'Flash') as raised:
            run_adventure_workflow(app, {'chapters': [9]})
        self.assertIn('已加载 4 个房间', str(raised.exception))
        plugin.stop.assert_called_once()

    def test_start_conflict_does_not_stop_an_unrelated_running_session(self):
        app, plugin = self.app(), Mock()
        plugin.start.side_effect = RuntimeError('已运行')
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin', return_value=plugin), \
                self.assertRaisesRegex(RuntimeError, '已运行'):
            run_adventure_workflow(app, {'chapters': [9]})
        plugin.stop.assert_not_called()

    def test_f12_racing_with_plugin_snapshot_is_a_stop_not_a_failure(self):
        app, plugin = self.app(), Mock()
        def stopped():
            app.workflow_stop.set()
            return {'running': False, 'status': '已停止'}
        plugin.snapshot.side_effect = stopped
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin', return_value=plugin):
            run_adventure_workflow(app, {'chapters': [9]})
        plugin.stop.assert_called_once()

    def test_guard_jump_request_stops_the_adventure_step(self):
        from macroflow.execution.player import AdvanceToNextWorkflowStep
        app, plugin = self.app(), Mock()
        plugin.snapshot.return_value = {'running': True, 'status': 'Unity 战斗中'}
        app._evaluate_global_guards.return_value = {'kind': 'guard'}
        app.player.handle_guard_hit.side_effect = AdvanceToNextWorkflowStep()
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin', return_value=plugin), \
                self.assertRaisesRegex(RuntimeError, '无法跳转') as raised:
            run_adventure_workflow(app, {'chapters': [9]})
        self.assertIn('AdvanceToNextWorkflowStep', str(raised.exception))
        plugin.stop.assert_called_once()

    def test_insert_uses_the_selected_workflow_position_and_cancel_does_nothing(self):
        app = SimpleNamespace(root=Mock(), _workflow_insert_target_index=Mock(return_value=2),
                              _insert_workflow_task_at=Mock(), _set_status=Mock(),
                              _new_adventure_workflow_step=WorkflowMixin._new_adventure_workflow_step)
        config = {'chapters': [9], 'server_id': 1}
        with patch('macroflow.ui.app.adventure_plugin.AdventureRoomDialog') as dialog:
            dialog.return_value.show.return_value = config
            WorkflowMixin.add_adventure_workflow_step(app)
            step, index = app._insert_workflow_task_at.call_args.args
            self.assertEqual(index, 2)
            self.assertEqual(step['config'], config)
            app._insert_workflow_task_at.reset_mock()
            dialog.return_value.show.return_value = None
            WorkflowMixin.add_adventure_workflow_step(app)
        app._insert_workflow_task_at.assert_not_called()

    def test_workflow_plugin_picker_routes_selection_and_cancel(self):
        app = SimpleNamespace(root=Mock(), add_adventure_workflow_step=Mock(), add_game_server_workflow_step=Mock(),
                              _add_process_absence_plugin=Mock())
        with patch('macroflow.ui.app.workflow.WorkflowPluginPickerDialog') as dialog:
            for selected in ('adventure_rooms', 'game_server', 'process_absence_restart', None):
                with self.subTest(selected=selected):
                    app.add_adventure_workflow_step.reset_mock()
                    app._add_process_absence_plugin.reset_mock()
                    app.add_game_server_workflow_step.reset_mock()
                    dialog.return_value.show.return_value = selected
                    WorkflowMixin.add_workflow_plugin(app)
                    self.assertEqual(app.add_adventure_workflow_step.call_count,
                                     int(selected == 'adventure_rooms'))
                    self.assertEqual(app._add_process_absence_plugin.call_count,
                                     int(selected == 'process_absence_restart'))
                    self.assertEqual(app.add_game_server_workflow_step.call_count,
                                     int(selected == 'game_server'))

    def test_real_workflow_dispatch_reaches_plugin_without_running_the_next_script(self):
        from macroflow.ui.app.main import MacroFlowApp
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._focus_state_lock = threading.RLock()
        app.workflow_stop = threading.Event()
        app.player = Mock(stop_event=threading.Event())
        for name in ('_enter_focus_mode', '_set_status', '_set_execution_progress', '_append_mini_step',
                     '_log', '_sound', '_handle_worker_error', '_finish_execution_visibility'):
            setattr(app, name, Mock())
        app._ui = lambda callback, *args: callback(*args)
        step = WorkflowMixin._new_adventure_workflow_step({'chapters': [9]})
        with patch('macroflow.ui.app.adventure_plugin.run_adventure_workflow') as run:
            app._run_workflow_worker([step, {'script': 'must-not-run.json', 'repeats': 1}], None, False)
        run.assert_called_once_with(app, {'chapters': [9]})
        app.player.play.assert_not_called()
        app._handle_worker_error.assert_not_called()

    def test_exhausted_scripts_do_not_prevent_a_persistent_adventure_step(self):
        from macroflow.ui.app.main import MacroFlowApp
        for plugin_enabled in (True, False):
            with self.subTest(plugin_enabled=plugin_enabled):
                app = MacroFlowApp.__new__(MacroFlowApp)
                app._focus_state_lock = threading.RLock()
                app.workflow_stop = threading.Event()
                app.player = Mock(stop_event=threading.Event())
                for name in ('_enter_focus_mode', '_set_status', '_set_execution_progress',
                             '_append_mini_step', '_log', '_sound', '_handle_worker_error',
                             '_finish_execution_visibility'):
                    setattr(app, name, Mock())
                app._ui = lambda callback, *args: callback(*args)
                step = WorkflowMixin._new_adventure_workflow_step({'chapters': [9]})
                step.update(enabled=plugin_enabled, repeats=0)
                with patch('macroflow.ui.app.adventure_plugin.run_adventure_workflow') as run:
                    app._run_workflow_worker([
                        {'script': 'exhausted.json', 'repeats': 0}, step,
                    ], None, False)
                self.assertEqual(run.call_count, int(plugin_enabled))
                app.player.play.assert_not_called()
                app._handle_worker_error.assert_not_called()

    def test_workflow_configuration_does_not_overwrite_standalone_plugin_settings(self):
        from macroflow.ui.app.adventure_plugin import AdventureRoomDialog
        view = object.__new__(AdventureRoomDialog)
        view.for_workflow = True
        view.save_status = Mock()
        with patch('macroflow.ui.app.adventure_plugin.save_selection') as save:
            view.save()
        save.assert_not_called()

    def test_f12_workflow_stop_requests_confirmed_return_to_lobby(self):
        from macroflow.services.workflow import _run_adventure_rooms
        player = SimpleNamespace(stop_event=threading.Event(), paused=False)
        playback = SimpleNamespace(player=player)
        plugin = Mock(thread=None)
        plugin.start.side_effect = lambda **_config: player.stop_event.set()
        plugin.closed = threading.Event()
        config = {'chapters': [9], 'stay_minutes': 7, 'min_peer_level': 60,
                  'peer_level_enabled': True, 'peer_vip_enabled': True,
                  'min_peer_vip': 7, 'stall_seconds': 20, 'server_id': 1,
                  'private_desktop': False, 'hide_after_battle': False}
        with patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value=config), \
                patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin):
            _run_adventure_rooms(playback, config, Mock())
        plugin.stop.assert_called_once_with()
        plugin.stop_without_return.assert_not_called()
        plugin.close.assert_called_once_with()

    def test_companion_runs_adventure_without_a_second_desktop(self):
        from macroflow.services.workflow import _run_adventure_rooms

        playback = SimpleNamespace(paused=False)
        config = {'chapters': [9], 'stall_seconds': 20, 'server_id': 1, 'private_desktop': True}
        with (patch('macroflow.execution.workspace_instance.current_workspace', return_value=object()),
              patch('macroflow.services.workflow._wait_for_adventure_attachment'),
              patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value=config),
              patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin') as factory,
              patch('macroflow.services.workflow._run_room_plugin')):
            _run_adventure_rooms(playback, config, Mock())
        self.assertIs(factory.return_value.start.call_args.kwargs['private_desktop'], False)
        self.assertIs(config['private_desktop'], True)

    def test_companion_stops_rift_workflow_before_creating_a_second_desktop(self):
        from macroflow.execution.background_policy import NoFocusError
        from macroflow.services.workflow import _run_rift_rooms

        with (patch('macroflow.execution.workspace_instance.current_workspace', return_value=object()),
              patch('macroflow.services.workflow._wait_for_adventure_attachment') as wait,
              self.assertRaisesRegex(NoFocusError, '次元裂隙.*战斗桌面')):
            _run_rift_rooms(SimpleNamespace(), Mock())
        wait.assert_not_called()

    def test_accepting_step_settings_never_starts_the_plugin(self):
        from macroflow.ui.app.adventure_plugin import AdventureRoomDialog
        view = object.__new__(AdventureRoomDialog)
        view.tree = Mock()
        view.tree.get_children.return_value = ('10', '9')
        view.selected = {9, 10}
        for name, value in (('stay_minutes', '7'), ('min_peer_level', '60'), ('stall_seconds', '20'),
                            ('auto_restart', True), ('private_desktop', False)):
            setattr(view, name, Mock(get=Mock(return_value=value)))
        view.selected_server_id = Mock(return_value=1)
        view.plugin, view.destroy, view.status = Mock(), Mock(), Mock()
        view.accept_workflow()
        self.assertEqual(view.result['chapters'], [10, 9])
        self.assertEqual(view.result['stay_minutes'], 7)
        self.assertEqual(view.result['stall_seconds'], 20)
        from macroflow.execution.adventure_plugin import current_adventure_config
        self.assertEqual(current_adventure_config()['chapters'], [10, 9])
        view.plugin.start.assert_not_called()
        view.destroy.assert_called_once()
