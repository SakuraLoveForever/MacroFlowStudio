"""常驻微端缓存守护：清理规则、状态机、线程效果，全部用假进程探测驱动。"""
import tempfile
import threading
import time
import unittest
from pathlib import Path

from macroflow.execution import cache_guard


def make_profile(root: Path) -> Path:
    profile = root / "Wooduan" / "Microclient_64"
    profile.mkdir(parents=True)
    (profile / "index").write_text("x", encoding="utf-8")
    (profile / "data_1").write_text("x", encoding="utf-8")
    (profile / "f_2").write_text("x", encoding="utf-8")
    (profile / "GPUCache").mkdir()
    (profile / "Cookies").write_text("keep", encoding="utf-8")
    (profile / "Local Storage").mkdir()
    (profile / "Local Storage" / "leveldb").write_text("keep", encoding="utf-8")
    (profile / "Preferences").write_text("keep", encoding="utf-8")
    return profile


class ProfileTests(unittest.TestCase):
    def test_profile_directory_follows_local_appdata(self):
        path = cache_guard.profile_directory("D:/data")
        self.assertEqual(path, Path("D:/data") / "Wooduan" / "Microclient_64")

    def test_targets_are_limited_to_page_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = make_profile(Path(folder))
            names = sorted(target.name for target in cache_guard.cache_targets(profile))
        self.assertEqual(names, ["GPUCache", "data_1", "f_2", "index"])

    def test_clear_keeps_login_state(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = make_profile(Path(folder))
            removed = sorted(cache_guard.clear_cache(profile))
            remaining = sorted(entry.name for entry in profile.iterdir())
        self.assertEqual(removed, ["GPUCache", "data_1", "f_2", "index"])
        self.assertEqual(remaining, ["Cookies", "Local Storage", "Preferences"])

    def test_missing_profile_is_a_no_op(self):
        self.assertEqual(cache_guard.cache_targets(Path("Z:/definitely-missing")), [])
        self.assertEqual(cache_guard.clear_cache(Path("Z:/definitely-missing")), [])


class GuardStateTests(unittest.TestCase):
    def test_clean_once_counts_runs_and_items(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = make_profile(Path(folder))
            guard = cache_guard.CacheGuard(profile=profile, running_probe=lambda: False)
            removed = guard.clean_once()
            state = guard.state.snapshot()
        self.assertEqual(len(removed), 4)
        self.assertEqual(state["cleaned_runs"], 1)
        self.assertEqual(state["removed_total"], 4)
        self.assertEqual(state["last_removed"], removed)
        self.assertFalse(state["running"])
        self.assertFalse(state["installed"])

    def test_start_is_idempotent_and_stop_joins(self):
        guard = cache_guard.CacheGuard(running_probe=lambda: True, poll_seconds=0.01)
        self.assertTrue(guard.start())
        self.assertFalse(guard.start())
        self.assertTrue(guard.state.installed)
        guard.stop()
        self.assertFalse(guard.running)
        self.assertFalse(guard.state.installed)


class GuardLoopTests(unittest.TestCase):
    def test_cleans_once_after_the_client_exits(self):
        probes = [True, True, False, False, False]
        index = {"value": 0}

        def probe():
            value = probes[min(index["value"], len(probes) - 1)]
            index["value"] += 1
            return value

        with tempfile.TemporaryDirectory() as folder:
            profile = make_profile(Path(folder))
            guard = cache_guard.CacheGuard(profile=profile, running_probe=probe,
                                           poll_seconds=0.01, settle_seconds=0)
            guard.start()
            deadline = time.monotonic() + 3
            while guard.state.cleaned_runs < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.1)
            guard.stop()
            runs = guard.state.cleaned_runs
            remaining = sorted(entry.name for entry in profile.iterdir())
        self.assertEqual(runs, 1, "退出后只应清理一次，不能每个轮询都清")
        self.assertEqual(remaining, ["Cookies", "Local Storage", "Preferences"])

    def test_never_running_client_does_not_trigger_a_clean(self):
        guard = cache_guard.CacheGuard(running_probe=lambda: False, poll_seconds=0.01, settle_seconds=0)
        guard.start()
        time.sleep(0.15)
        guard.stop()
        self.assertEqual(guard.state.cleaned_runs, 0)


if __name__ == "__main__":
    unittest.main()
