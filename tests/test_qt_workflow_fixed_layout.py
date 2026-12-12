"""Workflow layout regressions without windows or input."""
import ast
import inspect
import unittest
from unittest.mock import Mock, call, patch

from macroflow.ui.qt.pages import workflows


class WorkflowFixedLayoutTests(unittest.TestCase):
    def test_run_toolbar_keeps_file_and_execution_controls_in_one_row(self):
        page = Mock(_run_label=workflows.WorkflowsPage._run_label)
        files = Mock()
        with patch.object(workflows, 'QWidget') as widget, \
                patch.object(workflows, 'FlowLayout') as layout, \
                patch.object(workflows, 'QLabel'), \
                patch.object(workflows, 'primary_button'), \
                patch.object(workflows, 'standard_button'), \
                patch.object(workflows, 'danger_button'):
            result = workflows.WorkflowsPage._build_run_card(page, files)

        self.assertIs(result, widget.return_value)
        layout.assert_called_once_with(result, spacing=5)
        self.assertEqual(layout.return_value.addWidget.call_args_list, [
            call(files), call(page.run_button), call(page.run_from_button), call(page.pause_button),
            call(page.stop_button), call(page.run_badge),
        ])

    def test_run_card_collapses_empty_lines_and_keeps_failure_details(self):
        page = Mock(_run_state=workflows.WorkflowRunState(), model=workflows.WorkflowTableModel())
        workflows.WorkflowsPage._render_run_state(page)
        page.run_badge.setText.assert_called_once_with('等待运行')
        page.run_position.setVisible.assert_called_once_with(False)
        page.status_label.setVisible.assert_called_once_with(False)
        page.run_hint.setVisible.assert_called_once_with(False)
        page.run_details.setVisible.assert_called_once_with(False)

        page._run_state.phase = 'failed'
        page._run_state.source_index = 1
        page._run_state.position = '第 2 步 / 共 6 步 · 冒险挂机'
        page._run_state.detail = '接入当前游戏大厅失败'
        workflows.WorkflowsPage._render_run_state(page)
        page.run_position.setVisible.assert_called_with(True)
        page.run_position.setText.assert_called_with('第 2 步 / 共 6 步 · 冒险挂机')
        page.status_label.setText.assert_called_with('接入当前游戏大厅失败')
        page.run_hint.setVisible.assert_called_with(True)
        page.run_hint.setText.assert_called_with('可查看运行日志，处理问题后重新运行或从选中行运行。')
        page.run_details.setVisible.assert_called_with(True)
        page.view.setToolTip.assert_not_called()

        page._run_state.detail = ''
        workflows.WorkflowsPage._render_run_state(page)
        page.status_label.setVisible.assert_called_with(False)

    def test_main_regions_do_not_require_expansion(self):
        tree = ast.parse(inspect.getsource(workflows.WorkflowsPage))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name) and n.func.id == 'Disclosure']
        self.assertEqual(calls, [])

    def test_refresh_updates_counts_without_moving_cards(self):
        page = Mock()
        page.session.steps = [{'kind': 'script'}, {'kind': 'global_module'}]
        page.session.workflow.name = 'example'
        page.session.dirty = False
        workflows.WorkflowsPage._update_header(page)
        self.assertEqual(page.section_pivot.setTabText.call_args_list, [
            call(0, '步骤 (1)'), call(1, '全局模块 (1)'),
        ])
        page.section_pivot.setCurrentIndex.assert_not_called()
        page.sections.setCurrentWidget.assert_not_called()
        page.dirty_label.setVisible.assert_called_once_with(False)
        page._refresh_layout.assert_not_called()
        page.context.save_settings.assert_not_called()

    def test_horizontal_scrollbar_gets_its_own_height_only_when_needed(self):
        page = Mock()
        page.session.steps = [{'kind': 'script'}]
        page.session.workflow.name = 'example'
        page.width.return_value = 560
        page.steps_proxy.rowCount.return_value = 1
        page.globals_proxy.rowCount.return_value = 0
        page.view.fontMetrics.return_value.height.return_value = 18
        for view in (page.view, page.global_view):
            view.horizontalHeader.return_value.sizeHint.return_value.height.return_value = 30
            view.frameWidth.return_value = 1
            view.horizontalScrollBar.return_value.maximum.return_value = 0
            view.horizontalScrollBar.return_value.sizeHint.return_value.height.return_value = 14
        workflows.WorkflowsPage._update_table_heights(page)
        compact_height = page.view.setMinimumHeight.call_args.args[0]
        page.view.horizontalScrollBar.return_value.maximum.return_value = 100
        workflows.WorkflowsPage._update_table_heights(page)
        self.assertEqual(page.view.setMinimumHeight.call_args.args[0], compact_height + 14)

if __name__ == '__main__':
    unittest.main()
