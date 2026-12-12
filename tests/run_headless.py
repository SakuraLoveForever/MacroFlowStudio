"""Run the unittest suite without creating windows, screenshots, or input events."""
import ast
import os
import re
import subprocess
import sys
import tkinter as tk
import unittest
from tempfile import TemporaryDirectory
from contextlib import ExitStack
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))


def gui_subprocess_requested(command, environment=None):
    """Catch explicit Qt platforms and GUI snippets before starting a child.

    A supplied environment replaces inheritance, including an empty mapping.
    Qt platform selection is a GUI-test request even for indirect Python calls;
    the runner does not follow imported functions or act as a general sandbox.
    """
    environment = os.environ if environment is None else environment
    if any(name.upper() == 'QT_QPA_PLATFORM' and value
           for name, value in environment.items()):
        return True
    if isinstance(command, str):
        # Test subprocesses normally use argv lists; fail closed for GUI code in shell strings.
        return bool(re.search(r'(?:^|\s)-platform(?:\s+|=)\S+', command)
                    or re.search(r'\b(?:QApplication|QGuiApplication|QWidget|Tk)\s*\(', command)
                    or 'macroflow.ui.app' in command
                    or 'macroflow/ui/app/__main__.py' in command.replace('\\', '/'))
    args = [str(part) for part in command or ()]
    if any((arg == '-platform' and index + 1 < len(args) and args[index + 1])
           or arg.startswith('-platform=') and arg != '-platform='
           for index, arg in enumerate(args)):
        return True
    if (any(args[index:index + 2] == ['-m', 'macroflow.ui.app'] for index in range(len(args)))
            or any(arg.replace('\\', '/').endswith('macroflow/ui/app/__main__.py') for arg in args)):
        return True
    if '-c' not in args:
        return False
    index = args.index('-c') + 1
    if index >= len(args):
        return False
    code = args[index]
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    constructors = {'QApplication', 'QGuiApplication', 'QWidget', 'Tk'}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if (node.module or '').startswith('macroflow.ui.app'):
                return True
            for alias in node.names:
                if alias.name in constructors:
                    constructors.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            if any(alias.name.startswith('macroflow.ui.app') for alias in node.names):
                return True
    return any(isinstance(node, ast.Call)
               and ((isinstance(node.func, ast.Name) and node.func.id in constructors)
                    or (isinstance(node.func, ast.Attribute) and node.func.attr in constructors))
               for node in ast.walk(tree))


def game_subprocess_requested(command):
    """Recognize direct game launches and taskkill before calling an OS backend."""
    from macroflow.input.game_window_focus import GAME_PROCESSES

    if isinstance(command, str):
        first = re.match(r'\s*(?:"([^"]+)"|(\S+))', command)
        image = (first.group(1) or first.group(2)) if first else ''
    else:
        image = str(command[0]) if command else ''
    return PureWindowsPath(image).name.casefold() in GAME_PROCESSES | {'taskkill', 'taskkill.exe'}


def assertion_aware_recorder(original):
    """Expose broken fixtures and process guards instead of retrying them forever."""
    def record(playback, error):
        if isinstance(error, AssertionError):
            raise error
        return original(playback, error)
    return record


