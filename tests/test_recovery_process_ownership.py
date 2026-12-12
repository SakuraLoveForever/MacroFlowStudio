"""A directory match must never authorize closing a replacement game instance."""
import threading
import unittest
from unittest.mock import Mock, patch

from tests import test_adventure_recovery as fixtures


class RecoveryProcessOwnershipTests(unittest.TestCase):
    def fixture(self):
        helper = fixtures.AdventureRecoveryTests()
        self.addCleanup(helper.doCleanups)
        recovery, *_ = helper.fixture()
        return recovery

    def test_normal_desktop_new_client_is_not_closed_as_old_game_residue(self):
        recovery = self.fixture()
        recovery.desktop = None
        foreign = fixtures.process(99, 'MicroClient.exe', recovery.client_entry)
        closed = []
        cache = Mock()
        with patch.object(recovery, 'starting_clients', side_effect=[[foreign], []]), patch.object(
                recovery, '_close_processes', side_effect=lambda members, _stop: closed.extend(members)), patch.object(
                recovery, '_launch') as launch:
            with self.assertRaisesRegex(RuntimeError, '99'):
                recovery.restart(threading.Event(), threading.RLock(), before_launch=cache)
        self.assertNotIn(foreign, closed)
        foreign.terminate.assert_not_called()
        cache.assert_not_called()
        launch.assert_not_called()

    def test_orphan_chat_on_another_desktop_is_not_owned_by_directory(self):
        for private in (False, True):
            with self.subTest(private=private):
                recovery = self.fixture()
                recovery.desktop = Mock() if private else None
                if private:
                    recovery.desktop.owns_process.return_value = False
                foreign = fixtures.process(99, 'AirAloneChat.exe', recovery.directory / 'chat' / 'AirAloneChat.exe')
                closed = []
                cache = Mock()
                with patch.object(recovery, 'starting_clients', side_effect=[[foreign], []]), patch.object(
                        recovery, '_close_processes', side_effect=lambda members, _stop: closed.extend(members)), patch.object(
                        recovery, '_launch') as launch:
                    with self.assertRaisesRegex(RuntimeError, '99'):
                        recovery.restart(threading.Event(), threading.RLock(), before_launch=cache)
                self.assertNotIn(foreign, closed)
                cache.assert_not_called()
                launch.assert_not_called()

    def test_new_instance_during_cache_preparation_prevents_both_launch_paths(self):
        for mode in ('launch', 'restart'):
            with self.subTest(mode=mode):
                recovery = self.fixture()
                recovery.desktop = Mock()
                foreign = fixtures.process(99, 'MicroClient.exe', recovery.client_entry)
                live = []
                def cache():
                    live.append(foreign)
                with patch.object(recovery, '_close_processes'), patch.object(
                        recovery, 'starting_clients', side_effect=lambda: list(live)):
                    with self.assertRaisesRegex(RuntimeError, '游戏已启动'):
                        getattr(recovery, mode)(threading.Event(), threading.RLock(), before_launch=cache)
                recovery.desktop.start.assert_not_called()
                foreign.terminate.assert_not_called()

    def test_low_level_launch_rejects_running_game_even_without_cache_hook(self):
        recovery = self.fixture()
        recovery.desktop = Mock()
        foreign = fixtures.process(99, 'MicroClient.exe', recovery.client_entry)
        with patch.object(recovery, 'starting_clients', return_value=[foreign]):
            with self.assertRaisesRegex(RuntimeError, '游戏已启动'):
                recovery._launch(threading.Event())
        recovery.desktop.start.assert_not_called()

    def test_f12_during_last_instance_check_prevents_native_start(self):
        recovery = self.fixture()
        recovery.desktop = Mock()
        stopped = threading.Event()
        def inventory():
            stopped.set()
            return []
        with patch.object(recovery, 'starting_clients', side_effect=inventory):
            with self.assertRaises(InterruptedError):
                recovery._launch(stopped)
        recovery.desktop.start.assert_not_called()
