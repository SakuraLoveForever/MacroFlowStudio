"""Process selection logic without creating windows."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.ui.qt import process_names


class ForegroundProcessSelectionTests(unittest.TestCase):
    def add(self, selected, accepted=True, existing=()):
        names_list = Mock()
        names_list.count.return_value = len(existing)
        names_list.item.side_effect = lambda row: Mock(text=lambda: existing[row])
        form = SimpleNamespace(names_list=names_list)
        with patch.object(process_names, 'running_process_names', return_value=['chrome.exe', 'Game.exe']), \
                patch.object(process_names, 'QInputDialog') as picker:
            picker.getItem.return_value = (selected, accepted)
            process_names.ForegroundProcessesDialog._add(form)
            self.assertFalse(picker.getItem.call_args.kwargs['editable'])
            self.assertEqual(picker.getItem.call_args.args[3], ['chrome.exe', 'Game.exe'])
        return names_list

    def test_adds_selected_running_process(self):
        self.add('chrome.exe').addItem.assert_called_once_with('chrome.exe')

    def test_cancel_and_case_insensitive_duplicate_do_not_add(self):
        self.add('chrome.exe', accepted=False).addItem.assert_not_called()
        self.add('chrome.exe', existing=['CHROME.EXE']).addItem.assert_not_called()

    def test_unlisted_value_is_not_added(self):
        self.add('typed.exe').addItem.assert_not_called()

    def test_empty_or_unavailable_process_list_does_not_open_picker(self):
        form = SimpleNamespace(names_list=Mock())
        for result in ([], OSError('unavailable')):
            with self.subTest(result=result), \
                    patch.object(process_names, 'running_process_names', **(
                        {'side_effect': result} if isinstance(result, OSError) else {'return_value': result})), \
                    patch.object(process_names, 'QMessageBox'), \
                    patch.object(process_names, 'QInputDialog') as picker:
                process_names.ForegroundProcessesDialog._add(form)
                picker.getItem.assert_not_called()
                form.names_list.addItem.assert_not_called()


if __name__ == '__main__':
    unittest.main()
