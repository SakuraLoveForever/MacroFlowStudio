import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MainWindowTrayBehaviourTests(unittest.TestCase):
    def test_a_running_task_moves_the_window_away_and_puts_it_back(self):
        # 录制/执行是在别的窗口上做键鼠操作：主界面必须让开，结束后回到桌面。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from types import SimpleNamespace
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt import app as app_module
            qapp = QApplication([])
            window = app_module.MainWindow.__new__(app_module.MainWindow)
            # Qt 控件必须在构造完成后才能 show/hide，这里只验证节流状态机。
            calls = []
            window._auto_minimized = False
            window.isMinimized = lambda: False
            window.isVisible = lambda: True
            window.showMinimized = lambda: calls.append('min')
            window.showNormal = lambda: calls.append('normal')
            window.setWindowTitle = lambda text: calls.append(('title', text))
            window.current_key = lambda: 'workflows'
            app_module.MainWindow._move_away_for_task(window)
            app_module.MainWindow._move_away_for_task(window)
            app_module.MainWindow._restore_after_task(window)
            app_module.MainWindow._restore_after_task(window)
            print('CALLS', calls)
            print('FLAG', window._auto_minimized)
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True, encoding='utf-8',
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("CALLS ['min', 'normal', ('title', '工作流 · MacroFlow Studio')]", proc.stdout)
        self.assertIn('FLAG False', proc.stdout)


if __name__ == '__main__':
    unittest.main()
