"""Recognition tests observe the desktop while all application windows are concealed."""
from concurrent.futures import CancelledError
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeyEvent, QWindow
from PySide6.QtWidgets import QApplication, QWidget

from macroflow.core import image_match, ocr
from macroflow.services import module_probe
from macroflow.ui.qt import screen
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.hotkeys import VK_F12
from macroflow.ui.qt.module_editor import ModuleEditorDialog
from macroflow.ui.qt.module_recognition import cancel_recognition_test, start_recognition_test
from macroflow.ui.qt.pages.modules import ModulesPage


def window(parent=None, opacity=1.0):
    widget = Mock(spec=QWidget)
    widget.window.return_value = widget
    widget.isVisible.return_value = True
    widget.windowOpacity.return_value = opacity
    widget.setWindowOpacity.side_effect = lambda value: setattr(
        widget.windowOpacity, 'return_value', value)
    native = Mock(spec=QWindow)
    native.isVisible.return_value = True
    native.transientParent.return_value = parent.windowHandle() if parent else None
    widget.windowHandle.return_value = native
    return widget


class ModuleRecognitionDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait_for(self, ready):
        deadline = time.monotonic() + 2
        while not ready() and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(.005)
        self.assertTrue(ready())

    def caller(self, obj, owner):
        return SimpleNamespace(
            _draft=Mock(return_value=obj),
            _current_key=Mock(return_value='module:test'),
            context=SimpleNamespace(module_objects={'module:test': obj},
                                    playback=SimpleNamespace(running=False), recording=SimpleNamespace(running=False)),
            _set_test_busy=Mock(),
            model=Mock(), banner=Mock(), window=Mock(return_value=owner),
        )

    def complete(self, caller, source):
        command, owner = ((ModuleEditorDialog._test, ModuleEditorDialog) if source == 'editor'
                          else (ModulesPage._test, ModulesPage))
        caller._show_test_result = owner._show_test_result.__get__(caller)
        command(caller)
        self.wait_for(lambda: caller.banner.show_message.called)

    def test_both_entries_capture_only_after_concealing_all_windows_and_restore_before_notices(self):
        for source in ('editor', 'page'):
            for mode in ('image', 'text', 'number'):
                for outcome in ('hit', 'miss', 'error'):
                    with self.subTest(source=source, mode=mode, outcome=outcome):
                        main = window(opacity=0.8)
                        editor = window(main, opacity=0.65)
                        owner = editor if source == 'editor' else main
                        obj = dict(name='未保存的模块', module_kind='recognition',
                                   recognize=mode, expected_text='就绪',
                                   region=[10, 20, 30, 40], template='images/test.png')
                        caller = self.caller(obj, owner)
                        events = []

                        def flush():
                            events.append('flush')
                            return 0

                        def capture(*args, **kwargs):
                            self.assertEqual(main.windowOpacity(), 0.0)
                            self.assertEqual(editor.windowOpacity(), 0.0)
                            self.assertEqual(events, ['flush'])
                            events.append('capture')
                            if outcome == 'error':
                                raise RuntimeError('OCR 不可用')
                            if mode == 'image':
                                return {'center': [25, 40]} if outcome == 'hit' else None
                            return ('就绪 123' if outcome == 'hit' else '未开始', [])

                        def notice(*args):
                            self.assertEqual(main.windowOpacity(), 0.8)
                            self.assertEqual(editor.windowOpacity(), 0.65)
                            self.assertEqual(events, ['flush', 'capture'])

                        caller.banner.show_message.side_effect = notice
                        probe = ('find_template' if mode == 'image' else 'recognize_region_with_boxes')
                        with patch.object(screen.QApplication, 'topLevelWidgets',
                                          return_value=[editor, main]), \
                                patch.object(screen.QGuiApplication, 'processEvents'), \
                                patch('macroflow.input.wininput.dwmapi.DwmFlush', side_effect=flush), \
                                patch.object(image_match if mode == 'image' else ocr, probe, side_effect=capture):
                            self.complete(caller, source)
                        expected_level = {'hit': 'success', 'miss': 'warning', 'error': 'error'}[outcome]
                        self.assertEqual(caller.banner.show_message.call_args.args[1], expected_level)
                        owner.raise_.assert_called_once_with()
                        owner.activateWindow.assert_called_once_with()
                        if source == 'editor':
                            caller._draft.assert_called_once_with()
                        else:
                            self.assertEqual(caller.model.set_test_result.call_args.args[:2],
                                             ('module:test', outcome == 'hit'))

    def test_invalid_draft_does_not_conceal_windows_or_capture(self):
        caller = self.caller({}, window())
        caller._draft.side_effect = ValueError('识别区域无效')
        with patch.object(screen.QApplication, 'topLevelWidgets') as windows, \
                patch.object(ocr, 'recognize_region_with_boxes') as capture:
            self.complete(caller, 'editor')
        windows.assert_not_called()
        capture.assert_not_called()
        self.assertIn('识别区域无效', caller.banner.show_message.call_args.args[0])

    def test_image_sample_uses_the_draft_without_observing_the_desktop(self):
        from PySide6.QtWidgets import QFileDialog
        from PySide6.QtWidgets import QPushButton
        from macroflow.ui.qt import module_recognition

        editor = ModuleEditorDialog(None, dict(name='当前草稿', module_kind='recognition',
                                                recognize='text', expected_text='就绪'))
        self.addCleanup(editor.deleteLater)
        button = next(b for b in editor.findChildren(QPushButton) if b.text() == '试测截图')
        editor.expected_edit.setText('已完成')
        with patch.object(QFileDialog, 'getOpenFileName', return_value=('sample.png','')), \
                patch.object(module_recognition, 'hidden_app_windows') as hide, \
                patch.object(module_recognition, 'recognize_module_once', return_value=(True,'识别文字：已完成')) as probe:
            button.click()
            self.wait_for(lambda: '识别成功' in editor.banner.text())
        hide.assert_not_called()
        self.assertEqual(probe.call_args.args[0]['expected_text'], '已完成')
        self.assertEqual(probe.call_args.kwargs['image_path'], 'sample.png')
        self.assertTrue(button.isEnabled())
        self.assertFalse(editor.isVisible())

    def test_missing_selection_does_not_conceal_windows_or_capture(self):
        caller = self.caller({}, window())
        caller.context.module_objects.clear()
        with patch.object(screen.QApplication, 'topLevelWidgets') as windows, \
                patch.object(ocr, 'recognize_region_with_boxes') as capture:
            self.complete(caller, 'page')
        windows.assert_not_called()
        capture.assert_not_called()

    def test_compositor_failure_restores_windows_without_capturing(self):
        for source in ('editor', 'page'):
            with self.subTest(source=source):
                owner = window()
                caller = self.caller({'module_kind': 'recognition', 'recognize': 'text', 'expected_text': '就绪'}, owner)
                with patch.object(screen.QApplication, 'topLevelWidgets', return_value=[owner]), \
                        patch.object(screen.QGuiApplication, 'processEvents'), \
                        patch('macroflow.input.wininput.dwmapi.DwmFlush', return_value=-1), \
                        patch.object(ocr, 'recognize_region_with_boxes') as capture:
                    self.complete(caller, source)
                self.assertEqual(owner.windowOpacity(), 1.0)
                capture.assert_not_called()
                self.assertEqual(caller.banner.show_message.call_args.args[1], 'error')

    def test_global_f12_cancels_desktop_recognition_and_drops_a_late_result(self):
        for source, command in [('editor', ModuleEditorDialog._test), ('page', ModulesPage._test)]:
            with self.subTest(source=source):
                owner = window(opacity=0.8)
                caller = self.caller(dict(module_kind='recognition', recognize='text', expected_text='就绪'), owner)
                cls = ModuleEditorDialog if source == 'editor' else ModulesPage
                caller._show_test_result = cls._show_test_result.__get__(caller)
                cancellation = SimpleNamespace(_hotkey_pressed=set(), stop=Mock(), _stop_hotkey_script=Mock(),
                                               recording=SimpleNamespace(running=False), statusChanged=Mock(),
                                               _append_log=Mock())
                cancellation.emergency_stop = lambda: AppContext.emergency_stop(cancellation)
                entered, release, finished = (threading.Event() for _ in range(3))

                def capture(*args, **kwargs):
                    entered.set()
                    release.wait(1)
                    finished.set()
                    return '就绪', []

                with patch.object(screen.QApplication, 'topLevelWidgets', return_value=[owner]), \
                     patch('macroflow.input.wininput.dwmapi.DwmFlush', return_value=0), \
                     patch.object(ocr, 'recognize_region_with_boxes', side_effect=capture):
                    try:
                        command(caller)
                        self.wait_for(entered.is_set)
                        self.assertEqual(owner.windowOpacity(), 0.0)
                        AppContext._on_hotkey_pressed(cancellation, VK_F12)
                        self.wait_for(lambda: owner.windowOpacity() == .8)
                        self.assertFalse(finished.is_set())
                        self.assertEqual(caller.banner.show_message.call_args.args[:2], ('识别测试已停止', 'info'))
                        caller.model.set_test_result.assert_not_called()
                    finally:
                        release.set()
                    self.wait_for(lambda: self.app._module_recognition_test._cancel is None)
                    self.assertTrue(finished.is_set())
                    self.assertEqual(caller.banner.show_message.call_count, 1)
                    caller.model.set_test_result.assert_not_called()
                    cancellation.stop.assert_called_once_with(stop_rift_dispatch=True)

    def test_stop_during_window_concealment_restores_without_capturing(self):
        owner = window(opacity=0.8)
        on_cancel = Mock()
        with patch.object(screen.QApplication, 'topLevelWidgets', return_value=[owner]), \
             patch.object(screen.QGuiApplication, 'processEvents', side_effect=lambda _: cancel_recognition_test()), \
             patch('macroflow.input.wininput.dwmapi.DwmFlush', return_value=0), \
             patch.object(ocr, 'recognize_region_with_boxes') as capture:
            self.assertTrue(start_recognition_test(owner, {'recognize': 'text'}, Mock(), on_cancel))
        capture.assert_not_called()
        on_cancel.assert_called_once_with()
        self.assertEqual(owner.windowOpacity(), .8)

    def test_local_f12_and_editor_close_cancel_only_the_active_owner_then_allow_restart(self):
        owner, other = QWidget(), QWidget()
        target = {'recognize': 'text', 'expected_text': '就绪'}

        for kind in ('F12', 'close'):
            with self.subTest(kind=kind):
                entered, release = threading.Event(), threading.Event()
                on_result, on_cancel = Mock(), Mock()

                def capture(*args, **kwargs):
                    entered.set()
                    release.wait(2)
                    return '就绪', []

                with patch.object(screen.QApplication, 'topLevelWidgets', return_value=[]), \
                     patch('macroflow.input.wininput.dwmapi.DwmFlush', return_value=0), \
                     patch.object(ocr, 'recognize_region_with_boxes', side_effect=capture):
                    self.assertTrue(start_recognition_test(owner, target, on_result, on_cancel))
                    try:
                        self.wait_for(entered.is_set)
                        key = lambda: QKeyEvent(QEvent.KeyPress, Qt.Key_F12, Qt.NoModifier)
                        QApplication.sendEvent(other, key())
                        on_cancel.assert_not_called()
                        QApplication.sendEvent(owner, key() if kind == 'F12' else QEvent(QEvent.Close))
                        on_cancel.assert_called_once_with()
                        on_result.assert_not_called()
                    finally:
                        release.set()
                    self.wait_for(lambda: self.app._module_recognition_test._cancel is None)
                    on_result.assert_not_called()

                    self.assertTrue(start_recognition_test(owner, target, on_result, on_cancel))
                    self.wait_for(lambda: on_result.called)
                    on_result.assert_called_once_with((True, '识别文字：就绪'), None)
                    on_cancel.assert_called_once_with()

    def test_stopped_screenshot_retry_does_not_grab_or_recognize_again(self):
        cancel = Mock(spec=threading.Event)
        cancel.is_set.return_value = False
        cancel.wait.return_value = True
        grabber = Mock()
        grabber.grab.side_effect = OSError('temporary screenshot failure')
        context = Mock(__enter__=Mock(return_value=grabber), __exit__=Mock(return_value=False))
        target = {'recognize': 'text', 'expected_text': '就绪', 'region': [1, 2, 3, 4]}

        with patch.object(image_match.mss, 'mss', return_value=context), \
             patch.object(ocr, 'recognize_image_with_boxes') as infer, \
             self.assertRaises(CancelledError):
            module_probe.recognize_module_once(target, cancel=cancel)

        cancel.wait.assert_called_once_with(image_match.CAPTURE_RETRY_DELAY_S)
        grabber.grab.assert_called_once_with({'left': 1, 'top': 2, 'width': 3, 'height': 4})
        infer.assert_not_called()


if __name__ == '__main__':
    unittest.main()
