"""Server selection dispatches once; fake processes never start the game."""
import json
import unittest
import winreg
from threading import Event
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psutil

from macroflow.core.storage import load_workflow
from macroflow.execution import adventure_recovery, game_network_watch, game_server
from macroflow.execution.adventure_recovery import microclient_launch_env
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow


class LauncherDpiCompatibilityTests(unittest.TestCase):
    def test_launcher_profile_preserves_dpi_intent_without_copying_other_layers(self):
        for user, machine, expected in (
            ('~ perprocesssystemdpiforceoff DpiUnaware RUNASADMIN', '~ HIGHDPIAWARE',
             'Win7RTM PERPROCESSSYSTEMDPIFORCEOFF DPIUNAWARE'),
            ('~ RUNASADMIN', '~ GdiDPIScaling DPIUNAWARE RunAsAdmin', 'Win7RTM GDIDPISCALING DPIUNAWARE'),
            (PermissionError, '~ DPIUNAWARE', 'Win7RTM DPIUNAWARE'),
            (FileNotFoundError, '~ RUNASADMIN', 'Win7RTM HIGHDPIAWARE GDIDPISCALING'),
            (b'DPIUNAWARE', FileNotFoundError, 'Win7RTM HIGHDPIAWARE GDIDPISCALING'),
        ):
            with self.subTest(user=user, machine=machine):
                directory = Path('C:/game')
                old_env = {'PATH': 'C:/tools', '__COMPAT_LAYER': 'Win7RTM HIGHDPIAWARE GDIDPISCALING'}
                profiles = {winreg.HKEY_CURRENT_USER: user, winreg.HKEY_LOCAL_MACHINE: machine}

                def query_value(key, name):
                    self.assertEqual(name, str(directory / 'WDlauncher.exe'))
                    value = profiles[key]
                    if isinstance(value, type) and issubclass(value, OSError):
                        raise value
                    return value, winreg.REG_SZ if isinstance(value, str) else winreg.REG_BINARY

                def open_key(hive, path):
                    self.assertEqual(path, r'Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers')
                    key = Mock()
                    key.__enter__ = Mock(return_value=hive)
                    key.__exit__ = Mock(return_value=False)
                    return key

                with (patch.object(adventure_recovery, 'os', SimpleNamespace(environ=old_env.copy())),
                      patch.object(winreg, 'OpenKey', side_effect=open_key),
                      patch.object(winreg, 'QueryValueEx', side_effect=query_value)):
                    self.assertEqual(microclient_launch_env(directory), {
                        **old_env, '__COMPAT_LAYER': expected, 'SSJJ_PLATFORM': '4399',
                    })
                    self.assertEqual(adventure_recovery.os.environ, old_env)


