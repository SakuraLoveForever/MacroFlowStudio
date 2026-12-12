"""Plugin discovery and callbacks without constructing a Tk window."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.ui.app import plugins_page as ui
from macroflow.ui.dialogs.workflow_plugins import WorkflowPluginPickerDialog


class PluginPageVisibilityTests(unittest.TestCase):
    def page(self):
        page = object.__new__(ui.PluginsPage)
        page.app = SimpleNamespace(
            add_game_server_workflow_step=Mock(), _add_process_absence_plugin=Mock(),
            disconnect_monitor_enabled=False)
        page.plugins = {}
        page.cards = []
        page.grid_body = Mock()
        page.relayout = Mock()
        page.external_status = {}
        return page

    def test_every_workflow_plugin_has_a_card(self):
        choices = []
        picker = object.__new__(WorkflowPluginPickerDialog)
        # Read the actual choices through mocked widgets; no Tk root is created.
        with patch('macroflow.ui.dialogs.workflow_plugins.ModalDialog.__init__'), \
                patch('macroflow.ui.dialogs.workflow_plugins.ttk.Frame'), \
                patch('macroflow.ui.dialogs.workflow_plugins.ttk.Button') as button:
            picker.choose = choices.append
            WorkflowPluginPickerDialog.__init__(picker, Mock())
            for call in button.call_args_list:
                call.kwargs['command']()
        page = self.page()
        page.refresh_cards = Mock()
        with patch.object(ui, 'discover_plugins', return_value=[]), patch.object(ui, 'PluginCard'):
            page.rebuild_cards()
        kinds = {kind for kind, _ in page.entries}
        aliases = {'adventure_rooms': 'adventure'}
        self.assertTrue(choices)
        self.assertTrue({aliases.get(key, key) for key in choices} <= kinds)
        self.assertIn('warehouse', kinds)
        self.assertIn('disconnect', kinds)

    def test_workflow_cards_open_the_existing_configuration_and_insertion(self):
        page = self.page()
        page.refresh_cards = Mock()
        with patch.object(ui, 'discover_plugins', return_value=[]), patch.object(ui, 'PluginCard') as card:
            page.rebuild_cards()
        for title, callback in (
            ('后台选服进入游戏', page.app.add_game_server_workflow_step),
            ('进程缺失重启', page.app._add_process_absence_plugin),
        ):
            call = next(c for c in card.call_args_list if c.args[1] == title)
            call.kwargs['run']()
            callback.assert_called_once_with()

    def test_warehouse_card_opens_existing_dialog(self):
        page = self.page()
        page.refresh_cards = Mock()
        with patch.object(ui, 'discover_plugins', return_value=[]), patch.object(ui, 'PluginCard') as card:
            page.rebuild_cards()
        call = next(c for c in card.call_args_list if c.args[1] == '仓库一键开启')
        with patch('macroflow.ui.app.warehouse_plugin.open_warehouse_plugin') as open_plugin:
            call.kwargs['run']()
        open_plugin.assert_called_once_with(page.app)

    def test_cards_explain_that_workflow_plugins_are_added_to_the_workflow(self):
        page = self.page()
        page.entries = [('game_server', ''), ('process_absence_restart', ''), ('warehouse', '')]
        page.cards = [Mock(), Mock(), Mock()]
        page.refresh_cards()
        for card in page.cards[:2]:
            self.assertIn('工作流', card.update_status.call_args.args[1])
        self.assertIn('点击', page.cards[2].update_status.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
