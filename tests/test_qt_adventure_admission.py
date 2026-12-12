"""Exercise both production start paths without constructing a Qt object."""
import threading
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.ui.qt.context import AppContext


def context():
    playback = Mock(running=False, stop_generation=0)
    playback.player = SimpleNamespace()
    playback._adventure_plugin = None
    app = SimpleNamespace(
        _adventure_start_lock=threading.Lock(),
        adventure_plugin=None,
        playback=playback,
        recovery=Mock(phase='idle'),
        _pending_workflow_restart=0,
        _pending_workflow_restart_action={},
        _workflow_run_options={},
        _restart_workflow_from_action=Mock(),
        workflow_session=SimpleNamespace(
            workflow=Workflow(steps=[{'kind': 'plugin', 'plugin': 'adventure_rooms'}]),
            path=None,
        ),
        settings={},
        bound_hwnd=None,
        interval_plugins=Mock(),
        statusChanged=Mock(),
        close_lobby_rewards=Mock(),
        log=Mock(),
        _append_log=Mock(),
        _sound=Mock(),
    )
    app._launch_workflow = MethodType(AppContext._launch_workflow, app)
    app._apply_background_policy = MethodType(AppContext._apply_background_policy, app)
    app._apply_execution_resolution = MethodType(AppContext._apply_execution_resolution, app)
    app._fit_windows_to_screen = Mock()
    return app


class AdventureAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.focus_protection = self.enterContext(patch(
            'macroflow.execution.background_policy.set_game_focus_protection'))

    def test_standalone_rejects_running_or_recovering_workflow_before_game_side_effects(self):
        for running, restart, phase in (
            (True, 0, 'idle'),
            (False, 1, 'idle'),
            (False, 0, 'recovering'),
            (False, 0, 'waiting_screen'),
            (False, 0, 'ready'),
        ):
            with self.subTest(running=running, restart=restart, phase=phase):
                app = context()
                app.playback.running = running
                app._pending_workflow_restart = restart
                app.recovery.phase = phase
                with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin') as plugin:
                    with self.assertRaises(RuntimeError):
                        AppContext.start_standalone_adventure(app, [1])
                plugin.assert_not_called()
                app.close_lobby_rewards.assert_not_called()

    def test_standalone_retries_old_workflow_cleanup_before_starting_another_owner(self):
        app = context()
        old = Mock(owns_game_resources=True, cleanup_pending=True)
        app.playback._adventure_plugin = old
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin') as plugin:
            with self.assertRaises(RuntimeError):
                AppContext.start_standalone_adventure(app, [1])
        old.retry_cleanup.assert_called_once_with()
        old.start.assert_not_called()
        plugin.assert_not_called()

    def test_standalone_start_clears_only_a_released_workflow_owner(self):
        app = context()
        app.playback._adventure_plugin = Mock(owns_game_resources=False)
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin') as plugin:
            AppContext.start_standalone_adventure(app, [1])
        self.assertIsNone(app.playback._adventure_plugin)
        self.assertIs(app.adventure_plugin, plugin.return_value)
        plugin.return_value.start.assert_called_once_with([1])

    def test_rift_and_adventure_share_one_lobby_owner(self):
        app = context()
        adventure = Mock(closed=threading.Event(), current_lobby_only=False)
        adventure.retire_if_idle.side_effect = [False, True]
        app.adventure_plugin = adventure
        with patch('macroflow.execution.ssjj_private_rift_plugin.PrivateRiftRoomPlugin') as factory:
            with self.assertRaisesRegex(RuntimeError, '另一个自动进房任务'):
                AppContext.start_standalone_rift(app, [1260021])
            factory.assert_not_called()
            app.close_lobby_rewards.assert_not_called()

            factory.return_value.current_lobby_only = True
            AppContext.start_standalone_rift(app, [1260021])
            self.assertIs(AppContext.rift_plugin.fget(app), factory.return_value)
            factory.return_value.start_rift.assert_called_once_with([1260021], chapter_minutes=None)

    def test_rift_chapter_test_reuses_owner_lock_and_forwards_the_selected_chapter(self):
        app = context()
        app.adventure_plugin = plugin = Mock(closed=threading.Event(), current_lobby_only=True)
        options = {'chapter_minutes': {12110: 21}, 'test_chapter': 12110}
        with app._adventure_start_lock:
            with self.assertRaisesRegex(RuntimeError, '另一个任务正在启动'):
                AppContext.start_standalone_rift(app, None, **options)
        plugin.start_rift.assert_not_called()

        AppContext.start_standalone_rift(app, None, **options)

        plugin.start_rift.assert_called_once_with(None, **options)
        self.assertIs(app.adventure_plugin, plugin)
        app.close_lobby_rewards.assert_not_called()

    def test_rift_worker_blocks_preview_until_it_releases_input(self):
        app = context()
        app.rift_plugin = Mock(running=False, navigation_active=True, restore_pending=False)
        self.assertFalse(AppContext.preview_action(app, {'type': 'delay', 'ms': 1}))
        app.playback.play_actions.assert_not_called()
        app.statusChanged.emit.assert_called_once_with('请先停止次元裂隙自动跑图。')

    def test_workflow_waits_for_standalone_retirement_before_arming_or_starting(self):
        app = context()
        standalone = Mock()
        standalone.retire_if_idle.side_effect = [False, True]
        app.adventure_plugin = standalone

        self.assertFalse(AppContext.start_workflow(app))
        app.recovery.arm.assert_not_called()
        app.interval_plugins.arm_all.assert_not_called()
        app.playback.start_workflow.assert_not_called()

        self.assertTrue(AppContext.start_workflow(app))
        self.assertIs(app.playback.player._background_no_focus, True)
        self.focus_protection.assert_called_once_with(False)
        app._fit_windows_to_screen.assert_not_called()
        app.recovery.arm.assert_called_once_with(
            app.workflow_session.workflow, run_options=app._workflow_run_options, reset_replay_checkpoint=True)
        app.playback.start_workflow.assert_called_once()

    def test_workflow_waits_for_previous_workflow_owner_before_arming(self):
        app = context()
        owner = Mock(thread=None, cleanup_pending=True)
        app.playback._adventure_plugin = owner

        self.assertFalse(AppContext.start_workflow(app))
        owner.retry_cleanup.assert_called_once_with()
        app.recovery.arm.assert_not_called()
        app.interval_plugins.arm_all.assert_not_called()
        app.playback.start_workflow.assert_not_called()

    def test_only_manual_workflow_start_resets_the_supervisor_checkpoint(self):
        app = context()
        self.assertTrue(AppContext.start_workflow(app, include_global_modules=False))
        self.assertIs(app.recovery.arm.call_args.kwargs['run_options']['include_global_modules'], False)
        self.assertTrue(app.recovery.arm.call_args.kwargs['reset_replay_checkpoint'])
        self.assertTrue(AppContext.start_workflow(app, restart_generation=app.playback.stop_generation))
        self.assertFalse(app.recovery.arm.call_args.kwargs['reset_replay_checkpoint'])

    def test_non_game_workflow_leaves_the_idle_standalone_game_open(self):
        app = context()
        app.workflow_session.workflow.steps = [{'kind': 'script'}]
        app.adventure_plugin = standalone = Mock(
            running=False, restore_pending=False, closed=threading.Event(), owns_game_resources=True,
        )

        self.assertTrue(AppContext.start_workflow(app))
        standalone.retire_if_idle.assert_not_called()
        self.assertIs(app.adventure_plugin, standalone)

    def test_non_game_workflow_still_waits_for_a_standalone_lobby_return(self):
        app = context()
        app.workflow_session.workflow.steps = [{'kind': 'script'}]
        app.adventure_plugin = standalone = Mock(running=False, restore_pending=True)

        self.assertFalse(AppContext.start_workflow(app))
        standalone.retire_if_idle.assert_not_called()
        app.playback.start_workflow.assert_not_called()

    def test_workflow_preserves_f12_generation_during_standalone_handoff(self):
        app = context()
        app.adventure_plugin = standalone = Mock()

        def retire():
            app.playback.stop_generation += 1
            return True

        standalone.retire_if_idle.side_effect = retire
        app.playback.start_workflow.side_effect = (
            lambda *_args, restart_generation, **_options:
            restart_generation == app.playback.stop_generation
        )

        self.assertFalse(AppContext.start_workflow(app))
        app.recovery.cancel.assert_called_once_with(manual=False)
        app.interval_plugins.disarm_all.assert_called_once_with()

    def test_standalone_reuses_idle_open_owner_without_closing_the_lobby_relay(self):
        app = context()
        app.adventure_plugin = standalone = Mock(closed=threading.Event())
        AppContext.start_standalone_adventure(app, [1], stay_minutes=7)
        standalone.start.assert_called_once_with([1], stay_minutes=7)
        app.close_lobby_rewards.assert_not_called()

    def test_standalone_cannot_reenter_workflow_start_before_playback_worker_exists(self):
        app = context()

        def arm(_workflow, **_options):
            with self.assertRaises(RuntimeError):
                AppContext.start_standalone_adventure(app, [1])

        app.recovery.arm.side_effect = arm
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin') as plugin:
            self.assertTrue(AppContext.start_workflow(app))
        plugin.assert_not_called()
        app.playback.start_workflow.assert_called_once()

    def test_workflow_cannot_reenter_standalone_start_before_its_worker_exists(self):
        app = context()
        app.adventure_plugin = standalone = Mock(closed=threading.Event())
        standalone.retire_if_idle.return_value = True

        def start(_chapters):
            self.assertFalse(AppContext.start_workflow(app))

        standalone.start.side_effect = start
        AppContext.start_standalone_adventure(app, [1])
        standalone.retire_if_idle.assert_not_called()
        app.recovery.arm.assert_not_called()
        app.playback.start_workflow.assert_not_called()

    def test_close_preserves_standalone_owner_until_its_resources_are_released(self):
        app = context()
        app.adventure_plugin = standalone = Mock(closed=threading.Event(), owns_game_resources=True)
        standalone.close.side_effect = lambda **_options: standalone.closed.set()

        AppContext.close_adventure(app, wait=False)
        self.assertIs(app.adventure_plugin, standalone)
        standalone.close.assert_called_once_with(wait=False)

        standalone.owns_game_resources = False
        AppContext.close_adventure(app, wait=False)
        self.assertIsNone(app.adventure_plugin)
        standalone.close.assert_called_once()

    def test_late_close_cannot_clear_the_replacement_owner(self):
        app = context()
        old = Mock(closed=threading.Event(), owns_game_resources=False)
        replacement = Mock()
        app.adventure_plugin = old
        old.close.side_effect = lambda **_options: setattr(app, 'adventure_plugin', replacement)

        AppContext.close_adventure(app, wait=False)

        self.assertIs(app.adventure_plugin, replacement)
        replacement.close.assert_not_called()