class GameServerDispatchTests(unittest.TestCase):
    def test_cold_entry_stays_on_server_row_after_dispatch_when_identity_is_missing(self):
        recovery = Mock(directory=Path('C:/game'), client_entry=Path('C:/game/MicroClient64/MicroClient.exe'))
        progress = []
        waits = []

        def wait(seconds):
            if seconds:
                waits.append(seconds)
            return len(waits) < 4

        with patch.object(game_server, 'AdventureRecovery', return_value=recovery), \
                patch.object(game_server, 'AdventureLoginCache'), \
                patch.object(game_server, 'game_processes', return_value=[]), \
                patch.object(game_server, 'launch_on_user_desktop', return_value=None) as launch:
            game_server.enter_game_server(1, stopped=lambda: False, wait=wait, progress=progress.append)
        launch.assert_called_once()
        self.assertEqual(len(waits), 4)
        self.assertFalse(any('继续工作流' in message for message in progress))

    def test_existing_only_never_launches_another_client_for_a_ready_microclient(self):
        directory = Path('C:/game')
        client_path = directory / 'MicroClient64' / 'MicroClient.exe'
        client = Mock(pid=71, **{'name.return_value': 'MicroClient.exe', 'exe.return_value': str(client_path),
                                 'is_running.return_value': True, 'ppid.return_value': 8,
                                 'cmdline.return_value': [str(client_path)], 'create_time.return_value': 1000,
                                 'children.return_value': [], 'parents.return_value': []})
        recovery = Mock(directory=directory, client_entry=client_path, desktop=None)
        with patch.object(game_server, 'AdventureRecovery', return_value=recovery), \
                patch.object(game_server, 'AdventureLoginCache'), \
                patch.object(game_server, 'game_processes',
                             side_effect=lambda names: [client] if 'microclient.exe' in names else []), \
                patch.object(game_server, '_client_ready', return_value=True, create=True), \
                patch.object(game_server, 'launch_on_user_desktop') as launch:
            game_server.enter_game_server(1, stopped=lambda: False, wait=lambda seconds: seconds == 0,
                                          progress=Mock(), existing_client_only=True)
        self.assertEqual(launch.call_count, 0)

    def test_cold_entry_does_not_launch_while_an_unverified_battle_process_exists(self):
        directory = Path('C:/game')
        recovery = Mock(directory=directory, client_entry=directory / 'MicroClient64' / 'MicroClient.exe')
        battle = Mock(pid=74, **{'name.return_value': 'ssjj_battleclient_unity.exe',
                                 'exe.side_effect': psutil.AccessDenied(74)})
        with patch.object(game_server, 'AdventureRecovery', return_value=recovery), \
                patch.object(game_server, 'AdventureLoginCache'), \
                patch.object(game_server, 'game_processes',
                             side_effect=lambda names: [battle] if 'ssjj_battleclient_unity.exe' in names else []), \
                patch.object(game_server, 'launch_on_user_desktop') as launch:
            game_server.enter_game_server(1, stopped=lambda: False, wait=lambda seconds: seconds == 0,
                                          progress=Mock())
        self.assertEqual(launch.call_count, 0)

    def test_process_appearing_on_pre_dispatch_recheck_blocks_launch(self):
        directory = Path('C:/game')
        recovery = Mock(directory=directory, client_entry=directory / 'MicroClient64' / 'MicroClient.exe')
        launcher = Mock(pid=74)
        broad_scans = 0

        def processes(names):
            nonlocal broad_scans
            if names == game_server.GAME_NAMES:
                broad_scans += 1
                return [launcher] if broad_scans > 1 else []
            return []

        with patch.object(game_server, 'AdventureRecovery', return_value=recovery), \
                patch.object(game_server, 'AdventureLoginCache'), \
                patch.object(game_server, 'game_processes', side_effect=processes), \
                patch.object(game_server, 'launch_on_user_desktop') as launch:
            game_server.enter_game_server(1, stopped=lambda: False, wait=lambda seconds: seconds == 0,
                                          progress=Mock())
        self.assertGreaterEqual(broad_scans, 2)
        self.assertEqual(launch.call_count, 0)
        recovery.close.assert_called_once()

    def test_stop_during_clear_pre_dispatch_recheck_prevents_launch(self):
        directory = Path('C:/game')
        recovery = Mock(directory=directory, client_entry=directory / 'MicroClient64' / 'MicroClient.exe')
        stopped = False
        broad_scans = 0

        def processes(names):
            nonlocal broad_scans, stopped
            if names == game_server.GAME_NAMES:
                broad_scans += 1
                stopped = broad_scans == 2
            return []

        with (patch.object(game_server, 'AdventureRecovery', return_value=recovery),
              patch.object(game_server, 'AdventureLoginCache'),
              patch.object(game_server, 'game_processes', side_effect=processes),
              patch.object(game_server, 'launch_on_user_desktop') as launch):
            game_server.enter_game_server(1, stopped=lambda: stopped, wait=lambda seconds: seconds == 0,
                                          progress=Mock())
        self.assertEqual(broad_scans, 2)
        self.assertEqual(launch.call_count, 0)

    def test_stop_while_reading_launcher_profile_prevents_launch(self):
        directory = Path('C:/game')
        recovery = Mock(directory=directory, client_entry=directory / 'MicroClient64' / 'MicroClient.exe')
        stopped = False

        def profile(*_args):
            nonlocal stopped
            stopped = True
            return '~ DPIUNAWARE', winreg.REG_SZ

        with (patch.object(game_server, 'AdventureRecovery', return_value=recovery),
              patch.object(game_server, 'AdventureLoginCache'),
              patch.object(game_server, 'game_processes', return_value=[]),
              patch.object(winreg, 'OpenKey'),
              patch.object(winreg, 'QueryValueEx', side_effect=profile) as query,
              patch.object(game_server, 'launch_on_user_desktop') as launch):
            game_server.enter_game_server(1, stopped=lambda: stopped, wait=lambda seconds: seconds == 0,
                                          progress=Mock())
        query.assert_called_once()
        launch.assert_not_called()

    def test_game_appearing_while_reading_launcher_profile_prevents_launch(self):
        directory = Path('C:/game')
        recovery = Mock(directory=directory, client_entry=directory / 'MicroClient64' / 'MicroClient.exe')
        active = []

        def profile(*_args):
            active.append(Mock(pid=74))
            return '~ DPIUNAWARE', winreg.REG_SZ

        with (patch.object(game_server, 'AdventureRecovery', return_value=recovery),
              patch.object(game_server, 'AdventureLoginCache'),
              patch.object(game_server, 'game_processes',
                           side_effect=lambda names: active if names == game_server.GAME_NAMES else []),
              patch.object(winreg, 'OpenKey'),
              patch.object(winreg, 'QueryValueEx', side_effect=profile) as query,
              patch.object(game_server, 'launch_on_user_desktop') as launch):
            game_server.enter_game_server(1, stopped=lambda: False, wait=lambda seconds: seconds == 0,
                                          progress=Mock())
        query.assert_called_once()
        launch.assert_not_called()

    def test_pause_while_reading_launcher_profile_waits_before_launch(self):
        directory = Path('C:/game')
        recovery = Mock(directory=directory, client_entry=directory / 'MicroClient64/MicroClient.exe')
        paused = False
        polls = 0

        def profile(*_args):
            nonlocal paused
            if polls == 0:
                paused = True
            return '~ DPIUNAWARE', winreg.REG_SZ

        def wait(seconds):
            nonlocal paused, polls
            if seconds:
                if polls == 0:
                    launch.assert_not_called()
                paused = False
                polls += 1
            return polls < 2

        with (patch.object(game_server, 'AdventureRecovery', return_value=recovery),
              patch.object(game_server, 'AdventureLoginCache'),
              patch.object(game_server, 'game_processes', return_value=[]),
              patch.object(game_server, 'game_launch_interrupted', side_effect=lambda: paused),
              patch.object(winreg, 'OpenKey'),
              patch.object(winreg, 'QueryValueEx', side_effect=profile),
              patch.object(game_server, 'launch_on_user_desktop', return_value=None) as launch):
            game_server.enter_game_server(1, stopped=lambda: False, wait=wait, progress=Mock())
        self.assertEqual(polls, 2)
        launch.assert_called_once()

    def test_cancel_during_process_lookup_never_binds_or_launches(self):
        stopped = [False]

        def processes(*args):
            stopped[0] = True
            return [Mock(pid=7, **{'name.return_value': 'AirLobbyPreloader.exe'})]

        recovery = Mock(directory=Path('C:/game'), client_entry=Path('C:/game/MicroClient64/MicroClient.exe'))
        with patch.object(game_server, 'game_processes', side_effect=processes), \
                patch.object(game_server, 'AdventureRecovery', return_value=recovery), \
                patch.object(game_server, 'AdventureLoginCache'), \
                patch.object(game_server, 'launch_on_user_desktop') as launch:
            game_server.enter_game_server(1, stopped=lambda: stopped[0],
                                          wait=lambda seconds: True, progress=Mock())
        recovery.bind.assert_not_called()
        launch.assert_not_called()

    def test_cancel_at_pause_checkpoint_never_inspects_or_launches(self):
        with patch('psutil.process_iter') as processes, \
                patch.object(game_server, 'launch_on_user_desktop') as launch:
            game_server.enter_game_server(1, stopped=lambda: False,
                                          wait=lambda seconds: False, progress=Mock())
        processes.assert_not_called()
        launch.assert_not_called()


