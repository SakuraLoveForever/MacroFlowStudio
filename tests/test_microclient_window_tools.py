"""微端窗口工具的后台测试：纯决策 + 假 Win32 门面，不打开窗口也不发输入。"""
import tempfile
import unittest
from pathlib import Path

from macroflow.execution import microclient_window_tools as tools


def snapshot(hwnd, title='', class_name='', process='MicroClient.exe',
             visible=True, minimized=False, rect=(0, 0, 0, 0), client=(0, 0), depth=0):
    return tools.WindowSnapshot(
        hwnd=hwnd, title=title, class_name=class_name, process_name=process,
        visible=visible, minimized=minimized, rect=tuple(rect), client_size=tuple(client),
        depth=depth)


class FakeSource:
    """Same surface as Win32WindowSource, recording every effect."""

    def __init__(self, windows, foreground_hwnd=None):
        self.windows = list(windows)
        self.foreground_hwnd = foreground_hwnd
        self.hidden = []
        self.shown = []
        self.restored = []
        self.moved = []
        self.posted = []

    def snapshots(self, processes=tools.MICROCLIENT_PROCESSES):
        return list(self.windows)

    def hide(self, hwnd):
        self.hidden.append(int(hwnd))
        return True

    def show(self, hwnd):
        self.shown.append(int(hwnd))
        return True

    def restore(self, hwnd):
        self.restored.append(int(hwnd))
        return True

    def move(self, hwnd, rect):
        self.moved.append((int(hwnd), tuple(rect)))
        return True

    def foreground(self, hwnd):
        return self.foreground_hwnd is not None and int(self.foreground_hwnd) == int(hwnd)

    def post_activate(self, hwnd):
        self.posted.append(int(hwnd))
        return True


class ProcessNameTests(unittest.TestCase):
    def test_windows_and_posix_paths_share_one_image_name(self):
        self.assertEqual(tools.process_name(r'C:\Wooduan\MicroClient64\MicroClient.exe'),
                         'microclient.exe')
        self.assertEqual(tools.process_name('C:/Wooduan/MicroClient.exe'), 'microclient.exe')
        self.assertEqual(tools.process_name('  MICROCLIENT.EXE '), 'microclient.exe')
        self.assertEqual(tools.process_name(''), '')


class WindowSelectionTests(unittest.TestCase):
    def setUp(self):
        self.main = snapshot(100, '生死狙击', 'SSJJ_MainWnd', rect=(0, 0, 1280, 800), client=(1264, 741))
        self.chat = snapshot(200, '聊天', 'ChatWnd', rect=(1300, 0, 320, 600), client=(320, 600))
        self.tip = snapshot(300, '聊天提示', 'Tooltip', rect=(0, 0, 40, 20), client=(40, 20))
        self.other = snapshot(400, '聊天', 'ChatWnd', process='notepad.exe', client=(500, 500))

    def test_main_window_prefers_the_known_class(self):
        picked = tools.main_window([self.chat, self.main, self.tip])
        self.assertEqual(picked.hwnd, 100)

    def test_main_window_falls_back_to_largest_target_client(self):
        picked = tools.main_window([self.chat, self.tip])
        self.assertEqual(picked.hwnd, 200)

    def test_auxiliary_selection_skips_main_process_and_tiny_windows(self):
        picked = tools.auxiliary_windows([self.main, self.chat, self.tip, self.other])
        self.assertEqual([window.hwnd for window in picked], [200])

    def test_keywords_match_class_name_as_well_as_title(self):
        lobby = snapshot(500, '外置窗口', 'ChatFrame', client=(400, 400))
        picked = tools.auxiliary_windows([self.main, lobby])
        self.assertEqual([window.hwnd for window in picked], [500])

    def test_chat_window_from_the_air_process_is_selected(self):
        # 微端 1.0.1.477：外置聊天框是独立进程 AirAloneChat.exe 的顶层窗口。
        chat = snapshot(700, 'AirAloneChat59465', 'ApolloRuntimeContentWindow',
                        process='AirAloneChat.exe', client=(722, 1300))
        picked = tools.auxiliary_windows([self.main, chat])
        self.assertEqual([window.hwnd for window in picked], [700])

    def test_chat_window_hanging_under_the_main_window_is_selected(self):
        # 实测：可见的聊天框是 SSJJ_MainWnd 的子孙窗口，EnumWindows 拿不到。
        chat = snapshot(705, 'AirAloneChat28675', 'ApolloRuntimeContentWindow',
                        process='AirAloneChat.exe', client=(722, 1300), depth=1)
        picked = tools.auxiliary_windows([self.main, chat])
        self.assertEqual([window.hwnd for window in picked], [705])

    def test_cef_descendants_are_never_hidden(self):
        cef = snapshot(706, '4399生死狙击 双线一区', 'CefBrowserWindow', client=(2516, 1608), depth=1)
        render = snapshot(707, 'Chrome Legacy Window', 'Chrome_RenderWidgetHostHWND',
                          client=(2516, 1608), depth=1)
        self.assertEqual(tools.auxiliary_windows([self.main, cef, render]), [])

    def test_main_window_ignores_descendants(self):
        child = snapshot(708, '生死狙击', 'SSJJ_MainWnd', client=(4000, 4000), depth=1)
        picked = tools.main_window([self.main, child])
        self.assertEqual(picked.hwnd, 100)

    def test_chat_window_without_a_title_is_still_selected(self):
        # 聊天框没打开时 AIR 窗口标题是空的，只有进程 + 类名可认。
        chat = snapshot(701, '', 'ApolloRuntimeContentWindow',
                        process='AirAloneChat.exe', client=(722, 1300))
        picked = tools.auxiliary_windows([self.main, chat])
        self.assertEqual([window.hwnd for window in picked], [701])

    def test_air_framework_message_window_is_left_alone(self):
        msg = snapshot(702, 'Msg', 'Messaging', process='AirAloneChat.exe', client=(361, 650))
        self.assertEqual(tools.auxiliary_windows([self.main, msg]), [])

    def test_cef_host_and_lobby_air_windows_are_never_hidden(self):
        cef = snapshot(710, '4399生死狙击 双线一区', 'CefBrowserWindow', client=(2516, 1608))
        render = snapshot(720, 'Chrome Legacy Window', 'Chrome_RenderWidgetHostHWND',
                          client=(2516, 1608))
        battle = snapshot(730, 'SSJJ_FlashAir_Battle59465', 'ApolloRuntimeContentWindow',
                          process='AirLobbyPreloader.exe', client=(2048, 1300))
        self.assertEqual(tools.auxiliary_windows([self.main, cef, render, battle]), [])

    def test_main_window_is_only_picked_from_the_client_process(self):
        bigger = snapshot(740, 'AirAloneChat59465', 'ApolloRuntimeContentWindow',
                          process='AirAloneChat.exe', client=(4000, 4000))
        picked = tools.main_window([self.main, bigger])
        self.assertEqual(picked.hwnd, 100)

    def test_hidden_or_minimized_windows_are_left_alone(self):
        hidden = snapshot(600, '聊天', 'ChatWnd', visible=False, client=(400, 400))
        minimized = snapshot(601, '聊天', 'ChatWnd', minimized=True, client=(400, 400))
        self.assertEqual(tools.auxiliary_windows([self.main, hidden, minimized]), [])


