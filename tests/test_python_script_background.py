"""Backend query bridge for Python scripts (ctx.query / background_query action)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from macroflow.execution.player import MacroPlayer
from macroflow.execution.python_script import ScriptContext, _request


class _Connection:
    def __init__(self):
        self.sent = []

    def send(self, payload):
        self.sent.append(payload)

    def recv(self):
        return True, {"ok": 1}


class ScriptContextQueryTests(unittest.TestCase):
    def test_query_forwards_name_and_args_to_the_host(self):
        connection = _Connection()
        context = ScriptContext(connection, None)
        context.query("getRpgRoomList")
        self.assertEqual(connection.sent, [("query", {"name": "getRpgRoomList", "args": []})])

    def test_request_routes_the_query_to_the_player(self):
        calls = []
        player = SimpleNamespace(background_query=lambda name, args: calls.append((name, args)) or {"ok": 1})
        result = _request("query", {"name": "getTeamInfo", "args": [3]}, player, None, set(), 0, {})
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(calls, [("getTeamInfo", [3])])


class RewardWriterTests(unittest.TestCase):
    def test_writer_shares_the_bridge_and_the_send_lock(self):
        import threading

        from macroflow.execution.lobby_rewards import RewardWriter

        sent = []
        bridge = SimpleNamespace(session=object(), send=lambda role, name, params, stopped: sent.append(
            (role, name, params)))
        writer = RewardWriter(bridge, threading.Event())
        self.assertTrue(writer.ready)
        writer.send({"functionName": "getRpgRoomList", "parameters": []})
        self.assertEqual(sent, [("master", "getRpgRoomList", [])])

    def test_writer_refuses_to_send_without_an_attached_lobby(self):
        import threading

        from macroflow.execution.lobby_rewards import RewardWriter

        with self.assertRaises(RuntimeError):
            RewardWriter(None, threading.Event()).send({"functionName": "getRpgRoomList",
                                                        "parameters": []})

    def test_writer_rejects_a_malformed_request(self):
        import threading

        from macroflow.execution.lobby_rewards import RewardWriter

        bridge = SimpleNamespace(session=object(), send=lambda *args: None)
        writer = RewardWriter(bridge, threading.Event())
        with self.assertRaises(ValueError):
            writer.send({"functionName": "", "parameters": []})


class BackgroundQueryTests(unittest.TestCase):
    def test_python_hook_returns_the_host_result(self):
        player = MacroPlayer()
        player.on_background_query = lambda name, args: {"name": name, "args": args}
        self.assertEqual(player.background_query("getRpgRoomList", []), {"name": "getRpgRoomList", "args": []})

    def test_without_a_bridge_the_hook_refuses(self):
        player = MacroPlayer()
        with self.assertRaises(RuntimeError):
            player.background_query("getRpgRoomList", [])

    def test_missing_name_is_refused(self):
        player = MacroPlayer()
        with self.assertRaises(RuntimeError):
            player._execute_action({"type": "background_query"}, None)

    def test_a_failed_request_fails_the_row(self):
        # 发不出去还按“这一行做完了”往下跑，后面依赖数据的行会拿旧值继续。
        player = MacroPlayer()

        def broken(name, args):
            raise RuntimeError("尚未挂接游戏大厅，请先启动并登录游戏大厅")

        player.on_background_query = broken
        with self.assertRaises(RuntimeError):
            player._execute_action({"type": "background_query", "name": "getTeamInfo"}, None)


class ContextRelayTests(unittest.TestCase):
    def make_context(self):
        from macroflow.ui.qt.context import AppContext

        context = AppContext.__new__(AppContext)
        context.lobby_rewards = None
        context.warehouse_service = None
        context.adventure_plugin = None
        context.logs = []
        context._append_log = context.logs.append
        return context

    def test_first_request_starts_the_relay_once(self):
        from unittest import mock

        from macroflow.ui.qt import context as context_module

        context = self.make_context()
        started = []

        class FakeRewards:
            def __init__(self):
                self.write = mock.Mock(ready=True)
                self.stop = mock.Mock()

            def watch_lobby(self):
                started.append(True)

        with mock.patch.object(context_module, "LobbyRewards", FakeRewards),                 mock.patch.object(context_module.threading, "Thread") as thread:
            thread.return_value.start.side_effect = lambda: started.append("thread")
            first = context._background_query("getTeamInfo", [])
            second = context._background_query("getRpgRoomList", [])
            self.assertEqual(thread.call_count, 1)
        self.assertEqual(first, {"functionName": "getTeamInfo", "sent": True, "ready": True})
        self.assertEqual(second["functionName"], "getRpgRoomList")
        self.assertEqual(context.lobby_rewards.write.send.call_count, 2)

    def test_claims_wait_for_the_server_instead_of_just_sending(self):
        from unittest import mock

        context = self.make_context()
        rewards = mock.Mock()
        rewards.ready = True
        rewards.claim_month_card = mock.Mock()
        rewards.claim_free_event = mock.Mock()
        rewards.write = mock.Mock(ready=True)
        context.lobby_rewards = rewards

        context._background_query("claimMonthlyCardPack", [])
        rewards.claim_month_card.assert_called_once_with()
        context._background_query("fetchRpgAdventureReward", [2])
        rewards.claim_free_event.assert_called_once_with()
        # 领取走 claim_* 的确认等待，绝不能直接 writer.send 就当作成功。
        rewards.write.send.assert_not_called()

    def test_passive_warehouse_listener_coexists_while_active_adventure_owns_the_relay(self):
        from unittest import mock

        context = self.make_context()
        context.warehouse_service = mock.Mock()
        with mock.patch('macroflow.ui.qt.context.LobbyRewards') as rewards, \
                mock.patch('macroflow.ui.qt.context.threading.Thread'):
            self.assertIs(context._ensure_lobby_rewards(), rewards.return_value)
            context._background_query("getTeamInfo", [])
            rewards.return_value.write.send.assert_called_once()

        context.lobby_rewards = None
        context.warehouse_service = None
        busy = mock.Mock()
        busy.closed.is_set.return_value = False
        context.adventure_plugin = busy
        self.assertIsNone(context._ensure_lobby_rewards())
        # 冒险插件已经关掉的那一轮不算占用。
        busy.closed.is_set.return_value = True
        with mock.patch("macroflow.ui.qt.context.threading"):
            self.assertIsNotNone(context._ensure_lobby_rewards())

    def test_closing_the_relay_releases_the_session(self):
        from unittest import mock

        context = self.make_context()
        rewards = mock.Mock()
        context.lobby_rewards = rewards
        context.close_lobby_rewards()
        rewards.close.assert_called_once_with()
        self.assertIsNone(context.lobby_rewards)


if __name__ == "__main__":
    unittest.main()
