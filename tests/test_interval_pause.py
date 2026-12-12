import threading
import time
import unittest

from macroflow.execution.interval_plugin import IntervalConditionPlugin


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FreezeAcrossPauseTests(unittest.TestCase):
    def make_plugin(self):
        clock = _Clock()
        plugin = IntervalConditionPlugin(clock=clock)
        plugin.configure({
            "enabled": True, "interval_ms": 1000, "recheck_ms": 1000,
            "trigger_on": "success",
            "condition": {"module_key": "x"},
            "actions": [{"type": "delay", "ms": 1}],
        })
        return plugin, clock

    def test_a_paused_run_freezes_the_countdown(self):
        plugin, clock = self.make_plugin()
        plugin.pause()
        clock.now = 5.0
        plugin.check(lambda condition: True)
        self.assertFalse(plugin.ready)

    def test_the_countdown_continues_where_it_stopped(self):
        plugin, clock = self.make_plugin()
        clock.now = 0.4
        plugin.pause()
        clock.now = 9.0
        plugin.resume()
        clock.now = 9.4
        plugin.check(lambda condition: True)
        self.assertFalse(plugin.ready)
        clock.now = 9.7
        plugin.check(lambda condition: True)
        self.assertTrue(plugin.ready)

    def test_a_plug_never_started_ignores_resume(self):
        plugin, clock = self.make_plugin()
        plugin.disable()
        clock.now = 100.0
        plugin.resume()
        self.assertAlmostEqual(plugin.next_check, float("inf"))


if __name__ == "__main__":
    unittest.main()
