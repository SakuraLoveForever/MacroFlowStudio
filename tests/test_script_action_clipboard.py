"""Cross-script action clipboard tests without opening a window."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QItemSelectionModel, QMimeData, Qt
from PySide6.QtGui import QGuiApplication

from macroflow.core.models import SCRIPT_START_TARGET_ID
from macroflow.services.actions import action_defaults
from macroflow.services.session import ScriptSession
from macroflow.ui.qt.models import ActionFilterProxy, ActionTableModel
from macroflow.ui.qt.pages.scripts import ScriptsPage


class ScriptActionClipboardTests(unittest.TestCase):
    def setUp(self):
        self.mime_data = QMimeData()
        clipboard = SimpleNamespace(setMimeData=self.set_mime_data, mimeData=lambda: self.mime_data)
        patcher = patch.object(QGuiApplication, "clipboard", return_value=clipboard)
        patcher.start()
        self.addCleanup(patcher.stop)

    def set_mime_data(self, mime_data):
        self.mime_data = mime_data

    @staticmethod
    def page(actions, *, selected=(), current=-1, filtered_text=""):
        session = ScriptSession.new()
        session.script.actions = list(actions)
        model = ActionTableModel(actions=session.actions)
        proxy = ActionFilterProxy()
        proxy.setSourceModel(model)
        if filtered_text:
            proxy.set_text(filtered_text)
            proxy.sort(0, Qt.SortOrder.DescendingOrder)
        selection = QItemSelectionModel(proxy)
        for row in selected:
            selection.select(proxy.mapFromSource(model.index(row, 0)),
                             QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        if current >= 0:
            selection.setCurrentIndex(proxy.mapFromSource(model.index(current, 0)),
                                      QItemSelectionModel.SelectionFlag.NoUpdate)
        view = SimpleNamespace(currentIndex=selection.currentIndex, model=lambda: proxy,
                               selectionModel=lambda: selection)
        page = SimpleNamespace(_session=lambda: session, _source_document=ScriptsPage._source_document,
                               _refresh_editor=Mock(), banner=Mock(), proxy=proxy,
                               editor=SimpleNamespace(view=view, model=model))
        page._selected_source_rows = ScriptsPage._selected_source_rows.__get__(page)
        page._current_source_row = ScriptsPage._current_source_row.__get__(page)
        return page

    def test_copies_filtered_selection_to_another_script_with_new_ids_and_full_parameters(self):
        navigation = action_defaults("ssjj_mojin_navigate")
        navigation.update(waypoints=[[1.5, -2.5, 3.0], [4.0, 5.0, 6.0]],
                          target=[12.0, 13.0, 14.0], map_id=47, algorithm="dijkstra", delay_ms=200)
        jump = action_defaults("jump")
        jump.update(jump_action_id=navigation["action_id"], delay_ms=200)
        skipped = action_defaults("delay")
        source = self.page([jump, skipped, navigation], selected=[2, 0], filtered_text="200 ms")
        self.assertEqual(source.proxy.rowCount(), 2)
        self.assertEqual(source.proxy.mapToSource(source.proxy.index(0, 0)).row(), 2)
        before = action_defaults("delay")
        after = action_defaults("delay")
        target = self.page([before, after], current=0)

        ScriptsPage.copy_selected(source)
        self.assertEqual(source._session().actions, [jump, skipped, navigation])
        self.assertFalse(source._session().dirty)
        self.assertFalse(source._session().history.can_undo)
        navigation["waypoints"][0][0] = 99.0
        ScriptsPage.paste_actions(target)

        existing, pasted_jump, pasted_navigation, last = target._session().actions
        self.assertEqual((existing, last), (before, after))
        self.assertNotEqual(pasted_jump["action_id"], jump["action_id"])
        self.assertNotEqual(pasted_navigation["action_id"], navigation["action_id"])
        self.assertEqual(pasted_jump["jump_action_id"], pasted_navigation["action_id"])
        self.assertEqual(pasted_navigation["waypoints"], [[1.5, -2.5, 3.0], [4.0, 5.0, 6.0]])
        self.assertEqual(pasted_navigation["target"], navigation["target"])
        self.assertEqual(pasted_navigation["delay_ms"], 200)
        self.assertEqual(pasted_navigation["algorithm"], "dijkstra")
        target._refresh_editor.assert_called_once_with()

        self.assertTrue(target._session().undo())
        self.assertEqual(target._session().actions, [before, after])
        self.assertTrue(target._session().redo())
        self.assertEqual(target._session().actions[1:3], [pasted_jump, pasted_navigation])

    def test_pastes_in_empty_script_and_reports_only_missing_external_target(self):
        jump = action_defaults("jump")
        jump["jump_action_id"] = "outside-selection"
        restart = action_defaults("jump")
        restart["jump_action_id"] = SCRIPT_START_TARGET_ID
        source = self.page([jump, restart], selected=[0, 1])
        target = self.page([])

        ScriptsPage.copy_selected(source)
        ScriptsPage.paste_actions(target)

        self.assertEqual([row["jump_action_id"] for row in target._session().actions],
                         ["outside-selection", SCRIPT_START_TARGET_ID])
        self.assertIn("跳转目标", target.banner.show_message.call_args.args[0])
        self.assertEqual(target.banner.show_message.call_args.args[1], "warning")
        self.assertTrue(target._session().undo())
        self.assertEqual(target._session().actions, [])

        restart_only = self.page([restart], selected=[0])
        ScriptsPage.copy_selected(restart_only)
        ScriptsPage.paste_actions(target)
        self.assertEqual(target.banner.show_message.call_args.args[1], "success")

    def test_normal_text_and_malformed_action_payload_do_not_change_script(self):
        target = self.page([])
        self.mime_data.setText("ordinary clipboard text")
        ScriptsPage.paste_actions(target)
        self.mime_data.setData("application/x-macroflow-actions+json", b'[{"type": 4}]')
        ScriptsPage.paste_actions(target)
        self.assertEqual(target._session().actions, [])
        self.assertFalse(target._session().dirty)
        target._refresh_editor.assert_not_called()
