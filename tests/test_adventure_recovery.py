import threading
import unittest
import winreg
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution import adventure_recovery
from macroflow.execution.adventure_recovery import (
    AdventureRecovery, classify_page, close_windows, resume_url, stall_seconds_value, window_snapshot,
)


def process(pid, name, path, parent=None):
    p = Mock(pid=pid)
    p.name.return_value = name
    p.exe.return_value = str(path)
    p.parent.return_value = parent
    p.is_running.return_value = True
    p.create_time.return_value = pid + 100
    p.children.return_value = []
    p.threads.return_value = []
    return p


class AdventureRecoveryTests(unittest.TestCase):
    def test_cold_launch_and_restart_use_launcher_dpi_profile_on_either_desktop(self):
        for operation in ('launch', 'restart'):
            for user_desktop in (False, True):
                with self.subTest(operation=operation, user_desktop=user_desktop):
                    recovery, *_, launcher = self.fixture()
                    recovery.desktop = None
                    with (patch.object(adventure_recovery, 'os', SimpleNamespace(environ={
                              **adventure_recovery.os.environ, '__COMPAT_LAYER': 'Win7RTM HIGHDPIAWARE'})),
                          patch.object(winreg, 'OpenKey'),
                          patch.object(winreg, 'QueryValueEx', return_value=(
                              '~ PERPROCESSSYSTEMDPIFORCEOFF DPIUNAWARE RUNASADMIN', winreg.REG_SZ)) as query,
                          patch.object(recovery, '_close_processes'),
                          patch.object(recovery, 'starting_clients', return_value=[]),
                          patch('macroflow.execution.adventure_recovery.BackgroundDesktop') as desktop,
                          patch('macroflow.execution.adventure_recovery.launch_on_user_desktop') as foreground):
                        getattr(recovery, operation)(threading.Event(), threading.RLock(),
                                                     lobby_on_user_desktop=user_desktop)
                    launch = foreground if user_desktop else desktop.return_value.start
                    launch.assert_called_once()
                    self.assertEqual(launch.call_args.kwargs['env']['__COMPAT_LAYER'],
                                     'Win7RTM PERPROCESSSYSTEMDPIFORCEOFF DPIUNAWARE')
                    query.assert_called_once()
                    self.assertEqual(query.call_args.args[1], str(launcher))

    def test_cancel_during_launcher_profile_read_skips_client_launch(self):
        recovery, *_ = self.fixture()
        recovery.desktop = None
        stopped = threading.Event()

        def query(_key, _name):
            stopped.set()
            return 'DPIUNAWARE', winreg.REG_SZ

        with (patch.object(winreg, 'OpenKey'),
              patch.object(winreg, 'QueryValueEx', side_effect=query),
              patch.object(recovery, 'starting_clients', return_value=[]),
              patch('macroflow.execution.adventure_recovery.launch_on_user_desktop') as launch,
              self.assertRaises(InterruptedError)):
            recovery.launch(stopped, threading.RLock(), lobby_on_user_desktop=True)
        launch.assert_not_called()

    def test_restart_diagnostics_distinguish_launcher_lobby_and_unreadable_process(self):
        import psutil
        r = AdventureRecovery()
        r.root = process(11, 'WDlauncher.exe', 'launcher.exe')
        r.client = process(12, 'MicroClient.exe', 'client.exe')
        r.lobby = process(13, 'AIRLobbyPreloader.exe', 'lobby.exe')
        r.lobby.is_running.return_value = False
        detail = r.process_summary()
        self.assertIn('启动器 PID=11 存活', detail)
        self.assertIn('微端 PID=12 存活', detail)
        self.assertIn('大厅 PID=13 已退出或PID已复用', detail)
        r.root.is_running.side_effect = psutil.AccessDenied(11)
        self.assertIn('启动器 PID=11 检查失败', r.process_summary())

    def test_hd_launcher_ancestor_and_unity_lobby_are_closed_before_cache(self):
        r, main, client, lobby, *_ = self.fixture()
        hd = r.directory / 'HD_WDlauncher.exe'
        hd.touch()
        main.name.return_value, main.exe.return_value = 'HD_WDlauncher.exe', str(hd)
        unity = process(9, 'UnityLobby.exe', r.directory / 'UnityLobby' / '21' / 'UnityLobby.exe', main)
        main.children.return_value = [client, lobby, unity]
        with patch('psutil.Process', return_value=lobby):
            r.bind(lobby.pid)
        self.assertIs(r.root, main)
        with patch.object(r, '_close_processes') as close, \
                patch.object(r, 'starting_clients', return_value=[]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start'):
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual({p.pid for p in close.call_args_list[0].args[0]}, {1, 2, 3, 9})

    def test_late_private_child_is_drained_before_cache_and_launch(self):
        r, *_ = self.fixture()
        child = process(9, 'UnityLobby.exe', r.directory / 'UnityLobby' / '21' / 'UnityLobby.exe')
        r.desktop = Mock()
        r.desktop.owns_process.return_value = True
        events = []
        r.desktop.start.side_effect = lambda *a, **kw: events.append('launch')
        remaining = [child]
        def close(members, stopped):
            events.append([p.pid for p in members])
            remaining[:] = [p for p in remaining if p not in members]
        with patch.object(r, '_close_processes', side_effect=close), \
                patch.object(r, 'starting_clients', side_effect=lambda: list(remaining)):
            r.restart(threading.Event(), threading.RLock(), before_launch=lambda: events.append('cache'))
        self.assertEqual(events[-3:], [[9], 'cache', 'launch'])

    def test_foreign_remaining_instance_is_reported_without_closing_it(self):
        r, *_ = self.fixture()
        foreign = process(99, 'MicroClient.exe', r.directory / 'MicroClient64' / 'MicroClient.exe')
        r.desktop = Mock()
        r.desktop.owns_process.return_value = False
        with patch.object(r, '_close_processes') as close, \
                patch.object(r, 'starting_clients', return_value=[foreign]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            with self.assertRaisesRegex(RuntimeError, '99'):
                r.restart(threading.Event(), threading.RLock())
        self.assertEqual(close.call_count, 1)
        foreign.terminate.assert_not_called()
        launch.assert_not_called()

    def test_native_invalid_desktop_handle_is_not_silently_empty(self):
        from macroflow.execution.adventure_recovery import _windows_for
        with self.assertRaisesRegex(RuntimeError, '后台桌面'):
            _windows_for({3}, Mock(handle=-1))

    def test_close_cleans_only_owned_background_game_before_releasing_desktop(self):
        r, main, client, lobby, foreign, guard, _ = self.fixture()
        r.desktop = Mock()
        r.launched = Mock()
        r.desktop.owns_process.side_effect = lambda p: p.pid in (1, 2, 3)
        events = []
        r.desktop.close.side_effect = lambda: events.append('desktop closed')
        with patch('macroflow.execution.adventure_recovery.game_processes', side_effect=[[main, client, lobby, foreign], []]), \
                patch.object(r, '_close_processes', side_effect=lambda members, stopped: events.append([p.pid for p in members])):
            r.close()
        self.assertEqual(events, [[1, 2, 3], 'desktop closed'])
        foreign.terminate.assert_not_called()
        guard.terminate.assert_not_called()
        self.assertIsNone(r.desktop)

    def test_empty_background_desktop_is_not_an_enumeration_error(self):
        from macroflow.execution.adventure_recovery import _windows_for
        api = Mock()
        api.EnumDesktopWindows.return_value = False
        with patch('macroflow.input.wininput.user32', api), patch('macroflow.execution.adventure_recovery._desktop_user32', api), patch('ctypes.get_last_error', return_value=0):
            self.assertEqual(_windows_for({3}, Mock(handle=42)), {})

    def test_background_desktop_creation_failure_never_launches_in_foreground(self):
        r, *_ = self.fixture()
        r.desktop = None
        with patch('macroflow.execution.adventure_recovery.BackgroundDesktop',
                   side_effect=RuntimeError('后台桌面不可用')), \
                patch('win32process.CreateProcess') as create, self.assertRaises(RuntimeError):
            r._launch(threading.Event())
        create.assert_not_called()
        self.assertIsNone(r.launched)

    def startup_scaling_warning(self):
        recovery, _, client, lobby, *_ = self.fixture()
        started = Mock(pid=client.pid, **{'poll.return_value': None})
        recovery.launched = started
        recovery.waiting_until = 180.0
        self.enterContext(patch('psutil.Process', return_value=client))
        wininput = 'macroflow.input.wininput'
        warning = Mock(class_name='#32770', title='Warning', process_path=client.exe())
        self.enterContext(patch(f'{wininput}.get_window_info', return_value=warning))
        self.enterContext(patch(f'{wininput}.user32.IsWindowVisible', return_value=True))
        self.enterContext(patch(f'{wininput}.user32.IsWindow', return_value=True))
        self.enterContext(patch(f'{wininput}.user32.GetAncestor', return_value=90))
        self.enterContext(patch('win32gui.FindWindowEx', side_effect=lambda hwnd, after, *_: 91 if not after else 0))
        self.enterContext(patch('win32process.GetWindowThreadProcessId', return_value=(5, client.pid)))
        body = ('经检测您的操作系统显示比例被放大到175%，请修改操作系统显示比例为100%或者125%后，'
                '注销或重启电脑，如仍有问题联系4399咨询解决。')

        def get_text(hwnd, message, capacity, buffer, flags, timeout, count):
            buffer.value = body
            count._obj.value = len(body)
            return 1

        read = self.enterContext(patch(f'{wininput}.user32.SendMessageTimeoutW', side_effect=get_text))
        post = self.enterContext(patch(f'{wininput}.user32.PostMessageW', return_value=True))
        windows = self.enterContext(patch('macroflow.execution.adventure_recovery._windows_for',
                                          side_effect=lambda pids, desktop: {90: client.pid}
                                          if desktop is recovery.desktop and client.pid in pids else {}))
        return recovery, client, lobby, started, windows, read, post

    def test_startup_poll_closes_the_owned_warning_only_once(self):
        recovery, *_, post = self.startup_scaling_warning()
        stopped = threading.Event()
        recovery.poll_startup_scaling_warning(stopped.is_set)
        recovery.poll_startup_scaling_warning(stopped.is_set)
        post.assert_called_once_with(90, 0x0010, 0, 0)

    def test_startup_poll_scopes_window_search_to_own_installation_and_process_tree(self):
        recovery, client, lobby, _, windows, _, post = self.startup_scaling_warning()
        alien = process(15, 'WDlauncher.exe', recovery.directory.parent / 'other-install' / 'WDlauncher.exe')
        client.children.return_value = [lobby, alien]
        windows.side_effect = None
        windows.return_value = {}
        recovery.poll_startup_scaling_warning(threading.Event().is_set)
        windows.assert_called_once_with({client.pid, lobby.pid}, recovery.desktop)
        post.assert_not_called()

    def test_startup_poll_does_not_close_a_dialog_if_launch_ends_while_reading(self):
        recovery, _, _, started, _, read, post = self.startup_scaling_warning()
        get_text = read.side_effect

        def exit_during_read(*args):
            started.poll.return_value = 0
            return get_text(*args)

        read.side_effect = exit_during_read
        recovery.poll_startup_scaling_warning(threading.Event().is_set)
        read.assert_called_once()
        post.assert_not_called()

    def test_startup_poll_does_not_close_a_dialog_if_cancelled_while_reading(self):
        recovery, _, _, _, _, read, post = self.startup_scaling_warning()
        stopped = threading.Event()
        get_text = read.side_effect

        def stop_during_read(*args):
            stopped.set()
            return get_text(*args)

        read.side_effect = stop_during_read
        recovery.poll_startup_scaling_warning(stopped.is_set)
        read.assert_called_once()
        post.assert_not_called()

    def check_startup_poll_interruption_during_text_read(self, interrupt, *, paused=None):
        from macroflow.execution.adventure_plugin import AdventureRoomPlugin
        from macroflow.execution.adventure_rooms import RoomPolicy

        recovery, _, _, _, _, read, post = self.startup_scaling_warning()
        plugin = AdventureRoomPlugin(object(), RoomPolicy({'chapters': [], 'difficulties': {}}), paused=paused)
        plugin.recovery = recovery
        plugin.session.running = True
        get_text = read.side_effect

        def interrupt_during_read(*args):
            interrupt(recovery)
            return get_text(*args)

        read.side_effect = interrupt_during_read
        with patch('macroflow.execution.adventure_plugin.game_processes', return_value=[]), \
                patch.object(plugin, '_release_game_resources'), \
                patch.object(plugin, 'tick', side_effect=lambda _: plugin.closed.set()):
            plugin.run()
        read.assert_called_once()
        post.assert_not_called()

    def test_startup_poll_defers_closing_when_pause_source_changes_during_text_read(self):
        paused = threading.Event()
        self.check_startup_poll_interruption_during_text_read(lambda recovery: paused.set(), paused=paused.is_set)

    def test_startup_poll_defers_closing_when_private_desktop_requests_stop_during_text_read(self):
        self.check_startup_poll_interruption_during_text_read(
            lambda recovery: setattr(recovery.desktop, 'f12_requested', True))

    def test_startup_poll_ignores_a_manually_started_client(self):
        recovery, _, _, _, windows, _, post = self.startup_scaling_warning()
        recovery.launched = None
        recovery.poll_startup_scaling_warning(threading.Event().is_set)
        windows.assert_not_called()
        post.assert_not_called()

    def test_startup_warning_tracking_resets_for_new_launch(self):
        recovery, client, _, _, _, _, post = self.startup_scaling_warning()
        stopped = threading.Event()
        recovery.poll_startup_scaling_warning(stopped.is_set)
        next_launch = Mock(pid=client.pid, **{'poll.return_value': None})
        recovery.desktop = None
        with patch.object(recovery, 'starting_clients', return_value=[]), \
                patch('macroflow.execution.adventure_recovery.launch_on_user_desktop', return_value=next_launch):
            recovery._launch(stopped, lobby_on_user_desktop=True)
        recovery.poll_startup_scaling_warning(stopped.is_set)
        self.assertEqual(post.call_count, 2)

    def test_background_window_enumeration_uses_owned_desktop(self):
        from macroflow.execution.adventure_recovery import _windows_for
        api = Mock()
        api.EnumDesktopWindows.side_effect = lambda desktop, callback, param: callback(11, param)
        api.GetWindowThreadProcessId.side_effect = lambda hwnd, out: setattr(out._obj, 'value', 3)
        desktop = Mock(handle=42)
        with patch('macroflow.input.wininput.user32', api), patch('macroflow.execution.adventure_recovery._desktop_user32', api):
            self.assertEqual(_windows_for({3}, desktop), {11: 3})
        api.EnumWindows.assert_not_called()
        self.assertEqual(api.EnumDesktopWindows.call_args.args[0], 42)

    def test_cold_launch_closes_only_orphan_chat_before_cache_and_selected_server(self):
        r, *_ = self.fixture()
        r.configure(r.directory, 12)
        path = r.directory / 'chat' / 'AirAloneChat.exe'
        path.parent.mkdir()
        path.touch()
        chat = process(77, 'AirAloneChat.exe', path)
        events = []
        with patch.object(r, 'starting_clients', side_effect=[[chat], [], []]), \
                patch('macroflow.execution.adventure_recovery.close_windows', side_effect=lambda pids, **kw: events.append(('close', pids))), \
                patch.object(r, '_wait_for_exit', return_value=[]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            r.launch(threading.Event(), threading.RLock(), before_launch=lambda: events.append(('cache',)))
        self.assertEqual(events, [('close', [77]), ('cache',)])
        self.assertEqual(launch.call_args.args[0][1], 'https://my.4399.com/yxssjj/wd?atonce=12')

    def test_chat_with_live_game_ancestor_or_wrong_path_is_not_closed(self):
        for relative, parent_name in [('chat/AirAloneChat.exe', 'MicroClient.exe'),
                                      ('other/AirAloneChat.exe', 'explorer.exe')]:
            with self.subTest(relative=relative):
                r, *_ = self.fixture()
                parent = process(8, parent_name, r.directory.parent / parent_name)
                chat = process(77, 'AirAloneChat.exe', r.directory / relative, parent)
                with patch.object(r, 'starting_clients', return_value=[chat]), \
                        patch('macroflow.execution.adventure_recovery.close_windows') as close, \
                        patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
                    with self.assertRaises(RuntimeError):
                        r.launch(threading.Event(), threading.RLock())
                close.assert_not_called()
                launch.assert_not_called()

    def test_f12_during_orphan_chat_cleanup_prevents_cache_and_launch(self):
        r, *_ = self.fixture()
        chat = process(77, 'AirAloneChat.exe', r.directory / 'chat' / 'AirAloneChat.exe')
        stopped, cache = threading.Event(), Mock()
        with patch.object(r, 'starting_clients', return_value=[chat]), \
                patch('macroflow.execution.adventure_recovery.close_windows', side_effect=lambda _, **kw: stopped.set()), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            with self.assertRaises(InterruptedError):
                r.launch(stopped, threading.RLock(), before_launch=cache)
        cache.assert_not_called()
        launch.assert_not_called()

    def test_cold_launch_uses_selected_server_and_can_be_cancelled(self):
        r, _, client, *_ = self.fixture()
        r.configure(r.directory, 12)
        event = threading.Event()
        with patch.object(r, 'starting_clients', return_value=[]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            with self.assertRaises(InterruptedError):
                r.launch(event, threading.RLock(), before_launch=event.set)
            launch.assert_not_called()

    def test_cold_launch_checks_running_instances_before_cache_changes(self):
        r, _, client, *_ = self.fixture()
        r.configure(r.directory, 12)
        cache = Mock()
        with patch.object(r, 'starting_clients', return_value=[client]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            with self.assertRaises(RuntimeError):
                r.launch(threading.Event(), threading.RLock(), before_launch=cache)
        cache.assert_not_called()
        launch.assert_not_called()

    def test_client_before_lobby_can_be_bound_and_restarted_in_isolation(self):
        r, main, client, lobby, foreign, guard, _ = self.fixture()
        r.configure(r.directory, 12)
        r.bind_starting_client(client)
        with patch('macroflow.execution.adventure_recovery.close_windows') as close, \
                patch.object(r, '_wait_for_exit', return_value=[]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(set(close.call_args.args[0]), {1, 2, 3})
        self.assertEqual(launch.call_args.args[0][1], 'https://my.4399.com/yxssjj/wd?atonce=12')
        foreign.terminate.assert_not_called()
        guard.terminate.assert_not_called()

    def test_cache_hook_runs_only_after_exit_and_before_launch(self):
        r, *_ = self.fixture()
        events = []
        with patch('macroflow.execution.adventure_recovery.close_windows', side_effect=lambda _, **kw: events.append('close')), \
                patch.object(r, '_wait_for_exit', side_effect=lambda *a: events.append('exited') or []), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start', side_effect=lambda *a, **kw: events.append('launch')):
            r.restart(threading.Event(), threading.RLock(), before_launch=lambda: events.append('cache'))
        self.assertEqual(events, ['close', 'exited', 'exited', 'cache', 'launch'])

    def test_cache_hook_failure_never_starts_a_new_game(self):
        r, *_ = self.fixture()
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch, \
                self.assertRaises(RuntimeError):
            r.restart(threading.Event(), threading.RLock(), before_launch=Mock(side_effect=RuntimeError('cache failed')))
        self.assertEqual(launch.call_count, 0)
        self.assertEqual(r.page, 'unknown')

    def test_native_close_enumerates_hidden_children_and_excludes_other_pids(self):
        api = Mock()
        api.EnumWindows.side_effect = lambda callback, param: callback(10, param)
        def children(hwnd, callback, param):
            callback(11, param)
            callback(12, param)
        api.EnumChildWindows.side_effect = children
        def owner(hwnd, output):
            output._obj.value = {10: 99, 11: 3, 12: 4}[int(hwnd)]
        api.GetWindowThreadProcessId.side_effect = owner
        with patch('macroflow.input.wininput.user32', api):
            close_windows([3])
        api.PostMessageW.assert_called_once_with(11, 0x0010, 0, 0)
        api.IsWindowVisible.assert_not_called()

    def test_window_snapshot_distinguishes_hidden_air_child_from_minimization(self):
        api = Mock()
        def rectangle(hwnd, output):
            output._obj.right, output._obj.bottom = 1024, 768
            return True
        api.GetClientRect.side_effect = rectangle
        api.IsWindowVisible.side_effect = lambda hwnd: hwnd == 12
        api.GetAncestor.return_value = 12
        api.IsIconic.return_value = False
        api.IsHungAppWindow.return_value = False
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={11: 3, 12: 2}), \
                patch('macroflow.input.wininput.user32', api):
            state = window_snapshot(3, 2)
            self.assertEqual(state, {'hall_visible': False, 'client_visible': True,
                                     'minimized': False, 'hung': False})
            api.IsIconic.return_value = True
            self.assertTrue(window_snapshot(3, 2)['minimized'])

    def test_page_classification_uses_windows_and_battle_facts(self):
        base = dict(phase='idle', battle_exists=False, battle_loaded=False, master=True, rpg=True,
                    windows={'hall_visible': True, 'client_visible': True, 'minimized': False, 'hung': False})
        self.assertEqual(classify_page(**base), 'adventure')
        base['windows']['hall_visible'] = False
        self.assertEqual(classify_page(**base), 'client_loading')
        base['windows']['minimized'] = True
        self.assertEqual(classify_page(**base), 'minimized')
        base['battle_exists'] = True
        self.assertEqual(classify_page(**base), 'battle_loading')
        base['battle_loaded'] = True
        self.assertEqual(classify_page(**base), 'battle')
        base['phase'] = 'exiting'
        self.assertEqual(classify_page(**base), 'returning')

    def test_missing_window_evidence_never_claims_a_specific_page(self):
        self.assertEqual(classify_page(phase='idle', battle_exists=False, battle_loaded=False,
                                       master=True, rpg=True, windows={}), 'unknown')

    def test_minimized_unresponsive_or_hidden_background_client_does_not_trigger_restart(self):
        base = dict(phase='idle', battle_exists=False, battle_loaded=False, master=True, rpg=True)
        for windows in ({'minimized': True, 'hung': True, 'client_visible': True, 'hall_visible': False},
                        {'minimized': False, 'hung': True, 'client_visible': False, 'hall_visible': False}):
            page = classify_page(**base, windows=windows)
            recovery = AdventureRecovery()
            recovery.record_page(page, 0)
            self.assertFalse(recovery.stalled(1000, 90))

    def test_failed_rebind_removes_old_process_identity(self):
        r, *_ = self.fixture()
        desktop = r.desktop = Mock()
        bad = process(90, 'Other.exe', Path('X:/Other.exe'))
        with patch('psutil.Process', return_value=bad), self.assertRaises(RuntimeError):
            r.bind(90)
        self.assertIsNone(r.root)
        self.assertIsNone(r.lobby)
        self.assertIsNone(r.desktop)
        desktop.close.assert_called_once()

    def test_old_process_remaining_prevents_launch(self):
        r, main, *_ = self.fixture()
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[main]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch, self.assertRaisesRegex(RuntimeError, '尚未完全退出'):
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(launch.call_count, 0)

    def test_only_continuous_confirmed_transition_times_out(self):
        r = AdventureRecovery()
        r.record_page('client_loading', 0)
        self.assertFalse(r.stalled(89, 90))
        r.record_page('minimized', 89)
        r.record_page('client_loading', 100)
        self.assertFalse(r.stalled(189, 90))
        self.assertTrue(r.stalled(190, 90))
        r.record_page('adventure', 191)
        self.assertFalse(r.stalled(1000, 90))

    def test_confirmed_return_to_lobby_transition_has_a_stall_deadline(self):
        r = AdventureRecovery()
        r.record_page('returning', 10)
        self.assertFalse(r.stalled(29, 20))
        self.assertTrue(r.stalled(30, 20))
        r.waiting_until = 200
        self.assertFalse(r.stalled(100, 20))
        r.waiting_until = None
        r.record_page('adventure', 101)
        self.assertFalse(r.stalled(1000, 20))

    def test_battle_and_initial_unknown_state_never_use_return_timeout(self):
        for page in ('battle', 'battle_loading', 'unknown', 'minimized'):
            with self.subTest(page=page):
                r = AdventureRecovery()
                r.record_page(page, 10)
                self.assertFalse(r.stalled(1000, 20))

    def fixture(self):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        launcher = root / 'WDlauncher.exe'
        launcher.touch()
        (root / 'platform.ini').write_text('[platform]\nname=4399\n', encoding='utf8')
        main = process(1, 'WDlauncher.exe', launcher)
        main.cmdline.return_value = [str(launcher), 'lobby:{"serverId":1}']
        client = process(2, 'MicroClient.exe', root / 'MicroClient64' / 'MicroClient.exe', main)
        client_path = root / 'MicroClient64' / 'MicroClient.exe'
        client_path.parent.mkdir()
        client_path.touch()
        client.cmdline.return_value = [str(client_path), 'https://my.4399.com/yxssjj/wd']
        lobby = process(3, 'AirLobbyPreloader.exe', root / 'Lobby' / 'AirLobbyPreloader.exe', client)
        foreign = process(4, 'MicroClient.exe', root.parent / 'Other' / 'MicroClient.exe', main)
        guard = process(5, 'GameMon.des', root / 'GameMon.des', main)
        main.children.return_value = [client, lobby, foreign, guard]
        r = AdventureRecovery()
        from macroflow.execution.adventure_desktop import BackgroundDesktop
        r.desktop = object.__new__(BackgroundDesktop)
        r.desktop.name, r.desktop.station, r.desktop.handle = 'MacroFlowAdventure-test', 'WinSta0', 42
        r.desktop._lock = threading.RLock()
        r.desktop._launched_roots = {}
        with patch('psutil.Process', return_value=lobby):
            r.bind(3)
        return r, main, client, lobby, foreign, guard, launcher

    def test_restart_closes_only_bound_instance_and_launches_once(self):
        r, main, client, lobby, foreign, guard, launcher = self.fixture()
        with patch('macroflow.execution.adventure_recovery.close_windows') as close, \
                patch.object(r, '_wait_for_exit', return_value=[]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(set(close.call_args.args[0]), {1, 2, 3})
        foreign.terminate.assert_not_called()
        guard.terminate.assert_not_called()
        self.assertEqual(launch.call_count, 1)
        args, kwargs = launch.call_args
        self.assertEqual(args, ([str(launcher.parent / 'MicroClient64' / 'MicroClient.exe'),
                                 'https://my.4399.com/yxssjj/wd?atonce=1'],))
        self.assertEqual(kwargs['env']['SSJJ_PLATFORM'], '4399')
        self.assertEqual(kwargs['cwd'], str(launcher.parent / 'MicroClient64'))
        self.assertEqual(r.attempts, 1)

    def test_crashed_lobby_restarts_only_surviving_original_process_tree(self):
        r, main, client, lobby, *_ = self.fixture()
        lobby.is_running.return_value = False
        main.children.return_value = [client]
        events = []
        with patch.object(r, 'starting_clients', side_effect=[[main, client], []]), \
                patch.object(r, '_close_processes', side_effect=lambda members, stopped: events.append([p.pid for p in members])), \
                patch.object(r, '_launch', side_effect=lambda stopped: events.append('launch')):
            r.restart(threading.Event(), threading.RLock(), before_launch=lambda: events.append('cache'))
        self.assertEqual(events, [[1, 2], 'cache', 'launch'])
        self.assertEqual(r.attempts, 1)

    def test_crashed_lobby_with_unrelated_or_reused_process_never_closes_or_launches(self):
        for pid in (3, 99):
            with self.subTest(pid=pid):
                r, main, client, lobby, *_ = self.fixture()
                lobby.is_running.return_value = False
                main.children.return_value = [client]
                foreign = process(pid, 'AirLobbyPreloader.exe', r.directory / 'Lobby' / 'AirLobbyPreloader.exe')
                with patch.object(r, 'starting_clients', return_value=[main, client, foreign]), \
                        patch.object(r, '_close_processes') as close, patch.object(r, '_launch') as launch:
                    with self.assertRaisesRegex(RuntimeError, '无法归属原启动器'):
                        r.restart(threading.Event(), threading.RLock())
                close.assert_not_called()
                launch.assert_not_called()

    def test_live_lobby_detached_from_original_tree_still_prevents_restart(self):
        r, main, client, *_ = self.fixture()
        main.children.return_value = [client]
        with patch.object(r, '_close_processes') as close, patch.object(r, '_launch') as launch:
            with self.assertRaisesRegex(RuntimeError, '大厅不再属于原启动器'):
                r.restart(threading.Event(), threading.RLock())
        close.assert_not_called()
        launch.assert_not_called()

    def test_restart_uses_private_desktop_even_with_legacy_normal_desktop_setting(self):
        r, main, client, lobby, foreign, guard, launcher = self.fixture()
        r.private_desktop = False
        r.desktop = None
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[]), \
                patch('macroflow.execution.adventure_recovery.BackgroundDesktop') as desktop, \
                patch('win32process.CreateProcess', return_value=(Mock(), Mock(), 77, 88)) as create:
            r.restart(threading.Event(), threading.RLock())
        self.assertIs(r.desktop, desktop.return_value)
        desktop.return_value.start.assert_called_once()
        create.assert_not_called()
        self.assertEqual(desktop.return_value.start.call_args.args[0], [
            str(launcher.parent / 'MicroClient64' / 'MicroClient.exe'),
            'https://my.4399.com/yxssjj/wd?atonce=1'])
        desktop.return_value.show.assert_not_called()

    def test_first_client_window_is_created_on_private_desktop_without_switching(self):
        r, *_ = self.fixture()
        r.private_desktop = False
        r.desktop = None
        with patch('win32service.CreateDesktop', return_value=42), \
                patch('win32service.GetProcessWindowStation', return_value=9), \
                patch('win32service.GetUserObjectInformation', return_value='WinSta0'), \
                patch('win32process.CreateProcess', return_value=(Mock(), Mock(), 77, 88)) as create, \
                patch('macroflow.execution.adventure_desktop.switch_desktop') as switch:
            r._launch(threading.Event())
        startup = create.call_args.args[8]
        self.assertTrue(startup.lpDesktop.startswith('WinSta0\\MacroFlowAdventure-'))
        self.assertEqual(r.launched.pid, 77)
        self.assertFalse(r.desktop.visible)
        switch.assert_not_called()

    def test_cold_launch_never_uses_user_desktop_when_background_creation_fails(self):
        r, *_ = self.fixture()
        r.private_desktop = False
        r.desktop = None
        with patch('macroflow.execution.adventure_recovery.BackgroundDesktop',
                   side_effect=RuntimeError('后台桌面不可用')), \
                patch('win32process.CreateProcess', return_value=(Mock(), Mock(), 77, 88)) as create, \
                self.assertRaisesRegex(RuntimeError, '后台桌面'):
            r._launch(threading.Event())
        create.assert_not_called()
        self.assertIsNone(r.launched)

    def test_resume_url_accepts_only_numeric_server_ids(self):
        self.assertEqual(resume_url(1), 'https://my.4399.com/yxssjj/wd?atonce=1')
        for value in (None, True, 0, 10000, '1&token=secret'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resume_url(value)

    def test_restarted_microclient_can_be_the_top_game_ancestor(self):
        r, main, client, lobby, *_ = self.fixture()
        client.parent.return_value = None
        client.cmdline.return_value = [client.exe(), resume_url(1)]
        client.children.return_value = [lobby]
        with patch('psutil.Process', return_value=lobby):
            r.bind(lobby.pid)
        self.assertIs(r.root, client)
        self.assertEqual(r.server_id, 1)
        with patch('macroflow.execution.adventure_recovery.close_windows') as close, \
                patch.object(r, '_wait_for_exit', return_value=[]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(set(close.call_args.args[0]), {client.pid, lobby.pid})
        self.assertEqual(launch.call_count, 1)

    def test_actual_native_server_overrides_old_auto_select_url(self):
        r, main, client, lobby, *_ = self.fixture()
        client.cmdline.return_value = [client.exe(), resume_url(2)]
        with patch('psutil.Process', return_value=lobby):
            r.bind(lobby.pid)
        self.assertEqual(r.server_id, 1)

    def test_first_restart_then_new_micro_binding_can_perform_second_restart(self):
        r, main, client, lobby, *_ = self.fixture()
        with patch('macroflow.execution.adventure_recovery.close_windows') as close, \
                patch.object(r, '_wait_for_exit', return_value=[]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            launch.return_value = Mock(pid=20)
            launch.return_value.poll.return_value = None
            r.restart(threading.Event(), threading.RLock())
            fresh_client = process(20, 'MicroClient.exe', Path(client.exe()))
            fresh_client.cmdline.return_value = [fresh_client.exe(), resume_url(1)]
            fresh_lobby = process(21, 'AirLobbyPreloader.exe', Path(lobby.exe()), fresh_client)
            fresh_client.children.return_value = [fresh_lobby]
            with patch('psutil.Process', return_value=fresh_lobby):
                r.bind(fresh_lobby.pid)
            self.assertEqual(r.server_id, 1)
            self.assertEqual(r.attempts, 1)
            r.waiting_until = None  # Controller confirmed the fresh login and room data.
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(r.attempts, 2)
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(set(close.call_args.args[0]), {20, 21})

    def test_selected_server_allows_restart_when_previous_server_is_unknown(self):
        r, *_ = self.fixture()
        r.server_id = None
        r.target_server_id = 12
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[]), patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(launch.call_args.args[0][1], 'https://my.4399.com/yxssjj/wd?atonce=12')

    def test_pid_reuse_or_cancel_prevents_any_close_or_launch(self):
        for cancelled in (False, True):
            r, main, *_ = self.fixture()
            event = threading.Event()
            if cancelled:
                event.set()
            else:
                main.is_running.return_value = False
            with patch('macroflow.execution.adventure_recovery.close_windows') as close, \
                    patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch, self.assertRaises((RuntimeError, InterruptedError)):
                r.restart(event, threading.RLock())
            close.assert_not_called()
            self.assertEqual(launch.call_count, 0)

    def test_no_launch_after_close_failure(self):
        r, main, client, *_ = self.fixture()
        client.terminate.side_effect = PermissionError()
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[client]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch, self.assertRaises(RuntimeError):
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(launch.call_count, 0)
        self.assertEqual(r.page, 'unknown')

    def test_restart_count_has_no_limit(self):
        r, *_ = self.fixture()
        r.private_desktop = False
        r.attempts = 5
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch:
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(r.attempts, 6)
        self.assertEqual(launch.call_count, 1)

    def test_cancel_during_close_never_relaunches(self):
        r, *_ = self.fixture()
        event = threading.Event()
        with patch('macroflow.execution.adventure_recovery.close_windows', side_effect=lambda _, **kw: event.set()), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch, self.assertRaises(InterruptedError):
            r.restart(event, threading.RLock())
        self.assertEqual(launch.call_count, 0)

    def test_launch_failure_resets_busy_state_and_cancel_is_checked_inside_launch_lock(self):
        r, *_ = self.fixture()
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start', side_effect=OSError()), self.assertRaises(OSError):
            r.restart(threading.Event(), threading.RLock())
        self.assertEqual(r.page, 'unknown')
        self.assertIsNone(r.waiting_until)
        event = threading.Event()
        lock = Mock()
        lock.__enter__ = Mock(side_effect=event.set)
        lock.__exit__ = Mock(return_value=False)
        with patch('macroflow.execution.adventure_recovery.close_windows'), \
                patch.object(r, '_wait_for_exit', return_value=[]), \
                patch('macroflow.execution.adventure_desktop.BackgroundDesktop.start') as launch, self.assertRaises(InterruptedError):
            r.restart(event, lock)
        self.assertEqual(launch.call_count, 0)

    def test_stall_setting_requires_whole_seconds(self):
        self.assertEqual(stall_seconds_value('20'), 20)
        self.assertEqual(stall_seconds_value('90'), 90)
        for value in (True, 0, 19, 1801, 'abc', '90.5'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                stall_seconds_value(value)
