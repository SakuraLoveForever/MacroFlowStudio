import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_navigation as navigation, ssjj_rift_window as window


class BattleWindowGuardTests(unittest.TestCase):
    def setUp(self):
        self.windows = {10: (42, 90)}
        self.title = '生死狙击微端战斗'
        self.class_name = 'UnityWndClass'
        self.created_at = 42.0
        self.api = Mock()
        self.api.GetForegroundWindow.return_value = 10
        self.api.IsWindow.side_effect = lambda hwnd: hwnd.value in self.windows
        self.api.GetAncestor.side_effect = lambda hwnd, _: hwnd
        self.api.IsWindowVisible.return_value = True
        self.api.IsIconic.return_value = False
        self.api.GetWindowThreadProcessId.side_effect = self.window_owner
        self.api.GetWindowTextW.side_effect = lambda _, out, size: self.read_label(out, size, self.title)
        self.api.GetClassNameW.side_effect = lambda _, out, size: self.read_label(out, size, self.class_name)
        self.enterContext(patch.object(window.wininput, 'user32', self.api))
        self.process = Mock(pid=42, **{'create_time.side_effect': lambda: self.created_at})
        self.enterContext(patch.object(window.psutil, 'Process', return_value=self.process))
        self.activate = self.enterContext(patch.object(window.wininput, 'activate_window'))
        self.guard = window.BattleWindowGuard(self.process)

    def tearDown(self):
        self.activate.assert_not_called()
        self.api.SetWindowPos.assert_not_called()
        self.api.SetForegroundWindow.assert_not_called()
        self.api.ShowWindow.assert_not_called()
        self.api.ShowWindowAsync.assert_not_called()

    def window_owner(self, hwnd, output):
        pid, thread = self.windows.get(hwnd, (0, 0))
        output._obj.value = pid
        return thread

    @staticmethod
    def read_label(output, size, label):
        output.value = label[:size - 1]
        return len(output.value)

    def test_background_window_never_changes_focus_or_z_order(self):
        self.assertTrue(self.guard.is_foreground())
        self.windows[99] = (77, 91)
        self.api.GetForegroundWindow.return_value = 99
        self.assertFalse(self.guard.is_foreground())
        self.api.GetForegroundWindow.return_value = 10
        self.assertTrue(self.guard.is_foreground())

    def test_current_battle_foreground_can_change_windows_without_activation(self):
        self.assertTrue(self.guard.is_foreground())
        self.windows[11] = (42, 91)
        self.api.GetForegroundWindow.return_value = 11
        self.assertTrue(self.guard.is_foreground())
        self.assertEqual(self.api.GetClassNameW.call_args.args[0], 11)

    def test_refuses_child_loading_hidden_and_minimized_windows(self):
        for label, change in (
            ('child', patch.object(self.api.GetAncestor, 'side_effect', lambda *_: 77)),
            ('loading', patch.object(self, 'title', '生死狙击微端战斗 - 加载中')),
            ('wrong class', patch.object(self, 'class_name', 'SSJJ_MainWnd')),
            ('hidden', patch.object(self.api.IsWindowVisible, 'return_value', False)),
            ('minimized', patch.object(self.api.IsIconic, 'return_value', True)),
        ):
            with self.subTest(label=label), change:
                self.assertFalse(self.guard.is_foreground())

    def test_refuses_reused_pid_and_unreadable_process_identity(self):
        self.created_at = 43.0
        self.assertFalse(self.guard.is_foreground())
        self.process.create_time.side_effect = window.psutil.AccessDenied(42)
        self.assertFalse(self.guard.is_foreground())

    def test_rechecks_foreground_and_window_owner_after_reading_identity(self):
        self.api.GetForegroundWindow.side_effect = (10, 99)
        self.assertFalse(self.guard.is_foreground())
        self.api.GetForegroundWindow.side_effect = None

        def reuse_handle(_, output, size):
            self.windows[10] = (42, 91)
            return self.read_label(output, size, self.title)

        self.api.GetWindowTextW.side_effect = reuse_handle
        self.assertFalse(self.guard.is_foreground())

    def test_rift_rejects_sampling_and_input_when_the_bound_window_is_not_foreground(self):
        class FocusLost(RuntimeError):
            pass

        self.api.GetForegroundWindow.return_value = 99
        reader = Mock(pid=42)
        player = Mock(paused=False, stop_event=Event(), _held_keys=set())
        route = navigation.Route(126005, [(0, 0, 0), (100, 0, 0)])
        with (patch.object(navigation, 'plugin', SimpleNamespace(GameNotForeground=FocusLost)),
              patch.object(window.wininput, 'send_move_relative') as mouse,
              patch.object(window.wininput, 'send_key') as key):
            context = navigation.RouteContext(player, reader, route.map_id, battle_window=self.guard)
            try:
                with self.assertRaisesRegex(FocusLost, '游戏不在前台'):
                    navigation.follow_route(context, route, reader=reader, strict_path=True)
                reader.snapshot_stable.assert_not_called()

                reader.snapshot_stable.return_value = SimpleNamespace(
                    map_id=route.map_id, position=(0, 0, 0), yaw=0, pitch=0, dead=False,
                )
                with self.assertRaisesRegex(FocusLost, '游戏不在前台'):
                    context.move(forward=True, dx=40)
                mouse.assert_not_called()
                key.assert_not_called()
                reader.require_foreground.assert_not_called()

                self.api.GetForegroundWindow.return_value = 10
                context.move(dx=40)
                mouse.assert_called_once_with(40, 0)
            finally:
                context.close()
