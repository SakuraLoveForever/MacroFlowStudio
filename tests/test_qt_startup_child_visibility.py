"""Observe Qt lifecycle events offscreen; never start the application UI."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class StartupChildVisibilityTests(unittest.TestCase):
    def test_page_headers_never_show_a_temporary_top_level_subtitle(self):
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', textwrap.dedent('''
                from PySide6.QtCore import QEvent, QObject
                from PySide6.QtWidgets import QApplication, QWidget
                from macroflow.ui.qt.widgets.common import PageHeader

                app = QApplication([])
                flashes = []
                class Events(QObject):
                    def eventFilter(self, obj, event):
                        if event.type() == QEvent.Show and isinstance(obj, QWidget) and obj.isWindow():
                            flashes.append((type(obj).__name__, obj.objectName()))
                        return False
                events = Events()
                app.installEventFilter(events)
                headers = [PageHeader(title, subtitle) for title, subtitle in (
                    ('脚本', '编辑动作、录制与运行'),
                    ('工作流', '全局模块独立监控；工作流步骤按顺序执行。'),
                    ('模块管理', '维护识别模板、触发方式与成功/超时动作'),
                    ('插件', '后台入口与本地插件。'),
                    ('日志', '查看运行记录'),
                    ('设置', '设置即时保存。'),
                    ('执行端', '选择脚本或工作流后直接运行'),
                    ('无副标题', ''),
                )]
                app.processEvents()
                assert not flashes, flashes
                assert all(not header.isVisible() for header in headers)

                # Normal subtitle visibility still follows its containing header.
                for header in headers:
                    label = header.subtitle_label
                    assert not label.isWindow()
                    assert label.isHidden() == (not bool(label.text()))
                header = headers[-1]
                header.set_subtitle('稍后更新的说明')
                assert not flashes, flashes
                assert not header.subtitle_label.isHidden()
                header.set_subtitle('')
                assert header.subtitle_label.isHidden()
                assert not flashes, flashes
            ''')],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            timeout=30,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                 'PYTHONPATH': os.pathsep.join(['.deps', 'src'])},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