class ExistingClientLobbyEvidenceTests(unittest.TestCase):
    def test_existing_client_requires_native_server_evidence_even_with_matching_url(self):
        def process(pid, path, parent=None):
            return Mock(pid=pid, **{
                'name.return_value': path.name, 'exe.return_value': str(path),
                'parent.return_value': parent, 'is_running.return_value': True,
                'create_time.return_value': 1000. + pid,
            })

        with TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / 'platform.ini').write_text('[platform]\nname=4399\n', encoding='utf-8')
            client_path = directory / 'MicroClient64' / 'MicroClient.exe'
            launcher_path = directory / 'WDlauncher.exe'
            lobby_path = directory / 'Lobby' / 'AirLobbyPreloader.exe'
            ancestor = process(70, launcher_path)
            ancestor.cmdline.return_value = [str(launcher_path)]
            client = process(71, client_path, ancestor)
            client.cmdline.return_value = [str(client_path), 'https://my.4399.com/yxssjj/wd?atonce=1']
            launcher = process(72, launcher_path, client)
            lobby = process(73, lobby_path, launcher)
            recovery = game_server.AdventureRecovery()
            with patch('psutil.Process', return_value=lobby), \
                    patch('macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process',
                          return_value=None):
                launcher.cmdline.return_value = [str(launcher_path), '{"serverId":12}']
                self.assertFalse(game_server._bind_existing_lobby(recovery, lobby, client, lobby_path, 1))
                self.assertTrue(game_server._bind_existing_lobby(recovery, lobby, client, lobby_path, 12))

                launcher.cmdline.side_effect = psutil.AccessDenied(launcher.pid)
                for arguments in ([], ['{"serverId":1}']):
                    ancestor.cmdline.return_value = [str(launcher_path), *arguments]
                    self.assertFalse(game_server._bind_existing_lobby(recovery, lobby, client, lobby_path, 1))
                    self.assertIsNone(recovery.server_id)
                ancestor.cmdline.assert_not_called()
                client.cmdline.assert_not_called()

                ancestor.cmdline.return_value = [str(launcher_path)]
                recovery.bind(lobby.pid, publish=False)
                self.assertEqual(recovery.server_id, 1)


