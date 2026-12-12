"""Secondary-window contracts in isolated, invisible Qt processes."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SecondaryDialogTests(unittest.TestCase):
    def run_qt(self, script):
        environment = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONUTF8='1',
                           PYTHONPATH=os.pathsep.join((str(ROOT / '.deps'), str(ROOT / 'src'))))
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', textwrap.dedent(script)],
                                cwd=ROOT, env=environment, capture_output=True, encoding='utf-8',
                                timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_window_picker_separates_live_windows_and_saved_processes(self):
        self.run_qt('''
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication
            from macroflow.input.wininput import WindowInfo
            from macroflow.ui.qt.screen import WindowPickerDialog
            app = QApplication([])
            current = WindowInfo(7, 'Game', 'GameClass', 'C:/Game/Game.exe')
            with patch('macroflow.ui.qt.screen.enum_windows', return_value=[current]) as windows, \\
                    patch('macroflow.ui.qt.screen.load_process_names', return_value=['game.EXE', 'idle.exe']):
                picker = WindowPickerDialog(allow_saved_processes=True)
                assert [picker.tabs.tabText(i) for i in range(picker.tabs.count())] == ['当前窗口', '已保存进程']
                assert picker.tabs.currentWidget() is picker.table
                assert picker.table.rowCount() == 1
                picker.tabs.setCurrentIndex(1)
                assert picker.tabs.currentWidget() is picker.saved_table
                assert picker.saved_table.rowCount() == 1
                assert picker.choose_button.isEnabled()
                picker._accept()
                assert picker.selected == {'process_name': 'idle.exe'}
                windows.return_value = [current, WindowInfo(8, 'Idle', 'Other', 'C:/Idle/Idle.exe')]
                picker._reload()
                assert picker.saved_table.rowCount() == 0
                assert not picker.choose_button.isEnabled()
                picker.tabs.setCurrentIndex(0)
                assert picker.table.rowCount() == 2
                picker._accept()
                assert picker.selected == {'title': 'Game', 'class_name': 'GameClass',
                                           'process_path': 'C:/Game/Game.exe', 'hwnd': 7}
                live_only = WindowPickerDialog()
                assert live_only.tabs is None
        ''')

    def test_page_navigation_recovers_when_current_page_is_disabled(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QLabel, QScrollArea
            from macroflow.ui.qt.widgets.dialog import DialogPages
            app = QApplication([])
            pages = DialogPages()
            for name in ('前置识别', '成功动作', '超时动作'):
                page = pages.add_page(name)
                page.addWidget(QLabel(name))
            pages.navigation.setCurrentRow(2)
            assert pages.stack.currentIndex() == 2
            pages.set_page_visible(2, False)
            assert pages.navigation.item(2).isHidden()
            assert pages.stack.currentIndex() != 2
            pages.set_page_title(1, '直接执行动作')
            assert pages.navigation.item(1).text() == '直接执行动作'
            pages.set_page_visible(2, True)
            pages.navigation.setCurrentRow(2)
            assert pages.stack.currentIndex() == 2
            assert all(isinstance(pages.stack.widget(index), QScrollArea) for index in range(3))
            assert pages.navigation.maximumWidth() == 124
        ''')

    def test_tall_simple_form_scrolls_without_moving_its_footer(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QScrollArea, QVBoxLayout
            from macroflow.ui.qt.widgets.dialog import fit_dialog
            app = QApplication([])
            dialog = QDialog()
            dialog.setWindowTitle('长表单')
            root = QVBoxLayout(dialog)
            form = QFormLayout()
            for index in range(24):
                form.addRow(str(index), QLineEdit())
            root.addLayout(form)
            buttons = QDialogButtonBox(QDialogButtonBox.Save)
            root.addWidget(buttons)
            fit_dialog(dialog, width=480)
            scroll = dialog.findChild(QScrollArea, 'DialogBody')
            assert scroll is not None
            assert not scroll.isAncestorOf(buttons)
            assert dialog.height() <= dialog.screen().availableGeometry().height() - 80
        ''')

    def test_long_form_fits_screen_with_footer_outside_scroll(self):
        self.run_qt('''
            from PySide6.QtCore import QSize
            from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QWidget, QVBoxLayout
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.widgets.dialog import DialogPages, fit_dialog
            app = QApplication([])
            apply_theme(app)
            original_stylesheet = app.styleSheet()
            main = QWidget()
            dialog = QDialog(main)
            dialog.setWindowTitle('编辑动作')
            root = QVBoxLayout(dialog)
            pages = DialogPages()
            fields = pages.add_page('识别')
            form = QFormLayout()
            edits = []
            for index in range(24):
                edit = QLineEdit('很长的模块和模板路径' * 15)
                edits.append(edit)
                form.addRow('较长的参数标签' + str(index), edit)
            fields.addLayout(form)
            root.addWidget(pages, 1)
            buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
            root.addWidget(buttons)
            fit_dialog(dialog, width=680, height=680)
            root.setGeometry(dialog.rect())
            root.activate()
            available = dialog.screen().availableGeometry().size() - QSize(48, 80)
            assert dialog.width() <= min(680, available.width()), dialog.width()
            assert dialog.height() <= min(680, available.height()), dialog.height()
            assert pages.stack.widget(0).isAncestorOf(edits[-1])
            assert not pages.isAncestorOf(buttons)
            assert form.rowWrapPolicy() == QFormLayout.WrapAllRows
            assert all(edit.minimumWidth() == 0 for edit in edits)
            assert all(edit.height() == 32 for edit in edits)
            assert not main.property('secondary_ui')
            assert app.styleSheet() == original_stylesheet
            assert dialog.property('secondary_ui') is True
        ''')

    def test_module_test_count_dialog_keeps_digits_inside_aligned_field(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QWidget, QDialog, QPushButton
            from PySide6.QtCore import QPoint, QSize, Qt
            from PySide6.QtGui import QResizeEvent
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.pages.modules import ModuleTestCountDialog
            app = QApplication([])
            apply_theme(app)
            dialog = ModuleTestCountDialog()
            dialog.ensurePolished()
            dialog.resize(dialog.sizeHint())
            for widget in [dialog, *dialog.findChildren(QWidget)]:
                if widget.layout():
                    widget.layout().setGeometry(widget.rect())
                app.sendEvent(widget, QResizeEvent(widget.size(), QSize()))
            editor = dialog.count_field.editor
            assert editor.text() == '1'
            assert editor.alignment() & Qt.AlignRight
            assert editor.width() >= editor.fontMetrics().horizontalAdvance('999') + 16
            assert editor.mapTo(dialog, QPoint()).x() >= 16
            assert editor.mapTo(dialog, QPoint()).x() + editor.width() <= dialog.width() - 16
            buttons = dialog.findChildren(QPushButton)
            assert [button.text() for button in buttons] == ['确定', '取消']
            assert buttons[0].width() == buttons[1].width()
            for text in ('0', '1000', 'abc', ''):
                editor.setText(text)
                assert not buttons[0].isEnabled(), text
            editor.setText('999')
            assert buttons[0].isEnabled()
            buttons[0].click()
            assert dialog.result() == QDialog.Accepted
            assert dialog.count() == 999
            cancelled = ModuleTestCountDialog()
            cancelled.reject()
            assert cancelled.result() == QDialog.Rejected
        ''')

    def test_numeric_editor_has_no_step_buttons_and_commits_pending_input(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QSpinBox, QToolButton
            from macroflow.ui.qt.widgets.numeric import CompactNumberField
            app = QApplication([])
            spin = QSpinBox()
            spin.setRange(-20, 100)
            field = CompactNumberField(spin)
            assert not field.findChildren(QToolButton)
            field.editor.setText('47')
            field.commit()
            assert spin.value() == 47
            field.editor.setText('999')
            field.commit()
            assert spin.value() == 100
            assert field.editor.text() == '100'
        ''')

    def test_module_numeric_fields_keep_text_area_and_action_refs_are_human_readable(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QSpinBox
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.ui.qt.models import ModuleTableModel
            app = QApplication([])
            apply_theme(app)
            objects = {
                'module:recognition:images\\\\部分\\\\进行托管.png': {
                    'name': '进行托管', 'category': 'recognition', 'recognize': 'image',
                },
                'module:action:进行托管': {
                    'name': '进行托管', 'module_kind': 'action', 'category': 'switch',
                    'recognition_key': 'module:recognition:images\\\\部分\\\\进行托管.png',
                    'recognition_enabled': True,
                    'before_delay_ms': 1000, 'interval_ms': 3000, 'timeout_ms': 5000,
                    'on_success_actions': [], 'on_timeout_actions': [],
                },
            }
            dialog = ModuleEditorDialog(None, objects['module:action:进行托管'], modules=objects)
            dialog.ensurePolished()
            dialog.layout().activate()
            for spin in dialog.findChildren(QSpinBox):
                assert spin.lineEdit().minimumWidth() >= 20, (spin.value(), spin.lineEdit().minimumWidth())
            model = ModuleTableModel(objects)
            index = model.index(1, 3)
            assert model.data(index) == '进行托管', model.data(index)
            assert 'module:' not in model.data(index)
        ''')

    def test_repeated_fit_keeps_a_tall_form_scrollable(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QScrollArea, QVBoxLayout
            from macroflow.ui.qt.widgets.dialog import fit_dialog
            app = QApplication([])
            dialog = QDialog()
            root = QVBoxLayout(dialog)
            form = QFormLayout()
            for index in range(24):
                form.addRow(str(index), QLineEdit())
            root.addLayout(form)
            buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
            root.addWidget(buttons)
            fit_dialog(dialog, width=480)
            initial_height = dialog.height()
            fit_dialog(dialog, width=480)
            assert dialog.height() <= initial_height
            assert len(dialog.findChildren(QScrollArea, 'DialogBody')) == 1
            assert buttons.button(QDialogButtonBox.Save).text() == '保存'
            assert buttons.button(QDialogButtonBox.Cancel).text() == '取消'
        ''')

    def test_every_action_kind_constructs_without_clipping_embedded_tools(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QScrollArea, QLayout, QWidget
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.action_editor import ActionDialog, FIELDS
            app = QApplication([])
            apply_theme(app)
            for kind, fields in FIELDS.items():
                dialog = ActionDialog(None, {'type': kind})
                assert set(dialog.widgets) == {field[0] for field in fields}, kind
                margins = dialog.layout().contentsMargins()
                for scroll in dialog.findChildren(QScrollArea):
                    body = scroll.widget()
                    body.layout().activate()
                    inner_width = dialog.width() - margins.left() - margins.right() - 2 * scroll.frameWidth()
                    assert body.minimumSizeHint().width() <= inner_width, kind
                for widget in dialog.findChildren(QWidget):
                    if type(widget).__name__ in ('KeySequenceField', 'RouteEditor', 'RowListConditionEditor'):
                        assert widget.minimumSizeHint().width() <= 340, (kind, widget.minimumSizeHint())
        ''')

    def test_combo_without_a_completion_popup_can_be_prepared(self):
        self.run_qt('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QComboBox
            from macroflow.ui.qt.controls import _fit_combo_popup
            app = QApplication([])
            combo = QComboBox()
            combo.addItem('很长的模块名称' * 8)
            combo.completer = Mock(return_value=Mock(popup=Mock(return_value=None)))
            _fit_combo_popup(combo)
            assert combo.view().minimumWidth() >= combo.width()
        ''')

    def test_action_pages_preserve_fields_reference_modes_and_branch_targets(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QToolButton
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.action_editor import ActionDialog, FIELDS
            from macroflow.core.module_schema import new_recognition_module
            app = QApplication([])
            apply_theme(app)
            modules = {'image': new_recognition_module(name='识别', template='test.png')}
            for kind in ('image_match', 'global_detect', 'text_ocr', 'ocr_compare', 'multi_condition_click'):
                dialog = ActionDialog(None, {'type': kind}, module_objects=modules)
                assert set(dialog.widgets) == {field[0] for field in FIELDS[kind]}
                assert dialog.pages.navigation.count() >= 2
                assert dialog.width() <= 680
                assert not any(button.text() in ('+', '−', '-') for button in dialog.findChildren(QToolButton))
                for widget in dialog.widgets.values():
                    assert dialog.pages.isAncestorOf(widget)
                if 'module_ref' in dialog.widgets:
                    dialog.widgets['module_ref'].setChecked(False)
                    assert dialog.widgets['template'].isEnabled()
                    assert not dialog.widgets['module_key'].isEnabled()
                    dialog.widgets['module_ref'].setChecked(True)
                    assert not dialog.widgets['template'].isEnabled()
                    assert dialog.widgets['module_key'].isEnabled()
                if kind in ('image_match', 'text_ocr'):
                    selector = dialog.widgets['on_found']
                    selector.setCurrentIndex(selector.findData('jump'))
                    target = dialog.widgets['found_jump_action_id'].combo
                    target.setCurrentIndex(1)
                    assert not dialog._conditional_rows['found_jump_action_id'].isHidden()
                    selector.setCurrentIndex(selector.findData('continue'))
                    assert dialog._conditional_rows['found_jump_action_id'].isHidden()
                    if 'module_ref' in dialog.widgets:
                        dialog.widgets['module_ref'].setChecked(False)
                    result = dialog._collect()
                    assert result['found_jump_action_id'] == target.currentData()
        ''')

    def test_module_continuous_editor_has_no_detection_deadline(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QLabel
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.core.module_schema import new_recognition_module, new_action_module
            app = QApplication([])
            modules = {'image': new_recognition_module(name='识别', template='test.png', region=[0, 0, 20, 20])}
            dialog = ModuleEditorDialog(None, new_action_module(name='动作', recognition_key='image'), modules=modules)
            assert not any(label.text() == '最长检测' for label in dialog.findChildren(QLabel))
            assert not dialog.hold_check.isChecked()
            assert not dialog.hold_spin.isEnabled()
            assert 'timeout_ms' not in dialog._draft()
            dialog.hold_check.setChecked(True)
            assert dialog.hold_spin.isEnabled()
            dialog.hold_spin.setValue(60)
            draft = dialog._draft()
            dialog.validate(draft, modules)
            assert draft['hold_enabled'] and draft['hold_ms'] == 60000
            restored = ModuleEditorDialog(None, draft, modules=modules)
            assert restored.hold_check.isChecked()
            assert restored.hold_spin.isEnabled() and restored.hold_spin.value() == 60
            restored.hold_check.setChecked(False)
            assert not restored.hold_spin.isEnabled()
            assert not restored._draft()['hold_enabled']
        ''')

    def test_module_pages_cover_all_recognition_types_and_direct_action_switch(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QDialogButtonBox
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.core.module_schema import new_recognition_module, new_action_module
            app = QApplication([])
            apply_theme(app)
            modules = {}
            for mode in ('image', 'text', 'number', 'process'):
                module = new_recognition_module(name=mode, recognize=mode, template='test.png',
                                                expected_text='就绪', process_name='game.exe')
                modules[mode] = module
                dialog = ModuleEditorDialog(None, module)
                assert dialog.width() <= 760
                assert dialog._draft()['recognize'] == mode
                assert dialog.template_host.isHidden() == (mode != 'image')
                assert dialog.expected_edit.isHidden() == (mode != 'text')
                assert dialog.process_edit.isHidden() == (mode != 'process')
            action = new_action_module(name='跳过结算', recognition_key='image',
                                       on_success_actions=[{'type': 'delay', 'ms': 7}],
                                       on_timeout_actions=[{'type': 'delay', 'ms': 9}])
            dialog = ModuleEditorDialog(None, action, modules=modules)
            assert [dialog.pages.tabText(index) for index in range(dialog.pages.count())] == ['成功', '失败']
            assert dialog.save_button.isEnabled()
            result = dialog._draft()
            assert result['hold_enabled'] is False and result['hold_ms'] == 3000
            assert result['on_success_actions'][0]['ms'] == 7
            assert result['on_timeout_actions'][0]['ms'] == 9
            dialog.category_combo.setCurrentIndex(dialog.category_combo.findData('workflow_global'))
            assert dialog._draft()['category'] == 'workflow_global'
            dialog.hold_check.setChecked(True)
            dialog.hold_spin.setValue(4)
            assert dialog._draft()['hold_ms'] == 4000
            assert dialog.width() <= 760
        ''')

    def test_forms_and_managers_share_the_dialog_policy_without_starting_services(self):
        self.run_qt('''
            from types import SimpleNamespace
            from pathlib import Path
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.pages.settings import ScriptDirectoriesDialog, HotkeyBindingDialog, HotkeyScriptsDialog, ResolutionStyleDialog, ResolutionStylesDialog
            from macroflow.ui.qt.pages.scripts import ScriptRangeDialog
            from macroflow.ui.qt.pages.modules import ScriptPickDialog, ModuleReferencesDialog, ImageInventoryDialog
            from macroflow.ui.qt.pages.workflows import WorkflowBatchDialog
            from macroflow.ui.qt.process_names import ProcessLibraryDialog, ForegroundProcessesDialog
            from macroflow.ui.qt.template_regions import TemplateRegionsDialog
            from macroflow.ui.qt.row_diagnostic import RowListDiagnosticDialog
            from macroflow.ui.qt.route_editor import RouteMarkDialog
            from macroflow.ui.qt.trigger_editor import TriggerConditionDialog
            from macroflow.ui.qt.screen import CoordinateFlashDialog, WindowPickerDialog
            app = QApplication([])
            apply_theme(app)
            context = SimpleNamespace(settings={}, module_objects={})
            page = QWidget()
            page.context = context
            with patch('macroflow.ui.qt.screen.enum_windows', return_value=[]), patch(
                'macroflow.ui.qt.screen.get_virtual_screen_rect', return_value={
                    'left': -1920, 'top': -1080, 'width': 3840, 'height': 2160}), patch(
                'macroflow.ui.qt.process_names.running_process_names', return_value=[]), patch(
                'macroflow.ui.qt.process_names.load_process_names', return_value=[]), patch(
                'macroflow.ui.qt.trigger_editor.load_template_regions', return_value={}), patch(
                'macroflow.services.module_library.image_inventory', return_value=[]):
                dialogs = [
                    ScriptDirectoriesDialog(context), HotkeyBindingDialog([], []),
                    HotkeyScriptsDialog([], []), ResolutionStyleDialog(None, None),
                    ResolutionStylesDialog([], None),
                    ScriptRangeDialog('空脚本', []), ScriptPickDialog([], '选择脚本'),
                    ModuleReferencesDialog([], '测试模块', context=context), ImageInventoryDialog(page),
                    WorkflowBatchDialog({}), ProcessLibraryDialog(),
                    ForegroundProcessesDialog(None, ['game.exe']), TemplateRegionsDialog(context),
                    RowListDiagnosticDialog(None, None, None, []), RouteMarkDialog({}),
                    TriggerConditionDialog(None, {}), CoordinateFlashDialog(), WindowPickerDialog(),
                ]
            for dialog in dialogs:
                assert dialog.property('secondary_ui') is True, type(dialog).__name__
                assert dialog.width() <= dialog.screen().availableGeometry().width() - 48
                assert dialog.height() <= dialog.screen().availableGeometry().height() - 80
                assert not hasattr(dialog, 'pages'), type(dialog).__name__
            assert not page.property('secondary_ui')
            flash = next(dialog for dialog in dialogs if isinstance(dialog, CoordinateFlashDialog))
            assert flash.x_spin.minimum() == -1920
            assert flash.y_spin.minimum() == -1080
            picker = next(dialog for dialog in dialogs if isinstance(dialog, WindowPickerDialog))
            assert not picker.choose_button.isEnabled()
            assert not picker.empty_label.isHidden()
        ''')

    def test_workflow_pages_preserve_dynamic_fields_and_plugin_save_parameters(self):
        self.run_qt('''
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog
            from macroflow.ui.qt.pages.plugins import PluginSettingsPanel
            from macroflow.core.workflow_plugins import PROCESS_ABSENCE_RESTART
            from macroflow.core.module_schema import new_recognition_module, new_action_module
            app = QApplication([])
            apply_theme(app)
            config = {'server_id': 1, 'wait_timeout_seconds': 33,
                      'block_until_success': False,
                      'entry_wait_enabled': False, 'entry_wait_seconds': 3,
                      'process_name': 'game.exe', 'duration_ms': 120000}
            with patch('macroflow.ui.qt.workflow_editor.get_plugin_settings', return_value=config), patch(
                'macroflow.ui.qt.pages.plugins.get_plugin_settings', return_value=config):
                for kind in ('script', 'module', 'plugin', 'global_module'):
                    modules = {'r': new_recognition_module(),
                               'a': new_action_module(recognition_key='r'),
                               'g': new_action_module(category='workflow_global', recognition_key='r')}
                    dialog = WorkflowStepDialog({'kind': kind}, module_objects=modules, scripts=[])
                    assert dialog.pages.navigation.count() == 2
                    assert dialog.pages.navigation.item(1).isHidden() == (kind == 'global_module')
                    assert dialog.kind_combo.currentData() == kind
                    assert dialog.step()['kind'] == kind
                    assert dialog.width() <= 640
                page = QWidget()
                page.background_status = lambda kind: '就绪'
                for kind in ('game_server', 'king_scuffle_afk', PROCESS_ABSENCE_RESTART):
                    dialog = PluginSettingsPanel(page, kind)
                    assert dialog.parentWidget() is page and not dialog.isWindow()
                    result = dialog.config()
                    if kind == 'game_server':
                        assert result == {'server_id': dialog.server_combo.currentData()}
                    elif kind == PROCESS_ABSENCE_RESTART:
                        assert result == {'process_name': 'game.exe', 'duration_ms': 120000}
                    else:
                        assert result == {'wait_timeout_seconds': 33, 'block_until_success': False,
                                          'entry_wait_enabled': False, 'entry_wait_seconds': 3}
        ''')

    def test_tool_pages_keep_autosave_and_background_job_lifetimes(self):
        self.run_qt('''
            from types import SimpleNamespace
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QLabel
            from PySide6.QtGui import QCloseEvent
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.rewards_dialog import RewardsWindow
            from macroflow.ui.qt.homeland_dialog import HomelandWindow
            from macroflow.ui.qt.adventure_dialog import AdventureRoomWindow
            from macroflow.ui.qt.widgets import Card
            from macroflow.services.rewards import REWARD_OPTIONS
            app = QApplication([])
            apply_theme(app)
            daily_rewards = {key: {'note': ''} for key in (
                'daily_sign_in', 'daily_artifact_essence', 'mail_attachments')}
            state = dict(selection={key: True for key in REWARD_OPTIONS}, pid=None, reason='',
                         ready=False, warehouse={'ready': False, 'packs': 0}, event_count=0,
                         month_card=None, looping=False, busy=False, cycles=0, messages=[],
                         daily_rewards=daily_rewards)
            rewards = Mock(selection=state['selection'])
            rewards.snapshot.return_value = state
            reward_context = Mock(reward_service=rewards, reward_window=None)
            def save_selection(selection):
                state['selection'] = selection
            reward_context.set_reward_selection.side_effect = save_selection
            reward = RewardsWindow(reward_context)
            assert [reward.tabs.tabText(i) for i in range(reward.tabs.count())] == ['领取内容', '运行状态']
            assert not reward.findChild(QLabel, 'DialogTitle').isHidden()
            assert (reward.width(), reward.height()) == (560, 436)
            assert reward.layout().spacing() >= 10
            assert any(card.title_label.text() == '领取内容' for card in reward.findChildren(Card))
            assert reward.stop_button.objectName() == 'Danger'
            assert len(reward.checks) == 10
            assert list(reward.checks)[-3:] == list(daily_rewards)
            reward_context.reward_window = reward
            first_key = next(iter(REWARD_OPTIONS))
            reward.checks[first_key].setChecked(False)
            assert reward_context.set_reward_selection.call_args.args[0][first_key] is False
            rewards.request_claim.assert_not_called()
            reward.closeEvent(QCloseEvent())
            assert not reward._timer.isActive()
            assert reward_context.reward_window is None
            rewards.stop_loop.assert_not_called()
            homeland = Mock(client=SimpleNamespace(catalog={}))
            from macroflow.services.homeland import HomelandService
            idle_service = HomelandService()
            chest = idle_service.snapshot()['chest']
            idle_service.close()
            homeland.snapshot.return_value = dict(recipes=[], running=False, busy=False,
                ready=False, unknown=False, status='等待同步', next_action_in=None, cycles=0,
                selected_recipe_ids=[], workbench=[], history=[], chest=chest)
            homeland_context = Mock(homeland_service=homeland, settings={}, homeland_window=None)
            workbench = HomelandWindow(homeland_context)
            assert workbench.navigation.count() == 6 and workbench.stack.count() == 4
            homeland_context.homeland_window = workbench
            workbench.closeEvent(QCloseEvent())
            assert not workbench._timer.isActive()
            assert homeland_context.homeland_window is None
            homeland.stop.assert_not_called()
            homeland.request_refresh.assert_called_once_with()
            selection = ([], [], 7, 60, False, 60, 1, False, False, True, 7, True, None)
            context = SimpleNamespace(adventure_plugin=None)
            with patch('macroflow.ui.qt.adventure_dialog.load_selection', return_value=selection), patch(
                'macroflow.ui.qt.adventure_dialog.known_chapter_ids', return_value=[]), patch(
                'macroflow.execution.adventure_rooms.load_catalog', return_value={'chapters': []}), patch(
                'macroflow.ui.qt.adventure_dialog.save_adventure_workflow_config') as save, patch(
                'macroflow.ui.qt.adventure_dialog.current_adventure_config', return_value={'chapters': []}):
                adventure = AdventureRoomWindow(context)
                assert [adventure.tabs.tabText(i) for i in range(adventure.tabs.count())] == ['进房设置', '高级设置', '运行状态']
                assert not hasattr(adventure, 'server')
                assert adventure.stall_seconds.suffix() == adventure.room_rules.stay_minutes_spin.suffix() == ''
                adventure.closeEvent(QCloseEvent())
                save.assert_not_called()
            assert not adventure._timer.isActive()
            for window in (reward, workbench, adventure):
                assert window.property('secondary_ui') is True
                assert window.width() <= (680 if window is reward else 760)
        ''')

    def test_overlay_prompt_and_coordinate_reader_keep_nonactivating_flags(self):
        self.run_qt('''
            from unittest.mock import patch
            from PySide6.QtCore import QRect, Qt
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.screen import _ScreenMask
            from macroflow.ui.qt.inspection import CoordinateReader
            app = QApplication([])
            with patch('macroflow.ui.qt.screen.virtual_geometry', return_value=QRect(0, 0, 600, 300)):
                mask = _ScreenMask('框选目标区域，松开确认' * 4, Qt.CrossCursor)
            box = mask.prompt_rect()
            assert mask.rect().contains(box)
            assert box.width() <= 520
            assert mask.windowFlags() & Qt.WindowDoesNotAcceptFocus
            assert mask.windowFlags() & Qt.FramelessWindowHint
            assert mask.testAttribute(Qt.WA_TranslucentBackground)
            assert not mask.property('secondary_ui')
            mask.reject()
            assert not mask._escape_timer.isActive()
            reader = CoordinateReader()
            assert reader.property('secondary_ui') is True
            assert reader.windowFlags() & Qt.WindowDoesNotAcceptFocus
            assert reader.windowFlags() & Qt.WindowStaysOnTopHint
            assert reader.testAttribute(Qt.WA_ShowWithoutActivating)
            assert not reader.timer.isActive()
            reader.reject()
            assert not reader.capture.active
        ''')
