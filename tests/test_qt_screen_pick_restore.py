import os
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QWindow
from PySide6.QtWidgets import QDialog, QWidget

from macroflow.ui.qt import screen as screen_module

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class NativeWindowParkingTests(unittest.TestCase):
    def window(self, parent=None, visible=True, state=Qt.WindowNoState, opacity=1.0):
        widget = Mock(spec=QWidget)
        widget.parentWidget.return_value = parent
        widget.isVisible.return_value = visible
        widget.isMinimized.return_value = state == Qt.WindowMinimized
        widget.isMaximized.return_value = state == Qt.WindowMaximized
        widget.isFullScreen.return_value = state == Qt.WindowFullScreen
        widget.windowState.return_value = state
        widget.windowOpacity.return_value = opacity
        widget.window.return_value = widget
        widget.modal_running = True
        native = Mock(spec=QWindow)
        native.isVisible.return_value = visible
        native.transientParent.return_value = parent.windowHandle() if parent else None
        widget.windowHandle.return_value = native

        def set_visible(value):
            native.isVisible.return_value = value
            widget.isVisible.return_value = value
            if not value:
                widget.modal_running = False

        def set_opacity(value):
            widget.windowOpacity.return_value = value

        def hide():
            widget.isVisible.return_value = False
            widget.modal_running = False
            set_visible(False)

        widget.hide.side_effect = hide
        widget.setWindowOpacity.side_effect = set_opacity
        native.setVisible.side_effect = set_visible
        return widget

    def test_parking_a_modal_editor_keeps_its_dialog_loop_running(self):
        editor = self.window()
        with patch.object(screen_module.QApplication, 'topLevelWidgets', return_value=[editor]), \
                patch.object(screen_module.QGuiApplication, 'processEvents'):
            parked = screen_module._park_windows()
        self.assertTrue(editor.modal_running)
        self.assertTrue(editor.isVisible())
        self.assertEqual(editor.windowOpacity(), 0.0)
        screen_module._restore_windows(parked)
        self.assertTrue(editor.windowHandle().isVisible())
        self.assertEqual(editor.windowOpacity(), 1.0)
        self.assertTrue(editor.modal_running)

    def test_restoration_maps_owners_before_nested_dialogs(self):
        main = self.window()
        editor = self.window(main)
        nested = self.window(editor)
        restored = []
        for name, widget in [('main', main), ('editor', editor), ('nested', nested)]:
            widget.setWindowOpacity.side_effect = (
                lambda value, name=name: restored.append(name) if value > 0.0 else None)
        with patch.object(screen_module.QApplication, 'topLevelWidgets',
                          return_value=[nested, editor, main]), \
                patch.object(screen_module.QGuiApplication, 'processEvents'):
            parked = screen_module._park_windows()
        screen_module._restore_windows(parked)
        self.assertEqual(restored, ['main', 'editor', 'nested'])

    def test_invisible_windows_and_widgets_without_a_native_window_stay_hidden(self):
        hidden = self.window(visible=False)
        unmapped = self.window()
        unmapped.windowHandle.return_value = None
        with patch.object(screen_module.QApplication, 'topLevelWidgets',
                          return_value=[hidden, unmapped]), \
                patch.object(screen_module.QGuiApplication, 'processEvents'):
            parked = screen_module._park_windows()
        screen_module._restore_windows(parked)
        self.assertFalse(hidden.windowHandle().isVisible())
        hidden.show.assert_not_called()
        unmapped.show.assert_not_called()

    def test_destroyed_native_window_does_not_prevent_other_windows_from_restoring(self):
        destroyed = self.window()
        surviving = self.window()
        with patch.object(screen_module.QApplication, 'topLevelWidgets',
                          return_value=[destroyed, surviving]), \
                patch.object(screen_module.QGuiApplication, 'processEvents'):
            parked = screen_module._park_windows()
        destroyed.setWindowOpacity.side_effect = RuntimeError('window deleted')
        screen_module._restore_windows(parked)
        self.assertTrue(surviving.windowHandle().isVisible())
        self.assertEqual(surviving.windowOpacity(), 1.0)

    def test_restoration_preserves_the_original_opacity_and_window_state(self):
        for state in (Qt.WindowNoState, Qt.WindowMinimized, Qt.WindowMaximized, Qt.WindowFullScreen):
            with self.subTest(state=state):
                editor = self.window(state=state, opacity=0.65)
                with patch.object(screen_module.QApplication, 'topLevelWidgets',
                                  return_value=[editor]), \
                        patch.object(screen_module.QGuiApplication, 'processEvents'):
                    parked = screen_module._park_windows()
                self.assertEqual(editor.windowOpacity(), 0.0)
                screen_module._restore_windows(parked)
                self.assertEqual(editor.windowOpacity(), 0.65)
                self.assertEqual(editor.windowState(), state)
                self.assertTrue(editor.modal_running)

    def test_picker_restores_the_editor_on_accept_cancel_and_failure(self):
        for picker_name, mask_name, expected in [
            ('pick_region', '_ScreenMask', [10, 20, 30, 40]),
            ('pick_point', '_PointMask', [10, 20]),
        ]:
            for outcome in ('accept', 'cancel', 'failure'):
                with self.subTest(picker=picker_name, outcome=outcome):
                    editor = self.window()
                    mask = Mock()
                    mask.result_rect = QRect(10, 20, 30, 40)
                    mask.exec.return_value = (QDialog.Accepted if outcome == 'accept'
                                              else QDialog.Rejected)
                    if outcome == 'failure':
                        mask.exec.side_effect = RuntimeError('picker failed')
                    origin = Mock(spec=QWidget)
                    origin.window.return_value = editor
                    with patch.object(screen_module.QApplication, 'topLevelWidgets',
                                      return_value=[editor]), \
                            patch.object(screen_module.QGuiApplication, 'processEvents'), \
                            patch.object(screen_module, mask_name, return_value=mask):
                        if outcome == 'failure':
                            with self.assertRaisesRegex(RuntimeError, 'picker failed'):
                                getattr(screen_module, picker_name)(origin, 'pick')
                        else:
                            result = getattr(screen_module, picker_name)(origin, 'pick')
                            self.assertEqual(result, expected if outcome == 'accept' else None)
                    self.assertTrue(editor.modal_running)
                    self.assertTrue(editor.windowHandle().isVisible())
                    self.assertEqual(editor.windowOpacity(), 1.0)
                    editor.raise_.assert_called_once_with()
                    editor.activateWindow.assert_called_once_with()
                    origin.raise_.assert_not_called()


