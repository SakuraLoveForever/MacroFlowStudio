import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from macroflow.execution import ssjj_lobby_modules as modules
from macroflow.execution.player.control import PlaybackStopped


def ocr_boxes(image, *labels):
    height, width = image.shape[:2]
    return "", [
        {
            "text": label,
            "center_x": round(x * width),
            "center_y": round(y * height),
            "score": 0.97,
        }
        for label, x, y in labels
    ]


HEADER = (
    ("个性设置", 0.064, 0.045),
    ("游戏大厅", 0.485, 0.047),
    ("个人仓库", 0.904, 0.045),
)
CARDS = (
    ("娱乐模式", 0.442, 0.465),
    ("天梯联赛", 0.442, 0.670),
    ("冒险模式", 0.734, 0.672),
)
TARGET = ("摸金战场", 0.444, 0.883)


class LobbyRecognitionTests(unittest.TestCase):
    def test_scaled_lobby_keeps_capture_origin(self):
        for width, height in ((640, 400), (1280, 784), (2224, 1362)):
            with self.subTest(width=width):
                image = np.zeros((height, width, 3), dtype=np.uint8)
                with patch.object(
                    modules, "recognize_image_with_boxes",
                    side_effect=lambda frame: ocr_boxes(frame, *HEADER, *CARDS, TARGET),
                ):
                    hit = modules.find_lobby_module(image, (-600, 42), "mojin")

                self.assertAlmostEqual(hit["center_x"], -600 + round(0.444 * width), delta=1)
                self.assertAlmostEqual(hit["center_y"], 42 + round(0.883 * height), delta=1)

    def test_similar_wrong_section_and_duplicate_text_do_not_click(self):
        image = np.zeros((800, 1300, 3), dtype=np.uint8)
        for labels in (
            (*HEADER, TARGET),
            (*CARDS, TARGET),
            (*HEADER, *CARDS, ("点击摸金战场", 0.444, 0.883)),
            (*HEADER, *CARDS, ("摸金战场", 0.30, 0.15)),
            (*HEADER, *CARDS, TARGET, ("摸金战场", 0.46, 0.91)),
        ):
            with self.subTest(labels=labels), patch.object(
                modules, "recognize_image_with_boxes",
                side_effect=lambda frame: ocr_boxes(frame, *labels),
            ):
                self.assertIsNone(modules.find_lobby_module(image, (0, 0), "mojin"))

    def test_lobby_header_remains_clickable_from_other_pages(self):
        image = np.zeros((800, 1300, 3), dtype=np.uint8)
        with patch.object(
            modules, "recognize_image_with_boxes",
            side_effect=lambda frame: ocr_boxes(frame, *HEADER, ("游戏大厅", 0.485, 0.25)),
        ):
            self.assertEqual(modules.find_lobby_module(image, (0, 0), "lobby")["text"], "游戏大厅")

    def test_sidebar_crop_requires_one_known_label_inside_entry(self):
        image = np.zeros((400, 640, 3), dtype=np.uint8)
        for labels, should_match in (
            ([("玉石军", 0.44, 0.50)], True),
            ([("玉石商店", 0.44, 0.50)], False),
            ([("玉石军备", 0.30, 0.30), ("玉石军", 0.51, 0.60)], False),
        ):
            with self.subTest(labels=labels), patch.object(
                modules, "recognize_image_with_boxes",
                side_effect=lambda frame: ocr_boxes(
                    frame, *(*HEADER, *CARDS) if frame.shape[1] >= 1500 else labels,
                ),
            ):
                hit = modules.find_lobby_module(image, (-100, 50), "jade_arsenal")
            self.assertEqual(hit is not None, should_match)
            if hit:
                self.assertEqual(hit["text"], "玉石军备")
                self.assertAlmostEqual(hit["center_x"], -100 + round(0.93 * 640), delta=2)
                self.assertAlmostEqual(hit["center_y"], 50 + round(0.16 * 400), delta=2)


