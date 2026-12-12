"""Exercise the HUD bridge without widgets, native input, or child processes."""
import json
import os
from pathlib import Path
import socket
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.qt.private_mini import PrivateMiniBridge


class StalledSocket:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.sent = []

    def sendall(self, data):
        self.entered.set()
        if not self.release.wait(2):
            raise TimeoutError('controlled slow HUD')
        self.sent.append(json.loads(data))

    def shutdown(self, _how):
        self.release.set()

    def close(self):
        self.release.set()


class PrivateMiniBackpressureTests(unittest.TestCase):
    def make_bridge(self):
        context = SimpleNamespace(settings={}, toggle_pause=Mock(), stop_execution=Mock())
        bridge = PrivateMiniBridge(context)
        process = Mock()
        process.poll.return_value = None
        bridge._process = process
        def cleanup():
            bridge.shutdown()
            if bridge._send_thread is not None:
                bridge._send_thread.join(1)
                self.assertFalse(bridge._send_thread.is_alive())
        self.addCleanup(cleanup)
        return bridge

    def test_status_returns_while_hud_transport_is_stalled(self):
        bridge = self.make_bridge()
        client = StalledSocket()
        bridge._client = client
        self.addCleanup(client.release.set)
        returned = threading.Event()

        def update():
            bridge.handle_event({'kind': 'status', 'text': '等待大厅'})
            returned.set()

        caller = threading.Thread(target=update)
        caller.start()
        try:
            self.assertTrue(client.entered.wait(1))
            self.assertTrue(returned.wait(.15), 'HUD sendall blocked the event caller')
        finally:
            client.release.set()
            caller.join(2)

    def test_record_controlled_status_burst_cost(self):
        bridge = self.make_bridge()
        client = StalledSocket()
        bridge._client = client
        release = threading.Timer(.25, client.release.set)
        release.start()
        try:
            started = time.perf_counter()
            for index in range(100):
                bridge.handle_event({'kind': 'status', 'text': f'等待大厅 {index}'})
            bridge.handle_event({'kind': 'finished', 'ok': False, 'detail': 'controlled'})
            elapsed_ms = (time.perf_counter() - started) * 1000
        finally:
            client.release.set()
            release.join(1)
        work = Path('.tmp/multitask-interaction')
        work.mkdir(parents=True, exist_ok=True)
        result = {'workload': '100 status + finished; controlled HUD send stalled for 250 ms',
                  'caller_elapsed_ms': elapsed_ms, 'network_wait_ms': 250,
                  'real_gui_latency': 'not measured'}
        (work / f'hud-{os.environ.get("MACROFLOW_BENCHMARK_LABEL", "current")}.json').write_text(
            json.dumps(result, indent=2), encoding='utf-8')

    def test_slow_hud_does_not_block_later_stop_or_pause_commands(self):
        bridge = self.make_bridge()
        client = StalledSocket()
        bridge._client = client
        self.addCleanup(client.release.set)
        caller = threading.Thread(target=lambda: bridge.handle_event({'kind': 'status', 'text': '等待'}))
        caller.start()
        self.assertTrue(client.entered.wait(1))
        returned = threading.Event()

        def stop_update():
            bridge.handle_event({'kind': 'stopped'})
            returned.set()

        stop = threading.Thread(target=stop_update)
        stop.start()
        try:
            bridge._dispatch_command('toggle_pause')
            bridge._dispatch_command('stop')
            bridge.context.toggle_pause.assert_called_once_with()
            bridge.context.stop_execution.assert_called_once_with()
            self.assertTrue(returned.wait(.15), 'stopped event waited for stalled HUD lock')
        finally:
            client.release.set()
            caller.join(2)
            stop.join(2)

    def test_main_window_status_path_returns_without_waiting_for_sender(self):
        from macroflow.ui.qt.app import MainWindow

        bridge = self.make_bridge()
        bridge.context.recording = SimpleNamespace(running=False)
        client = StalledSocket()
        bridge._client = client
        self.addCleanup(client.release.set)
        window = SimpleNamespace(context=bridge.context, mini=None, _private_mini=bridge,
                                 _scheduled_session=None, _execution_window=Mock(), _update_controls=Mock(),
                                 navigation_minimap=Mock())
        with patch('macroflow.ui.qt.app.companion_workspace', return_value=None), \
                patch('macroflow.ui.qt.app.private_desktop_enabled', return_value=True):
            MainWindow._on_playback_event(window, {'kind': 'status', 'text': '等待大厅'})
        self.assertTrue(client.entered.wait(1))
        window._update_controls.assert_called_once_with()
        self.assertFalse(client.release.is_set())

    def test_progress_is_bounded_and_terminal_events_keep_order(self):
        bridge = self.make_bridge()
        bridge.handle_event({'kind': 'started', 'workflow_id': 7, 'workflow_run': 1})
        for index in range(1000):
            bridge.handle_event({'kind': 'status', 'text': str(index), 'workflow_id': 7, 'workflow_run': 1})
        bridge.handle_event({'kind': 'paused', 'paused': True})
        bridge.handle_event({'kind': 'finished', 'ok': False})
        bridge.handle_event({'kind': 'stopped'})
        with bridge._lock:
            self.assertEqual([p['event']['kind'] for p in bridge._pending],
                             ['started', 'status', 'paused', 'finished', 'stopped'])
            self.assertEqual(bridge._pending[1]['event']['text'], '999')
            client = StalledSocket()
            client.release.set()
            bridge._client = client
            bridge._send_ready.set()
        deadline = time.monotonic() + 1
        while len(client.sent) < 5 and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual([p['event']['kind'] for p in client.sent],
                         ['started', 'status', 'paused', 'finished', 'stopped'])

    def test_lifecycle_and_scope_boundaries_prevent_invalid_coalescing(self):
        bridge = self.make_bridge()
        events = [
            {'kind': 'status', 'text': 'old', 'workflow_id': 1, 'workflow_run': 1},
            {'kind': 'paused', 'paused': True},
            {'kind': 'status', 'text': 'new', 'workflow_id': 1, 'workflow_run': 1},
            {'kind': 'status', 'text': 'other run', 'workflow_id': 1, 'workflow_run': 2},
        ]
        for event in events:
            bridge.handle_event(event)
        with bridge._lock:
            self.assertEqual([p['event'] for p in bridge._pending], events)

    def test_queue_pressure_does_not_evict_finished_or_stopped_for_progress(self):
        bridge = self.make_bridge()
        bridge.handle_event({'kind': 'finished'})
        bridge.handle_event({'kind': 'stopped'})
        for run in range(1000):
            bridge.handle_event({'kind': 'progress', 'text': 'step', 'workflow_run': run})
        with bridge._lock:
            self.assertEqual(len(bridge._pending), 64)
            self.assertEqual([p['event']['kind'] for p in bridge._pending[:2]], ['finished', 'stopped'])
            self.assertEqual(bridge._pending[-1]['event']['workflow_run'], 999)

    def test_lifecycle_only_overflow_is_diagnosed_and_disconnects(self):
        bridge = self.make_bridge()
        # No sender/client means the peer has not consumed any of the queued states.
        for _ in range(64):
            bridge.handle_event({'kind': 'paused'})
        with self.assertLogs('macroflow.ui.qt.private_mini', level='WARNING') as captured:
            bridge.handle_event({'kind': 'stopped'})
        self.assertTrue(any('发送队列已满' in line for line in captured.output))
        self.assertEqual(len(bridge._pending), 0)

    def test_unused_log_events_are_not_serialized_or_enqueued_for_hud(self):
        bridge = self.make_bridge()
        value = Mock()
        value.__str__ = Mock(side_effect=AssertionError('HUD should not serialize action trace'))
        bridge.handle_event({'kind': 'action_trace', 'action': value})
        self.assertEqual(bridge._pending, [])
        self.assertIsNone(bridge._send_thread)

    def test_real_closed_socket_disconnect_is_diagnosed_off_caller(self):
        bridge = self.make_bridge()
        client, peer = socket.socketpair()
        self.addCleanup(peer.close)
        self.addCleanup(client.close)
        client.close()
        bridge._client = client
        with self.assertLogs('macroflow.ui.qt.private_mini', level='WARNING') as captured:
            bridge.handle_event({'kind': 'status', 'text': 'waiting'})
            deadline = time.monotonic() + 1
            while bridge._client is not None and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertIsNone(bridge._client)
        self.assertIsNone(bridge._client)
        self.assertTrue(any('发送超时或连接中断' in line for line in captured.output))
        self.assertEqual(client.fileno(), -1)

    def test_send_timeout_disconnects_but_old_failure_cannot_remove_new_client(self):
        bridge = self.make_bridge()
        failed = Mock()
        failed.sendall.side_effect = socket.timeout('controlled native timeout')
        replacement = Mock()
        bridge._client = replacement
        with self.assertLogs('macroflow.ui.qt.private_mini', level='WARNING'):
            self.assertFalse(bridge._write_line(failed, {'event': {'kind': 'finished'}}))
        self.assertIs(bridge._client, replacement)
        failed.close.assert_called_once_with()
        replacement.close.assert_not_called()

    def test_authenticated_reader_keeps_idle_and_partial_control_commands(self):
        bridge = self.make_bridge()
        conn = Mock()
        hello = (json.dumps({'token': bridge._token}) + '\n').encode()
        conn.recv.side_effect = [hello, socket.timeout(), b'{"command":"toggle_',
                                socket.timeout(), b'pause"}\n{"command":"stop"}\n', b'']
        bridge._serve_client(conn)
        self.assertEqual([call.args[0] for call in conn.settimeout.call_args_list], [5, .5])
        bridge.context.toggle_pause.assert_called_once_with()
        bridge.context.stop_execution.assert_called_once_with()
        self.assertIsNone(bridge._client)

    def test_partial_commands_survive_idle_receive_timeout(self):
        bridge = self.make_bridge()
        conn = Mock()
        conn.recv.side_effect = [b'{"token":"value"}\n', socket.timeout(),
                                b'{"command":"toggle_', socket.timeout(),
                                b'pause"}\n{"command":"stop"}\n', b'']
        self.assertEqual([json.loads(line) for line in bridge._read_lines(conn)],
                         [{'token': 'value'}, {'command': 'toggle_pause'}, {'command': 'stop'}])

    def test_shutdown_wakes_blocked_sender_and_closes_transport(self):
        bridge = self.make_bridge()
        client = StalledSocket()
        bridge._client = client
        bridge.handle_event({'kind': 'status', 'text': 'waiting'})
        self.assertTrue(client.entered.wait(1))
        bridge.shutdown()
        bridge._send_thread.join(1)
        self.assertFalse(bridge._send_thread.is_alive())
        self.assertTrue(client.release.is_set())


if __name__ == '__main__':
    unittest.main()
