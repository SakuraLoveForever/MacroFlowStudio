import os
import subprocess
import sys
import textwrap
import unittest


class CompactPluginDialogTests(unittest.TestCase):
    def run_qt(self, code):
        result = subprocess.run([sys.executable, '-c', textwrap.dedent(code)], capture_output=True,
                                text=True, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'}, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_settings_heading_and_scroll_tabs(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QDialog, QLabel, QTabWidget, QVBoxLayout
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.plugin_dialog import fit_plugin_dialog, plugin_page
            app = QApplication([])
            apply_theme(app)
            dialog = QDialog()
            dialog.setWindowTitle('测试插件')
            tabs = QTabWidget()
            QVBoxLayout(dialog).addWidget(tabs)
            content = plugin_page(tabs, '运行状态')
            content.addWidget(QLabel('就绪'))
            fit_plugin_dialog(dialog, width=566, height=264)
            heading = dialog.findChild(QLabel, 'DialogTitle')
            assert heading.text() == '测试插件' and not heading.isHidden()
            assert dialog.layout().spacing() == 12
            assert tabs.widget(0).widgetResizable()
            assert content.spacing() == 10
            assert (dialog.width(), dialog.height()) == (566, 264)
        ''')

    def test_homeland_uses_one_grouped_navigation_and_independent_controls(self):
        self.run_qt('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QTabWidget
            from macroflow.services.homeland import HomelandService
            from macroflow.ui.qt.homeland_dialog import HomelandWindow
            from macroflow.ui.qt.theme import apply_font_scale, apply_theme
            app = QApplication([])
            apply_theme(app)
            source = HomelandService()
            state = source.snapshot()
            source.close()
            service = Mock(client=source.client)
            service.snapshot.return_value = state
            for scale in (90, 100, 110):
                apply_font_scale(app, scale)
                window = HomelandWindow(SimpleNamespace(homeland_service=service, settings={}))
                rail = window.navigation
                assert [rail.item(i).text() for i in range(rail.count())] == ['工作台', '配方', '状态', '宝箱', '配方', '状态']
                assert not window.findChildren(QTabWidget)
                assert (window.width(), window.height()) == (626, 333)
                window.layout().activate()
                for row, expected in ((1, 0), (2, 1), (4, 2), (5, 3)):
                    rail.setCurrentRow(row)
                    assert window.stack.currentIndex() == expected
                    assert window.actions.currentIndex() == expected // 2
                    window.stack.layout().activate()
                    page = window.stack.currentWidget()
                    assert page.widget().minimumSizeHint().width() < page.width(), (scale, row)
                assert len(window.chest_panel.slots) == 5
                assert window.pause_button.objectName() == 'Primary'
                assert window.chest_panel.pause_button.objectName() == 'Primary'
                assert window.run_indicator.text() == '未启用'
                state['running'] = state['chest']['running'] = True
                window.refresh()
                assert window.pause_button.objectName() == 'Danger'
                assert window.chest_panel.pause_button.objectName() == 'Danger'
                assert window.run_indicator.text() == '● 自动制作已启用'
                state['running'] = state['chest']['running'] = False
                window._timer.stop()
        ''')

    def test_workbench_shows_full_selected_recipe_in_the_card(self):
        self.run_qt('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtCore import QPoint, QRect
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QStyleOptionComboBox, QWidget
            from macroflow.services.homeland import HomelandService
            from macroflow.ui.qt.homeland_dialog import HomelandWindow
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            source = HomelandService(resume_state={'recipe_ids': [100, 108], 'active_recipe_ids': [100, 108]})
            service = Mock(client=source.client)
            service.snapshot.return_value = source.snapshot()
            source.close()
            window = HomelandWindow(SimpleNamespace(homeland_service=service, settings={}))
            window._timer.stop()
            combo = window.recipe_combos[0]
            assert combo.currentData() == 100
            field = QStyleOptionComboBox()
            combo.initStyleOption(field)
            assert field.currentText == '#100', field.currentText
            title = window.recipe_title_labels[0]
            detail = window.detail_labels[0]
            assert title.wordWrap() and detail.wordWrap()
            assert title.text() == '配方-资质宝石Lv.3.黄金'
            assert detail.text().splitlines() == [
                '材料  荣光芯片 × 1；资质宝石Lv.1.金币 × 10',
                '产出  资质宝石Lv.3.黄金 × 1 · 06:00:00',
            ], detail.text()
            assert (window.width(), window.height()) == (626, 333)
            def arrange(widget):
                widget.ensurePolished()
                app.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
                if widget.layout():
                    widget.layout().invalidate()
                    widget.layout().setGeometry(widget.rect())
                for child in widget.children():
                    if isinstance(child, QWidget) and not child.isWindow() and not child.isHidden():
                        arrange(child)
            for _ in range(3):
                arrange(window)
                app.processEvents()
            viewport = window.stack.currentWidget().viewport()
            for label in (*window.recipe_title_labels, *window.detail_labels):
                rect = QRect(label.mapTo(viewport, QPoint()), label.size())
                assert viewport.rect().contains(rect), (rect, viewport.rect())
                assert label.height() >= label.heightForWidth(label.width())
            assert not window.isVisible()
        ''')

    def test_workbench_popup_wraps_materials_for_both_recipe_lists(self):
        self.run_qt('''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtCore import QRect, Qt
            from PySide6.QtWidgets import QApplication, QAbstractItemView, QStyleOptionViewItem
            from macroflow.services.homeland import HomelandService
            from macroflow.ui.qt.homeland_dialog import HomelandWindow
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            source = HomelandService(resume_state={'recipe_ids': [100]})
            service = Mock(client=source.client)
            service.snapshot.return_value = source.snapshot()
            source.close()
            window = HomelandWindow(SimpleNamespace(homeland_service=service, settings={}))
            window._timer.stop()
            for combo, recipe_id, amount in ((window.recipe_combos[0], 100, '× 10'),
                                             (window.locked_combo, 101, '× 4')):
                view = combo.view()
                row = combo.findData(recipe_id)
                assert row >= 0, recipe_id
                index = combo.model().index(row, 0)
                delegate = combo.itemDelegate()
                narrow = QStyleOptionViewItem()
                narrow.initFrom(view)
                narrow.widget = view
                narrow.rect = QRect(0, 0, 150, 40)
                delegate.initStyleOption(narrow, index)
                assert narrow.textElideMode == Qt.ElideNone, narrow.textElideMode
                assert amount in narrow.text, narrow.text
                assert view.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
                assert view.verticalScrollMode() == QAbstractItemView.ScrollPerPixel
                wide = QStyleOptionViewItem(narrow)
                wide.rect.setWidth(470)
                assert delegate.sizeHint(narrow, index).height() > delegate.sizeHint(wide, index).height()
            assert not window.isVisible()
        ''')