class ServerScalingWarningTests(unittest.TestCase):
    def setUp(self):
        from tests.helpers.server_account import confirmed_account
        confirmed_account(self)
        self.directory = Path('E:/game').resolve()
        self.client_path = self.directory / 'MicroClient64' / 'MicroClient.exe'
        self.client = Mock(pid=71, **{'exe.return_value': str(self.client_path),
                                     'name.return_value': 'MicroClient.exe', 'ppid.return_value': 8,
                                     'create_time.return_value': 1000., 'cmdline.return_value': [str(self.client_path)],
                                     'children.return_value': [], 'parents.return_value': [],
                                     'is_running.return_value': True})
        self.recovery = Mock(directory=self.directory, client_entry=self.client_path, desktop=None)
        self.now = 0
        self.stopped = False
        self.stop_at = .75
        self.available_at = .2
        self.body = ('经检测您的操作系统显示比例被放大到175%，请修改操作系\r\n'
                     '统显示比例为100%或者125%后，注销或重启电脑，如仍有问题请联系4399咨询解决。')
        self.info = SimpleNamespace(class_name='#32770', title='Warning', process_path=str(self.client_path))
        self.window_pid = 71
        self.warning_visible = True

        def mock(target, **kwargs):
            patcher = patch(target, **kwargs)
            self.addCleanup(patcher.stop)
            return patcher.start()

        mock('macroflow.execution.game_server.AdventureRecovery', return_value=self.recovery)
        mock('macroflow.execution.game_server.AdventureLoginCache')
        self.processes = mock('macroflow.execution.game_server.game_processes', return_value=[])
        mock('macroflow.execution.game_server.time', monotonic=lambda: self.now)
        self.create_process = mock('psutil.Process', return_value=self.client)
        self.launch = mock('macroflow.execution.game_server.launch_on_user_desktop',
                           return_value=SimpleNamespace(pid=71, poll=lambda: None))
        mock('macroflow.execution.adventure_recovery._windows_for',
             side_effect=lambda pids, _desktop=None: {90: self.window_pid}
             if self.now >= self.available_at and self.window_pid in pids else {})
        mock('macroflow.input.wininput.get_window_info', return_value=self.info)
        mock('macroflow.input.wininput.user32.IsWindowVisible', side_effect=lambda _: self.warning_visible)
        mock('macroflow.input.wininput.user32.IsWindow', return_value=True)
        mock('macroflow.input.wininput.user32.GetAncestor', return_value=90)
        mock('win32gui.FindWindowEx', side_effect=lambda hwnd, after, *_: 91 if not after else 0)
        mock('win32process.GetWindowThreadProcessId', side_effect=self.window_thread)
        self.read = mock('macroflow.input.wininput.user32.SendMessageTimeoutW',
                         side_effect=self.read_static_text)
        self.post = mock('macroflow.input.wininput.user32.PostMessageW', side_effect=self.hide_warning)

    def window_thread(self, hwnd):
        return [5, self.window_pid]

    def read_static_text(self, hwnd, message, capacity, buffer, flags, timeout, result):
        self.assertEqual((hwnd, message), (91, 0x000D))
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 100)
        self.assertLessEqual(capacity, 512)
        self.assertTrue(flags & 0x0002)
        buffer.value = self.body
        result._obj.value = len(self.body)
        return 1

    def hide_warning(self, *_):
        self.warning_visible = False
        return True

    def wait(self, seconds):
        self.now += seconds
        return not self.stopped and self.now < self.stop_at

    def select_server(self):
        game_server.enter_game_server(1, stopped=lambda: self.stopped,
                                      wait=self.wait, progress=Mock())
        self.launch.assert_called_once()

    def test_one_row_server_selection_closes_a_delayed_warning_once(self):
        self.select_server()
        self.post.assert_called_once_with(90, 0x0010, 0, 0)
        self.assertLess(self.now, 1)

    def test_unrelated_warning_body_is_untouched(self):
        self.body = '当前账号登录失败，请联系4399咨询解决。'
        self.select_server()
        self.read.assert_called()
        self.post.assert_not_called()

    def test_warning_outside_the_launch_session_is_not_read(self):
        self.window_pid = 72
        self.select_server()
        self.read.assert_not_called()
        self.post.assert_not_called()

    def test_same_title_and_class_from_an_unverified_image_is_not_read(self):
        self.info.process_path = 'E:/other/MicroClient64/MicroClient.exe'
        self.select_server()
        self.read.assert_not_called()
        self.post.assert_not_called()

    def test_cancel_during_the_body_read_prevents_posting_close(self):
        def cancel(*args):
            self.stopped = True
            return self.read_static_text(*args)

        self.read.side_effect = cancel
        self.select_server()
        self.read.assert_called_once()
        self.post.assert_not_called()

    def test_warning_after_the_old_startup_deadline_is_still_closed(self):
        self.available_at = 10
        self.stop_at = 11
        self.select_server()
        self.post.assert_called_once_with(90, 0x0010, 0, 0)

    def test_queued_close_is_not_sent_again_when_the_dialog_remains_visible(self):
        self.post.side_effect = None
        self.post.return_value = True
        self.select_server()
        self.post.assert_called_once_with(90, 0x0010, 0, 0)
        self.assertEqual(self.now, self.stop_at)

    def test_handle_reassigned_during_the_read_is_not_closed(self):
        def change_pid(*args):
            self.window_pid = 72
            return self.read_static_text(*args)

        self.read.side_effect = change_pid
        self.select_server()
        self.read.assert_called_once()
        self.post.assert_not_called()

    def test_warning_can_appear_after_its_owned_lobby_starts(self):
        lobby_path = self.directory / 'Lobby' / 'AirLobbyPreloader.exe'
        lobby = Mock(pid=73, **{'exe.return_value': str(lobby_path),
                               'is_running.return_value': True})
        self.client.children.side_effect = lambda **_: [lobby] if self.now >= .1 else []
        self.window_pid = 73
        self.info.process_path = str(lobby_path)
        self.select_server()
        self.post.assert_called_once_with(90, 0x0010, 0, 0)
        self.assertLess(self.now, 1)

    def test_already_selected_server_has_no_startup_wait_without_a_warning(self):
        lobby = Mock(pid=73, **{'exe.return_value': str(self.directory / 'Lobby' / 'AirLobbyPreloader.exe'),
                               'children.return_value': [], 'is_running.return_value': True})
        self.recovery.configure_mock(client=self.client, root=self.client, lobby=lobby, server_id=1,
                                     platform_supported=True)
        self.client.children.return_value = [lobby]
        self.processes.side_effect = lambda names: [
            process for process, name in ((self.client, 'microclient.exe'), (lobby, 'airlobbypreloader.exe'))
            if name in names]
        game_server.enter_game_server(1, stopped=lambda: self.stopped, wait=self.wait, progress=Mock())
        self.launch.assert_not_called()
        self.assertEqual(self.now, 0)

    def test_unique_existing_microclient_can_close_its_warning_without_launching(self):
        helper = Mock(pid=73, **{'ppid.return_value': self.client.pid, 'exe.return_value': str(self.client_path),
                                'is_running.return_value': True})
        self.processes.side_effect = lambda names: [self.client, helper] if 'microclient.exe' in names else []
        game_server.enter_game_server(1, stopped=lambda: self.stopped, wait=self.wait, progress=Mock())
        self.post.assert_called_once_with(90, 0x0010, 0, 0)
        self.assertEqual(self.launch.call_count, 0)

    def test_pause_during_body_read_does_not_post_close(self):
        import threading

        player = SimpleNamespace(paused=False, stop_event=threading.Event())
        watch = SimpleNamespace(player=player, closed=threading.Event(), generation=0,
                                stop_generation=lambda: 0)
        token = game_network_watch._active.set(watch)
        self.addCleanup(game_network_watch._active.reset, token)
        def pause(*args):
            player.paused = True
            return self.read_static_text(*args)

        self.read.side_effect = pause
        self.select_server()
        self.read.assert_called_once()
        self.post.assert_not_called()


    def run_launch_workflow(self, *, setup=None, on_poll=None, existing_client_only=False):
        playback = PlaybackService()
        playback.player.execution_display = None
        self.playback = playback
        self.order = []
        self.events = []
        playback.on_event = self.events.append
        self.lobby = Mock(pid=73, **{
            'name.return_value': 'AirLobbyPreloader.exe',
            'exe.return_value': str(self.directory / 'Lobby' / 'AirLobbyPreloader.exe'),
            'create_time.return_value': 1001., 'is_running.return_value': True,
        })
        self.bind_client = self.client
        self.actual_platform = True
        self.actual_server = 12
        self.client_available = lambda: self.launch.call_count > 0
        self.lobby_available = lambda: self.now >= .75 and self.client_available()
        self.extra_processes = []
        self.stop_at = 54  # Manual-cancel fixtures stop before the unified 60s readiness deadline.

        def launch(*_args, **_kwargs):
            self.order.append('launch')
            return self.launch.return_value

        def processes(names):
            candidates = list(self.extra_processes)
            if self.client_available():
                candidates.append(self.client)
            if self.lobby_available():
                candidates.append(self.lobby)
            return [process for process in candidates if process.name().lower() in names]

        def advance_clock(_playback, seconds):
            self.wait(seconds)
            if on_poll is not None:
                on_poll()
            if self.now >= self.stop_at:
                playback.player.stop_event.set()

        def bind(pid, *, publish=True, require_native_server=False):
            self.assertEqual(pid, self.lobby.pid)
            self.assertFalse(publish)
            self.assertTrue(require_native_server)
            self.recovery.configure_mock(client=self.bind_client, lobby=self.lobby,
                                         platform_supported=self.actual_platform, server_id=self.actual_server)

        def cleanup(*_args, **_kwargs):
            watch = game_network_watch._active.get()
            self.assertIs(watch.binding.lobby if watch.binding else None, self.lobby)
            self.order.append('cleanup')
            return True

        def halt_replay(_player, _seconds):
            self.order.append('replay')
            playback.player.stop_event.set()

        self.launch.side_effect = launch
        self.post.side_effect = lambda *args: self.order.append('warning') or self.hide_warning(*args)
        self.recovery.bind.side_effect = bind
        self.processes.side_effect = processes
        if setup is not None:
            setup()

        with TemporaryDirectory() as folder:
            path = Path(folder) / 'workflow.json'
            step = {'kind': 'plugin', 'plugin': 'game_server', 'unlimited': True}
            if existing_client_only:
                step['existing_client_only'] = True
            path.write_text(json.dumps({'steps': [
                step, {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup'},
            ]}), encoding='utf-8')
            with (patch('macroflow.execution.player.core.os.startfile') as startfile,
                  patch.object(game_network_watch.GameNetworkWatch, '_run'),
                  patch('macroflow.services.workflow.get_plugin_settings', return_value={'server_id': 12}),
                  patch('macroflow.services.workflow._wait_active', side_effect=advance_clock),
                  patch('macroflow.services.workflow._wait_before_replay', side_effect=halt_replay),
                  patch('macroflow.services.workflow.run_background_game_action', side_effect=cleanup)):
                result = run_workflow(playback, load_workflow(path),
                                      activate_target=False, include_global_modules=False)
            startfile.assert_not_called()
        return result

    def test_cold_workflow_dispatches_once_and_waits_for_warning_to_disappear_and_native_lobby(self):
        def setup():
            self.post.side_effect = lambda *_: self.order.append('warning') or True

        def dismiss_later():
            if self.now >= 1:
                self.warning_visible = False

        with (patch.object(adventure_recovery, 'os', SimpleNamespace(environ={})),
              patch.object(winreg, 'OpenKey'),
              patch.object(winreg, 'QueryValueEx', return_value=('~ DPIUNAWARE RUNASADMIN', winreg.REG_SZ)),
              patch('macroflow.execution.adventure_entry.background_frame') as capture,
              patch('macroflow.core.image_match.find_template_in_image') as match):
            self.assertTrue(self.run_launch_workflow(on_poll=dismiss_later, setup=setup)['ok'])
        capture.assert_not_called()
        match.assert_not_called()
        self.assertEqual(self.order, ['launch', 'warning', 'cleanup'])
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0],
                         [str(self.client_path), 'https://my.4399.com/yxssjj/wd?atonce=12'])
        self.assertEqual(self.launch.call_args.kwargs['cwd'], str(self.client_path.parent))
        self.assertEqual(self.launch.call_args.kwargs['env']['SSJJ_PLATFORM'], '4399')
        self.assertEqual(self.launch.call_args.kwargs['env']['__COMPAT_LAYER'], 'DPIUNAWARE')
        self.recovery.bind.assert_called_once_with(self.lobby.pid, publish=False, require_native_server=True)
        self.assertGreaterEqual(self.now, 1)

    def test_cold_workflow_waits_when_the_exact_warning_close_cannot_be_queued(self):
        def setup():
            def queue_close(*args):
                if self.now < 1:
                    return False
                self.order.append('warning')
                return self.hide_warning(*args)

            self.post.side_effect = queue_close

        self.assertTrue(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, ['launch', 'warning', 'cleanup'])
        self.assertGreater(self.post.call_count, 1)
        messages = [event.get('text', '') for event in self.events if event.get('kind') == 'progress']
        self.assertEqual(sum('已发送显示比例警告后台关闭消息' in message for message in messages), 1)

    def test_workflow_reuses_the_existing_target_in_both_modes(self):
        for existing_client_only in (False, True):
            with self.subTest(existing_client_only=existing_client_only):
                self.now = 0
                self.post.reset_mock()

                def setup():
                    self.client_available = lambda: True
                    self.warning_visible = True

                with patch.object(winreg, 'OpenKey') as lookup:
                    result = self.run_launch_workflow(setup=setup, existing_client_only=existing_client_only)
                self.assertTrue(result['ok'])
                lookup.assert_not_called()
                self.assertEqual(self.order, ['warning', 'cleanup'])
                self.assertEqual(self.launch.call_count, 0)
                self.post.assert_called_once()

    def test_cold_workflow_waits_for_launch_identity_when_lobby_is_already_visible(self):
        def setup():
            self.create_process.side_effect = [psutil.AccessDenied(71), psutil.AccessDenied(71), self.client]
            self.lobby_available = lambda: self.client_available()

        self.assertTrue(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, ['launch', 'warning', 'cleanup'])
        self.assertGreaterEqual(self.now, .25)

    def test_cold_workflow_rejects_a_lobby_bound_to_a_reused_launch_pid(self):
        def setup():
            self.bind_client = Mock(pid=71, **{
                'exe.return_value': str(self.client_path), 'create_time.return_value': 1002.,
                'is_running.return_value': True,
            })

        self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, ['launch', 'warning'])

    def test_cold_workflow_leaves_a_foreign_clients_warning_alone_and_rejects_its_lobby(self):
        def setup():
            foreign = Mock(pid=74, **{
                'name.return_value': 'MicroClient.exe', 'ppid.return_value': 8,
                'exe.return_value': str(self.client_path),
                'create_time.return_value': 1000.6, 'is_running.return_value': True,
            })
            self.bind_client = foreign
            self.window_pid = foreign.pid

            def add_foreign(*_args, **_kwargs):
                self.order.append('launch')
                self.extra_processes.append(foreign)
                return self.launch.return_value

            self.launch.side_effect = add_foreign

        self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, ['launch'])
        self.post.assert_not_called()

    def test_cold_workflow_rejects_a_launch_handle_exiting_during_identity_capture(self):
        def setup():
            alive = True

            def creation_time():
                nonlocal alive
                alive = False
                return 1000.

            self.client.create_time.side_effect = creation_time
            self.launch.return_value.poll = lambda: None if alive else 0

        self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, ['launch'])
        self.recovery.bind.assert_not_called()

    def test_cold_workflow_rejects_a_launch_handle_with_a_different_executable(self):
        def setup():
            self.client.exe.return_value = 'E:/other/MicroClient64/MicroClient.exe'

        self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, ['launch'])
        self.recovery.bind.assert_not_called()

    def test_cold_workflow_does_not_advance_on_wrong_server_or_platform(self):
        for platform, server in ((True, 1), (False, 12)):
            with self.subTest(platform=platform, server=server):
                self.now = 0
                self.warning_visible = True
                self.launch.reset_mock()

                def setup():
                    self.actual_platform = platform
                    self.actual_server = server

                self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
                self.assertEqual(self.order, ['launch', 'warning'])

    def test_workflow_stays_on_an_unverified_existing_lobby_without_launching(self):
        for server in (None, 1):
            with self.subTest(server=server):
                self.now = 0
                self.warning_visible = False

                def setup():
                    self.actual_server = server
                    self.client_available = self.lobby_available = lambda: True

                self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
                self.assertEqual(self.order, [])
                self.assertEqual(self.launch.call_count, 0)
                self.recovery.bind.assert_called()

    def test_cold_workflow_stop_during_lobby_binding_prevents_advancing(self):
        def setup():
            bind = self.recovery.bind.side_effect

            def stop(*args, **kwargs):
                bind(*args, **kwargs)
                self.playback.player.stop_event.set()

            self.recovery.bind.side_effect = stop

        self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, ['launch', 'warning'])

    def test_existing_launcher_can_close_its_warning_but_does_not_trigger_a_new_launch(self):
        def setup():
            launcher_path = self.directory / 'WDlauncher.exe'
            launcher = Mock(pid=70, **{
                'name.return_value': 'WDlauncher.exe', 'exe.return_value': str(launcher_path),
                'is_running.return_value': True,
            })
            self.extra_processes.append(launcher)
            self.window_pid = launcher.pid
            self.info.process_path = str(launcher_path)

        def launcher_exits():
            if self.now >= 1:
                self.extra_processes.clear()

        self.assertFalse(self.run_launch_workflow(setup=setup, on_poll=launcher_exits)['ok'])
        self.assertEqual(self.order, ['warning'])
        self.assertEqual(self.launch.call_count, 0)

    def test_existing_orphaned_renderer_does_not_trigger_launch_or_lobby_binding(self):
        def setup():
            self.client.cmdline.return_value = [str(self.client_path), '--type=renderer']
            self.client_available = self.lobby_available = lambda: True

        self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
        self.assertEqual(self.order, [])
        self.assertEqual(self.launch.call_count, 0)
        self.recovery.bind.assert_not_called()

    def test_cold_workflow_accepts_delayed_native_evidence_before_sixty_second_deadline(self):
        def setup():
            self.actual_server = None
            self.stop_at = 59

        def native_evidence_appears():
            if self.now >= 55:
                self.actual_server = 12

        self.assertTrue(self.run_launch_workflow(on_poll=native_evidence_appears, setup=setup)['ok'])
        self.assertEqual(self.order, ['launch', 'warning', 'cleanup'])
        self.assertGreaterEqual(self.now, 55)
        self.assertLess(self.now, 60)
        self.launch.assert_called_once()

    def test_cold_workflow_does_not_accept_readiness_after_sixty_second_deadline(self):
        def setup():
            self.actual_server = None
            self.stop_at = 70
        def late_evidence():
            if self.now >= 62:
                self.actual_server = 12
        self.assertFalse(self.run_launch_workflow(on_poll=late_evidence, setup=setup)['ok'])
        self.assertEqual(self.order, ['launch', 'warning', 'replay'])
        self.assertEqual(self.now, 60)
        self.launch.assert_called_once()

    def test_server_global_capture_binds_only_the_verified_native_lobby(self):
        import numpy as np
        from macroflow.execution.background_game_guards import BackgroundGameGuard, GuardFrame, current_background_guard
        from macroflow.services.guards import Guard, GuardService
        service = GuardService(clock=lambda: 100.)
        service.guards = [Guard('reward', {'recognize': 'image', 'region': [1372, 55, 68, 48],
            'action_module': {'module_kind': 'action'}, 'recognition_module': {'recognize': 'image'},
            'on_success_actions': [{'type': 'delay', 'ms': 1}]})]
        sources = []
        def capture(source):
            self.assertIs(source.recovery, self.recovery)
            self.assertIs(source.recovery.lobby, self.lobby)
            self.assertTrue(source.recovery.platform_supported)
            self.assertEqual(source.recovery.server_id, 12)
            return GuardFrame(np.zeros((650, 1024, 3)), (416, 0), SimpleNamespace(hwnd=11),
                              (11, 73, 'game.exe'), self.lobby)
        def ready(_lobby):
            source = current_background_guard()
            self.assertIsNotNone(source)
            sources.append(source)
            hit = service.poll()
            self.assertEqual(hit['hwnd'], 11)
            self.assertIn('_background_click', hit)
            return True
        with patch.object(BackgroundGameGuard, 'capture', capture), \
                patch.object(game_server._LobbyAccountConfirmation, 'ready', side_effect=ready), \
                patch.object(service, '_recognition', return_value=(True, {'center_x': 1385, 'center_y': 69}, 'hit')), \
                patch('macroflow.services.guards.capture_bgr') as desktop:
            self.assertTrue(self.run_launch_workflow()['ok'])
        self.assertTrue(sources)
        self.assertTrue(all(source.recovery is None for source in sources))
        self.assertIsNone(current_background_guard())
        desktop.assert_not_called()

    def test_server_guard_source_stays_unbound_for_wrong_server_or_platform(self):
        from macroflow.execution.background_game_guards import current_background_guard
        for platform, server in ((False, 12), (True, 1)):
            with self.subTest(platform=platform, server=server):
                def setup():
                    self.actual_platform, self.actual_server = platform, server
                def observe():
                    source = current_background_guard()
                    if source is not None:
                        self.assertIsNone(source.recovery)
                with patch.object(game_server._LobbyAccountConfirmation, 'ready') as ready:
                    self.assertFalse(self.run_launch_workflow(setup=setup, on_poll=observe)['ok'])
                ready.assert_not_called()
                self.assertIsNone(current_background_guard())

    def test_cold_workflow_does_not_repeat_an_uncertain_launch_or_accept_a_later_lobby(self):
        import pywintypes

        for error in (OSError('launch outcome unavailable'), RuntimeError('launch outcome unavailable'),
                      pywintypes.error(5, 'CreateProcess', 'Access denied')):
            with self.subTest(error=type(error).__name__):
                self.now = 0
                self.launch.reset_mock()

                def setup():
                    def uncertain(*_args, **_kwargs):
                        self.order.append('launch')
                        raise error

                    self.launch.side_effect = uncertain

                self.assertFalse(self.run_launch_workflow(setup=setup)['ok'])
                self.assertEqual(self.order, ['launch'])
                self.assertGreaterEqual(self.now, self.stop_at)
                self.launch.assert_called_once()
                self.recovery.bind.assert_not_called()

    def test_workflow_pause_during_warning_defers_close_and_preserves_wait_budget(self):
        paused = False

        def pause_once(*args):
            nonlocal paused
            if not paused:
                self.playback.player.pause()
                paused = True
            return self.read_static_text(*args)

        def resume_on_next_wait():
            if self.playback.player.paused:
                self.post.assert_not_called()
                self.now += 75
                self.stop_at += 75
                self.playback.player._total_pause_seconds += 75
                self.playback.player.resume()

        self.read.side_effect = pause_once
        self.assertTrue(self.run_launch_workflow(on_poll=resume_on_next_wait)['ok'])
        self.assertEqual(self.order, ['launch', 'warning', 'cleanup'])
        self.assertFalse(any('60 秒' in event.get('text', '') for event in self.events))

    def test_workflow_stop_during_warning_prevents_closing_or_advancing(self):
        def cancel(*args):
            self.playback.player.stop_event.set()
            return self.read_static_text(*args)

        self.read.side_effect = cancel
        self.assertFalse(self.run_launch_workflow()['ok'])
        self.assertEqual(self.order, ['launch'])
        self.post.assert_not_called()
        self.recovery.bind.assert_not_called()


class ServerAccountTransportTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.stopped = False
        self.paused = False
        self.enterContext(patch.object(game_server, 'time', monotonic=lambda: self.now))
        self.enterContext(patch.object(game_server, 'game_launch_interrupted', return_value=False))
        self.first = Mock(transport_usable=True, adventure_user_id=None,
                          master_socket=None, master_probe_status='等待大厅通信')
        self.second = Mock(transport_usable=True, adventure_user_id=501,
                           master_probe_status='已确认账号连接')
        self.first.connect.side_effect = game_server.LobbyAttachTransportError('secret transport detail')
        self.factory = self.enterContext(patch.object(
            game_server, 'RoomCreationBridge', side_effect=[self.first, self.second]))
        self.confirmation = game_server._LobbyAccountConfirmation(
            lambda: self.stopped, lambda _: not self.paused, lambda: 0.)
        self.lobby = Mock(pid=73, **{'create_time.return_value': 1001.})

    def test_transport_failure_allows_one_later_attach_without_cancelling_confirmation(self):
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertFalse(self.confirmation.failed)
        self.assertFalse(self.confirmation.stop.is_set())
        self.first.close.assert_called_once_with(detach_timeout=0.)
        self.assertTrue(self.confirmation.ready(self.lobby))
        self.assertEqual(self.factory.call_count, 2)
        self.first.send.assert_not_called()
        self.second.send.assert_not_called()
        self.assertEqual(self.second.connect.call_args.kwargs['expected_identity'], (73, 1001.))

    def test_second_transport_failure_is_terminal_and_does_not_leak_exception_details(self):
        self.second.connect.side_effect = game_server.LobbyAttachTransportError('secret again')
        for _ in range(5):
            self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertTrue(self.confirmation.failed)
        self.assertEqual(self.factory.call_count, 2)
        self.assertIn('重启 MacroFlow', self.confirmation.status)
        self.assertIn('LobbyAttachTransportError', self.confirmation.status)
        self.assertNotIn('secret', self.confirmation.status)
        self.assertFalse(self.confirmation.stop.is_set())

    def test_retry_cannot_attach_after_stop_pause_deadline_or_identity_change(self):
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.stopped = True
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.stopped, self.paused = False, True
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.paused = False
        other = Mock(pid=73, **{'create_time.return_value': 1002.})
        self.assertFalse(self.confirmation.ready(other))
        self.now = game_server.LOBBY_WAIT_LIMIT_SECONDS
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertEqual(self.factory.call_count, 1)

    def test_untyped_attach_failure_is_not_retried(self):
        self.first.connect.side_effect = RuntimeError('sensitive detail')
        for _ in range(3):
            self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertEqual(self.factory.call_count, 1)
        self.assertIn('挂接大厅通信失败（RuntimeError）', self.confirmation.status)
        self.assertNotIn('sensitive', self.confirmation.status)

    def test_query_failure_is_not_retried_or_reattached(self):
        self.first.connect.side_effect = None
        self.first.probe_master.side_effect = RuntimeError('uncertain request')
        for _ in range(3):
            self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertEqual(self.factory.call_count, 1)
        self.first.connect.assert_called_once()
        self.first.probe_master.assert_called_once()
        self.assertTrue(self.confirmation.failed)

    def test_direct_login_reports_disconnect_separately_and_redacts_other_errors(self):
        from macroflow.execution.player.apps import AppsMixin
        from macroflow.execution.background_game_actions import GameConnectionLost

        with TemporaryDirectory() as directory:
            vault = Mock()
            vault.resolve_account.return_value = {'id': 'fixture'}
            vault.detect_game_dir.return_value = directory
            vault.launch_account.return_value = {
                'message': 'fixture launch', 'pid': 123, 'mode': 'session', 'server_id': 1,
            }
            player = Mock(stop_event=Event(), _guard_handling_seconds=0.)
            for error, expected in (
                (GameConnectionLost('private disconnect detail'), '大厅确认未完成，按断线处理'),
                (RuntimeError('secret detail'), '等待发生异常：RuntimeError'),
            ):
                with (
                    self.subTest(error=type(error).__name__),
                    patch('macroflow.services.ssjj_accounts.SSJJAccountVault', return_value=vault),
                    patch('macroflow.execution.workspace_instance.current_workspace', return_value=None),
                    patch.object(game_server, 'enter_game_server', side_effect=error),
                ):
                    player._log_event.reset_mock()
                    with self.assertRaises(type(error)) as raised:
                        AppsMixin._execute_ssjj_account_login(player, {'close_existing': False})
                    self.assertIs(raised.exception, error)
                    text = player._log_event.call_args.args[0]
                    self.assertIn(expected, text)
                    self.assertNotIn('detail', text)
                    if isinstance(error, GameConnectionLost):
                        self.assertNotIn('等待发生异常', text)

    def test_exhausted_attach_failure_keeps_configured_timeout_and_reports_reason(self):
        self.second.connect.side_effect = game_server.LobbyAttachTransportError('private detail')
        self.confirmation.ready(self.lobby)
        self.confirmation.ready(self.lobby)

        def wait(seconds):
            self.now += seconds
            return True

        with TemporaryDirectory() as directory:
            recovery = Mock(directory=Path(directory), client_entry=Path(directory) / 'MicroClient.exe')
            warning = Mock(pending=None, close_unqueued=False)
            warning.step.return_value = False
            with (
                patch.object(game_server, 'AdventureLoginCache'),
                patch.object(game_server, 'current_workspace', return_value=None),
                patch.object(game_server, 'game_processes', return_value=[]),
                patch.object(game_server, '_starting_client', return_value=None),
                patch.object(game_server, 'scaling_warning_owners', return_value={}),
                patch.object(game_server, 'ScalingWarningCloser', return_value=warning),
                patch.object(game_server, 'launch_on_user_desktop') as launch,
            ):
                with self.assertRaises(game_server.GameConnectionLost) as raised:
                    game_server._wait_for_server(
                        recovery, 1, stopped=lambda: False, wait=wait, progress=Mock(),
                        paused_seconds=lambda: 0., existing_client_only=True,
                        confirmation=self.confirmation)
                self.assertEqual(self.now, game_server.LOBBY_WAIT_LIMIT_SECONDS)
                self.assertIn('本地大厅挂接连接异常', str(raised.exception))
                self.assertIn('重启 MacroFlow', str(raised.exception))
                self.assertNotIn('private detail', str(raised.exception))
                launch.assert_not_called()


