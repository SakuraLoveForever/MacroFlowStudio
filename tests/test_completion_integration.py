"""Application boundary contracts without starting services or visible windows."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.rewards_dialog import reward_status_text


class CompletionIntegrationTests(unittest.TestCase):
    def test_reward_switch_is_saved_as_boolean(self):
        context = SimpleNamespace(settings={}, save_settings=Mock())
        AppContext._persist_reward_loop(context, True)
        self.assertIs(context.settings['reward_loop_enabled'], True)
        AppContext._persist_reward_loop(context, False)
        self.assertIs(context.settings['reward_loop_enabled'], False)
        self.assertEqual(context.save_settings.call_count, 2)

    def test_nested_module_save_returns_reloaded_mapping(self):
        reloaded = {'r': {'name': 'saved recognition'}}
        context = SimpleNamespace(module_objects={'r': {'name': 'old'}})
        def save():
            self.assertEqual(context.module_objects['r']['name'], 'edited recognition')
            context.module_objects = reloaded
        context.save_modules = save
        result = AppContext.save_edited_modules(context, {'r': {'name': 'edited recognition'}})
        self.assertIs(result, reloaded)

    def test_weekly_only_selection_reports_task_status(self):
        state = dict(pid=1, ready=True, reason='', cycles=0, looping=True,
            selection=dict(warehouse=False, adventure_log=False, month_card=False,
                           activity=False, weekly_tasks=True, weekly_chests=True, ether=False),
            task_note='周任务奖励已确认，周宝箱等待同步')
        text = reward_status_text(state)
        self.assertIn('周任务奖励已确认', text)
        self.assertIn('周宝箱等待同步', text)
