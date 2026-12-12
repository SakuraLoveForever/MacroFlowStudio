"""Native selection and live workflow progress, exercised without showing windows."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class ChampagneWorkflowTests(unittest.TestCase):
    def _qt(self, code):
        result = subprocess.run([sys.executable, '-c', textwrap.dedent(code)],
                                cwd=Path(__file__).resolve().parents[1],
                                env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'PYTHONUTF8': '1'},
                                capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_checkbox_and_run_cells_select_native_rows(self):
        self._qt('''
            from unittest.mock import Mock
            from PySide6.QtCore import QPoint, Qt
            from PySide6.QtTest import QTest
            from PySide6.QtWidgets import QApplication, QAbstractItemView
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.models import ActionTableModel, WorkflowTableModel
            from macroflow.ui.qt.pages.scripts import _ScriptActionTable
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.row_run import RowRunDelegate

            def click(view, row, column, modifiers=Qt.NoModifier, delta=QPoint()):
                rect = view.visualRect(view.model().index(row, column))
                assert view.viewport().rect().contains(rect.center()), (column, rect, view.viewport().rect())
                QTest.mouseClick(view.viewport(), Qt.LeftButton, modifiers, rect.center() + delta)

            app = QApplication([])
            apply_theme(app)
            script = _ScriptActionTable()
            script.setSelectionBehavior(QAbstractItemView.SelectRows)
            script.setSelectionMode(QAbstractItemView.ExtendedSelection)
            model = ActionTableModel(actions=[{'type': 'delay', 'ms': 300}] * 3, row_run=True)
            script.setModel(model)
            runs = []
            RowRunDelegate(script, model.RUN_COLUMN, after=3, can_run=lambda index: True,
                           run=lambda index: runs.append(index.row()))
            script.resize(720, 180)
            script.ensurePolished()
            script.doItemsLayout()
            click(script, 0, 3)
            click(script, 1, model.RUN_COLUMN, Qt.ControlModifier)
            assert sorted(index.row() for index in script.selectionModel().selectedRows()) == [0, 1], runs
            assert runs == [1], runs
            click(script, 2, model.RUN_COLUMN, delta=QPoint(-11, 0))
            assert script.selectionModel().selectedRows()[0].row() == 2
            assert runs == [1], runs

            session = WorkflowSession.new()
            session.add_step({'kind': 'global_module'})
            session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 300}})
            context = Mock(settings={}, library=[], autoroute_catalog=(), module_objects={}, workflow_session=session,
                           playback=Mock(running=False), recording=Mock(running=False),
                           python_workflow_building=False)
            page = WorkflowsPage(context, embedded=True)
            view = page.view
            view.resize(720, 150)
            view.ensurePolished()
            view.doItemsLayout()
            rect = view.visualRect(page.steps_proxy.index(0, WorkflowTableModel.ENABLED_COLUMN))
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=QPoint(rect.left() + 24, rect.center().y()))
            assert not session.steps[1]['enabled']
            assert page._selected_rows() == [1]
            assert not script.isVisible() and not page.isVisible()
        ''')

    def test_shared_progress_tracks_authoritative_positions_and_find_logs(self):
        self._qt('''
            from unittest.mock import Mock
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            session = WorkflowSession.new()
            session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 300}})
            session.add_step({'kind': 'global_module'})
            for i in range(7):
                session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 400 + i}})
            context = Mock(settings={'ui_reduce_motion': True}, library=[], autoroute_catalog=(), module_objects={},
                           workflow_session=session, playback=Mock(running=False, _adventure_plugin=None),
                           recording=Mock(running=False), python_workflow_building=False)
            page = WorkflowsPage(context, embedded=True)
            logs = []
            page.openLogRequested.connect(logs.append)
            state = page.run_state
            def receive(kind, **details):
                page._on_playback({'kind': kind, 'workflow_id': id(session.workflow),
                                   'workflow_run': 1, **details})

            receive('started')
            receive('workflow_step', source_index=2, row=2, total=8, name='读取状态', text='工作流第 2/8 行 · 读取状态')
            assert state.row == 2 and state.total == 8
            assert page.run_badge.text() == '运行中'
            assert page.run_position.text() == state.position
            assert page._selected_rows() == [2]
            page._select_progress_step(0)
            assert state.source_index == 2 and page._selected_rows() == [0]
            page._select_progress_step(2)
            page._open_progress_log()
            assert logs[-1] == '工作流第 2/8 行 · 读取状态'
            context.log.assert_any_call(logs[-1])
            receive('paused', paused=True)
            assert state.phase == 'paused' and state.row == 2 and state.total == 8
            receive('workflow_recovery', detail='正在恢复', handoff=True)
            assert state.phase == 'recovering' and state.row == 2 and state.total == 8
            receive('finished', ok=True)
            assert state.phase == 'completed' and page.run_badge.text() == '已完成'

            page._prepare_run = Mock(return_value=True)
            scope = {'workflow_id': id(session.workflow), 'workflow_run': 2}
            page._on_playback({'kind': 'started', **scope})
            page._on_playback({'kind': 'workflow_step', **scope, 'source_index': 2,
                               'row': 2, 'total': 8, 'name': '读取状态'})
            page._on_playback({'kind': 'finished', **scope, 'ok': False, 'detail': '读取失败'})
            assert state.phase == 'failed' and page._failed_step_index().isValid()
            failed_id = state.step_id
            assert session.move_step(2, 1) == 3
            page._refresh_model()
            assert page._failed_step_index().data(Qt.UserRole)['step_id'] == failed_id
            page._retry_failed_step()
            assert context.start_workflow.call_args.kwargs['start_index'] == 3
            assert context.start_workflow.call_args.kwargs['single_step'] is True
            session.steps.pop(3)
            page._refresh_model()
            assert not page._failed_step_index().isValid()
            assert not page.isVisible()
        ''')

    def test_script_duration_comes_from_matching_real_trace(self):
        self._qt('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from macroflow.services.session import ScriptSession
            from macroflow.ui.qt.pages.scripts import ScriptsPage
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            session = ScriptSession.new('执行记录')
            session.script.actions = [{'type': 'delay', 'action_id': 'one', 'ms': 100},
                                      {'type': 'delay', 'action_id': 'two', 'ms': 200}]
            context = Mock(settings={}, module_objects={}, library=[], script_session=session)
            page = ScriptsPage(context)
            page.editor.view.selectRow(0)
            event = {'kind': 'action_trace', 'depth': 0, 'script': '执行记录',
                     'action': {'action_id': 'one'}, 'elapsed_ms': 121.5}
            page._record_action_duration(event)
            assert page.action_duration.text() == '上次耗时 121.5 ms'
            page._record_action_duration({**event, 'depth': 1, 'elapsed_ms': 9})
            page._record_action_duration({**event, 'workflow_id': 23, 'elapsed_ms': 8})
            page._record_action_duration({**event, 'script': '另一脚本', 'elapsed_ms': 7})
            assert page.action_duration.text() == '上次耗时 121.5 ms'
            page.editor.view.selectRow(1)
            assert page.action_duration.isHidden()
            page.editor.view.selectRow(0)
            assert page.action_duration.text() == '上次耗时 121.5 ms'
            context.script_session = ScriptSession.new('另一脚本')
            page._sync_from_context()
            assert page.action_duration.isHidden() and not page.isVisible()
        ''')
