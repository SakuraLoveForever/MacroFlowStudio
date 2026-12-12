"""Acceptance contracts without constructing any application or widget."""
import ast
from contextlib import contextmanager
import importlib
import inspect
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
from macroflow.ui.qt.screen import _PointMask, _ScreenMask, flash_region, flash_region_hidden
from macroflow.ui.qt.widgets.reorder_table import reorder_rows


class QtAcceptanceTests(unittest.TestCase):
    def test_drag_preserves_order_ids_and_drop_boundary(self):
        items = [{'id': str(i)} for i in range(5)]
        moved, rows = reorder_rows(items, [1, 2], 5)
        self.assertEqual([x['id'] for x in moved], ['0', '3', '4', '1', '2'])
        self.assertEqual(rows, [3, 4])
        self.assertIs(moved[3], items[1])
        self.assertEqual([x['id'] for x in items], list('01234'))
        self.assertEqual(reorder_rows(items, [1, 2], 2)[0], items)
        self.assertEqual(reorder_rows(items, [3, 4], 0)[1], [0, 1])

    def test_point_picker_returns_physical_negative_coordinates(self):
        mask = SimpleNamespace(accept=Mock())
        event = SimpleNamespace(button=lambda: Qt.LeftButton)
        with patch('macroflow.ui.qt.screen.get_cursor_pos', return_value=(-1800, 90)):
            _PointMask.mousePressEvent(mask, event)
        self.assertEqual(mask.result_rect, QRect(-1800, 90, 1, 1))
        mask.accept.assert_called_once()

    def test_no_activate_picker_can_cancel_without_keyboard_focus(self):
        mask = SimpleNamespace(reject=Mock())
        with patch('macroflow.ui.qt.screen.capture_shortcuts', return_value=(False, True)):
            _ScreenMask._cancel_on_escape(mask)
        mask.reject.assert_called_once()

    def test_region_picker_returns_physical_size_without_inclusive_extra_pixel(self):
        mask = SimpleNamespace(dragging=True, origin=QPoint(10, 10),
                               native_origin=(-1600, 100), accept=Mock(), reject=Mock())
        event = SimpleNamespace(button=lambda: Qt.LeftButton,
                                position=lambda: QPointF(300, 200))
        with patch('macroflow.ui.qt.screen.get_cursor_pos', return_value=(-1000, 500)):
            _ScreenMask.mouseReleaseEvent(mask, event)
        self.assertEqual(mask.result_rect, QRect(-1600, 100, 600, 400))

    def test_region_flash_uses_existing_native_overlay(self):
        with patch('macroflow.ui.detect_overlay.show_overlay') as show:
            self.assertTrue(flash_region([-100, 20, 90, 80], 'test', 500))
        show.assert_called_once_with(-100, 20, 90, 80, label='test', duration_ms=500)

    def test_region_flash_keeps_the_handle_a_caller_needs_to_hide_it(self):
        # 全局模块的倒计时高亮每帧重画、命中后用 key 立刻收掉；flash_region 把 key
        # 丢掉的话那块高亮只能等自己过期，看起来就是"多余的浮窗"。
        with patch('macroflow.ui.detect_overlay.show_overlay') as show:
            self.assertTrue(flash_region([0, 0, 10, 10], 'test', 500, key='guard'))
        show.assert_called_once_with(0, 0, 10, 10, label='test', duration_ms=500, key='guard')

    def test_failed_region_preview_restores_windows_without_waiting(self):
        events = []

        @contextmanager
        def hidden(parent):
            events.append('hide')
            try:
                yield
            finally:
                events.append('restore')

        with patch('macroflow.ui.qt.screen.hidden_app_windows', hidden), \
                patch('macroflow.ui.qt.screen.flash_region', return_value=False), \
                patch('macroflow.ui.qt.screen.QEventLoop') as loop, \
                patch('macroflow.ui.qt.screen.QTimer'), \
                patch('macroflow.ui.detect_overlay.hide_overlay') as hide:
            self.assertFalse(flash_region_hidden(None, [1181, 238, 113, 226]))
        self.assertEqual(events, ['hide', 'restore'])
        loop.return_value.exec.assert_not_called()
        hide.assert_called_once_with('region-preview')

    def test_region_flash_reports_native_window_failure(self):
        with patch('macroflow.ui.detect_overlay.show_overlay', return_value=False):
            self.assertFalse(flash_region([1181, 238, 113, 226]))

    def test_region_preview_finishes_and_restores_windows_on_escape(self):
        events = []

        @contextmanager
        def hidden(parent):
            events.append('hide')
            try:
                yield
            finally:
                events.append('restore')

        with patch('macroflow.ui.qt.screen.hidden_app_windows', hidden), \
                patch('macroflow.ui.qt.screen.flash_region', return_value=True) as flash, \
                patch('macroflow.ui.qt.screen.QEventLoop') as loop, \
                patch('macroflow.ui.qt.screen.QTimer') as timer, \
                patch('macroflow.ui.qt.screen.capture_shortcuts', return_value=(False, True)), \
                patch('macroflow.ui.detect_overlay.hide_overlay') as hide:
            loop.return_value.exec.side_effect = lambda: timer.return_value.timeout.connect.call_args.args[0]()
            self.assertTrue(flash_region_hidden(None, [-500, 238, 113, 226]))
        self.assertEqual(events, ['hide', 'restore'])
        flash.assert_called_once_with([-500, 238, 113, 226], '识别区域', 3000, key='region-preview')
        loop.return_value.quit.assert_called_once()
        timer.return_value.stop.assert_called_once()
        hide.assert_called_once_with('region-preview')

    def test_transition_animates_from_current_geometry(self):
        current, target = QRect(100, 100, 400, 150), QRect(492, 130, 8, 32)
        mini = SimpleNamespace(_transition=Mock(), geometry=lambda: current)
        ExecutionMiniWindow._animate_to(mini, target)
        mini._transition.stop.assert_called_once()
        mini._transition.setStartValue.assert_called_once_with(current)
        mini._transition.setEndValue.assert_called_once_with(target)
        mini._transition.start.assert_called_once()

    def test_hidden_tab_expands_when_pointer_approaches_without_touching_it(self):
        mini = SimpleNamespace(context=SimpleNamespace(settings={'execution_mini_edge_hide': True}),
                               _recording=False,
                               isVisible=lambda: True, _collapsed=True,
                               _tab=QRect(0, 100, 8, 32), expand=Mock(), _check_display_geometry=Mock())
        with patch('macroflow.ui.qt.execution_mini.QCursor.pos', return_value=QPoint(16, 110)):
            ExecutionMiniWindow._tick_clock(mini)
        mini.expand.assert_called_once()

    def test_press_without_drag_keeps_existing_mini_position(self):
        mini = SimpleNamespace(_collapse_timer=Mock(), _transition=Mock(),
                               _collapsed=False, _anchor=None, pos=lambda: QPoint(400, 500))
        self.assertTrue(ExecutionMiniWindow.begin_drag(mini, QPoint(420, 510)))
        self.assertEqual(mini._drag_pos, QPoint(400, 500))

    def test_theme_font_accepts_numeric_weight_used_by_widgets(self):
        from macroflow.ui.qt.theme import app_font
        self.assertEqual(int(app_font(10, weight=700).weight()), 700)

    def test_frozen_restart_uses_executable_without_source_entry(self):
        from macroflow.ui.qt.context import AppContext
        with patch('sys.frozen', True, create=True), \
             patch('sys.executable', 'C:/MacroFlow/MacroFlow.exe'), \
             patch('macroflow.core.client_mode.is_runner', return_value=False):
            command = AppContext._instance_command(None)
        self.assertEqual(len(command), 1)
        self.assertTrue(command[0].endswith('MacroFlow.exe'))

    def test_restart_from_the_runner_still_lands_on_the_studio(self):
        # 看门狗重启给的是 --recover-workflow，只有 MainWindow 接手；执行端
        # 收到就丢，被打断的工作流再也回不来。
        from macroflow.ui.qt.context import AppContext
        with patch('sys.frozen', True, create=True), \
             patch('sys.executable', 'C:/MacroFlow/MacroFlow.exe'), \
             patch('macroflow.core.client_mode.is_runner', return_value=True):
            command = AppContext._instance_command(None)
        self.assertNotIn('--runner', command)

    def test_canonical_entry_dispatches_studio_and_runner_without_creating_gui(self):
        from macroflow.ui.app.__main__ import main
        with patch('macroflow.ui.qt.app.run', return_value=12) as studio, \
             patch('macroflow.ui.qt.runner.run', return_value=13) as runner, \
             patch('macroflow.ui.qt.startup.begin_startup', return_value=(Mock(), Mock())) as boot:
            self.assertEqual(main(['macroflow']), 12)
            self.assertEqual(main(['macroflow', '--runner']), 13)
        progress = boot.return_value[1]
        studio.assert_called_once_with(['macroflow'], startup=progress)
        runner.assert_called_once_with(['macroflow', '--runner'], startup=progress)
        self.assertEqual(progress.close.call_count, 2)

    def test_tray_separators_and_handlers_are_wired_without_widgets(self):
        from macroflow.ui.qt.app import MainWindow
        names = ('_show_from_tray', 'toggle_recording', 'run_current', 'toggle_pause',
                 'stop_all', 'quit_app', '_on_tray_activated')
        window = SimpleNamespace(**{name: Mock() for name in names})
        with patch('macroflow.ui.qt.app.QSystemTrayIcon') as icon, \
             patch('macroflow.ui.qt.app.QMenu') as menu, \
             patch('macroflow.ui.qt.app.QAction') as action, \
             patch('macroflow.ui.qt.app.app_icon'):
            icon.isSystemTrayAvailable.return_value = True
            MainWindow._build_tray(window)
        self.assertEqual(menu.return_value.addSeparator.call_count, 2)
        self.assertEqual(action.call_count, 6)
        icon.return_value.show.assert_called_once()

    def test_runner_accepts_recovery_and_open_script_arguments(self):
        from macroflow.ui.qt.runner import RunnerWindow
        runner = SimpleNamespace(context=Mock(), banner=Mock())
        RunnerWindow.apply_startup_args(runner, ['--recover-workflow', 'snapshot.json'])
        runner.context.restore_recovery_file.assert_called_once_with('snapshot.json')
        RunnerWindow.apply_startup_args(runner, ['--open-script', 'task.json'])
        runner.context.open_script.assert_called_once_with('task.json')
        runner.banner.show_message.assert_not_called()

    def test_runner_restores_before_opening_a_script_argument(self):
        from macroflow.ui.qt.runner import RunnerWindow
        order: list[str] = []
        context = Mock()
        context.restore_recovery_file.side_effect = lambda path: order.append(f'recover:{path}')
        context.open_script.side_effect = lambda path: order.append(f'script:{path}')
        runner = SimpleNamespace(context=context, banner=Mock())
        RunnerWindow.apply_startup_args(
            runner, ['--open-script', 'a.json', '--recover-workflow', 'snap.json'])
        self.assertEqual(order, ['recover:snap.json', 'script:a.json'])

    def test_studio_restores_the_workflow_before_opening_a_script_argument(self):
        # --recover-workflow 会把编辑器里恢复出来的草稿换走；先按参数顺序打开
        # 脚本、再恢复，刚打开的那个就被顶掉了。
        from macroflow.ui.qt.app import MainWindow
        calls: list[str] = []
        window = SimpleNamespace(
            open_script_path=lambda path: calls.append(f'script:{path}'),
            open_recovered_workflow=lambda path: calls.append(f'recover:{path}'),
        )
        MainWindow.apply_startup_args(
            window, ['--open-script', 'a.json', '--recover-workflow', 'snap.json'])
        self.assertEqual(calls, ['recover:snap.json', 'script:a.json'])

    def test_qt_class_attributes_and_font_call_signatures_exist(self):
        root = Path(__file__).resolve().parents[1] / 'src/macroflow/ui/qt'
        errors = []
        for path in root.rglob('*.py'):
            module = importlib.import_module('macroflow.ui.qt.' + '.'.join(path.relative_to(root).with_suffix('').parts))
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    name = node.value.id
                    if name.startswith('Q') and name in vars(module):
                        if not hasattr(vars(module)[name], node.attr):
                            errors.append(f'{path.name}:{node.lineno}: {name}.{node.attr}')
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'app_font':
                    function = vars(module).get('app_font')
                    if function:
                        try:
                            inspect.signature(function).bind(*[None for _ in node.args], **{k.arg: None for k in node.keywords})
                        except TypeError as exc:
                            errors.append(f'{path.name}:{node.lineno}: {exc}')
        self.assertEqual(errors, [])

    def test_build_verifier_contracts_match_current_source_without_opening_an_exe(self):
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / 'verify_build.py').read_text(encoding='utf-8'))
        assignments = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
                       for target in node.targets if isinstance(target, ast.Name)}
        def contents(code, names):
            result = set(code.co_names) if names else {x for x in code.co_consts if isinstance(x, (str, int, float))}
            for child in code.co_consts:
                if hasattr(child, 'co_names'):
                    result.update(contents(child, names))
                elif not names and isinstance(child, (tuple, frozenset)):
                    result.update(x for x in child if isinstance(x, (str, int, float)))
            return result
        for key, names in [('EXPECT_SYMBOLS', True), ('EXPECTED_LITERALS', False)]:
            for module, expected in ast.literal_eval(assignments[key]).items():
                path = root / 'src' / module.replace('.', '/')
                files = list(path.rglob('*.py')) if path.is_dir() else [path.with_suffix('.py')]
                available = set()
                for file in files:
                    available.update(contents(compile(file.read_text(encoding='utf-8'), str(file), 'exec'), names))
                self.assertFalse(set(expected) - available, (module, set(expected) - available))
