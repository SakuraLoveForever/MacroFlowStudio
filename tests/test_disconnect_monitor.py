"""Background-only checks; never kill a real process or create a window."""
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import psutil
from macroflow.execution.disconnect_monitor import CONSECUTIVE_FAILURES, DisconnectMonitor


def connection(status=psutil.CONN_ESTABLISHED, ip="203.0.113.1", port=443):
    return SimpleNamespace(status=status, raddr=SimpleNamespace(ip=ip, port=port))


class DisconnectMonitorTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock(pid=42)
        self.process.name.return_value = "SSJJ_BattleClient_Unity.exe"
        self.process.create_time.return_value = 100
        self.process.exe.return_value = self.process.name.return_value
        self.process.cmdline.return_value = []
        self.process.net_connections.return_value = [connection()]
        self.log = Mock()
        self.monitor = DisconnectMonitor(self.log)
        self.processes = patch("macroflow.execution.disconnect_monitor.psutil.process_iter",
                               return_value=[self.process])
        self.processes.start()
        self.addCleanup(self.processes.stop)
        flash = patch("macroflow.execution.disconnect_monitor.check_flash_crash", return_value=None)
        self.flash_check = flash.start()
        self.addCleanup(flash.stop)
        # These cases start with a confirmed healthy TCP session. A process
        # that has never exposed one is covered as unknown transport below.
        self.scan()
        self.process.net_connections.reset_mock()
        self.log.reset_mock()

    def scan(self, now=170):
        with patch("macroflow.execution.disconnect_monitor.time.time", return_value=now):
            self.monitor.check_once(threading.Event())

    def scans(self, count, now=170):
        for _ in range(count):
            self.scan(now)

    def test_qt_game_owner_blocks_resident_relogin_during_start_or_cleanup(self):
        from macroflow.ui.qt.context import AppContext
        owner = SimpleNamespace(running=False, owns_game_resources=False)
        context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                  _pending_workflow_restart=0, _adventure_start_lock=threading.Lock(),
                                  recovery=SimpleNamespace(phase="idle"), adventure_plugin=owner)
        self.assertFalse(AppContext._flash_relogin_blocked(context))
        with context._adventure_start_lock:
            self.assertTrue(AppContext._flash_relogin_blocked(context))
        owner.owns_game_resources = True
        self.assertTrue(AppContext._flash_relogin_blocked(context))

    def test_flash_relogin_does_not_need_a_battle_process(self):
        self.flash_check.reset_mock()
        self.flash_check.return_value = "sent"
        stop = threading.Event()
        with patch("macroflow.execution.disconnect_monitor.psutil.process_iter", return_value=[]):
            self.monitor.check_once(stop)
        self.flash_check.assert_called_once_with(stop, relogin=True, blocked=None)
        self.assertIn("已调用客户端重新登陆", self.log.call_args.args[0])

    def test_confirmed_disconnect_notifies_the_host(self):
        calls = []
        monitor = DisconnectMonitor(self.log, on_confirmed_disconnect=calls.append)
        with patch("macroflow.execution.disconnect_monitor.time.time", return_value=170):
            monitor.check_once(threading.Event())          # healthy baseline
        self.process.net_connections.return_value = []
        with patch("macroflow.execution.disconnect_monitor.time.time", return_value=170):
            for _ in range(CONSECUTIVE_FAILURES):
                monitor.check_once(threading.Event())
        self.assertEqual(len(calls), 1)
        self.assertIn("已结束", calls[0])

    def test_only_exact_target_name_after_twenty_seconds(self):
        for name, now in [("other.exe", 121), ("SSJJ_BattleClient_Unity.exe", 120)]:
            with self.subTest(name=name, now=now):
                self.process.name.return_value = name
                self.scans(CONSECUTIVE_FAILURES + 1, now)
                self.process.net_connections.assert_not_called()
                self.process.kill.assert_not_called()

    def test_empty_connection_table_is_ignored_while_the_client_is_starting(self):
        # 刚进战斗的「等待对手 / 加载资源」阶段连接表是空的，这时候不能算异常。
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES + 2, now=100 + 45)
        self.process.net_connections.assert_not_called()
        self.process.kill.assert_not_called()
        self.scans(CONSECUTIVE_FAILURES, now=100 + 61)
        self.process.kill.assert_called_once_with()

    def _current_launch_log(self):
        base = Path('.tmp/disconnect-monitor')
        base.mkdir(parents=True, exist_ok=True)
        exe = Path(self.enterContext(TemporaryDirectory(dir=base))) / self.process.name()
        self.process.exe.return_value = str(exe)
        self.process.cmdline.return_value = [str(exe), '--la', 'current-launch']
        self.process.is_running.return_value = True
        log = exe.parent / 'log' / 'debug.log'
        log.parent.mkdir()
        return log

    def test_early_battle_tcp_eof_counts_after_grace_without_sampled_established_tcp(self):
        self.monitor = DisconnectMonitor(self.log)
        self.scan(now=105)
        log = self._current_launch_log()
        log.write_text(
            '05:37:56,555 INFO FpsDisplay - Run From Command Unity.exe --la current-launch\n'
            '05:37:59,345 INFO TcpSocket - Connect Tcp Success!\n'
            '05:37:59,355 INFO Now Send LoginData To Server,RoomId 7\n'
            '05:37:59,469 INFO OnGameinitDataHandler - Receive Data,Loading.....\n'
            '05:37:59,500 INFO event.stage - StartStageEnum.LoadStart\n'
            '05:38:04,489 ERROR TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0\n'
            '05:38:04,796 INFO event.stage - StartStageEnum.GameStart\n',
            encoding='utf-8')
        self.process.net_connections.return_value = [
            connection(psutil.CONN_CLOSE_WAIT, port=1803),
            connection(ip='127.0.0.1'), connection(port=80)]
        self.scan(now=160)
        self.process.net_connections.assert_not_called()
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.kill.assert_not_called()
        self.scan()
        self.process.kill.assert_called_once_with()
        self.assertIn('EOF', self.log.call_args.args[0])
        self.assertIn('05:38:04,489', self.log.call_args.args[0])

    def test_a_new_logged_tcp_attempt_starts_a_fresh_disconnect_streak(self):
        self.monitor = DisconnectMonitor(self.log)
        log = self._current_launch_log()
        boot = '05:37:56,555 INFO FpsDisplay - Run From Command Unity.exe --la current-launch\n'
        connected = '05:{minute}:59,345 INFO TcpSocket - Connect Tcp Success!\n'
        loading = (
            '05:{minute}:59,355 INFO Now Send LoginData To Server,RoomId 7\n'
            '05:{minute}:59,469 INFO OnGameinitDataHandler - Receive Data,Loading.....\n'
            '05:{minute}:59,500 INFO event.stage - StartStageEnum.LoadStart\n'
            '05:{next_minute}:04,489 ERROR TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0\n')
        self.process.net_connections.return_value = [connection(psutil.CONN_CLOSE_WAIT, port=1803)]
        initial = boot + connected.format(minute=37) + loading.format(minute=37, next_minute=38)
        log.write_text(initial, encoding='utf-8')
        self.scans(CONSECUTIVE_FAILURES - 1)
        second_connect = initial + connected.format(minute=39)
        log.write_text(second_connect, encoding='utf-8')
        self.scan()
        self.process.kill.assert_not_called()
        second = second_connect + loading.format(minute=39, next_minute=40)
        log.write_text(second, encoding='utf-8')
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.kill.assert_not_called()
        # A missed sample may contain both the reconnect and the next EOF.
        log.write_text(second + connected.format(minute=41) + loading.format(minute=41, next_minute=42),
                       encoding='utf-8')
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.kill.assert_not_called()
        self.scan()
        self.process.kill.assert_called_once_with()

    def test_established_connection_is_kept(self):
        self.scan()
        self.process.net_connections.assert_called_once_with(kind="tcp")
        self.process.kill.assert_not_called()

    def test_never_observed_remote_tcp_is_not_authority_to_kill_the_client(self):
        self.monitor = DisconnectMonitor(self.log)
        for connections in ([], [SimpleNamespace(status=psutil.CONN_LISTEN, raddr=())],
                            [connection(psutil.CONN_CLOSE_WAIT)]):
            with self.subTest(connections=connections):
                self.process.net_connections.return_value = connections
                self.scans(CONSECUTIVE_FAILURES + 2)
                self.process.kill.assert_not_called()

    def test_pid_reuse_without_new_healthy_tcp_discards_termination_authority(self):
        self.process.create_time.return_value = 101
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES + 2)
        self.process.kill.assert_not_called()

    def test_healthy_remote_connection_with_listener_is_not_disconnected(self):
        self.process.net_connections.return_value = [
            connection(), SimpleNamespace(status=psutil.CONN_LISTEN, raddr=())]
        self.scans(CONSECUTIVE_FAILURES + 2)
        self.process.kill.assert_not_called()
        self.log.assert_not_called()

    def test_healthy_remote_connection_with_closing_socket_resets_failure_streak(self):
        for state in (psutil.CONN_CLOSE, psutil.CONN_CLOSE_WAIT,
                      psutil.CONN_SYN_SENT, psutil.CONN_TIME_WAIT):
            with self.subTest(state=state):
                self.monitor._failures.clear()
                self.process.kill.reset_mock()
                self.process.net_connections.return_value = []
                self.scans(CONSECUTIVE_FAILURES - 1)
                self.process.net_connections.return_value = [connection(), connection(state)]
                self.scan()
                self.process.net_connections.return_value = []
                self.scans(CONSECUTIVE_FAILURES - 1)
                self.process.kill.assert_not_called()

    def test_only_closing_remote_sockets_still_trigger_disconnect(self):
        self.process.net_connections.return_value = [
            connection(psutil.CONN_CLOSE_WAIT), connection(psutil.CONN_TIME_WAIT)]
        self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_called_once_with()

    def test_process_name_is_case_insensitive(self):
        self.process.name.return_value = "ssjj_battleclient_unity.EXE"
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_called_once_with()

    def test_single_or_double_failure_does_not_disconnect(self):
        # 连续多次才算掉线：偶发一次/两次异常只记日志，不结束战斗端。
        self.process.net_connections.return_value = []
        for count in range(1, CONSECUTIVE_FAILURES):
            with self.subTest(count=count):
                self.scan()
                self.process.kill.assert_not_called()
        self.assertIn('连接异常', self.log.call_args_list[0].args[0])
        self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_called_once_with()

    def test_healthy_check_resets_the_streak(self):
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.net_connections.return_value = [connection()]
        self.scan()
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.kill.assert_not_called()

    def test_restarted_battle_client_starts_a_new_streak(self):
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.create_time.return_value = 200
        self.scans(CONSECUTIVE_FAILURES - 1, now=260)
        self.process.kill.assert_not_called()

    def test_missing_battle_client_resets_the_streak(self):
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES - 1)
        with patch("macroflow.execution.disconnect_monitor.psutil.process_iter",
                   return_value=[]):
            self.scan()
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.kill.assert_not_called()

    def test_no_connections_kills_target_after_consecutive_failures(self):
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_called_once_with()
        self.assertIn("42", self.log.call_args.args[0])

    def test_established_connection_is_kept_with_other_socket_states(self):
        for state in (psutil.CONN_CLOSE, psutil.CONN_CLOSE_WAIT, psutil.CONN_SYN_SENT,
                      psutil.CONN_TIME_WAIT, psutil.CONN_LISTEN):
            with self.subTest(state=state):
                self.process.kill.reset_mock()
                self.process.net_connections.return_value = [connection(), connection(state)]
                self.scans(CONSECUTIVE_FAILURES)
                self.process.kill.assert_not_called()

    def test_loopback_and_remote_port_eighty_are_excluded(self):
        self.process.net_connections.return_value = [
            connection(), connection(psutil.CONN_CLOSE_WAIT, ip="127.0.0.1"),
            connection(psutil.CONN_CLOSE_WAIT, port=80),
        ]
        self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_not_called()
        self.process.net_connections.return_value = [connection(ip="127.0.0.1")]
        self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_called_once_with()

    def test_listener_without_remote_address_is_abnormal(self):
        self.process.net_connections.return_value = [
            SimpleNamespace(status=psutil.CONN_LISTEN, raddr=())]
        self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_called_once_with()

    def test_access_denied_never_counts_as_disconnection(self):
        self.process.net_connections.side_effect = psutil.AccessDenied(42)
        self.scans(CONSECUTIVE_FAILURES + 2)
        self.process.kill.assert_not_called()
        self.assertEqual(self.log.call_count, CONSECUTIVE_FAILURES + 2)

    def test_each_battle_process_has_its_own_consecutive_failure_count(self):
        other = Mock(pid=43)
        other.name.return_value = 'SSJJ_BattleClient_Unity.exe'
        other.create_time.return_value = 101
        other.net_connections.return_value = [connection()]
        self.process.net_connections.return_value = []
        with patch('macroflow.execution.disconnect_monitor.psutil.process_iter',
                   return_value=[self.process, other]):
            self.scan()
            self.monitor._failures.clear()
            other.net_connections.return_value = []
            self.scans(CONSECUTIVE_FAILURES)
        self.process.kill.assert_called_once_with()
        other.kill.assert_called_once_with()

    def test_an_unreadable_connection_table_breaks_the_failure_streak(self):
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.net_connections.side_effect = psutil.AccessDenied(42)
        self.scan()
        self.process.net_connections.side_effect = None
        self.scans(CONSECUTIVE_FAILURES - 1)
        self.process.kill.assert_not_called()

    def test_direct_process_metadata_works_without_shared_iterator_info(self):
        process = SimpleNamespace(pid=44, name=lambda: 'SSJJ_BattleClient_Unity.exe',
                                  create_time=lambda: 100, net_connections=Mock(return_value=[connection()]),
                                  kill=Mock())
        vanished = SimpleNamespace(pid=45, name=Mock(side_effect=psutil.NoSuchProcess(45)))
        with patch('macroflow.execution.disconnect_monitor.psutil.process_iter',
                   return_value=[vanished, process]):
            self.scan()
            process.net_connections.return_value = []
            self.scans(CONSECUTIVE_FAILURES)
        process.kill.assert_called_once_with()

    def test_disabling_then_reenabling_starts_a_new_failure_streak(self):
        self.process.net_connections.return_value = []
        self.scans(CONSECUTIVE_FAILURES - 1)
        with patch('macroflow.execution.disconnect_monitor.threading.Thread'):
            self.monitor.start()
            self.monitor.stop()
            self.monitor.start()
            self.scans(CONSECUTIVE_FAILURES - 1)
            self.monitor.stop()
        self.process.kill.assert_not_called()

    def test_vanished_process_is_ignored(self):
        self.process.net_connections.side_effect = psutil.NoSuchProcess(42)
        self.scans(CONSECUTIVE_FAILURES + 1)
        self.process.kill.assert_not_called()
        self.log.assert_not_called()

    def test_disable_during_scan_prevents_kill(self):
        stop = threading.Event()
        def disconnect(**kwargs):
            stop.set()
            return []
        self.process.net_connections.side_effect = disconnect
        with patch("macroflow.execution.disconnect_monitor.time.time", return_value=121):
            self.monitor.check_once(stop)
        self.process.kill.assert_not_called()

    def test_worker_waits_five_seconds_and_stop_wakes_wait(self):
        stop = Mock()
        stop.wait.side_effect = [False, True]
        with patch.object(self.monitor, "check_once") as check:
            self.monitor._run(stop)
        self.assertEqual([c.args for c in stop.wait.call_args_list], [(5,), (5,)])
        check.assert_called_once_with(stop)

    def test_reenable_uses_new_event_without_reviving_old_worker(self):
        with patch("macroflow.execution.disconnect_monitor.threading.Thread") as thread:
            self.monitor.start()
            old_stop = thread.call_args.kwargs["args"][0]
            self.monitor.start()
            self.assertEqual(thread.call_count, 1)
            self.monitor.stop()
            self.assertTrue(old_stop.is_set())
            self.monitor.start()
            new_stop = thread.call_args.kwargs["args"][0]
            self.assertIsNot(old_stop, new_stop)
            self.assertTrue(old_stop.is_set())
            self.assertFalse(new_stop.is_set())
            self.monitor.stop()
            self.assertTrue(new_stop.is_set())