class ClientSizeTests(unittest.TestCase):
    def test_frame_delta_is_added_to_the_requested_client_size(self):
        window = snapshot(100, '生死狙击', 'SSJJ_MainWnd',
                          rect=(100, 60, 1296, 761), client=(1280, 720))
        self.assertEqual(tools.client_frame_rect(window, (1920, 1080)), (100, 60, 1936, 1121))

    def test_already_matching_window_needs_no_change(self):
        window = snapshot(100, '生死狙击', 'SSJJ_MainWnd',
                          rect=(100, 60, 1296, 761), client=(1280, 720))
        self.assertIsNone(tools.client_frame_rect(window, (1280, 720)))

    def test_unusable_observations_are_rejected(self):
        blank = snapshot(100, '生死狙击', 'SSJJ_MainWnd', rect=(0, 0, 0, 0), client=(0, 0))
        self.assertIsNone(tools.client_frame_rect(blank, (1280, 720)))
        self.assertIsNone(tools.client_frame_rect(blank, (0, 720)))
        self.assertIsNone(tools.client_frame_rect(blank, 'x'))


class KeepalivePlanTests(unittest.TestCase):
    def setUp(self):
        self.window = snapshot(100, '生死狙击', 'SSJJ_MainWnd', client=(1280, 720))

    def test_interval_blocks_early_ticks(self):
        self.assertIsNone(tools.keepalive_plan(
            self.window, foreground=False, elapsed_ms=10, interval_ms=2000))

    def test_background_window_gets_an_activate_message(self):
        self.assertEqual(tools.keepalive_plan(
            self.window, foreground=False, elapsed_ms=2500), tools.KEEPALIVE_ACTIVATE)

    def test_foreground_window_needs_nothing(self):
        self.assertIsNone(tools.keepalive_plan(
            self.window, foreground=True, elapsed_ms=2500))

    def test_minimized_window_only_restores_when_allowed(self):
        minimized = snapshot(100, '生死狙击', 'SSJJ_MainWnd', minimized=True, client=(1280, 720))
        self.assertIsNone(tools.keepalive_plan(minimized, foreground=False, elapsed_ms=2500))
        self.assertEqual(tools.keepalive_plan(
            minimized, foreground=False, elapsed_ms=2500, restore_minimized=True),
            tools.KEEPALIVE_RESTORE)

    def test_hidden_window_is_reshown_without_focus(self):
        self.assertEqual(tools.keepalive_plan(
            self.window, foreground=False, elapsed_ms=2500, hidden=True), tools.KEEPALIVE_REShow)


class ToolsOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.main = snapshot(100, '生死狙击', 'SSJJ_MainWnd', rect=(0, 0, 1296, 761), client=(1280, 720))
        self.chat = snapshot(200, '聊天', 'ChatWnd', rect=(1300, 0, 320, 600), client=(320, 600))
        self.source = FakeSource([self.main, self.chat])

    def test_hide_auxiliary_only_hides_the_chat_window(self):
        helper = tools.MicroClientWindowTools(source=self.source)
        hidden = helper.hide_auxiliary()
        self.assertEqual([window.hwnd for window in hidden], [200])
        self.assertEqual(self.source.hidden, [200])
        self.assertEqual(helper.hidden, [200])

    def test_hide_auxiliary_is_idempotent(self):
        helper = tools.MicroClientWindowTools(source=self.source)
        helper.hide_auxiliary()
        helper.hide_auxiliary()
        self.assertEqual(helper.hidden, [200])

    def test_hide_auxiliary_reaches_the_air_chat_window(self):
        main = snapshot(100, '生死狙击', 'SSJJ_MainWnd', rect=(0, 0, 1260, 840), client=(1260, 840))
        chat = snapshot(200, 'AirAloneChat59465', 'ApolloRuntimeContentWindow',
                        process='AirAloneChat.exe', rect=(961, 45, 361, 650), client=(361, 650))
        source = FakeSource([main, chat])
        helper = tools.MicroClientWindowTools(source=source)
        hidden = helper.hide_auxiliary()
        self.assertEqual([window.hwnd for window in hidden], [200])
        self.assertEqual(source.hidden, [200])
        self.assertEqual(source.moved, [])

    def test_restore_hidden_returns_the_window(self):
        helper = tools.MicroClientWindowTools(source=self.source)
        helper.hide_auxiliary()
        self.assertEqual(helper.restore_hidden(), 1)
        self.assertEqual(self.source.shown, [200])
        self.assertEqual(helper.hidden, [])

    def test_lock_client_size_moves_the_main_window_only(self):
        helper = tools.MicroClientWindowTools(source=self.source)
        result = helper.lock_client_size((1920, 1080))
        self.assertTrue(result['changed'])
        self.assertEqual(self.source.moved, [(100, (0, 0, 1936, 1121))])

    def test_lock_client_size_reports_an_already_correct_window(self):
        helper = tools.MicroClientWindowTools(source=self.source)
        result = helper.lock_client_size((1280, 720))
        self.assertFalse(result['changed'])
        self.assertEqual(self.source.moved, [])

    def test_lock_client_size_without_a_window_is_a_no_op(self):
        helper = tools.MicroClientWindowTools(source=FakeSource([]))
        self.assertFalse(helper.lock_client_size((1920, 1080))['changed'])
        self.assertFalse(helper.lock_client_size(None)['changed'])

    def test_keepalive_posts_one_message_per_interval(self):
        helper = tools.MicroClientWindowTools(source=self.source)
        self.assertEqual(helper.keepalive_tick(now=100.0), tools.KEEPALIVE_ACTIVATE)
        self.assertIsNone(helper.keepalive_tick(now=100.5))
        self.assertEqual(helper.keepalive_tick(now=102.5), tools.KEEPALIVE_ACTIVATE)
        self.assertEqual(self.source.posted, [100, 100])

    def test_foreground_window_stops_the_keepalive(self):
        self.source.foreground_hwnd = 100
        helper = tools.MicroClientWindowTools(source=self.source)
        self.assertIsNone(helper.keepalive_tick(now=100.0))
        self.assertEqual(self.source.posted, [])


class PatchInventoryTests(unittest.TestCase):
    def test_missing_directory_reports_nothing(self):
        self.assertEqual(tools.patch_inventory(None), [])
        self.assertEqual(tools.patch_inventory(Path(tempfile.gettempdir()) / 'nope-macroflow'), [])

    def test_proxy_dll_and_backup_are_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'version.dll').write_bytes(b'proxy payload')
            (root / 'version.dll.bak').write_bytes(b'original')
            entries = tools.patch_inventory(root)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry['name'], 'version.dll')
        self.assertEqual(entry['size'], len(b'proxy payload'))
        self.assertTrue(entry['proxy'])
        self.assertFalse(entry['system_match'])
        self.assertTrue(entry['backup'].endswith('version.dll.bak'))
        self.assertEqual(len(entry['sha256']), 64)

    def test_secondary_modules_are_inventoried_but_not_flagged_as_proxy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'd3d9.dll').write_bytes(b'x')
            entries = tools.patch_inventory(root)
        self.assertEqual([entry['name'] for entry in entries], ['d3d9.dll'])
        self.assertFalse(entries[0]['proxy'])
        self.assertEqual(entries[0]['backup'], '')


if __name__ == '__main__':
    unittest.main()
