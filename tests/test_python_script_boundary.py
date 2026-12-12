import tempfile
import threading
import time
from pathlib import Path
import unittest
from unittest import mock

from macroflow.execution.player import MacroPlayer
from macroflow.execution import python_script


class _Parent:
    """一直“没有消息”的管道端：循环每拍都走等消息的分支。"""

    def poll(self, timeout=0):
        time.sleep(timeout)
        return False

    def close(self):
        pass


class _Child:
    def close(self):
        pass


class _Process:
    pid = 1

    def __init__(self, *args, **kwargs):
        self.exitcode = None

    def start(self):
        pass

    def is_alive(self):
        return True

    def terminate(self):
        pass

    def kill(self):
        pass

    def join(self, timeout=None):
        pass

    def close(self):
        pass


class PythonScriptBoundaryTests(unittest.TestCase):
    def test_the_wait_loop_offers_the_player_to_a_due_plugin(self):
        calls = []
        player = MacroPlayer()
        player.on_log = lambda text: None
        player.on_status = lambda text: None
        player.on_between_actions = lambda: calls.append(time.perf_counter())
        player._poll_guards = lambda *a, **k: False
        player._settle_after_guard = lambda: None

        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "x.py"
            script.write_text("pass", encoding="utf-8")

            def stop_soon():
                time.sleep(0.15)
                player.stop_event.set()

            with mock.patch.object(python_script.multiprocessing, "get_context") as ctx, \
                    mock.patch.object(python_script, "_worker", lambda *a: None):
                context = mock.Mock()
                context.Pipe.return_value = (_Parent(), _Child())
                context.Event.return_value = threading.Event()
                context.Process.side_effect = _Process
                ctx.return_value = context
                threading.Thread(target=stop_soon, daemon=True).start()
                with self.assertRaises(Exception):
                    python_script.run_python_script(str(script), player, None, set(), 0)
        self.assertGreaterEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
