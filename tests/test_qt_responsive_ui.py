"""Geometry-only regressions: no windows, screenshots or input events."""
import os
import subprocess
import sys
import textwrap
import unittest


class ResponsiveUiTests(unittest.TestCase):
    def run_geometry(self, code):
        result = subprocess.run(
            [sys.executable, '-c', textwrap.dedent(code)],
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
            capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_long_plugin_metadata_does_not_force_horizontal_page_scroll(self):
        self.run_geometry('''
            from pathlib import Path
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication
            from macroflow.core.external_plugins import ExternalPlugin
            from macroflow.ui.qt.pages.plugins import PluginsPage
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            context = Mock(disconnect_enabled=False, module_objects={})
            context.interval_plugins.configs.return_value = []
            plugin = ExternalPlugin(name='长名称插件' * 5, description='很长的插件描述与路径/' * 50,
                                     path=Path('plugins/example.py'), kind='script')
            with patch.object(PluginsPage, '_plugins', return_value=[plugin]):
                page = PluginsPage(context)
                page.select_plugin(str(plugin.path))
            page.ensurePolished()
            entry = page.details.currentWidget()
            assert entry.minimumSizeHint().width() <= 400, entry.minimumSizeHint().toTuple()
            assert page.minimumSizeHint().width() <= 600, page.minimumSizeHint().toTuple()
            assert page.catalog.isAncestorOf(entry)
            assert entry.title_label.accessibleName() == plugin.name
            assert entry.title_label.toolTip() == plugin.description
        ''')

    def test_flow_toolbar_keeps_full_button_sizes_and_separates_rows(self):
        self.run_geometry('''
            from PySide6.QtCore import QRect
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.ui.qt.widgets.flow import FlowLayout
            from macroflow.ui.qt.widgets.common import standard_button
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            holder = QWidget()
            flow = FlowLayout(holder)
            buttons = [standard_button(text) for text in ['编辑', '启用 / 停用', '图像采用情况…', '加入工作流']]
            for button in buttons:
                flow.addWidget(button)
            holder.ensurePolished()
            for width in (240, 420, 800):
                flow.setGeometry(QRect(0, 0, width, flow.heightForWidth(width)))
                for index, button in enumerate(buttons):
                    assert button.width() >= button.sizeHint().width(), button.text()
                    assert button.geometry().right() < width
                    for other in buttons[index + 1:]:
                        assert not button.geometry().intersects(other.geometry())
            buttons[1].hide()
            assert flow.heightForWidth(800) <= flow.heightForWidth(240)
        ''')

    def test_page_headers_reflow_without_title_action_collisions(self):
        self.run_geometry('''
            from PySide6.QtCore import QRect
            from PySide6.QtWidgets import QApplication, QBoxLayout
            from macroflow.ui.qt.widgets.common import PageHeader, standard_button
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            header = PageHeader('工作流', '全局模块独立监控；工作流步骤按顺序执行。')
            for text in ('文件', '运行', '从选中行运行', '暂停', '停止'):
                header.add_action(standard_button(text))
            header.ensurePolished()
            for size in (10, 13):
                header.setStyleSheet(f'QWidget {{ font-size: {size}pt; }}')
                for width in (420, 780, 1400):
                    header._reflow(width)
                    height = header.row.totalHeightForWidth(width)
                    header.row.setGeometry(QRect(0, 0, width, max(80, height)))
                    header.actions.setGeometry(header.action_box.rect())
                    assert not header.words.geometry().intersects(header.action_box.geometry())
                    for index in range(header.actions.count()):
                        button = header.actions.itemAt(index).widget()
                        assert button.width() >= button.sizeHint().width()
                        assert button.geometry().right() < header.action_box.width()
            header._reflow(420)
            assert header.row.direction() == QBoxLayout.TopToBottom
            header._reflow(1400)
            assert header.row.direction() == QBoxLayout.LeftToRight
        ''')

    def test_script_info_card_controls_stay_narrow(self):
        self.run_geometry('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QScrollArea
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            page = ScriptsPage(Mock(settings={}, library=[], module_objects={}, script_session=None))
            page.activation_label.setText('游戏目标窗口名称' * 40)
            page.path_label.setText('C:/very-long-script-folder/' * 30)
            page.run_status.setText('执行状态与完整脚本路径/' * 40)
            page.ensurePolished()
            content = page.findChild(QScrollArea).widget()
            assert content.minimumSizeHint().width() <= 510, content.minimumSizeHint().toTuple()
        ''')

    def test_script_range_preview_builds_its_jump_index_once(self):
        self.run_geometry('''
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.pages import scripts
            app = QApplication([])
            actions = [
                {'type': 'jump', 'jump_action_id': 'target'},
                {'type': 'delay', 'action_id': 'target'},
            ]
            with patch.object(scripts, 'action_row_index', wraps=scripts.action_row_index) as index:
                dialog = scripts.ScriptRangeDialog('test.json', actions)
            index.assert_called_once_with(actions)
            assert dialog.table.item(0, 2).text() == '跳转到 第 2 行'
        ''')
