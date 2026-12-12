"""Headless Qt checks for the preset, selected slots and receipt display."""
import os
import subprocess
import sys
import textwrap
import unittest


class RoleOutfitDialogTests(unittest.TestCase):
    def test_disabled_outfit_cannot_open_a_window(self):
        from types import SimpleNamespace

        from macroflow.ui.qt.role_outfit_dialog import open_role_outfit_window

        context = SimpleNamespace(warehouse_service=SimpleNamespace(outfit=None))
        with self.assertRaisesRegex(RuntimeError, '尚未启用'):
            open_role_outfit_window(context)
        self.assertFalse(hasattr(context, 'role_outfit_window'))

    def test_shutdown_closes_outfit_window_and_warehouse_even_if_the_window_fails(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from macroflow.ui.qt.context import AppContext

        warehouse = Mock()
        window = Mock()
        window.close.side_effect = RuntimeError('close failed')
        context = SimpleNamespace(warehouse_service=warehouse, role_outfit_window=window, _append_log=Mock())
        context._shutdown_step = AppContext._shutdown_step.__get__(context)

        AppContext.close_warehouse(context)

        self.assertIsNone(context.role_outfit_window)
        self.assertIsNone(context.warehouse_service)
        window.close.assert_called_once_with()
        warehouse.close.assert_called_once_with()
        self.assertIn('关闭角色一键换装窗口', context._append_log.call_args.args[0])

    def test_preset_applies_only_checked_parts_of_the_reviewed_preview(self):
        self.run_qt('''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.services.role_outfit import PRESET, SLOTS
            from macroflow.ui.qt.role_outfit_dialog import RoleOutfitWindow
            from macroflow.ui.qt.theme import apply_theme

            class Service:
                plans = []
                applied = []

                def snapshot(self):
                    return dict(connected=True, ready=True, reason='', running=False, result=None,
                                options={key: ([dict(tid=PRESET[key], name=label)] if key in PRESET else [])
                                         for key, label in SLOTS.items()})

                def preview(self, selection):
                    self.plans.append(SimpleNamespace(selection=dict(selection), rows=(),
                                                       counts={key: 1 for key in selection},
                                                       role_count=1 if selection else 0,
                                                       reason=''))
                    return self.plans[-1]

                def start(self, preview):
                    self.applied.append(preview)

            app = QApplication([])
            apply_theme(app)
            service = Service()
            window = RoleOutfitWindow(service)
            assert (window.width(), window.height()) == (768, 552)
            assert [window.tabs.tabText(i) for i in range(2)] == ['搭配设置', '换装结果']
            window.preset.setCurrentIndex(1)
            assert window.selection() == PRESET
            assert not window.checks['wing_appearance'].isChecked()
            window.checks['back'].setChecked(False)
            assert not window.equipment['back'].isEnabled()
            assert window.equipment['back'].currentData() == 1100
            assert window.selection() == {'wing_property': 221, 'feet': 30058}
            reviewed = service.plans[-1]
            window.apply_button.click()
            assert service.applied == [reviewed]
            assert window.tabs.currentIndex() == 1
        ''')

    def test_themed_equipment_fields_fill_the_middle_column(self):
        self.run_qt('''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionComboBox, QWidget
            from macroflow.ui.qt.role_outfit_dialog import RoleOutfitWindow
            from macroflow.ui.qt.theme import apply_theme

            longest = '冥渊领主之翼（染色）'
            service = SimpleNamespace(
                snapshot=lambda: dict(connected=True, ready=True, reason='', running=False, result=None, options={
                    'wing_property': [dict(tid=221, name='领主之翼Lv3'), dict(tid=233, name=longest)],
                }),
                preview=lambda selection: SimpleNamespace(rows=(), counts={}, role_count=0, reason=''),
            )
            app = QApplication([])
            apply_theme(app)
            window = RoleOutfitWindow(service)
            window.ensurePolished()
            body = window.tabs.currentWidget().widget()
            body.resize(736, 468)
            for widget in [body, *body.findChildren(QWidget)]:
                if widget.layout():
                    widget.layout().setGeometry(widget.rect())

            field = window.equipment['wing_property']
            width = field.width()
            assert 400 <= width <= 450, field.geometry()
            assert {(combo.x(), combo.width()) for combo in window.equipment.values()} == {(field.x(), width)}
            field.setCurrentIndex(field.findData(233))
            assert field.width() == width, field.geometry()
            option = QStyleOptionComboBox()
            field.initStyleOption(option)
            text_rect = field.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxEditField, field)
            text_width = field.fontMetrics().horizontalAdvance(longest)
            assert text_rect.width() >= text_width + 4
            assert field.view().minimumWidth() >= text_width + 32
            assert not window.isVisible()
        ''')

    def test_displays_pending_receipt_and_blocks_apply_with_stale_account(self):
        self.run_qt('''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.role_outfit_dialog import RoleOutfitWindow

            class Service:
                checks = 0
                def snapshot(self):
                    return dict(connected=True, ready=False, reason='等待大厅登录数据',
                                running=False, options={}, result={
                                  'selection':{'wing_property': 221}, 'finished':True,
                                  'rows':[dict(role_id=139, role_name='泰克斯', slot='wing_property',
                                               tid=221, item_name='领主之翼 Lv3', current_name='',
                                               status='unknown', detail='没有匹配回执')]})
                def preview(self, selection):
                    return SimpleNamespace(rows=(), counts={}, role_count=0, selection=selection,
                                           reason='等待大厅登录数据')
                def recheck(self):
                    self.checks += 1
                    return '等待大厅登录数据'

            app = QApplication([])
            service = Service()
            window = RoleOutfitWindow(service)
            window.preset.setCurrentIndex(1)
            assert not window.apply_button.isEnabled()
            assert window.equipment['wing_property'].currentText() == '领主之翼 Lv3（仓库未同步）'
            window.tabs.setCurrentIndex(1)
            assert window.results_table.item(0, 1).text() == '待核对'
            assert window.results_table.item(0, 1).toolTip() == '没有匹配回执'
            window.recheck_button.click()
            assert service.checks == 1
        ''')

    def run_qt(self, source):
        env = {**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'PYTHONIOENCODING': 'utf-8'}
        result = subprocess.run([sys.executable, '-c', textwrap.dedent(source)], env=env,
                                capture_output=True, encoding='utf-8', timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
