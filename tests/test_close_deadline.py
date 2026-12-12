import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import process_close, workspace_instance

from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.execution.process_close import close_targets, kill_targets


def process(pid, name="demo.exe"):
    result = Mock(pid=pid, info={"name": name})
    result.alive = True
    result.is_running.side_effect = lambda: result.alive
    result.children.return_value = []
    result.name.return_value = name
    result.create_time.return_value = float(pid)
    result.ppid.return_value = 0
    return result


class CloseGroupTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(process_close.psutil, "process_iter", return_value=[]))
        self.enterContext(patch.object(process_close.psutil, "Process",
                                      side_effect=AssertionError("unexpected native process lookup")))
        self.enterContext(patch.object(workspace_instance, "current_workspace", return_value=None))

    def setup_group(self, targets):
        player = MacroPlayer()
        clock = [0.0]
        player._wait = Mock(side_effect=lambda ms: clock.__setitem__(0, round(clock[0] + ms / 1000, 6)))
        self.enterContext(patch("macroflow.execution.player.apps.time.perf_counter", side_effect=lambda: clock[0]))
        return player, clock

    def test_snapshot_includes_all_descendants_and_related_roots_once(self):
        parent, child, grandchild, related, other = [process(n, name) for n, name in
            [(1, "Demo.exe"), (2, "child.exe"), (3, "leaf.exe"), (4, "guard.des"), (5, "other.exe")]]
        parent.children.return_value = [child, grandchild]
        related.children.return_value = [grandchild]
        with patch("macroflow.execution.process_close.psutil.process_iter", return_value=[parent, related, other]):
            targets = close_targets(["demo.exe", "guard.des"])
        self.assertEqual({p.pid for p in targets}, {1, 2, 3, 4})
        self.assertEqual(len(targets), 4)
        parent.children.assert_called_once_with(recursive=True)

    def test_entire_group_shares_three_seconds_then_drains_one_second_with_one_force_command(self):
        targets = [process(n) for n in range(1, 5)]
        player, clock = self.setup_group(targets)
        def kill(items, **kwargs):
            if kwargs.get("force"):
                for p in items: p.alive = False
            else:
                clock[0] += 3
            return 0, ""
        with patch("macroflow.execution.player.apps.close_targets", return_value=targets) as collect, \
             patch("macroflow.execution.player.apps.kill_targets", side_effect=kill) as kill_mock, \
             patch("macroflow.execution.player.apps.time.perf_counter", side_effect=lambda: clock[0]):
            player._execute_close_app(dict(name="demo.exe", wait_for_processes=["guard.des"],
                                           tree=False, wait_for_processes_timeout_ms=60000))
        collect.assert_called_once_with(["demo.exe", "guard.des"])
        self.assertEqual(clock[0], 4)
        self.assertEqual(kill_mock.call_count, 2)
        self.assertEqual(kill_mock.call_args_list[1].args[0], targets)
        self.assertTrue(kill_mock.call_args.kwargs["force"])
        self.assertEqual(kill_mock.call_args_list[0].kwargs["timeout"], 3.)
        self.assertGreater(kill_mock.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(kill_mock.call_args.kwargs["timeout"], 1.)
        self.assertAlmostEqual(sum(call.args[0] for call in player._wait.call_args_list), 1000)

    def test_child_survives_parent_exit_and_is_still_forced(self):
        parent, child = process(1), process(2, "child.exe")
        player, clock = self.setup_group([parent, child])
        def kill(items, **kwargs):
            if kwargs.get("force"):
                self.assertEqual(items, [child])
                child.alive = False
            else:
                parent.alive = False
                clock[0] = 3
            return 0, ""
        with patch("macroflow.execution.player.apps.close_targets", return_value=[parent, child]), \
             patch("macroflow.execution.player.apps.kill_targets", side_effect=kill) as command, \
             patch("macroflow.execution.player.apps.time.perf_counter", side_effect=lambda: clock[0]):
            player._execute_close_app(dict(name="demo.exe"))
        self.assertEqual(command.call_count, 2)

    def test_all_exit_normally_without_force(self):
        targets = [process(1), process(2)]
        player, clock = self.setup_group(targets)
        def close(items, **kwargs):
            for p in items: p.alive = False
            return 0, ""
        with patch("macroflow.execution.player.apps.close_targets", return_value=targets), \
             patch("macroflow.execution.player.apps.kill_targets", side_effect=close) as command:
            player._execute_close_app(dict(name="demo.exe", graceful=False))
        command.assert_called_once_with(targets, timeout=3.0)

    def test_absent_parent_does_not_skip_related_targets(self):
        target = process(7, "guard.des")
        with patch("macroflow.execution.process_close.psutil.process_iter", return_value=[target]):
            self.assertEqual(close_targets(["missing.exe", "guard.des"]), [target])

    def test_empty_group_skips_without_commands(self):
        with patch("macroflow.execution.player.apps.close_targets", return_value=[]), \
             patch("macroflow.execution.player.apps.kill_targets") as command:
            MacroPlayer()._execute_close_app(dict(name="missing.exe"))
        command.assert_not_called()

    def test_invalid_related_names_fail_before_closing_anything(self):
        with patch("macroflow.execution.player.apps.close_targets") as collect:
            with self.assertRaisesRegex(RuntimeError, "一同关闭"):
                MacroPlayer()._execute_close_app(dict(name="demo.exe", wait_for_processes=[""]))
        collect.assert_not_called()

    def test_stop_during_normal_close_prevents_force(self):
        player = MacroPlayer()
        with patch("macroflow.execution.player.apps.close_targets", return_value=[process(1)]), \
             patch("macroflow.execution.player.apps.kill_targets", side_effect=lambda *a, **k: (player.stop_event.set() or (0, ""))) as command:
            with self.assertRaises(PlaybackStopped):
                player._execute_close_app(dict(name="demo.exe"))
        self.assertEqual(command.call_count, 1)

    def test_permission_failure_reports_remaining_processes_and_fails_closed(self):
        target = process(10)
        player, clock = self.setup_group([target])
        player._log_event = Mock()
        with patch("macroflow.execution.player.apps.close_targets", return_value=[target]), \
             patch("macroflow.execution.player.apps.kill_targets", return_value=(1, "拒绝访问")), \
             patch("macroflow.execution.player.apps.time.perf_counter", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(RuntimeError, "部分进程未结束 PID：10（拒绝访问）"):
                player._execute_close_app(dict(name="demo.exe"))
        messages = [call.args[0] for call in player._log_event.call_args_list]
        self.assertTrue(any("拒绝访问" in text for text in messages))
        self.assertTrue(any("强制结束剩余进程 PID：10" in text for text in messages))
        self.assertFalse(any("继续" in text or text.startswith("已结束") for text in messages))

    def test_partial_close_prevents_the_following_action(self):
        closed, survivor = process(11), process(12)
        player, clock = self.setup_group([closed, survivor])
        player.on_action_start = Mock()
        def kill(items, **kwargs):
            if kwargs.get("force"):
                closed.alive = False
            else:
                clock[0] = 3
            return 1 if kwargs.get("force") else 0, "拒绝访问"
        with patch("macroflow.execution.player.apps.close_targets", return_value=[closed, survivor]), \
             patch("macroflow.execution.player.apps.kill_targets", side_effect=kill), \
             patch("macroflow.execution.player.apps.time.perf_counter", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(RuntimeError, "部分进程未结束 PID：12（拒绝访问）"):
                player._run_action_sequence([dict(type="close_app", name="demo.exe"),
                                             dict(type="delay", ms=0)], None)
        self.assertFalse(closed.alive)
        self.assertTrue(survivor.alive)
        self.assertEqual([c.args[0]["index"] for c in player.on_action_start.call_args_list], [0])

    def test_admin_retry_targets_the_same_remaining_group(self):
        target = process(10)
        player, clock = self.setup_group([target])
        def kill(items, **kwargs):
            if kwargs.get("elevated"):
                target.alive = False
                return 0, ""
            return 1, "拒绝访问"
        with patch("macroflow.execution.player.apps.close_targets", return_value=[target]), \
             patch("macroflow.execution.player.apps.kill_targets", side_effect=kill) as command, \
             patch("macroflow.execution.player.apps.time.perf_counter", side_effect=lambda: clock[0]):
            player._execute_close_app(dict(name="demo.exe", elevated_retry=True))
        command.assert_called_with([target], force=True, elevated=True)

    def test_gameguard_is_excluded_from_explicit_and_descendant_targets(self):
        game = process(1, "MicroClient.exe")
        guards = [process(2, "GameMon.des"), process(3, "GAMEMON64.DES")]
        game.children.return_value = guards
        with patch("macroflow.execution.process_close.psutil.process_iter", return_value=[game, *guards]):
            self.assertEqual(close_targets(["MicroClient.exe", "GameMon.des", "GameMon64.des"]), [game])

    def test_gameguard_is_never_sent_to_normal_force_or_admin_commands(self):
        game = process(1, "MicroClient.exe")
        guard = process(2, "GameMon64.des")
        for options in ({}, {"force": True}, {"force": True, "elevated": True}):
            with self.subTest(options=options), \
                 patch("macroflow.execution.process_close.subprocess.run", return_value=Mock(returncode=0, stderr="")) as run, \
                 patch("macroflow.execution.process_close.ctypes") as native:
                native.windll.shell32.ShellExecuteW.return_value = 33
                kill_targets([game, guard], **options)
                if options.get("elevated"):
                    command = native.windll.shell32.ShellExecuteW.call_args.args[3]
                    self.assertEqual(command, "/PID 1 /F")
                else:
                    command = run.call_args.args[0]
                    self.assertEqual(command, ["taskkill", "/PID", "1"] + (["/F"] if options else []))

    def test_native_command_sends_all_pids_once_without_tree_and_with_timeout(self):
        with patch("macroflow.execution.process_close.subprocess.run", return_value=Mock(returncode=0, stderr="")) as run:
            kill_targets([process(11), process(12)])
        self.assertEqual(run.call_args.args[0], ["taskkill", "/PID", "11", "/PID", "12"])
        self.assertEqual(run.call_args.kwargs["timeout"], 3)

    def test_native_command_handles_localized_output_under_python_utf8_mode(self):
        native_output = b"native error: \xff\r\n"
        program = (
            f"import sys; sys.stdout.buffer.write({native_output!r}); "
            f"sys.stderr.buffer.write({native_output!r}); sys.exit(5)"
        )
        run = subprocess.run

        def fake_taskkill(_command, **kwargs):
            return run([sys.executable, "-c", program], **kwargs)

        with patch("macroflow.execution.process_close.subprocess.run", side_effect=fake_taskkill):
            code, detail = kill_targets([process(11)])
        self.assertEqual(code, 5)
        self.assertEqual(detail, native_output.decode("oem", errors="replace").strip())

    def test_reused_or_exited_pid_is_not_sent_to_taskkill(self):
        gone = process(11)
        gone.alive = False
        with patch("macroflow.execution.process_close.subprocess.run") as run:
            self.assertEqual(kill_targets([gone], force=True), (0, ""))
        run.assert_not_called()
