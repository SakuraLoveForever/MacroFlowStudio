"""Unified log table, confirmation, export and preference regressions."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def run_offscreen(script):
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-c", textwrap.dedent(script)],
        cwd=BASE, env={**os.environ, "QT_QPA_PLATFORM": "offscreen",
                      "PYTHONPATH": f"{BASE / '.deps'};{BASE / 'src'}"},
        capture_output=True, text=True, timeout=45,
    )


FIXTURE = '''
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PySide6.QtWidgets import QApplication
from macroflow.ui.qt.pages.logs import LogsPage
app = QApplication([])
signal = SimpleNamespace(connect=lambda *_: None)
context = SimpleNamespace(
    settings={}, set_log_preferences=Mock(), logPreferencesChanged=signal,
    logAppended=signal, traceAppended=signal, globalAppended=signal,
    log_lines=['[09:42:01] [鼠标 12,3] [完成] 工作流完成'],
    trace_lines=['[09:42:04] 识别失败\\n异常详情'],
    global_lines={'workflow': ['09:42:03.900 | 全局检测超时'],
                  'script': ['09:42:02.125 | 读取状态']})
page = LogsPage(context)
'''


class LogsClearTests(unittest.TestCase):
    def run_table(self, script):
        result = run_offscreen(FIXTURE + textwrap.dedent(script))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_all_streams_appear_in_one_chronological_native_table(self):
        self.run_table('''
            from PySide6.QtCore import QPoint, Qt
            from PySide6.QtGui import QImage, QPainter
            from PySide6.QtWidgets import QStyleOptionViewItem, QTabBar
            from PySide6.QtWidgets import QTableView
            from macroflow.ui.qt.theme import apply_theme

            assert isinstance(page.table, QTableView)
            assert not page.findChildren(QTabBar)
            model = page.table.model()
            def row(i):
                return [model.index(i, j).data() for j in range(3)]
            assert [model.headerData(i, Qt.Horizontal) for i in range(3)] == ['时间', '类型', '内容']
            assert [row(i) for i in range(4)] == [
                ['09:42:01', '完成', '[完成] 工作流完成'],
                ['09:42:02.125', '信息', '读取状态'],
                ['09:42:03.900', '警告', '全局检测超时'],
                ['09:42:04', '错误', '识别失败\\n异常详情'],
            ]
            assert '脚本全局' in model.index(1, 2).data(Qt.ToolTipRole)
            assert '执行明细' in model.index(3, 2).data(Qt.ToolTipRole)
            assert page.focus_message('读取状态')
            assert page.table.currentIndex().row() == 1 and model.rowCount() == 4
            page.search.setText('没有匹配')
            assert model.rowCount() == 0
            assert page.focus_latest_error()
            assert page.table.currentIndex().row() == 3 and model.rowCount() == 4

            for scale in (90, 100, 105, 110):
                apply_theme(app, scale)
                for width, height in ((684, 396), (482, 226)):
                    page.resize(width, height)
                    page.ensurePolished()
                    page.layout().setGeometry(page.rect())
                    app.processEvents()
                    page._reflow_console()
                    assert page.scroll.widget() is page.body and page.scroll.widgetResizable()
                    assert page.scroll.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
                    assert page.rect().contains(page.scroll.geometry()), (width, height, scale)
                    viewport = page.scroll.viewport()
                    assert page.body.width() <= viewport.width(), (width, height, scale)
                    assert page.table.minimumHeight() >= (100 if width < 640 else 140)
                    # Entire controls live in the scroll body, not necessarily the first viewport.
                    for control in (page.search, page.autoscroll, page.table):
                        assert page.body.isAncestorOf(control), (width, height, scale)
                        page.scroll.ensureWidgetVisible(control)
                        top = control.mapTo(viewport, QPoint())
                        assert top.y() < viewport.height() and top.y() + control.height() > 0, (
                            width, height, scale, top, control.size())
                    if width < 640:
                        assert page.scroll.verticalScrollBar().maximum() > 0
            colors = set()
            for i in range(4):
                from PySide6.QtCore import QRect
                option = QStyleOptionViewItem()
                option.rect = QRect(0, 0, 70, 28)
                option.font = page.table.font()
                image = QImage(70, 28, QImage.Format_ARGB32)
                image.fill(Qt.transparent)
                painter = QPainter(image)
                page.table.itemDelegate().paint(painter, option, model.index(i, 1))
                painter.end()
                pixel = image.pixelColor(10, 14)
                assert pixel.alpha() == 255
                colors.add(pixel.name())
            assert len(colors) == 4, colors
        ''')

    def test_confirmed_clear_preserves_disk_and_shared_history(self):
        self.run_table('''
            with patch('macroflow.ui.qt.pages.logs.confirmation_dialog') as confirm:
                confirm.return_value.exec.return_value = False
                page._clear()
                assert page.table.model().rowCount() == 4
                confirm.return_value.exec.return_value = True
                page._clear()
                assert page.table.model().rowCount() == 0
            assert len(context.log_lines) == len(context.trace_lines) == 1
            assert len(context.global_lines['workflow']) == len(context.global_lines['script']) == 1
            assert not page.export_action.isEnabled()
            context.settings.update(log_display_limit=1000, log_cleanup_days=7)
            page._sync_preferences()
            assert page.table.model().rowCount() == 0
            assert page.limit_actions[1000].isChecked() and page.cleanup_actions[7].isChecked()
            page.limit_actions[500].trigger()
            context.set_log_preferences.assert_called_with(limit=500)
            page.cleanup_actions[1].trigger()
            context.set_log_preferences.assert_called_with(cleanup_days=1)
            page._on_event('new arrival')
            page._flush_pending()
            assert page.table.model().rowCount() == 1
        ''')

    def test_export_includes_all_display_history_and_original_multiline_text(self):
        self.run_table('''
            page.search.setText('不存在')
            assert page.table.model().rowCount() == 0 and page.export_action.isEnabled()
            with patch('macroflow.ui.qt.pages.logs.QFileDialog.getSaveFileName', return_value=('selection.txt', '')), \\
                 patch('macroflow.ui.qt.pages.logs.Path.write_text') as write:
                page._export()
                write.assert_called_once_with(
                    '[事件日志] [09:42:01] [鼠标 12,3] [完成] 工作流完成\\n'
                    '[脚本全局] 09:42:02.125 | 读取状态\\n'
                    '[工作流全局] 09:42:03.900 | 全局检测超时\\n'
                    '[执行明细] [09:42:04] 识别失败\\n异常详情', encoding='utf-8')
        ''')


if __name__ == '__main__':
    unittest.main()
