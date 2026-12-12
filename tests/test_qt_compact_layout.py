"""Measure native layouts in a separate offscreen process; no windows are shown."""
import os
import subprocess
import sys
import textwrap
import unittest


class CompactLayoutTests(unittest.TestCase):
    def test_studio_workflow_table_and_settings_entry_fit_the_compact_window(self):
        code = textwrap.dedent('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from unittest.mock import Mock
            from PySide6.QtCore import QCoreApplication
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QLineEdit, QMainWindow, QScrollArea, QWidget
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.app import MainWindow
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.theme import apply_theme

            def place(widget):
                QCoreApplication.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
                if widget.layout() is not None:
                    widget.layout().invalidate()
                    widget.layout().setGeometry(widget.rect())
                for child in widget.children():
                    if isinstance(child, QWidget) and not child.isHidden():
                        place(child)

            app = QApplication([])
            with TemporaryDirectory() as folder:
                source = Path(folder) / '20261116_001542.py'
                (source.parent / '关闭生死狙击.py').touch()
                (source.parent / '跳过结算界面.py').touch()
                steps = (
                    [f'watch_process("guard-{i}.exe", enabled=False)' for i in range(38)] + [
                        'script("关闭生死狙击.py", unlimited=True)', 'plugin("game_server", unlimited=True)',
                        'plugin("lobby_popup_cleanup", unlimited=True)', 'plugin("lobby_chat_collapse", unlimited=True)',
                        'plugin("lobby_adventure_open", unlimited=True)', 'plugin("king_scuffle_afk", enabled=False)',
                        'script("跳过结算界面.py", enabled=False)', 'plugin("ssjj_rift", enabled=False)',
                        'plugin("adventure_rooms", unlimited=True)',
                    ]
                )
                source.write_text(
                    'from macroflow.workflow_code import plugin, script, watch_process, workflow\\n'
                    'def build_workflow():\\n    return workflow(' + ', '.join(steps) + ', '
                    'start_resolution={"name": "1920×1080_100%"}, '
                    'end_resolution={"name": "2520x1680_200%"})\\n', encoding='utf-8')

                for scale in (90, 100, 105, 110):
                    apply_theme(app, scale)
                    context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), script_session=None,
                                   workflow_session=WorkflowSession.load(source), python_workflow_building=False,
                                   playback=Mock(running=False, paused=False), recording=Mock(running=False))
                    window = MainWindow.__new__(MainWindow)
                    QMainWindow.__init__(window)
                    window._last_status = '就绪'
                    window.context = context
                    window.scripts_page = QWidget(window)
                    window.workflows_page = page = WorkflowsPage(context, window, embedded=True)
                    window.scripts_page.file_menu = page.file_menu
                    root = window._build_workbench()
                    window.setCentralWidget(root)
                    workspace = window._build_scripts_workspace()
                    window.pages = {'scripts': workspace, 'workflows': workspace}
                    window.stack.addWidget(workspace)
                    window.select_page('workflows')
                    for widget in (root, *root.findChildren(QWidget)):
                        widget.ensurePolished()

                    root.resize(820, 480)
                    window._update_navigation_density(820)
                    place(root)
                    app.processEvents()
                    place(root)
                    scroll = page.findChild(QScrollArea)
                    header = page.section_pivot.parentWidget()
                    assert page.section_pivot.geometry().right() < page.settings_button.geometry().left(), scale
                    assert header.rect().contains(page.settings_button.geometry()), (
                        scale, header.geometry(), page.settings_button.geometry(), header.sizeHint(),
                    )
                    assert not any(field.placeholderText() == '工作流名称' for field in page.findChildren(QLineEdit))
                    assert not page.settings_button.isEnabled() and not page.source_hint.isHidden()
                    assert page.section_pivot.tabText(0) == '步骤 (9)'
                    assert page.section_pivot.tabText(1) == '全局模块 (38)'
                    assert not scroll.verticalScrollBar().maximum(), (scale, scroll.widget().size(), scroll.size())
                    assert sum(page.view.rowHeight(row) for row in range(5)) <= page.view.viewport().height()
                    checkbox = page.steps_proxy.index(8, page.model.ENABLED_COLUMN)
                    row_scroll = page.view.verticalScrollBar()
                    row_scroll.setValue(row_scroll.maximum())
                    assert page.view.viewport().rect().contains(page.view.visualRect(checkbox)), scale
                    row_scroll.setValue(0)

                    page.section_pivot.setCurrentIndex(1)
                    place(root)
                    assert page.global_view.verticalScrollBar().maximum() > 0, scale
                    assert not scroll.verticalScrollBar().maximum(), scale
                    page.section_pivot.setCurrentIndex(0)
                    root.resize(600, 312)
                    window._update_navigation_density(600)
                    place(root)
                    app.processEvents()
                    place(root)
                    assert scroll.widget().width() <= scroll.viewport().width(), scale
                    assert page.view.verticalScrollBar().maximum() or scroll.verticalScrollBar().maximum(), scale

                    editable = WorkflowSession(page._displayed_source()[0])
                    next(step for step in editable.steps if step['kind'] == 'script')['script'] = (
                        '很长的自动处理步骤名称' * 4 + '.py'
                    )
                    editable.checkpoint()
                    context.workflow_session = editable
                    page.restore(editable)
                    for width, height, rows in ((820, 480, 5), (600, 312, 3)):
                        root.resize(width, height)
                        window._update_navigation_density(width)
                        place(root)
                        app.processEvents()
                        place(root)
                        page.view.updateGeometries()
                        assert page.settings_button.isEnabled() and page.source_hint.isHidden()
                        assert page.save_action.isEnabled() and not page.dirty_label.isHidden()
                        assert page.dirty_label.geometry().right() < page.settings_button.geometry().left()
                        assert page.view.width() >= page.sections.width() - 16, (scale, width, page.view.geometry())
                        assert not page.view.horizontalScrollBar().maximum(), (
                            scale, width, page.view.viewport().size(), page.view.horizontalHeader().length(),
                            page.view.horizontalScrollBar().maximum(),
                            [page.view.columnWidth(column) for column in range(page.model.columnCount())],
                        )
                        view_height = min(page.view.viewport().height(),
                                          page.view.viewport().mapFrom(root, root.rect().bottomLeft()).y() + 1)
                        for column in range(page.model.columnCount()):
                            cell = page.view.visualRect(page.steps_proxy.index(rows - 1, column))
                            assert cell.bottom() < view_height, (scale, width, column, cell, view_height)
                            assert 0 <= cell.left() < cell.right() < page.view.viewport().width(), (scale, width, cell)
                    assert page.view.horizontalHeader().visualIndex(page.model.RUN_COLUMN) == 3
                    assert not window.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True,
                                encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_studio_script_controls_fit_the_compact_startup_window(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QCoreApplication, QRect
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import (QAbstractButton, QApplication, QLabel, QMainWindow,
                                          QStyle, QStyleOptionComboBox, QWidget)
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.app import MainWindow
            from macroflow.ui.qt.models import ActionTableModel
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.theme import apply_theme

            def place(widget):
                QCoreApplication.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
                if widget.layout() is not None:
                    widget.layout().invalidate()
                    widget.layout().setGeometry(widget.rect())
                for child in widget.children():
                    if isinstance(child, QWidget) and not child.isHidden():
                        place(child)

            app = QApplication([])
            for scale in (90, 100, 105, 110):
                apply_theme(app, scale)
                session = ScriptSession.new('丧尸围城')
                session.script.actions = [
                    {'type': 'text', 'text': '挑战 · 泰坦实验室 · 普通 · 已设密码'},
                    {'type': 'text', 'text': '47 · A* · 8195.79, 5865.86, 388.62'},
                    {'type': 'text', 'text': '身体 · 持续 · 左键开火'},
                    *({'type': 'delay', 'ms': 100} for _ in range(5)),
                ]
                context = Mock(settings={}, module_objects={}, library=[], script_session=session)
                window = MainWindow.__new__(MainWindow)
                QMainWindow.__init__(window)
                window._last_status = '就绪'
                window.context = context
                window.scripts_page = page = ScriptsPage(context, window)
                window.workflows_page = QWidget(window)
                root = window._build_workbench()
                window.setCentralWidget(root)
                with patch.object(window, '_show_task'):
                    workspace = window._build_scripts_workspace()
                window.workflows_page.hide()
                window.task_kind = 'script'
                window.task_combo.addItem('丧尸围城')
                window.pages = {'scripts': workspace}
                window.stack.addWidget(workspace)
                for widget in (root, *root.findChildren(QWidget)):
                    widget.ensurePolished()

                tab_sizes = [button.sizeHint() for button in window.nav_buttons.values()]
                for tab in window.nav_buttons.values():
                    tab.setSelected(True)
                    assert [button.sizeHint() for button in window.nav_buttons.values()] == tab_sizes, (
                        scale, tab.text())

                scroll = page.action_editor_scroll
                controls = (window.script_type_combo, window.task_combo, window.refresh_tasks_button,
                            window.task_file_button, window.task_run_button, window.script_globals_check,
                            window.task_pause_button, window.task_stop_button)
                for width, height in ((820, 480), (600, 312)):
                    root.resize(width, height)
                    window._update_navigation_density(width)
                    place(root)
                    app.processEvents()
                    place(root)
                    for control in controls:
                        rect = QRect(control.mapTo(workspace, control.rect().topLeft()), control.size())
                        assert workspace.rect().contains(rect), (scale, width, rect, workspace.rect())
                    assert scroll.horizontalScrollBar().maximum() == 0, (scale, width)
                    body = scroll.widget()
                    view = page.editor.view
                    assert view.horizontalHeader().logicalIndex(4) == ActionTableModel.RUN_COLUMN
                    assert page.editor.edit_button.mapTo(body, page.editor.edit_button.rect().bottomLeft()).y() < (
                        page.action_search.mapTo(body, page.action_search.rect().topLeft()).y())
                    assert page.action_search.mapTo(body, page.action_search.rect().bottomLeft()).y() < (
                        view.mapTo(body, view.rect().topLeft()).y())
                    assert view.mapTo(body, view.rect().bottomLeft()).y() < (
                        page.action_count.mapTo(body, page.action_count.rect().topLeft()).y())
                    assert view.width() >= body.width() - 16, (scale, width, view.geometry(), body.geometry())
                    assert page.info_section.isHidden()
                    for i in range(body.layout().count()):
                        card = body.layout().itemAt(i).widget()
                        if card.isHidden():
                            continue
                        assert body.rect().contains(card.geometry()), (scale, width, card.geometry())
                        for control in card.findChildren(QWidget):
                            if isinstance(control, (QAbstractButton, QLabel)) and control.isVisibleTo(card):
                                rect = QRect(control.mapTo(card, control.rect().topLeft()), control.size())
                                assert card.rect().contains(rect), (scale, width, control.text(), rect, card.size())
                                assert control.fontMetrics().horizontalAdvance(control.text()) <= control.width(), (
                                    scale, width, control.text(), control.width())
                    if width == 820:
                        assert scroll.verticalScrollBar().maximum() == 0, (scale, scroll.widget().size(), scroll.size())
                        assert sum(view.rowHeight(row) for row in range(5)) <= view.viewport().height()
                        buttons = {button.accessibleName(): button for button in body.findChildren(QAbstractButton)}
                        script_settings = buttons["脚本设置"]
                        script_settings.click()
                        assert page.record_mode_combo.isVisibleTo(body)
                        place(root)
                        app.processEvents()
                        place(root)
                        for combo in (window.script_type_combo, window.task_combo, page.record_mode_combo,
                                      page.category_combo, page.trigger_combo, page.kind_combo, page.key_state_combo):
                            option = QStyleOptionComboBox()
                            combo.initStyleOption(option)
                            text_rect = combo.style().subControlRect(QStyle.CC_ComboBox, option,
                                                                   QStyle.SC_ComboBoxEditField, combo)
                            assert combo.fontMetrics().horizontalAdvance(combo.currentText()) <= text_rect.width() - 4, (
                                scale, combo.currentText(), combo.width(), text_rect.width())
                        script_settings.click()
                        assert page.info_section.isHidden()
                        run_options = buttons["动作运行"]
                        single_step = buttons["单步执行"]
                        assert not single_step.isVisibleTo(body)
                        run_options.click()
                        assert single_step.isVisibleTo(body)
                        run_options.click()
                        assert not single_step.isVisibleTo(body)
                    else:
                        assert scroll.verticalScrollBar().maximum() > 0, scale
                assert not window.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True,
                                encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_script_parameters_wrap_unbroken_text_and_resize_with_the_column(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock
            from PySide6.QtCore import QCoreApplication
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QAbstractItemView
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app, 105)
            text = 'C:/scripts/' + 'VeryLongName' * 90 + '.py'
            session = ScriptSession.new('折行检查')
            session.script.actions = [{'type': 'text', 'text': '短参数'}, {'type': 'text', 'text': text}]
            page = ScriptsPage(Mock(settings={}, module_objects={}, library=[], script_session=session))
            view = page.editor.view
            view.ensurePolished()

            def resize(width):
                previous = view.size()
                view.resize(width, 130)
                QCoreApplication.sendEvent(view, QResizeEvent(view.size(), previous))
                view.updateGeometries()
                header = view.horizontalHeader()
                previous = header.size()
                header.resize(view.viewport().width(), header.height())
                QCoreApplication.sendEvent(header, QResizeEvent(header.size(), previous))
                header.resizeSections()
                app.processEvents()
                view.updateGeometries()
                return view.rowHeight(1)

            wide_height = resize(790)
            narrow_height = resize(430)
            assert wide_height > view.rowHeight(0), (wide_height, view.rowHeight(0))
            assert narrow_height > wide_height, (narrow_height, wide_height)
            assert view.verticalScrollMode() == QAbstractItemView.ScrollPerPixel
            assert view.verticalScrollBar().maximum() > narrow_height - view.viewport().height()
            assert page.proxy.index(1, 2).data() == text
            assert not page.isVisible()
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8')
        result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True,
                                encoding='utf-8', timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_content_gets_table_space_and_buttons_do_not_expand(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QWidget, QHBoxLayout, QHeaderView, QScrollArea
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.controls import compact_combo
            from macroflow.ui.qt.widgets.common import standard_button, primary_button
            from macroflow.ui.qt.action_editor import ActionListEditor
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.pages.modules import ModulesPage
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.models import MODULE_TIME_COLUMN
            from macroflow.services.session import ScriptSession, WorkflowSession
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog

            app = QApplication([])
            apply_theme(app)
            combo = __import__('PySide6.QtWidgets', fromlist=['QComboBox']).QComboBox()
            combo.addItems(['结算关闭', '断线重连', '极速双擎版', '正在加载冒险频道'])
            combo.ensurePolished()
            compact_combo(combo)
            assert combo.view().minimumWidth() > combo.width(), (combo.view().minimumWidth(), combo.width())
            box = QWidget()
            row = QHBoxLayout(box)
            buttons = [standard_button('编辑'), primary_button('批量延迟')]
            for button in buttons:
                row.addWidget(button)
            row.addStretch(1)
            box.resize(1000, 60)
            box.ensurePolished()
            row.activate()
            for button in buttons:
                assert button.width() <= button.sizeHint().width(), (button.text(), button.width())

            editor = ActionListEditor('动作', actions=[{'type': 'delay', 'ms': 500}])
            editor.resize(1000, 300)
            editor.ensurePolished()
            editor.layout().activate()
            editor.view.resize(980, 200)
            header = editor.view.horizontalHeader()
            assert not header.stretchLastSection()
            assert header.sectionResizeMode(2) == QHeaderView.Stretch
            assert header.sectionResizeMode(3) == QHeaderView.ResizeToContents

            context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), script_session=ScriptSession.new())
            page = ScriptsPage(context)
            page.ensurePolished()
            header = page.editor.view.horizontalHeader()
            assert header.sectionResizeMode(2) == QHeaderView.Stretch
            assert header.sectionResizeMode(3) == QHeaderView.ResizeToContents
            assert page.minimumSizeHint().width() <= 930, page.minimumSizeHint().toTuple()
            content = page.findChild(QScrollArea).widget()
            assert content.minimumSizeHint().width() <= 730, content.minimumSizeHint().toTuple()
            assert content.minimumSizeHint().height() <= 680, content.minimumSizeHint().toTuple()
            modules = ModulesPage(context)
            modules.ensurePolished()
            assert modules.minimumSizeHint().width() <= 930, modules.minimumSizeHint().toTuple()
            header = modules.recognition_view.horizontalHeader()
            assert not header.stretchLastSection()
            assert header.sectionResizeMode(0) == QHeaderView.Stretch
            assert header.sectionResizeMode(MODULE_TIME_COLUMN) == QHeaderView.Fixed

            context.workflow_session = WorkflowSession.new('sections')
            for kind, name in [('global_module', 'G1'), ('script', 'A'),
                               ('global_module', 'G2'), ('script', 'B')]:
                context.workflow_session.add_step({'kind': kind, 'script': name, 'config': {'name': name}})
            context.log_lines = []
            workflow = WorkflowsPage(context)
            workflow.ensurePolished()
            assert workflow.minimumSizeHint().height() <= 700, workflow.minimumSizeHint().toTuple()
            assert workflow.section_pivot.tabText(1) == '全局模块 (2)'
            assert workflow.minimumSizeHint().height() <= 700, workflow.minimumSizeHint().toTuple()
            assert workflow.view.model().rowCount() == 2
            assert workflow.global_view.model().rowCount() == 2
            workflow.view.selectRow(1)
            assert workflow._selected_rows() == [3]
            workflow._prepare_run = lambda: True
            workflow.run_from_button.clicked.emit()
            assert context.start_workflow.call_args.kwargs['start_index'] == 3
            workflow._drop_rows([1], 0)
            assert [s['script'] for s in context.workflow_session.steps] == ['G1', 'B', 'G2', 'A']
            assert workflow._selected_rows() == [1]
            workflow.global_view.selectRow(0)
            workflow._global_action(workflow._toggle_steps)
            assert context.workflow_session.steps[0]['enabled'] is False
            assert context.workflow_session.steps[1].get('enabled', True) is True
            assert workflow._active_view is workflow.view
            global_dialog = WorkflowStepDialog({'kind': 'global_module'}, module_objects={}, scripts=[])
            assert global_dialog.kind_combo.count() == 1
            assert global_dialog.kind_combo.currentData() == 'global_module'
            assert global_dialog.stack.currentIndex() == 3
            step_dialog = WorkflowStepDialog({'kind': 'script'}, module_objects={}, scripts=[])
            assert step_dialog.kind_combo.findData('global_module') == -1
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
