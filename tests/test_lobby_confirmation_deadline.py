"""Bound every native setup/read stage to the caller's one login deadline."""
from contextlib import contextmanager
from threading import Event
import unittest
import time
from unittest.mock import Mock, patch

from macroflow.execution import adventure_bridge as bridge_module
from macroflow.execution.adventure_bridge import AdventureBridge, GameRuntimeFailure


class LobbyConfirmationDeadlineTests(unittest.TestCase):
    def test_stopped_or_expired_connect_never_looks_up_or_attaches_a_process(self):
        for stopped, deadline in ((True, 10.), (False, 0.)):
            with self.subTest(stopped=stopped):
                event = Event()
                if stopped:
                    event.set()
                with (patch.object(bridge_module.time, 'monotonic', return_value=1.),
                      patch.object(bridge_module.psutil, 'Process') as process,
                      self.assertRaises((InterruptedError, GameRuntimeFailure))):
                    AdventureBridge(Mock()).connect(123, stopped=event, deadline=deadline)
                process.assert_not_called()

    def test_attach_create_and_load_receive_the_remaining_shared_budget(self):
        now, budgets = [0.], []
        session = Mock()
        script = session.create_script.return_value
        @contextmanager
        def bounded(seconds, *args):
            budgets.append(seconds)
            self.assertLessEqual(seconds, 1. - now[0] + 1e-10)
            yield
        def attach(*args, **kwargs):
            now[0] += .2
            return session
        def create(*args):
            now[0] += .3
            return script
        def load():
            now[0] += .1
            script.on.call_args.args[1]({'type': 'send', 'payload': {'kind': 'agent_ready'}}, None)
        session.create_script.side_effect, script.load.side_effect = create, load
        process = Mock(**{'name.return_value': 'AirLobbyPreloader.exe', 'create_time.return_value': 5.})
        with (patch.object(bridge_module.time, 'monotonic', side_effect=lambda: now[0]),
              patch.object(bridge_module, 'frida_native_deadline', bounded),
              patch.object(bridge_module, 'attach_with_retry', side_effect=attach),
              patch.object(bridge_module.psutil, 'Process', return_value=process)):
            bridge = AdventureBridge(Mock())
            bridge.connect(123, expected_identity=(123, 5.), deadline=1., stopped=Event())
            bridge._messages.close()
        self.assertEqual(len(budgets), 3)
        self.assertAlmostEqual(budgets[0], 1.)
        self.assertAlmostEqual(budgets[1], .8)
        self.assertAlmostEqual(budgets[2], .5)

    def test_master_probe_passes_the_total_deadline_to_the_existing_send_receipt_wait(self):
        bridge = AdventureBridge(Mock())
        bridge.script, bridge.session = object(), object()
        bridge.last_rpc['candidate'] = 'heartBeat'
        bridge.socket_tokens['candidate'] = 1
        bridge._send_packet = Mock(return_value=True)
        self.assertTrue(bridge.probe_master(Event(), read_deadline=42.))
        self.assertEqual(bridge._send_packet.call_args.kwargs['deadline'], 42.)
        self.assertFalse(bridge.probe_master(Event(), read_deadline=42.))
        bridge._send_packet.assert_called_once()

    def test_attach_retry_delay_cannot_restart_the_total_deadline(self):
        class TransportError(Exception):
            pass
        fake = Mock(TransportError=TransportError)
        fake.attach.side_effect = TransportError('not ready')
        now = [0.]
        def sleep(seconds):
            now[0] += seconds
        with (patch.object(bridge_module.time, 'monotonic', side_effect=lambda: now[0]),
              patch.object(bridge_module.time, 'sleep', side_effect=sleep),
              self.assertRaises(TimeoutError)):
            bridge_module.attach_with_retry(fake, 123, deadline=.2, delay=.4, stopped=Event())
        self.assertEqual(now[0], .2)
        fake.attach.assert_called_once()

    def test_read_receipt_and_its_reconciliation_share_the_expiring_deadline(self):
        bridge = AdventureBridge(Mock())
        bridge.script, bridge.session = Mock(), object()
        bridge.master_socket = 'master'
        bridge.socket_tokens['master'] = 1
        started = time.monotonic()
        with self.assertRaises(bridge_module.NativeReadReceiptTimeout):
            bridge._send_packet(bridge._send_target('master'), b'fake-request', Event(),
                                recover_receipt=True, deadline=started + .02)
        self.assertLess(time.monotonic() - started, .2)
        kinds = [call.args[0]['type'] for call in bridge.script.post.call_args_list]
        self.assertEqual(kinds, ['send_packet', 'send_receipt'])

    def test_stop_after_script_load_retires_the_session_once_and_never_sends_a_query(self):
        from tests.helpers.adventure_transport import mock_lobby_session
        session, stop = mock_lobby_session(), Event()
        script = session.create_script.return_value
        script.load.side_effect = stop.set
        process = Mock(**{'name.return_value': 'AirLobbyPreloader.exe', 'create_time.return_value': 5.})
        @contextmanager
        def bounded(*args):
            yield
        with (patch.object(bridge_module, 'frida_native_deadline', bounded),
              patch.object(bridge_module, 'attach_with_retry', return_value=session),
              patch.object(bridge_module.psutil, 'Process', return_value=process)):
            bridge = AdventureBridge(Mock())
            with self.assertRaises(InterruptedError):
                bridge.connect(123, expected_identity=(123, 5.), deadline=time.monotonic() + 1., stopped=stop)
            bridge.close()
        session.detach.assert_called_once()
        script.post.assert_not_called()
