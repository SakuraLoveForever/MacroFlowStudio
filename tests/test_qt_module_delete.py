"""Module deletion callbacks stay outside the menu's nested event handling."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QDialog

from macroflow.ui.qt.pages.modules import ModulesPage
from macroflow.ui.qt.widgets import dialog as dialog_widgets


class ModuleDeleteTests(unittest.TestCase):
    def setUp(self):
        self.module = {'name': '待删除模块', 'enabled': True}
        self.other = {'name': '其他模块'}
        self.page = SimpleNamespace(
            context=SimpleNamespace(module_objects={'first': self.module, 'other': self.other},
                                    save_modules=Mock()),
            _current_key=Mock(return_value='first'), _removed=None,
            _delete_confirmation=None, undo_action=Mock(), banner=Mock(), _select_key=Mock(),
        )

    def begin_delete(self):
        with patch('macroflow.ui.qt.pages.modules.open_delete_confirmation') as confirm:
            ModulesPage._delete(self.page)
        self.page.context.save_modules.assert_not_called()
        self.assertEqual(list(self.page.context.module_objects), ['first', 'other'])
        return confirm, confirm.call_args.kwargs['on_finished']

    def test_confirmation_returns_before_deletion_and_cancel_keeps_repository(self):
        confirm, finish = self.begin_delete()
        self.assertIs(self.page._delete_confirmation, confirm.return_value)
        finish(False)
        self.assertIsNone(self.page._delete_confirmation)
        self.page.context.save_modules.assert_not_called()
        self.assertEqual(list(self.page.context.module_objects), ['first', 'other'])

    def test_accepted_confirmation_deletes_original_key_and_undo_restores_it(self):
        _, finish = self.begin_delete()
        self.page._current_key.return_value = 'other'
        finish(True)
        self.assertEqual(self.page.context.module_objects, {'other': self.other})
        self.page.context.save_modules.assert_called_once_with()
        self.page.undo_action.setEnabled.assert_called_once_with(True)
        ModulesPage._undo_remove(self.page)
        self.assertEqual(list(self.page.context.module_objects), ['first', 'other'])
        self.assertEqual(self.page.context.module_objects['first'], self.module)
        self.assertEqual(self.page.context.save_modules.call_count, 2)

    def test_replaced_module_is_preserved_when_old_confirmation_finishes(self):
        _, finish = self.begin_delete()
        replacement = {'name': '替换后的模块'}
        self.page.context.module_objects['first'] = replacement
        finish(True)
        self.assertIs(self.page.context.module_objects['first'], replacement)
        self.page.context.save_modules.assert_not_called()
        self.assertIsNone(self.page._removed)

    def test_second_delete_reuses_pending_confirmation(self):
        confirm, _ = self.begin_delete()
        with patch('macroflow.ui.qt.pages.modules.open_delete_confirmation') as second:
            ModulesPage._delete(self.page)
        second.assert_not_called()
        self.assertIs(self.page._delete_confirmation, confirm.return_value)


class DeleteConfirmationTests(unittest.TestCase):
    def test_open_is_queued_and_finished_result_releases_dialog(self):
        dialog = Mock()
        dialog.exec.side_effect = AssertionError('Deletion must return to the menu event loop')
        finish = Mock()
        with patch.object(dialog_widgets, '_delete_confirmation', return_value=dialog), \
                patch.object(dialog_widgets, 'QTimer') as timer:
            actual = dialog_widgets.open_delete_confirmation('parent', '删除模块', '删除说明',
                                                            on_finished=finish)
        self.assertIs(actual, dialog)
        dialog.exec.assert_not_called()
        dialog.open.assert_not_called()
        timer.singleShot.assert_called_once_with(0, dialog, dialog.open)
        timer.singleShot.call_args.args[-1]()
        dialog.open.assert_called_once_with()
        complete = dialog.finished.connect.call_args.args[0]
        complete(QDialog.Accepted)
        finish.assert_called_once_with(True)
        dialog.deleteLater.assert_called_once_with()

    def test_cancel_does_not_report_acceptance(self):
        dialog, finish = Mock(), Mock()
        with patch.object(dialog_widgets, '_delete_confirmation', return_value=dialog), \
                patch.object(dialog_widgets, 'QTimer'):
            dialog_widgets.open_delete_confirmation('parent', '删除模块', '删除说明', on_finished=finish)
        complete = dialog.finished.connect.call_args.args[0]
        complete(QDialog.Rejected)
        finish.assert_called_once_with(False)
        dialog.deleteLater.assert_called_once_with()
