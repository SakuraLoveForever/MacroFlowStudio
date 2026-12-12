"""Module workspace geometry and editor return paths measured without windows."""
import os
import subprocess
import sys
import textwrap
import unittest


class ModuleWorkspaceTests(unittest.TestCase):
    def run_offscreen(self, code):
        result = subprocess.run(
            [sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True,
            encoding="utf-8", timeout=45,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8"),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_action_module_checks_select_visible_rows_and_apply_once(self):
        self.run_offscreen("""
            from copy import deepcopy
            from unittest.mock import Mock, patch
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication
            from macroflow.core.module_schema import new_action_module, new_recognition_module
            from macroflow.ui.qt.pages.modules import ModulesPage

            app = QApplication([])
            objects = {
                'image': new_recognition_module(name='识别条件'),
                'a': new_action_module(name='甲模块', enabled=True, category='switch'),
                'b': new_action_module(name='乙模块', enabled=False, category='workflow_global'),
                'c': new_action_module(name='丙模块', enabled=True, category='workflow_global'),
            }
            context = Mock(module_objects=objects, settings={})
            page = ModulesPage(context)
            context.save_modules.side_effect = page._reload
            column = page.model.CHECK_COLUMN
            assert page.recognition_view.isColumnHidden(column)
            assert not page.bulk_controls.isVisibleTo(page)
            page.tabs.setCurrentIndex(1)
            assert page.bulk_controls.isVisibleTo(page)
            assert page.action_view.horizontalHeader().visualIndex(column) == 0
            assert not page.enable_selected_button.isEnabled()
            assert not page.disable_selected_button.isEnabled()

            def source_index(key):
                row = next(i for i in range(page.model.rowCount()) if page.model.key_at(i) == key)
                return page.model.index(row, column)

            assert page.model.setData(source_index('a'), Qt.Checked, Qt.CheckStateRole)
            assert objects['a']['enabled'] is True
            assert page.select_all_checkbox.checkState() == Qt.PartiallyChecked
            assert page.enable_selected_button.isEnabled()
            page.select_all_checkbox.click()
            assert page.select_all_checkbox.checkState() == Qt.Checked
            assert page.model.checked_keys() == {'a', 'b', 'c'}
            page.select_all_checkbox.click()
            assert page.model.checked_keys() == set()
            assert page.select_all_checkbox.checkState() == Qt.Unchecked

            page.select_all_checkbox.click()
            page.action_type_combo.setCurrentIndex(page.action_type_combo.findData('workflow_global'))
            assert page.model.checked_keys() == {'b', 'c'}
            page.disable_selected_button.click()
            context.save_modules.assert_called_once()
            assert context.module_objects['a']['enabled'] is True
            assert context.module_objects['b']['enabled'] is context.module_objects['c']['enabled'] is False
            assert context.module_objects['image']['enabled'] is True
            page.disable_selected_button.click()
            assert context.save_modules.call_count == 1
            page.enable_selected_button.click()
            assert context.save_modules.call_count == 2
            assert context.module_objects['b']['enabled'] is context.module_objects['c']['enabled'] is True

            page.model.setData(source_index('b'), Qt.Unchecked, Qt.CheckStateRole)
            assert page.model.checked_keys() == {'c'}
            page.action_view.sortByColumn(0, Qt.DescendingOrder)
            context.module_objects = deepcopy(objects)
            page._reload()
            assert page.model.checked_keys() == {'c'}
            with patch.object(page, '_edit') as edit, patch.object(page, '_test') as test:
                index = page.action_proxy.mapFromSource(source_index('c'))
                page._row_double_clicked(index, page.action_view)
                page._table_clicked(index, page.action_view)
                edit.assert_not_called()
                test.assert_not_called()
            page.search_edit.setText('乙模块')
            assert page.model.checked_keys() == set()
            assert not page.enable_selected_button.isEnabled()
            page.select_all_checkbox.click()
            assert page.model.checked_keys() == {'b'}
            page.search_edit.setText('不存在')
            assert page.model.checked_keys() == set()
            assert not page.select_all_checkbox.isEnabled()
            assert not page.disable_selected_button.isEnabled()
            assert page.model.setData(source_index('image'), Qt.Checked, Qt.CheckStateRole) is False
            assert not page.isVisible()
            page.deleteLater()
        """)

    def test_bulk_enable_save_failure_restores_the_module_registry(self):
        self.run_offscreen("""
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from macroflow.core.module_schema import new_action_module
            from macroflow.ui.qt.pages.modules import ModulesPage

            app = QApplication([])
            objects = {
                'a': new_action_module(name='甲模块', enabled=True),
                'b': new_action_module(name='乙模块', enabled=True),
            }
            context = Mock(module_objects=objects, settings={})
            page = ModulesPage(context)
            page.tabs.setCurrentIndex(1)
            page.model.set_checked_keys({'a', 'b'})
            page.banner = Mock()
            context.save_modules.side_effect = OSError('保存失败')
            page._set_selected_enabled(False)
            context.save_modules.assert_called_once()
            assert context.module_objects is objects
            assert all(obj['enabled'] for obj in objects.values())
            assert all(obj['enabled'] for obj in page.model.objects().values())
            assert page.model.checked_keys() == {'a', 'b'}
            assert '保存失败' in page.banner.show_message.call_args.args[0]
            assert page.banner.show_message.call_args.args[1] == 'error'
            page.deleteLater()
        """)

    def test_toolbar_filters_and_columns_fit_workspace_width(self):
        self.run_offscreen("""
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QPoint, QSize, Qt
            from PySide6.QtGui import QResizeEvent
            from PySide6.QtWidgets import QApplication, QPushButton, QWidget
            from macroflow.core.module_schema import new_action_module, new_recognition_module
            from macroflow.ui.qt.pages.modules import ModulesPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            modules = {
                "image": new_recognition_module(name="工作区资源同步完成后的状态标志" * 3),
                "action": new_action_module(name="启动前检查", recognition_key="image"),
            }
            for scale in (90, 100, 105, 110):
                apply_theme(app, scale)
                page = ModulesPage(Mock(module_objects=modules, settings={}))
                def place(widget):
                    widget.ensurePolished()
                    app.sendEvent(widget, QResizeEvent(widget.size(), QSize()))
                    if widget.layout():
                        widget.layout().setGeometry(widget.rect())
                    for child in widget.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
                        if not child.isHidden():
                            place(child)

                buttons = {button.text(): button for button in page.findChildren(QPushButton)}
                for width, height in ((820, 480), (600, 312), (1280, 800), (820, 480)):
                    page.resize(width, height)
                    place(page)
                    app.processEvents()
                    page._reflow_console()
                    place(page)
                    y = lambda item: item.mapTo(page, QPoint()).y()
                    assert y(page.tabs) < y(page.search_edit), (scale, width)
                    assert y(buttons["新建模块"]) < y(buttons["编辑"]), (scale, width)
                    assert page.scroll.widget() is page.body and page.scroll.widgetResizable()
                    assert page.scroll.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
                    viewport = page.scroll.viewport()
                    margins = page.body_layout.contentsMargins()
                    assert page.body.width() <= viewport.width(), (scale, width)
                    assert page.tables.width() <= viewport.width() - margins.left() - margins.right()
                    assert page.tables.height() >= (100 if width < 640 else 140)
                    assert page.search_edit.width() >= 120
                    for view in (page.recognition_view, page.action_view):
                        for col in (3, 4, 7):
                            assert not view.isColumnHidden(col), (width, col)
                        assert view.model().columnCount() == 9
                    for tab in (0, 1):
                        page.tabs.setCurrentIndex(tab)
                        place(page)
                        with patch.object(page, "isVisible", return_value=True):
                            page._resize_columns()
                        view = page.tables.currentWidget()
                        app.processEvents()
                        view.updateGeometries()
                        if width == 600 or view.horizontalHeader().length() > view.viewport().width():
                            assert view.horizontalScrollBar().maximum() > 0, (
                                scale, width, tab, view.viewport().width(),
                                view.horizontalHeader().length(),
                            )
                        order = [view.horizontalHeader().logicalIndex(i) for i in range(9)]
                        assert order == ([8, 0, 1, 2, 3, 4, 5, 6, 7] if width >= 1000
                                         else [8, 0, 1, 2, 5, 6, 3, 4, 7])
                    if width == 600:
                        assert page.scroll.verticalScrollBar().maximum() > 0
                        page.scroll.ensureWidgetVisible(page.detail_title)
                        top = page.detail_title.mapTo(viewport, QPoint())
                        assert viewport.rect().contains(top), (scale, width, top)
                    assert not page.isVisible()
                menu = buttons["更多"].menu()
                assert {"复制", "启用 / 停用", "加入脚本", "查看引用", "删除"} <= {a.text() for a in menu.actions()}
                assert page.recognition_mode_combo.itemText(0) == page.action_type_combo.itemText(0) == "全部类型"
                delete = buttons["删除模块"]
                for tab, key in ((0, "image"), (1, "action")):
                    page.tabs.setCurrentIndex(tab)
                    page._view_for().setCurrentIndex(page._view_for().model().index(-1, -1))
                    assert not delete.isEnabled()
                    page._select_key(key)
                    assert delete.isEnabled()
                    assert not delete.isVisibleTo(page)  # Ordinary window uses the retained menu action.
                    assert next(action for action in menu.actions() if action.text() == "删除").isEnabled()
                page.resize(1280, 800)
                place(page)
                page._reflow_console()
                assert delete.isVisibleTo(page)
                page.deleteLater()
        """)

    def test_module_edit_restores_filtered_key_and_table_focus(self):
        self.run_offscreen("""
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QDialog
            from macroflow.core.module_schema import new_recognition_module
            from macroflow.ui.qt.pages.modules import ModulesPage

            app = QApplication([])
            module = new_recognition_module(name="主窗口加载完毕", recognize="image")
            context = Mock(module_objects={"ready": module}, settings={})
            page = ModulesPage(context)
            context.save_modules.side_effect = page._reload
            page.search_edit.setText("主窗口")
            page.recognition_mode_combo.setCurrentIndex(page.recognition_mode_combo.findData("image"))
            page._select_key("ready")
            changed = new_recognition_module(name="主窗口准备就绪", recognize="text")
            editor = Mock()
            editor.exec.return_value = QDialog.Accepted
            editor.value.return_value = changed
            with patch("macroflow.ui.qt.pages.modules.ModuleEditorDialog", return_value=editor), patch.object(page.recognition_view, "setFocus") as focus:
                page._edit()
            assert page._current_key() == "ready"
            assert page.search_edit.text() == "主窗口"
            assert page.recognition_mode_combo.currentData() == ""
            focus.assert_called_once()
            assert not page.isVisible()
        """)

    def test_module_dialog_scrolls_all_fields_with_fixed_footer(self):
        self.run_offscreen("""
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.core.module_schema import new_recognition_module
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            for scale in (90, 100, 105, 110):
                apply_theme(app, scale)
                parent = QWidget()
                for width, height, dialog_width, max_height in ((820, 480, 680, 360), (600, 312, 560, 288)):
                    parent.resize(width, height)
                    dialog = ModuleEditorDialog(parent, new_recognition_module())
                    dialog.layout().setGeometry(dialog.rect())
                    assert dialog.scroll.widget().isAncestorOf(dialog.name_edit)
                    assert not dialog.scroll.isAncestorOf(dialog.save_button)
                    assert dialog.width() == min(dialog_width, dialog.screen().availableGeometry().width() - 48)
                    assert dialog.height() <= max_height
                    assert dialog.save_button.mapTo(dialog, dialog.save_button.rect().bottomRight()).y() < dialog.height()
                    assert not dialog.isVisible()
                    dialog.deleteLater()
        """)

    def test_module_delete_confirms_and_can_be_undone(self):
        self.run_offscreen("""
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication
            from macroflow.core.module_schema import new_recognition_module
            from macroflow.ui.qt.pages.modules import ModulesPage

            app = QApplication([])
            module = new_recognition_module(name="主窗口")
            context = Mock(module_objects={"ready": module}, settings={})
            page = ModulesPage(context)
            context.save_modules.side_effect = page._reload
            page._select_key("ready")
            with patch("macroflow.ui.qt.pages.modules.open_delete_confirmation") as confirm:
                page._delete()
                confirm.call_args.kwargs["on_finished"](False)
                assert context.module_objects == {"ready": module}
                context.save_modules.assert_not_called()
                page._delete()
                confirm.call_args.kwargs["on_finished"](True)
            assert "撤销移除" in confirm.call_args.args[2]
            assert context.module_objects == {}
            assert page.undo_action.isEnabled()
            page.undo_action.trigger()
            assert context.module_objects == {"ready": module}
            assert page._current_key() == "ready"
        """)
