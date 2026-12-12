"""Compact module navigation checks using models and mocked views."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call

from macroflow.ui.qt.pages.modules import ModulesPage


class ModuleTabsTests(unittest.TestCase):
    def test_switching_tabs_changes_the_active_table_and_filter(self):
        page = SimpleNamespace(tables=Mock(), filters=Mock())
        ModulesPage._show_section(page, 1)
        page.tables.setCurrentIndex.assert_called_once_with(1)
        page.filters.setCurrentIndex.assert_called_once_with(1)
        self.assertIs(ModulesPage._view_for(page), page.tables.currentWidget.return_value)
        self.assertIs(ModulesPage._view_for(page, False), page.tables.currentWidget.return_value)

    def test_selecting_a_module_reveals_its_tab_and_clears_blocking_filters(self):
        for kind, tab in (('recognition', 0), ('action', 1)):
            with self.subTest(kind=kind):
                view, tabs, filters, search, model = (Mock() for _ in range(5))
                page = SimpleNamespace(tabs=tabs, filters=filters, search_edit=search,
                                       model=model, _view_for=Mock(return_value=view),
                                       context=SimpleNamespace(module_objects={'found': {'module_kind': kind}}))
                model.rowCount.return_value = 2
                model.key_at.side_effect = ['other', 'found']
                hidden, visible = Mock(), Mock()
                hidden.isValid.return_value = False
                visible.isValid.return_value = True
                proxy = view.model.return_value
                proxy.mapFromSource.side_effect = [hidden, hidden, visible]

                ModulesPage._select_key(page, 'found')

                tabs.setCurrentIndex.assert_called_once_with(tab)
                search.clear.assert_called_once_with()
                filters.currentWidget.return_value.setCurrentIndex.assert_called_once_with(0)
                self.assertEqual(proxy.mapFromSource.call_args_list, [call(model.index.return_value)] * 3)
                view.setCurrentIndex.assert_called_once_with(visible)
                view.scrollTo.assert_called_once_with(visible)

    def test_open_module_selects_before_opening_the_editor(self):
        page = Mock()
        page.context.module_objects = {'found': {}}
        page._edit_object.return_value = False
        self.assertFalse(ModulesPage.open_key(page, 'missing'))
        self.assertFalse(ModulesPage.open_key(page, 'found'))
        self.assertEqual(page.mock_calls, [call._select_key('found'), call._edit_object('found')])
