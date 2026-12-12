"""Room editor value checks without constructing Qt widgets or dialogs."""
import ast
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from macroflow.execution.ssjj_room_catalog import (
    adventure_difficulty_choices, adventure_difficulty_selection, room_entry,
)
from macroflow.ui.qt import action_editor


class AdventureRoomEditorValuesTests(TestCase):
    def test_actual_editor_restoration_preserves_base_only_and_expert_five(self):
        tree = ast.parse(Path(action_editor.__file__).read_text(encoding='utf-8'))
        dialog_class = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                            and node.name == 'ActionDialog')
        fields = next(node for node in dialog_class.body if isinstance(node, ast.FunctionDef)
                      and node.name == '_add_room_fields')
        update = next(node for node in fields.body if isinstance(node, ast.FunctionDef)
                      and node.name == 'update_options')

        class Combo:
            def __init__(self):
                self.items, self.index = [], -1

            def clear(self):
                self.items, self.index = [], -1

            def addItem(self, label, value):
                self.items.append((label, value))
                if self.index == -1:
                    self.index = 0

            def findData(self, value):
                return next((index for index, (_, data) in enumerate(self.items) if data == value), -1)

            def setCurrentIndex(self, index):
                self.index = index

            def currentData(self):
                return self.items[self.index][1] if self.index >= 0 else None

            def setAccessibleName(self, label):
                pass

        entry = room_entry('adventure', '1')
        for multiple, expected_label, expected_count in ((1, '专家', 14), (101601, '专家5', 13)):
            with self.subTest(multiple=multiple):
                option, destination, channel, password = Combo(), Mock(), Mock(), Mock()
                destination.currentData.side_effect = lambda role=None: entry if role is not None else entry.key
                channel.tabData.return_value = 'adventure'
                password.text.return_value = '132'
                dialog = SimpleNamespace(action={'difficulty': 1016, 'multiple_id': multiple}, widgets={
                    'channel': channel, 'mode': destination, 'difficulty': option, 'room_password': password,
                })
                namespace = {**vars(action_editor), 'self': dialog, 'destination': destination,
                             'channel': channel, 'difficulty': option, 'password': password, 'form': Mock(),
                             'inline_option': Mock(), 'inline_label': Mock(), 'saved_category': 'adventure',
                             'saved_key': entry.key, 'update_status': Mock(), 'QSignalBlocker': lambda _: nullcontext()}
                exec(compile(ast.Module(body=[update], type_ignores=[]), '<actual update_options>', 'exec'), namespace)
                namespace['update_options']()
                self.assertEqual(option.items[option.index][0], expected_label)
                self.assertEqual(len(option.items), expected_count)
                values = action_editor.ActionDialog._room_field_values(dialog)
                self.assertEqual((values['difficulty'], values['multiple_id']), (1016, multiple))

    def test_editor_options_use_shared_labels_and_restore_exact_real_pair(self):
        entry = room_entry('adventure', '1')
        options = action_editor._room_difficulty_options(entry)
        self.assertEqual([label for _, label in options], list(adventure_difficulty_choices('1')))
        self.assertEqual(len(options), 13)
        self.assertNotIn('专家', [label for _, label in options])
        for label in ('普通', '专家1', '专家5', '专家7'):
            pair = adventure_difficulty_selection('1', label)
            restored = next(text for value, text in options if value == pair)
            self.assertEqual(restored, label)
            widgets = {
                'channel': Mock(), 'mode': Mock(), 'difficulty': Mock(), 'room_password': Mock(),
            }
            widgets['channel'].tabData.return_value = 'adventure'
            widgets['mode'].currentData.return_value = entry
            widgets['difficulty'].currentData.return_value = restored
            widgets['room_password'].text.return_value = '132'
            values = action_editor.ActionDialog._room_field_values(SimpleNamespace(widgets=widgets))
            self.assertEqual((values['difficulty'], values['multiple_id']), pair)
            self.assertIs(type(values['difficulty']), int)
            self.assertIs(type(values['multiple_id']), int)

    def test_other_room_transports_keep_original_scalar_choices(self):
        for channel, key in (('competitive', '2:921'), ('challenge', 'zombie_siege'),
                             ('activity', '68:10014'), ('adventure', '66:134001')):
            with self.subTest(channel=channel, key=key):
                entry = room_entry(channel, key)
                self.assertEqual(action_editor._room_difficulty_options(entry), entry.options)
                widgets = {'channel': Mock(), 'mode': Mock(), 'difficulty': Mock(), 'room_password': Mock()}
                widgets['channel'].tabData.return_value = channel
                widgets['mode'].currentData.return_value = entry
                widgets['difficulty'].currentData.return_value = entry.options[0][0]
                widgets['room_password'].text.return_value = '132'
                values = action_editor.ActionDialog._room_field_values(SimpleNamespace(widgets=widgets))
                self.assertEqual(values['difficulty'], entry.options[0][0])
                self.assertNotIn('multiple_id', values)
