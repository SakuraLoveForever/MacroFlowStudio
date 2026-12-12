"""New interval plugins remain local drafts until explicitly confirmed."""
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.app import plugins_page as ui, plugins_runtime as runtime


class Variable:
    def __init__(self, master=None, value=''):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class IntervalPluginDraftTests(unittest.TestCase):
    def setUp(self):
        self.app = SimpleNamespace(root=Mock(), app_settings={}, _interval_plugins={},
                                   disconnect_monitor_enabled=False, _notify=Mock())

    def form(self):
        stack = self.enterContext(ExitStack())
        for name in ('Frame', 'Label', 'Entry', 'Combobox'):
            stack.enter_context(patch.object(ui.ttk, name))
        self.buttons = stack.enter_context(patch.object(ui.ttk, 'Button'))
        self.checkboxes = stack.enter_context(patch.object(ui.ttk, 'Checkbutton'))
        stack.enter_context(patch.object(ui.tk, 'StringVar', Variable))
        stack.enter_context(patch.object(ui.tk, 'BooleanVar', Variable))
        self.save_state = stack.enter_context(patch('macroflow.ui.save_state.SaveState'))
        return ui.IntervalPluginForm(Mock(), self.app)

    def test_opening_and_closing_new_form_does_not_register_or_save_plugin(self):
        with patch.object(runtime, 'save_app_settings') as save:
            form = self.form()
            self.assertEqual(self.app._interval_plugins, {})
            form.enabled.set(False)
            form.refresh_status()
            self.assertFalse(form.enabled.get())
            self.assertIsNone(self.checkboxes.call_args.kwargs.get('command'))
            form.parent.destroy()
        save.assert_not_called()
        self.assertEqual(self.app._interval_plugins, {})
        confirm = next(c for c in self.buttons.call_args_list if c.kwargs.get('text') == '确定')
        self.assertEqual(confirm.kwargs['command'], form.save)
        self.assertTrue(self.save_state.call_args.kwargs['new'])

    def test_confirmation_creates_one_plugin_and_closes_only_after_save(self):
        form = self.form()
        form.name.set('新定时任务')
        with patch.object(runtime, 'save_app_settings') as save:
            form.save()
        save.assert_called_once()
        self.assertEqual(len(self.app._interval_plugins), 1)
        self.assertIs(form.plugin, next(iter(self.app._interval_plugins.values())))
        self.assertEqual(form.plugin.config['name'], '新定时任务')
        form.parent.destroy.assert_called_once_with()

    def test_invalid_or_failed_confirmation_does_not_create_plugin(self):
        form = self.form()
        form.enabled.set(False)
        with patch.object(runtime, 'save_app_settings', side_effect=OSError('disk error')):
            form.save()
        self.assertEqual(self.app._interval_plugins, {})
        form.parent.destroy.assert_not_called()
        self.assertTrue(form.new)
        self.assertFalse(form.enabled.get())
        form.hours.set('-1')
        with patch.object(runtime, 'save_app_settings') as save:
            form.save()
        save.assert_not_called()
        self.assertEqual(self.app._interval_plugins, {})
        form.parent.destroy.assert_not_called()

    def test_add_button_opens_a_draft_dialog_without_creating_in_advance(self):
        page = object.__new__(ui.PluginsPage)
        page.app = self.app
        page.rebuild_cards = Mock()
        page.edit = Mock()
        with patch.object(ui, 'PluginSettingsDialog') as dialog, \
                patch.object(runtime, 'save_app_settings') as save:
            page.add_plugin()
        save.assert_not_called()
        dialog.assert_called_once_with(self.app.root, self.app)
        dialog.return_value.show.assert_called_once_with()
        page.rebuild_cards.assert_called_once_with()

    def test_new_dialog_has_cancel_instead_of_delete(self):
        dialog = object.__new__(ui.PluginSettingsDialog)
        dialog.destroy = Mock()
        with patch.object(ui.ModalDialog, '__init__'), \
                patch.object(ui, 'IntervalPluginForm'), \
                patch.object(ui.ttk, 'Button') as button:
            ui.PluginSettingsDialog.__init__(dialog, self.app.root, self.app)
        self.assertEqual(button.call_args.kwargs['text'], '取消')
        button.call_args.kwargs['command']()
        dialog.destroy.assert_called_once_with()
        self.assertEqual(self.app._interval_plugins, {})


if __name__ == '__main__':
    unittest.main()
