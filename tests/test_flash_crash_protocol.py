"""Verify the local protocol boundaries without touching a running client."""
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution import flash_crash_protocol as flash_crash


class FlashCrashTests(unittest.TestCase):
    def test_only_one_official_lobby_target_can_be_selected(self):
        lobby = {"type": "page", "url": "https://cdn.4399ssjj.com/s1/lobby_truly.php",
                 "id": "lobby-1", "webSocketDebuggerUrl": "ws://elsewhere.invalid/page"}
        other = {**lobby, "url": "https://other.invalid/s1/lobby_truly.php"}
        for targets, expected in (
            ([other], None),
            ([lobby, {**lobby, "id": "lobby-2"}], None),
            ([other, lobby], "ws://127.0.0.1:2012/devtools/page/lobby-1"),
        ):
            with self.subTest(target_count=len(targets), expected=expected), \
                    patch.object(flash_crash, "HTTPConnection") as http:
                response = http.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps(targets).encode()
                self.assertEqual(flash_crash._lobby_socket_url(), expected)
                http.return_value.close.assert_called_once_with()

    def test_listener_must_belong_to_the_bound_game_tree(self):
        client = Mock(pid=42)
        game = Path('E:/Wanted').resolve()
        client.exe.return_value = str(game / 'MicroClient64' / 'MicroClient.exe')
        root = Mock(pid=9)
        listener = SimpleNamespace(pid=client.pid, laddr=("127.0.0.1", 2012), raddr=())
        with patch.object(flash_crash.psutil, "net_connections", return_value=[listener]), \
                patch.object(flash_crash.psutil, "Process", return_value=client), \
                patch.object(Path, "is_file", return_value=True):
            client.parents.return_value = [Mock(pid=17)]
            self.assertIsNone(flash_crash._microclient_listener(game, root))
            client.parents.return_value = [root]
            self.assertIs(flash_crash._microclient_listener(game, root), client)

    def test_evaluate_requires_matching_socket_owner_and_enabled_monitor(self):
        client = Mock(pid=42)
        ws = Mock()
        local, peer = ("127.0.0.1", 49152), ("127.0.0.1", 2012)
        ws.sock.getsockname.return_value = local
        ws.sock.getpeername.return_value = peer
        ws.recv.return_value = '{"id":1,"result":{"result":{"value":"sent"}}}'
        stop = threading.Event()
        cases = ((43, False, False, None), (42, True, False, None),
                 (42, False, True, None), (42, False, False, "sent"))
        for owner, disabled, workflow_starts, expected in cases:
            with self.subTest(owner=owner, disabled=disabled, workflow_starts=workflow_starts):
                ws.reset_mock()
                stop.clear()
                busy = threading.Event()

                def connect(*args, **kwargs):
                    if disabled:
                        stop.set()
                    if workflow_starts:
                        busy.set()
                    return ws

                connection = SimpleNamespace(pid=owner, laddr=peer, raddr=local)
                with patch.object(flash_crash, "_microclient_listener", return_value=client), \
                        patch.object(flash_crash, "_lobby_socket_url", return_value="ws://127.0.0.1:2012/page"), \
                        patch("websocket.create_connection", side_effect=connect) as create, \
                        patch.object(flash_crash.psutil, "net_connections", return_value=[connection]):
                    self.assertEqual(flash_crash.check_flash_crash(
                        stop, relogin=True, blocked=busy.is_set), expected)
                self.assertEqual(create.call_args.kwargs["redirect_limit"], 0)
                ws.close.assert_called_once_with(timeout=0)
                if expected:
                    request = json.loads(ws.send.call_args.args[0])
                    self.assertEqual(request["method"], "Runtime.evaluate")
                    self.assertTrue(request["params"]["expression"].endswith("(true)"))
                else:
                    ws.send.assert_not_called()

    def test_missing_websocket_dependency_reports_status_without_connecting(self):
        with patch.dict(sys.modules, {"websocket": None}):
            self.assertEqual(flash_crash.check_flash_crash(threading.Event()), "missing_dependency")
