"""Content-sized panels and nested wheel ownership; never show a window."""
import os
import subprocess
import sys
import textwrap
import unittest


class CompactPanelsTests(unittest.TestCase):
    def geometry(self, code):
        result = subprocess.run([sys.executable, '-c', textwrap.dedent(code)],
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('Internal C++ object', result.stderr)

    def test_choices_are_bounded_and_tooltips_keep_the_full_value(self):
        self.geometry('''
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QComboBox, QStyle
            from PySide6.QtCore import QEvent, QPoint
            from PySide6.QtGui import QHelpEvent
            from macroflow.ui.qt import theme
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog
            app = QApplication([])
            theme.apply_theme(app)
            text = '这是很长的模块名称' * 30
            dialog = WorkflowStepDialog({'kind': 'global_module', 'module_key': 'a'},
                module_objects={'a': {'category': 'workflow_global', 'name': text}}, scripts=[])
            dialog.ensurePolished()
            for combo in dialog.findChildren(QComboBox):
                assert combo.minimumWidth() <= 280
                assert combo.maxVisibleItems() == 7
                assert not combo.style().styleHint(QStyle.SH_ComboBox_Popup, None, combo)
            assert dialog.minimumSizeHint().width() <= 520, dialog.minimumSizeHint().toTuple()
            combo = dialog.global_combo
            combo.setCurrentIndex(0)
            assert combo.currentText() == text
            assert combo.labelDrawingMode() == QComboBox.LabelDrawingMode.UseDelegate
            with patch('macroflow.ui.qt.controls.QToolTip.showText') as tooltip:
                event = QHelpEvent(QEvent.ToolTip, QPoint(), QPoint())
                assert theme._ComboWheelGuard().eventFilter(combo, event)
                assert text in tooltip.call_args.args[1]
        ''')

    def test_nested_scroll_chains_to_parent_at_both_boundaries(self):
        self.geometry('''
            from PySide6.QtWidgets import QApplication, QScrollArea, QTableView, QWidget, QVBoxLayout
            from PySide6.QtCore import QPoint, QPointF, Qt
            from PySide6.QtGui import QWheelEvent
            from macroflow.ui.qt.theme import apply_theme, _ComboWheelGuard
            app = QApplication([])
            apply_theme(app)
            outer = QScrollArea()
            content = QWidget()
            outer.setWidget(content)
            layout = QVBoxLayout(content)
            inner = QTableView()
            layout.addWidget(inner)
            outer.verticalScrollBar().setRange(0, 100)
            bar = inner.verticalScrollBar()
            bar.setRange(0, 30)
            guard = _ComboWheelGuard()
            for value, delta in ((0, 120), (30, -120), (15, -120)):
                outer.verticalScrollBar().setValue(50)
                bar.setValue(value)
                event = QWheelEvent(QPointF(3, 3), QPointF(3, 3), QPoint(), QPoint(0, delta),
                    Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
                assert guard.eventFilter(inner.viewport(), event)
                assert event.isAccepted()
                parent_value = outer.verticalScrollBar().value()
                if value == 0:
                    assert parent_value < 50 and bar.value() == 0
                elif value == 30:
                    assert parent_value > 50 and bar.value() == 30
                else:
                    assert parent_value == 50 and bar.value() > 15
            assert not guard.eventFilter(outer.viewport(), event)
        ''')

    def test_workflow_table_tooltips_survive_a_style_refresh(self):
        self.geometry('''
            import faulthandler
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QEvent, QPoint
            from PySide6.QtGui import QHelpEvent, QStandardItem, QStandardItemModel
            from PySide6.QtWidgets import QApplication, QHeaderView
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.theme import apply_theme

            faulthandler.enable()
            app = QApplication([])
            apply_theme(app)
            context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), log_lines=[],
                           workflow_session=WorkflowSession.new('提示'))
            page = WorkflowsPage(context)
            text = '这是很长的工作流步骤' * 20
            for view in (page.view, page.global_view):
                model = QStandardItemModel(view)
                model.appendRow(QStandardItem(text))
                model.appendRow(QStandardItem('短'))
                view.setModel(model)
                view.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
                view.setColumnWidth(0, 140)
                view.style().unpolish(view)
                view.style().polish(view)
                view.resize(450, 270)
                view.ensurePolished()

                with patch('macroflow.ui.qt.controls.QToolTip.showText') as tooltip:
                    for row in range(2):
                        index = model.index(row, 0)
                        position = view.visualRect(index).center()
                        assert view.indexAt(position) == index
                        QApplication.sendEvent(view.viewport(), QHelpEvent(QEvent.ToolTip, position, position))
                    blank = QPoint(5, view.visualRect(model.index(1, 0)).bottom() + 20)
                    assert not view.indexAt(blank).isValid()
                    QApplication.sendEvent(view.viewport(), QHelpEvent(QEvent.ToolTip, blank, blank))
                    tooltip.assert_called_once()
                    assert text in tooltip.call_args.args[1]
            page.deleteLater()
            app.sendPostedEvents(None, QEvent.DeferredDelete)
        ''')

    def test_workflow_tabs_keep_steps_and_globals_reachable(self):
        self.geometry('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.services.session import WorkflowSession
            app = QApplication([])
            apply_theme(app)
            session = WorkflowSession.new('布局')
            for _ in range(12):
                session.add_step({'kind': 'global_module'})
            session.add_step({'kind': 'script'})
            page = WorkflowsPage(Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), log_lines=[],
                                       workflow_session=session))
            page.ensurePolished()
            assert page.settings_button.parentWidget() is page.section_pivot.parentWidget()
            assert page.sections.count() == 2
            assert [page.sections.widget(i) for i in range(2)] == [
                page.steps_card, page.global_section]
            for section in (page.steps_card, page.global_section):
                assert not hasattr(section, 'set_expanded')
        ''')

    def test_cards_fill_the_shorter_column_and_keep_their_own_heights(self):
        self.geometry('''
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.ui.qt.widgets import AdaptiveCards
            app = QApplication([])
            cards = [QWidget() for _ in range(3)]
            for card, height in zip(cards, (280, 80, 100)):
                card.setFixedHeight(height)
            canvas = AdaptiveCards(cards, minimum_column_width=400)
            canvas._reflow(1000)
            assert cards[0].parentWidget() is not cards[1].parentWidget()
            assert cards[1].parentWidget() is cards[2].parentWidget()
            assert [card.height() for card in cards] == [280, 80, 100]
            cards[0].setFixedHeight(40)
            canvas._reflow(1000)
            assert cards[0].parentWidget() is cards[2].parentWidget()
        ''')

    def test_plugin_page_omits_timed_plugin_module(self):
        self.geometry('''
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QLabel, QPushButton
            from macroflow.ui.qt.pages.plugins import PluginsPage
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            context = Mock(disconnect_enabled=False, module_objects={})
            with patch.object(PluginsPage, '_plugins', return_value=[]):
                page = PluginsPage(context)
            labels = [label.text() for label in page.findChildren(QLabel)]
            buttons = [button.text() for button in page.header.findChildren(QPushButton)]
            assert not any('定时插件' in text for text in labels)
            assert not any('赛季彩金' in text for text in labels)
            assert '新增定时插件' not in buttons
            assert not hasattr(page, 'table')
        ''')

    def test_resident_dialogs_show_separate_sweep_progress_and_compact_collection_choices(self):
        self.geometry('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QLabel, QScrollArea
            from macroflow.ui.qt.adventure_sweep_dialog import AdventureSweepWindow
            from macroflow.ui.qt.forever_land_dialog import ForeverLandWindow
            from macroflow.ui.qt.rift_dispatch_dialog import RiftDispatchWindow
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets import Card

            app = QApplication([])
            apply_theme(app)
            sweep_row = {'difficulty': 3, 'free': 3, 'status': '已完成'}
            sweep = Mock()
            sweep.snapshot.return_value = {
                'enabled': {'trial': True, 'forbidden': True}, 'running': True, 'busy': False,
                'status': '正在扫荡', 'member_status': '冒险会员已生效',
                'rows': [
                    dict(sweep_row, group='forbidden', name='丛林遗迹', quick=0, quick_target=None, target=3),
                    dict(sweep_row, group='trial', name='暴乱监狱', quick=97, quick_target=97, target=100),
                ],
            }
            panel = AdventureSweepWindow(SimpleNamespace(adventure_sweep_service=sweep))
            assert not panel.findChild(QLabel, 'DialogTitle').isHidden()
            assert (panel.width(), panel.height()) == (540, 500)
            assert panel.layout().spacing() >= 10
            assert any(card.title_label.text() == '扫荡范围' for card in panel.findChildren(Card))
            assert panel.start_button.objectName() == 'Danger'
            assert isinstance(panel.tabs.widget(1), QScrollArea)
            assert panel.progress_pages.currentWidget().item(0, 0).text() == '暴乱监狱 · 噩梦'
            panel.group_buttons.idClicked.emit(1)
            forbidden = panel.progress_pages.currentWidget()
            assert forbidden.item(0, 0).text() == '丛林遗迹 · 噩梦'
            assert '快速' not in [forbidden.horizontalHeaderItem(i).text() for i in range(forbidden.columnCount())]

            gather = Mock()
            gather.snapshot.return_value = {
                'categories': [{'key': str(i), 'label': f'符文祈福石 {i}'} for i in range(45)],
                'category_key': '3', 'fallback_keys': ('2', '4'),
                'history': [], 'paused': False, 'running': True,
                'status': '上次确认：正在采集 · 第 12 / 165 页',
            }
            panel = ForeverLandWindow(SimpleNamespace(forever_land_service=gather))
            combo = panel.category_combo
            assert not panel.findChild(QLabel, 'DialogTitle').isHidden()
            assert (panel.width(), panel.height()) == (520, 410)
            assert panel.layout().spacing() >= 10
            assert any(card.title_label.text() == '采集优先级' for card in panel.findChildren(Card))
            assert panel.pause_button.objectName() == 'Danger'
            assert isinstance(panel.tabs.widget(1), QScrollArea)
            assert combo.maximumWidth() <= 206 and combo.view().minimumWidth() < 260
            assert {fallback.maximumWidth() for fallback in panel.fallback_combos} == {combo.maximumWidth()}
            assert combo.maxVisibleItems() == 7 and combo.count() == 46
            assert combo.currentText() == '符文祈福石 3'
            assert [fallback.currentData() for fallback in panel.fallback_combos] == ['2', '4']
            assert '第 12 / 165 页' in panel.status_label.text()
            gather.start.assert_not_called()

            dispatch = Mock()
            dispatch.snapshot.return_value = {
                'running': True, 'status': '派遣中', 'history': [], 'server_now': 900,
                'rows': [{'name': '章节6精英专家', 'count': 24, 'finish_at': 1000}],
            }
            panel = RiftDispatchWindow(SimpleNamespace(rift_dispatch_service=dispatch))
            assert not panel.findChild(QLabel, 'DialogTitle').isHidden()
            assert (panel.width(), panel.height()) == (648, 376)
            assert panel.layout().spacing() >= 10
            assert any(card.title_label.text() == '当前队伍' for card in panel.findChildren(Card))
            assert panel.start_button.objectName() == 'Danger'
            assert panel.table.item(0, 1).text() == '章节6精英专家'
            dispatch.start.assert_not_called()
        ''')

    def test_resident_dialogs_leave_room_for_teams_choices_and_progress(self):
        self.geometry('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtCore import QPoint, QRect
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import (QApplication, QLabel, QPushButton, QScrollArea,
                                           QStackedWidget, QStyle, QStyleOptionTabWidgetFrame,
                                           QTabWidget, QWidget)
            from macroflow.ui.qt.adventure_sweep_dialog import AdventureSweepWindow
            from macroflow.ui.qt.forever_land_dialog import ForeverLandWindow
            from macroflow.ui.qt.rift_dispatch_dialog import RiftDispatchWindow
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets import Card

            app = QApplication([])
            problems = []

            def arrange(widget):
                app.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
                if widget.layout() is not None:
                    widget.layout().invalidate()
                    widget.layout().setGeometry(widget.rect())
                if isinstance(widget, QTabWidget):
                    option = QStyleOptionTabWidgetFrame()
                    widget.initStyleOption(option)
                    stack = widget.findChild(QStackedWidget)
                    stack.setGeometry(widget.style().subElementRect(
                        QStyle.SE_TabWidgetTabContents, option, widget))
                for child in widget.children():
                    if isinstance(child, QWidget) and not child.isHidden() and not child.isWindow():
                        arrange(child)

            def check(condition, *description):
                if not condition:
                    problems.append((scale, *description))

            def inside(widget, container):
                return container.rect().contains(QRect(widget.mapTo(container, QPoint()), widget.size()))

            def layout_panel(panel, scroll):
                assert not panel.isVisible()
                for _ in range(3):
                    arrange(panel)
                    app.processEvents()
                title = panel.windowTitle()
                check(scroll.verticalScrollBar().maximum() == 0, title, 'page scroll',
                      scroll.verticalScrollBar().maximum())
                for label in panel.findChildren(QLabel):
                    if label.isVisibleTo(panel) and label.wordWrap() and label.text():
                        container = scroll.viewport() if scroll.isAncestorOf(label) else panel
                        check(inside(label, container) and label.heightForWidth(label.width()) <= label.height(),
                              title, 'label clipped', label.text())
                for button in panel.findChildren(QPushButton):
                    if button.isVisibleTo(panel):
                        container = scroll.viewport() if scroll.isAncestorOf(button) else panel
                        check(inside(button, container), title, 'button clipped', button.text())

            def rows_fit(table, count):
                table.doItemsLayout()
                table.updateGeometries()
                last = count - 1
                check(table.rowCount() >= count and table.rowViewportPosition(0) >= 0
                      and table.rowViewportPosition(last) + table.rowHeight(last) <= table.viewport().height(),
                      table.accessibleName(), 'rows fit', count, table.viewport().height())

            sweep_rows = [dict(group=group, difficulty=3, free=3, status='已完成', name='暴乱监狱',
                               quick=0, quick_target=0 if group == 'trial' else None, target=3)
                          for group in ('trial', 'forbidden') for _ in range(15)]
            for scale in (90, 100, 110):
                apply_theme(app, scale)
                dispatch = Mock(snapshot=Mock(return_value={
                    'running': True, 'status': '等待游戏大厅连接；已保存队伍完成时间',
                    'history': [{'at': 1000, 'detail': '派遣成功：关卡 115 · 100 次'}], 'server_now': None,
                    'rows': [{'name': f'章节2关卡{i}专家', 'count': 100, 'finish_at': 1000}
                             for i in range(3, 6)],
                }))
                panel = RiftDispatchWindow(SimpleNamespace(rift_dispatch_service=dispatch))
                layout_panel(panel, panel.findChild(QScrollArea))
                rows_fit(panel.table, 3)
                check(panel.table.verticalScrollBar().maximum() == 0
                      and panel.table.horizontalScrollBar().maximum() == 0, 'dispatch table scroll')
                panel._timer.stop()

                gather = Mock(snapshot=Mock(return_value={
                    'categories': [{'key': key, 'label': f'物品 {key}'} for key in ('a', 'b', 'c')],
                    'category_key': 'a', 'fallback_keys': ('b', 'c'), 'history': [],
                    'paused': False, 'running': True,
                    'status': '上次确认：正在采集首选 · 突破基因β · 当前采集：第 31 / 165 页\\n'
                              '11-11 02:11 · 等待游戏大厅登录，之后自动续采',
                }))
                panel = ForeverLandWindow(SimpleNamespace(forever_land_service=gather))
                scroll = panel.tabs.currentWidget()
                layout_panel(panel, scroll)
                for combo in (panel.category_combo, *panel.fallback_combos):
                    check(inside(combo, scroll.viewport()), 'gather combo clipped', combo.currentText())
                panel._timer.stop()

                sweep = Mock(snapshot=Mock(return_value={
                    'enabled': {'trial': True, 'forbidden': True}, 'running': True, 'busy': False,
                    'status': '上次操作结果未确认，今日进度已保留；未重复使用道具或扫荡',
                    'member_status': '冒险会员：已生效 · 今日已使用 1 天卡 × 1', 'rows': sweep_rows,
                }))
                panel = AdventureSweepWindow(SimpleNamespace(adventure_sweep_service=sweep))
                panel.tabs.setCurrentIndex(1)
                for index in (0, 1):
                    panel.group_buttons.idClicked.emit(index)
                    layout_panel(panel, panel.tabs.currentWidget())
                    table = panel.progress_pages.currentWidget()
                    rows_fit(table, 8)
                    check(table.verticalScrollBar().maximum() > 0, 'sweep extra rows cannot scroll', index)
                panel._timer.stop()
            assert not problems, problems
        ''')

    def test_plugin_page_stacks_categories_with_inline_status_rows(self):
        self.geometry('''
            from pathlib import Path
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QHBoxLayout, QScrollArea
            from macroflow.ui.qt.pages.plugins import PluginsPage, _PluginRow
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            local = [SimpleNamespace(name='SSJJ 内存插件', kind='memory', description='', path=Path('memory')),
                     SimpleNamespace(name='微端缓存清理', kind='script', description='', path=Path('clean'))]
            with patch.object(PluginsPage, '_plugins', return_value=local), patch.object(PluginsPage, '_refresh_status'):
                page = PluginsPage(Mock(disconnect_enabled=True))
            page.ensurePolished()
            nav, stack = page.categories.navigation, page.categories.stack
            assert [nav.item(index).text() for index in range(nav.count())] == [
                '后台入口', '常驻与工具', '奖励与制作', '工作流设置', '本地插件',
            ]
            assert nav.currentRow() == stack.currentIndex() == 1
            assert all(isinstance(stack.widget(index), QScrollArea) for index in range(5))
            assert stack.widget(4).isAncestorOf(page.external_layout.parentWidget())
            assert stack.widget(3).isAncestorOf(page.disconnect_check)
            nav.setCurrentRow(2)
            assert stack.currentIndex() == 2
            rows = {row.title_label.accessibleName(): row for row in stack.currentWidget().findChildren(_PluginRow)}
            assert '奖励一键领取' in rows and '荣光号后台制作' in rows
            for row in rows.values():
                assert not row.detail.wordWrap()
                assert isinstance(row.layout(), QHBoxLayout)
                assert row.layout().itemAt(1).widget() is row.detail
        ''')

    def test_collection_entry_shows_only_the_summary_and_keeps_the_full_status(self):
        self.geometry('''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.pages.plugins import PluginsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            status = ''
            service = SimpleNamespace(snapshot=lambda: {'status': status})
            page = SimpleNamespace(context=SimpleNamespace(forever_land_service=service))
            group = PluginsPage._build_resident_group(page)
            group.ensurePolished()
            label = page._forever_land_label
            label.ensurePolished()
            for status, summary in (
                ('上次确认：所选物品暂无未占领且已解锁的采集点，等待自动刷新\\n等待同步',
                 '上次确认：暂无可用采集点'),
                ('上次确认：正在采集 · 第 12 / 165 页\\n11-09 02:45 · 正在等待同步',
                 '上次确认：正在采集'),
            ):
                PluginsPage._refresh_resident_plugins(page)
                assert label.text() == summary
                assert label.toolTip() == status
            status = '等待重新同步采集状态：' + '连接异常' * 30
            PluginsPage._refresh_resident_plugins(page)
            assert not label.wordWrap()
            assert label.fontMetrics().horizontalAdvance(label.text()) <= 220
            assert label.text().endswith('…')
            assert label.toolTip() == status
        ''')

    def test_rejected_collection_change_keeps_the_services_current_choice(self):
        self.geometry('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QComboBox
            from macroflow.ui.qt.forever_land_dialog import ForeverLandWindow

            app = QApplication([])
            service = Mock()
            service.snapshot.return_value = {'category_key': 'saved', 'fallback_keys': (None, 'backup')}
            service.start.side_effect = RuntimeError('等待确认上次采集')
            combo = QComboBox()
            combo.addItem('原选项', 'saved')
            combo.addItem('新选项', 'rejected')
            fallback1, fallback2 = QComboBox(), QComboBox()
            fallback1.addItem('未设置', None)
            fallback2.addItem('已选备选', 'backup')
            panel = SimpleNamespace(service=service, category_combo=combo,
                                    fallback_combos=(fallback1, fallback2), status_label=Mock())
            panel.sync_selection = lambda state: ForeverLandWindow.sync_selection(panel, state)
            combo.currentIndexChanged.connect(lambda *_: ForeverLandWindow.apply_selection(panel))

            combo.setCurrentIndex(1)
            assert combo.currentData() == 'saved'
            service.start.assert_called_once_with('rejected', fallback_keys=(None, 'backup'))
            panel.status_label.setText.assert_called_once_with('等待确认上次采集')
        ''')

    def test_workflow_preserves_the_selected_tab_when_long_run_details_wrap(self):
        self.geometry('''
            from unittest.mock import Mock
            from PySide6.QtCore import QSize
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QScrollArea, QWidget
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            session = WorkflowSession.new('20260912_031114')
            session.workflow.start_resolution = {'name': '1920×1080_100%'}
            session.workflow.end_resolution = {'name': '2520×1680_200%'}
            for kind, count in (('script', 7), ('global_module', 38)):
                for index in range(count):
                    session.add_step({'kind': kind, 'script': str(index)})
            page = WorkflowsPage(Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), workflow_session=session,
                                      playback=Mock(current_workflow_row=0)))
            page.ensurePolished()
            page.resize(776, 450)
            page.layout().activate()
            scroll = page.findChild(QScrollArea)
            app.sendEvent(scroll, QResizeEvent(scroll.size(), QSize()))
            app.processEvents()
            body = scroll.widget()
            page.section_pivot.setCurrentIndex(1)
            status = '等待游戏状态，持续运行。' * 25
            scope = {'workflow_id': id(session.workflow), 'workflow_run': 1}
            page._on_playback({'kind': 'started', **scope})
            page._on_playback({'kind': 'progress', 'text': status, **scope})
            assert body.minimumSizeHint().width() <= scroll.width(), body.minimumSizeHint().toTuple()

            # Resize hidden widgets and deliver their pending resize events without showing any.
            def arrange(widget, width, height):
                previous = widget.size()
                widget.resize(width, height)
                app.sendEvent(widget, QResizeEvent(widget.size(), previous))
                if widget.layout() is not None:
                    widget.layout().setGeometry(widget.rect())
                    for child in widget.children():
                        if isinstance(child, QWidget) and not child.isWindow():
                            arrange(child, child.width(), child.height())

            arrange(body, scroll.width(), scroll.height())
            assert page.sections.currentWidget() is page.global_section
            assert scroll.horizontalScrollBar().maximum() == 0
            assert page.global_view.model().rowCount() == 38
            assert 4 * page.global_view.rowHeight(0) <= page.global_view.viewport().height()
            assert page.run_card.parentWidget() is page
            assert body.isAncestorOf(page.sections)
            assert page.status_label.text() == status
            assert page.status_label.wordWrap()
            scroll.resize(720, scroll.height())
            app.sendEvent(scroll, QResizeEvent(scroll.size(), QSize()))
            app.processEvents()
            arrange(body, 720, scroll.height())
            assert page.sections.currentWidget() is page.global_section
        ''')