class ServerAccountDetachTests(unittest.TestCase):
    def setUp(self):
        from macroflow.execution import adventure_background_guard

        self.now = 0.
        self.stopped = False
        self.paused = False
        self.release = Event()
        self.addCleanup(self.release.set)
        self.session = Mock()
        self.session.detach.side_effect = lambda: self.release.wait(2)
        self.bridge = game_server.RoomCreationBridge(Mock(), require_unity=False)

        def connect(*args, **kwargs):
            self.bridge.pid = 73
            self.bridge.session = self.session
            self.bridge.script = Mock()
            self.bridge.master_socket = 'fixture-master'
            self.bridge.socket_tokens['fixture-master'] = 1
            self.bridge._adventure_user = (self.bridge._normal_account(), '501')

        self.bridge.connect = Mock(side_effect=connect)
        self.enterContext(patch.object(game_server, 'RoomCreationBridge', return_value=self.bridge))
        self.enterContext(patch.object(game_server, 'time', monotonic=lambda: self.now))
        self.enterContext(patch.object(game_server, 'game_launch_interrupted', return_value=False))
        self.enterContext(patch.object(adventure_background_guard, 'BATTLE_DETACH_WAIT_SECONDS', .001))
        self.confirmation = game_server._LobbyAccountConfirmation(
            lambda: self.stopped, lambda _seconds: not self.paused, lambda: 0.)
        self.lobby = Mock(pid=73, **{'create_time.return_value': 1001.})

    def complete_detach(self):
        detach = self.bridge._retiring_detach
        self.release.set()
        self.assertTrue(detach._finished.wait(1), 'fixture detach worker did not finish')

    def test_account_confirmation_waits_for_the_same_native_detach_then_advances(self):
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertFalse(self.confirmation.confirmed)
        self.complete_detach()
        self.assertTrue(self.confirmation.ready(self.lobby))
        self.assertIsNone(self.bridge._retiring_session)
        self.assertTrue(self.confirmation.confirmed)
        self.session.detach.assert_called_once()

    def test_repeated_pending_detach_keeps_the_account_unconfirmed_without_reattach(self):
        for _ in range(3):
            self.assertFalse(self.confirmation.ready(self.lobby))
            self.assertFalse(self.confirmation.confirmed)
        self.complete_detach()
        self.assertTrue(self.confirmation.ready(self.lobby))
        self.bridge.connect.assert_called_once()
        self.session.detach.assert_called_once()

    def test_completed_detach_does_not_override_stop_pause_identity_or_deadline(self):
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.complete_detach()
        self.stopped = True
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.stopped = False
        self.paused = True
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.paused = False
        self.lobby.create_time.return_value = 1002.
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.lobby.create_time.return_value = 1001.
        self.now = 120.
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertFalse(self.confirmation.confirmed)

    def test_detach_runtime_failure_stays_unconfirmed(self):
        self.session.detach.side_effect = RuntimeError('fixture detach error')
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.complete_detach()
        self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertTrue(self.confirmation.failed)
        self.assertFalse(self.confirmation.confirmed)

    def test_cleanup_observes_native_completion_even_after_bridge_closed(self):
        from macroflow.execution.adventure_bridge import LobbyDetachPending

        self.assertFalse(self.confirmation.ready(self.lobby))
        self.assertTrue(self.bridge.closed)
        with self.assertRaises(LobbyDetachPending):
            self.confirmation.close()
        self.complete_detach()
        self.confirmation.close()
        self.assertIsNone(self.bridge._retiring_session)
        self.session.detach.assert_called_once()

    def test_server_binding_is_published_only_after_native_detach_completes(self):
        directory = Path('C:/fixture-game').resolve()
        client_path = directory / 'MicroClient64' / 'MicroClient.exe'
        client = Mock(pid=71, **{
            'is_running.return_value': True, 'create_time.return_value': 1000.,
            'exe.return_value': str(client_path), 'ppid.return_value': 8,
            'cmdline.return_value': [str(client_path)],
        })
        self.lobby.exe.return_value = str(directory / 'Lobby' / 'AirLobbyPreloader.exe')
        self.lobby.is_running.return_value = True
        recovery = Mock(directory=directory, client_entry=client_path, desktop=None,
                        client=client, lobby=self.lobby, platform_supported=True, server_id=1)
        polls = []

        def processes(names):
            return ([client] if 'microclient.exe' in names else []) + (
                [self.lobby] if 'airlobbypreloader.exe' in names else [])

        def wait(seconds):
            if seconds:
                self.now += seconds
                if self.bridge._retiring_detach is not None:
                    publish.assert_not_called()
                    polls.append(self.bridge._retiring_session)
                    self.complete_detach()
            return self.now < 3

        with (patch.object(game_server, 'AdventureLoginCache'),
              patch.object(game_server, 'current_workspace', return_value=None),
              patch.object(game_server, 'game_processes', side_effect=processes),
              patch.object(game_server, 'scaling_warning_owners', return_value={}),
              patch.object(game_server, 'game_focus_protection_enabled', return_value=False),
              patch.object(game_server, 'publish_game_binding') as publish,
              patch.object(game_server, 'launch_on_user_desktop') as launch):
            game_server._wait_for_server(recovery, 1, stopped=lambda: self.stopped, wait=wait,
                                         progress=Mock(), paused_seconds=lambda: 0.,
                                         existing_client_only=True, confirmation=self.confirmation)
        self.assertEqual(len(polls), 1)
        self.assertIs(polls[0], self.session)
        self.assertTrue(self.confirmation.confirmed)
        self.assertIsNone(self.bridge._retiring_session)
        publish.assert_called_once_with(recovery)
        launch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
