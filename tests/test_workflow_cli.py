import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from itertools import chain, repeat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow import cli
from macroflow.services.playback import PlaybackService


class WorkflowCliTests(unittest.TestCase):
    headless = {'execution_mini_enabled': False}

    def setUp(self):
        root = Path('.tmp/workflow-cli-tests')
        root.mkdir(parents=True, exist_ok=True)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=root))).resolve()
        self.path = self.directory / '测试 工作流.json'
        self.enterContext(patch('macroflow.core.storage.BASE_DIR', self.directory))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def save_workflow(self, delay_ms=0, *, start_resolution=None):
        self.path.write_text(json.dumps({
            'name': '命令行测试',
            'start_resolution': start_resolution or {},
            'steps': [{'action': {'type': 'delay', 'ms': delay_ms}, 'repeats': 1}],
        }), encoding='utf-8')

    def test_selected_workflow_runs_through_playback_and_saves_remaining_count(self):
        self.save_workflow()
        settings = {**self.headless, 'workflow_path': str(self.path)}
        with (patch('macroflow.core.storage.load_app_settings', return_value=settings),
              patch.dict(sys.modules, {'macroflow.ui.qt.cli_execution_mini': None}),
              self.assertNoLogs('macroflow.cli', level='WARNING'),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False)):
            result = cli.main(['workflow', 'run', '--no-globals'])
        self.assertEqual(result, 0)
        self.assertIn('命令行测试', self.stdout.getvalue())
        self.assertIn('工作流第 1/1 行', self.stdout.getvalue())
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['steps'][0]['repeats'], 0)

    def test_enabled_execution_mini_receives_playback_on_main_thread(self):
        from macroflow.core import storage

        self.save_workflow(start_resolution={'width': 1920, 'height': 1080})
        original_position = [30, 40]
        new_position = [50, 60]
        contexts = []
        shown = []
        events = []
        app_startup_state = []
        display_prepared = threading.Event()
        first_row_started = threading.Event()
        resumed_from_hud = threading.Event()
        mini = Mock()
        emit = PlaybackService._emit

        def prepare_display(*_args):
            display_prepared.set()

        def emit_from_active_worker(playback, kind, **payload):
            if kind == 'workflow_step':
                first_row_started.set()
            emit(playback, kind, **payload)
            if kind == 'workflow_step' and not resumed_from_hud.wait(timeout=5):
                raise RuntimeError('HUD did not pause and resume the active worker')

        def make_mini(context):
            self.assertIs(threading.current_thread(), threading.main_thread())
            contexts.append(context)
            self.assertEqual(context.settings['execution_mini_position'], original_position)
            self.assertTrue(context.settings['execution_mini_edge_hide'])
            return mini

        def show_for(title, status, *, workflow_id, workflow_run):
            self.assertIs(threading.current_thread(), threading.main_thread())
            shown.append((title, status, workflow_id, workflow_run))

        def update_playback(event):
            self.assertIs(threading.current_thread(), threading.main_thread())
            events.append(event)
            context = contexts[0]
            if event['kind'] == 'workflow_step':
                storage.update_app_settings(storage.load_app_settings(), {'ui_font_scale': 110})
                context.settings['execution_mini_position'] = new_position
                context.save_settings()
                self.assertTrue(context.toggle_pause())
            elif event['kind'] == 'paused' and event['paused']:
                self.assertFalse(context.toggle_pause())
                resumed_from_hud.set()

        mini.show_for.side_effect = show_for
        mini.update_playback.side_effect = update_playback
        with (patch.object(storage, 'SETTINGS_PATH', self.directory / 'app_settings.json'),
              patch.object(PlaybackService, '_emit', emit_from_active_worker),
              patch('macroflow.services.workflow._apply_resolution', side_effect=prepare_display),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch('macroflow.ui.qt.theme.apply_theme'),
              patch('macroflow.ui.qt.execution_mini.ExecutionMiniWindow', side_effect=make_mini),
              patch('macroflow.ui.qt.navigation_minimap_overlay.NavigationMinimapOverlay') as map_overlay,
              patch('PySide6.QtWidgets.QApplication') as application):
            application.instance.return_value = None

            def create_application(_args):
                self.assertIs(threading.current_thread(), threading.main_thread())
                app_startup_state.append((display_prepared.is_set(), first_row_started.is_set()))
                return application.return_value

            application.side_effect = create_application
            storage.save_app_settings({
                'execution_mini_enabled': True, 'execution_mini_edge_hide': True,
                'execution_mini_position': original_position, 'ui_font_scale': 105,
            })
            result = cli.main(['workflow', 'run', str(self.path), '--no-globals'])
            settings = storage.load_app_settings()

        self.assertEqual(app_startup_state, [(True, True)], 'Qt started before startup display work or the first row')
        self.assertEqual(len(shown), 1, 'enabled CLI workflow never showed the execution mini')
        self.assertEqual(result, 0)
        title, status, workflow_id, workflow_run = shown[0]
        self.assertEqual((title, status), ('工作流 · 命令行测试', '准备目标窗口'))
        step = next(event for event in events if event['kind'] == 'workflow_step')
        self.assertEqual((step['workflow_id'], step['workflow_run']), (workflow_id, workflow_run))
        self.assertEqual([event['paused'] for event in events if event['kind'] == 'paused'], [True, False])
        self.assertEqual(settings['execution_mini_position'], new_position)
        self.assertEqual(settings['ui_font_scale'], 110)
        application.return_value.processEvents.assert_called()
        mini.hide.assert_called_once()
        mini.shutdown.assert_called_once()
        map_overlay.assert_called_once_with(contexts[0])
        map_overlay.return_value.shutdown.assert_called_once_with()
        self.assertIn('started', [call.args[0]['kind'] for call in map_overlay.return_value.handle_event.call_args_list])
        self.assertIn('工作流第 1/1 行', self.stdout.getvalue())

    def test_execution_mini_defaults_on_and_qt_startup_failure_keeps_workflow_running(self):
        self.save_workflow()
        with (patch('macroflow.core.storage.load_app_settings', return_value={}),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch('macroflow.ui.qt.execution_mini.ExecutionMiniWindow') as mini,
              patch('PySide6.QtWidgets.QApplication', side_effect=RuntimeError('Qt unavailable')) as application,
              self.assertLogs('macroflow.ui.qt.cli_execution_mini', level='WARNING') as log):
            application.instance.return_value = None
            result = cli.main(['workflow', 'run', str(self.path), '--no-globals'])
        self.assertEqual(result, 0)
        application.assert_called_once()
        mini.assert_not_called()
        self.assertIn('Qt unavailable', log.output[0])
        self.assertIn('[结束] 工作流执行完成', self.stdout.getvalue())

    def test_enabled_execution_mini_never_starts_qt_for_failure_before_first_row(self):
        self.save_workflow()
        with (patch('macroflow.core.storage.load_app_settings', return_value={'execution_mini_enabled': True}),
              patch('macroflow.services.workflow.run_workflow', side_effect=RuntimeError('显示模式切换失败')),
              patch('macroflow.services.feishu_notifications.notify_workflow_failure') as notify,
              patch('macroflow.ui.qt.theme.apply_theme'),
              patch('macroflow.ui.qt.execution_mini.ExecutionMiniWindow') as mini,
              patch('PySide6.QtWidgets.QApplication') as application):
            application.instance.return_value = None
            result = cli.main(['workflow', 'run', str(self.path), '--no-globals'])
        self.assertEqual(result, 1)
        application.assert_not_called()
        mini.assert_not_called()
        notify.assert_not_called()
        self.assertIn('[结束] 显示模式切换失败', self.stdout.getvalue())

    def test_timeout_stops_playback_before_consuming_repetition(self):
        self.save_workflow(delay_ms=30_000)
        with (patch('macroflow.core.storage.load_app_settings', return_value=self.headless),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False)):
            result = cli.main(['workflow', 'run', str(self.path), '--no-globals', '--timeout', '0.1'])
        self.assertEqual(result, 124)
        self.assertIn('已停止', self.stdout.getvalue())
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['steps'][0]['repeats'], 1)

    def test_f12_stops_playback(self):
        self.save_workflow(delay_ms=30_000)
        with (patch('macroflow.core.storage.load_app_settings', return_value=self.headless),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=True)):
            result = cli.main(['workflow', 'run', str(self.path), '--no-globals'])
        self.assertEqual(result, 130)
        self.assertIn('已停止', self.stdout.getvalue())

    def test_ctrl_c_stops_and_drains_the_worker(self):
        self.save_workflow(delay_ms=30_000)
        original_wait = PlaybackService.wait
        interrupted = False

        def interrupt_first_wait(playback, timeout=None):
            nonlocal interrupted
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt()
            return original_wait(playback, timeout)

        with (patch('macroflow.core.storage.load_app_settings', return_value=self.headless),
              patch.object(PlaybackService, 'wait', interrupt_first_wait)):
            result = cli.main(['workflow', 'run', str(self.path), '--no-globals'])
        self.assertEqual(result, 130)
        self.assertIn('[结束] 工作流已停止', self.stdout.getvalue())

    def test_missing_workflow_fails_without_starting_playback(self):
        with (patch('macroflow.core.storage.load_app_settings', return_value=self.headless),
              patch('macroflow.services.playback.PlaybackService') as playback):
            result = cli.main(['workflow', 'run', str(self.path)])
        self.assertEqual(result, 2)
        self.assertIn(str(self.path), self.stderr.getvalue())
        playback.assert_not_called()

    def test_parallel_command_cannot_claim_workflow(self):
        self.save_workflow()
        result = []
        with (cli._command_workflow_lock(self.directory) as acquired,
              patch('macroflow.core.storage.load_app_settings', return_value=self.headless) as settings,
              patch('macroflow.core.storage.load_workflow') as load,
              patch('macroflow.services.playback.PlaybackService') as playback):
            self.assertTrue(acquired)
            contender = threading.Thread(
                target=lambda: result.append(cli.main(['workflow', 'run', str(self.path)])),
            )
            contender.start()
            contender.join(timeout=5)
        self.assertEqual(result, [1])
        self.assertIn('正在运行工作流', self.stderr.getvalue())
        settings.assert_not_called()
        load.assert_not_called()
        playback.assert_not_called()

    def test_timeout_keeps_cli_lock_until_pending_owner_finishes_cleanup(self):
        self.save_workflow(delay_ms=30_000)
        probing = threading.Event()
        allow_release = threading.Event()
        owner = SimpleNamespace(
            thread=None, cleanup_pending=True,
            retired_lobby_exited=Mock(side_effect=chain((OSError('transient probe error'),), repeat(False))),
        )

        def retry_cleanup():
            if allow_release.is_set():
                owner.cleanup_pending = False
            probing.set()

        owner.retry_cleanup = retry_cleanup

        def emit(event):
            if event.get('kind') == 'finished':
                playback._adventure_plugin = owner
            cli._print_playback_event(event)

        playback = PlaybackService(on_event=emit)
        result = []
        arguments = ['workflow', 'run', str(self.path), '--no-globals', '--timeout', '0.1']
        with (patch('macroflow.core.storage.load_app_settings', return_value=self.headless),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False),
              patch('macroflow.services.playback.PlaybackService', return_value=playback)):
            command = threading.Thread(target=lambda: result.append(cli.main(arguments)), daemon=True)
            command.start()
            try:
                self.assertTrue(probing.wait(timeout=2), 'CLI exited without retrying owned cleanup')
                self.assertFalse(playback.running)
                self.assertTrue(command.is_alive())
                with cli._command_workflow_lock(self.directory) as acquired:
                    self.assertFalse(acquired)
            finally:
                allow_release.set()
                command.join(timeout=3)
        self.assertEqual(result, [124])
        self.assertIn('[收尾] 暂时无法确认后台收尾', self.stdout.getvalue())
        self.assertIn('[收尾] 冒险后台资源尚未释放', self.stdout.getvalue())
        with cli._command_workflow_lock(self.directory) as acquired:
            self.assertTrue(acquired)
