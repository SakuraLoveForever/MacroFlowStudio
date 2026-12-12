"""Settings composition and persistence without constructing Qt widgets."""
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from PySide6.QtCore import QMargins, QRect, QSize

from macroflow.ui.qt.pages import settings as module


class _Signal:
    def __init__(self):
        self.callbacks = []

    def connect(self, callback):
        self.callbacks.append(callback)

    def emit(self, value):
        for callback in self.callbacks:
            callback(value)


class SettingsRedesignTests(unittest.TestCase):
    def _composition(self, builder):
        stack = ExitStack()
        self.addCleanup(stack.close)
        rows = stack.enter_context(patch.object(module, '_setting_row', create=True))
        stack.enter_context(patch.object(module, '_settings_card', create=True))
        for name in ('Card', 'QWidget', 'QHBoxLayout', 'FlowLayout', 'QCheckBox',
                     'QLabel', 'QComboBox', 'QSpinBox', 'QTableWidget', 'ToggleSwitch', 'QPlainTextEdit',
                     '_WindowBindingLabel', 'standard_button', 'primary_button', 'ghost_button', 'numeric_field'):
            stack.enter_context(patch.object(module, name))
        stack.enter_context(patch.object(module, 'QApplication'))
        stack.enter_context(patch('macroflow.ui.qt.inspection.WindowFinder'))
        module.QComboBox.return_value.findData.return_value = 0
        page = SimpleNamespace(context=SimpleNamespace(settings={}, save_settings=Mock(),
                              set_game_window_focus=Mock(return_value=False), bound_window=None,
                              toggle_coordinate_recording=Mock()),
                              _check=Mock(), _set=Mock(), alwaysOnTopChanged=Mock(),
                              _set_reduce_motion=Mock(), _test_sound=Mock(), _test_feishu=Mock())
        for name in ('_pick_window', '_bind', '_locate_coordinate', '_read_coordinates',
                     '_configure_script_directories', '_show_script_api', '_configure_hotkeys',
                     '_configure_resolutions', '_fill_execution_resolutions', '_apply_execution_resolution',
                     '_apply_restore_resolution', '_open_coordinate_directory', '_refresh_coordinate_recording',
                     '_open_autoroute_defaults', '_open_navigation_defaults',
                     'toggle_private_desktop', '_launch_private_desktop_program'):
            setattr(page, name, Mock())
        getattr(module.SettingsPage, builder)(page)
        return page, rows

    def test_recording_items_are_individual_rows_and_keep_the_two_tests(self):
        page, rows = self._composition('_build_recording_card')
        self.assertEqual([call.args[0] for call in rows.call_args_list],
                         ['快捷键提示音', '显示录制小窗', '显示执行小窗', '执行小窗靠边隐藏',
                          '始终置顶主窗口', '执行时保持主窗口显示并置顶', '减少动效',
                          '点击关闭按钮时', '执行小窗位置'])
        first = rows.call_args_list[0].args
        self.assertEqual(len(first[2:]), 3)
        self.assertIn(page._feishu_test_button, first)
        page._set.assert_not_called()

    def test_other_six_categories_keep_all_function_entry_points(self):
        expectations = {
            '_build_window_card': ['窗口绑定', '执行时前置窗口', '点击后鼠标移到屏幕左上角', '坐标工具', '窗口信息'],
            '_build_resolution_card': ['样式管理', '执行时切换到', '执行结束恢复'],
            '_build_hotkey_card': ['快捷键脚本'],
            '_build_directories_card': ['脚本目录', '函数说明'],
            '_build_coordinates_card': ['坐标录制', '输出文件夹', '当前文件', '最近记录'],
            '_build_new_defaults_card': ['自动跑图脚本', '寻路步骤'],
            '_build_private_desktop_card': ['切换桌面', '启动程序'],
        }
        for method, titles in expectations.items():
            with self.subTest(method=method):
                _page, rows = self._composition(method)
                self.assertEqual([call.args[0] for call in rows.call_args_list], titles)

    def test_feishu_request_remains_disabled_until_result_and_can_retry(self):
        page = SimpleNamespace(_feishu_test_button=Mock(), _feishu_test_finished=Mock(), notice=Mock())
        page._feishu_test_button.isEnabled.return_value = True
        with patch.object(module, 'send_test_message') as send:
            module.SettingsPage._test_feishu(page)
            page._feishu_test_button.setEnabled.assert_called_once_with(False)
            page._feishu_test_button.setText.assert_called_once_with('发送中…')
            send.call_args.args[0](False, '发送失败')
        page._feishu_test_finished.emit.assert_called_once_with(False, '发送失败')
        module.SettingsPage._on_feishu_test_finished(page, False, '发送失败')
        page._feishu_test_button.setEnabled.assert_called_with(True)
        page.notice.show_message.assert_called_once_with('发送失败', 'error')

    def test_resolution_restore_and_reduce_motion_keep_their_side_effects(self):
        context = SimpleNamespace(settings={}, save_settings=Mock())
        page = SimpleNamespace(context=context)
        page._set = lambda key, value: module.SettingsPage._set(page, key, value)
        module.SettingsPage._apply_restore_resolution(page, False)
        self.assertIs(context.settings['restore_resolution_after_run'], False)
        with patch.object(module, 'QApplication') as application:
            module.SettingsPage._set_reduce_motion(page, True)
        self.assertIs(context.settings['ui_reduce_motion'], True)
        application.instance.return_value.setProperty.assert_called_once_with('ui_reduce_motion', True)
        self.assertEqual(context.save_settings.call_count, 2)

    def test_execution_rows_preserve_failed_focus_setting_rollback(self):
        page, rows = self._composition('_build_execution_card')
        self.assertEqual(len(rows.call_args_list), 8)
        self.assertEqual(rows.call_args_list[-1].args[0], '游戏窗口不抢焦点')
        toggle = rows.call_args_list[-1].args[2]
        callback = toggle.toggled.connect.call_args.args[0]
        toggle.blockSignals.return_value = False
        callback(True)
        page.context.set_game_window_focus.assert_called_once_with(True)
        toggle.setChecked.assert_called_with(False)
        self.assertEqual(toggle.blockSignals.call_args.args, (False,))

    def test_failed_focus_change_restores_visual_state_without_retrying_setting(self):
        from macroflow.input.game_window_focus import GAME_FOCUS_KEY
        from macroflow.ui.qt.widgets.toggle import ToggleSwitch

        class Toggle:
            def __init__(self):
                self.checked = self.blocked = False
                self._position = 0.0
                self._motion, self.update = Mock(), Mock()
                self.toggled = _Signal()
                self.toggled.connect(self._animate_toggle)

            def _animate_toggle(self, checked):
                ToggleSwitch._animate_toggle(self, checked)

            def isChecked(self):
                return self.checked

            def isVisible(self):
                return visible

            def setChecked(self, state):
                if state != self.checked:
                    self.checked = state
                    if not self.blocked:
                        self.toggled.emit(state)

            def blockSignals(self, blocked):
                old, self.blocked = self.blocked, blocked
                return old

            def setAccessibleName(self, _name):
                pass

            def setToolTip(self, _tip):
                pass

        for initial in (False, True):
            for reduced, visible in ((False, True), (True, True), (False, False)):
                with self.subTest(initial=initial, reduced=reduced, visible=visible), ExitStack() as stack:
                    toggle = Toggle()
                    page = SimpleNamespace(context=SimpleNamespace(settings={GAME_FOCUS_KEY: initial},
                                           set_game_window_focus=Mock(return_value=False)),
                                           _check=Mock(), _set=Mock())
                    for name in ('_settings_card', '_setting_row', 'QSpinBox', 'numeric_field'):
                        stack.enter_context(patch.object(module, name))
                    stack.enter_context(patch.object(module, 'ToggleSwitch', return_value=toggle))
                    app = stack.enter_context(patch('macroflow.ui.qt.widgets.toggle.QApplication'))
                    app.instance.return_value.property.return_value = reduced
                    module.SettingsPage._build_execution_card(page)
                    toggle._motion.reset_mock()
                    toggle.setChecked(not initial)
                    self.assertEqual(toggle.isChecked(), initial)
                    page.context.set_game_window_focus.assert_called_once_with(not initial)
                    toggle._motion.stop.assert_called()
                    if visible and not reduced:
                        toggle._motion.setEndValue.assert_called_with(float(initial))
                    else:
                        self.assertEqual(toggle._position, float(initial))
                        toggle._motion.start.assert_not_called()

    def test_categories_split_execution_and_preserve_all_other_pages(self):
        names = ('recording', 'execution', 'window', 'resolution', 'hotkey',
                 'directories', 'coordinates', 'new_defaults', 'private_desktop')
        page = SimpleNamespace(categories=SimpleNamespace(navigation=Mock()), _add_category=Mock())
        page.categories.navigation.count.return_value = 7
        for name in names:
            setattr(page, f'_build_{name}_card', Mock(return_value=name))
        module.SettingsPage._populate_categories(page)
        self.assertEqual([call.args[0] for call in page._add_category.call_args_list],
                         ['录制与显示', '执行行为', '目标窗口', '快捷键', '目录与说明',
                          '坐标记录', '新建默认值', '私有桌面'])
        self.assertEqual(page._add_category.call_args_list[0].args[1:], ('recording',))
        self.assertEqual(page._add_category.call_args_list[1].args[1:], ('execution',))
        module.SettingsPage.open_private_desktop_settings(page)
        page.categories.navigation.setCurrentRow.assert_called_with(7)

    def test_switch_keeps_setting_default_and_persists_only_on_user_change(self):
        toggle = Mock(toggled=_Signal())
        page = SimpleNamespace(context=SimpleNamespace(settings={}, save_settings=Mock()))
        page._set = lambda key, value: module.SettingsPage._set(page, key, value)
        with patch.object(module, 'ToggleSwitch', return_value=toggle), patch.object(module, 'QCheckBox') as old:
            result = module.SettingsPage._check(page, 'activate_target_enabled', '执行时前置窗口', True)
        old.assert_not_called()
        self.assertIs(result, toggle)
        toggle.setChecked.assert_called_once_with(True)
        page.context.save_settings.assert_not_called()
        toggle.toggled.emit(False)
        self.assertEqual(page.context.settings, {'activate_target_enabled': False})
        page.context.save_settings.assert_called_once_with()
        toggle.setAccessibleName.assert_called_once_with('执行时前置窗口')

    def test_shared_row_keeps_help_wrapped_and_uses_scalable_minimum_height(self):
        with ExitStack() as stack:
            for name in ('QWidget', 'QLabel', 'QGridLayout', 'QVBoxLayout', 'FlowLayout'):
                stack.enter_context(patch.object(module, name))
            module.QLabel.side_effect = lambda *_args: Mock()
            control = Mock()
            row = module._setting_row('测试选项', '可换行的帮助文字', control)
            row.setMinimumHeight.assert_called_once_with(48)
            row.setFixedHeight.assert_not_called()
            control.setAccessibleDescription.assert_called_once_with('可换行的帮助文字')
            self.assertEqual(module.FlowLayout.return_value.addWidget.call_args.args, (control,))
            self.assertTrue(module.QGridLayout.return_value.setColumnStretch.called)

    def test_value_rows_use_full_text_column_instead_of_narrow_action_group(self):
        with ExitStack() as stack:
            for name in ('QWidget', 'QLabel', 'QGridLayout', 'QVBoxLayout', 'FlowLayout'):
                stack.enter_context(patch.object(module, name))
            value = Mock()
            module._setting_row('当前文件', '', value=value)
            module.FlowLayout.assert_not_called()
            module.QVBoxLayout.return_value.addWidget.assert_any_call(value)

    def test_existing_control_flow_wraps_at_narrow_width_and_scaled_font_sizes(self):
        from macroflow.ui.qt.widgets.flow import FlowLayout
        for scale in (1, 2):
            items = [Mock() for _ in range(3)]
            for item, width in zip(items, (92 * scale, 92 * scale, 56)):
                item.isEmpty.return_value = False
                item.hasHeightForWidth.return_value = False
                item.sizeHint.return_value = QSize(width, 28 * scale)
                item.minimumSize.return_value = QSize(width, 28 * scale)
            flow = SimpleNamespace(_items=items, spacing=lambda: 8, contentsMargins=lambda: QMargins())
            height = FlowLayout._arrange(flow, QRect(0, 0, 240, 0))
            for item in items:
                rect = item.setGeometry.call_args.args[0]
                self.assertGreaterEqual(rect.x(), 0)
                self.assertLessEqual(rect.right(), 239)
                self.assertLessEqual(rect.bottom(), height - 1)
            self.assertGreater(height, 28 * scale)


if __name__ == '__main__':
    unittest.main()
