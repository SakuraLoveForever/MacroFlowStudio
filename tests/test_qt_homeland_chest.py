"""Chest panel contracts use fakes and hidden widgets."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from macroflow.services.homeland import HomelandService
from macroflow.ui.qt.homeland_chest_panel import HomelandChestPanel
from macroflow.ui.qt.homeland_dialog import HomelandWindow
from macroflow.ui.qt.theme import apply_font_scale, apply_theme
from macroflow.ui.qt.widgets import Card


class HomelandChestWindowTests(unittest.TestCase):
    def test_slot_selection_starts_background_loop_without_start_button(self):
        saved = {}
        service = HomelandService(persist_state=lambda state: saved.update(state))
        self.addCleanup(service.close)
        choices = [7184, 7184, None, None, None]
        panel = SimpleNamespace(service=service,
            context=SimpleNamespace(settings={}, save_settings=Mock()),
            slots=[SimpleNamespace(currentData=lambda i=i: choices[i]) for i in range(5)],
            refresh=Mock(), status_label=Mock())
        panel.start = lambda: HomelandChestPanel.start(panel)
        with patch.object(service, 'start_listening'):
            HomelandChestPanel.save_selection(panel)
            self.assertTrue(service.chest.running)
            self.assertFalse(service.running)
            self.assertEqual(saved['chest']['slots'], choices)
            choices[0] = 7185
            HomelandChestPanel.save_selection(panel)
            self.assertEqual(service.chest.slots, choices)
        window = SimpleNamespace(_timer=Mock(), context=SimpleNamespace(homeland_window=None))
        window.context.homeland_window = window
        HomelandWindow.dispose_panel(window)
        self.assertTrue(service.chest.running)
        self.assertIsNone(window.context.homeland_window)
        choices[:] = [None] * 5
        HomelandChestPanel.save_selection(panel)
        self.assertFalse(service.chest.running)
        self.assertFalse(saved['chest']['enabled'])

    def test_saved_slots_resume_automatically_in_new_application(self):
        service = HomelandService(chest_slots=[7184, None, None, None, None])
        self.addCleanup(service.close)
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.resume())
        self.assertTrue(service.chest.running)

    def test_chest_separates_material_and_status_pages_with_history(self):
        app = QApplication.instance() or QApplication([])
        service = HomelandService()
        self.addCleanup(service.close)
        context = SimpleNamespace(homeland_service=service, settings={}, homeland_window=None)
        with patch.object(service, 'request_refresh') as refresh:
            window = HomelandWindow(context)
        self.addCleanup(window.dispose_panel)
        refresh.assert_called_once_with()
        self.assertFalse(window.findChild(QLabel, 'DialogTitle').isHidden())
        self.assertEqual([window.navigation.item(row).text() for row in range(window.navigation.count())],
                         ['工作台', '配方', '状态', '宝箱', '配方', '状态'])
        workbench, _, chest_settings, chest_status = [window.stack.widget(i).widget() for i in range(4)]
        cards = [card for card in workbench.findChildren(Card) if card.title_label.text().startswith('工作台')]
        self.assertEqual([card.title_label.text() for card in cards], ['工作台 1', '工作台 2'])
        for card, combo in zip(cards, window.recipe_combos):
            self.assertIs(card.title_label.buddy(), combo)
            self.assertTrue(card.header.isAncestorOf(combo))
        panel = window.chest_panel
        self.assertFalse(hasattr(panel, 'start_button'))
        material_card = chest_settings.findChild(Card)
        history_card = chest_status.findChild(Card)
        self.assertEqual(material_card.title_label.text(), '宝箱材料')
        self.assertEqual(history_card.title_label.text(), '领取与制作历史')
        self.assertEqual(len(panel.slots), 5)
        self.assertTrue(all(material_card.isAncestorOf(combo) for combo in panel.slots))
        self.assertTrue(history_card.isAncestorOf(panel.history_table))

    def test_workbench_status_fits_six_history_rows_and_status_details(self):
        app = QApplication.instance() or QApplication([])
        apply_theme(app)
        self.addCleanup(apply_font_scale, app, 100)
        long_result = '所选配方尚未解锁，未消耗材料'
        service = HomelandService(resume_state={
            'recipe_ids': [100, 108], 'active_recipe_ids': [100, 108],
            'history': [
                dict(kind='failed' if i % 2 else 'started', at=1762824726 + i,
                     recipe_id=100 if i % 2 else 108, detail=long_result if i % 2 else '')
                for i in range(12)
            ],
        })
        self.addCleanup(service.close)
        service.status = '等待游戏大厅进程，请先登录游戏'
        context = SimpleNamespace(homeland_service=service, settings={}, homeland_window=None)

        def arrange(widget):
            widget.ensurePolished()
            app.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
            if widget.layout():
                widget.layout().invalidate()
                widget.layout().setGeometry(widget.rect())
            for child in widget.children():
                if isinstance(child, QWidget) and not child.isWindow() and not child.isHidden():
                    arrange(child)

        screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 1280, 900))
        for scale in (90, 100, 110):
            with (self.subTest(scale=scale), patch.object(service, 'request_refresh'),
                  patch.object(HomelandWindow, 'screen', return_value=screen)):
                apply_font_scale(app, scale)
                window = HomelandWindow(context)
                window._timer.stop()
                self.addCleanup(window.dispose_panel)
                compact_size = window.size()
                window.navigation.setCurrentRow(2)
                for _ in range(3):
                    arrange(window)
                    app.processEvents()
                self.assertFalse(window.isVisible())
                table = window.history_table
                table.doItemsLayout()
                table.updateGeometries()
                self.assertEqual(table.rowCount(), 12)
                self.assertEqual(table.item(0, 3).text(), long_result)
                self.assertEqual(table.item(0, 3).toolTip(), '')
                self.assertEqual(table.item(0, 1).toolTip(), '')
                self.assertGreaterEqual(table.columnWidth(1), 215)
                result_font = table.fontMetrics()
                if table.columnWidth(3) < result_font.horizontalAdvance(long_result) + 8:
                    self.assertTrue(table.wordWrap())
                    self.assertGreaterEqual(table.rowHeight(0),
                                            result_font.height() + result_font.lineSpacing())
                self.assertEqual(window.size(), QSize(800, 540))
                sixth_row = table.visualItemRect(table.item(5, 3))
                self.assertTrue(table.viewport().rect().contains(sixth_row),
                                (sixth_row, table.viewport().rect()))
                page = window.stack.currentWidget()
                self.assertEqual(page.verticalScrollBar().maximum(), 0)
                self.assertEqual(table.verticalScrollBarPolicy(), Qt.ScrollBarAsNeeded)
                self.assertGreater(table.verticalScrollBar().maximum(), 0)
                self.assertEqual(table.horizontalScrollBar().maximum(), 0)
                first, second = window.workbench_status_cards
                self.assertEqual((first.title_label.text(), second.title_label.text()), ('工作台 1', '工作台 2'))
                self.assertTrue(first.hint_label.text().startswith('#100 '))
                self.assertTrue(second.hint_label.text().startswith('#108 '))
                self.assertIn('下一次领取', first.details_label.text())
                self.assertIn('下一次领取', second.details_label.text())
                left = QRect(first.mapTo(page.viewport(), QPoint()), first.size())
                right = QRect(second.mapTo(page.viewport(), QPoint()), second.size())
                self.assertEqual(left.top(), right.top())
                self.assertEqual(left.height(), right.height())
                self.assertLessEqual(abs(left.width() - right.width()), 1)
                self.assertLess(left.right(), right.left())
                for details in (left, right):
                    self.assertTrue(page.viewport().rect().contains(details), (details, page.viewport().rect()))
                self.assertLess(window.refresh_button.mapTo(window, QPoint()).y() + window.refresh_button.height(),
                                window.height())
                window.navigation.setCurrentRow(1)
                self.assertEqual(window.size(), compact_size)

    def test_workbench_status_keeps_the_running_recipe_in_its_slot(self):
        app = QApplication.instance() or QApplication([])
        service = HomelandService(resume_state={
            'recipe_ids': [112, None], 'active_recipe_ids': [100, None],
        })
        self.addCleanup(service.close)
        service.recipe_errors[100] = '旧配方续造失败'
        context = SimpleNamespace(homeland_service=service, settings={}, homeland_window=None)
        with patch.object(service, 'request_refresh'):
            window = HomelandWindow(context)
        self.addCleanup(window.dispose_panel)
        window._timer.stop()
        first, second = window.workbench_status_cards
        self.assertTrue(first.hint_label.text().startswith('#100 '))
        self.assertIn('已停止', first.details_label.text())
        self.assertEqual(first.error_label.toolTip(), '')
        self.assertEqual(second.hint_label.text(), '未启用')
        self.assertTrue(second.details_label.isHidden())
        self.assertTrue(second.error_label.isHidden())

        service.active_recipe_ids[:] = [None, 100]
        window.refresh()
        self.assertTrue(first.hint_label.text().startswith('#112 '))
        self.assertTrue(first.error_label.isHidden())
        self.assertTrue(second.hint_label.text().startswith('#100 '))
        self.assertEqual(second.error_label.toolTip(), '')

    def test_workbench_status_clamps_to_screen_and_preserves_manual_resize(self):
        app = QApplication.instance() or QApplication([])
        service = HomelandService()
        self.addCleanup(service.close)
        context = SimpleNamespace(homeland_service=service, settings={}, homeland_window=None)
        screen = SimpleNamespace(availableGeometry=lambda: QRect(0, 0, 768, 550))
        with (patch.object(service, 'request_refresh'),
              patch.object(HomelandWindow, 'screen', return_value=screen)):
            window = HomelandWindow(context)
            window._timer.stop()
            self.addCleanup(window.dispose_panel)
            self.assertEqual(window.size(), QSize(626, 333))
            window.navigation.setCurrentRow(2)
            self.assertEqual(window.size(), QSize(720, 470))
            window.navigation.setCurrentRow(5)
            self.assertEqual(window.size(), QSize(626, 333))
            window.resize(690, 333)
            window.navigation.setCurrentRow(2)
            self.assertEqual(window.size(), QSize(690, 333))
            window.resize(710, 430)
            window.navigation.setCurrentRow(1)
            self.assertEqual(window.size(), QSize(710, 430))
