"""Confirm existing RPG sockets through real encoded reads and incoming replies."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import encode_rpc
from tools import ssjj_create_room as cli


class AdventureChannelConfirmationTests(TestCase):
    def setUp(self):
        self.now = 0.0
        self.sent = []
        self.reply_after = 1
        self.bridge = AdventureBridge(Mock())
        self.bridge.pid = 73
        self.bridge.script = object()
        self.bridge.master_socket = 'master'
        self.bridge.rpg_socket = 'rpg'
        self.bridge.rpg_port = 2401
        self.bridge.adventure_user_id = 101
        self.bridge.channel_entry_sent = True
        self.bridge.enter_room_adventure = Mock(return_value=False)
        self.bridge._send_packet = self.send_packet
        self.stopped = Mock()
        self.stopped.is_set.return_value = False
        self.stopped.wait.side_effect = self.wait
        self.client = SimpleNamespace(bridge=self.bridge, stopped=self.stopped)
        self.enterContext(patch.object(cli, 'monotonic', side_effect=lambda: self.now))
        self.enterContext(patch.object(cli, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(cli, 'lobby_pid', return_value=73))

    def send_packet(self, target, packet, stopped, **kwargs):
        # AdventureBridge.send runs the production codec before this transport seam.
        self.assertEqual(packet, encode_rpc('getRpgRoomList', []))
        self.assertFalse(self.bridge.rpg_authenticated)
        self.sent.append((self.now, target, kwargs))
        return True

    def wait(self, seconds):
        self.now += seconds
        if self.reply_after is not None and len(self.sent) >= self.reply_after:
            self.assertFalse(self.bridge.rpg_authenticated)
            self.bridge.observe('rpg', 'in', {
                'functionName': 'callbackGetRpgRoomList', 'parameters': [[]]}, 2401)

    def test_known_socket_reads_immediately_and_waits_for_real_reply(self):
        cli._confirm_adventure_channel(self.client)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][0], 0)
        self.assertTrue(self.sent[0][2]['recover_receipt'])
        self.assertTrue(self.bridge.rpg_authenticated)

    def test_unanswered_read_retries_at_five_seconds_before_reply(self):
        self.reply_after = 2
        cli._confirm_adventure_channel(self.client)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0][0], 0)
        self.assertGreaterEqual(self.sent[1][0], 5)
        self.assertLess(self.sent[1][0], 5.16)
        self.assertTrue(self.bridge.rpg_authenticated)

    def test_unknown_socket_keeps_existing_probe_path(self):
        self.bridge.rpg_socket = None
        self.bridge.heartbeat_sockets.add('rpg')
        cli._confirm_adventure_channel(self.client)
        self.assertEqual(len(self.sent), 1)
        self.bridge.enter_room_adventure.assert_not_called()
        self.assertTrue(self.bridge.rpg_authenticated)

    def test_transport_error_is_visible_without_authentication(self):
        self.bridge._send_packet = Mock(side_effect=RuntimeError('transport failed'))
        with self.assertRaisesRegex(RuntimeError, 'transport failed'):
            cli._confirm_adventure_channel(self.client)
        self.assertFalse(self.bridge.rpg_authenticated)
