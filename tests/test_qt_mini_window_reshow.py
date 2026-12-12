import os
import subprocess
import sys
import textwrap
import unittest

from macroflow.ui.qt.execution_mini import HEIGHT, WIDTH

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class MiniShowAfterCollapseTests(unittest.TestCase):
    def test_hidden_hud_reloads_saved_position_before_next_execution(self):
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
            qapp = QApplication([])
            ctx = SimpleNamespace(
                settings={'execution_mini_position': [5, 5], 'execution_mini_edge_hide': False},
                save_settings=lambda: None,
                playback=SimpleNamespace(paused=False),
                toggle_pause=lambda: None,
                bound_title='',
            )
            window = ExecutionMiniWindow(ctx)
            window.show_for('第一次')
            window.hide()
            ctx.settings['execution_mini_position'] = [250, 300]
            window.show_for('第二次')
            print('POSITION', window.x(), window.y())
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('POSITION 250 300', proc.stdout)

    def test_showing_the_hud_again_uses_the_expanded_rounded_corners(self):
        # 收起态被隐藏后再次显示：要回到展开的几何与 12px 圆角，不能停在角标态。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from types import SimpleNamespace
            from unittest import mock
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt import execution_mini as mini_module
            from macroflow.ui.qt.execution_mini import ExecutionMiniWindow, WIDTH
            qapp = QApplication([])
            ctx = SimpleNamespace(
                settings={'execution_mini_position': [5, 5], 'execution_mini_edge_hide': True},
                save_settings=lambda: None,
                playback=SimpleNamespace(paused=False),
                toggle_pause=lambda: None,
                bound_title='',
            )
            radii = []
            with mock.patch.object(mini_module, 'set_rounded_window',
                                  lambda hwnd, radius: radii.append(radius)):
                window = ExecutionMiniWindow(ctx)
                window.show_for('执行中')
                window.collapse()
                window._finish_transition()
                window.hide()
                radii.clear()
                window.show_for('执行中')
            print('RADII', radii)
            print('AFTER', window._collapsed, window.width(), window.height(),
                  'container', window.container.isVisible())
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # 重新显示会走 _place/_fit_content 几次，看最后定下来的半径是展开的 12。
        radii = [int(value) for value in proc.stdout.split('RADII [', 1)[1].split(']', 1)[0].split(',')]
        self.assertEqual(radii[-1], 12, proc.stdout)
        self.assertIn(f'AFTER False {WIDTH} {HEIGHT} container True', proc.stdout)


if __name__ == '__main__':
    unittest.main()
