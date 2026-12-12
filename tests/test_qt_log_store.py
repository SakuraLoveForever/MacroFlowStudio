"""Headless tests for the three session log streams."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services.guards import GuardService
from macroflow.services.log_store import SessionLogStore
from macroflow.services.playback import PlaybackService
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.logs import _LogEntry


class _Clock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value


class SessionLogStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.clock = _Clock()
        self.store = SessionLogStore(self.root, now=datetime(2026, 10, 26, 9, 8, 7, 123000),
                                     clock=self.clock)

    def _event_text(self) -> str:
        return self.store.event_path.read_text(encoding="utf-8")

    def test_event_lines_are_timestamped_and_stored_in_day_folder(self) -> None:
        line = self.store.event("开始执行脚本")
        self.assertIn("开始执行脚本", line)
        self.assertIn("[鼠标 ", line)
        self.assertRegex(line, r"^\[\d\d:\d\d:\d\d\] ")
        self.assertEqual(self.store.directory, self.root / "2026-10-26")
        self.assertTrue(self.store.event_path.name.startswith("MacroFlow_09-08-07-123_"))
        text = self._event_text()
        self.assertIn("# 事件日志", text)
        self.assertEqual(text.count("# 事件日志"), 1)

    def test_repeated_events_within_window_collapse_into_count_line(self) -> None:
        self.store.event("识别到目标")
        self.clock.value += 1.0
        self.assertEqual(self.store.event("识别到目标"), "")
        self.clock.value += 1.0
        self.assertEqual(self.store.event("识别到目标"), "")
        self.clock.value += 1.0
        line = self.store.event("停止执行")
        self.assertIn("重复 2 次，已合并", line)
        self.assertIn("停止执行", line)
        self.assertIn("重复 2 次，已合并", self._event_text())

    def test_dedup_window_expiry_keeps_repeating_text(self) -> None:
        self.store.event("同一句")
        self.clock.value += 31.0
        line = self.store.event("同一句")
        self.assertIn("同一句", line)
        self.assertNotIn("已合并", line)

    def test_flush_writes_pending_count_once(self) -> None:
        self.store.event("轮询")
        self.clock.value += 1.0
        self.store.event("轮询")
        self.store.flush()
        self.assertIn("重复 1 次，已合并", self._event_text())
        self.store.flush()
        self.assertEqual(self._event_text().count("已合并"), 1)

    def test_trace_and_module_detail_share_one_file(self) -> None:
        first = self.store.trace("开始识别")
        second = self.store.trace("匹配成功", module_detail=True)
        self.assertTrue(first.startswith("[") and first.endswith("开始识别"))
        self.assertIn("└ 匹配成功", second)
        text = self.store.trace_path.read_text(encoding="utf-8")
        self.assertIn("开始识别", text)
        self.assertIn("└ 匹配成功", text)

    def test_action_trace_renders_row_action_wait_and_elapsed(self) -> None:
        def summary(action):
            return "点击", "模板 a.png", 0

        line = self.store.action_trace({
            "script": "日常", "depth": 1, "index": 2, "total": 10,
            "action": {"type": "click"}, "elapsed_ms": 120.0, "waited_ms": 340.0,
        }, summary)
        self.assertTrue(line.split("] ", 1)[1].startswith("  "))
        self.assertIn("行 3/10", line)
        self.assertIn("点击", line)
        self.assertIn("模板 a.png", line)
        self.assertIn("脚本[日常]", line)
        self.assertIn("等待 340ms", line)
        self.assertIn("耗时 120ms", line)

    def test_action_trace_survives_broken_summary(self) -> None:
        def summary(action):
            raise ValueError("broken")

        line = self.store.action_trace({"index": 0, "total": 0, "action": {}}, summary)
        self.assertIn("行 1", line)

    def test_global_events_are_split_per_scope(self) -> None:
        self.store.global_event("workflow", "工作流全局命中")
        self.store.global_event("script", "脚本全局命中")
        workflow = self.store.global_path.read_text(encoding="utf-8")
        self.assertIn("[workflow] ", workflow)
        self.assertIn("工作流全局命中", workflow)
        self.assertIn("[script] ", workflow)
        self.assertIn("脚本全局命中", workflow)
        self.assertEqual(workflow.count("# 全局模块"), 1)


class GuardLogKeyTests(unittest.TestCase):
    def test_guard_ocr_observations_only_reach_the_global_log_in_all_runners(self):
        for handler in (AppContext._on_playback_event, AppContext._on_hotkey_event,
                        AppContext._on_guard_event):
            for scope in ('workflow', 'script:row-1'):
                for mode, detail in (('text', '识别文字：连接正常'), ('number', '读取数字：7')):
                    with self.subTest(handler=handler.__name__, scope=scope, mode=mode), \
                            tempfile.TemporaryDirectory() as folder:
                        store = SessionLogStore(folder)
                        context = SimpleNamespace(
                            _append_log=store.event, _append_global=store.global_event,
                            playbackEvent=Mock(),
                        )
                        context._on_guard_event = lambda event: AppContext._on_guard_event(context, event)
                        playback = PlaybackService(on_event=lambda event: handler(context, event))
                        service = GuardService(emit=lambda event: playback._emit(**event))
                        service.register_module('ocr', {'recognize': mode, 'name': '断线检测'}, source=scope)
                        with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))), \
                                patch.object(service, '_recognition', return_value=(False, None, detail)):
                            service.poll()
                        self.assertFalse(store.event_path.exists())
                        text = store.global_path.read_text(encoding='utf-8')
                        self.assertIn(f'全局检测：模块[断线检测] · {detail}', text)
                        self.assertIn('[script]' if scope.startswith('script') else '[workflow]', text)

    def test_observations_identify_each_module_and_keep_per_guard_deduplication(self):
        for mode, detail in (('text', '识别文字：连接正常'), ('number', '读取数字：7')):
            with self.subTest(mode=mode):
                events = []
                clock = _Clock()
                service = GuardService(emit=events.append, clock=clock)
                service.register_module('connection', {'recognize': mode, 'name': '断线检测'},
                                        source='workflow')
                service.register_module('reward', {'recognize': mode, 'name': '奖励检测'},
                                        source='script:row-1')
                with patch('macroflow.services.guards.capture_bgr', return_value=(None, (0, 0))), \
                        patch.object(service, '_recognition', return_value=(False, None, detail)):
                    service.poll()
                    clock.value += 4
                    service.poll()
                self.assertEqual([(event['key'], event['text']) for event in events], [
                    ('workflow', f'全局检测：模块[断线检测] · {detail}'),
                    ('script:row-1', f'全局检测：模块[奖励检测] · {detail}'),
                ])

    def test_guard_log_carries_source_key(self) -> None:
        events = []
        service = GuardService(emit=events.append)
        service._log("全局模块 A 识别失败：boom", key="script:action-1")
        self.assertEqual(events[0]["kind"], "log")
        self.assertEqual(events[0]["key"], "script:action-1")
        service._log("无 key")
        self.assertEqual(events[1]["key"], "")


class GuardLogLevelTests(unittest.TestCase):
    def test_failure_in_module_name_does_not_mark_normal_observation_or_completion_as_error(self):
        for message in (
            '全局检测：模块[任务失败叉叉] · 识别文字：继续战斗',
            '全局检测处理完成：全局模块 任务失败叉叉，等待 500 ms 后继续原任务。',
        ):
            with self.subTest(message=message):
                entry = _LogEntry.parse('workflow', message)
                self.assertEqual(entry.level, 'info')
                self.assertIn('任务失败叉叉', entry.message)

    def test_failed_observation_still_has_error_level(self):
        entry = _LogEntry.parse('script', '全局检测：模块[任务失败叉叉] · 识别文字：连接失败')
        self.assertEqual(entry.level, 'error')


if __name__ == "__main__":
    unittest.main()
