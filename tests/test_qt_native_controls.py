"""Native control contracts without constructing QWidget or starting a Qt platform."""
from __future__ import annotations

import ast
import copy
import importlib
import inspect
import json
from pathlib import Path
import importlib.util
from types import SimpleNamespace
import typing
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import QLineEdit, QListWidget, QListWidgetItem, QSizePolicy, QStyle

from macroflow.ui.qt import app as shell
from macroflow.ui.qt import theme
from macroflow.ui.qt.widgets import common, studio_panels


class _Rows:
    """The QListWidget methods owned by palette filtering and navigation."""
    def __init__(self):
        self.items = []
        self.row = -1
        self.visible = False
        self.itemClicked = Mock()
        self.itemActivated = Mock()
        self.setAccessibleName = Mock()
        self.setItemDelegate = Mock()
        self.setMouseTracking = Mock()
        self.setStyleSheet = Mock()

    def clear(self):
        self.items.clear()
        self.row = -1

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def setCurrentRow(self, row):
        self.row = row

    def currentRow(self):
        return self.row

    def currentItem(self):
        return self.items[self.row] if 0 <= self.row < len(self.items) else None

    def setVisible(self, visible):
        self.visible = visible


def _palette(commands):
    owner = SimpleNamespace(_commands=commands, results=_Rows(), empty=Mock(),
                            command=None, accept=Mock(), search=Mock())
    for name in ('_filter', '_choose', 'eventFilter'):
        setattr(owner, name, getattr(studio_panels.CommandPalette, name).__get__(owner))
    return owner


def _key(value):
    return SimpleNamespace(type=lambda: QEvent.KeyPress, key=lambda: value)