class PickRestoreTests(unittest.TestCase):
    def test_all_visible_qt_windows_including_tool_windows_are_parked(self):
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.ui.qt import screen as screen_module
            qapp = QApplication([])
            main = QWidget()
            tool = QWidget(None, Qt.Tool)
            main.show()
            tool.show()
            qapp.processEvents()
            parked = screen_module._park_windows()
            qapp.processEvents()
            print('PARKED', main.windowOpacity(), tool.windowOpacity(), len(parked))
            screen_module._restore_windows(parked)
            qapp.processEvents()
            print('RESTORED', main.windowOpacity(), tool.windowOpacity())
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('PARKED 0.0 0.0 2', proc.stdout)
        self.assertIn('RESTORED 1.0 1.0', proc.stdout)

    def test_a_mask_that_blows_up_still_brings_the_windows_back(self):
        # 主窗口被 _park_windows 藏起来，遮罩一抛异常就永久消失会让人以为程序死了。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.ui.qt import screen as screen_module
            qapp = QApplication([])
            host = QWidget()
            host.show()
            qapp.processEvents()
            seen = []
            class Boom(screen_module._ScreenMask):
                def __init__(self, tip, cursor):
                    raise RuntimeError('图形设备挂了')
            original = screen_module._ScreenMask
            screen_module._ScreenMask = Boom
            try:
                screen_module.pick_region(None, '框选')
            except RuntimeError:
                seen.append('raised')
            finally:
                screen_module._ScreenMask = original
            print('SEEN', seen)
            print('VISIBLE', host.windowOpacity() > 0.0)
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('VISIBLE True', proc.stdout)


if __name__ == '__main__':
    unittest.main()
