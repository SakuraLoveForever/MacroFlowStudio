import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MiniSavedScreenTests(unittest.TestCase):
    def test_a_saved_position_on_a_second_screen_is_not_clamped_back(self):
        # 首次显示前窗口还停在上一个位置，self.screen() 给的是主屏；夹取必须按
        # 保存坐标所在的屏，否则副屏上的位置会被夹回主屏。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
            qapp = QApplication([])
            ctx = SimpleNamespace(
                settings={'execution_mini_position': [2500, 300]},
                save_settings=lambda: None,
                playback=SimpleNamespace(paused=False),
                toggle_pause=lambda: None,
                bound_title='',
            )
            window = ExecutionMiniWindow(ctx)

            def area(self, at=None):
                x = at.x() if at is not None else self.geometry().x()
                left = 1920 if x >= 1920 else 0
                return {'left': left, 'top': 0, 'width': 1600 if left else 1920, 'height': 1080}

            window._work_area = area.__get__(window)
            window.show_for('执行中')
            print('GEOM', window.geometry().x())
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('GEOM 2500', proc.stdout)


if __name__ == '__main__':
    unittest.main()
