"""Background entry uses plain page fakes and the real playback lifecycle."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services.playback import PlaybackService
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages import plugins as page_module

KIND = 'lobby_popup_cleanup'


def make_page(playback=None):
    playback = playback or PlaybackService()
    context = SimpleNamespace(playback=playback, log=Mock(), recording=SimpleNamespace(running=False),
                              _plugin_round=False, _hotkey_thread=None, adventure_plugin=None)
    context._plugins_busy = lambda: AppContext._plugins_busy(context)
    return SimpleNamespace(context=context, banner=Mock(), _background_cancel={}, _background_status={})


class BackgroundStartTests(unittest.TestCase):
    def test_failed_background_operation_is_reported_as_failed_playback(self):
        page = make_page()
        with patch.object(page_module, 'run_background_game_action', side_effect=RuntimeError('test failure')):
            page_module.PluginsPage.run_background_game(page, KIND)
            self.assertTrue(page.context.playback.wait(1))
        self.assertFalse(page.context.playback.last_ok)
        self.assertIn('test failure', page._background_status[KIND])

    def test_worker_owns_playback_until_it_has_actually_returned(self):
        page = make_page()
        playback = page.context.playback
        entered, release = threading.Event(), threading.Event()
        def action(*args, **kwargs):
            entered.set()
            release.wait(2)
            return True
        with patch.object(page_module, 'run_background_game_action', side_effect=action):
            page_module.PluginsPage.run_background_game(page, KIND)
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(playback.running)
                self.assertFalse(playback.focus_enabled)
                page_module.PluginsPage.stop_background_game(page, KIND)
                self.assertTrue(playback.player.stop_event.is_set())
                page_module.PluginsPage.run_background_game(page, KIND)
                self.assertTrue(playback.player.stop_event.is_set())
                self.assertFalse(playback.play_actions([], label='must not overlap'))
                self.assertTrue(playback.running)
            finally:
                release.set()
                playback.stop(wait=True)
        self.assertEqual(page._background_status[KIND], '已停止')

    def test_previous_stop_is_reset_and_pause_resume_and_shutdown_control_worker(self):
        page = make_page()
        playback = page.context.playback
        playback.player.stop_event.set()
        entered, begin_wait, finished = threading.Event(), threading.Event(), threading.Event()
        def action(*args, **kwargs):
            self.assertFalse(kwargs['stopped']())
            entered.set()
            begin_wait.wait(2)
            kwargs['wait'](0)
            finished.set()
            kwargs['wait'](10)
        with patch.object(page_module, 'run_background_game_action', side_effect=action):
            page_module.PluginsPage.run_background_game(page, KIND)
            try:
                self.assertTrue(entered.wait(1))
                playback.pause()
                begin_wait.set()
                self.assertFalse(finished.wait(.05))
                playback.resume()
                self.assertTrue(finished.wait(1))
                playback.shutdown()
            finally:
                begin_wait.set()
                playback.stop(wait=True)
        self.assertFalse(playback.running)
        self.assertEqual(page._background_status[KIND], '已停止')

    def test_busy_recording_hotkey_or_adventure_rejects_background_start(self):
        for mode in ('recording', 'hotkey', 'adventure'):
            with self.subTest(mode=mode):
                page = make_page()
                if mode == 'recording':
                    page.context.recording.running = True
                elif mode == 'hotkey':
                    page.context._hotkey_thread = Mock(is_alive=Mock(return_value=True))
                else:
                    page.context.adventure_plugin = SimpleNamespace(running=True)
                page.context.playback.player.stop_event.set()
                with patch.object(page_module, 'run_background_game_action') as action:
                    page_module.PluginsPage.run_background_game(page, KIND)
                action.assert_not_called()
                page.banner.show_message.assert_called_once()
                self.assertTrue(page.context.playback.player.stop_event.is_set())
