import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QPoint, Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QComboBox, QDialog, QFormLayout, QPushButton, QWidget
from PySide6.QtWidgets import QTabBar, QTableView
from macroflow.ui.qt.widgets.common import PageButton

from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.pages.workflows import WorkflowsPage, WorkflowSettingsDialog
from macroflow.ui.qt.theme import STYLESHEET, apply_font_scale, apply_theme

def page():
    app = QApplication.instance() or QApplication([])
    if app.styleSheet() != STYLESHEET:
        apply_theme(app)
    context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), log_lines=[],
                   workflow_session=WorkflowSession.new('layout'), python_workflow_building=False,
                   playback=Mock(running=False, paused=False), recording=Mock(running=False))
    view = WorkflowsPage(context)
    view.ensurePolished()
    return app, view


class WorkflowSettingsTests(unittest.TestCase):
    def setUp(self):
        self.app, self.page = page()
        self.addCleanup(self.page.deleteLater)
        self.session = self.page.session

    def open_settings(self, interact):
        with patch.object(QDialog, 'exec', interact):
            self.page.settings_button.click()

    def test_settings_are_draft_until_applied_including_foreground_processes(self):
        workflow = self.session.workflow
        workflow.start_resolution = {'name': '以前选用的样式', 'width': 1600, 'height': 900}
        workflow.foreground_minimize_processes = ['before.exe']
        original = self.session.snapshot()
        picker = SimpleNamespace(context=self.page.context, task_combo=QComboBox())
        self.page.nameChanged.connect(lambda: MainWindow._refresh_workflow_choices(picker))
        MainWindow._refresh_workflow_choices(picker)

        def edit(dialog):
            dialog.name_edit.setText('已应用名称')
            dialog.end_resolution_combo.setCurrentIndex(1)
            dialog.test_check.setChecked(False)
            dialog.globals_check.setChecked(False)
            dialog.script_globals_check.setChecked(False)
            dialog.segment_spin.setValue(3)
            def edit_processes(processes):
                processes.names_list.clear()
                processes.names_list.addItem('after.exe')
                processes.interval_spin.setValue(5)
                processes._save()
                return processes.result()
            with patch.object(QDialog, 'exec', edit_processes):
                dialog.foreground_processes_button.click()
            self.assertEqual(self.session.snapshot(), original)
            self.assertFalse(self.session.dirty)

        def cancel(dialog):
            edit(dialog)
            dialog.reject()
            return dialog.result()

        self.open_settings(cancel)
        self.assertEqual(self.session.snapshot(), original)
        self.assertFalse(self.session.dirty)
        self.assertEqual(picker.task_combo.currentText(), 'layout · 工作流 · 草稿')

        def apply(dialog):
            edit(dialog)
            next(button for button in dialog.findChildren(QPushButton) if button.text() == '应用').click()
            return dialog.result()

        renamed = []
        self.page.nameChanged.connect(lambda: renamed.append(workflow.name))
        self.open_settings(apply)
        self.assertEqual(renamed, ['已应用名称'])
        self.assertEqual(picker.task_combo.currentText(), '已应用名称 · 工作流 · 草稿')
        self.assertEqual(workflow.name, '已应用名称')
        self.assertEqual(workflow.start_resolution, original['start_resolution'])
        self.assertEqual(workflow.end_resolution['type'], 'set_resolution')
        self.assertEqual(workflow.foreground_minimize_processes, ['after.exe'])
        self.assertEqual(workflow.foreground_minimize_interval_ms, 5000)
        self.assertFalse(self.page.dirty_label.isHidden())
        with (patch.object(self.page, '_selected_rows', return_value=[1, 2]),
              patch.object(self.page, '_prepare_run', return_value=True)):
            self.page._run_segment()
        self.page.context.start_workflow.assert_called_once_with(
            start_index=1, segment=(1, 2), segment_repeats=3, test_mode=False,
            include_global_modules=False, include_script_globals=False,
        )
        self.assertTrue(self.session.undo())
        self.assertEqual(self.session.snapshot(), original)
        self.assertFalse(self.session.history.can_undo)

    def test_apply_without_edits_and_stale_draft_do_not_change_documents(self):
        self.session.workflow.name = ' 带空格的旧名称 '
        original = self.session.snapshot()
        self.open_settings(lambda _dialog: QDialog.Accepted)
        self.assertEqual(self.session.snapshot(), original)
        self.assertFalse(self.session.dirty)
        other = WorkflowSession.new('已切换的工作流')

        def switch(dialog):
            dialog.name_edit.setText('过时草稿')
            self.page.context.workflow_session = other
            self.page.restore(other)
            return QDialog.Accepted

        self.open_settings(switch)
        self.assertEqual(self.session.snapshot(), original)
        self.assertEqual(other.workflow.name, '已切换的工作流')
        self.assertFalse(other.dirty)

    def test_save_and_run_during_settings_use_applied_values(self):
        def pending(dialog):
            dialog.name_edit.setText('未应用名称')
            dialog.test_check.setChecked(False)
            dialog.globals_check.setChecked(False)
            dialog.script_globals_check.setChecked(False)
            self.page._save()
            self.page._run_all()
            return QDialog.Rejected

        saved_names = []
        self.page.context.save_workflow.side_effect = lambda: (
            saved_names.append(self.session.workflow.name) or Mock(name='saved'))
        self.open_settings(pending)
        self.assertEqual(saved_names, ['layout'])
        self.page.context.start_workflow.assert_called_once_with(
            start_index=0, test_mode=True, include_global_modules=True, include_script_globals=True,
        )

    def test_python_preview_is_read_only_and_preserves_applied_visual_workflow_options(self):
        def apply(dialog):
            dialog.test_check.setChecked(False)
            dialog.globals_check.setChecked(False)
            dialog.script_globals_check.setChecked(False)
            return QDialog.Accepted

        self.open_settings(apply)
        with TemporaryDirectory() as folder:
            source = Path(folder) / 'preview.py'
            source.write_text('def build_workflow():\n    pass\n', encoding='utf-8')
            self.page.restore(WorkflowSession.load(source))
            self.assertFalse(self.page.settings_button.isEnabled())
            self.assertFalse(self.page.source_hint.isHidden())
            self.page._run_all()
            self.page.context.start_workflow.assert_called_once_with(include_script_globals=True)
            self.page.context.start_workflow.reset_mock()

        self.page.restore(self.session)
        self.assertTrue(self.page.settings_button.isEnabled())
        self.assertTrue(self.page.source_hint.isHidden())
        self.page._run_all()
        self.page.context.start_workflow.assert_called_once_with(
            start_index=0, test_mode=False, include_global_modules=False, include_script_globals=False,
        )


