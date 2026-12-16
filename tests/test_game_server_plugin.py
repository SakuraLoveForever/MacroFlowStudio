"""Background-only checks: all process launches and Tk controls are mocked."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from pathlib import Path

from macroflow.ui.app.game_server_plugin import GameServerDialog, run_game_server_workflow
from macroflow.ui.app.main import MacroFlowApp
from macroflow.ui.dialogs.helpers import workflow_step_label
from macroflow.ui.app.workflow import WorkflowMixin


class GameServerPluginTests(unittest.TestCase):
    def setUp(self):
        from tests.helpers.server_account import confirmed_account
        confirmed_account(self)

    def test_dialog_buttons_share_one_footer_and_matching_vertical_padding(self):
        from macroflow.ui.app import game_server_plugin as ui
        view = object.__new__(GameServerDialog)
        view.destroy = Mock()
        buttons = []
        def new_button(*args, **kwargs):
            widget = Mock()
            buttons.append(widget)
            return widget
        with patch.object(ui.ModalDialog, '__init__') as modal, patch.object(ui.tk, 'StringVar'), \
                patch.object(ui.ttk, 'Frame', side_effect=lambda *a, **kw: Mock()) as frame, \
                patch.object(ui.ttk, 'Label'), patch.object(ui.ttk, 'Combobox'), \
                patch.object(ui.ttk, 'Button', side_effect=new_button) as button:
            GameServerDialog.__init__(view, Mock())
        self.assertEqual(frame.call_count, 2)
        footer = frame.call_args_list[1].args[0]
        self.assertIsNot(footer, view)
        self.assertIs(button.call_args_list[0].args[0], button.call_args_list[1].args[0])
        self.assertIsNot(button.call_args_list[0].args[0], footer)
        self.assertEqual(buttons[0].pack.call_args.kwargs.get('pady', 0),
                         buttons[1].pack.call_args.kwargs.get('pady', 0))
        self.assertTrue(modal.call_args.kwargs['defer_show'])

    def app(self):
        return SimpleNamespace(workflow_stop=threading.Event(), player=Mock(stop_event=threading.Event(),
                               _total_pause_seconds=0., _guard_handling_seconds=0.,
                               _pause_clock_snapshot=Mock(return_value=(0., 0.))),
                               _workflow_heartbeat=Mock(), _guard_wait=Mock(return_value=True),
                               _ui=lambda fn, *args: fn(*args), _log=Mock(), _set_execution_progress=Mock())

    def test_lobby_wait_limit_raises_instead_of_hanging(self):
        module = 'macroflow.execution.game_server.'
        app = self.app()
        directory = Path('E:/game')
        instance = Mock(directory=directory, client_entry=directory / 'MicroClient64' / 'MicroClient.exe')
        with patch(module + 'AdventureRecovery', return_value=instance), \
                patch(module + 'AdventureLoginCache'), \
                patch('psutil.process_iter', return_value=[]), \
                patch(module + 'launch_on_user_desktop', return_value=None), \
                patch(module + 'LOBBY_WAIT_LIMIT_SECONDS', 0):
            app._guard_wait.side_effect = lambda seconds, **kwargs: True
            with self.assertRaises(Exception) as caught:
                run_game_server_workflow(app, {'server_id': 12})
        self.assertIn('超时', str(caught.exception))

    def test_server_choice_is_saved_as_an_id(self):
        view = object.__new__(GameServerDialog)
        view.server, view.destroy = Mock(get=Mock(return_value='双线二区')), Mock()
        view.accept()
        self.assertEqual(view.result, {'server_id': 12})

    def test_official_background_entry_waits_for_lobby_confirmation(self):
        app = self.app()
        module = 'macroflow.execution.game_server.'
        directory = Path('E:/game')
        instance = Mock(directory=directory, client_entry=directory / 'MicroClient64' / 'MicroClient.exe')
        with patch(module + 'AdventureRecovery', return_value=instance), \
                patch(module + 'AdventureLoginCache'), \
                patch('psutil.process_iter', return_value=[]), \
                patch(module + 'launch_on_user_desktop', return_value=None) as launch:
            app._guard_wait.side_effect = lambda seconds, **kwargs: seconds == 0
            run_game_server_workflow(app, {'server_id': 12})
        self.assertEqual(launch.call_args.args[0][1], 'https://my.4399.com/yxssjj/wd?atonce=12')
        self.assertNotIn('desktop', launch.call_args.kwargs)
        self.assertGreater(app._guard_wait.call_args.args[0], 0)
        self.assertTrue(all(not call.kwargs for call in app._guard_wait.call_args_list))
        self.assertFalse(any('继续工作流' in call.args[0] for call in app._log.call_args_list))

    def test_existing_lobby_requires_the_selected_server_before_advancing(self):
        module = 'macroflow.execution.game_server.'
        directory = Path('E:/game')
        client_path = directory / 'MicroClient64' / 'MicroClient.exe'
        client = Mock(pid=122, **{'name.return_value': 'MicroClient.exe', 'is_running.return_value': True,
                                  'ppid.return_value': 8, 'cmdline.return_value': [str(client_path)],
                                  'create_time.return_value': 1000, 'exe.return_value': str(client_path),
                                  'children.return_value': [], 'parents.return_value': []})
        lobby = Mock(pid=123, **{'name.return_value': 'AirLobbyPreloader.exe', 'is_running.return_value': True,
                                 'exe.return_value': str(directory / 'Lobby' / 'AirLobbyPreloader.exe'),
                                 'create_time.return_value': 1001})
        for actual in (12, 1, None):
            with self.subTest(actual=actual):
                app = self.app()
                app._guard_wait.side_effect = lambda seconds, **kwargs: seconds == 0
                instance = Mock(directory=directory, client_entry=client_path, desktop=None, client=client,
                                lobby=lobby, platform_supported=True, server_id=actual)
                with patch(module + 'AdventureRecovery', return_value=instance), \
                        patch(module + 'AdventureLoginCache'), \
                        patch('psutil.process_iter', return_value=[client, lobby]), \
                        patch('macroflow.execution.adventure_recovery._windows_for', return_value={}), \
                        patch(module + 'launch_on_user_desktop') as launch:
                    run_game_server_workflow(app, {'server_id': 12})
                self.assertEqual(launch.call_count, 0)
                instance.bind.assert_called_once_with(lobby.pid, publish=False, require_native_server=True)
                self.assertEqual(any('继续工作流' in call.args[0] for call in app._log.call_args_list), actual == 12)

    def test_f12_before_start_does_not_launch_or_inspect_processes(self):
        app = self.app()
        app.workflow_stop.set()
        with patch('psutil.process_iter') as processes:
            run_game_server_workflow(app, {'server_id': 1})
        processes.assert_not_called()

    def test_invalid_server_is_rejected_before_launch(self):
        with patch('macroflow.execution.game_server.launch_on_user_desktop') as launch:
            with self.assertRaises(ValueError):
                run_game_server_workflow(self.app(), {'server_id': -1})
        launch.assert_not_called()

    def test_cancellation_during_configuration_does_not_launch(self):
        app = self.app()
        module = 'macroflow.execution.game_server.'
        with patch(module + 'AdventureRecovery') as recovery, \
                patch(module + 'AdventureLoginCache'), \
                patch('psutil.process_iter', return_value=[]), \
                patch(module + 'launch_on_user_desktop') as launch:
            recovery.return_value.configure.side_effect = lambda *_: app.workflow_stop.set()
            run_game_server_workflow(app, {'server_id': 1})
        launch.assert_not_called()

    def test_server_step_continues_into_adventure_without_playing_a_script(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._focus_state_lock = threading.RLock()
        app.workflow_stop = threading.Event()
        app.player = Mock(stop_event=threading.Event())
        for name in ('_enter_focus_mode', '_set_status', '_set_execution_progress', '_append_mini_step',
                     '_log', '_sound', '_handle_worker_error', '_finish_execution_visibility',
                     '_consume_workflow_repeat_from_worker'):
            setattr(app, name, Mock())
        app._ui = lambda callback, *args: callback(*args)
        server = WorkflowMixin._new_adventure_workflow_step({'server_id': 12})
        server['plugin'] = 'game_server'
        adventure = WorkflowMixin._new_adventure_workflow_step({'chapters': [9]})
        order = []
        with patch('macroflow.ui.app.game_server_plugin.run_game_server_workflow', side_effect=lambda *_: order.append('server')), \
                patch('macroflow.ui.app.adventure_plugin.run_adventure_workflow', side_effect=lambda *_: order.append('rooms')):
            app._run_workflow_worker([server, adventure], None, False)
        self.assertEqual(order, ['server', 'rooms'])
        self.assertIn('双线二区', workflow_step_label(server))
        app._handle_worker_error.assert_not_called()
        app.player.play.assert_not_called()
