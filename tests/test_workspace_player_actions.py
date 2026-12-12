"""Private workspace actions use exact windows and never desktop-wide input."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
import sys

from macroflow.execution import workspace_instance
from macroflow.execution.player import MacroPlayer, core, modules, apps
from macroflow.execution.player.control import PlaybackStopped


class WorkspacePlayerActionsTests(TestCase):
    def setUp(self):
        self.session = SimpleNamespace(desktop=Mock())
        self.enterContext(patch.object(workspace_instance, "current_workspace", return_value=self.session))
        self.helper = SimpleNamespace(
            workspace_window_at_point=Mock(return_value=222),
            workspace_window=Mock(return_value=SimpleNamespace(
                hwnd=222, process_path="C:/private/app.exe",
                class_name='PrivateTestWindow',
                client_size=(400, 300), window_rect=(100, 150, 400, 300))),
        )
        self.enterContext(patch.dict(sys.modules, {"macroflow.execution.workspace_io": self.helper}))
        self.player = MacroPlayer()
        self.player.execution_display = None
        self.player._wait = Mock()
        self.enterContext(patch.object(self.player, "_stop_mojin_aim"))
        self.enterContext(patch("win32gui.ScreenToClient", side_effect=lambda hwnd, point: (point[0]-100, point[1]-150)))
        self.send = self.enterContext(patch("win32gui.SendMessageTimeout", return_value=0))
        self.identity = self.enterContext(patch.object(
            modules, 'window_identity', return_value=(222, 55, 'c:/private/app.exe'), create=True))
        for module in (core, modules, apps):
            for name in ("activate_window", "get_cursor_pos", "send_button", "send_move_absolute", "set_cursor_pos"):
                if hasattr(module, name):
                    self.enterContext(patch.object(module, name, side_effect=AssertionError(name)))
        self.startfile = self.enterContext(patch.object(core.os, "startfile", side_effect=AssertionError("shell launch")))

    def test_coordinate_click_dispatches_exact_private_client_messages(self):
        self.player._execute_action({"type": "click", "x": 125, "y": 175, "hold_ms": 0}, 222)
        self.helper.workspace_window_at_point.assert_called_with(125, 175, 222)
        self.assertEqual(self.send.call_args_list, [
            call(222, 0x0200, 0, (25 << 16) | 25, 0x22, 400),
            call(222, 0x0201, 1, (25 << 16) | 25, 0x22, 400),
            call(222, 0x0202, 0, (25 << 16) | 25, 0x22, 400),
        ])
        self.assertEqual(self.player._held_buttons, set())

    def test_repeat_and_match_click_share_private_delivery(self):
        self.player._execute_action({"type": "repeat_click", "x": 125, "y": 175,
                                     "count": 2, "hold_ms": 0, "interval_ms": 7}, 222)
        self.assertEqual(self.send.call_count, 6)
        self.send.reset_mock()
        self.player._bound_match_context = {"match": {"center_x": 175, "center_y": 225}}
        self.player._execute_action({"type": "match_click", "hold_ms": 0}, 222)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.send.call_args.args[3], (75 << 16) | 75)

    def test_client_click_validates_workspace_before_coordinate_conversion(self):
        self.helper.workspace_window.side_effect = RuntimeError("foreign desktop")
        with self.assertRaisesRegex(RuntimeError, "foreign desktop"):
            self.player._execute_action({"type": "click", "coordinate_space": "client",
                                         "x": 25, "y": 25}, 999)
        self.send.assert_not_called()

    def test_foreign_window_and_current_cursor_click_send_nothing(self):
        self.helper.workspace_window_at_point.side_effect = RuntimeError("foreign desktop")
        with self.assertRaisesRegex(RuntimeError, "foreign desktop"):
            self.player._execute_action({"type": "click", "x": 125, "y": 175}, 999)
        self.send.assert_not_called()
        self.helper.workspace_window_at_point.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "明确.*坐标"):
            self.player._execute_action({"type": "click", "pos_mode": "current"}, None)
        self.helper.workspace_window_at_point.assert_not_called()

    def test_cancel_after_down_releases_private_button_only(self):
        self.player._wait.side_effect = PlaybackStopped()
        with self.assertRaises(PlaybackStopped):
            self.player._execute_action({"type": "click", "x": 125, "y": 175}, 222)
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201, 0x0202])
        self.assertEqual(self.player._held_buttons, set())

    def test_move_or_resize_after_down_releases_at_original_client_point(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                self.send.reset_mock()
                self.helper.workspace_window_at_point.side_effect = None
                self.player._last_click = None

                def move_target(_ms):
                    self.helper.workspace_window_at_point.side_effect = RuntimeError('point outside client')
                    self.helper.workspace_window.return_value = SimpleNamespace(
                        hwnd=222, process_path='C:/private/app.exe', class_name='PrivateTestWindow',
                        client_size=(10, 10), window_rect=(800, 900, 10, 10))
                    if cancelled:
                        raise PlaybackStopped()

                self.player._wait.side_effect = move_target
                if cancelled:
                    with self.assertRaises(PlaybackStopped):
                        self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
                else:
                    self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
                self.assertEqual(self.send.call_args_list[-1],
                                 call(222, 0x0202, 0, (25 << 16) | 25, 0x22, 400))
                self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201, 0x0202])

    def test_cancel_does_not_release_a_reused_target_handle(self):
        def reuse_target(_ms):
            self.identity.return_value = (222, 99, 'c:/private/replacement.exe')
            raise PlaybackStopped()

        self.player._wait.side_effect = reuse_target
        with self.assertRaises(PlaybackStopped):
            self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201])

    def test_cancel_does_not_release_a_target_that_left_workspace(self):
        def leave_workspace(_ms):
            self.helper.workspace_window.side_effect = RuntimeError('foreign desktop')
            raise PlaybackStopped()

        self.player._wait.side_effect = leave_workspace
        with self.assertRaises(PlaybackStopped):
            self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201])

    def test_cancel_preserves_stop_if_release_dispatch_fails(self):
        self.player._wait.side_effect = PlaybackStopped()
        self.send.side_effect = [0, 0, OSError('release timed out')]
        with self.assertRaises(PlaybackStopped):
            self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201, 0x0202])

    def test_hiding_after_down_still_releases_original_window(self):
        info = self.helper.workspace_window.return_value
        hidden = False

        def window(_hwnd, *, require_visible=True):
            if hidden and require_visible:
                raise RuntimeError('hidden window')
            return info

        def hide_target(_ms):
            nonlocal hidden
            hidden = True
            raise PlaybackStopped()

        self.helper.workspace_window.side_effect = window
        self.player._wait.side_effect = hide_target
        with self.assertRaises(PlaybackStopped):
            self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
        self.assertEqual(self.send.call_args_list[-1],
                         call(222, 0x0202, 0, (25 << 16) | 25, 0x22, 400))
        self.helper.workspace_window.assert_called_with(222, require_visible=False)

    def test_cancellation_after_move_sends_no_button_up_without_down(self):
        self.send.side_effect = lambda *_args: self.player.stop_event.set()
        with self.assertRaises(PlaybackStopped):
            self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200])

    def test_target_leaving_workspace_stops_before_next_message(self):
        self.helper.workspace_window_at_point.side_effect = [222, RuntimeError("foreign desktop")]
        with self.assertRaisesRegex(RuntimeError, "foreign desktop"):
            self.player._execute_action({"type": "click", "x": 125, "y": 175}, 222)
        self.assertLessEqual(self.send.call_count, 1)

    def test_timed_out_down_still_attempts_private_release(self):
        self.send.side_effect = [0, OSError('dispatch timed out'), 0]
        with self.assertRaisesRegex(OSError, 'dispatch timed out'):
            self.player._execute_action({'type': 'click', 'x': 125, 'y': 175}, 222)
        self.assertEqual([c.args[1] for c in self.send.call_args_list], [0x0200, 0x0201, 0x0202])

    def test_open_app_preserves_windows_arguments_and_closes_process_handle(self):
        with TemporaryDirectory() as directory:
            exe = Path(directory) / "private app.exe"
            exe.touch()
            self.player._execute_action({"type": "open_app", "path": str(exe),
                                         "args": '--name "two words" "" C:\\\\data\\\\value'}, None)
            self.session.desktop.start.assert_called_once_with(
                [str(exe), "--name", "two words", "", "C:\\\\data\\\\value"],
                cwd=str(exe.parent), env=None)
            self.session.desktop.start.return_value.handle.Close.assert_called_once_with()
        self.startfile.assert_not_called()

    def test_named_process_close_uses_scoped_selection_and_empty_matches_are_a_noop(self):
        with patch.object(apps, 'close_targets', return_value=[]) as close, \
                patch.object(apps, 'kill_targets') as kill, \
                patch.object(modules, 'terminate_named_processes', return_value=0) as terminate:
            self.player._execute_action({'type': 'close_app', 'name': 'app.exe'}, None)
            self.player._close_module_process('app.exe')
        close.assert_called_once_with(['app.exe'])
        terminate.assert_called_once_with('app.exe')
        kill.assert_not_called()

    def test_workspace_close_never_retries_with_elevation(self):
        process = Mock(pid=10)
        self.player._wait = lambda _ms: None
        with patch.object(apps, 'close_targets', return_value=[process]), \
                patch.object(apps, 'pending_targets', return_value=[process]), \
                patch.object(apps, 'include_descendants', return_value=[process]), \
                patch.object(apps, 'kill_targets', return_value=(1, 'denied')) as kill, \
                patch.object(apps.time, 'perf_counter', side_effect=range(20)):
            self.player._execute_action({'type': 'close_app', 'name': 'app.exe', 'elevated_retry': True}, None)
        self.assertEqual(kill.call_args_list, [call([process], timeout=3.0), call([process], force=True)])

    def test_workspace_resolution_changes_are_scoped(self):
        with self.assertRaisesRegex(RuntimeError, '私有桌面'):
            self.player._execute_action({'type': 'set_resolution', 'width': 1920, 'height': 1080}, None)
