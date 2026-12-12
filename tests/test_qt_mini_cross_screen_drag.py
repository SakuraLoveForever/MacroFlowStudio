import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MiniCrossScreenDragTests(unittest.TestCase):
    def test_the_hud_can_be_dragged_to_another_screen(self):
        # 拖动中 self.screen() 还是起点那块屏，按它夹取会把窗口锁在原屏幕上。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from types import SimpleNamespace
            from PySide6.QtCore import QPoint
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

            def area(self, at=None):
                x = at.x() if at is not None else self.geometry().x()
                left = 1920 if x >= 1920 else 0
                return {'left': left, 'top': 0, 'width': 1600 if left else 1920, 'height': 1080}

            window._work_area = area.__get__(window)
            window.show_for('执行中')
            window.begin_drag(QPoint(window.x() + 20, window.y() + 20))
            window.drag_to(QPoint(2600, 400))
            print('DRAGGED', window._drag_pos.x())
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        dragged = int(proc.stdout.split('DRAGGED', 1)[1].strip())
        self.assertGreater(dragged, 1920, proc.stdout)


if __name__ == '__main__':
    unittest.main()