def main():
    import mss
    import psutil
    import ttkbootstrap  # Install Tk constructor wrappers before guarding creation.
    import win32process
    from PySide6 import QtGui, QtWidgets
    from macroflow.ui import detect_overlay
    from macroflow.input import wininput
    from macroflow.input.game_window_focus import GAME_PROCESSES

    original_ensure = detect_overlay._ensure_window
    native_user32 = detect_overlay._user32
    native_popen = subprocess.Popen
    native_create = win32process.CreateProcess
    native_terminate, native_kill = psutil.Process.terminate, psutil.Process.kill
    process_violations = []

    def reject_process():
        message = 'headless runner forbids real game process control or taskkill; mock the OS boundary'
        process_violations.append(message)
        raise AssertionError(message)

    def headless_popen(args, *positional, **keywords):
        if game_subprocess_requested(args) or game_subprocess_requested([keywords.get('executable')]):
            reject_process()
        environment = keywords.get('env', positional[9] if len(positional) > 9 else None)
        if gui_subprocess_requested(args, environment):
            raise unittest.SkipTest('subprocess requires Qt/Tk widgets, a Qt platform, or application startup')
        if keywords.get('env') is not None:
            keywords['env'] = {**keywords['env'], 'MACROFLOW_DISABLE_FEISHU': '1'}
        return native_popen(args, *positional, **keywords)

    def headless_create(application, command, *positional, **keywords):
        if game_subprocess_requested([application]) or game_subprocess_requested(command):
            reject_process()
        environment = positional[4] if len(positional) > 4 else keywords.get('newEnvironment')
        if gui_subprocess_requested(command, environment):
            raise unittest.SkipTest('subprocess requires Qt/Tk widgets, a Qt platform, or application startup')
        return native_create(application, command, *positional, **keywords)

    def guard_lifecycle(native):
        def guarded(process):
            if process.name().casefold() in GAME_PROCESSES:
                reject_process()
            return native(process)
        return guarded

    def ensure_mock_window(*args, **kwargs):
        if detect_overlay._user32 is native_user32:
            raise unittest.SkipTest('requires a real overlay window')
        return original_ensure(*args, **kwargs)

    def unavailable(*args, **kwargs):
        raise unittest.SkipTest('requires a real window, screenshot, or input event')

    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {'MACROFLOW_DISABLE_FEISHU': '1'}))
        from macroflow.services import plugin_settings
        temporary_root = ROOT / '.tmp' / 'test-plugin-config'
        temporary_root.mkdir(parents=True, exist_ok=True)
        settings_folder = stack.enter_context(TemporaryDirectory(dir=temporary_root))
        stack.enter_context(patch.object(plugin_settings, 'PLUGIN_SETTINGS_PATH',
                                         Path(settings_folder) / 'plugins.json'))
        stack.enter_context(patch.object(subprocess, 'Popen', side_effect=headless_popen))
        stack.enter_context(patch.object(win32process, 'CreateProcess', side_effect=headless_create))
        stack.enter_context(patch.object(psutil.Process, 'terminate', guard_lifecycle(native_terminate)))
        stack.enter_context(patch.object(psutil.Process, 'kill', guard_lifecycle(native_kill)))
        stack.enter_context(patch.object(tk.Tk, '__init__', side_effect=unavailable))
        # PySide lazily exposes classes; vars() alone misses unloaded controls.
        widget_base = QtWidgets.QWidget
        widget_types = {value for name in dir(QtWidgets)
                        if isinstance(value := getattr(QtWidgets, name), type)
                        and issubclass(value, widget_base)}
        for widget_type in widget_types:
            stack.enter_context(patch.object(widget_type, '__init__', side_effect=unavailable))
        for app_type in (QtGui.QGuiApplication, QtWidgets.QApplication):
            stack.enter_context(patch.object(app_type, '__init__', side_effect=unavailable))
        stack.enter_context(patch.object(mss, 'mss', side_effect=unavailable))
        stack.enter_context(patch.object(mss, 'MSS', side_effect=unavailable))
        stack.enter_context(patch.object(wininput.user32, 'SendInput', side_effect=unavailable))
        stack.enter_context(patch.object(detect_overlay, '_ensure_window', side_effect=ensure_mock_window))
        from macroflow.services import workflow
        stack.enter_context(patch.object(workflow, '_record_recoverable_failure',
                                         assertion_aware_recorder(workflow._record_recoverable_failure)))
        suite = (unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:]) if sys.argv[1:]
                 else unittest.defaultTestLoader.discover(str(ROOT / 'tests'), top_level_dir=str(ROOT)))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    if process_violations:
        print(f'Headless process boundary violations: {len(process_violations)}', file=sys.stderr)
    return 0 if result.wasSuccessful() and not process_violations else 1


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
