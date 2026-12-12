"""Verify Studio script choices and document commands with fake controls."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QDialog

from macroflow.services.library import LibraryItem
from macroflow.services.session import ScriptSession
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.scripts import ScriptsPage


class StudioScriptPickerTests(unittest.TestCase):
    def test_cascade_excludes_workflows_and_only_disambiguates_duplicates(self):
        from macroflow.ui.qt.script_picker import script_choices

        library = [
            LibraryItem('script', Path('scripts/event/日常.py'), '日常', 'event'),
            LibraryItem('script', Path('scripts/daily/日常.json'), '日常', 'event'),
            LibraryItem('script', Path('scripts/event/日常.json'), '日常', 'challenge'),
            LibraryItem('script', Path('scripts/daily/独立.py'), '独立', 'event'),
            LibraryItem('workflow', Path('workflows/日常.json'), '日常', 'event'),
        ]
        self.assertEqual(script_choices(library, 'event'), [
            (library[0].path, f'日常 · {library[0].path.parent}'),
            (library[1].path, f'日常 · {library[1].path.parent}'),
            (library[3].path, '独立'),
        ])
        all_labels = [label for _, label in script_choices(library, '')]
        self.assertEqual(len(set(all_labels)), 4)
        self.assertEqual(all_labels[3], '独立')
        self.assertTrue(all('· Python' not in label and '· 动作脚本' not in label for label in all_labels))
        self.assertNotIn('.json', all_labels[1])

    def test_open_dialog_only_passes_confirmed_choice_to_guarded_open(self):
        fake = SimpleNamespace(context=SimpleNamespace(library=[], script_session=None, settings={}),
                               open_path=Mock(return_value=True))
        path = Path('scripts/活动.py')
        with patch('macroflow.ui.qt.pages.scripts.OpenScriptDialog') as dialog:
            dialog.return_value.exec.side_effect = [QDialog.Rejected, QDialog.Accepted]
            dialog.return_value.selected_path = path
            self.assertFalse(ScriptsPage.open_dialog(fake))
            self.assertTrue(ScriptsPage.open_dialog(fake))
        fake.open_path.assert_called_once_with(path)

    def test_open_dialog_type_change_does_not_accept_a_choice(self):
        from macroflow.ui.qt.script_picker import OpenScriptDialog

        item = LibraryItem('script', Path('scripts/event/日常.py'), '日常', 'event')
        dialog = SimpleNamespace(_library=[item], selected_path=None, scripts=Mock(), open_button=Mock(),
                                 chapter_combo=Mock(currentData=Mock(return_value='')),
                                 type_combo=Mock(currentData=Mock(return_value='mainline')))
        OpenScriptDialog._refilter(dialog)
        self.assertEqual(dialog.choices, [])
        dialog.open_button.setEnabled.assert_called_with(False)
        dialog.scripts.setCurrentIndex.assert_called_with(-1)

        dialog.type_combo.currentData.return_value = 'event'
        OpenScriptDialog._refilter(dialog)
        self.assertEqual(dialog.choices, [(item.path, '日常')])
        self.assertIsNone(dialog.selected_path)
        dialog.open_button.setEnabled.assert_called_with(True)
        dialog.scripts.setCurrentIndex.assert_called_with(0)

    def test_new_script_applies_category_before_persistence_and_signals(self):
        seen = []
        fake = SimpleNamespace(settings={}, script_session=None, _discard_pending_recording=Mock(),
                               scriptChanged=Mock())
        fake.save_settings = lambda: seen.append(fake.script_session.script.settings['category'])
        fake.scriptChanged.emit.side_effect = fake.save_settings
        result = AppContext.new_script(fake, script_type='event')
        self.assertIsInstance(result, ScriptSession)
        self.assertEqual(seen, ['event', 'event'])

    def test_new_script_dialog_cancel_does_not_touch_dirty_document(self):
        context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                  recording=SimpleNamespace(running=False), script_session=None,
                                  library=[], settings={}, new_script=Mock())
        page = SimpleNamespace(context=context, banner=Mock(), category_filter=lambda: '',
                               _confirm_discard=Mock(return_value=True))
        with patch('macroflow.ui.qt.pages.scripts.NewScriptDialog') as dialog:
            dialog.return_value.exec.side_effect = [QDialog.Rejected, QDialog.Accepted]
            dialog.return_value.script_type = 'mainline'
            self.assertFalse(ScriptsPage.new_script(page))
            page._confirm_discard.assert_not_called()
            self.assertTrue(ScriptsPage.new_script(page))
        page._confirm_discard.assert_called_once_with()
        context.new_script.assert_called_once_with(script_type='mainline')

    def test_new_script_dialog_defaults_to_the_current_toolbar_filter(self):
        context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                  recording=SimpleNamespace(running=False), script_session=None,
                                  library=[], settings={})
        page = SimpleNamespace(context=context, category_filter=lambda: 'challenge')
        with patch('macroflow.ui.qt.pages.scripts.NewScriptDialog') as dialog:
            dialog.return_value.exec.return_value = QDialog.Rejected
            self.assertFalse(ScriptsPage.new_script(page))
        dialog.assert_called_once_with('challenge', page)
