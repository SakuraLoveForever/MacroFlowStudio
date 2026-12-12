"""Plugin category interactions using QtCore events and non-widget hosts."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PySide6.QtCore import Qt, QEvent, QPointF
from PySide6.QtGui import QMouseEvent, QKeyEvent
from macroflow.ui.qt.pages import plugins


def heading(expanded=True):
    item = Mock()
    item.data.return_value = True
    item.isExpanded.return_value = expanded
    item.setExpanded.side_effect = lambda value: setattr(item.isExpanded, 'return_value', value)
    return item


class PluginCategoryTests(unittest.TestCase):
    def test_header_mouse_click_toggles_once_and_double_click_is_not_second_toggle(self):
        item = heading()
        tree = Mock()
        tree.itemAt.return_value = item
        event = QMouseEvent(QEvent.MouseButtonPress, QPointF(15, 8), QPointF(15, 8), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        with patch.object(plugins, 'super', return_value=Mock(), create=True) as base:
            plugins._PluginTree.mousePressEvent(tree, event)
            self.assertFalse(item.isExpanded())
            item.setExpanded.assert_called_once_with(False)
            base().mousePressEvent.assert_not_called()
            plugins._PluginTree.mouseDoubleClickEvent(tree, event)
            item.setExpanded.assert_called_once_with(False)

    def test_header_keyboard_uses_tree_semantics(self):
        for key, expected in [(Qt.Key_Space, False),(Qt.Key_Return,False),(Qt.Key_Left,False),(Qt.Key_Right,True)]:
            with self.subTest(key=key):
                item = heading()
                tree = Mock()
                tree.currentItem.return_value = item
                event = QKeyEvent(QEvent.KeyPress,key,Qt.NoModifier)
                plugins._PluginTree.keyPressEvent(tree,event)
                self.assertEqual(item.isExpanded(),expected)

    def test_header_focus_does_not_clear_business_selection_or_details(self):
        page = SimpleNamespace(selected_plugin_key='active',_catalog_rows={'active':Mock()})
        plugins.PluginsPage._selection_changed(page,heading())
        self.assertEqual(page.selected_plugin_key,'active')

    def test_search_expands_and_clearing_restores_manual_collapsed_state(self):
        item = heading(False)
        row = Mock(category='tools',description='description')
        row.title_label.accessibleName.return_value='plugin'
        row.item.isHidden.return_value=False
        page = SimpleNamespace(_category_headers={'tools':item},_catalog_rows={'p':row},
            selected_plugin_key='p', search_edit=Mock(),category_combo=Mock(),list_heading=Mock(),
            _search_expanded=None, _search_query="")
        page.category_combo.currentText.return_value='全部'
        page.search_edit.text.return_value='plugin'
        plugins.PluginsPage._filter_plugins(page)
        self.assertTrue(item.isExpanded())
        page.search_edit.text.return_value=''
        plugins.PluginsPage._filter_plugins(page)
        self.assertFalse(item.isExpanded())
        self.assertIsNone(page._search_expanded)

class PluginCategoryExtraTests(unittest.TestCase):
    def test_plugin_click_and_key_are_forwarded_to_native_tree(self):
        item = Mock()
        item.data.return_value = None
        tree = Mock()
        tree.itemAt.return_value = item
        tree.currentItem.return_value = item
        event = QMouseEvent(QEvent.MouseButtonPress,QPointF(150,8),QPointF(150,8),Qt.LeftButton,Qt.LeftButton,Qt.NoModifier)
        key = QKeyEvent(QEvent.KeyPress,Qt.Key_Return,Qt.NoModifier)
        base = Mock()
        with patch.object(plugins, 'super', return_value=base, create=True):
            plugins._PluginTree.mousePressEvent(tree,event)
            plugins._PluginTree.keyPressEvent(tree,key)
        base.mousePressEvent.assert_called_once_with(event)
        base.keyPressEvent.assert_called_once_with(key)
        item.setExpanded.assert_not_called()

    def test_search_refresh_keeps_manual_collapse_then_restores_presearch_state(self):
        item = heading(False)
        row = Mock(category='tools',description='description')
        row.title_label.accessibleName.return_value='plugin'
        page = SimpleNamespace(_category_headers={'tools':item},_catalog_rows={'p':row},
            selected_plugin_key='p',search_edit=Mock(),category_combo=Mock(),list_heading=Mock(),
            _search_expanded=None,_search_query='')
        page.category_combo.currentText.return_value='全部'
        page.search_edit.text.return_value='plugin'
        plugins.PluginsPage._filter_plugins(page)
        item.setExpanded(False)
        item.setExpanded.reset_mock()
        plugins.PluginsPage._filter_plugins(page)
        item.setExpanded.assert_not_called()
        page.search_edit.text.return_value=''
        plugins.PluginsPage._filter_plugins(page)
        self.assertFalse(item.isExpanded())

    def test_collapsed_anchor_scrolls_to_group_without_reopening(self):
        group = heading(False)
        row = Mock(category='tools')
        group.isHidden.return_value=False
        page = SimpleNamespace(_category_headers={'tools':group},_catalog_rows={'p':row},plugin_list=Mock())
        page.plugin_list.verticalScrollBar.return_value.value.return_value=20
        plugins.PluginsPage._restore_catalog_anchor(page,('p',-5,12,None))
        page.plugin_list.scrollToItem.assert_called_once_with(group,plugins.QAbstractItemView.PositionAtTop)
        group.setExpanded.assert_not_called()

    def test_heading_paint_uses_raised_accent_arrow_bold_and_focus_without_native_branches(self):
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QColor
        option = SimpleNamespace(rect=QRect(0,0,336,38),state=plugins.QStyle.State_Open|plugins.QStyle.State_HasFocus,
            font=Mock(),fontMetrics=Mock(),text='后台入口')
        option.fontMetrics.elidedText.return_value='后台入口'
        index=Mock()
        index.data.return_value=True
        painter=Mock()
        delegate=SimpleNamespace(initStyleOption=Mock())
        with patch.object(plugins,'QStyleOptionViewItem',return_value=option):
            plugins._PluginCategoryDelegate.paint(delegate,painter,option,index)
        option.font.setBold.assert_called_once_with(True)
        painter.setBrush.assert_called_once_with(QColor(plugins.PALETTE.surface_alt))
        painter.drawRoundedRect.assert_called_once()
        painter.drawPolyline.assert_called_once()
        painter.drawText.assert_called_once()
        painter.restore.assert_called_once()

    def test_header_height_grows_with_font_metrics(self):
        from PySide6.QtCore import QSize
        option=SimpleNamespace(fontMetrics=Mock())
        option.fontMetrics.height.return_value=40
        index=Mock()
        index.data.return_value=True
        with patch.object(plugins,'super',return_value=Mock(sizeHint=Mock(return_value=QSize(20,26)))), patch.object(plugins,'QStyleOptionViewItem'):
            size=plugins._PluginCategoryDelegate.sizeHint(SimpleNamespace(),option,index)
        self.assertEqual(size.height(),58)

class NativeAutoscrollRefreshTests(unittest.TestCase):
    def make_page(self, selected='p', query=''):
        group=heading(False)
        group.isHidden.return_value=False
        child=Mock()
        child.isHidden.return_value=False
        child.data.return_value=None
        row=Mock(category='tools',item=child,description='description')
        row.title_label.accessibleName.return_value='plugin'
        row.action_box.findChildren.return_value=[]
        page=SimpleNamespace(selected_plugin_key=selected,_catalog_rows={'p':row},
            _category_headers={'tools':group},_external_keys=set(),_plugins=lambda:[],
            focusWidget=lambda:None,_capture_catalog_anchor=lambda:(None,0,0,'tools'),
            _search_expanded=None,_search_query='',search_edit=Mock(),category_combo=Mock(),
            list_heading=Mock(),plugin_list=Mock(),_selection_changed=Mock())
        page.search_edit.text.return_value=query
        page.category_combo.currentText.return_value='全部'
        page.plugin_list.currentItem.return_value=group
        def current(item):
            if item is child:
                group.setExpanded(True)
            page.plugin_list.currentItem.return_value=item
        page.plugin_list.setCurrentItem.side_effect=current
        page.plugin_list.scrollToItem.side_effect=lambda item,*_: group.setExpanded(True) if item is child else None
        page.plugin_list.verticalScrollBar.return_value.value.return_value=0
        page._filter_plugins=plugins.PluginsPage._filter_plugins.__get__(page)
        page._restore_catalog_anchor=plugins.PluginsPage._restore_catalog_anchor.__get__(page)
        return page,group,child

    def test_reload_keeps_current_heading_and_selected_child_collapsed(self):
        page,group,child=self.make_page()
        plugins.PluginsPage._reload_external(page)
        self.assertFalse(group.isExpanded())
        self.assertIs(page.plugin_list.currentItem(),group)
        self.assertEqual(page.selected_plugin_key,'p')
        page._selection_changed.assert_called_with(child)

    def test_reload_preserves_another_category_focus_without_losing_business_row(self):
        page,group,child=self.make_page()
        other=heading(False)
        other.isHidden.return_value=False
        page._category_headers['other']=other
        page.plugin_list.currentItem.return_value=other
        # The filter hides empty groups, so give this category a visible plugin.
        other_row=Mock(category='other',description='description')
        other_row.title_label.accessibleName.return_value='other plugin'
        other_row.item.isHidden.return_value=False
        page._catalog_rows['other']=other_row
        plugins.PluginsPage._reload_external(page)
        self.assertIs(page.plugin_list.currentItem(),other)
        self.assertFalse(group.isExpanded())
        page._selection_changed.assert_called_with(child)

    def test_filter_first_match_in_collapsed_group_keeps_group_collapsed(self):
        page,group,child=self.make_page(selected=None)
        plugins.PluginsPage._filter_plugins(page)
        self.assertFalse(group.isExpanded())
        self.assertIs(page.plugin_list.currentItem(),group)
        page._selection_changed.assert_called_with(child)

    def test_clear_search_does_not_reopen_restored_collapsed_group_for_first_match(self):
        page,group,child=self.make_page(selected=None)
        page._search_expanded={'tools':False}
        page._search_query='earlier no matches'
        plugins.PluginsPage._filter_plugins(page)
        self.assertFalse(group.isExpanded())
        self.assertIs(page.plugin_list.currentItem(),group)

class NativeSelectionTests(unittest.TestCase):
    def model(self):
        from PySide6.QtCore import QAbstractListModel,QModelIndex,QItemSelectionModel
        class Model(QAbstractListModel):
            def rowCount(self,parent=QModelIndex()): return 0 if parent.isValid() else 3
            def data(self,index,role=Qt.DisplayRole):
                if role==plugins._CATEGORY_ROLE: return index.row()==0
                if role==Qt.DisplayRole: return ['category','old plugin','replacement'][index.row()]
        model=Model()
        return model,QItemSelectionModel(model)

    def test_header_click_keeps_real_selection_while_current_focus_moves(self):
        from PySide6.QtCore import QItemSelectionModel
        model,selection=self.model()
        item=heading(True)
        selection.setCurrentIndex(model.index(1,0),QItemSelectionModel.ClearAndSelect)
        tree=SimpleNamespace(itemAt=lambda _:item)
        def current(item,column=0,flags=QItemSelectionModel.ClearAndSelect):
            selection.setCurrentIndex(model.index(0,column),flags)
        tree.setCurrentItem=current
        for _ in range(2):
            event=QMouseEvent(QEvent.MouseButtonPress,QPointF(15,8),QPointF(15,8),Qt.LeftButton,Qt.LeftButton,Qt.NoModifier)
            plugins._PluginTree.mousePressEvent(tree,event)
        self.assertEqual(selection.currentIndex().row(),0)
        self.assertEqual([i.row() for i in selection.selectedRows()],[1])
        self.assertTrue(item.isExpanded())

    def test_keyboard_selection_command_for_heading_keeps_previous_plugin(self):
        from PySide6.QtCore import QItemSelectionModel
        model,selection=self.model()
        selection.setCurrentIndex(model.index(1,0),QItemSelectionModel.ClearAndSelect)
        tree=SimpleNamespace()
        for key in (Qt.Key_Up,Qt.Key_Down):
            event=QKeyEvent(QEvent.KeyPress,key,Qt.NoModifier)
            flags=plugins._PluginTree.selectionCommand(tree,model.index(0,0),event)
            selection.setCurrentIndex(model.index(0,0),flags)
            self.assertEqual([i.row() for i in selection.selectedRows()],[1])
        with patch.object(plugins,'super',return_value=Mock(selectionCommand=Mock(return_value=QItemSelectionModel.ClearAndSelect))) as base:
            flags=plugins._PluginTree.selectionCommand(tree,model.index(2,0),None)
            selection.setCurrentIndex(model.index(2,0),flags)
        self.assertEqual([i.row() for i in selection.selectedRows()],[2])

    def test_detail_restore_reselects_rebuilt_child_without_moving_current(self):
        from PySide6.QtCore import QItemSelectionModel
        model,selection=self.model()
        selection.setCurrentIndex(model.index(0,0),QItemSelectionModel.NoUpdate)
        selection.select(model.index(1,0),QItemSelectionModel.ClearAndSelect)
        row=Mock(category='tools')
        row.item.data.side_effect=lambda column,role:'p' if role==Qt.UserRole else None
        row.item.isHidden.return_value=False
        row.title_label.accessibleName.return_value='plugin'
        page=Mock(selected_plugin_key='p',_catalog_rows={'p':row})
        page.plugin_list.selectionModel.return_value=selection
        page.plugin_list.clearSelection.side_effect=selection.clearSelection
        page.plugin_list.indexFromItem.return_value=model.index(2,0)
        plugins.PluginsPage._selection_changed(page,row.item)
        self.assertEqual(selection.currentIndex().row(),0)
        self.assertEqual([i.row() for i in selection.selectedRows()],[2])
        page.details.setCurrentWidget.assert_called_with(row)
        plugins.PluginsPage._selection_changed(page,None)
        self.assertFalse(selection.hasSelection())

    def test_actual_external_reload_restores_real_selection_to_new_index_without_expanding(self):
        from pathlib import Path
        from PySide6.QtCore import QItemSelectionModel
        from macroflow.core.external_plugins import ExternalPlugin
        model,selection=self.model()
        category=heading(False)
        category.isHidden.return_value=False
        old=Mock(category='本地插件',key='plugins/local.py')
        new=Mock(category='本地插件',key='plugins/local.py')
        for row in (old,new):
            row.item.data.side_effect=lambda col,role: 'plugins/local.py' if role==Qt.UserRole else None
            row.item.isHidden.return_value=False
            row.title_label.accessibleName.return_value='Local'
            row.title_label.toolTip.return_value='description'
            row.action_box.findChildren.return_value=[]
            row.description='description'
        page=Mock(selected_plugin_key=old.key,_catalog_rows={old.key:old},
            _category_headers={'本地插件':category},_external_keys={old.key},
            _search_expanded=None,_search_query='')
        page.focusWidget.return_value=None
        page._capture_catalog_anchor.return_value=(None,0,0,'本地插件')
        page.search_edit.text.return_value=''
        page.category_combo.currentText.return_value='全部'
        selection.setCurrentIndex(model.index(0,0),QItemSelectionModel.NoUpdate)
        selection.select(model.index(1,0),QItemSelectionModel.ClearAndSelect)
        page.plugin_list.currentItem.return_value=category
        page.plugin_list.selectionModel.return_value=selection
        page.plugin_list.clearSelection.side_effect=selection.clearSelection
        page.plugin_list.indexFromItem.side_effect=lambda item:model.index(2 if item is new.item else 1,0)
        def set_current(item,*args):
            index=model.index(0 if item is category else 2,0)
            if item is new.item: category.setExpanded(True)
            selection.setCurrentIndex(index,QItemSelectionModel.NoUpdate if item is category else QItemSelectionModel.ClearAndSelect)
        page.plugin_list.setCurrentItem.side_effect=set_current
        page._plugins.return_value=[ExternalPlugin(Path('plugins/local.py'),'Local','description')]
        page._filter_plugins=plugins.PluginsPage._filter_plugins.__get__(page)
        page._selection_changed=plugins.PluginsPage._selection_changed.__get__(page)
        page._add_catalog_row.side_effect=lambda row,*_:page._catalog_rows.update({row.key:row})
        with patch.object(plugins,'_PluginRow',return_value=new),patch.object(plugins,'standard_button'),patch.object(plugins,'ghost_button'):
            plugins.PluginsPage._reload_external(page)
        self.assertFalse(category.isExpanded())
        self.assertEqual(selection.currentIndex().row(),0)
        self.assertEqual([i.row() for i in selection.selectedRows()],[2])
        self.assertEqual(page.selected_plugin_key,new.key)
        page.details.setCurrentWidget.assert_called_with(new)

class CompleteNativeKeyboardGateTests(unittest.TestCase):
    """Qt6.12 SingleSelection keyPress gate and its later setSelection step.

    MoveCursor destinations are supplied (no native widget); a standalone Fusion
    QStyle object supplies the actual movement hint. Unlike the old
    review probe, this executes both selection operations and real callbacks.
    """
    def model(self):
        from PySide6.QtCore import QAbstractListModel,QModelIndex,QItemSelectionModel
        class Model(QAbstractListModel):
            def rowCount(self,parent=QModelIndex()): return 0 if parent.isValid() else 4
            def data(self,index,role=Qt.DisplayRole):
                if role==plugins._CATEGORY_ROLE:return index.row() in (0,2)
                if role==Qt.DisplayRole:return ['group A','plugin A','group B','plugin B'][index.row()]
        model=Model()
        return model,QItemSelectionModel(model)

    def run_native_key(self,key,destination,modifiers=Qt.NoModifier):
        from PySide6.QtCore import QItemSelectionModel
        model,selection=self.model()
        selection.setCurrentIndex(model.index(1,0),QItemSelectionModel.ClearAndSelect)
        if destination==1:
            selection.setCurrentIndex(model.index(0,0),QItemSelectionModel.NoUpdate)
        items=[Mock() for _ in range(4)]
        for row,item in enumerate(items):
            item.data.side_effect=lambda column,role,row=row: (row in (0,2) if role==plugins._CATEGORY_ROLE else f'p{row}' if role==Qt.UserRole else None)
        row_a,row_b=Mock(category='A'),Mock(category='B')
        row_a.item,row_b.item=items[1],items[3]
        page=Mock(selected_plugin_key='p1',_catalog_rows={'p1':row_a,'p3':row_b})
        page.plugin_list.selectionModel.return_value=selection
        page.plugin_list.indexFromItem.side_effect=lambda item:model.index(items.index(item),0)
        page.plugin_list.clearSelection.side_effect=selection.clearSelection
        selection.currentChanged.connect(lambda index,previous:plugins.PluginsPage._selection_changed(page,items[index.row()]))
        tree=SimpleNamespace(currentItem=lambda:items[selection.currentIndex().row()],style=Mock())
        # QStyle is a QObject, not a widget. No application is constructed; the
        # guarded runner still prohibits all GUI/application construction. Query
        # the hint without a QWidget; this hint ignores the widget argument.
        from PySide6.QtWidgets import QStyleFactory
        fusion=QStyleFactory.create('Fusion')
        self.assertIsNotNone(fusion)
        tree.style.return_value.styleHint.side_effect=lambda hint,opt,widget: fusion.styleHint(hint,opt,None)
        after_selection=[]
        event=QKeyEvent(QEvent.KeyPress,key,modifiers)
        def native_selection_command(index,event):
            flags=QItemSelectionModel.ClearAndSelect|QItemSelectionModel.Rows
            if event.modifiers() & Qt.ControlModifier and selection.isSelected(index):
                flags=QItemSelectionModel.Deselect|QItemSelectionModel.Rows
            return flags
        def native_key_press(event):
            index=model.index(destination,0)
            command=plugins._PluginTree.selectionCommand(tree,index,event)
            if command!=QItemSelectionModel.NoUpdate or tree.style().styleHint(plugins.QStyle.SH_ItemView_MovementWithoutUpdatingSelection,None,tree):
                selection.setCurrentIndex(index,command)
                # Qt's later setSelection(rect,command), in SingleSelection.
                selection.select(index,command)
                after_selection.append(command)
        base=SimpleNamespace(keyPressEvent=native_key_press,selectionCommand=native_selection_command)
        with patch.object(plugins,'super',return_value=base,create=True):
            plugins._PluginTree.keyPressEvent(tree,event)
        return selection,page,after_selection

    def test_actual_fusion_hint_is_true_without_application_construction(self):
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtWidgets import QStyleFactory
        before=QCoreApplication.instance()
        self.assertNotIsInstance(before,QGuiApplication)
        style=QStyleFactory.create('Fusion')
        self.assertEqual(style.styleHint(plugins.QStyle.SH_ItemView_MovementWithoutUpdatingSelection,None,None),1)
        self.assertIs(QCoreApplication.instance(),before)

    def test_native_navigation_reaches_categories_without_selection_update(self):
        for key in (Qt.Key_Up,Qt.Key_Down,Qt.Key_Home,Qt.Key_End,Qt.Key_PageUp,Qt.Key_PageDown):
            for destination in (0,2):
                for modifiers in (Qt.NoModifier,Qt.ControlModifier):
                    with self.subTest(key=key,destination=destination,modifiers=modifiers):
                        selection,page,after=self.run_native_key(key,destination,modifiers)
                        self.assertEqual(selection.currentIndex().row(),destination)
                        self.assertEqual([i.row() for i in selection.selectedRows()],[1])
                        self.assertEqual(page.selected_plugin_key,'p1')
                        self.assertEqual(len(after),1)

    def test_native_plugin_navigation_retains_single_selection_command_semantics(self):
        for key in (Qt.Key_Up,Qt.Key_Down,Qt.Key_Home,Qt.Key_End,Qt.Key_PageUp,Qt.Key_PageDown):
            for destination in (1,3):
                for modifiers in (Qt.NoModifier,Qt.ControlModifier):
                    with self.subTest(key=key,destination=destination,modifiers=modifiers):
                        selection,page,after=self.run_native_key(key,destination,modifiers)
                        self.assertEqual(selection.currentIndex().row(),destination)
                        expected=[] if destination==1 and modifiers==Qt.ControlModifier else [destination]
                        self.assertEqual([i.row() for i in selection.selectedRows()],expected)
                        self.assertEqual(page.selected_plugin_key,f'p{destination}')
                        self.assertEqual(len(after),1)

class DefaultCollapsedCategoryTests(unittest.TestCase):
    def test_first_heading_is_collapsed_and_adding_child_preserves_manual_expansion(self):
        page=SimpleNamespace(_catalog_rows={},_category_headers={},plugin_list=Mock(),
            details=Mock(),action_stack=Mock())
        row=Mock(key='first')
        row.title_label.toolTip.return_value='description'
        row.title_label.accessibleName.return_value='Plugin'
        row.detail.accessibleName.return_value='就绪'
        group=heading()
        with patch.object(plugins,'QTreeWidgetItem',side_effect=[Mock(),group,Mock()]):
            plugins.PluginsPage._add_catalog_row(page,row,'tools')
            self.assertFalse(group.isExpanded())
            group.setExpanded(True)
            group.setExpanded.reset_mock()
            other=Mock(key='second')
            other.title_label.toolTip.return_value='other'
            other.detail.accessibleName.return_value='就绪'
            plugins.PluginsPage._add_catalog_row(page,other,'tools')
            self.assertTrue(group.isExpanded())
            group.setExpanded.assert_not_called()

    def test_clearing_search_collapses_new_group_without_saved_expansion_state(self):
        existing,new=heading(False),heading(True)
        row=Mock(category='new',description='description')
        row.title_label.accessibleName.return_value='plugin'
        page=SimpleNamespace(_category_headers={'existing':existing,'new':new},_catalog_rows={'p':row},
            selected_plugin_key='p',search_edit=Mock(),category_combo=Mock(),list_heading=Mock(),
            _search_expanded={'existing':False},_search_query='plugin')
        page.search_edit.text.return_value=''
        page.category_combo.currentText.return_value='全部'
        plugins.PluginsPage._filter_plugins(page)
        self.assertFalse(existing.isExpanded())
        self.assertFalse(new.isExpanded())

if __name__=='__main__': unittest.main()
