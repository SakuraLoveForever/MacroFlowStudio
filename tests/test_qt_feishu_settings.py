import threading
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QPushButton

from macroflow.ui.qt.pages.settings import SettingsPage


class FeishuSettingsTests(unittest.TestCase):
    def test_reduce_motion_switch_persists_and_updates_the_application(self):
        from macroflow.ui.qt.widgets.toggle import ToggleSwitch

        app = QApplication.instance() or QApplication([])
        self.addCleanup(app.setProperty, 'ui_reduce_motion', app.property('ui_reduce_motion'))
        context = Mock(settings={}, library=[], bound_window=None, hotkey_bindings=[],
                       coordinate_recorder=Mock(active=False, path=None, last_position=None))
        page = SettingsPage(context)
        self.addCleanup(page.deleteLater)

        switch = page.findChild(ToggleSwitch, 'ReduceMotionSwitch')
        self.assertIsNotNone(switch)
        switch.setChecked(True)

        self.assertTrue(context.settings['ui_reduce_motion'])
        self.assertTrue(app.property('ui_reduce_motion'))
        context.save_settings.assert_called_once_with()

    def test_manual_test_sits_next_to_sound_and_disables_until_queued_result(self):
        app = QApplication.instance() or QApplication([])
        recorder = Mock(active=False, path=None, last_position=None)
        page = SettingsPage(Mock(settings={}, library=[], bound_window=None, hotkey_bindings=[],
                                 coordinate_recorder=recorder))
        self.addCleanup(page.deleteLater)
        buttons = page.findChildren(QPushButton)
        feishu_buttons = [button for button in buttons if button.text() == '测试飞书']
        self.assertEqual(len(feishu_buttons), 1)
        test_feishu = feishu_buttons[0]
        test_sound = next(button for button in buttons if button.text() == '测试声音')
        row = test_sound.parentWidget().layout()
        self.assertEqual(row.indexOf(test_feishu), row.indexOf(test_sound) + 1)
        # The approved compact layout wraps this same row instead of using
        # a trailing expanding spacer; sound and Feishu remain adjacent.
        self.assertEqual(row.count(), 3)

        with (patch('macroflow.ui.qt.pages.settings.send_test_message') as send,
              patch.object(page.notice, 'show_message') as show):
            for ok, style in ((True, 'success'), (False, 'error')):
                with self.subTest(ok=ok):
                    send.reset_mock()
                    show.reset_mock()
                    page._test_feishu()
                    self.assertFalse(test_feishu.isEnabled())
                    self.assertEqual(test_feishu.text(), '发送中…')
                    page._test_feishu()
                    send.assert_called_once()
                    callback, = send.call_args.args
                    thread = threading.Thread(target=callback, args=(ok, '发送结果'))
                    thread.start()
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                    self.assertFalse(test_feishu.isEnabled())
                    show.assert_not_called()
                    app.processEvents()
                    self.assertTrue(test_feishu.isEnabled())
                    self.assertEqual(test_feishu.text(), '测试飞书')
                    show.assert_called_once_with('发送结果', style)
