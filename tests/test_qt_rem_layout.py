"""Compact Studio layout contracts without widget construction."""
import importlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PySide6.QtCore import QRect, QSize, Qt

from macroflow.ui.qt import app


class RemLayoutTests(unittest.TestCase):
    def test_geometry_restores_compact_size_with_saved_position(self):
        screen = Mock(availableGeometry=Mock(return_value=QRect(0, 0, 1280, 720)))
        for settings, expected in (
            ({}, None),
            ({'main_window_geometry': '648x356+38+54'}, QRect(38, 36, 1080, 660)),
            ({'main_window_geometry': '1190x360+45+58', 'main_window_geometry_scale': 130},
             QRect(45, 36, 1080, 660)),
            ({'main_window_geometry': '823x250+400+300'}, QRect(176, 36, 1080, 660)),
        ):
            with self.subTest(settings=settings), patch.object(app, 'QApplication') as application:
                application.screenAt.return_value = screen
                window = SimpleNamespace(context=SimpleNamespace(settings=settings), screen=lambda: screen,
                                         setMinimumSize=Mock(), resize=Mock(), move=Mock(), setGeometry=Mock())
                app.MainWindow._restore_geometry(window)
                window.setMinimumSize.assert_called_once_with(QSize(600, 312))
                if expected is None:
                    window.resize.assert_called_once_with(1080, 660)
                else:
                    window.setGeometry.assert_called_once_with(expected)

    def test_compact_geometry_preserves_the_saved_secondary_screen(self):
        window = SimpleNamespace(
            context=SimpleNamespace(settings={'main_window_geometry': '1800x1000+-1800+0',
                                              'main_window_geometry_scale': 130}),
            screen=Mock(), setGeometry=Mock(), setMinimumSize=Mock(), resize=Mock(), move=Mock())
        screen = Mock(availableGeometry=Mock(return_value=QRect(-1920, 0, 1920, 1080)))
        with patch.object(app, 'QApplication') as application:
            application.screenAt.return_value = screen
            app.MainWindow._restore_geometry(window)
            application.screenAt.assert_called_once_with(QRect(-1800, 0, 1800, 1000).center())
        rect = window.setGeometry.call_args.args[0]
        self.assertLess(rect.right(), 0)
        self.assertEqual(rect.size(), QSize(1080, 660))
        self.assertTrue(screen.availableGeometry().contains(rect))
        window.screen.assert_not_called()

    def test_geometry_save_keeps_the_actual_dimensions_and_position(self):
        context = SimpleNamespace(settings={}, save_settings=Mock())
        window = SimpleNamespace(context=context, geometry=lambda: QRect(-900, 54, 842, 463))
        app.MainWindow._save_geometry(window)
        self.assertEqual(context.settings, {'main_window_geometry': '842x463+-900+54'})
        context.save_settings.assert_called_once_with()

    def test_small_monitor_bounds_both_initial_size_and_window_minimum(self):
        screen = Mock(availableGeometry=Mock(return_value=QRect(0, 0, 640, 340)))
        window = SimpleNamespace(context=SimpleNamespace(settings={}), screen=lambda: screen,
                                 setMinimumSize=Mock(), resize=Mock(), move=Mock())
        app.MainWindow._restore_geometry(window)
        window.setMinimumSize.assert_called_once_with(QSize(592, 292))
        window.resize.assert_called_once_with(592, 292)
        window.move.assert_called_once_with(24, 24)

    def test_disclosure_is_an_always_open_card(self):
        widgets = importlib.import_module('macroflow.ui.qt.widgets')
        cls = widgets.Disclosure
        self.assertTrue(issubclass(cls, widgets.Card))
        for gone in ('set_expanded', 'is_expanded', 'toggle'):
            self.assertFalse(hasattr(cls, gone), gone)
        section = cls.__new__(cls)
        section._title = '标题'
        section.title_label = Mock()
        cls.set_summary(section, '')
        section.title_label.setText.assert_called_with('标题')

    def test_navigation_rail_contains_only_page_buttons(self):
        self.assertEqual(app.NAV_ITEMS, (('scripts', '脚本'), ('workflows', '工作流'), ('modules', '模块'),
                                         ('plugins', '插件'), ('logs', '运行日志'), ('settings', '设置')))
        buttons = [Mock() for _ in app.NAV_ITEMS]
        window = SimpleNamespace(select_page=Mock())
        with (
            patch.object(app, 'QFrame') as frame,
            patch.object(app, 'QVBoxLayout') as layout,
            patch.object(app, 'StudioNavigationButton', side_effect=buttons) as button,
        ):
            self.assertIs(app.MainWindow._build_navigation(window), frame.return_value)
        frame.return_value.setObjectName.assert_called_once_with('StudioNavigation')
        layout.assert_called_once_with(frame.return_value)
        self.assertEqual(button.call_args_list, [
            call(icon, label) for (_, label), icon in zip(app.NAV_ITEMS, app.NAV_ICONS, strict=True)
        ])
        self.assertEqual(layout.return_value.mock_calls, [
            call.setContentsMargins(6, 8, 6, 7), call.setSpacing(3),
            *(call.addWidget(button, 0, Qt.AlignHCenter) for button in buttons[:-1]),
            call.addStretch(1), call.addWidget(buttons[-1], 0, Qt.AlignHCenter),
        ])
        for (key, _), button in zip(app.NAV_ITEMS, buttons, strict=True):
            button.setCompacted.assert_called_once_with(False)
            button.clicked.connect.call_args.args[0](False)
            window.select_page.assert_called_with(key)

    def test_select_page_switches_the_existing_stack_and_selected_button(self):
        page = object()
        button = Mock()
        window = SimpleNamespace(pages={'scripts': page}, stack=Mock(),
                                 nav_buttons={'scripts': button}, setWindowTitle=Mock(), _show_task=Mock(),
                                 _update_navigation_density=Mock(), width=lambda: 820)
        app.MainWindow.select_page(window, 'unknown')
        window.stack.setCurrentWidget.assert_not_called()
        app.MainWindow.select_page(window, 'scripts')
        window._show_task.assert_called_once_with('script')
        window.stack.setCurrentWidget.assert_called_once_with(page)
        button.setSelected.assert_called_once_with(True)
        window.setWindowTitle.assert_called_once_with(f'脚本 · {app.APP_NAME}')

    def test_selecting_logs_opens_the_dedicated_page(self):
        page = object()
        button = Mock()
        window = SimpleNamespace(pages={'logs': page}, stack=Mock(),
                                 nav_buttons={'logs': button}, setWindowTitle=Mock(),
                                 _update_navigation_density=Mock(), width=lambda: 820)
        app.MainWindow.select_page(window, 'logs')

        window.stack.setCurrentWidget.assert_called_once_with(page)
        button.setSelected.assert_called_once_with(True)
        window.setWindowTitle.assert_called_once_with(f'运行日志 · {app.APP_NAME}')
