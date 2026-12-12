"""Headless contracts for the Qt table models (QtCore only)."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt

from macroflow.core.models import MacroScript
from macroflow.services.actions import action_defaults, action_summary
from macroflow.services.session import ScriptSession, WorkflowSession
from macroflow.ui.qt.models import (
    ActionFilterProxy,
    ActionTableModel,
    ModuleFilterProxy,
    MODULE_TIME_COLUMN,
    ModuleTableModel,
    WorkflowTableModel,
)


class ActionModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.session = ScriptSession(script=MacroScript())
        self.session.add_action(action_defaults("click"))
        self.session.add_action(action_defaults("delay"))
        self.model = ActionTableModel(self.session)

    def test_rows_and_summary_columns(self) -> None:
        self.assertEqual(self.model.rowCount(), 2)
        self.assertEqual(self.model.columnCount(), 4)
        self.assertEqual(self.model.index(0, 1).data(Qt.DisplayRole), "点击")
        self.assertEqual(self.model.index(1, 1).data(Qt.DisplayRole), "延时")
        self.assertIn("等待 500", self.model.index(1, 2).data(Qt.DisplayRole))
        self.assertIsNone(self.model.index(1, 2).data(Qt.ToolTipRole))

    def test_replacing_every_action_stays_undoable(self) -> None:
        before = [action.get("action_id") for action in self.session.script.actions]
        self.session.replace_actions([action_defaults("key")])
        self.assertEqual(len(self.session.script.actions), 1)
        self.assertTrue(self.session.undo())
        self.assertEqual([a.get("action_id") for a in self.session.script.actions], before)

    def test_proxy_filters_by_text_and_kind(self) -> None:
        proxy = ActionFilterProxy()
        proxy.setSourceModel(self.model)
        proxy.set_kind("click")
        self.assertEqual(proxy.rowCount(), 1)
        proxy.set_kind("")
        proxy.set_text("延时")
        self.assertEqual(proxy.rowCount(), 1)
        proxy.set_text("")
        self.assertEqual(proxy.rowCount(), 2)

    def test_table_ignores_roles_that_do_not_use_action_summaries(self) -> None:
        with patch.object(self.model, "actions", wraps=self.model.actions) as copy_actions, \
                patch("macroflow.ui.qt.models.action_summary", wraps=action_summary) as summarize:
            self.assertEqual(self.model.rowCount(), 2)
            index = self.model.index(0, 0)
            self.assertEqual(index.data(Qt.DisplayRole), "1")
            self.assertEqual(index.data(Qt.TextAlignmentRole), int(Qt.AlignCenter))
            self.assertIsNone(index.data(Qt.DecorationRole))
            self.assertEqual(index.data(Qt.UserRole)["type"], "click")
            summarize.assert_not_called()
            copy_actions.assert_not_called()

    def test_action_search_reuses_the_jump_index_and_refreshes_it_after_reorder(self) -> None:
        class CountedAction(dict):
            id_reads = 0

            def get(self, key, default=None):
                if key == "action_id":
                    CountedAction.id_reads += 1
                return super().get(key, default)

        target = CountedAction(type="delay", action_id="target")
        jumps = [CountedAction(type="jump", action_id=f"jump-{index}", jump_action_id="target")
                 for index in range(128)]
        model = ActionTableModel(actions=[target, *jumps])
        proxy = ActionFilterProxy()
        proxy.setSourceModel(model)
        proxy.set_text("第 1 行")
        self.assertEqual(proxy.rowCount(), len(jumps))
        self.assertLessEqual(CountedAction.id_reads, 2 * (len(jumps) + 1))
        model.set_actions([*jumps, target])
        self.assertEqual(proxy.rowCount(), 0)
        self.assertEqual(model.index(0, 2).data(), "跳转到 第 129 行")

    def test_session_jump_labels_follow_in_place_reordering(self) -> None:
        target = self.session.actions[0]
        self.session.add_action({"type": "jump", "jump_action_id": target["action_id"]})
        self.assertEqual(self.model.index(2, 2).data(), "跳转到 第 1 行")
        self.session.move_action(0, 1)
        self.assertEqual(self.model.index(2, 2).data(), "跳转到 第 2 行")


class WorkflowModelTests(unittest.TestCase):
    def test_missing_ordinary_module_does_not_show_internal_id(self):
        model = WorkflowTableModel()
        model.set_steps([{'kind': 'module', 'action': {'module_key': 'module:abc'}}])
        self.assertEqual(model.index(0, 2).data(), '模块已失效')

    def test_global_module_resolves_registry_name_instead_of_internal_id(self):
        model = WorkflowTableModel(module_objects={'module:abc': {'name': '结算关闭'}})
        model.set_steps([{'kind': 'global_module', 'config': {'module_key': 'module:abc'}}])
        self.assertEqual(model.index(0, 2).data(), '结算关闭')
        self.assertIsNone(model.index(0, 2).data(Qt.ToolTipRole))

    def test_missing_global_module_is_explicit_and_image_reference_is_readable(self):
        model = WorkflowTableModel()
        model.set_steps([
            {'kind': 'global_module', 'config': {'module_key': 'module:abc'}},
            {'kind': 'global_module', 'config': {'module_key': r'images\部分\警报是.png'}},
        ])
        self.assertEqual(model.index(0, 2).data(), '模块已失效')
        self.assertEqual(model.index(1, 2).data(), '警报是')

    def test_step_columns(self) -> None:
        session = WorkflowSession.new("测试工作流")
        session.add_step({"script": "scripts/demo.json", "repeats": 2, "repeat_interval_ms": 500})
        session.add_step({"kind": "plugin", "plugin": "game_server"})
        model = WorkflowTableModel(session)
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.index(0, 1).data(Qt.DisplayRole), "脚本")
        self.assertEqual(model.index(0, 3).data(Qt.DisplayRole), "2 次")
        self.assertEqual(model.index(1, 2).data(Qt.DisplayRole), "后台选服")


class ModuleModelTests(unittest.TestCase):
    def test_unnamed_and_missing_action_modules_have_readable_labels(self):
        model = ModuleTableModel({'module:abc': {}})
        self.assertEqual(model.index(0, 0).data(), '未命名模块')
        actions = ActionTableModel(actions=[{'type': 'image_match', 'module_key': 'module:abc', 'module_ref': True}])
        self.assertNotIn('module:abc', actions.index(0, 2).data())
        self.assertIn('模块已失效', actions.index(0, 2).data())

    def test_module_filter_and_test_result(self) -> None:
        objects = {
            "module:a": {"name": "开始", "category": "switch", "recognize": "image",
                          "region": [1, 2, 30, 40], "threshold": 0.8, "enabled": True},
            "module:b": {"name": "Boss", "category": "workflow_global", "recognize": "text",
                          "region": [], "threshold": 0.9, "enabled": False},
        }
        model = ModuleTableModel(objects)
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.index(0, 3).data(Qt.DisplayRole), "(1,2) 30×40")
        proxy = ModuleFilterProxy()
        proxy.setSourceModel(model)
        proxy.set_category("workflow_global")
        self.assertEqual(proxy.rowCount(), 1)
        model.set_test_result("module:a", True, "命中")
        self.assertEqual(model.index(0, 6).data(Qt.DisplayRole), "通过")


class ModuleModifiedTimeTests(unittest.TestCase):
    def test_time_column_shows_formatted_timestamp(self) -> None:
        model = ModuleTableModel({
            "module:a": {"name": "A", "modified_at": "2026-10-09T10:00:00"},
            "module:b": {"name": "B"},
        })
        self.assertEqual(model.index(0, MODULE_TIME_COLUMN).data(Qt.DisplayRole), "2026-10-09 10:00:00")
        self.assertEqual(model.index(1, MODULE_TIME_COLUMN).data(Qt.DisplayRole), "—")

    def test_sorting_puts_unknown_time_last_when_descending(self) -> None:
        model = ModuleTableModel({
            "old": {"name": "A", "modified_at": "2026-10-01T10:00:00"},
            "new": {"name": "Z", "modified_at": "2026-10-09T10:00:00"},
            "unknown": {"name": "B"},
        })
        proxy = ModuleFilterProxy()
        proxy.setSourceModel(model)
        proxy.sort(MODULE_TIME_COLUMN, Qt.DescendingOrder)
        names = [proxy.index(row, 0).data(Qt.DisplayRole) for row in range(proxy.rowCount())]
        self.assertEqual(names, ["Z", "A", "B"])
        proxy.sort(MODULE_TIME_COLUMN, Qt.AscendingOrder)
        self.assertEqual(
            [proxy.index(row, 0).data(Qt.DisplayRole) for row in range(proxy.rowCount())],
            ["B", "A", "Z"],
        )


if __name__ == "__main__":
    unittest.main()
