"""Native table behavior at model/event boundaries; no QWidget construction."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch, call

from PySide6.QtCore import QEvent, QItemSelection, QItemSelectionModel, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtWidgets import QSizePolicy, QStyle

from macroflow.services.session import WorkflowSession
from macroflow.ui.qt import controls, models
from macroflow.ui.qt.pages import workflows
from macroflow.ui.qt.widgets import reorder_table


def style_rule(selector):
    """Read an exact scoped QSS declaration block, not unrelated global rules."""
    import re
    from macroflow.ui.qt.theme import STYLESHEET
    result = {}
    stylesheet = re.sub(r'/\*.*?\*/', '', STYLESHEET, flags=re.DOTALL)
    for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', stylesheet):
        if selector in [part.strip() for part in selectors.strip().split(',')]:
            result.update((key.strip(), value.strip()) for key, value in
                          (declaration.split(':', 1) for declaration in body.split(';') if ':' in declaration))
    return result


class NativeTableTests(unittest.TestCase):
    def setUp(self):
        self.session = WorkflowSession.new()
        for name in ('A', 'B', 'C'):
            self.session.add_step({'kind': 'script', 'script': name})
        self.model = models.WorkflowTableModel(self.session)
        self.selection = QItemSelectionModel(self.model)
        self.selection.select(QItemSelection(self.model.index(0, 0), self.model.index(1, 7)),
                              QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def table_type(self):
        table = getattr(reorder_table, 'SelectionTableView', None)
        self.assertIsNotNone(table, 'native selection table is not implemented')
        return table

    def event(self, kind, button=Qt.LeftButton, point=QPoint(20, 15)):
        return SimpleNamespace(type=lambda: kind, button=lambda: button,
                               position=lambda: SimpleNamespace(toPoint=lambda: point))

    def test_checkbox_release_changes_once_without_losing_multiselection(self):
        table = self.table_type()
        changed = []
        self.model.stepEnabledChanged.connect(changed.append)
        delegate = workflows.WorkflowItemDelegate()
        view = SimpleNamespace(selectionModel=lambda: self.selection,
                               itemDelegateForIndex=lambda index: delegate,
                               visualRect=lambda index: QRect(0, 0, 60, 30))
        # Selected/current and unselected checkboxes both edit only their own value.
        for row, after_press, after_release in ((0, [], [0]), (2, [0], [0, 2])):
            index = self.model.index(row, self.model.ENABLED_COLUMN)
            self.selection.setCurrentIndex(self.model.index(0, 0), QItemSelectionModel.NoUpdate)
            for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
                event = self.event(kind)
                flags = table.selectionCommand(view, index, event)
                self.selection.select(index, flags | QItemSelectionModel.Rows)
                workflows.WorkflowItemDelegate.editorEvent(delegate, event, self.model,
                    SimpleNamespace(rect=QRect(0, 0, 60, 30), state=QStyle.State_Enabled), index)
                self.assertEqual(changed, after_press if kind == QEvent.MouseButtonPress else after_release)
                self.assertEqual([i.row() for i in self.selection.selectedRows()], [0, 1])
            self.assertFalse(self.session.steps[row]['enabled'])
        self.assertTrue(self.session.steps[1].get('enabled', True))

    def test_checkbox_hit_boundary_uses_the_same_painted_rectangle(self):
        table = self.table_type()
        from macroflow.ui.qt.widgets.table import TableItemDelegate
        option = SimpleNamespace(rect=QRect(0, 0, 60, 30))
        rect = TableItemDelegate.check_rect(option.rect)
        self.assertEqual((rect.x(), rect.width(), rect.height()), (15, 19, 19))
        delegate = workflows.WorkflowItemDelegate()
        view = SimpleNamespace(selectionModel=lambda: self.selection,
                               itemDelegateForIndex=lambda index: delegate,
                               visualRect=lambda index: option.rect)
        index = self.model.index(0, self.model.ENABLED_COLUMN)
        for point, inside in ((rect.topLeft(), True), (rect.bottomRight(), True),
                              (rect.bottomRight() + QPoint(1, 0), False)):
            event = self.event(QEvent.MouseButtonRelease, point=point)
            base = SimpleNamespace(selectionCommand=Mock(return_value=QItemSelectionModel.ClearAndSelect))
            with patch('macroflow.ui.qt.widgets.table.super', return_value=base, create=True):
                command = table.selectionCommand(view, index, event)
            self.assertEqual(command, QItemSelectionModel.NoUpdate if inside else QItemSelectionModel.ClearAndSelect)
            before = bool(self.session.steps[0].get('enabled', True))
            workflows.WorkflowItemDelegate.editorEvent(delegate, event, self.model,
                SimpleNamespace(rect=option.rect, state=QStyle.State_Enabled), index)
            self.assertEqual(bool(self.session.steps[0]['enabled']), not before if inside else before)

    def test_right_click_preserves_selected_range(self):
        table = self.table_type()
        view = SimpleNamespace(selectionModel=lambda: self.selection)
        for row, expected in ((1, [0, 1]), (2, [2])):
            index = self.model.index(row, 2)
            for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
                base = SimpleNamespace(selectionCommand=Mock(return_value=QItemSelectionModel.ClearAndSelect))
                with patch('macroflow.ui.qt.widgets.table.super', return_value=base, create=True):
                    flags = table.selectionCommand(view, index, self.event(kind, Qt.RightButton))
                self.selection.select(index, flags | QItemSelectionModel.Rows)
                self.assertEqual([i.row() for i in self.selection.selectedRows()], expected)

    def test_checkbox_keyboard_disabled_and_double_click_keep_original_edit_contract(self):
        delegate = workflows.WorkflowItemDelegate()
        option = SimpleNamespace(rect=QRect(0, 0, 60, 30), state=QStyle.State_Enabled)
        index = self.model.index(0, self.model.ENABLED_COLUMN)
        changed = []
        self.model.stepEnabledChanged.connect(changed.append)
        for event in (self.event(QEvent.MouseButtonDblClick),
                      self.event(QEvent.MouseButtonRelease, Qt.RightButton),
                      SimpleNamespace(type=lambda: QEvent.KeyPress, key=lambda: Qt.Key_Return)):
            delegate.editorEvent(event, self.model, option, index)
        self.assertEqual(changed, [])
        space = SimpleNamespace(type=lambda: QEvent.KeyPress, key=lambda: Qt.Key_Space)
        self.assertTrue(delegate.editorEvent(space, self.model, option, index))
        self.assertEqual(changed, [0])
        self.assertFalse(self.session.steps[0]['enabled'])
        self.model.set_enable_editable(False)
        self.assertFalse(delegate.editorEvent(space, self.model, option, index))
        self.assertEqual(changed, [0])

    def test_tab_index_maps_routes_and_count_titles_without_rebinding(self):
        change = getattr(workflows.WorkflowsPage, '_section_changed', None)
        self.assertIsNotNone(change, 'native tab-index routing is not implemented')
        steps, globals_page = object(), object()
        current = [steps]
        sections = Mock(currentWidget=lambda: current[0])
        sections.setCurrentWidget.side_effect = lambda widget: current.__setitem__(0, widget)
        page = Mock(session=self.session, steps_card=steps, global_section=globals_page,
                    sections=sections, embedded=False)
        for index in (0, 1, 1, 0):
            change(page, index)
        self.assertEqual(sections.setCurrentWidget.call_args_list, [call(globals_page), call(steps)])
        self.session.add_step({'kind': 'global_module'})
        workflows.WorkflowsPage._update_header(page)
        self.assertEqual(page.section_pivot.setTabText.call_args_list,
                         [call(0, '步骤 (3)'), call(1, '全局模块 (1)')])
        page._bind_session.assert_not_called()
        self.assertIs(page.session, self.session)

    def test_log_table_explicit_no_smooth_mode_is_native(self):
        from tests.test_qt_smooth_scroll import Area, SmoothWheelTests
        area = Area()
        area.property = lambda name: False if name == 'studio_smooth_scroll' else None
        event = SmoothWheelTests.event(self)
        app = SimpleNamespace(property=lambda name: False)
        with patch.object(controls.QApplication, 'instance', return_value=app), \
                patch.object(controls, 'QScrollArea', Area), \
                patch.object(controls, 'QPropertyAnimation') as animation:
            self.assertFalse(controls.smooth_wheel(area, event))
        animation.assert_not_called()

    def test_tabs_keep_minimum_layout_and_full_count_titles(self):
        page = Mock(embedded=False)
        names = ('Card', 'QHBoxLayout', 'WorkflowTabs', 'QLabel', 'QWidget',
                 'QStackedWidget', '_workflow_button')
        boundaries = {name: Mock() for name in names}
        with patch.multiple(workflows, **boundaries):
            workflows.WorkflowsPage._build_sections(page)
        tabs = page.section_pivot
        self.assertEqual(tabs.addTab.call_args_list, [call('步骤'), call('全局模块')])
        tabs.currentChanged.connect.assert_called_once_with(page._section_changed)
        tabs.setCurrentIndex.assert_called_once_with(0)
        tabs.setSizePolicy.assert_called_once_with(QSizePolicy.Minimum, QSizePolicy.Minimum)
        tabs.setUsesScrollButtons.assert_called_once_with(False)
        tabs.setElideMode.assert_called_once_with(Qt.ElideNone)
        self.assertEqual(page.sections.addWidget.call_args_list,
                         [call(page.steps_card), call(page.global_section)])

    def test_native_table_owner_does_not_borrow_a_temporary_style(self):
        table = self.table_type()
        view = Mock()
        native = SimpleNamespace(__init__=Mock())
        with patch('macroflow.ui.qt.widgets.table.super', return_value=native, create=True):
            table.__init__(view)
        view.setStyle.assert_not_called()
        view.setShowGrid.assert_called_once_with(False)
        view.setMouseTracking.assert_called_once_with(True)
        view.verticalHeader().setDefaultSectionSize.assert_called_once_with(38)

    def test_reorder_press_chain_still_reaches_native_selection_and_release(self):
        table = self.table_type()
        observed = []
        view = SimpleNamespace(run_column=6, viewport=Mock(return_value=Mock()),
                               indexAt=lambda position: self.model.index(0, 2))
        event = self.event(QEvent.MouseButtonPress)
        native = SimpleNamespace(mousePressEvent=lambda e: observed.append(('press', e)),
                                 mouseReleaseEvent=lambda e: observed.append(('release', e)))
        reorder_base = SimpleNamespace(mousePressEvent=lambda e: table.mousePressEvent(view, e))
        with patch('macroflow.ui.qt.widgets.table.super', return_value=native, create=True), \
                patch.object(reorder_table, 'super', return_value=reorder_base, create=True):
            reorder_table._RowReordering.mousePressEvent(view, event)
            self.assertEqual(view._press, QPoint(20, 15))
            self.assertEqual(view._pressed_row, 0)
            table.mouseReleaseEvent(view, event)
        self.assertEqual(observed, [('press', event), ('release', event)])
        self.assertEqual(view._pressed_row, -1)

    def test_foreign_table_drop_cannot_cross_workflow_sections(self):
        view = SimpleNamespace(_drag_rows=[0], rowsDropped=Mock())
        event = SimpleNamespace(source=lambda: object(), ignore=Mock())
        reorder_table._RowReordering.dropEvent(view, event)
        event.ignore.assert_called_once_with()
        view.rowsDropped.emit.assert_not_called()

    def test_native_row_paint_preserves_geometry_states_and_original_option(self):
        self.table_type()
        from macroflow.ui.qt.widgets import table
        from PySide6.QtGui import QColor, QBrush
        # Native value objects, mocked painter/style only: never construct a widget.
        index = self.model.index(0, 0)
        view = SimpleNamespace(_hover_row=0, _pressed_row=-1,
            horizontalScrollBar=lambda: SimpleNamespace(value=lambda: 0),
            horizontalHeader=lambda: SimpleNamespace(visualIndex=lambda column: column),
            isColumnHidden=lambda column: False,
            visualRect=lambda cell: QRect(cell.column() * 60, 0, 60, 30),
            selectionModel=lambda: self.selection, style=lambda: style)
        style = Mock()
        source = SimpleNamespace(rect=QRect(0, 0, 60, 30),
            state=QStyle.State_Enabled | QStyle.State_Selected | QStyle.State_MouseOver,
            features=0, backgroundBrush=QBrush(), palette=Mock())
        original = QRect(source.rect)
        painter = Mock()
        delegate = SimpleNamespace(parent=lambda: view, initStyleOption=lambda opt, idx: None,
            row_background=lambda cell, selected, hovered, pressed: QColor(255, 255, 255, 25))
        with patch.object(table, 'QStyleOptionViewItem', side_effect=lambda opt: SimpleNamespace(**vars(opt))):
            table.TableItemDelegate.paint(delegate, painter, source, index)
        rectangles = [c.args for c in painter.drawRoundedRect.call_args_list]
        self.assertEqual(rectangles[0], (QRectF(4, 2, 532, 26), 5, 5))
        self.assertEqual(rectangles[1], (QRectF(4, 9, 3, 12), 1.5, 1.5))
        self.assertEqual(painter.setBrush.call_args_list[0].args[0], QColor(255, 255, 255, 25))
        painted = style.drawControl.call_args.args[1]
        self.assertFalse(painted.state & (QStyle.State_Selected | QStyle.State_MouseOver))
        self.assertEqual(source.rect, original)
        self.assertTrue(source.state & QStyle.State_Selected)
        painter.save.assert_called_once_with()
        painter.restore.assert_called_once_with()

    def test_checkbox_paint_passes_hit_rectangle_and_states_to_native_drawing(self):
        from macroflow.ui.qt.widgets import table
        from PySide6.QtGui import QBrush
        index = self.model.index(0, self.model.ENABLED_COLUMN)
        style = Mock()
        view = SimpleNamespace(_hover_row=-1, _pressed_row=-1,
            isColumnHidden=lambda column: column in (1, 3),
            visualRect=lambda cell: QRect(cell.column() * 60, 0, 60, 30), style=lambda: style)
        source = SimpleNamespace(rect=QRect(300, 0, 60, 30), state=QStyle.State_Enabled,
            features=table.QStyleOptionViewItem.HasCheckIndicator, backgroundBrush=QBrush())
        delegate = SimpleNamespace(parent=lambda: view, initStyleOption=lambda opt, idx: None,
            row_background=lambda *args: QBrush(), check_rect=table.TableItemDelegate.check_rect)
        # Cache the native feature before replacing only the option constructor.
        option_type = table.QStyleOptionViewItem
        copied = Mock(side_effect=lambda opt: SimpleNamespace(**vars(opt)))
        copied.HasCheckIndicator = option_type.HasCheckIndicator
        from PySide6.QtGui import QColor
        for state, background, outline in (
                (Qt.Checked, QColor('#6AD4E8'), QColor('#6AD4E8')),
                (Qt.Unchecked, QColor(0, 0, 0, 26), QColor(255, 255, 255, 142))):
            self.model.setData(index, state, Qt.CheckStateRole)
            with patch.object(table, 'QStyleOptionViewItem', copied), \
                    patch.object(table, 'draw_check_indicator') as draw:
                painter = Mock()
                table.TableItemDelegate.paint(delegate, painter, source, index)
            draw.assert_called_once_with(painter, QRect(315, 5, 19, 19), state, background, outline)
        self.assertFalse(style.drawControl.call_args.args[1].features & option_type.HasCheckIndicator)
        self.assertTrue(source.features & option_type.HasCheckIndicator)

    def test_table_font_and_margin_preserve_owner_font_scale(self):
        from PySide6.QtGui import QFont, QPalette
        from macroflow.ui.qt.widgets import table
        font = QFont('Microsoft YaHei UI', 11)
        delegate = SimpleNamespace(parent=lambda: SimpleNamespace(font=lambda: font))
        option = SimpleNamespace(palette=QPalette())
        native = SimpleNamespace(initStyleOption=Mock(), sizeHint=Mock(return_value=QSize(120, 25)))
        with patch.object(table, 'super', return_value=native, create=True), \
                patch.object(table, 'QFontMetrics', return_value='scaled metrics'):
            table.TableItemDelegate.initStyleOption(delegate, option, self.model.index(0, 0))
            size = table.TableItemDelegate.sizeHint(delegate, option, self.model.index(0, 0))
        self.assertEqual(option.font, font)
        self.assertEqual(option.fontMetrics, 'scaled metrics')
        self.assertEqual(size, QSize(120, 29))

    def test_table_default_and_model_foreground_preserve_text_and_highlighted_text(self):
        from PySide6.QtGui import QBrush, QColor, QFont, QPalette, QStandardItemModel
        from macroflow.ui.qt.widgets import table
        owner_palette = QPalette()
        owner_palette.setColor(QPalette.Text, QColor('#EDF4FC'))
        owner_palette.setColor(QPalette.HighlightedText, QColor('#EDF4FC'))
        font = QFont('Microsoft YaHei UI', 11)
        delegate = SimpleNamespace(parent=lambda: SimpleNamespace(font=lambda: font))
        model = QStandardItemModel(1, 1)
        index = model.index(0, 0)
        for foreground, expected in ((None, '#ffffff'), (QColor('#c76a28'), '#c76a28'),
                                     (QBrush(QColor('#87bdd1')), '#87bdd1')):
            model.setData(index, foreground, Qt.ForegroundRole)
            for selected in (False, True):
                state = QStyle.State_Enabled | (QStyle.State_Selected if selected else QStyle.State_None)
                option = SimpleNamespace(palette=QPalette(owner_palette), state=state)
                with patch.object(table, 'super', return_value=SimpleNamespace(initStyleOption=Mock()), create=True), \
                        patch.object(table, 'QFontMetrics', return_value=object()):
                    table.TableItemDelegate.initStyleOption(delegate, option, index)
                self.assertEqual(option.palette.color(QPalette.Text), QColor(expected))
                self.assertEqual(option.palette.color(QPalette.HighlightedText), QColor(expected))
                self.assertEqual(option.state, state)
                self.assertEqual(option.font, font)
        # Only the migrated cell option changes; the original owner/app palette does not.
        self.assertEqual(owner_palette.color(QPalette.Text), QColor('#EDF4FC'))
        self.assertEqual(owner_palette.color(QPalette.HighlightedText), QColor('#EDF4FC'))

    def test_migrated_workflow_buttons_keep_callback_icon_and_minimum_policy(self):
        from PySide6.QtGui import QIcon
        callback, icon = Mock(), QIcon()
        for primary in (False, True):
            with self.subTest(primary=primary), patch.object(workflows, 'migrated_button') as make:
                button = workflows._workflow_button('编辑', callback, icon=icon, primary=primary)
                make.assert_called_once_with('编辑', callback, icon=icon, primary=primary)
                self.assertIs(button, make.return_value)

    def test_log_selection_keeps_its_accent_fill_and_workflow_keeps_state_tints(self):
        from PySide6.QtGui import QBrush, QColor
        from macroflow.ui.qt import log_highlighter, theme
        from macroflow.ui.qt.widgets.table import TableItemDelegate
        row_background = getattr(TableItemDelegate, 'row_background', None)
        self.assertIsNotNone(row_background, 'native row backgrounds do not preserve the log selection fill')
        workflow = workflows.WorkflowItemDelegate()
        log = log_highlighter.LogItemDelegate()
        index = self.model.index(0, 0)
        for selected, hovered, pressed, alpha in (
                (False, False, False, 0), (False, True, False, 12), (False, False, True, 9),
                (True, False, False, 17), (True, True, False, 25), (True, False, True, 15)):
            self.assertEqual(workflow.row_background(index, selected, hovered, pressed),
                             QBrush(QColor(255, 255, 255, alpha)))
            expected = QColor(theme.PALETTE.accent_soft) if selected else QColor(255, 255, 255, alpha)
            self.assertEqual(log.row_background(index, selected, hovered, pressed), QBrush(expected))

    def test_workflow_tabs_keep_padding_text_states_and_centered_round_marker(self):
        from PySide6.QtGui import QColor
        tabs = getattr(workflows, 'WorkflowTabs', None)
        self.assertIsNotNone(tabs, 'workflow tabs still use the full-width generic underline')
        option = SimpleNamespace(currentIndex=lambda: 1, height=lambda: 28, _marker=QRectF(117, 25, 16, 3),
            tabRect=lambda index: QRect(70, 0, 110, 28))
        painter = Mock()
        with patch.object(workflows, 'super', return_value=Mock(), create=True), \
                patch.object(workflows, 'QPainter', return_value=painter):
            tabs.paintEvent(option, object())
        painter.drawRoundedRect.assert_called_once_with(QRectF(117, 25, 16, 3), 1.5, 1.5)
        painter.setBrush.assert_called_once_with(QColor('#6AD4E8'))
        base = style_rule('QTabBar#WorkflowSections::tab')
        self.assertEqual(base.get('padding'), '5px 12px')
        self.assertEqual(base.get('color'), 'white')
        self.assertEqual(base.get('border'), 'none')
        self.assertEqual(base.get('font-weight'), '400')
        for state, color in ((':selected', 'white'), (':selected:hover', 'rgba(255, 255, 255, 0.63)'),
                             (':selected:pressed', 'rgba(255, 255, 255, 0.53)'),
                             (':!selected:pressed', 'rgba(255, 255, 255, 0.75)')):
            self.assertEqual(style_rule('QTabBar#WorkflowSections::tab' + state).get('color'), color)

    def test_only_migrated_page_checkboxes_keep_original_size_and_state_colors(self):
        page_check = getattr(controls, 'PageCheckBox', None)
        self.assertIsNotNone(page_check, 'migrated page checkbox still uses the 12px native default')
        fake = Mock()
        with patch.object(controls, 'super', return_value=Mock(), create=True):
            page_check.__init__(fake, '自动滚动')
        fake.setObjectName.assert_called_once_with('PageOption')
        rule = style_rule('QCheckBox#PageOption')
        for key, value in (('spacing', '8px'), ('min-height', '22px'), ('min-width', '28px'),
                           ('margin-left', '1px'), ('color', 'white')):
            self.assertEqual(rule.get(key), value)
        self.assertEqual(style_rule('QCheckBox#PageOption::indicator').get('width'), '18px')
        self.assertEqual(style_rule('QCheckBox#PageOption::indicator').get('height'), '18px')
        self.assertEqual(style_rule('QCheckBox#PageOption:disabled').get('color'), 'rgba(255, 255, 255, 0.36)')
        colors = getattr(controls, 'page_checkbox_colors', None)
        self.assertIsNotNone(colors)
        from PySide6.QtGui import QColor
        for checked, enabled, hovered, pressed, background, border in (
                (False, True, False, False, (0, 0, 0, 26), (255, 255, 255, 141)),
                (False, True, True, False, (255, 255, 255, 11), (255, 255, 255, 141)),
                (False, True, True, True, (255, 255, 255, 18), (255, 255, 255, 40)),
                (False, False, True, True, (0, 0, 0, 0), (255, 255, 255, 41)),
                (True, True, False, False, '#6AD4E8', '#6AD4E8'),
                (True, True, True, False, '#8CE0F0', '#8CE0F0'),
                (True, True, True, True, '#4EBCD2', '#4EBCD2'),
                (True, False, True, True, (255, 255, 255, 41), (0, 0, 0, 0))):
            fill, outline = colors(checked, enabled, hovered, pressed)
            self.assertEqual(fill, QColor(*background) if isinstance(background, tuple) else QColor(background))
            self.assertEqual(outline, QColor(*border) if isinstance(border, tuple) else QColor(border))
        # Existing native controls retain their separate 12px indicator.
        self.assertEqual(style_rule('QCheckBox::indicator').get('width'), '12px')

    def test_table_checkbox_paint_keeps_rounded_outline_and_legacy_color_states(self):
        draw = getattr(controls, 'draw_check_indicator', None)
        self.assertIsNotNone(draw, 'table checkbox still paints the square application primitive')
        from PySide6.QtGui import QColor
        painter = Mock()
        draw(painter, QRect(15, 5, 19, 19), Qt.Checked, QColor('#6AD4E8'), QColor('#6AD4E8'))
        painter.drawRoundedRect.assert_called_once_with(QRectF(15, 5, 19, 19), 4.5, 4.5)
        painter.setBrush.assert_any_call(QColor('#6AD4E8'))
        self.assertEqual(painter.setPen.call_args_list[0].args[0], QColor('#6AD4E8'))
        painter.save.assert_called_once_with()
        painter.restore.assert_called_once_with()

    def test_page_checkbox_paint_retains_native_label_focus_and_18px_state_drawing(self):
        from PySide6.QtGui import QColor
        option = SimpleNamespace(state=QStyle.State_MouseOver | QStyle.State_Sunken)
        style = Mock()
        style.subElementRect.return_value = QRect(1, 2, 18, 18)
        owner = SimpleNamespace(initStyleOption=Mock(), style=lambda: style,
                                checkState=lambda: Qt.Checked)
        painter = Mock()
        with patch.object(controls, 'QStyleOptionButton', return_value=option), \
                patch.object(controls, 'QPainter', return_value=painter), \
                patch.object(controls, 'draw_check_indicator') as draw:
            controls.PageCheckBox.paintEvent(owner, object())
        owner.initStyleOption.assert_called_once_with(option)
        style.drawControl.assert_called_once_with(QStyle.CE_CheckBox, option, painter, owner)
        style.subElementRect.assert_called_once_with(QStyle.SE_CheckBoxIndicator, option, owner)
        draw.assert_called_once_with(painter, QRect(1, 2, 18, 18), Qt.Checked,
                                    QColor(255, 255, 255, 41), QColor(0, 0, 0, 0), enabled=False)

    def test_project_check_glyph_preserves_partial_disabled_and_unchecked_states(self):
        from PySide6.QtGui import QColor
        for state, elements in ((Qt.Unchecked, 0), (Qt.PartiallyChecked, 2), (Qt.Checked, 3)):
            painter = Mock()
            controls.draw_check_indicator(painter, QRect(1, 2, 18, 18), state,
                QColor('#6AD4E8'), QColor('#6AD4E8'), enabled=False)
            painter.drawRoundedRect.assert_called_once_with(QRectF(1, 2, 18, 18), 4.5, 4.5)
            if elements:
                path = painter.drawPath.call_args.args[0]
                self.assertEqual(path.elementCount(), elements)
                painter.setOpacity.assert_called_once_with(0.8)
                self.assertEqual(painter.setPen.call_args.args[0].color(), QColor('black'))
            else:
                painter.drawPath.assert_not_called()
                painter.setOpacity.assert_not_called()
            painter.restore.assert_called_once_with()

    def test_workflow_marker_animates_stretch_then_slide_and_handles_interruption(self):
        method = getattr(workflows.WorkflowTabs, '_animate_marker', None)
        self.assertIsNotNone(method, 'tab route changes still teleport the marker')
        first, second = Mock(), Mock()
        owner = SimpleNamespace(_marker=QRectF(10, 25, 16, 3), _marker_target=QRectF(10, 25, 16, 3),
            _marker_animation=Mock(), _marker_phases=(first, second), isVisible=lambda: True,
            _marker_rect=lambda index: QRectF(110 if index else 10, 25, 16, 3),
            _set_marker=Mock(), _motion_reduced=lambda: False)
        method(owner, 1)
        first.setStartValue.assert_called_once_with(QRectF(10, 25, 16, 3))
        first.setEndValue.assert_called_once_with(QRectF(10, 25, 116, 3))
        second.setStartValue.assert_called_once_with(QRectF(10, 25, 116, 3))
        second.setEndValue.assert_called_once_with(QRectF(110, 25, 16, 3))
        owner._marker_animation.start.assert_called_once_with()
        method(owner, 1)
        self.assertEqual(owner._marker_animation.start.call_count, 1)
        owner._marker = QRectF(10, 25, 80, 3)
        method(owner, 0)
        first.setStartValue.assert_called_with(QRectF(10, 25, 80, 3))
        owner._motion_reduced = lambda: True
        method(owner, 1)
        owner._set_marker.assert_called_with(QRectF(110, 25, 16, 3))

    def test_workflow_marker_phase_timing_easing_and_lifecycle_are_preserved(self):
        phases = [Mock(), Mock()]
        owner = Mock()
        with patch.object(workflows, 'super', return_value=Mock(), create=True), \
                patch.object(workflows, 'QSequentialAnimationGroup') as group, \
                patch.object(workflows, 'QVariantAnimation', side_effect=phases):
            workflows.WorkflowTabs.__init__(owner)
        for phase, duration in zip(phases, (200, 400)):
            phase.setDuration.assert_called_once_with(duration)
            self.assertEqual(phase.setEasingCurve.call_args.args[0].type(), workflows.QEasingCurve.BezierSpline)
            phase.valueChanged.connect.assert_called_once_with(owner._set_marker)
            group.return_value.addAnimation.assert_any_call(phase)
        owner.currentChanged.connect.assert_called_once_with(owner._animate_marker)
        owner.currentIndex.return_value = 1
        owner._marker_rect.return_value = QRectF(100, 25, 16, 3)
        workflows.WorkflowTabs._settle_marker(owner)
        owner._marker_animation.stop.assert_called_once_with()
        owner._set_marker.assert_called_once_with(QRectF(100, 25, 16, 3))

    def test_check_glyph_uses_original_simple_centerlines_and_thickness(self):
        from PySide6.QtGui import QColor
        painter = Mock()
        controls.draw_check_indicator(painter, QRect(0, 0, 3500, 3500), Qt.Checked,
                                      QColor('white'), QColor('white'))
        pen = painter.setPen.call_args.args[0]
        self.assertAlmostEqual(pen.widthF(), 170.67, places=2)
        path = painter.drawPath.call_args.args[0]
        self.assertEqual([(round(path.elementAt(i).x, 2), round(path.elementAt(i).y, 2)) for i in range(3)],
                         [(785.33, 1768.0), (1382.67, 2365.33), (2662.67, 1085.33)])

    def test_migrated_tables_keep_local_transparent_surfaces_and_header_edges(self):
        table = self.table_type()
        owner = Mock()
        with patch('macroflow.ui.qt.widgets.table.super', return_value=Mock(), create=True):
            table.__init__(owner)
        owner.setObjectName.assert_called_once_with('StudioTable')
        base = style_rule('QTableView#StudioTable')
        self.assertEqual(base.get('background'), 'transparent')
        self.assertEqual(base.get('border'), '1px solid rgba(255, 255, 255, 21)')
        self.assertEqual(base.get('selection-background-color'), 'transparent')
        header = style_rule('QTableView#StudioTable QHeaderView::section')
        self.assertEqual(header.get('background'), 'transparent')
        self.assertEqual(header.get('color'), 'rgb(203, 203, 203)')
        self.assertEqual(header.get('border'), '1px solid rgba(255, 255, 255, 21)')
        horizontal = style_rule('QTableView#StudioTable QHeaderView::section:horizontal')
        self.assertEqual(horizontal.get('height'), '23px')
        self.assertEqual(horizontal.get('border-top'), 'none')
        self.assertEqual(horizontal.get('border-left'), 'none')
        self.assertEqual(horizontal.get('border-right'), 'none')
        self.assertEqual(style_rule('QTableView#StudioTable QHeaderView').get('background'), 'transparent')
        self.assertEqual(style_rule('QTableView').get('background'), '#171F2B')
