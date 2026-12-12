"""Blueprint/layout contracts without creating an application or QWidget."""
import ast
from contextlib import ExitStack
from pathlib import Path
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QSize
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QBoxLayout
from macroflow.ui.qt import action_editor, module_editor
from macroflow.ui.qt.module_editor import ModuleEditorDialog
from macroflow.ui.qt.module_branch_editor import ModuleBranchEditor
from macroflow.core import module_schema as schema
from macroflow.ui.qt.theme import PALETTE


class ModuleEditorLayoutTests(unittest.TestCase):
    def test_all_editor_palette_attributes_exist(self):
        source = Path('src/macroflow/ui/qt/module_editor.py').read_text(encoding='utf-8')
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'PALETTE':
                self.assertTrue(hasattr(PALETTE, node.attr), node.attr)

    def test_form_header_is_outside_scrolling_body(self):
        source = Path('src/macroflow/ui/qt/module_editor.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        dialog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ModuleEditorDialog')
        init = next(node for node in dialog.body if isinstance(node, ast.FunctionDef) and node.name == '__init__')
        calls = [ast.unparse(node) for node in ast.walk(init) if isinstance(node, ast.Call)]
        self.assertIn('root.addWidget(self.header_card)', calls)
        self.assertNotIn('body_layout.addLayout(self.form)', calls)
        self.assertIn('root.addWidget(self.scroll, 1)', calls)

    def test_wide_and_compact_layout_reflow_without_rebuilding_controls(self):
        for width, direction in ((920, QBoxLayout.LeftToRight), (700, QBoxLayout.TopToBottom)):
            with self.subTest(width=width):
                pairs = [Mock(), Mock()]
                for pair in pairs:
                    pair.direction.return_value = QBoxLayout.BottomToTop
                owner = SimpleNamespace(scroll=Mock(), editor_pairs=pairs, binding_layout=Mock(),
                                        binding_card=Mock(), binding_details=Mock())
                owner.scroll.viewport.return_value.width.return_value = width
                ModuleEditorDialog._reflow_editor(owner)
                for pair in pairs:
                    pair.setDirection.assert_called_once_with(direction)
                owner.binding_details.setVisible.assert_called_once_with(width >= 840)

    def test_identical_width_mode_does_not_restart_layout(self):
        pair = Mock()
        pair.direction.return_value = QBoxLayout.LeftToRight
        owner = SimpleNamespace(scroll=Mock(), editor_pairs=[pair], binding_layout=Mock(),
                                binding_card=Mock(), binding_details=Mock())
        owner.binding_layout.direction.return_value = QBoxLayout.TopToBottom
        owner.scroll.viewport.return_value.width.return_value = 920
        ModuleEditorDialog._reflow_editor(owner)
        pair.setDirection.assert_not_called()
        owner.binding_layout.setDirection.assert_not_called()

    def test_viewport_resize_after_parent_corrects_stale_compact_layout(self):
        pair, binding = Mock(), Mock()
        pair.direction.return_value = QBoxLayout.LeftToRight
        binding.direction.return_value = QBoxLayout.TopToBottom
        pair.setDirection.side_effect = lambda value: setattr(pair.direction, 'return_value', value)
        binding.setDirection.side_effect = lambda value: setattr(binding.direction, 'return_value', value)
        owner = SimpleNamespace(scroll=Mock(), editor_pairs=[pair], binding_layout=binding,
                                binding_card=Mock(), binding_details=Mock())
        owner._reflow_editor = MethodType(ModuleEditorDialog._reflow_editor, owner)
        viewport = owner.scroll.viewport()
        viewport.width.return_value = 700
        base = Mock()
        base.eventFilter.return_value = False
        with patch.object(module_editor, 'super', return_value=base, create=True):
            # The parent resizes first; its child viewport still has the old width.
            ModuleEditorDialog.resizeEvent(owner, QResizeEvent(QSize(1000, 632), QSize(760, 600)))
            self.assertEqual(pair.direction(), QBoxLayout.TopToBottom)
            for width, direction in ((960, QBoxLayout.LeftToRight), (700, QBoxLayout.TopToBottom),
                                     (839, QBoxLayout.TopToBottom), (840, QBoxLayout.LeftToRight)):
                with self.subTest(width=width):
                    viewport.width.return_value = width
                    event = QResizeEvent(QSize(width, 400), QSize(700, 400))
                    self.assertFalse(ModuleEditorDialog.eventFilter(owner, viewport, event))
                    self.assertEqual(pair.direction(), direction)
                    self.assertEqual(binding.direction(), QBoxLayout.TopToBottom if width >= 840
                                     else QBoxLayout.LeftToRight)
                    owner.binding_card.setMaximumWidth.assert_called_with(260 if width >= 840 else 16777215)
                    owner.binding_details.setVisible.assert_called_with(width >= 840)
            calls = (pair.setDirection.call_count, binding.setDirection.call_count)
            # A second resize caused by relayout must not mutate geometry again.
            ModuleEditorDialog.eventFilter(owner, viewport, QEvent(QEvent.Resize))
            ModuleEditorDialog.eventFilter(owner, viewport, QEvent(QEvent.Paint))
            ModuleEditorDialog.eventFilter(owner, object(), QEvent(QEvent.Resize))
            self.assertEqual(calls, (pair.setDirection.call_count, binding.setDirection.call_count))
        self.assertEqual(base.resizeEvent.call_count, 1)
        self.assertEqual(base.eventFilter.call_count, 7)

    def test_reentrant_viewport_resize_stops_after_layout_direction_matches(self):
        pair, binding = Mock(), Mock()
        pair.direction.return_value = QBoxLayout.TopToBottom
        binding.direction.return_value = QBoxLayout.LeftToRight
        owner = SimpleNamespace(scroll=Mock(), editor_pairs=[pair], binding_layout=binding,
                                binding_card=Mock(), binding_details=Mock())
        owner._reflow_editor = MethodType(ModuleEditorDialog._reflow_editor, owner)
        viewport = owner.scroll.viewport()
        viewport.width.return_value = 960
        event = QResizeEvent(QSize(960, 400), QSize(700, 400))

        def change_direction(layout, value):
            layout.direction.return_value = value
            ModuleEditorDialog.eventFilter(owner, viewport, event)

        pair.setDirection.side_effect = lambda value: change_direction(pair, value)
        binding.setDirection.side_effect = lambda value: change_direction(binding, value)
        with patch.object(module_editor, 'super', return_value=Mock(), create=True):
            ModuleEditorDialog.eventFilter(owner, viewport, event)
        pair.setDirection.assert_called_once_with(QBoxLayout.LeftToRight)
        binding.setDirection.assert_called_once_with(QBoxLayout.TopToBottom)
        owner.binding_card.setMaximumWidth.assert_called_once_with(260)
        owner.binding_details.setVisible.assert_called_once_with(True)

    def test_scroll_viewport_registers_editor_filter(self):
        tree = ast.parse(Path('src/macroflow/ui/qt/module_editor.py').read_text(encoding='utf-8'))
        dialog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ModuleEditorDialog')
        init = next(node for node in dialog.body if isinstance(node, ast.FunctionDef) and node.name == '__init__')
        calls = [ast.unparse(node) for node in ast.walk(init) if isinstance(node, ast.Call)]
        self.assertIn('self.scroll.viewport().installEventFilter(self)', calls)

    def test_shared_add_action_button_is_visible_and_keeps_callback(self):
        for bound in (False, True):
            with self.subTest(bound_actions=bound), ExitStack() as stack:
                stack.enter_context(patch.object(action_editor, 'super', return_value=Mock(), create=True))
                for name in ('ActionTableModel', 'ReorderTableView', 'QVBoxLayout', 'QHBoxLayout',
                             'FlowLayout', 'standard_button', 'ghost_button'):
                    stack.enter_context(patch.object(action_editor, name))
                primary = stack.enter_context(patch.object(action_editor, 'primary_button'))
                owner = SimpleNamespace(_drop_rows=Mock(), edit_selected=Mock(), _move=Mock(),
                                        remove_selected=Mock(), show_add_dialog=Mock())
                action_editor.ActionListEditor.__init__(owner, '', bound_actions=bound)
                self.assertEqual(primary.call_args.args[0], '添加动作')
                primary.return_value.setFixedWidth.assert_not_called()
                primary.return_value.setToolTip.assert_called_once_with('添加动作')
                primary.return_value.setAccessibleName.assert_called_once_with('添加动作')
                primary.call_args.args[1]()
                owner.show_add_dialog.assert_called_once_with()

    def test_recognition_has_no_inline_image_or_reserved_preview_pane(self):
        source = Path('src/macroflow/ui/qt/module_editor.py').read_text(encoding='utf-8')
        self.assertNotIn('QPixmap', source)
        self.assertNotIn('template_preview', source)
        self.assertNotIn('preview_metrics', source)

    def test_template_path_change_only_refreshes_availability(self):
        for value, enabled in (('', False), ('images/chosen.png', True)):
            owner = SimpleNamespace(template_edit=Mock(), recognition_preview_button=Mock(),
                                    _sync_readiness=Mock())
            owner.template_edit.text.return_value = value
            with patch('macroflow.ui.qt.image_preview.open_template_image') as preview:
                ModuleEditorDialog._template_changed(owner)
            preview.assert_not_called()
            owner.recognition_preview_button.setEnabled.assert_called_once_with(enabled)
            owner._sync_readiness.assert_called_once_with()

    def test_workspace_switch_keeps_scroll_and_does_not_rebuild(self):
        owner = SimpleNamespace(scroll=Mock(), workspace_pages=Mock())
        owner.scroll.verticalScrollBar.return_value.value.return_value = 87
        with patch('macroflow.ui.qt.module_editor.QTimer.singleShot') as defer:
            ModuleEditorDialog._show_workspace(owner, 1)
        owner.workspace_pages.setCurrentIndex.assert_called_once_with(1)
        owner.scroll.verticalScrollBar.return_value.setValue.assert_called_once_with(87)
        defer.call_args.args[-1]()
        self.assertEqual(owner.scroll.verticalScrollBar.return_value.setValue.call_count, 2)

    def test_reselecting_same_binding_does_not_replace_custom_name(self):
        owner = SimpleNamespace(module_kind='action', modules={'r': {'module_kind': 'recognition', 'name': '模板'}},
                                recognition_combo=Mock(), name_edit=Mock(), _sync_visibility=Mock(),
                                _selected_recognition_key='r')
        owner.recognition_combo.currentData.return_value = 'r'
        ModuleEditorDialog._recognition_selected(owner)
        owner.name_edit.setText.assert_not_called()

    def test_rule_builder_has_one_card_and_no_image_decode_or_popup(self):
        owner = SimpleNamespace(object={}, name_edit=Mock(), _card=Mock(return_value=(Mock(), Mock())),
                                _form=Mock(return_value=Mock()), _row=Mock(), _browse_template=Mock(),
                                _capture_template=Mock(), _preview_template=Mock(), _template_changed=Mock(),
                                _sync_readiness=Mock(), _sync_visibility=Mock())
        names = ('QComboBox', 'QTabBar', 'QLineEdit', 'QWidget', 'QVBoxLayout', 'QHBoxLayout',
                 'QLabel', 'RegionEdit', 'ProcessNameField', '_spin', 'numeric_field', 'standard_button')
        with ExitStack() as stack:
            for name in names:
                factory = stack.enter_context(patch('macroflow.ui.qt.module_editor.' + name))
                def create(*_args, **_kwargs):
                    widget = Mock()
                    widget.findData.return_value = 0
                    return widget
                factory.side_effect = create
            decode = stack.enter_context(patch('macroflow.ui.qt.image_preview.QImage'))
            popup = stack.enter_context(patch('macroflow.ui.qt.image_preview.open_template_image'))
            ModuleEditorDialog._build_recognition_body(owner)
        owner._card.assert_called_once_with('识别规则')
        decode.assert_not_called()
        popup.assert_not_called()
        owner.template_edit.textChanged.connect.assert_called_once_with(owner._template_changed)
        owner.recognition_preview_button.setAutoDefault.assert_called_once_with(False)
        owner.recognize_tabs.setDrawBase.assert_called_once_with(False)

    def test_action_builder_has_separate_stable_branch_and_detection_pages(self):
        owner = SimpleNamespace(object={}, modules={}, editor_pairs=[], _card=Mock(), _form=Mock(return_value=Mock()),
            _row=Mock(), _edit_recognition=Mock(), _preview_template=Mock(), _show_workspace=Mock(),
            _show_branch=Mock(), _branch_changed=Mock(), _recognition_selected=Mock(), _sync_visibility=Mock())
        names = ('QWidget', 'QFrame', 'QVBoxLayout', 'QHBoxLayout', 'QGridLayout', 'QComboBox', 'QTabBar',
                 'QLabel', 'QCheckBox', 'QStackedWidget', '_spin', 'numeric_field', 'standard_button',
                 'separator', 'section_title', 'ModuleBranchEditor')
        real_box = QBoxLayout
        with ExitStack() as stack:
            box = stack.enter_context(patch('macroflow.ui.qt.module_editor.QBoxLayout'))
            box.LeftToRight, box.TopToBottom = real_box.LeftToRight, real_box.TopToBottom
            for name in names:
                factory = stack.enter_context(patch('macroflow.ui.qt.module_editor.' + name))
                def create(*_args, **_kwargs):
                    widget = Mock()
                    widget.findData.return_value = 0
                    widget.summary.return_value = '不执行'
                    return widget
                factory.side_effect = create
            ModuleEditorDialog._build_action_body(owner)
        self.assertEqual(owner.workspace_pages.addWidget.call_count, 2)
        self.assertEqual(owner.branch_pages.addWidget.call_args_list,
                         [unittest.mock.call(owner.success_editor), unittest.mock.call(owner.timeout_editor)])
        owner.workspace_tabs.currentChanged.connect.assert_called_once_with(owner._show_workspace)
        owner.recognition_combo.activated.connect.assert_called_once_with(owner._recognition_selected)
        owner.recognition_combo.currentIndexChanged.connect.assert_called_once_with(owner._sync_visibility)
        self.assertEqual(owner.editor_pairs, [box.return_value])
        for tabs in (owner.workspace_tabs, owner.pages):
            tabs.setDrawBase.assert_called_once_with(False)
        owner.pages.setFixedWidth.assert_not_called()
        owner.pages.setSizePolicy.assert_called_once_with(module_editor.QSizePolicy.Expanding,
                                                        module_editor.QSizePolicy.Preferred)
        owner.pages.setFocusPolicy.assert_called_once_with(module_editor.Qt.StrongFocus)
        self.assertEqual(owner.pages.addTab.call_args_list, [unittest.mock.call('识别成功 · 不执行'),
                                                          unittest.mock.call('识别失败 · 不执行')])
        owner.pages.currentChanged.connect.assert_called_once_with(owner._show_branch)
        owner.branch_modes.setMaximumWidth.assert_not_called()

    def recognition_owner(self, mode='image', *, template='chosen.png', busy=False):
        draft = schema.new_recognition_module(name='规则', recognize=mode, template=template,
                                              region=[1, 2, 50, 40], process_name='game.exe')
        owner = SimpleNamespace(module_kind='recognition', _special=False, _test_busy=busy, _test_status='未测试',
            _current_recognize=lambda: mode, _draft=lambda: draft, modules={},
            validate=ModuleEditorDialog.validate, template_edit=Mock(), recognition_preview_button=Mock(),
            sample_test=Mock(), desktop_test=Mock(), save_button=Mock(), name_edit=Mock(), test_hint=Mock())
        owner.template_edit.text.return_value = template
        return owner

    def test_mode_readiness_preserves_busy_and_invalid_field_states(self):
        for mode in ('image', 'text', 'number', 'process'):
            for busy in (False, True):
                with self.subTest(mode=mode, busy=busy):
                    owner = self.recognition_owner(mode, busy=busy)
                    ModuleEditorDialog._sync_readiness(owner)
                    owner.desktop_test.setEnabled.assert_called_once_with(not busy)
                    owner.sample_test.setEnabled.assert_called_once_with(not busy)
                    owner.recognition_preview_button.setEnabled.assert_called_once_with(mode == 'image')
        owner = self.recognition_owner(template='')
        ModuleEditorDialog._sync_readiness(owner)
        owner.desktop_test.setEnabled.assert_called_once_with(False)
        owner.save_button.setEnabled.assert_called_once_with(False)
        owner = self.recognition_owner('text')
        owner._draft = lambda: schema.new_recognition_module(name='规则', recognize='text', region=[])
        ModuleEditorDialog._sync_readiness(owner)
        owner.desktop_test.setEnabled.assert_called_once_with(False)
        owner.save_button.setEnabled.assert_called_once_with(False)

    def test_completing_sample_rechecks_current_empty_template(self):
        owner = self.recognition_owner(template='', busy=True)
        owner.sample_progress = Mock()
        owner._sync_visibility = lambda: ModuleEditorDialog._sync_readiness(owner)
        owner._set_test_busy = MethodType(ModuleEditorDialog._set_test_busy, owner)
        ModuleEditorDialog._reset_sample(owner)
        self.assertFalse(owner._test_busy)
        self.assertEqual(owner.desktop_test.setEnabled.call_args.args, (False,))
        self.assertEqual(owner.sample_test.setEnabled.call_args.args, (False,))
        owner.sample_progress.hide.assert_called_once_with()

    def test_test_results_keep_distinct_persistent_feedback(self):
        for result, error, status in (((True, '命中'), None, '通过'), ((False, '未发现'), None, '未命中'),
                                      (None, ValueError('无法读取模板'), '错误')):
            owner = SimpleNamespace(_set_test_busy=Mock(), banner=Mock())
            ModuleEditorDialog._show_test_result(owner, result, error)
            self.assertEqual(owner._test_status, status)
            owner._set_test_busy.assert_called_once_with(False)
        owner = SimpleNamespace(_set_test_busy=Mock(), banner=Mock())
        ModuleEditorDialog._cancel_test(owner)
        self.assertEqual(owner._test_status, '停止')

    def test_inactive_branch_summary_refresh_does_not_touch_scroll(self):
        editor = Mock()
        editor.summary.return_value = '不执行'
        editor.isHidden.return_value = True
        owner = SimpleNamespace(success_editor=Mock(), pages=Mock(), action_body=Mock(), scroll=Mock())
        owner.action_body.isHidden.return_value = False
        ModuleEditorDialog._branch_changed(owner, editor)
        owner.pages.setTabText.assert_called_once_with(1, '识别失败 · 不执行')
        owner.scroll.verticalScrollBar.assert_not_called()

    def test_complex_table_can_use_full_workspace_height(self):
        owner = SimpleNamespace(complex=Mock(), _mode=1, contentChanged=Mock())
        view = owner.complex.view
        owner.complex.model.rowCount.return_value = 20
        view.horizontalHeader.return_value.sizeHint.return_value.height.return_value = 30
        view.verticalHeader.return_value.defaultSectionSize.return_value = 28
        view.frameWidth.return_value = 1
        view.minimumHeight.return_value = 120
        ModuleBranchEditor._fit_action_table(owner)
        view.setMinimumHeight.assert_called_once_with(200)
        view.setFixedHeight.assert_not_called()

    def test_recognition_drafts_keep_all_modes_and_parameter_values(self):
        for mode in ('image', 'text', 'number', 'process'):
            owner = SimpleNamespace(_special=False, module_kind='recognition', name_edit=Mock(),
                enabled_check=Mock(), _current_recognize=lambda: mode, template_edit=Mock(), region_edit=Mock(),
                threshold_spin=Mock(), expected_edit=Mock(), match_combo=Mock(), process_edit=Mock())
            owner.name_edit.text.return_value = '规则'
            owner.enabled_check.isChecked.return_value = False
            owner.template_edit.text.return_value = 'images/template.png'
            owner.region_edit.value.return_value = [7, 8, 90, 100]
            owner.threshold_spin.value.return_value = 91
            owner.expected_edit.text.return_value = '成功'
            owner.match_combo.currentData.return_value = 'equals'
            owner.process_edit.value.return_value = 'game.exe'
            draft = ModuleEditorDialog._draft(owner)
            self.assertEqual(draft['recognize'], mode)
            self.assertEqual(draft['region'], [7, 8, 90, 100])
            self.assertEqual(draft['threshold'], .91)
            self.assertEqual(draft['template'], 'images/template.png')
            self.assertEqual(draft['expected_text'], '成功')
            self.assertEqual(draft['match_mode'], 'equals')
            self.assertEqual(draft['process_name'], 'game.exe')
            self.assertFalse(draft['enabled'])


if __name__ == '__main__':
    unittest.main()
