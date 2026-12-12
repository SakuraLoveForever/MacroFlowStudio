"""Connection discovery must also work after entering adventure before attaching."""
import threading
import unittest
from unittest.mock import Mock
from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import FrameStream
from tests import test_adventure_plugin as fixture
from tests.helpers.adventure_transport import mock_packet_send

class AdventureConnectionDiscoveryTests(unittest.TestCase):
    def test_account_discovery_is_requested_by_the_running_plugin(self):
        p=fixture.AdventurePluginTests.loading_plugin(self)
        p.room_only=True
        p.session.phase='idle'
        p.session.entered_at=None
        p.bridge.master_socket=None
        p.bridge.rpg_socket=None
        p.bridge.probe_master=Mock(return_value=True)
        p.tick(10)
        p.bridge.probe_master.assert_called_once_with(p.activity_stop)
        p.bridge.send.assert_not_called()

    def test_decoded_channel_without_heartbeat_is_queried_once(self):
        receiver=Mock()
        b=AdventureBridge(receiver)
        b.script=Mock()
        wire = mock_packet_send(b)
        b.master_socket='master'
        b.observe('channel','in',{'functionName':'callbackGetReducedRankByPage','parameters':[]},2401)
        b.observe('chat','in',{'functionName':'onSyncNewMessage','parameters':[]},2402)
        stopped=threading.Event()
        self.assertTrue(b.probe_rpg(stopped))
        socket, packet, _token = wire.call_args.args
        self.assertEqual(socket,'channel')
        self.assertEqual(FrameStream().feed(bytes(packet))[0]['functionName'],'getRpgRoomList')
        self.assertIsNone(b.rpg_socket)
        self.assertFalse(b.probe_rpg(stopped))
        b.observe('channel','in',{'functionName':'callbackGetRpgRoomList','parameters':[[]]},2401)
        self.assertEqual(b.rpg_socket,'channel')
        receiver.receive.assert_called_once()

    def test_channel_initialization_requires_current_account_and_sends_once(self):
        receiver=Mock(player=None,guild=None)
        b=AdventureBridge(receiver)
        b.script=Mock()
        wire = mock_packet_send(b)
        b.master_socket='master'
        stopped=threading.Event()
        self.assertFalse(b.enter_adventure(stopped))
        receiver.player={};receiver.guild=''
        self.assertTrue(b.enter_adventure(stopped))
        socket, packet, _token = wire.call_args.args
        obj=FrameStream().feed(bytes(packet))[0]
        self.assertEqual(socket,'master')
        from macroflow.execution.adventure_protocol import arguments
        self.assertEqual((obj['functionName'],arguments(obj)),('getGameChannelServerInfo',['rpg',None]))
        self.assertFalse(b.enter_adventure(stopped))

    def test_missing_channel_initializes_only_after_adventure_home_is_confirmed(self):
        from tests.test_adventure_rooms import player
        p=fixture.AdventurePluginTests.loading_plugin(self)
        p.room_only=True;p.session.phase='idle';p.session.entered_at=None
        p.session.player=player();p.session.guild=''
        p.bridge.master_socket='master';p.bridge.rpg_socket=None
        p.bridge.enter_adventure=Mock(return_value=True)
        p.entry.step=Mock(return_value=False)
        p.tick(10)
        p.bridge.enter_adventure.assert_not_called()
        p.entry.step.return_value=True
        p.tick(11)
        p.bridge.enter_adventure.assert_called_once_with(p.activity_stop)

    def test_channel_home_confirmation_uses_native_air_stage_width(self):
        p=fixture.AdventurePluginTests.loading_plugin(self)
        self.assertEqual(p.entry.template_reference_width,1024)

    def test_natural_channel_request_is_not_duplicated(self):
        receiver=Mock(player={},guild='')
        b=AdventureBridge(receiver);b.script=Mock();b.master_socket='master'
        wire = mock_packet_send(b)
        b.observe('master','out',{'functionName':'getGameChannelServerInfo','parameters':['rpg',None]},2000)
        self.assertFalse(b.enter_adventure(threading.Event()))
        wire.assert_not_called()

    def test_stop_and_unconfirmed_relogin_block_channel_initialization(self):
        receiver=Mock(player={},guild='')
        b=AdventureBridge(receiver,after_restart=True);b.script=Mock();b.master_socket='master'
        self.assertFalse(b.enter_adventure(threading.Event()))
        b.natural_login_seen=True
        stopped=threading.Event();stopped.set()
        with self.assertRaises(InterruptedError):b.enter_adventure(stopped)
        self.assertFalse(b.channel_entry_sent)

    def test_channel_allocation_cannot_choose_another_channel_or_server(self):
        from macroflow.execution.adventure_protocol import encode_rpc
        for params in (['chat',None],['rpg',1],['rpg','1']):
            with self.subTest(params=params),self.assertRaises(ValueError):
                encode_rpc('getGameChannelServerInfo',params)
