import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MiniWindowSettingTests(unittest.TestCase):
    def test_a_disabled_mini_window_is_never_built_and_stays_untouched(self):
        # 「显示录制小窗/执行小窗」都关掉时，不应该建出这个窗口；建出来就说明
        # 随便哪个播放事件都能把它弹到桌面上。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from unittest import mock
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt import app as app_module
            qapp = QApplication([])
            calls = []
            class FakeMini:
                def __init__(self, context):
                    calls.append('built')
                def __getattr__(self, name):
                    return lambda *a, **k: calls.append(name)
            with mock.patch.object(app_module, 'ExecutionMiniWindow', FakeMini):
                window = app_module.MainWindow.__new__(app_module.MainWindow)
                window.context = mock.Mock()
                window.context.settings = {'mini_window_enabled': False,
                                           'execution_mini_enabled': False}
                window.context.recording.running = False
                window.context.bound_title = ''
                window.context.toggle_pause = lambda: None
                window.mini = None
                window._execution_window = mock.Mock()
                window._auto_minimized = False
                window.isMinimized = lambda: False
                window.isVisible = lambda: True
                window.showMinimized = lambda: calls.append('min')
                window.showNormal = lambda: calls.append('normal')
                window.setWindowTitle = lambda text: None
                window.current_key = lambda: 'scripts'
                window.banner = mock.Mock()
                window._update_controls = lambda: None
                app_module.MainWindow._ensure_mini(window)
                app_module.MainWindow._on_playback_event(window, {'kind': 'started', 'text': 'x'})
                app_module.MainWindow._on_playback_event(window, {'kind': 'paused', 'paused': True})
                app_module.MainWindow._on_playback_event(window, {'kind': 'finished'})
                app_module.MainWindow._on_recording_event(window, {'kind': 'recording_started'})
                app_module.MainWindow._on_recording_event(window, {'kind': 'recording_stopped'})
                print('CALLS', calls)
                print('MINI', window.mini)
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('MINI None', proc.stdout)
        # Playback window policy is covered separately. Recording still minimizes;
        # disabled mini windows must never be constructed or touched.
        self.assertIn("CALLS ['min']", proc.stdout)


if __name__ == '__main__':
    unittest.main()
