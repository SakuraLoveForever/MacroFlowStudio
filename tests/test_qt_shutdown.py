"""Shutdown must keep cleaning up and say which step failed."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from hypothesis import given, settings, strategies as st

import psutil
from PySide6.QtCore import QEvent

from macroflow.execution.ssjj_private_rift_plugin import PrivateRiftRoomPlugin
from macroflow.execution.ssjj_rift_room_launch import RiftRoomLaunch
from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.quit_guard import PrivateRiftQuitGuard
from macroflow.ui.qt.runner import RunnerWindow


def bind_reference_commit_guard(context, *, committing=False):
    context._reference_preparation = SimpleNamespace(committing=committing)
    context.noticeRequested = mock.Mock()
    context.reject_script_reference_commit = AppContext.reject_script_reference_commit.__get__(context)
    return context


def make_context(*, failing: set[str]) -> SimpleNamespace:
    logs: list[str] = []
    calls: list[str] = []

    def step(name: str):
        def run(*_args, **_kwargs):
            calls.append(name)
            if name in failing:
                raise RuntimeError(f"{name} 失败")
        return mock.Mock(side_effect=run)

    ctx = SimpleNamespace(
        log_store=SimpleNamespace(flush=step("flush")),
        _persist_drafts=step("drafts"),
        _draft_timer=SimpleNamespace(stop=step("draft_timer")),
        close_warehouse=step("warehouse"),
        close_adventure=step("adventure"),
        close_lobby_rewards=step("lobby"),
        close_reward_service=step("rewards"),
        recovery=SimpleNamespace(cancel=step("recovery")),
        _recovery_timer=SimpleNamespace(stop=step("recovery_timer")),
        interval_plugins=SimpleNamespace(shutdown=step("plugins")),
        disconnect_monitor=SimpleNamespace(stop=step("disconnect")),
        stop_hotkeys=step("hotkeys"),
        _stop_hotkey_script=step("hotkey_script"),
        _recording_timer=SimpleNamespace(stop=step("recording_timer")),
        recording=SimpleNamespace(stop=step("recording")),
        hotkey_playback=SimpleNamespace(shutdown=step("hotkey_playback")),
        playback=SimpleNamespace(shutdown=step("playback")),
        focus_guard=SimpleNamespace(release=step("focus")),
        _append_log=logs.append,
        calls=calls,
        logs=logs,
    )
    ctx._shutdown_step = AppContext._shutdown_step.__get__(ctx)
    return ctx


class ShutdownTests(unittest.TestCase):
    def _private_rift_cleanup(self, *, prepared: bool = False, armed: bool = False):
        air = mock.Mock(pid=17, is_running=mock.Mock(return_value=True))
        micro = mock.Mock(is_running=mock.Mock(return_value=True))
        installation = SimpleNamespace(air=SimpleNamespace(process=air), micro=SimpleNamespace(process=micro))
        capture = mock.Mock(prepare=mock.Mock(return_value=True), arm=mock.Mock(return_value=True),
                            close=mock.Mock(return_value=False))
        desktop = SimpleNamespace(visible=False)
        owner = PrivateRiftRoomPlugin(SimpleNamespace())
        with (mock.patch('macroflow.execution.ssjj_rift_background.installation', return_value=installation),
              mock.patch('macroflow.execution.ssjj_rift_background.exact_endpoints',
                         return_value={'pid': air.pid, 'local': 5001, 'remote': 5002}) as endpoints,
              mock.patch('macroflow.execution.ssjj_rift_background.AirLaunchCapture', return_value=capture),
              mock.patch('macroflow.execution.ssjj_rift_background.BackgroundDesktop', return_value=desktop),
              mock.patch('macroflow.execution.ssjj_rift_background.is_private_desktop', return_value=True)):
            owner._launch = RiftRoomLaunch(air)
            if prepared or armed:
                owner._launch.prepare()
            else:
                capture.prepare.side_effect = RuntimeError('AIR capture preparation failed and detach is pending')
                with self.assertRaisesRegex(RuntimeError, 'detach is pending'):
                    owner._launch.prepare()
            endpoints.assert_called_once_with(installation)
            if armed:
                bridge, session = owner.bridge, owner.session
                bridge.pid, bridge.session = air.pid, object()
                bridge.master_socket, bridge.rpg_socket = 'master', 'rpg'
                bridge.socket_tokens.update(master=1, rpg=2)
                bridge.rpg_authenticated = True
                session.identity, session.raw_player, session.report_shard = 7, {'uid': 7}, (1, 2)
                session.running, session.phase, session.pending = True, 'joining', ('joinRpgRoom', 50)
                session.target = {'roomId': '42'}
                self.assertTrue(owner._launch.arm(bridge, session, session.target))
                owner.stop_event.set()
                session.running, session.phase, session.pending = False, 'occupied', None
                session.joined_room = session.target
                owner.thread = mock.Mock(is_alive=mock.Mock(return_value=False))
        owner._release_game_resources()
        self.assertTrue(owner.cleanup_pending)
        owner.retry_cleanup = mock.Mock()  # Keep the native detach pending across quit polls.
        context = make_context(failing=set())
        context.rift_plugin = owner
        context.playback.stop = mock.Mock()
        return context, owner, air, micro

    def test_failed_rift_preflight_no_longer_defers_quit_after_exact_process_exit(self):
        for exited_process in ('air', 'micro'):
            with self.subTest(exited_process=exited_process):
                context, owner, air, micro = self._private_rift_cleanup()
                if exited_process == 'micro':
                    context.rift_plugin = None
                    context.playback._adventure_plugin = owner
                self.assertTrue(AppContext.defer_private_rift_shutdown(context))
                context.playback._adventure_plugin = None
                (air if exited_process == 'air' else micro).is_running.return_value = False
                self.assertFalse(AppContext.defer_private_rift_shutdown(context))
                self.assertFalse(AppContext.defer_private_rift_shutdown(context))
                self.assertFalse(AppContext.defer_private_rift_shutdown(context))
                context.playback.stop.assert_called_once()
                self.assertEqual(len(context.logs), 1)
                self.assertTrue(owner.cleanup_pending)
                self.assertTrue(AppContext._rift_owns_input(context))

    def test_failed_rift_preflight_keeps_deferring_when_exit_is_unproven_or_worker_is_live(self):
        context, owner, air, micro = self._private_rift_cleanup()
        micro.is_running.side_effect = psutil.AccessDenied()
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        micro.is_running.side_effect = None
        micro.is_running.return_value = False
        owner.thread = mock.Mock(is_alive=mock.Mock(return_value=True))
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        owner.thread.is_alive.return_value = False
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))

    def test_successfully_prepared_rift_keeps_cleanup_guard_after_process_exit(self):
        context, owner, air, micro = self._private_rift_cleanup(prepared=True)
        air.is_running.return_value = False
        micro.is_running.return_value = False
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        self.assertTrue(owner.cleanup_pending)

    def test_stopped_standalone_rift_can_quit_with_only_an_armed_fence(self):
        context, owner, air, _ = self._private_rift_cleanup(armed=True)
        launch, attempt = owner._launch, owner._launch.attempt
        self.assertTrue(air.is_running())
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))
        self.assertFalse(owner.restore_pending)
        self.assertIs(owner._launch, launch)
        self.assertIs(launch.attempt, attempt)
        self.assertTrue(owner.cleanup_pending)
        self.assertTrue(AppContext._rift_owns_input(context))
        launch.background._capture.close.assert_not_called()
        launch.background._capture.reset.assert_not_called()
        context.playback.stop.assert_called_once()

    def test_host_visit_without_a_native_arm_does_not_block_quit(self):
        context, owner, _, _ = self._private_rift_cleanup(armed=True)
        launch = owner._launch
        launch.background._attempt = None  # Arm refused before reaching the native fence.
        self.assertIsNotNone(launch.attempt)
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))
        self.assertTrue(owner.cleanup_pending)
        self.assertIsNotNone(launch.attempt)

    def test_workflow_quit_waits_for_startup_and_the_exact_child_chain_to_exit(self):
        context, owner, _, _ = self._private_rift_cleanup(armed=True)
        context.rift_plugin = None
        context.playback._adventure_plugin = owner
        launch = owner._launch
        background = launch.background
        background._worker = mock.Mock(is_alive=mock.Mock(return_value=True))
        background._battle = SimpleNamespace(physically_exited=False)
        launch._bound_process = mock.Mock(is_running=mock.Mock(return_value=True))
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        context.playback._adventure_plugin = None  # The quit guard retains the original workflow owner.
        background._worker.is_alive.return_value = False
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        background._battle.physically_exited = True
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        launch._bound_process.is_running.side_effect = psutil.AccessDenied()
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        launch._bound_process.is_running.side_effect = None
        launch._bound_process.is_running.return_value = False
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))
        self.assertTrue(owner.cleanup_pending)
        self.assertTrue(AppContext._rift_owns_input(context))
        self.assertIsNotNone(launch.attempt)
        context.playback.stop.assert_called_once()

    def test_quit_with_an_armed_fence_defers_if_the_owner_cannot_prove_it_is_safe(self):
        context, owner, _, _ = self._private_rift_cleanup(armed=True)
        background = owner._launch.background
        owner.workflow_starting = True
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        owner.workflow_starting = False
        owner.thread.is_alive.return_value = True
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        owner.thread.is_alive.return_value = False
        owner._navigation = SimpleNamespace(thread=mock.Mock(is_alive=mock.Mock(return_value=True)))
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        owner._navigation = None
        background._desktop.visible = True
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        background._desktop.visible = False
        lock = mock.Mock(acquire=mock.Mock(return_value=False))
        with mock.patch.object(background, '_lock', lock):
            self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        lock.acquire.assert_called_once_with(blocking=False)
        lock.release.assert_not_called()
        with mock.patch.object(background, '_chain_exited', side_effect=OSError('cannot check chain')):
            self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))

    def test_quit_requests_normal_return_while_the_room_worker_is_active(self):
        context, owner, _, _ = self._private_rift_cleanup(armed=True)
        owner.cleanup_pending = False
        owner.stop_event.clear()
        owner.session.running = True
        owner.thread.is_alive.return_value = True
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        self.assertTrue(owner.restore_pending)
        self.assertTrue(owner.stop_event.is_set())
        owner.restore_pending = False  # The worker completed its return wait and entered teardown.
        owner.thread.is_alive.return_value = False
        owner._release_game_resources()
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))
        self.assertTrue(owner.cleanup_pending)

    def test_shutdown_cancels_players_before_native_plugin_teardown_without_waiting(self) -> None:
        ctx = make_context(failing=set())
        AppContext.shutdown(ctx)
        self.assertLess(ctx.calls.index('playback'), ctx.calls.index('adventure'))
        self.assertLess(ctx.calls.index('hotkey_playback'), ctx.calls.index('adventure'))
        self.assertLess(ctx.calls.index('focus'), ctx.calls.index('adventure'))
        ctx.playback.shutdown.assert_called_once_with(wait=False)
        ctx.hotkey_playback.shutdown.assert_called_once_with(wait=False)
        ctx.close_adventure.assert_called_once_with(wait=False)

    def test_a_failing_step_does_not_stop_the_rest_of_the_cleanup(self) -> None:
        ctx = make_context(failing={"drafts"})
        AppContext.shutdown(ctx)
        self.assertIn('focus', ctx.calls)
        self.assertEqual(len(ctx.calls), 18)
        self.assertTrue(any("保存草稿" in line for line in ctx.logs), ctx.logs)
        self.assertTrue(any("Traceback" in line for line in ctx.logs), ctx.logs)

    def test_private_shutdown_stops_cooperatively_and_retries_until_actual_release(self):
        context = make_context(failing=set())
        owner = mock.Mock(spec=PrivateRiftRoomPlugin)
        owner.current_lobby_only = owner.owns_game_resources = True
        owner.retired_lobby_exited.return_value = True
        context.rift_plugin = None
        context.playback._adventure_plugin = owner
        context.playback.stop = mock.Mock()
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        context.playback._adventure_plugin = None
        self.assertTrue(AppContext.defer_private_rift_shutdown(context))
        owner.stop.assert_called_once()
        owner.close.assert_not_called()
        context.playback.stop.assert_called_once()
        self.assertEqual(owner.retry_cleanup.call_count, 2)
        owner.owns_game_resources = False
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))

    def test_private_cleanup_blocks_conflicting_input_after_workflow_stops(self):
        owner = SimpleNamespace(current_lobby_only=True, running=False, navigation_active=False,
                                restore_pending=False, owns_game_resources=True)
        context = SimpleNamespace(rift_plugin=None, playback=SimpleNamespace(_adventure_plugin=owner))
        self.assertTrue(AppContext._rift_owns_input(context))
        owner.owns_game_resources = False
        self.assertFalse(AppContext._rift_owns_input(context))

    def test_main_window_ignores_real_close_until_native_owner_is_released(self):
        window = SimpleNamespace(_quitting=False, tray=None, _quit_guard=mock.Mock(),
                                 context=bind_reference_commit_guard(SimpleNamespace(
                                     settings={}, close_script_editors=mock.Mock(return_value=True))),
                                 _save_geometry=mock.Mock(), _shutdown=mock.Mock())
        window._quit_guard.defer.side_effect = [True, False]
        event = mock.Mock()
        MainWindow.closeEvent(window, event)
        event.ignore.assert_called_once()
        event.accept.assert_not_called()
        window._shutdown.assert_not_called()
        window.context.close_script_editors.assert_not_called()
        MainWindow.closeEvent(window, event)
        event.accept.assert_called_once()
        window._shutdown.assert_called_once()
        window.context.close_script_editors.assert_called_once_with()

    def test_main_window_keeps_running_when_script_editor_close_is_cancelled(self):
        window = SimpleNamespace(
            _quitting=False, tray=None, _quit_guard=mock.Mock(),
            context=bind_reference_commit_guard(SimpleNamespace(
                settings={}, close_script_editors=mock.Mock(return_value=False))),
            _save_geometry=mock.Mock(), _shutdown=mock.Mock())
        window._quit_guard.defer.return_value = False
        event = mock.Mock()
        MainWindow.closeEvent(window, event)
        window.context.close_script_editors.assert_called_once_with()
        event.ignore.assert_called_once()
        event.accept.assert_not_called()
        window._shutdown.assert_not_called()

    def test_shared_qt_quit_filter_retries_until_release_and_resumes_application_exit(self):
        guard = SimpleNamespace(_app=mock.Mock(), _timer=mock.Mock(), _retry_close=mock.Mock(return_value=True),
                                _close_workspace=None,
                                _context=SimpleNamespace(defer_private_rift_shutdown=mock.Mock(
                                    side_effect=[True, True, False, False])))
        guard.defer = PrivateRiftQuitGuard.defer.__get__(guard)
        guard._timer.isActive.side_effect = [False, True]
        event = mock.Mock(type=mock.Mock(return_value=QEvent.Type.Quit))
        self.assertTrue(PrivateRiftQuitGuard.eventFilter(guard, guard._app, event))
        guard._timer.start.assert_called_once()
        PrivateRiftQuitGuard._resume(guard)
        guard._retry_close.assert_not_called()
        guard._app.quit.assert_not_called()
        PrivateRiftQuitGuard._resume(guard)
        guard._retry_close.assert_called_once()
        guard._app.quit.assert_called_once()
        self.assertFalse(PrivateRiftQuitGuard.eventFilter(guard, guard._app, event))

    def test_runner_ignores_close_while_private_workflow_still_owns_resources(self):
        window = SimpleNamespace(_shutting_down=False, _quit_guard=mock.Mock(), mini=mock.Mock(), navigation_minimap=mock.Mock(),
                                 context=bind_reference_commit_guard(SimpleNamespace(
                                     settings={}, save_settings=mock.Mock(), shutdown=mock.Mock())),
                                 geometry=mock.Mock())
        window._quit_guard.defer.side_effect = [True, False]
        event = mock.Mock()
        RunnerWindow.closeEvent(window, event)
        event.ignore.assert_called_once()
        event.accept.assert_not_called()
        window.context.shutdown.assert_not_called()
        window.context.save_settings.assert_not_called()
        RunnerWindow.closeEvent(window, event)
        event.accept.assert_called_once()
        window.context.shutdown.assert_called_once()

    def test_no_private_owner_allows_normal_shutdown_without_stopping_playback_early(self):
        context = make_context(failing=set())
        context.playback.stop = mock.Mock()
        self.assertFalse(AppContext.defer_private_rift_shutdown(context))
        context.playback.stop.assert_not_called()
        window = SimpleNamespace(_shutting_down=False, _quit_guard=mock.Mock(), mini=mock.Mock(), navigation_minimap=mock.Mock(),
                                 context=bind_reference_commit_guard(SimpleNamespace(
                                     settings={}, save_settings=mock.Mock(), shutdown=mock.Mock())),
                                 geometry=mock.Mock())
        window._quit_guard.defer.return_value = False
        event = mock.Mock()
        RunnerWindow.closeEvent(window, event)
        event.accept.assert_called_once()
        event.ignore.assert_not_called()
        window.context.shutdown.assert_called_once()


class ReferenceCommitCloseProperties(unittest.TestCase):
    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(kind=st.sampled_from(['main', 'runner']), close_action=st.sampled_from(['exit', 'tray']),
           owner_pending=st.booleans(), polls=st.integers(1, 6))
    def test_current_reference_commit_blocks_all_close_side_effects(
            self, kind, close_action, owner_pending, polls):
        context = bind_reference_commit_guard(SimpleNamespace(
            settings={'close_action': close_action}, close_script_editors=mock.Mock(return_value=True),
            save_settings=mock.Mock(), shutdown=mock.Mock()), committing=True)
        guard = mock.Mock()
        guard.defer.return_value = owner_pending
        if kind == 'main':
            window = SimpleNamespace(context=context, _quit_guard=guard, _quitting=False,
                                     tray=mock.Mock() if close_action == 'tray' else None,
                                     _workspace=None, _save_geometry=mock.Mock(),
                                     _shutdown=mock.Mock(), hide=mock.Mock())
            close = MainWindow.closeEvent
        else:
            window = SimpleNamespace(context=context, _quit_guard=guard, _shutting_down=False,
                                     mini=mock.Mock(), geometry=mock.Mock())
            close = RunnerWindow.closeEvent
        for _ in range(polls):
            event = mock.Mock()
            close(window, event)
            event.ignore.assert_called_once_with()
            event.accept.assert_not_called()
        guard.defer.assert_not_called()
        context.close_script_editors.assert_not_called()
        context.save_settings.assert_not_called()
        context.shutdown.assert_not_called()
        self.assertEqual(context.noticeRequested.emit.call_count, polls)
        self.assertTrue(context._reference_preparation.committing)
        if kind == 'main':
            window._save_geometry.assert_not_called()
            window._shutdown.assert_not_called()
            window.hide.assert_not_called()
            if window.tray is not None:
                window.tray.showMessage.assert_not_called()
        else:
            window.geometry.assert_not_called()
            window.mini.shutdown.assert_not_called()


if __name__ == "__main__":
    unittest.main()
