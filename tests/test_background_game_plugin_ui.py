"""Background plugin lifecycle and workflow integration without real Tk."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.workflow_plugins import BACKGROUND_GAME_PLUGINS
from macroflow.ui.app import background_game_plugin as ui, plugins_page
from macroflow.ui.app.main import MacroFlowApp
from macroflow.ui.app.workflow import WorkflowMixin
from macroflow.ui.dialogs.helpers import workflow_step_label


class BackgroundGamePluginUITests(unittest.TestCase):
    def app(self):
        return SimpleNamespace(workflow_stop=threading.Event(), worker=None, recorder=None,
            player=Mock(stop_event=threading.Event(), running=False, paused=False),
            _guard_wait=Mock(return_value=True), _log=Mock(), _notify=Mock(),
            _ui=lambda fn, *args: fn(*args))

    def test_cards_expose_both_operations_with_distinct_callbacks(self):
        page = object.__new__(plugins_page.PluginsPage)
        page.app, page.plugins, page.cards, page.grid_body = Mock(), {}, [], Mock()
        page.relayout, page.refresh_cards, page.open_background_game = Mock(), Mock(), Mock()
        with patch.object(plugins_page, 'discover_plugins', return_value=[]), \
                patch.object(plugins_page, 'PluginCard') as card:
            page.rebuild_cards()
        for kind, (title, _) in BACKGROUND_GAME_PLUGINS.items():
            call = next(c for c in card.call_args_list if c.args[1] == title)
            call.kwargs['run']()
            page.open_background_game.assert_called_with(kind)

    def test_running_task_or_adventure_prevents_a_second_start(self):
        for mode in ('worker', 'player', 'adventure', 'recorder', 'hotkey'):
            with self.subTest(mode=mode):
                app = self.app()
                if mode == 'worker':
                    app.worker = Mock(is_alive=Mock(return_value=True))
                elif mode == 'player':
                    app.player.running = True
                elif mode == 'adventure':
                    app._adventure_room_plugin = Mock(snapshot=Mock(return_value={'running': True}))
                elif mode == 'recorder':
                    app.recorder = SimpleNamespace(running=True)
                else:
                    app._hotkey_script_running = True
                with patch.object(ui.threading, 'Thread') as thread:
                    with self.assertRaises(RuntimeError):
                        ui.start_background_game(app, 'king_scuffle_afk')
                thread.assert_not_called()

    def test_standalone_rearms_stop_flags_and_uses_existing_worker(self):
        app = self.app()
        app.execution_focus_requested = True
        app.workflow_stop.set()
        app.player.stop_event.set()
        with patch.object(ui.threading, 'Thread') as thread:
            ui.start_background_game(app, 'king_scuffle_afk')
        self.assertIs(app.worker, thread.return_value)
        self.assertFalse(app.workflow_stop.is_set())
        self.assertFalse(app.player.stop_event.is_set())
        self.assertFalse(app.execution_focus_requested)
        thread.return_value.start.assert_called_once_with()

    def test_standalone_can_pause_and_resume_after_previous_focus_execution(self):
        from macroflow.ui.app.execution import ExecutionMixin
        app = self.app()
        app.execution_focus_requested = True
        app._focus_state_lock = threading.RLock()
        app.input_guard = Mock(active=False)
        app.input_guard.set_paused.return_value = False
        for name in ('_pause_workflow_plugins', '_set_status', '_append_mini_step',
                     '_refresh_execution_pause_controls'):
            setattr(app, name, Mock())
        app.player.pause.side_effect = lambda: setattr(app.player, 'paused', True)
        app.player.resume.side_effect = lambda: setattr(app.player, 'paused', False)
        with patch.object(ui.threading, 'Thread'):
            ui.start_background_game(app, 'king_scuffle_afk')
        ExecutionMixin.toggle_execution_pause(app)
        self.assertTrue(app.player.paused)
        ExecutionMixin.toggle_execution_pause(app)
        self.assertFalse(app.player.paused)
        app.input_guard.set_paused.assert_not_called()

    def test_progress_and_failure_are_visible_in_the_card_state(self):
        app = self.app()
        with patch.object(ui, 'run_background_game_action',
                          side_effect=lambda kind, **kw: kw['progress']('服务器确认')):
            ui.run_background_game_workflow(app, 'king_scuffle_afk')
        self.assertEqual(ui.task_state(app, 'king_scuffle_afk'),
                         {'running': False, 'status': '服务器确认'})
        with patch.object(ui, 'run_background_game_action', side_effect=RuntimeError('测试失败')):
            with self.assertRaises(RuntimeError):
                ui.run_background_game_workflow(app, 'king_scuffle_afk')
        self.assertIn('测试失败', ui.task_state(app, 'king_scuffle_afk')['status'])
        self.assertFalse(ui.task_state(app, 'king_scuffle_afk')['running'])

    def test_f12_cancellation_is_not_reported_as_a_failure(self):
        app = self.app()
        def cancel(*args, **kwargs):
            app.player.stop_event.set()
            raise RuntimeError('stopped while waiting')
        with patch.object(ui, 'run_background_game_action', side_effect=cancel):
            ui.run_background_game_workflow(app, 'king_scuffle_afk')
        self.assertEqual(ui.task_state(app, 'king_scuffle_afk')['status'], '已停止')

    def test_adding_a_step_does_not_run_game_actions(self):
        dialog = object.__new__(ui.BackgroundGameDialog)
        dialog.app, dialog.kind, dialog.destroy = Mock(), 'king_scuffle_afk', Mock()
        with patch.object(ui, 'start_background_game') as start:
            dialog.add_step()
        dialog.app.add_background_game_workflow_step.assert_called_once_with('king_scuffle_afk')
        start.assert_not_called()
        dialog.destroy.assert_called_once_with()

    def test_finite_workflow_steps_run_in_order_and_continue_without_input_playback(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._focus_state_lock = threading.RLock()
        app.workflow_stop = threading.Event()
        app.player = Mock(stop_event=threading.Event())
        for name in ('_enter_focus_mode', '_set_status', '_set_execution_progress', '_append_mini_step',
                     '_log', '_sound', '_handle_worker_error', '_finish_execution_visibility',
                     '_consume_workflow_repeat_from_worker'):
            setattr(app, name, Mock())
        app._ui = lambda callback, *args: callback(*args)
        steps = []
        for kind in BACKGROUND_GAME_PLUGINS:
            step = WorkflowMixin._new_adventure_workflow_step({})
            step['plugin'] = kind
            steps.append(step)
            self.assertIn(BACKGROUND_GAME_PLUGINS[kind][0], workflow_step_label(step))
        steps.append(WorkflowMixin._new_adventure_workflow_step({'chapters': [9]}))
        order = []
        with patch.object(ui, 'run_background_game_workflow', side_effect=lambda app, kind: order.append(kind)), \
                patch('macroflow.ui.app.adventure_plugin.run_adventure_workflow',
                      side_effect=lambda *_: order.append('rooms')):
            app._run_workflow_worker(steps, None, False)
        self.assertEqual(order, [*BACKGROUND_GAME_PLUGINS, 'rooms'])
        app._handle_worker_error.assert_not_called()
        app.player.play.assert_not_called()


if __name__ == '__main__':
    unittest.main()
