import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(ROOT)


class MiniSecondScreenTests(unittest.TestCase):
    def test_expanding_on_a_second_screen_stays_on_that_screen(self):
        # 工作区从副屏的 left/top 开始：收起角标与展开位置都必须在同一块屏上，
        # 否则展开会跳回主屏。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
            qapp = QApplication([])
            ctx = SimpleNamespace(
                settings={},
                save_settings=lambda: None,
                playback=SimpleNamespace(paused=False),
                toggle_pause=lambda: None,
                bound_title='',
            )
            window = ExecutionMiniWindow(ctx)
            window._work_area = lambda: {'left': 1920, 'top': 0, 'width': 800, 'height': 800}
            window.show_for('执行中')
            tab = window._tab
            anchor = window._hidden_anchor()
            print('TAB_LEFT', tab.x())
            print('ANCHOR', anchor.x(), anchor.x() + anchor.width())
            print('ON_SCREEN', anchor.x() >= 1920 and anchor.x() + anchor.width() <= 2720)
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('ON_SCREEN True', proc.stdout)


if __name__ == '__main__':
    unittest.main()
