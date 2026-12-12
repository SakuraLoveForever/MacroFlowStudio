"""Native confirmation, toggle and recognition-owner contracts without QWidget construction."""
from __future__ import annotations

import ast
from contextlib import ExitStack
import importlib
import importlib.util
import inspect
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QCheckBox, QDialog

from macroflow.ui.qt import app as shell, module_editor, module_recognition
from macroflow.ui.qt.pages import logs, settings
from macroflow.ui.qt.widgets import dialog


def event(kind):
    return SimpleNamespace(type=lambda: kind)


class NativeDialogTests(unittest.TestCase):
    def overlay(self):
        self.assertTrue(hasattr(dialog, '_ConfirmationDialog'), 'native confirmation overlay is missing')
        return dialog._ConfirmationDialog

    def toggle(self):
        name = 'macroflow.ui.qt.widgets.toggle'
        self.assertIsNotNone(importlib.util.find_spec(name), 'native ToggleSwitch is missing')
        return importlib.import_module(name)

    def test_confirmation_cancel_enter_escape_never_stops_or_clears(self):
        # A truthiness check would mistake any non-Accepted result for consent.
        self.overlay()
        for result in (QDialog.Rejected, 2):
            with self.subTest(result=result):
                confirmation = Mock()
                confirmation.exec.return_value = result
                owner = SimpleNamespace(stop_all=Mock())
                with patch.object(shell, 'confirmation_dialog', return_value=confirmation) as factory:
                    shell.MainWindow._confirm_stop(owner)
                owner.stop_all.assert_not_called()
                factory.assert_called_once_with(owner, '停止本次执行？', '已产生的运行记录仍可在日志中查看。', confirm_text='停止执行')
                confirmation.deleteLater.assert_called_once_with()
                page = self.log_page()
                before = list(page._history['events'])
                with patch.object(logs, 'confirmation_dialog', return_value=confirmation):
                    logs.LogsPage._clear(page)
                self.assertEqual(page._history['events'], before)
                self.assertEqual(page._pending, ['pending'])
                page.model.replace.assert_not_called()
                page._flush_timer.stop.assert_not_called()

    @staticmethod
    def log_page():
        return SimpleNamespace(model=SimpleNamespace(entries=['row'], replace=Mock()),
            _pending=['pending'], _history={'events': ['kept'], 'trace': ['trace']},
            _unread_count=2, _flush_timer=Mock(), _sync_count=Mock(), table=Mock(),
            autoscroll=SimpleNamespace(isChecked=lambda: False), _resume_scroll=Mock(),
            window=Mock(return_value=Mock()), context=SimpleNamespace(log_lines=['disk history']))

    def test_confirmation_accept_calls_original_action_once(self):
        self.overlay()
        confirmation = Mock()
        confirmation.exec.return_value = QDialog.Accepted
        owner = SimpleNamespace(stop_all=Mock())
        with patch.object(shell, 'confirmation_dialog', return_value=confirmation):
            shell.MainWindow._confirm_stop(owner)
        owner.stop_all.assert_called_once_with()
        page = self.log_page()
        with patch.object(logs, 'confirmation_dialog', return_value=confirmation) as factory:
            logs.LogsPage._clear(page)
        factory.assert_called_once_with(page.window(), '清空运行日志？',
            '将清空当前窗口显示的日志，磁盘上的完整日志仍可查看。', confirm_text='清空')
        self.assertEqual(page._history, {'events': [], 'trace': []})
        self.assertEqual(page._pending, [])
        self.assertEqual(page.context.log_lines, ['disk history'])
        self.assertEqual(page._unread_count, 0)
        page.model.replace.assert_called_once_with([])
        page._flush_timer.stop.assert_called_once_with()
        page.table.scrollToTop.assert_called_once_with()
        page._resume_scroll.assert_called_once_with(False)

    def test_overlay_factory_preserves_mask_panel_footer_and_cancel_default(self):
        overlay = self.overlay()
        owner, parent, panel, footer, mask, title, body, confirm, cancel = [Mock() for _ in range(9)]
        owner._place = Mock()
        owner._restore_focus = Mock()
        panel.sizeHint.return_value = QSize(440, 186)
        with ExitStack() as stack:
            base_init = Mock()
            stack.enter_context(patch.object(dialog, 'super', return_value=SimpleNamespace(__init__=base_init), create=True))
            stack.enter_context(patch.object(dialog, 'QApplication'))
            stack.enter_context(patch.object(dialog, 'QFrame', side_effect=[panel, footer]))
            stack.enter_context(patch.object(dialog, 'QWidget', return_value=mask))
            stack.enter_context(patch.object(dialog, 'QLabel', return_value=title))
            stack.enter_context(patch.object(dialog, '_ConfirmationText', return_value=body))
            column, content, row, outer = [Mock() for _ in range(4)]
            stack.enter_context(patch.object(dialog, 'QVBoxLayout', side_effect=[column, content, outer]))
            stack.enter_context(patch.object(dialog, 'QHBoxLayout', return_value=row))
            stack.enter_context(patch.object(dialog, 'QPushButton', return_value=cancel))
            factory = stack.enter_context(patch.object(dialog, 'migrated_button', return_value=confirm))
            shadow = stack.enter_context(patch.object(dialog, 'QGraphicsDropShadowEffect')).return_value
            stack.enter_context(patch.object(dialog, 'QGraphicsOpacityEffect'))
            stack.enter_context(patch.object(dialog, 'QPropertyAnimation'))
            overlay.__init__(owner, parent, '停止本次执行？', '已产生的运行记录仍可在日志中查看。', confirm_text='停止执行')
        base_init.assert_called_once_with(parent)
        owner.setWindowFlags.assert_called_once_with(Qt.FramelessWindowHint)
        self.assertEqual(owner.setWindowFlags.call_args.args[0] & Qt.WindowType_Mask, Qt.Widget)
        # The original non-null parent plus Widget type is an embedded mask:
        # Qt owns parent-relative clipping/stacking/visibility, not a new window.
        owner.setWindowModality.assert_not_called()
        owner.setAttribute.assert_any_call(Qt.WA_TranslucentBackground)
        self.assertIn('rgba(0, 0, 0, 76)', mask.setStyleSheet.call_args.args[0])
        shadow.setBlurRadius.assert_called_once_with(60)
        shadow.setOffset.assert_called_once_with(0, 10)
        shadow.setColor.assert_called_once_with(QColor(0, 0, 0, 50))
        footer.setFixedHeight.assert_called_once_with(81)
        content.setContentsMargins.assert_called_once_with(24, 24, 24, 24)
        content.setSpacing.assert_called_once_with(12)
        row.setContentsMargins.assert_called_once_with(24, 24, 24, 24)
        row.setSpacing.assert_called_once_with(12)
        self.assertEqual([call.args[0] for call in row.addWidget.call_args_list], [confirm, cancel])
        self.assertEqual([call.args[1] for call in row.addWidget.call_args_list], [1, 1])
        factory.assert_called_once_with('停止执行', owner.accept, footer, primary=True)
        confirm.setAutoDefault.assert_called_once_with(False)
        confirm.setDefault.assert_called_once_with(False)
        cancel.setDefault.assert_called_once_with(True)
        cancel.clicked.connect.assert_called_once_with(owner.reject)
        owner.finished.connect.assert_called_once_with(owner._restore_focus)
        parent.installEventFilter.assert_called_once_with(owner)
        # Content-driven native sizing, not the 660x144 review-board rectangle.
        panel.setFixedSize.assert_called_once_with(QSize(440, 186))
        self.assertIn('font-size: 20px', dialog._CONFIRMATION_STYLE)
        self.assertIn('font-size: 14px', dialog._CONFIRMATION_STYLE)
        self.assertIn('rgb(43, 43, 43)', dialog._CONFIRMATION_STYLE)
        self.assertIn('rgb(32, 32, 32)', dialog._CONFIRMATION_STYLE)
        self.assertIn('rgb(45, 45, 45)', dialog._CONFIRM_CANCEL_STYLE)
        self.assertIn('rgba(255, 255, 255, 0.63)', dialog._CONFIRM_CANCEL_STYLE)

    def test_drawer_close_uses_approved_icon_without_changing_native_button_surface(self):
        self.assertTrue(hasattr(dialog, '_DrawerCloseButton'), 'native drawer close icon painter is missing')
        close = Mock()
        close.width.return_value = close.height.return_value = 28
        close.iconSize.return_value = QSize(16, 16)
        painter = Mock()
        with patch.object(dialog, 'super', return_value=Mock(), create=True), \
                patch.object(dialog, 'QPainter', return_value=painter), \
                patch.object(dialog, 'tabler_icon', return_value=QIcon()) as icon, \
                patch.object(dialog, 'paint_tinted_icon') as tint:
            dialog._DrawerCloseButton.paintEvent(close, Mock())
        icon.assert_called_once_with('x')
        self.assertEqual(tint.call_args.args[2:], (QRectF(6, 6, 16, 16), dialog.PALETTE.text_2))

    def animation_owner(self):
        owner = Mock(_closing_result=None, _completed=False)
        owner.isVisible.return_value = True
        owner._opacity.opacity.return_value = .6
        owner._complete = self.overlay()._complete.__get__(owner)
        owner.done = self.overlay().done.__get__(owner)
        return owner

    def test_overlay_accept_reject_and_animation_finish_complete_once(self):
        overlay = self.overlay()
        owner = self.animation_owner()
        with patch.object(dialog.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: False)), \
                patch.object(dialog.QDialog, 'done') as complete:
            owner.done(QDialog.Accepted)
            owner.done(QDialog.Rejected)
            owner._animation.setDuration.assert_called_once_with(100)
            owner._animation.setStartValue.assert_called_once_with(.6)
            owner._animation.setEndValue.assert_called_once_with(0.0)
            complete.assert_not_called()
            owner._complete()
            owner._complete()
        complete.assert_called_once_with(owner, QDialog.Accepted)
        owner._owner.removeEventFilter.assert_called_once_with(owner)
        owner._animation.stop.assert_called()
        with patch.object(dialog.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: True)), \
                patch.object(dialog.QDialog, 'done') as complete:
            reduced = self.animation_owner()
            reduced.done(QDialog.Rejected)
        reduced._animation.start.assert_not_called()
        complete.assert_called_once_with(reduced, QDialog.Rejected)
        # Escape uses the native reject result; closing follows the same path.
        cancel = Mock()
        overlay.reject(cancel)
        cancel.done.assert_called_once_with(QDialog.Rejected)
        close = Mock()
        overlay.closeEvent(cancel, close)
        close.ignore.assert_called_once_with()
        cancel.reject.assert_called_once_with()

    def test_overlay_parent_resize_close_and_focus_restoration(self):
        overlay = self.overlay()
        owner = self.animation_owner()
        owner._previous_focus = Mock()
        with patch.object(dialog, 'super', return_value=Mock(), create=True):
            overlay.eventFilter(owner, owner._owner, event(QEvent.Resize))
            owner._place.assert_called_once_with()
            overlay.eventFilter(owner, owner._owner, event(QEvent.Move))
            self.assertEqual(owner._place.call_count, 2)
        with patch.object(dialog, 'isValid', return_value=True):
            overlay._restore_focus(owner, QDialog.Rejected)
        owner._previous_focus.setFocus.assert_called_once_with(Qt.OtherFocusReason)
        owner._owner.mapToGlobal.return_value = QPoint(120, 80)
        owner._owner.size.return_value = QSize(600, 312)
        overlay._place(owner)
        owner.setGeometry.assert_called_once_with(QRect(0, 0, 600, 312))
        owner._owner.mapToGlobal.assert_not_called()
        with patch.object(dialog, 'super', return_value=Mock(), create=True), \
                patch.object(dialog.QDialog, 'done') as complete:
            overlay.eventFilter(owner, owner._owner, event(QEvent.Close))
        complete.assert_called_once_with(owner, QDialog.Rejected)
        self.assertIsNone(owner._previous_focus)

    def test_closing_removes_panel_shadow_before_fade_and_only_once(self):
        owner = self.animation_owner()
        transitions = []
        owner._panel.setGraphicsEffect.side_effect = lambda effect: transitions.append(('panel effect', effect))
        owner._animation.start.side_effect = lambda: transitions.append(('fade', None))
        with patch.object(dialog.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: False)):
            owner.done(QDialog.Accepted)
            owner.done(QDialog.Rejected)
        self.assertEqual(transitions, [('panel effect', None), ('fade', None)])
        owner._panel.setGraphicsEffect.assert_called_once_with(None)

    def test_show_and_reduced_motion_keep_cancel_focus_without_late_completion(self):
        overlay = self.overlay()
        owner = self.animation_owner()
        with patch.object(dialog, 'super', return_value=Mock(), create=True), \
                patch.object(dialog.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: False)):
            overlay.showEvent(owner, Mock())
        owner._cancel.setFocus.assert_called_once_with(Qt.OtherFocusReason)
        owner._animation.setDuration.assert_called_once_with(200)
        owner._animation.setEasingCurve.assert_called_once_with(QEasingCurve.InSine)
        owner._animation.setStartValue.assert_called_once_with(0.0)
        owner._animation.setEndValue.assert_called_once_with(1.0)
        with patch.object(dialog.QDialog, 'done') as complete:
            owner._complete()  # A finished opening animation is not a decision.
        complete.assert_not_called()
        with patch.object(dialog.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: True)):
            overlay._sync_motion(owner, .2)
        owner._opacity.setOpacity.assert_called_once_with(1.0)
        owner._animation.stop.assert_called()
        owner._closing_result = QDialog.Rejected
        with patch.object(dialog.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: True)), \
                patch.object(dialog.QDialog, 'done') as complete:
            overlay._sync_motion(owner, .1)
            overlay._sync_motion(owner, .0)
        complete.assert_called_once_with(owner, QDialog.Rejected)
        focus = Mock()
        owner._previous_focus = focus
        with patch.object(dialog, 'isValid', return_value=False):
            overlay._restore_focus(owner, QDialog.Rejected)
        focus.setFocus.assert_not_called()

    def test_delete_shell_keeps_its_system_dialog_order_and_cancel_default(self):
        owner, cancel, danger = Mock(), Mock(), Mock()
        with patch.object(dialog, 'QDialog', return_value=owner), \
                patch.object(dialog, 'QVBoxLayout'), patch.object(dialog, 'QHBoxLayout') as row, \
                patch.object(dialog, 'fit_dialog') as fit, \
                patch('macroflow.ui.qt.widgets.common.WrappedMessage'), \
                patch('macroflow.ui.qt.widgets.common.ghost_button', return_value=cancel), \
                patch('macroflow.ui.qt.widgets.common.danger_button', return_value=danger):
            actual = dialog._delete_confirmation('parent', '删除步骤', '删除选中的2行？')
        self.assertIs(actual, owner)
        owner.setWindowTitle.assert_called_once_with('删除步骤')
        owner.setWindowFlags.assert_not_called()
        owner.setGraphicsEffect.assert_not_called()
        fit.assert_called_once_with(owner, width=340, height=144, focus=False)
        self.assertEqual([call.args[0] for call in row.return_value.addWidget.call_args_list], [cancel, danger])
        cancel.setDefault.assert_called_once_with(True)
        cancel.setFocus.assert_called_once_with(Qt.OtherFocusReason)

    def test_confirmation_body_context_menu_keeps_selection_copy_and_select_all(self):
        self.overlay()
        owner = Mock()
        owner.selectedText.return_value = ''
        menu, clipboard = Mock(), Mock()
        with patch.object(dialog, 'InputMenu', return_value=menu), \
                patch.object(dialog, 'QAction') as action_factory, \
                patch.object(dialog, 'tabler_icon', return_value=QIcon()), \
                patch.object(dialog.QApplication, 'clipboard', return_value=clipboard):
            dialog._ConfirmationText._context_menu(owner, QPoint(3, 4))
        self.assertEqual([call.args[0] for call in action_factory.call_args_list], [owner.tr('Select all')])
        callback = action_factory.return_value.triggered.connect.call_args.args[0]
        owner.text.return_value = '正文'
        callback()
        owner.setSelection.assert_called_once_with(0, 2)
        menu.exec.assert_called_once_with(owner.mapToGlobal(QPoint(3, 4)))
        menu.deleteLater.assert_called_once_with()
        owner.selectedText.return_value = '选择文字'
        actions = [Mock(), Mock()]
        with patch.object(dialog, 'InputMenu', return_value=menu), \
                patch.object(dialog, 'QAction', side_effect=actions), \
                patch.object(dialog, 'tabler_icon', return_value=QIcon()) as icon, \
                patch.object(dialog.QApplication, 'clipboard', return_value=clipboard):
            dialog._ConfirmationText._context_menu(owner, QPoint())
            actions[0].triggered.connect.call_args.args[0]()
        clipboard.setText.assert_called_once_with('选择文字')
        icon.assert_called_once_with('copy')

    def test_toggle_preserves_track_thumb_text_geometry_and_disabled_states(self):
        module = self.toggle()
        self.assertTrue(issubclass(module.ToggleSwitch, QCheckBox))
        owner = Mock(_position=0.0)
        owner.height.return_value = 26
        owner.width.return_value = 140
        owner.isEnabled.return_value = True
        owner.isChecked.return_value = False
        owner.underMouse.return_value = False
        owner.isDown.return_value = False
        owner._colors = module.ToggleSwitch._colors.__get__(owner)
        owner._track_rect = module.ToggleSwitch._track_rect.__get__(owner)
        owner.fontMetrics.return_value.horizontalAdvance.return_value = 56
        owner.fontMetrics.return_value.height.return_value = 18
        self.assertEqual(module.ToggleSwitch.sizeHint(owner), QSize(112, 22))
        painter = Mock()
        with patch.object(module, 'QPainter', return_value=painter):
            module.ToggleSwitch.paintEvent(owner, Mock())
        painter.drawRoundedRect.assert_called_once_with(QRectF(3, 3, 40, 20), 11, 11)
        painter.drawEllipse.assert_called_once_with(QRectF(7, 7, 12, 12))
        self.assertEqual(painter.drawText.call_args.args[0], QRectF(56, 0, 84, 26))
        self.assertEqual(owner._colors(), (QColor(0, 0, 0, 0), QColor(255, 255, 255, 153), QColor(255, 255, 255, 201)))
        owner.isChecked.return_value = True
        for hover, pressed, expected in [(False, False, '#6AD4E8'), (True, False, '#8CE0F0'), (True, True, '#4EBCD2')]:
            owner.underMouse.return_value, owner.isDown.return_value = hover, pressed
            self.assertEqual(owner._colors(), (QColor(expected), QColor(expected), QColor('#091219')))
        owner.isEnabled.return_value = False
        self.assertEqual(owner._colors(), (QColor(255, 255, 255, 41), QColor(0, 0, 0, 0), QColor(255, 255, 255, 77)))
        owner.isChecked.return_value = False
        self.assertEqual(owner._colors(), (QColor(0, 0, 0, 0), QColor(255, 255, 255, 41), QColor(255, 255, 255, 96)))

    def test_toggle_initialization_motion_restart_and_hide_do_not_emit_extra_toggles(self):
        module = self.toggle()
        owner = Mock(_position=.4)
        owner.isVisible.return_value = True
        with patch.object(module.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: False)):
            module.ToggleSwitch._animate_toggle(owner, True)
        owner._motion.stop.assert_called_once_with()
        owner._motion.setStartValue.assert_called_once_with(.4)
        owner._motion.setEndValue.assert_called_once_with(1.0)
        owner._motion.start.assert_called_once_with()
        owner.isChecked.return_value = True
        with patch.object(module.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: True)):
            module.ToggleSwitch._set_position(owner, .6)
        self.assertEqual(owner._position, 1.0)
        owner.toggled.emit.assert_not_called()
        owner.isChecked.return_value = False
        with patch.object(module, 'super', return_value=Mock(), create=True):
            module.ToggleSwitch.hideEvent(owner, Mock())
        self.assertEqual(owner._position, 0.0)
        owner._motion.stop.assert_called()

    def test_toggle_constructor_keeps_native_signal_and_120ms_owned_animation(self):
        module = self.toggle()
        owner = Mock()
        animation = Mock()
        with patch.object(module, 'super', return_value=SimpleNamespace(__init__=lambda *_: None), create=True), \
                patch.object(module, 'QPropertyAnimation', return_value=animation) as factory:
            module.ToggleSwitch.__init__(owner, '减少动效', 'parent')
        factory.assert_called_once_with(owner, b'position', owner)
        animation.setDuration.assert_called_once_with(160)
        owner.toggled.connect.assert_called_once_with(owner._animate_toggle)
        owner.setChecked.assert_not_called()
        owner.toggled.emit.assert_not_called()
        self.assertIn('font-size: 14px', owner.setStyleSheet.call_args.args[0])

    def test_switch_entire_painted_text_and_track_remain_clickable(self):
        module = self.toggle()
        self.assertIn('hitButton', module.ToggleSwitch.__dict__, 'native style hit box does not cover the custom switch text')
        owner = SimpleNamespace(rect=lambda: QRect(0, 0, 112, 22))
        self.assertTrue(module.ToggleSwitch.hitButton(owner, QPoint(110, 10)))
        self.assertTrue(module.ToggleSwitch.hitButton(owner, QPoint(4, 11)))
        self.assertFalse(module.ToggleSwitch.hitButton(owner, QPoint(112, 10)))

    def test_native_busy_setup_and_reset_keep_accessibility_and_owner_state(self):
        # Execute the real constructor statements at the native QWidget boundary.
        source = inspect.getsource(module_editor)
        tree = ast.parse(source)
        initializer = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                           and node.name == '__init__' and any('sample_progress' in ast.unparse(child) for child in node.body))
        index = next(i for i, node in enumerate(initializer.body) if isinstance(node, ast.Assign)
                     and any(ast.unparse(target) == 'self.sample_progress' for target in node.targets))
        block = []
        for node in initializer.body[index:]:
            if block and 'sample_progress' not in ast.unparse(node):
                break
            block.append(node)
        program = compile(ast.fix_missing_locations(ast.Module(body=block, type_ignores=[])), '<busy constructor boundary>', 'exec')
        self.assertTrue(hasattr(module_editor, 'QProgressBar'), 'native busy QProgressBar is missing')
        owner, progress = SimpleNamespace(), Mock()
        with patch.object(module_editor, 'QProgressBar', return_value=progress):
            exec(program, {**module_editor.__dict__, 'self': owner, 'root': Mock()})
        progress.setRange.assert_called_once_with(0, 0)
        progress.setFixedHeight.assert_called_once_with(4)
        progress.setTextVisible.assert_called_once_with(False)
        progress.setAccessibleName.assert_called_once_with('正在识别截图')
        style = progress.setStyleSheet.call_args.args[0]
        self.assertIn('background: transparent', style)
        self.assertIn('#6AD4E8', style)
        caller = Mock()
        module_editor.ModuleEditorDialog._reset_sample(caller)
        caller.sample_progress.hide.assert_called_once_with()
        caller.sample_progress.stop.assert_not_called()
        caller.sample_test.setEnabled.assert_called_once_with(True)
        caller.desktop_test.setEnabled.assert_called_once_with(True)

    def test_late_sample_result_does_not_restart_hidden_progress(self):
        # Keep the existing recognition cancellation protocol real, not a new token.
        progress = Mock()
        caller = Mock(sample_progress=progress)
        caller._reset_sample = module_editor.ModuleEditorDialog._reset_sample.__get__(caller)
        caller._cancel_sample = module_editor.ModuleEditorDialog._cancel_sample.__get__(caller)
        caller._finish_sample = module_editor.ModuleEditorDialog._finish_sample.__get__(caller)
        cancel = threading.Event()
        cancel.set()
        service = SimpleNamespace(_cancel=cancel, _ready=True, _owner=object(),
            _on_cancel=caller._cancel_sample, _on_result=caller._finish_sample, _restore=Mock())
        with patch.object(module_recognition, 'isValid', return_value=True):
            module_recognition._RecognitionTest._stop(service, cancel)
            progress.reset_mock()
            module_recognition._RecognitionTest._finish(service, cancel, (True, 'late'), None)
        progress.show.assert_not_called()
        progress.start.assert_not_called()
        caller._show_test_result.assert_not_called()
        self.assertIsNone(service._cancel)

    def test_sample_start_rejection_reduce_motion_and_file_cancel_preserve_owner(self):
        for reduced, path, started in ((False, 'sample.png', True), (True, 'sample.png', True),
                                       (False, 'sample.png', False), (False, '', True)):
            with self.subTest(reduced=reduced, path=path, started=started):
                caller = Mock()
                caller._draft.return_value = {'module_kind': 'recognition', 'recognize': 'image'}
                caller._reset_sample = module_editor.ModuleEditorDialog._reset_sample.__get__(caller)
                with patch.object(module_editor.QApplication, 'instance', return_value=SimpleNamespace(property=lambda _: reduced)), \
                        patch.object(module_editor.QFileDialog, 'getOpenFileName', return_value=(path, '')), \
                        patch.object(module_editor, 'start_recognition_test', return_value=started) as start:
                    module_editor.ModuleEditorDialog._test_sample(caller)
                if not path:
                    start.assert_not_called()
                    caller.sample_test.setEnabled.assert_not_called()
                    caller.sample_progress.show.assert_not_called()
                    continue
                start.assert_called_once_with(caller, caller._draft.return_value,
                    caller._finish_sample, caller._cancel_sample, image_path='sample.png')
                if reduced:
                    caller.sample_progress.show.assert_not_called()
                else:
                    caller.sample_progress.show.assert_called_once_with()
                caller.sample_progress.start.assert_not_called()
                caller.sample_progress.stop.assert_not_called()
                if not started:
                    caller.sample_progress.hide.assert_called_once_with()
                    caller.sample_test.setEnabled.assert_called_with(True)
                    caller.banner.show_message.assert_called_once_with('上一项识别测试尚未结束', 'warning')
                else:
                    caller.sample_test.setEnabled.assert_called_once_with(False)


if __name__ == '__main__':
    unittest.main()
