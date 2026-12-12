"""Shared control contracts without a visible application."""
import unittest
from types import SimpleNamespace
from PySide6.QtCore import Qt
from macroflow.ui.qt.models import IntervalPluginTableModel, WorkflowTableModel, ModuleTableModel
from macroflow.ui.qt.theme import PALETTE, STYLESHEET, asset_path


class ControlContracts(unittest.TestCase):
    def test_workflow_state_is_checkable_and_module_status_keeps_its_fill(self):
        model = WorkflowTableModel()
        model.set_steps([{'enabled': True}, {'enabled': False}])
        self.assertEqual(model.index(0, 5).data(Qt.CheckStateRole), Qt.Checked)
        self.assertEqual(model.index(1, 5).data(Qt.CheckStateRole), Qt.Unchecked)
        self.assertIsNone(model.index(0, 5).data(Qt.BackgroundRole))
        self.assertIsNone(model.index(1, 5).data(Qt.BackgroundRole))
        modules = ModuleTableModel({'a': {'enabled': False}})
        self.assertEqual(modules.index(0, 5).data(Qt.BackgroundRole).name(), PALETTE.danger_fill.lower())

    def test_table_item_rule_keeps_model_fill_visible(self):
        # QSS 给 ::item 写 border 会让 Qt 生成完整 item 样式盒，模型给的
        # BackgroundRole 底色画不出来，状态列的绿/红格就变成透明。
        items = STYLESHEET[STYLESHEET.index('QTableView::item'):]
        rule = items[:items.index('}')]
        self.assertIn('padding', rule)
        self.assertNotIn('border', rule)

    def test_interval_plugin_status_is_one_word_with_fill_only(self):
        service = SimpleNamespace(
            configs=lambda: [{'id': 'on', 'enabled': True}, {'id': 'off', 'enabled': False}],
            status=lambda key: '下次检查 00:01:00' if key == 'on' else '未启用',
        )
        model = IntervalPluginTableModel(service)
        self.assertEqual(model.index(0, 4).data(Qt.DisplayRole), '启用')
        self.assertEqual(model.index(1, 4).data(Qt.DisplayRole), '停用')
        self.assertEqual(model.index(0, 4).data(Qt.BackgroundRole).name(), PALETTE.success_fill.lower())
        self.assertEqual(model.index(1, 4).data(Qt.BackgroundRole).name(), PALETTE.danger_fill.lower())

    def test_checked_indicators_and_combo_arrow_use_explicit_assets(self):
        for name in ('check.svg', 'partial-check.svg', 'down.svg'):
            self.assertTrue(asset_path(name).is_file(), name)
            self.assertIn(name, STYLESHEET)
