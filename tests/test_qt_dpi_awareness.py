import os
import subprocess
import sys
import unittest

INNER = r'''
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import ctypes
from PySide6.QtWidgets import QApplication
from macroflow.ui.app.base import enable_per_monitor_dpi_awareness
enable_per_monitor_dpi_awareness()
qapp = QApplication([])
awareness = ctypes.c_int()
ctypes.windll.shcore.GetProcessDpiAwareness(0, ctypes.byref(awareness))
print('AWARENESS', awareness.value)
'''


class DpiAwarenessTests(unittest.TestCase):
    def test_the_process_is_per_monitor_dpi_aware_before_qt_starts(self):
        # 0 = unaware：混合缩放下坐标与截图会被系统虚拟化。
        proc = subprocess.run([sys.executable, '-X', 'utf8', '-c', INNER], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              capture_output=True, text=True,
                              env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                   'PYTHONPATH': os.pathsep.join(['.deps', 'src'])})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn('AWARENESS 0', proc.stdout)


if __name__ == '__main__':
    unittest.main()