class NativeControlsTests(unittest.TestCase):
    def test_migrated_button_keeps_local_intrinsic_geometry_and_native_owners(self):
        factory = getattr(common, 'migrated_button', None)
        self.assertIsNotNone(factory, 'migrated buttons still inherit the unrelated native helper style')
        button = Mock()
        with patch.object(common, 'PageButton', return_value=button) as constructor:
            callback = Mock()
            self.assertIs(factory('加入', callback, primary=True), button)
        constructor.assert_called_once_with('加入', None, primary=True)
        button.clicked.connect.assert_called_once_with(callback)
        style = common.migrated_button_style('/* owner */')
        for contract in ('padding: 5px 12px 6px 12px', 'border-radius: 7px',
                         '#1E2837', '#233245', '#27384E', '#171F2B',
                         '#6AD4E8', '#8CE0F0', '#4EBCD2',
                         'font-weight: 500', 'padding-left: 36px'):
            self.assertIn(contract, style)
        self.assertTrue(style.endswith('/* owner */'))
        owner = Mock()
        with patch.object(common, 'super', return_value=Mock(), create=True):
            common.PageButton.__init__(owner, '加入', primary=True)
        owner.setSizePolicy.assert_called_once_with(QSizePolicy.Minimum, QSizePolicy.Fixed)
        owner.setMinimumHeight.assert_not_called()
        owner.setCursor.assert_not_called()
        owner.setAccessibleName.assert_called_once_with('加入')
        owner.setIconSize.assert_called_once_with(QSize(16, 16))

    def test_migrated_input_shell_and_context_action_visibility_are_preserved(self):
        name = 'macroflow.ui.qt.widgets.input'
        self.assertIsNotNone(importlib.util.find_spec(name), 'native migrated input shell is missing')
        module = importlib.import_module(name)
        for text, selected, readonly, clipboard, expected in (
                ('x', True, False, True, ['cut', 'copy', 'paste', 'undo', 'selectAll']),
                ('x', True, False, False, ['cut', 'copy', 'undo', 'selectAll']),
                ('x', False, False, True, ['paste', 'undo', 'selectAll']),
                ('x', False, False, False, ['undo', 'selectAll']),
                ('', False, False, True, ['paste']), ('', False, False, False, []),
                ('x', True, True, True, ['copy', 'selectAll']),
                ('x', False, True, False, ['selectAll']), ('', False, True, True, [])):
            self.assertEqual(module.input_menu_commands(text, selected, readonly, clipboard), expected)
        field = Mock()
        with patch.object(module, 'super', return_value=Mock(), create=True):
            module.InputField.__init__(field)
        field.setFixedHeight.assert_called_once_with(33)
        field.setObjectName.assert_called_once_with('StudioInput')
        for contract in ('padding: 0px 10px', 'border-radius: 7px', 'selection-color: #091219',
                         'rgba(255, 255, 255, 0.5442)', 'rgba(30, 30, 30, 0.7)',
                         'rgba(255, 255, 255, 0.0419)'):
            self.assertIn(contract, module.INPUT_STYLE)

    def test_migrated_button_paints_exact_icon_position_tint_and_opacity_states(self):
        for primary, enabled, down, expected_color, opacity in (
                (False, True, False, '#F0F4FA', 1.0), (False, True, True, '#F0F4FA', 0.786),
                (False, False, False, '#F0F4FA', 0.3628), (True, True, False, '#091219', 1.0),
                (True, True, True, '#091219', 0.786), (True, False, False, '#F0F4FA', 0.786)):
            icon = SimpleNamespace(isNull=lambda: False)
            owner = SimpleNamespace(_page_icon=icon, _page_primary=primary,
                width=lambda: 60, height=lambda: 32, minimumSizeHint=lambda: QSize(80, 32),
                iconSize=lambda: QSize(16, 16), isRightToLeft=lambda: False,
                isEnabled=lambda: enabled, isDown=lambda: down)
            painter = Mock()
            with patch.object(common, 'super', return_value=Mock(), create=True), \
                    patch.object(common, 'QPainter', return_value=painter), \
                    patch.object(common, 'paint_tinted_icon') as paint:
                common.PageButton.paintEvent(owner, object())
            painter.setOpacity.assert_called_once_with(opacity)
            paint.assert_called_once_with(painter, icon, QRectF(2, 8, 16, 16), expected_color)

    def test_input_menu_restores_selection_before_one_original_action(self):
        from macroflow.ui.qt.widgets import input as module
        for command_index, expected in ((0, 'cut'), (1, 'copy'), (2, 'paste'), (3, 'undo'), (4, 'selectAll')):
            calls = []
            owner = SimpleNamespace(text=lambda: 'ABCDE', selectedText=lambda: 'BCD', isReadOnly=lambda: False,
                selectionStart=lambda: 1, selectionLength=lambda: 3, tr=lambda text: text,
                setSelection=lambda start, length: calls.append(('selection', start, length)))
            for name in ('cut', 'copy', 'paste', 'undo', 'selectAll'):
                setattr(owner, name, lambda name=name: calls.append(('action', name)))
            menu = Mock()
            actions = []
            def action(label, parent):
                result = Mock()
                result.label = label
                actions.append(result)
                return result
            menu.exec.side_effect = lambda pos: actions[command_index].triggered.connect.call_args.args[0]()
            with patch.object(module.QApplication, 'clipboard') as clipboard, \
                    patch.object(module, 'InputMenu', return_value=menu), \
                    patch.object(module, 'QAction', side_effect=action), \
                    patch.object(module, 'tabler_icon', return_value=QIcon()) as icons:
                clipboard.return_value.mimeData.return_value.hasText.return_value = True
                module.InputField.contextMenuEvent(owner, SimpleNamespace(globalPos=lambda: 'position'))
            self.assertEqual([item.label for item in actions], ['Cut', 'Copy', 'Paste', 'Cancel', 'Select all'])
            self.assertEqual([item.args[0] for item in icons.call_args_list],
                             ['cut', 'copy', 'clipboard', 'arrow-back-up'])
            self.assertEqual(calls, [('selection', 1, 3), ('action', expected)])
            menu.exec.assert_called_once_with('position')
            menu.deleteLater.assert_called_once_with()

    def test_input_focus_paints_two_pixel_rounded_bottom_without_touching_native_text(self):
        from macroflow.ui.qt.widgets import input as module
        from PySide6.QtCore import QMargins
        owner = SimpleNamespace(hasFocus=lambda: True, contentsMargins=lambda: QMargins(1, 0, 1, 0),
                                width=lambda: 120, height=lambda: 33)
        native, painter = Mock(), Mock()
        with patch.object(module, 'super', return_value=native, create=True), \
                patch.object(module, 'QPainter', return_value=painter):
            module.InputField.paintEvent(owner, 'paint')
        native.paintEvent.assert_called_once_with('paint')
        painter.setClipRect.assert_called_once_with(QRectF(1, 31, 118, 2))
        self.assertEqual(painter.fillPath.call_args.args[1], QColor('#6AD4E8'))

    def test_search_icon_white_mask_and_pressed_opacity_do_not_follow_native_disabled_tint(self):
        from macroflow.ui.qt.widgets import search
        button_type = getattr(search, 'SearchButton', None)
        self.assertIsNotNone(button_type, 'search decorations still use native disabled icon recoloring')
        for down, opacity in ((False, 1.0), (True, 0.7)):
            owner = SimpleNamespace(_search_icon=QIcon(), iconSize=lambda: QSize(10, 10),
                                    width=lambda: 30, height=lambda: 24, isDown=lambda: down)
            painter = Mock()
            with patch.object(search, 'super', return_value=Mock(), create=True), \
                    patch.object(search, 'QPainter', return_value=painter), \
                    patch.object(search, 'paint_tinted_icon') as tint:
                button_type.paintEvent(owner, object())
            painter.setOpacity.assert_called_once_with(opacity)
            tint.assert_called_once_with(painter, owner._search_icon, QRectF(10, 7, 10, 10), 'white')

    def test_command_list_local_surface_press_and_right_click_contract(self):
        for contract in ('background: transparent', 'border: none', 'padding: 3px 11px', 'height: 35px'):
            self.assertIn(contract, studio_panels._COMMAND_LIST_STYLE)
        view = Mock()
        view.indexAt.return_value.row.return_value = 2
        owner = SimpleNamespace(parent=lambda: view, _pressed_row=-1)
        event = SimpleNamespace(type=lambda: QEvent.MouseButtonPress, button=lambda: Qt.RightButton,
                                position=lambda: SimpleNamespace(toPoint=lambda: 'point'))
        self.assertTrue(studio_panels.CommandItemDelegate.eventFilter(owner, object(), event))
        self.assertEqual(owner._pressed_row, 2)
        event.type = lambda: QEvent.MouseButtonRelease
        self.assertTrue(studio_panels.CommandItemDelegate.eventFilter(owner, object(), event))
        self.assertEqual(owner._pressed_row, -1)
        view.setCurrentRow.assert_not_called()

    def test_icon_mask_uses_dpr_native_composition_and_preserves_alpha_shape(self):
        painter, icon, pixmap, tint = Mock(), Mock(), Mock(), Mock()
        painter.device.return_value.devicePixelRatioF.return_value = 1.5
        icon.pixmap.return_value = pixmap
        with patch.object(common, 'QPainter', return_value=tint) as native:
            common.paint_tinted_icon(painter, icon, QRectF(2, 8, 16, 16), 'black')
            tint.setCompositionMode.assert_called_once_with(native.CompositionMode_SourceIn)
        icon.pixmap.assert_called_once_with(QSize(16, 16), 1.5)
        tint.fillRect.assert_called_once_with(pixmap.rect.return_value, QColor('black'))
        tint.end.assert_called_once_with()
        painter.drawPixmap.assert_called_once_with(QRect(2, 8, 16, 16), pixmap)

    def test_input_menu_keeps_28px_rows_frame_margins_and_dropdown_lifecycle(self):
        from macroflow.ui.qt.widgets import input as module
        self.assertIn('sizeHint', module.InputMenu.__dict__, 'native menu still uses unrelated row/frame sizing')
        shortcut = SimpleNamespace(isEmpty=lambda: False, toString=lambda *args: 'Ctrl+V')
        action = SimpleNamespace(icon=lambda: SimpleNamespace(isNull=lambda: False),
            text=lambda: 'Paste', shortcut=lambda: shortcut)
        metrics = SimpleNamespace(boundingRect=lambda text: QRect(0, 0, 35, 14), horizontalAdvance=lambda text: 36)
        owner = SimpleNamespace(actions=lambda: [action], font=lambda: QFont())
        with patch.object(module, 'QFontMetrics', return_value=metrics):
            self.assertEqual(module.InputMenu.sizeHint(owner), QSize(183, 71))
        self.assertIn('margin: 8px 12px 20px 12px', module._INPUT_MENU_STYLE)
        self.assertIn('height: 28px', module._INPUT_MENU_STYLE)
        self.assertIn('border-radius: 9px', module._INPUT_MENU_STYLE)
        menu = Mock()
        with patch.object(module, 'super', return_value=Mock(), create=True), \
                patch.object(module, 'QGraphicsDropShadowEffect') as shadow, \
                patch.object(module, 'QPropertyAnimation') as animation:
            module.InputMenu.__init__(menu, object())
        animation.return_value.setDuration.assert_called_once_with(250)
        animation.return_value.setEasingCurve.assert_called_once_with(module.QEasingCurve.OutQuad)
        shadow.return_value.setBlurRadius.assert_called_once_with(30)
        shadow.return_value.setOffset.assert_called_once_with(0, 8)
    def test_search_clear_preserves_filter_and_command_keyboard_contract(self):
        # Missing native clear wiring would leave a stale filter after clearing.
        name = 'macroflow.ui.qt.widgets.search'
        self.assertIsNotNone(importlib.util.find_spec(name), 'native SearchField is missing')
        search_module = importlib.import_module(name)
        self.assertTrue(issubclass(search_module.SearchField, QLineEdit))
        field = Mock()
        field.hasFocus.return_value = True
        clear, search_button, row = Mock(), Mock(), Mock()
        field._update_clear_button = search_module.SearchField._update_clear_button.__get__(field) if hasattr(search_module.SearchField, '_update_clear_button') else Mock()
        with patch.object(search_module, 'super', return_value=SimpleNamespace(__init__=lambda *args: None), create=True), \
                patch.object(search_module, 'tabler_icon', return_value=QIcon()) as icon, \
                patch.object(search_module, 'SearchButton', side_effect=[clear, search_button], create=True), \
                patch.object(search_module, 'QHBoxLayout', return_value=row, create=True):
            search_module.SearchField.__init__(field)
        self.assertEqual([entry.args[0] for entry in icon.call_args_list], ['x', 'search'])
        self.assertEqual([entry.args[0] for entry in row.addWidget.call_args_list], [clear, search_button])
        clear.clicked.connect.assert_called_once_with(field.clear)
        clear.setVisible.assert_called_once_with(False)
        update_clear = field.textChanged.connect.call_args.args[0]
        update_clear('运行')
        clear.setVisible.assert_called_with(True)
        update_clear('')
        clear.setVisible.assert_called_with(False)
        field.hasFocus.return_value = False
        update_clear('运行')
        clear.setVisible.assert_called_with(False)
        field.setTextMargins.assert_called_once_with(0, 0, 59, 0)
        clear.setFixedSize.assert_called_once_with(29, 25)
        search_button.setFixedSize.assert_called_once_with(31, 23)
        clear.setIconSize.assert_called_once_with(QSize(10, 10))
        search_button.setIconSize.assert_called_once_with(QSize(10, 10))
        for button in (clear, search_button):
            button.setFocusPolicy.assert_called_once_with(Qt.TabFocus)
            button.setStyleSheet.assert_called_once_with(search_module._SEARCH_BUTTON_STYLE)
        self.assertIn('background: transparent', search_module._SEARCH_BUTTON_STYLE)
        self.assertIn('QToolButton:hover', search_module._SEARCH_BUTTON_STYLE)
        self.assertIn('QToolButton:pressed', search_module._SEARCH_BUTTON_STYLE)
        row.setContentsMargins.assert_called_once_with(4, 4, 4, 4)
        row.setSpacing.assert_called_once_with(3)
        commands = (studio_panels.StudioCommand('run', '运行', '执行', QIcon()),
                    studio_panels.StudioCommand('logs', '日志', '页面', QIcon()))
        owner = _palette(commands)
        owner._filter('运行')
        self.assertEqual([item.data(Qt.UserRole) for item in owner.results.items], ['run'])
        # QLineEdit.clear uses its native textChanged("") signal; no custom signal.
        owner._filter('')
        self.assertEqual(owner.results.count(), 2)
        owner.eventFilter(owner.search, _key(Qt.Key_Up))
        self.assertEqual(owner.results.currentRow(), 1)
        owner.eventFilter(owner.search, _key(Qt.Key_Down))
        self.assertEqual(owner.results.currentRow(), 0)
        owner.eventFilter(owner.search, _key(Qt.Key_Return))
        owner.eventFilter(owner.search, _key(Qt.Key_Enter))
        self.assertEqual(owner.command, 'run')
        owner.accept.assert_called_once_with()
        empty = _palette(commands)
        empty._filter('unmatched')
        self.assertFalse(empty.results.visible)
        empty.empty.setVisible.assert_called_once_with(True)
        empty.eventFilter(empty.search, _key(Qt.Key_Return))
        empty.accept.assert_not_called()

    def test_buttons_keep_callback_menu_and_accessible_name(self):
        # The shell must consume native constructors, not pass legacy icon kwargs.
        self.assertIs(getattr(shell, 'migrated_button', None), common.migrated_button)
        button = Mock()
        callback = Mock()
        parent = object()
        with patch.object(common, 'QPushButton', return_value=button) as constructor:
            self.assertIs(common.standard_button('运行', callback, parent), button)
        constructor.assert_called_once_with('运行', parent)
        button.setAccessibleName.assert_called_once_with('运行')
        button.clicked.connect.assert_called_once_with(callback)
        button.clicked.connect.call_args.args[0]()
        callback.assert_called_once_with()
        menu = object()
        owner = SimpleNamespace(task_kind=None, scripts_page=Mock(), task_combo=Mock(),
            script_globals_check=Mock(), script_type_combo=Mock(), script_chapter_combo=Mock(),
            task_file_button=button, task_editors={'script': SimpleNamespace(file_menu=menu)},
            _refresh_task_picker=Mock())
        shell.MainWindow._show_task(owner, 'script')
        button.setMenu.assert_called_once_with(menu)
        self.assertIn('QPushButton#StudioStop:enabled', shell.TASK_BUTTON_STYLE)
        self.assertNotIn('hasIcon=', shell.TASK_BUTTON_STYLE)
        self.assertIn('QPushButton:disabled', theme.STYLESHEET)
        self.assertIn('QPushButton:focus', theme.STYLESHEET)

    def test_command_icon_is_qicon_without_fluent_protocol(self):
        # A QIcon has no .icon(); filtering must pass it directly to the item.
        self.assertIs(typing.get_type_hints(studio_panels.StudioCommand)['icon'], QIcon)
        command = studio_panels.StudioCommand('run', '运行', '执行', QIcon())
        owner = _palette((command,))
        owner._filter('run 执行')
        self.assertEqual(owner.results.currentItem().data(Qt.UserRole), 'run')
        self.assertEqual(owner.results.currentItem().text(), '运行  ·  执行')
        self.assertTrue(all(isinstance(icon, QIcon) for icon in shell.NAV_ICONS))

    def test_command_list_preserves_native_activation_roles_and_selection(self):
        # Click/activate must carry the stored command key and accept only once.
        self.assertIs(getattr(studio_panels, 'QListWidget', None), QListWidget)
        command = studio_panels.StudioCommand('logs', '日志', '页面', QIcon())
        owner = _palette((command,))
        owner._filter('日志')
        self.assertEqual(owner.results.currentRow(), 0)
        self.assertIsInstance(owner.results.currentItem(), QListWidgetItem)
        owner._choose(owner.results.currentItem())
        owner._choose(owner.results.currentItem())
        self.assertEqual(owner.command, 'logs')
        owner.accept.assert_called_once_with()
        self.assertIn('QListWidget::item:selected', theme.STYLESHEET)
        self.assertIn('QListWidget::item:hover', theme.STYLESHEET)
        # Exercise the constructor's actual signal registration without a QWidget.
        owner = _palette((command,))
        owner.setWindowTitle = owner.setObjectName = owner.setAttribute = owner.resize = Mock()
        parent = Mock()
        parent.width.return_value, parent.height.return_value = 820, 480
        with patch.object(studio_panels, 'super', return_value=SimpleNamespace(__init__=lambda *args: None), create=True), \
                patch.object(studio_panels, 'QVBoxLayout', return_value=Mock()), \
                patch.object(studio_panels, 'SearchField', return_value=owner.search), \
                patch.object(studio_panels, 'QListWidget', return_value=owner.results), \
                patch.object(studio_panels, 'CommandItemDelegate', create=True) as delegate, \
                patch.object(studio_panels, 'QLabel', return_value=owner.empty):
            studio_panels.CommandPalette.__init__(owner, (command,), parent)
        owner.results.setItemDelegate.assert_called_once_with(delegate.return_value)
        delegate.assert_called_once_with(owner.results)
        owner.results.itemClicked.connect.assert_called_once_with(owner._choose)
        owner.results.itemActivated.connect.assert_called_once_with(owner._choose)


    def test_migrated_buttons_retain_growth_without_changing_native_defaults(self):
        # Fixed silently shrinks grid/card rows; only migrated Fluent calls opt in.
        self.assertIn('horizontal_policy', inspect.signature(common.standard_button).parameters)
        button = Mock()
        with patch.object(common, 'QPushButton', return_value=button):
            common.standard_button('既有原生按钮')
            button.setSizePolicy.assert_called_with(QSizePolicy.Fixed, QSizePolicy.Fixed)
            common.standard_button('查看', horizontal_policy=QSizePolicy.Minimum)
            button.setSizePolicy.assert_called_with(QSizePolicy.Minimum, QSizePolicy.Fixed)
        primary = Mock()
        with patch.object(common, 'super', return_value=SimpleNamespace(__init__=lambda *a: None), create=True):
            common.PrimaryButton.__init__(primary, '运行', horizontal_policy=QSizePolicy.Minimum)
        primary.setSizePolicy.assert_called_once_with(QSizePolicy.Minimum, QSizePolicy.Fixed)
        root = Path(__file__).resolve().parents[1] / 'src/macroflow/ui/qt'
        for name in ('app.py', 'task_workbench.py', 'module_editor.py', 'pages/plugins.py'):
            tree = ast.parse((root / name).read_text(encoding='utf-8'))
            for call in ast.walk(tree):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
                    continue
                if call.func.id not in ('standard_button', 'PrimaryButton'):
                    continue
                if name == 'module_editor.py' and not (call.args and isinstance(call.args[0], ast.Constant)
                                                       and call.args[0].value in ('识别测试', '试测截图', '保存模块')):
                    continue
                if name == 'pages/plugins.py' and not (call.args and isinstance(call.args[0], ast.Constant)
                                                       and call.args[0].value == '预检参数'):
                    continue
                policies = [kw.value for kw in call.keywords if kw.arg == 'horizontal_policy']
                with self.subTest(file=name, line=call.lineno):
                    self.assertEqual(len(policies), 1)
                    self.assertIsInstance(policies[0], ast.Attribute)
                    self.assertEqual(policies[0].attr, 'Minimum')

    def test_search_clear_is_trailing_and_requires_nonempty_focused_text(self):
        from macroflow.ui.qt.widgets import search
        # The trailing native layout retains clear-before-search ordering and focus rules.
        field = Mock()
        field._clear_button = Mock()
        self.assertTrue(hasattr(search.SearchField, 'focusInEvent'))
        self.assertTrue(hasattr(search.SearchField, '_update_clear_button'))
        for name in ('_update_clear_button', 'focusInEvent', 'focusOutEvent'):
            setattr(field, name, getattr(search.SearchField, name).__get__(field))
        with patch.object(search, 'super', return_value=SimpleNamespace(
                focusInEvent=lambda e: None, focusOutEvent=lambda e: None), create=True):
            field.text.return_value = '日志'
            field.hasFocus.return_value = False
            field._update_clear_button('日志')
            field._clear_button.setVisible.assert_called_with(False)
            field.hasFocus.return_value = True
            field.focusInEvent(object())
            field._clear_button.setVisible.assert_called_with(True)
            field.focusOutEvent(object())
            field._clear_button.setVisible.assert_called_with(False)
            field.text.return_value = ''
            field.focusInEvent(object())
            field._clear_button.setVisible.assert_called_with(False)

    def test_command_delegate_retains_pixel_font_and_vertical_margins(self):
        # Widget point-size roles do not substitute the result row's 13px font.
        delegate_type = getattr(studio_panels, 'CommandItemDelegate', None)
        self.assertIsNotNone(delegate_type, 'native command row delegate is missing')
        owner = SimpleNamespace()
        option = SimpleNamespace(font=QFont(), palette=Mock())
        index = Mock()
        index.data.return_value = None
        native = SimpleNamespace(initStyleOption=Mock(), sizeHint=Mock(return_value=QSize(120, 24)))
        with patch.object(studio_panels, 'super', return_value=native, create=True), \
                patch.object(studio_panels, 'QFontMetrics', return_value=object()):
            delegate_type.initStyleOption(owner, option, index)
            size = delegate_type.sizeHint(owner, option, index)
        self.assertEqual(option.font.pixelSize(), 13)
        self.assertEqual(option.font.family(), 'Microsoft YaHei UI')
        self.assertEqual(size, QSize(120, 28))
        native.initStyleOption.assert_called_once_with(option, index)

    def test_command_delegate_paints_round_selection_and_side_indicator(self):
        delegate_type = getattr(studio_panels, 'CommandItemDelegate', None)
        self.assertIsNotNone(delegate_type, 'native command row delegate is missing')
        # Paint with a native rect and spy painter; no QWidget/QPixmap/platform.
        base = SimpleNamespace(paint=Mock())
        owner = SimpleNamespace(initStyleOption=Mock(), parent=Mock(), _pressed_row=-1)
        owner.parent.return_value.horizontalScrollBar.return_value.value.return_value = 0
        for state, expected_color, expected_shapes in (
                (QStyle.State_Enabled | QStyle.State_Selected, QColor('#152D3B'), 2),
                (QStyle.State_Enabled | QStyle.State_MouseOver, QColor(255, 255, 255, 26), 1),
                (QStyle.State_Enabled | QStyle.State_Selected | QStyle.State_MouseOver, QColor('#152D3B'), 2),
                (QStyle.State_Enabled, None, 0)):
            with self.subTest(state=state):
                option = SimpleNamespace(rect=QRect(0, 10, 200, 32), state=state)
                painter = Mock()
                base.paint.reset_mock()
                with patch.object(studio_panels, 'super', return_value=base, create=True), \
                        patch.object(studio_panels, 'QStyleOptionViewItem', side_effect=copy.copy):
                    delegate_type.paint(owner, painter, option, Mock())
                self.assertEqual(option.rect, QRect(0, 10, 200, 32))
                calls = painter.drawRoundedRect.call_args_list
                self.assertEqual(len(calls), expected_shapes)
                if expected_color:
                    self.assertEqual(calls[0].args, (QRectF(0, 12, 200, 28), 7, 7))
                    self.assertEqual(painter.setBrush.call_args_list[0].args[0], expected_color)
                if state & QStyle.State_Selected:
                    self.assertEqual(calls[1].args[0].width(), 3)
                    self.assertEqual(calls[1].args[1:], (1.5, 1.5))
                    self.assertEqual(painter.setBrush.call_args_list[1].args[0], QColor('#6AD4E8'))
                painted_option = base.paint.call_args.args[1]
                self.assertEqual(painted_option.rect, QRect(0, 12, 200, 28))
                self.assertFalse(painted_option.state & (QStyle.State_Selected | QStyle.State_MouseOver))
                painter.save.assert_called_once_with()
                painter.restore.assert_called_once_with()

    def test_settings_tint_provenance_records_actual_pinned_upstream_bytes(self):
        # Source URL hashes refer to raw upstream bytes, never the tinted local asset.
        path = Path(__file__).resolve().parents[1] / 'src/macroflow/ui/assets/tabler/SOURCES.json'
        source = json.loads(path.read_text(encoding='utf-8'))
        entry = next(row for row in source['files'] if row['file'] == 'settings-text.svg')
        self.assertEqual(entry['upstream_sha256'],
                         'ef9cf42d822c00b4fad5bc5eeceddd4e1ec3774bb7ddd09891d0fba274bc3e95')
        self.assertIn('newline', entry['modification'])

    def test_approved_menu_icons_have_pinned_provenance_and_unchanged_native_geometry(self):
        import hashlib
        import xml.etree.ElementTree as ET
        assets = Path(__file__).resolve().parents[1] / 'src/macroflow/ui/assets/tabler'
        source = json.loads((assets / 'SOURCES.json').read_text(encoding='utf-8'))
        expected = {
            'cut': '44b8992321eec304e9a18a81a765ce220ef30426b984074d67e53640ecbb9418',
            'copy': '3a455a299db4ec939fd0473d15c81c1d3f30f65dec81a7de816317c989b06073',
            'clipboard': '46bcd71c2d4a42d8ad6c59ef07a9cfce09af42843aac908a0829c3bdfb44d8ae',
            'arrow-back-up': '42a20a833068ac155cc2e3a4176a9e80a918cc62c8bf48d3f826a2c47bde739d',
        }
        for name, upstream_hash in expected.items():
            path = assets / (name + '.svg')
            self.assertTrue(path.is_file(), 'approved menu icon is still absent: ' + name)
            entry = next((row for row in source['files'] if row['file'] == path.name), None)
            self.assertIsNotNone(entry)
            self.assertEqual(entry['upstream_sha256'], upstream_hash)
            self.assertEqual(entry['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertIn('/61253b1946364dd4bb187b423eb43ff5b52ed8fd/', entry['source'])
            transformed = path.read_text(encoding='utf-8')
            upstream = transformed.replace('stroke="#ffffff"', 'stroke="currentColor"')
            self.assertEqual(hashlib.sha256(upstream.encode('utf-8')).hexdigest(), upstream_hash)
            root = ET.fromstring(transformed)
            self.assertEqual(root.attrib['viewBox'], '0 0 24 24')
            self.assertEqual(root.attrib['stroke'], '#ffffff')


if __name__ == '__main__':
    unittest.main()
