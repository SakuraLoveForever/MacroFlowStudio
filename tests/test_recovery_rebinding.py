import unittest
from unittest.mock import Mock, patch
from tests import test_adventure_recovery as recovery_tests


class RecoveryRebindingTests(unittest.TestCase):
    def fixture(self):
        helper = recovery_tests.AdventureRecoveryTests()
        self.addCleanup(helper.doCleanups)
        recovery, root, client, lobby, *_ = helper.fixture()
        recovery.desktop = Mock()
        return recovery, root, client, lobby

    def test_rebinding_another_lobby_releases_old_handle_and_clears_wait(self):
        recovery, root, client, lobby = self.fixture()
        old = recovery.desktop
        recovery.client = Mock(pid=70)
        recovery.waiting_until = 999999999
        recovery.attempts = 8
        new = Mock()
        with patch('psutil.Process', return_value=lobby), patch(
                'macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process',
                return_value=new) as discover:
            recovery.bind(lobby.pid)
        self.assertIs(recovery.desktop, new)
        old.close.assert_called_once()
        discover.assert_called_once_with(lobby)
        self.assertIsNone(recovery.waiting_until)
        self.assertEqual(recovery.attempts, 0)
        root.terminate.assert_not_called()
        client.terminate.assert_not_called()

    def test_starting_client_rebind_to_normal_desktop_drops_stale_private_handle(self):
        recovery, root, client, lobby = self.fixture()
        old = recovery.desktop
        recovery.client = Mock(pid=70)
        recovery.waiting_until = 999999999
        recovery.page = 'battle'
        with patch.object(recovery, 'starting_clients', return_value=[client]), patch(
                'macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process',
                return_value=None):
            recovery.bind_starting_client(client)
        self.assertIsNone(recovery.desktop)
        self.assertIsNone(recovery.waiting_until)
        self.assertEqual(recovery.page, 'unknown')
        old.close.assert_called_once()

    def test_lobby_attach_for_newly_launched_client_preserves_launch_identity(self):
        recovery, root, client, lobby = self.fixture()
        desktop = recovery.desktop
        recovery.client = Mock(pid=70)
        launched = Mock(pid=root.pid)
        launched.poll.return_value = None
        recovery.launched = launched
        recovery.waiting_until = 12345
        with patch('psutil.Process', return_value=lobby):
            recovery.bind(lobby.pid)
        self.assertIs(recovery.desktop, desktop)
        self.assertIs(recovery.launched, launched)
        self.assertEqual(recovery.waiting_until, 12345)
        desktop.close.assert_not_called()

    def test_finished_launch_is_not_reused_for_another_client(self):
        recovery, root, client, lobby = self.fixture()
        recovery.client = Mock(pid=70)
        recovery.launched = Mock(pid=70)
        recovery.launched.poll.return_value = 0
        with patch('psutil.Process', return_value=lobby), patch(
                'macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process', return_value=None):
            recovery.bind(lobby.pid)
        self.assertIsNone(recovery.launched)

    def test_same_process_identity_keeps_current_session(self):
        recovery, root, client, lobby = self.fixture()
        desktop = recovery.desktop
        recovery.waiting_until = 12345
        with patch('psutil.Process', return_value=lobby), patch(
                'macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process') as discover:
            recovery.bind(lobby.pid)
        self.assertIs(recovery.desktop, desktop)
        self.assertEqual(recovery.waiting_until, 12345)
        discover.assert_not_called()
        desktop.close.assert_not_called()

    def test_reused_pid_with_different_creation_time_is_a_new_session(self):
        recovery, root, client, lobby = self.fixture()
        recovery.client = Mock(pid=client.pid)
        recovery.client.create_time.return_value = client.create_time() - 1
        old = recovery.desktop
        with patch('psutil.Process', return_value=lobby), patch(
                'macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process', return_value=None):
            recovery.bind(lobby.pid)
        old.close.assert_called_once()
        self.assertIsNone(recovery.desktop)

    def test_another_live_owned_launch_cannot_be_silently_rebound(self):
        recovery, root, client, lobby = self.fixture()
        recovery.client = Mock(pid=70)
        recovery.launched = Mock(pid=70)
        recovery.launched.poll.return_value = None
        old = recovery.desktop
        with patch.object(recovery, 'starting_clients', return_value=[client]):
            with self.assertRaisesRegex(RuntimeError, '不能改绑'):
                recovery.bind_starting_client(client)
        old.close.assert_not_called()
        root.terminate.assert_not_called()

    def test_failed_binding_can_close_owned_desktop_without_an_install_binding(self):
        recovery, root, client, lobby = self.fixture()
        desktop = recovery.desktop
        recovery.launched = Mock()
        foreign = Mock(pid=90)
        desktop.owns_process.side_effect = lambda p: p.pid in (root.pid, client.pid, lobby.pid)
        invalid = Mock()
        invalid.name.return_value = 'OtherApp.exe'
        with patch('psutil.Process', return_value=invalid):
            with self.assertRaisesRegex(RuntimeError, '已绑定'):
                recovery.bind(70)
        self.assertIsNone(recovery.root)
        self.assertIsNone(recovery.directory)
        with patch('macroflow.execution.adventure_recovery.game_processes',
                   side_effect=[[root, client, lobby, foreign], []]), patch.object(
                recovery, '_close_processes') as close:
            recovery.close()
        self.assertEqual(close.call_args.args[0], [root, client, lobby])
        desktop.close.assert_called_once()
        foreign.terminate.assert_not_called()

    def test_failed_adopted_binding_does_not_poison_the_next_client_binding(self):
        recovery, root, client, lobby = self.fixture()
        desktop = recovery.desktop
        invalid = Mock()
        invalid.name.return_value = 'OtherApp.exe'
        with patch('psutil.Process', return_value=invalid):
            with self.assertRaises(RuntimeError):
                recovery.bind(70)
        with patch('psutil.Process', return_value=lobby), patch(
                'macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process', return_value=None) as discover:
            recovery.bind(lobby.pid)
        self.assertIsNone(recovery.desktop)
        discover.assert_called_once_with(lobby)
        desktop.close.assert_called_once()

    def test_invalidated_binding_still_rejects_another_live_owned_launch(self):
        recovery, root, client, lobby = self.fixture()
        recovery.client = None
        recovery.launched = Mock(pid=70)
        recovery.launched.poll.return_value = None
        with patch.object(recovery, 'starting_clients', return_value=[client]):
            with self.assertRaisesRegex(RuntimeError, '不能改绑'):
                recovery.bind_starting_client(client)
