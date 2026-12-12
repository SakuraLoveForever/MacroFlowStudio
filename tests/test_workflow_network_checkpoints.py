"""Global network checks must run outside plugin rows and on the execution thread."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution import adventure_recovery, game_server
from macroflow.execution import game_network_watch as network
from macroflow.execution.adventure_recovery import AdventureRecovery
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services import workflow
from macroflow.services.playback import PlaybackService


class WorkflowNetworkCheckpointTests(unittest.TestCase):
    def setUp(self):
        # These fake sessions do not own real game processes during replay preparation.
        self.enterContext(patch.object(MacroPlayer, '_execute_close_app'))
        self.enterContext(patch.object(workflow, 'close_targets', return_value=False))

    def test_cold_server_launch_with_no_lobby_stays_on_server_row(self):
        self._check_cold_launch_wait(lobby_starts=False)

    def test_cold_server_launch_with_early_lobby_exit_stays_on_server_row(self):
        self._check_cold_launch_wait(lobby_starts=True)

    def test_cold_server_launch_replays_only_for_its_connection_closed_log(self):
        prefix = '[1117/073729:ERROR:CefClientHandler.cpp(266)] browser 1: load error '
        endpoint = 'https://my.4399.com/yxssjj/wd'
        suffix = ', ec -100, msg net::ERR_CONNECTION_CLOSED\n'
        for name, before_launch, after_launch, replays in (
            ('fresh', '', prefix + endpoint + '?atonce=1' + suffix, True),
            ('old launch', prefix + endpoint + '?atonce=1' + suffix, '', False),
            ('other server', '', prefix + endpoint + '?atonce=2' + suffix, False),
            ('other page', '', prefix + endpoint + '/asset' + suffix, False),
        ):
            with self.subTest(name=name), TemporaryDirectory() as folder:
                base = Path(folder)
                executable = base / 'MicroClient64' / 'MicroClient.exe'
                executable.parent.mkdir()
                log = executable.with_name('debug.log')
                log.write_text(before_launch, encoding='utf-8')
                recovery = Mock(directory=base, client_entry=executable)
                client = Mock(pid=71, **{
                    'exe.return_value': str(executable), 'create_time.return_value': 1000,
                    'is_running.return_value': True, 'ppid.return_value': 1,
                    'cmdline.return_value': [str(executable)], 'children.return_value': [],
                    'parents.return_value': [],
                })
                playback = PlaybackService()
                events, visits = [], []
                playback.on_event = events.append
                plan = Workflow(steps=[
                    {'kind': 'module', 'repeats': 1},
                    {'kind': 'plugin', 'plugin': 'game_server', 'repeats': 1},
                    {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup', 'repeats': 1},
                ])
                now = 0
                launched = False

                def launch(*_args, **_kwargs):
                    nonlocal launched
                    launched = True
                    with log.open('a', encoding='utf-8') as stream:
                        stream.write(after_launch)
                    return SimpleNamespace(pid=client.pid, poll=lambda: None)

                def wait_active(_playback, seconds):
                    nonlocal now
                    if seconds > 0:
                        now += 15
                    if now >= 120:
                        playback.stop()

                def first_row(*_args):
                    visits.append(now)
                    if len(visits) == 2:
                        playback.stop()
                    return True

                def processes(names):
                    return [client] if launched and 'microclient.exe' in names else []

                with (patch.object(workflow, '_run_module_step', side_effect=first_row),
                      patch.object(workflow, '_wait_active', side_effect=wait_active),
                      patch.object(workflow, '_wait_before_replay'),
                      patch.object(workflow, 'get_plugin_settings', return_value={'server_id': 1}),
                      patch.object(workflow, 'run_background_game_action') as cleanup,
                      patch.object(game_server, 'game_processes', side_effect=processes),
                      patch.object(game_server, 'AdventureRecovery', return_value=recovery),
                      patch.object(game_server, 'AdventureLoginCache'),
                      patch.object(game_server, 'scaling_warning_owners', return_value={}),
                      patch.object(game_server, 'time', SimpleNamespace(monotonic=lambda: now)),
                      patch.object(game_server, 'launch_on_user_desktop', side_effect=launch) as start,
                      patch('psutil.Process', return_value=client),
                      patch.object(network.GameNetworkWatch, '_run')):
                    workflow.run_workflow(playback, plan, include_global_modules=False)

                start.assert_called_once()
                cleanup.assert_not_called()
                if replays:
                    self.assertEqual(visits, [0, 60])
                    restarts = [event['detail'] for event in events if event['kind'] == 'workflow_restarted']
                    self.assertEqual(len(restarts), 1)
                    self.assertIn('ERR_CONNECTION_CLOSED', restarts[0])
                    self.assertNotIn(endpoint, restarts[0])
                else:
                    self.assertEqual(visits, [0])

    def test_activity_cleanup_replays_once_when_native_client_capture_is_stalled(self):
        from macroflow.execution import background_game_actions as actions

        playback = PlaybackService()
        plan = Workflow(name='弹窗等待重跑', steps=[
            {'kind': 'module', 'label': '准备', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'game_server'},
            {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup'},
            {'kind': 'module', 'label': '下一步', 'repeats': 1},
        ])
        client = Mock(pid=2, **{'exe.return_value': 'C:/game/MicroClient64/MicroClient.exe',
                                'children.return_value': [], 'create_time.return_value': 10})
        lobby = Mock(pid=3, **{'name.return_value': 'AirLobbyPreloader.exe',
                               'net_connections.return_value': [], 'create_time.return_value': 11})
        recovery = Mock(client=client, lobby=lobby, desktop=None, directory=Path('C:/game'),
                        platform_supported=True)
        client_entered = threading.Event()
        release_client = threading.Event()
        returned = threading.Event()
        visits, events = [], []
        playback.on_event = events.append
        now = 0

        def native_paint(hwnd, *_size):
            if hwnd == 20:
                client_entered.set()
                release_client.wait(4)
                return None
            return 'disconnect'

        def cleanup_frame(entry, *_args):
            if entry.template_reference_width == 1024:
                entry.status = '等待后台内容帧'
                return None
            return entry._paint(30, 1024, 650), (0, 0), 30, (0, 0, 1024, 650)

        def run_watch():
            watch = network._active.get()
            watch.tick(0)
            watch.tick(3)
            returned.set()

        def wait(service, seconds):
            nonlocal now
            if seconds:
                now += seconds
            if seconds and service._current_workflow_row == 3:
                # Run tick on a thread to detect a blocking native print while
                # keeping this test able to release that print on failure.
                import contextvars

                worker = threading.Thread(target=contextvars.copy_context().run, args=(run_watch,), daemon=True)
                worker.start()
                try:
                    self.assertTrue(client_entered.wait(1), 'did not capture the bound client')
                    self.assertTrue(returned.wait(2), 'native client paint blocked global lobby sampling')
                finally:
                    release_client.set()
                    worker.join(2)
                service.player.wait_while_paused()  # The real cleanup checkpoint consumes the replay.

        def row(_service, step, *_args):
            visits.append(step['label'])
            if visits == ['准备', '准备']:
                playback.stop()
            return True

        with (patch.object(workflow, '_run_module_step', side_effect=row),
              patch.object(workflow, '_wait_active', side_effect=wait),
              patch.object(workflow, 'get_plugin_settings', return_value={}),
              patch.object(game_server, 'enter_game_server', side_effect=lambda *_, **__: network.publish_game_binding(recovery)),
              patch.object(actions, 'AdventureRecovery', return_value=recovery),
              patch.object(actions, 'game_processes', return_value=[lobby]),
              patch.object(actions, '_bound_warning_owners', return_value={}),
              patch.object(actions.ScalingWarningCloser, 'step', return_value=False),
              patch.object(actions.NewsPopupCloser, 'step', return_value=False),
              patch.object(actions, 'time', SimpleNamespace(monotonic=lambda: now)),
              patch.object(network.GameNetworkWatch, '_run'),
              patch.object(network.adventure_network_error, 'network_popup_visible', side_effect=lambda image: image == 'disconnect'),
              patch('macroflow.execution.adventure_entry.AdventureEntry._capture', autospec=True, side_effect=cleanup_frame),
              patch('macroflow.execution.adventure_entry.background_frame', side_effect=native_paint),
              patch('macroflow.execution.adventure_recovery._windows_for', return_value={20: client.pid}),
              patch('macroflow.input.wininput.get_window_info', return_value=SimpleNamespace(
                  class_name='SSJJ_MainWnd', process_path=client.exe.return_value, client_size=(1920, 1080))),
              patch('macroflow.input.wininput.user32.GetAncestor', return_value=20)):
            workflow.run_workflow(playback, plan, include_global_modules=False)

        self.assertTrue(any('等待后台内容帧' in event.get('text', '') for event in events))
        self.assertEqual([event['detail'] for event in events if event['kind'] == 'workflow_restarted'],
                         [network._NETWORK_POPUP], events)
        self.assertEqual(visits, ['准备', '准备'])

    def _check_cold_launch_wait(self, *, lobby_starts):
        playback = PlaybackService()
        now = 0.0
        events = []
        playback.on_event = events.append
        plan = Workflow(steps=[
            {'kind': 'module', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'game_server', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup', 'repeats': 1},
        ])

        def advance_clock(_playback, seconds):
            nonlocal now
            if seconds > 0:
                now += 15
            if now >= 120:
                playback.player.stop()

        game_dir = Path('C:/game')
        recovery = Mock(directory=game_dir, client_entry=game_dir / 'MicroClient64' / 'MicroClient.exe')
        lobby = Mock(pid=41, **{
            'name.return_value': 'AirLobbyPreloader.exe',
            'exe.return_value': str(game_dir / 'Lobby' / 'AirLobbyPreloader.exe'),
            'create_time.return_value': 1001,
            'is_running.side_effect': lambda: lobby_starts and 0 < now < 30,
        })

        def processes(names):
            return [lobby] if 'airlobbypreloader.exe' in names and lobby.is_running() else []

        with (patch.object(workflow, '_run_module_step', return_value=True) as first_row,
              patch.object(workflow, 'get_plugin_settings', return_value={}),
              patch.object(game_server, 'game_processes', side_effect=processes),
              patch.object(game_server, 'AdventureRecovery', return_value=recovery),
              patch.object(game_server, 'AdventureLoginCache'),
              patch.object(game_server, 'time', SimpleNamespace(monotonic=lambda: now, time=lambda: 1000)),
              patch.object(game_server, 'launch_on_user_desktop', return_value=None) as launch,
              patch.object(workflow, '_wait_active', side_effect=advance_clock),
              patch.object(workflow, 'run_background_game_action') as cleanup,
              patch.object(adventure_recovery, 'game_processes', side_effect=processes),
              patch.object(network, 'time', SimpleNamespace(monotonic=lambda: now)),
              patch.object(network.GameNetworkWatch, '_run')):
            result = workflow.run_workflow(playback, plan, include_global_modules=False)

        self.assertFalse(result['ok'])
        first_row.assert_called_once()
        launch.assert_called_once()
        cleanup.assert_not_called()
        milestone = '等待 60 秒后仍未确认'
        self.assertEqual(sum(milestone in event.get('text', '') for event in events
                             if event.get('kind') == 'progress'), 1)
        self.assertGreaterEqual(now, 120)

    def test_each_fresh_popup_confirmation_replays_unless_f12_stops_it(self):
        for recovery_signal in ('persistent', 'missing', 'capture error', 'clear', 'new binding', 'F12'):
            with self.subTest(recovery_signal=recovery_signal):
                playback = PlaybackService()
                playback.player.execution_display = None
                requests = []
                plan = Workflow(steps=[{'kind': 'module', 'repeats': 1}])
                recovery = SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None,
                                           platform_supported=True)
                recovery.client.children.return_value = []
                recovery.lobby.net_connections.return_value = []
                recovery.client.create_time.return_value = 10
                recovery.lobby.create_time.return_value = 11

                def restart(action):
                    requests.append(action)
                    playback.player.stop_event.set()
                    return True

                def module(service, *_args):
                    watch = network._active.get()
                    network.publish_game_binding(recovery)
                    if requests and recovery_signal == 'missing':
                        with patch.object(watch.entry, '_capture', return_value=None):
                            watch.tick(0)
                    if requests and recovery_signal == 'capture error':
                        with patch.object(watch.entry, '_capture', side_effect=OSError('capture failed')):
                            watch.tick(0)
                    if requests and recovery_signal == 'clear':
                        with patch.object(network.adventure_network_error,
                                          'network_popup_visible', return_value=False):
                            watch.tick(0)
                    watch.tick(1)
                    watch.tick(4)
                    if requests and recovery_signal == 'F12':
                        service.stop()
                    try:
                        service.player.wait_while_paused()
                    except PlaybackStopped:
                        pass  # MacroPlayer.play consumes it while unwinding its row.
                    return False

                playback.set_restart_handler(restart)
                with patch.object(workflow, '_run_module_step', side_effect=module), \
                        patch.object(network.GameNetworkWatch, '_run'), \
                        patch.object(network.GameNetworkWatch, '_capture_client', return_value=None), \
                        patch('macroflow.execution.adventure_entry.AdventureEntry._capture',
                              return_value=('frame', (0, 0), 42, (0, 0, 1024, 650))), \
                        patch.object(network.adventure_network_error, 'network_popup_visible', return_value=True):
                    self.assertTrue(playback.start_workflow(plan, include_global_modules=False))
                    playback._thread.join(2)
                    self.assertFalse(playback.running)
                    self.assertEqual(len(requests), 1)
                    if recovery_signal == 'new binding':
                        recovery.lobby.create_time.return_value = 12
                    self.assertTrue(playback.start_workflow(plan, include_global_modules=False))
                    playback._thread.join(2)
                    self.assertFalse(playback.running)

                self.assertEqual(len(requests), 1 if recovery_signal == 'F12' else 2)
                self.assertFalse(playback.last_error)

    def test_confirmed_global_failure_at_row_eight_replays_consumed_row_one(self):
        playback = PlaybackService()
        plan = Workflow(steps=[{'kind': 'module', 'label': label, 'original_repeats': 1,
                               'repeats': int(label == 'H')} for label in 'ABCDEFGH'])
        played = []
        def module(service, step, _hwnd, _interval, repeats, on_repeat_complete):
            played.append(step['label'])
            if len(played) == 1:
                recovery = Mock(desktop=None)
                recovery.client.create_time.return_value = 1
                recovery.lobby.create_time.return_value = 2
                watch = network._active.get()
                watch.bind(recovery)
                watch.fail('大厅连接已断开', watch.epoch)
                # MacroPlayer.play consumes PlaybackStopped as it unwinds a row.
                try:
                    service.player.wait_while_paused()
                except PlaybackStopped:
                    pass
            elif len(played) == 2:
                self.assertIsNone(network._active.get().binding)
                self.assertEqual(service.player._workflow_repeat_number, 0)
            if len(played) > 1 and on_repeat_complete is not None:
                on_repeat_complete(repeats, repeats)
            return True
        with patch.object(workflow, '_run_module_step', side_effect=module), patch(
                'macroflow.execution.adventure_entry.AdventureEntry._capture', return_value=None):
            self.assertTrue(workflow.run_workflow(playback, plan, start_index=7,
                                                 include_global_modules=False)['ok'])
        self.assertEqual(played, list('HABCDEFGH'))
        self.assertEqual([row['repeats'] for row in plan.steps], [0] * 8)

    def test_player_runs_the_execution_check_during_an_ordinary_wait(self):
        player = MacroPlayer()
        player.on_execution_check = Mock(side_effect=PlaybackStopped)
        with self.assertRaises(PlaybackStopped):
            player._wait(10000)
        player.on_execution_check.assert_called_once()

    def test_f12_takes_priority_over_the_execution_check(self):
        player = MacroPlayer()
        player.on_execution_check = Mock()
        player.stop_event.set()
        with self.assertRaises(PlaybackStopped):
            player.wait_while_paused()
        player.on_execution_check.assert_not_called()

    def test_monitor_captures_while_an_ordinary_script_is_still_running(self):
        from macroflow.execution.adventure_entry import AdventureEntry
        captured = threading.Event()
        playback = PlaybackService()
        recovery = AdventureRecovery.__new__(AdventureRecovery)
        recovery._bind = Mock()
        recovery.platform_supported = True
        recovery.lobby = Mock(pid=7)
        recovery.client = Mock(pid=8)
        recovery.client.children.return_value = []
        recovery.lobby.net_connections.return_value = []
        recovery.desktop = None
        recovery.lobby.create_time.return_value = 10
        recovery.client.create_time.return_value = 11
        def script(*_args):
            recovery.bind(7)
            self.assertTrue(captured.wait(1), 'ordinary script blocked, but global monitor never captured')
            return True
        def capture(*_args):
            captured.set()
            return None
        with patch.object(workflow, '_run_script_step', side_effect=script), patch.object(
                AdventureEntry, '_capture', side_effect=capture):
            workflow.run_workflow(playback, Workflow(steps=[{'kind': 'script', 'repeats': 1}]),
                                  include_global_modules=False)
