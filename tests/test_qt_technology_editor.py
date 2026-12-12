"""Exercise the right-edge editor against its actual forms and save callbacks."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class TechnologyEditorTests(unittest.TestCase):
    def test_workflow_drawer_saves_and_cancels_at_the_workbench_edge(self):
        code = '''
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtCore import QPoint, QTimer
            from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QWidget
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog
            from macroflow.ui.qt.widgets.dialog import exec_editor

            app = QApplication([])
            apply_theme(app)
            window = QMainWindow()
            window.context = SimpleNamespace(settings={'ui_reduce_motion':True})
            window.setCentralWidget(QWidget())
            window.resize(820, 480)
            source = QWidget(window.centralWidget())
            original = {'kind':'script','script':'sample.py','repeats':1}
            dialog = WorkflowStepDialog(original, module_objects={}, scripts=['sample.py'], parent=source)
            observed = []

            def save():
                bounds = window.centralWidget()
                origin = bounds.mapToGlobal(QPoint())
                assert dialog.width() == 354, dialog.size()
                assert dialog.x() + dialog.width() == origin.x() + bounds.width()
                assert dialog.y() == origin.y() + 39
                assert dialog.height() == bounds.height() - 72
                assert [dialog.pages.navigation.item(i).text() for i in range(2)] == ['基本','高级']
                dialog.repeats_spin.setValue(3)
                assert original['repeats'] == 1
                dialog._accept()
                observed.append(True)

            QTimer.singleShot(0, save)
            assert exec_editor(dialog, source) == QDialog.Accepted
            assert observed and dialog.step()['repeats'] == 3
            assert original['repeats'] == 1
            assert not window.isVisible()

            cancelled = WorkflowStepDialog(original, module_objects={}, scripts=['sample.py'], parent=source)
            QTimer.singleShot(0, cancelled.reject)
            assert exec_editor(cancelled, source) == QDialog.Rejected
            assert original['repeats'] == 1

            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            session = WorkflowSession.new('分区切换')
            session.add_step({'kind':'script','script':'sample.py'})
            session.add_step({'kind':'global_module','config':{'name':'常驻检测'}})
            context = Mock(settings={}, library=[], autoroute_catalog=(), module_objects={}, workflow_session=session,
                           playback=Mock(running=False), recording=Mock(running=False),
                           python_workflow_building=False)
            page = WorkflowsPage(context, embedded=True)
            page.view.selectRow(0)
            assert not page.step_controls.isHidden()
            page.section_pivot.setCurrentIndex(1)
            assert page.sections.currentWidget() is page.global_section
            assert page.step_controls.isHidden()
            page.global_view.selectRow(0)
            with patch('macroflow.ui.qt.pages.workflows.WorkflowStepDialog') as editor:
                editor.return_value.exec.return_value = QDialog.Rejected
                page.globals_toolbar.itemAt(1).widget().click()
                assert editor.call_args.args[0] == session.steps[1]
            page.section_pivot.setCurrentIndex(0)
            assert page.sections.currentWidget() is page.steps_card
            assert not page.step_controls.isHidden()
            assert page._selected_row() == 0
        '''
        result = subprocess.run(
            [sys.executable, '-c', textwrap.dedent(code)],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, 'QT_QPA_PLATFORM':'offscreen', 'PYTHONUTF8':'1'},
            capture_output=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
