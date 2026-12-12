"""Row-run contracts without opening Qt windows or sending input."""
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QPersistentModelIndex, QPoint, QRect, Qt

from macroflow.core.models import MacroScript, Workflow
from macroflow.services.session import ScriptSession
from macroflow.services.workflow import run_workflow
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.models import (
    ActionFilterProxy, ActionTableModel, WorkflowSectionProxy, WorkflowTableModel,
)
from macroflow.ui.qt.pages.scripts import ScriptsPage
from macroflow.ui.qt.pages.workflows import WorkflowsPage
from macroflow.ui.qt.widgets.row_run import RowRunDelegate


class RowRunTests(unittest.TestCase):
    def test_script_button_tracks_actual_filtered_row_and_action_identity(self):
        model = ActionTableModel(actions=[
            {"type": "comment", "action_id": "comment"},
            {"type": "delay", "action_id": "delay", "ms": 10},
        ], row_run=True)
        proxy = ActionFilterProxy()
        proxy.setSourceModel(model)
        proxy.set_kind("delay")
        index = proxy.index(0, model.RUN_COLUMN)
        context = SimpleNamespace(playback=Mock(running=False), recording=Mock(running=False),
                                  python_workflow_building=False, start_script=Mock())
        page = SimpleNamespace(proxy=proxy, editor=SimpleNamespace(model=model), context=context,
                               _session=lambda: object())
        page._can_run_action_row = lambda clicked: ScriptsPage._can_run_action_row(page, clicked)
        ScriptsPage._run_action_row(page, index)
        context.start_script.assert_called_once_with(start_index=1, single_action=True, start_action_id="delay")
        self.assertEqual(index.data(Qt.ToolTipRole), "执行此行一次")
        self.assertEqual(proxy.headerData(model.RUN_COLUMN, Qt.Horizontal), "")

        context.start_script.reset_mock()
        context.recording.running = True
        ScriptsPage._run_action_row(page, index)
        context.start_script.assert_not_called()

    def test_script_action_id_resolves_after_external_reload(self):
        script = MacroScript(actions=[{"type": "delay", "action_id": "selected", "ms": 10}])
        session = ScriptSession(script=script)
        context = SimpleNamespace(script_session=session, scriptChanged=Mock(), statusChanged=Mock(),
                                  _play_script=Mock(), script_globals_enabled=True)

        def reload_actions():
            session.actions.insert(0, {"type": "delay", "action_id": "new", "ms": 50})
            return True

        with patch.object(session, "refresh_python_source", side_effect=reload_actions):
            AppContext.start_script(context, start_index=0, single_action=True, start_action_id="selected")
        self.assertEqual(context._play_script.call_args.kwargs["start_index"], 1)

        context._play_script.reset_mock()
        AppContext.start_script(context, start_index=0, single_action=True, start_action_id="removed")
        context._play_script.assert_not_called()
        self.assertIn("重新选择", context.statusChanged.emit.call_args.args[0])

    def test_workflow_button_uses_source_row_and_respects_disabled_steps(self):
        steps = [{"kind": "global_module"}, {"kind": "script", "script": "a.json"},
                 {"kind": "module", "action": {"type": "image_match"}},
                 {"kind": "plugin", "plugin": "game_server", "enabled": False}]
        model = WorkflowTableModel()
        model.set_steps(steps)
        proxy = WorkflowSectionProxy(False)
        proxy.setSourceModel(model)
        context = SimpleNamespace(start_workflow=Mock())
        page = SimpleNamespace(steps_proxy=proxy, model=model, context=context,
                               session=SimpleNamespace(is_python_source=False),
                               _run_options=dict(include_global_modules=True, include_script_globals=False),
                               _can_edit=lambda: True, _prepare_run=Mock(return_value=True))
        page._can_run_step_row = lambda clicked: WorkflowsPage._can_run_step_row(page, clicked)
        WorkflowsPage._run_step_row(page, proxy.index(1, model.RUN_COLUMN))
        context.start_workflow.assert_called_once_with(start_index=2, single_step=True,
                                                       include_global_modules=True, include_script_globals=False)
        page._prepare_run.assert_called_once_with(only_row=2)
        context.start_workflow.reset_mock()
        WorkflowsPage._run_step_row(page, proxy.index(2, model.RUN_COLUMN))
        context.start_workflow.assert_not_called()

    def test_button_activates_only_after_press_and_release_inside_the_same_row(self):
        model = ActionTableModel(actions=[{"type": "delay"}, {"type": "comment"}], row_run=True)
        option = SimpleNamespace(rect=QRect(0, 0, 24, 32))
        delegate = SimpleNamespace(_can_run=lambda _: True, _run=Mock(),
                                   _button_rect=RowRunDelegate._button_rect,
                                   _pressed=QPersistentModelIndex())

        def mouse(kind, index, position):
            event = SimpleNamespace(type=lambda: kind, button=lambda: Qt.LeftButton,
                                    position=position.toPointF)
            return RowRunDelegate.editorEvent(delegate, event, model, option, index)

        first, second = (model.index(i, model.RUN_COLUMN) for i in range(2))
        center = QPoint(12, 16)
        mouse(QEvent.MouseButtonPress, first, center)
        mouse(QEvent.MouseButtonRelease, second, center)
        mouse(QEvent.MouseButtonPress, first, center)
        mouse(QEvent.MouseButtonRelease, first, QPoint(1, 0))
        delegate._run.assert_not_called()
        mouse(QEvent.MouseButtonPress, second, center)
        mouse(QEvent.MouseButtonRelease, second, center)
        delegate._run.assert_called_once_with(second)

    def test_workflow_single_step_cannot_expand_to_full_replay(self):
        external_restart = Mock(return_value=True)
        player = SimpleNamespace(stop_event=Event(), on_restart_workflow_request=external_restart)
        playback = SimpleNamespace(player=player, _adventure_plugin=None, _emit=Mock(), set_guard_poll=Mock())
        steps = [{"kind": "script", "action": {"type": "delay"}, "repeats": 3},
                 {"kind": "script", "action": {"type": "restart_workflow"}, "repeats": 8},
                 {"kind": "script", "action": {"type": "delay"}, "repeats": 4}]
        workflow = Workflow(steps=steps)
        ran = []

        def run_step(worker, step, _hwnd, _activate, _interval, repeats, _guards, index, _globals, complete):
            ran.append((step["action"]["type"], index, repeats, complete))
            restart = {"restart_workflow_target_row": 1, "restart_workflow_restore_repeats": True}
            if len(ran) == 1:
                self.assertFalse(worker._restart_impl(restart))
                self.assertFalse(worker.player.on_restart_workflow_request(restart))
            return True

        with patch("macroflow.services.workflow._run_script_step", side_effect=run_step):
            result = run_workflow.__wrapped__(
                playback, workflow, start_index=1, single_step=True, include_global_modules=False)
        self.assertTrue(result["ok"])
        self.assertEqual(ran, [("restart_workflow", 1, 1, None)])
        self.assertEqual([step["repeats"] for step in workflow.steps], [3, 8, 4])
        self.assertIs(player.on_restart_workflow_request, external_restart)
        external_restart.assert_not_called()