class DisconnectMonitorControlTests(unittest.TestCase):
    def test_switch_defaults_on_and_root_destruction_stops_worker(self):
        from macroflow.ui.app import disconnect_monitor as ui
        app, parent = Mock(), Mock()
        app.app_settings = {}
        variable = Mock()
        variable.get.return_value = False
        with patch.object(ui.tk, "BooleanVar", return_value=variable) as var, \
                patch.object(ui.ttk, "Checkbutton") as button, \
                patch.object(ui, "Tooltip"), \
                patch.object(ui, "DisconnectMonitor") as factory:
            ui.add_disconnect_monitor(parent, app)
        monitor = factory.return_value
        var.assert_called_once_with(master=app.root, value=True)
        monitor.start.assert_called_once_with()
        toggle = button.call_args.kwargs["command"]
        toggle()
        monitor.stop.assert_called_once_with()
        variable.get.return_value = True
        toggle()
        self.assertEqual(monitor.start.call_count, 2)
        destroyed = app.root.bind.call_args.args[1]
        destroyed(SimpleNamespace(widget=parent))
        self.assertEqual(monitor.stop.call_count, 1)
        destroyed(SimpleNamespace(widget=app.root))
        self.assertEqual(monitor.stop.call_count, 2)
        factory.call_args.args[0]("test log")
        app._ui.assert_called_once_with(app._log, "test log")


if __name__ == "__main__":
    unittest.main()