class WorkflowTableLayoutTests(unittest.TestCase):
    def setUp(self):
        self.app, self.page = page()
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.close)

    def test_modal_settings_fields_and_footer_fit_at_each_font_scale(self):
        def place(widget):
            QCoreApplication.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
            if widget.layout() is not None:
                widget.layout().setGeometry(widget.rect())
            for child in widget.children():
                if isinstance(child, QWidget) and not child.isHidden():
                    place(child)

        for scale in (90, 100, 105, 110):
            apply_font_scale(self.app, scale)
            for shell_height, expected_height in ((480, 360), (312, 288)):
                with self.subTest(scale=scale, shell_height=shell_height):
                    self.assert_settings_layout(place, shell_height, expected_height)
        apply_font_scale(self.app, 100)

    def assert_settings_layout(self, place, shell_height, expected_height):
        self.page.resize(600, shell_height)
        dialog = WorkflowSettingsDialog(self.page.session.workflow, {}, self.page._run_options, 1, self.page)
        place(dialog)
        place(dialog)
        fields = (dialog.name_edit, dialog.start_resolution_combo, dialog.end_resolution_combo,
                  dialog.segment_spin.parentWidget())
        form = dialog.findChild(QFormLayout)
        body = fields[0].parentWidget()
        self.assertFalse(dialog.isVisible())
        self.assertEqual(dialog.height(), expected_height)
        for field in fields:
            label = form.labelForField(field)
            self.assertIs(label.buddy(), field)
            self.assertLess(label.geometry().right(), field.geometry().left())
            self.assertTrue(field.geometry().top() <= label.geometry().center().y() <= field.geometry().bottom())
            self.assertTrue(body.rect().contains(field.geometry()))
        for above, below in zip(fields, fields[1:]):
            self.assertLess(above.geometry().bottom(), below.geometry().top())
        for text in ('取消', '应用'):
            button = next(widget for widget in dialog.findChildren(QPushButton) if widget.text() == text)
            self.assertTrue(dialog.rect().contains(button.geometry()))
        dialog.deleteLater()

    def test_edit_preserves_proxy_row_scroll_position_and_table_focus(self):
        session = self.page.session
        for index in range(30):
            session.add_step({'kind': 'global_module', 'config': {'name': f'Module {index}'}})
            session.add_step({'kind': 'script', 'script': f'task-{index}.json'})
        self.page._refresh_model()
        view = self.page.view
        view.resize(520, 150)
        QCoreApplication.sendEvent(view, QResizeEvent(view.size(), view.size()))
        view.updateGeometries()
        view.selectRow(12)
        scroll = view.verticalScrollBar()
        view.scrollTo(self.page.steps_proxy.index(11, 0), QAbstractItemView.PositionAtTop)
        scroll_position = scroll.value()
        self.assertEqual(view.rowAt(0), 11)

        def edit(dialog):
            dialog.repeats_spin.setValue(7)
            dialog.accept()
            return dialog.result()

        with (patch.object(QDialog, 'exec', edit),
              patch.object(view, 'setFocus', wraps=view.setFocus) as focus):
            self.page.steps_toolbar.itemAt(1).widget().click()
        self.assertEqual(session.steps[25]['repeats'], 7)
        self.assertEqual(session.steps[24]['kind'], 'global_module')
        self.assertEqual([index.row() for index in view.selectionModel().selectedRows()], [12])
        self.assertEqual(scroll.value(), scroll_position)
        self.assertEqual(view.rowAt(0), 11)
        focus.assert_called_once()

    def test_step_numbers_fit_two_digits_and_small_tables_do_not_reserve_blank_rows(self):
        for _ in range(3):
            self.page.session.add_step({'kind': 'script', 'script': 'example.json'})
        self.page._refresh_model()
        small_minimum = self.page.view.minimumHeight()
        for _ in range(13):
            self.page.session.add_step({'kind': 'script', 'script': 'example.json'})
        self.page._refresh_model()
        self.page.view.horizontalHeader().resizeSections()
        self.assertGreaterEqual(self.page.view.columnWidth(0),
                                self.page.view.fontMetrics().horizontalAdvance('16') + 12)
        self.assertEqual(self.page.view.minimumHeight() - small_minimum,
                         self.page.view.verticalHeader().defaultSectionSize())

    def test_workflow_editor_exposes_only_the_two_editing_tabs(self):
        sections = self.page.sections
        self.assertEqual(sections.count(), 2)
        self.assertIs(sections.widget(0), self.page.steps_card)
        self.assertIs(sections.widget(1), self.page.global_section)
        self.assertIsInstance(self.page.section_pivot, QTabBar)
        self.assertIsInstance(self.page.settings_button, PageButton)
        self.assertIsInstance(self.page.view, QTableView)
        self.assertIsInstance(self.page.global_view, QTableView)
        self.page.section_pivot.setCurrentIndex(1)
        self.assertIs(sections.currentWidget(), self.page.global_section)
        self.page.section_pivot.setCurrentIndex(0)
        self.assertIs(sections.currentWidget(), self.page.steps_card)

    def test_fluent_checkbox_toggles_the_proxy_row_under_its_visible_indicator(self):
        session = self.page.session
        session.add_step({'kind': 'global_module'})
        session.add_step({'kind': 'script', 'script': 'example.json'})
        self.page._refresh_model()
        for view, source_row in ((self.page.view, 1), (self.page.global_view, 0)):
            self.page.section_pivot.setCurrentIndex(0 if source_row else 1)
            view.ensurePolished()
            view.resize(820, 150)
            QCoreApplication.sendEvent(view, QResizeEvent(view.size(), view.size()))
            view.updateGeometries()
            view.horizontalHeader().resizeSections()
            index = view.model().index(0, self.page.model.ENABLED_COLUMN)
            cell = view.visualRect(index)
            indicator_center = QPoint(cell.left() + 24, cell.center().y())
            self.assertTrue(view.viewport().rect().contains(indicator_center), (source_row, cell, view.viewport().rect()))
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=indicator_center)
            self.assertFalse(session.steps[source_row]['enabled'])


if __name__ == '__main__':
    unittest.main()
