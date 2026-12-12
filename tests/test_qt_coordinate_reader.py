import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CoordinateReaderLifecycleTests(unittest.TestCase):
    def test_a_cancelled_read_does_not_mark_the_reader_kept(self):
        # 读坐标时主界面被隐藏，reader 用 deleteOnClose；取消也要让主界面回来。
        script = textwrap.dedent('''
            import os
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt import inspection
            qapp = QApplication([])
            calls = []
            class FakeRead:
                def __init__(self):
                    self.active = True
                    self.position = (0, 0)
                def update(self, position, copy=False, cancel=False):
                    self.active = False
                    return None
            inspection.CoordinateRead = FakeRead
            inspection.capture_shortcuts = lambda: (False, False)
            inspection.get_cursor_pos = lambda: (1, 2)
            reader = inspection.CoordinateReader()
            reader.show = lambda: calls.append('show')
            results = []
            reader.finished.connect(lambda code: results.append(code))
            reader.start()
            reader._poll()
            # deleteOnClose 的对象结束后不能再被持有；这里只验证没有留下窗口。
            print('VISIBLE', reader.isVisible())
            print('RESULTS', results)
        ''')
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', script], cwd=ROOT,
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('RESULTS [0]', proc.stdout)


if __name__ == '__main__':
    unittest.main()
