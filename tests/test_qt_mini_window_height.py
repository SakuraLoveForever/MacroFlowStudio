import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MiniLongActionTests(unittest.TestCase):
    def test_a_long_action_line_cannot_push_the_hud_off_the_screen(self):
        # 动作文字自动换行，长一行能撑到几千像素高；小窗高度必须以工作区为上限，
        # 否则 _clamp 只挪 y，底边照样落在屏幕外。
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
            area = window._work_area()
            window.show_for('执行中', action='动作' * 3000)
            rect = window.geometry()
            print('AREA', area['height'])
            print('HUD', rect.y(), rect.height())
            print('BOTTOM_OK', rect.y() + rect.height() <= area['top'] + area['height'])
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('BOTTOM_OK True', proc.stdout)


if __name__ == '__main__':
    unittest.main()