class LobbyClickTests(unittest.TestCase):
    def setUp(self):
        self.player = SimpleNamespace(
            stop_event=Event(), wait_while_paused=Mock(return_value=0.0), _log_event=Mock(),
        )
        self.lobby = SimpleNamespace(pid=41, create_time=lambda: 1234.0)
        self.hwnd = 73
        self.image = np.zeros((400, 640, 3), dtype=np.uint8)
        self.origin = (-640, 10)
        self.rect = (-645, 5, 5, 415)
        self.window = SimpleNamespace(
            class_name="ApolloRuntimeContentWindow",
            window_rect=self.rect, client_size=(640, 400),
        )
        self.frame = (self.image, self.origin, self.hwnd, self.rect)
        self.hit = {"text": "摸金战场", "center_x": -360, "center_y": 350}
        self.entry = Mock()
        self.entry._capture.return_value = self.frame
        self.entry._click.return_value = True
        self.processes = self.mock("game_processes")
        self.processes.side_effect = lambda names: [self.lobby] if names == modules.LOBBY_PROCESSES else []
        self.mock("AdventureEntry", return_value=self.entry)
        self.mock("desktop_key_down", return_value=False)
        self.mock("get_window_info", return_value=self.window)
        self.windows = self.mock("_windows_for", return_value={self.hwnd: self.lobby.pid})
        self.recognize = self.mock("find_lobby_module", return_value=self.hit)
        self.user32 = self.mock("user32")
        self.user32.IsWindowVisible.return_value = True
        self.win32process = self.mock("win32process")
        self.win32process.GetWindowThreadProcessId.return_value = (35, self.lobby.pid)
        self.win32gui = self.mock("win32gui")
        self.win32gui.ClientToScreen.return_value = self.origin

    def mock(self, name, **kwargs):
        patcher = patch.object(modules, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def run_module(self):
        modules.run_lobby_module_action(self.player, {"lobby_module": "mojin"})

    def test_background_delivery_uses_owned_surface_without_focus(self):
        self.run_module()
        self.assertIs(self.entry._capture.call_args.args[0].lobby, self.lobby)
        label, hit, frame, stoppable = self.entry._click.call_args.args
        self.assertEqual((label, hit), ("摸金战场", self.hit))
        self.assertIs(frame, self.frame)
        self.assertFalse(stoppable.is_set())
        self.win32gui.ClientToScreen.assert_called_once_with(self.hwnd, (0, 0))
        self.assertEqual(len(self.win32gui.method_calls), 1)
        self.assertEqual(len(self.user32.method_calls), 1)
        self.player._log_event.assert_called_once_with("已向大厅模块「摸金战场」发送后台点击。")

    def test_replaced_window_cannot_receive_click(self):
        self.win32process.GetWindowThreadProcessId.return_value = (35, 999)
        with self.assertRaises(RuntimeError):
            self.run_module()
        self.entry._click.assert_not_called()

    def test_changed_client_origin_cannot_receive_click(self):
        self.win32gui.ClientToScreen.return_value = (0, 0)
        with self.assertRaises(RuntimeError):
            self.run_module()
        self.entry._click.assert_not_called()

    def test_multiple_lobbies_cannot_receive_click(self):
        self.processes.side_effect = lambda names: [self.lobby, self.lobby] if names == modules.LOBBY_PROCESSES else []
        with self.assertRaises(RuntimeError):
            self.run_module()
        self.entry._capture.assert_not_called()

    def test_active_battle_cannot_receive_lobby_click(self):
        self.processes.return_value = [self.lobby]
        self.processes.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "正在战斗"):
            self.run_module()
        self.entry._capture.assert_not_called()

    def test_restarted_lobby_process_cannot_receive_click(self):
        new_lobby = SimpleNamespace(pid=self.lobby.pid, create_time=lambda: 2234.0)
        self.processes.side_effect = [[self.lobby], [], [new_lobby], []]
        with self.assertRaisesRegex(RuntimeError, "窗口已变化"):
            self.run_module()
        self.entry._click.assert_not_called()

    def test_multiple_owned_content_windows_cannot_receive_click(self):
        self.windows.return_value = {self.hwnd: self.lobby.pid, 100: self.lobby.pid}
        with self.assertRaises(RuntimeError):
            self.run_module()
        self.entry._click.assert_not_called()

    def test_resume_refreshes_capture_before_sending_click(self):
        self.player.wait_while_paused.side_effect = [0.0, 0.5, 0.0, 0.0]
        self.entry._capture.side_effect = [self.frame, None]
        with self.assertRaises(RuntimeError):
            self.run_module()
        self.assertEqual(self.entry._capture.call_count, 2)
        self.entry._click.assert_not_called()

    def test_stop_during_recognition_cancels_click(self):
        def stop(*args):
            self.player.stop_event.set()
            return self.hit

        self.recognize.side_effect = stop
        with self.assertRaises(PlaybackStopped):
            self.run_module()
        self.entry._click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
