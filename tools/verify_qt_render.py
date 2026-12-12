"""Pixel checks for the Qt shell: portrait, log tail and the native title bar.

The headless unit suite may not build widgets, so the parts that only exist on
screen are verified here: run the real application window and assert what the
widgets actually layout, paint and theme.

    C:/Python313/python.exe tools/verify_qt_render.py            # offscreen
    C:/Python313/python.exe tools/verify_qt_render.py --native   # real window + DWM
"""
import ctypes
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]

if sys.platform == 'win32':  # keep Win32 rects and screen grabs in the same pixels
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        ctypes.windll.user32.SetProcessDPIAware()
OUT = ROOT / 'build'
WINDOW_SIZE = (1180, 780)


def build_window(native: bool):
    os.environ.setdefault('QT_QPA_PLATFORM', 'windows' if native else 'offscreen')
    from PySide6.QtWidgets import QApplication

    from macroflow.ui.qt import app as shell
    from macroflow.ui.qt.context import AppContext
    from macroflow.ui.qt.theme import apply_theme

    application = QApplication([])
    apply_theme(application)
    window = shell.MainWindow(AppContext())
    screen = application.primaryScreen().availableGeometry()
    size = (1040, 700) if '--minimum' in sys.argv else WINDOW_SIZE
    width = min(size[0], screen.width() - 40)
    height = min(size[1], screen.height() - 40)
    print(f'screen {screen.width()}x{screen.height()}, window {width}x{height}')
    window.resize(width, height)
    window.move(20, 20)  # saved geometry may sit off-screen
    window.show()
    application.processEvents()
    window.resize(width, height)
    application.processEvents()
    return application, window


def painted_ratio(widget, background: str) -> float:
    """Share of pixels in the widget that differ from the sidebar background."""
    image = widget.grab().toImage()
    target = image.pixelColor(0, image.height() - 1)
    del background
    total = painted = 0
    for y in range(0, image.height(), 2):
        for x in range(0, image.width(), 2):
            total += 1
            if image.pixelColor(x, y) != target:
                painted += 1
    return painted / max(1, total)


def check_shell(window) -> list[str]:
    from PySide6.QtWidgets import QLabel

    from macroflow.ui.qt import app as shell
    from macroflow.ui.qt.theme import PALETTE

    failures: list[str] = []

    def expect(condition, message):
        if not condition:
            failures.append(message)

    window.select_page('workflows')
    window.context.log('渲染校验行')

    title = window.sidebar.findChild(QLabel, 'BrandTitle')
    expect(title is not None and title.font().pointSizeF() >= 16,
           f'brand title font is {None if title is None else title.font().pointSizeF()}')
    expect(title is not None and title.font().bold(), 'brand title is not bold')

    portrait = window.sidebar.portrait
    expect(portrait.height() >= shell.PORTRAIT_MIN_HEIGHT,
           f'portrait slot is {portrait.height()}px, under {shell.PORTRAIT_MIN_HEIGHT}')
    ratio = painted_ratio(portrait, PALETTE.sidebar)
    expect(ratio > 0.05, f'portrait painted only {ratio:.1%} of its slot')

    sections = window.workflows_page.sections
    expect([sections.widget(i) for i in range(sections.count())] == [
        window.workflows_page.steps_card, window.workflows_page.global_section],
        'workflow has tabs outside steps and global modules')
    window.select_page('logs')
    expect('渲染校验行' in window.logs_page.event_view.toPlainText(),
           'dedicated log page stayed empty after a log line')
    window.select_page('workflows')

    expect(window.sidebar.width() == shell.SIDEBAR_WIDTH,
           f'sidebar is {window.sidebar.width()}px wide')
    return failures


def check_native(window) -> list[str]:
    from macroflow.ui.qt.theme import PALETTE, _colorref

    failures: list[str] = []
    hwnd = ctypes.c_void_p(int(window.winId()))
    dwm = ctypes.windll.dwmapi
    dark = ctypes.c_int(-1)
    result = dwm.DwmGetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
    if result != 0 or dark.value != 1:
        failures.append(f'native dark mode: hresult={result} value={dark.value}, expected 1')
    caption = ctypes.c_int(0)
    result = dwm.DwmGetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
    expected = _colorref(PALETTE.bg)
    if result != 0:
        print(f'note: caption colour attribute unavailable (hresult={result:#x})')
    elif caption.value != expected:
        failures.append(f'native caption colour is {caption.value:#08x}, expected {expected:#08x}')
    return failures


def save_shots(application, window, native: bool) -> list[Path]:
    OUT.mkdir(exist_ok=True)
    paths: list[Path] = []
    shell_png = OUT / 'qt-shell.png'
    window.grab().save(str(shell_png))
    paths.append(shell_png)
    # A disposable process-module fixture; no module is saved or executed.
    from macroflow.ui.qt.module_editor import ModuleEditorDialog
    dialog = ModuleEditorDialog(window, {
        'name': '关闭资讯', 'category': 'workflow_global', 'recognize': 'process',
        'process_name': 'MicroClient.exe', 'after_action': 'continue',
    })
    dialog.show()
    application.processEvents()
    module_png = OUT / 'qt-module.png'
    dialog.grab().save(str(module_png))
    paths.append(module_png)
    dialog.reject()
    return paths


def main() -> int:
    native = '--native' in sys.argv
    application, window = build_window(native)
    failures = check_shell(window)
    if native:
        application.processEvents()
        failures += check_native(window)
    for path in save_shots(application, window, native):
        print(f'saved {path}')
    window.close()
    for failure in failures:
        print(f'FAIL {failure}')
    print('PASS' if not failures else f'{len(failures)} failure(s)')
    return 0 if not failures else 1


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
