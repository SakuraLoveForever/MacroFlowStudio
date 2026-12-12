"""Module search, fixed waits, and orderly process exit without visible UI."""
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.dialogs.base import DurationVar
from macroflow.ui.dialogs.module_objects import TemplateRegionManagerDialog
from macroflow.execution.player import MacroPlayer
from macroflow.core.module_schema import new_action_module, new_recognition_module
from tests.helpers.patches import package_patch


class ModuleSearchAndWaitTests(unittest.TestCase):
    def test_keyword_search_preserves_the_selected_category(self):
        manager = TemplateRegionManagerDialog.__new__(TemplateRegionManagerDialog)
        manager.objects = {
            'module:chat': {'name': '聊天', 'category': 'switch'},
            'module:chat-global': {'name': '聊天检查', 'category': 'workflow_global'},
            'module:other': {'name': '领取奖励', 'category': 'switch'},
        }
        manager.search_query = '聊天'
        manager.virtual_trees = {tab: Mock() for tab in ('all', 'switch', 'workflow_global')}
        for tab, expected in (
            ('all', ['module:chat', 'module:chat-global']),
            ('switch', ['module:chat']),
            ('workflow_global', ['module:chat-global']),
        ):
            with self.subTest(tab=tab):
                manager._reload_tree(tab, Mock())
                rows = manager.virtual_trees[tab].set_rows.call_args.args[0]
                self.assertEqual(sorted(row.key for row in rows), sorted(expected))

    def test_duration_defaults_to_seconds_without_changing_stored_time(self):
        value = DurationVar(1500, master=tk.Tcl())
        self.assertEqual(value.unit.get(), 's')
        self.assertEqual(value._raw(), '1.5')
        self.assertEqual(value.get(), '1500')
        value.set('5')
        self.assertEqual(value.get(), '5000')

    def test_module_wait_precedes_first_detection(self):
        player = MacroPlayer()
        events = []
        player._wait = Mock(side_effect=lambda ms: events.append(('wait', ms)))
        obj = new_action_module(name='target', recognition_key='recognition', start_delay_ms=5000)
        recognition = new_recognition_module(name='target image', template='images/target.png',
                                             region=[0, 0, 100, 100])
        with patch('macroflow.execution.player.image.load_module_objects',
                   return_value={'module:target': obj, 'recognition': recognition}) as read, \
             package_patch('player', 'find_template', side_effect=lambda *_a, **_k: events.append(('detect', None))), \
             package_patch('player', 'show_overlay'):
            player._execute_image(dict(module_ref=True, module_key='module:target'), None)
        self.assertEqual(events[:2], [('wait', 5000), ('detect', None)])
        read.assert_called_once_with(key='module:target')
