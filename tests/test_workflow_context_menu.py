"""Grouped workflow menu contracts with fake views and menus only."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.qt.pages.workflows import WorkflowsPage


class WorkflowContextMenuTests(unittest.TestCase):
    def page(self, steps, selected, *, python=False, clicked=0):
        view = Mock()
        view.indexAt.return_value.isValid.return_value = clicked is not None
        view.selectionModel.return_value.isSelected.return_value = True
        proxy = Mock()
        proxy.mapToSource.return_value.row.return_value = clicked
        return SimpleNamespace(
            session=SimpleNamespace(is_python_source=python, steps=steps,
                                    workflow=SimpleNamespace(steps=steps)),
            view=view, steps_proxy=proxy, context=Mock(), banner=Mock(), window=Mock(),
            _can_edit=lambda: True, _selected_rows=lambda: selected,
            _selected_row=lambda: selected[0] if selected else None,
            _run_from=Mock(), _run_single_step=Mock(), _run_segment=Mock(),
            _batch_settings=Mock(), _batch_timeout=Mock(), _move_to_row=Mock(),
            _edit_referenced_module=Mock())

    def invoke(self, page):
        root = Mock()
        groups = {label: Mock() for label in ('打开', '运行', '编辑')}
        root.addMenu.side_effect = groups.__getitem__
        with patch('macroflow.ui.qt.pages.workflows.QMenu', return_value=root) as constructor:
            WorkflowsPage._step_context_menu(page, object())
        return constructor, root, groups

    def actions(self, menu):
        return dict(call.args for call in menu.addAction.call_args_list)

    def test_script_menu_callbacks_keep_clicked_row_and_selected_range(self):
        steps = [{'script': 'a.py'}, {'script': 'b.py'}]
        page = self.page(steps, [0, 1], clicked=1)
        _, root, groups = self.invoke(page)
        self.assertEqual(list(self.actions(groups['运行'])), ['从此行开始', '仅此步骤', '循环选中'])
        for callback in self.actions(groups['运行']).values():
            callback()
        page._run_from.assert_called_once_with(row=1)
        page._run_single_step.assert_called_once_with(1, steps[1])
        page._run_segment.assert_called_once_with()
        self.assertEqual(list(self.actions(groups['编辑'])), ['脚本属性', '统一设置', '设置超时', '移到行'])
        for callback in self.actions(groups['编辑']).values():
            callback()
        page._batch_settings.assert_called_once_with()
        page._batch_timeout.assert_called_once_with()
        page._move_to_row.assert_called_once_with()
        self.assertEqual(page._selected_rows(), [0, 1])
        page.view.setCurrentIndex.assert_not_called()
        root.addAction.assert_not_called()

    def test_plugin_only_disables_timeout_and_module_has_only_its_properties(self):
        for step, expected in (
            ({'kind': 'plugin', 'plugin': 'adventure_rooms'}, ['统一设置', '设置超时', '移到行']),
            ({'kind': 'module', 'config': {'module_key': 'module'}},
             ['模块属性', '统一设置', '设置超时', '移到行']),
        ):
            with self.subTest(kind=step['kind']):
                page = self.page([step], [0])
                _, root, groups = self.invoke(page)
                self.assertEqual([call.args[0] for call in root.addMenu.call_args_list], ['运行', '编辑'])
                self.assertEqual(list(self.actions(groups['运行'])), ['从此行开始', '循环选中'])
                self.assertEqual(list(self.actions(groups['编辑'])), expected)
                groups['编辑'].addAction.return_value.setEnabled.assert_called_once_with(step['kind'] == 'module')
                if step['kind'] == 'module':
                    self.actions(groups['编辑'])['模块属性']()
                    page._edit_referenced_module.assert_called_once_with(step)

    def test_python_menu_keeps_only_supported_run_and_rejects_invalid_rows(self):
        page = self.page([], [], python=True)
        _, root, groups = self.invoke(page)
        self.assertEqual([call.args[0] for call in root.addMenu.call_args_list], ['运行'])
        self.assertEqual(list(self.actions(groups['运行'])), ['从此行开始'])
        self.actions(groups['运行'])['从此行开始']()
        page._run_from.assert_called_once_with(row=0)
        for session, can_edit, valid in ((None, True, True), (page.session, False, True),
                                         (page.session, True, False)):
            page.session = session
            page._can_edit = lambda: can_edit
            page.view.indexAt.return_value.isValid.return_value = valid
            constructor, _, _ = self.invoke(page)
            constructor.assert_not_called()


if __name__ == '__main__':
    unittest.main()
