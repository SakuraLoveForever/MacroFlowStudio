import unittest

from macroflow.execution.interval_plugin import IntervalConditionPlugin


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class RetrySoonTests(unittest.TestCase):
    def make_plugin(self):
        clock = _Clock()
        plugin = IntervalConditionPlugin(clock=clock)
        plugin.configure({
            "enabled": True, "interval_ms": 60_000, "recheck_ms": 60_000,
            "trigger_on": "success",
            "condition": {"module_key": "x"},
            "actions": [{"type": "delay", "ms": 1}],
        })
        return plugin, clock

    def test_a_failed_check_can_be_retried_immediately(self):
        plugin, clock = self.make_plugin()
        attempts = []

        def matcher(condition):
            attempts.append(clock.now)
            if len(attempts) == 1:
                raise ValueError("条件模块不存在。")
            return True

        clock.now = 60.0
        with self.assertRaises(ValueError):
            plugin.check(matcher)
        clock.now = 61.0
        self.assertFalse(plugin.ready)
        plugin.retry_soon()
        plugin.check(matcher)
        self.assertTrue(plugin.ready)
        self.assertEqual(len(attempts), 2)


if __name__ == "__main__":
    unittest.main()
