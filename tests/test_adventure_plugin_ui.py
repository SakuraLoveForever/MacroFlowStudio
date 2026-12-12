import inspect
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

from macroflow.ui.app.adventure_plugin import AdventureRoomDialog, get_adventure_plugin


class AdventureRoomUITests(unittest.TestCase):
    def test_workflow_form_has_only_room_settings_and_no_background_session(self):
        module = 'macroflow.ui.app.adventure_plugin.'
        with ExitStack() as stack:
            stack.enter_context(patch(module + 'ModalDialog.__init__', return_value=None))
            stack.enter_context(patch(module + 'scrollable_dialog_body', return_value=(Mock(), Mock(), Mock())))
            stack.enter_context(patch(module + 'fit_scrollable_window_to_content'))
            get_plugin = stack.enter_context(patch(module + 'get_adventure_plugin'))
            stack.enter_context(patch('macroflow.execution.adventure_rooms.load_catalog', return_value={
                'chapters': [{'id': 1, 'name': '测试章节', 'map_type': 1}],
            }))
            stack.enter_context(patch(module + 'current_adventure_config', return_value={
                'chapters': [1], 'stay_minutes': 7, 'min_peer_level': 60,
            }))
            stack.enter_context(patch(module + 'load_selection', return_value=(
                [], [], 7, 60, True, 20, 1, False, False, True, 7, True, None)))
            stack.enter_context(patch(module + 'tk.StringVar'))
            stack.enter_context(patch(module + 'tk.BooleanVar'))
            widgets = {name: stack.enter_context(patch(module + 'ttk.' + name))
                       for name in ('Frame', 'Label', 'Treeview', 'Scrollbar', 'Button', 'Spinbox', 'Checkbutton', 'Combobox')}
            stack.enter_context(patch.object(AdventureRoomDialog, 'bind'))
            refresh = stack.enter_context(patch.object(AdventureRoomDialog, 'refresh'))
            AdventureRoomDialog(None, SimpleNamespace(), workflow=True)
            get_plugin.assert_not_called()
            refresh.assert_not_called()
            widgets['Combobox'].assert_not_called()
            widgets['Checkbutton'].assert_not_called()
            self.assertEqual(widgets['Spinbox'].call_count, 2)

    def test_attached_game_is_not_described_as_waiting_for_game_start(self):
        view = object.__new__(AdventureRoomDialog)
        view.for_workflow = False
        view.plugin = Mock()
        view.plugin.snapshot.return_value = dict(connected=False, room_count=0, pid=123,
                                                running=True, remaining_seconds=None, status='等待账号通信',
                                                page_label='客户端加载/切换过渡', restart_count=0, recovery_error='',
                                                login_cache_status='HandyTools 已保护当前登录缓存')
        view.link, view.status, view.start_button, view.after = Mock(), Mock(), Mock(), Mock()
        view.refresh()
        self.assertIn('已挂接游戏大厅', view.link.set.call_args.args[0])
        self.assertNotIn('等待接入', view.link.set.call_args.args[0])
        self.assertIn('客户端加载/切换过渡', view.link.set.call_args.args[0])
        self.assertIn('HandyTools', view.link.set.call_args.args[0])

    def test_dialog_reuses_background_plugin_and_root_exit_closes_it(self):
        app = SimpleNamespace(root=Mock())
        with patch('macroflow.ui.app.adventure_plugin.AdventureRoomPlugin') as factory:
            first = get_adventure_plugin(app)
            self.assertIs(first, get_adventure_plugin(app))
        factory.assert_called_once_with(app, paused=ANY)
        app.root.bind.call_args.args[1](SimpleNamespace(widget=app.root))
        first.close.assert_called_once_with()

    def test_checkbox_only_changes_selected_set_and_saves(self):
        view = object.__new__(AdventureRoomDialog)
        view.for_workflow = False
        view.tree = Mock()
        view.tree.identify_row.return_value = '2'
        view.tree.identify_column.return_value = '#1'
        view.selected = set()
        view.save = Mock()
        view.redraw_row = Mock()
        view.press(SimpleNamespace(x=1, y=1))
        self.assertEqual(view.selected, {2})
        view.save.assert_called_once()

    def test_drag_moves_row_without_toggling_checkbox(self):
        view = object.__new__(AdventureRoomDialog)
        view.for_workflow = False
        view.tree = Mock()
        view.tree.identify_row.return_value = '3'
        view.tree.index.return_value = 0
        view.tree.winfo_height.return_value = 400
        view.dragged = '2'
        view.selected = {2}
        view.drag(SimpleNamespace(y=40))
        view.tree.move.assert_called_once_with('2', '', 0)
        self.assertEqual(view.selected, {2})

    def test_custom_settings_are_saved_with_the_selected_chapter_order(self):
        view = object.__new__(AdventureRoomDialog)
        view.for_workflow = False
        view.tree = Mock()
        view.tree.get_children.return_value = ('2', '1')
        view.selected = {2}
        view.stay_minutes = Mock()
        view.stay_minutes.get.return_value = '4.5'
        view.min_peer_level = Mock()
        view.min_peer_level.get.return_value = '75'
        view.peer_level_enabled = False
        view.peer_vip_enabled, view.min_peer_vip = True, 12
        view.auto_restart, view.stall_seconds = Mock(), Mock()
        view.auto_restart.get.return_value = True
        view.stall_seconds.get.return_value = '120'
        view.private_desktop = Mock()
        view.private_desktop.get.return_value = True
        view.hide_after_battle = Mock()
        view.hide_after_battle.get.return_value = False
        view.server = Mock()
        view.server.get.return_value = '双线二区'
        view.save_status = Mock()
        with patch('macroflow.ui.app.adventure_plugin.save_selection') as save:
            view.save()
        save.assert_called_once_with([2, 1], [2], stay_minutes='4.5', min_peer_level='75', peer_level_enabled=False,
                                     auto_restart=True, stall_seconds='120', server_id=12,
                                     private_desktop=True, hide_after_battle=False,
                                     peer_vip_enabled=True, min_peer_vip=12)

    def test_start_uses_current_peer_level_and_selected_chapter_order(self):
        view = object.__new__(AdventureRoomDialog)
        view.for_workflow = False
        view.tree = Mock()
        view.tree.get_children.return_value = ('3', '1', '2')
        view.selected = {2, 3}
        view.stay_minutes = Mock()
        view.stay_minutes.get.return_value = '7'
        view.min_peer_level = Mock()
        view.min_peer_level.get.return_value = '80'
        view.peer_level_enabled = True
        view.peer_vip_enabled, view.min_peer_vip = False, 9
        view.auto_restart, view.stall_seconds = Mock(), Mock()
        view.auto_restart.get.return_value = False
        view.stall_seconds.get.return_value = '90'
        view.private_desktop = Mock()
        view.private_desktop.get.return_value = False
        view.hide_after_battle = Mock()
        view.hide_after_battle.get.return_value = False
        view.server = Mock()
        view.server.get.return_value = '双线二区'
        view.save = Mock()
        view.plugin = Mock()
        view.start()
        view.plugin.start.assert_called_once_with([3, 2], stay_minutes='7', min_peer_level='80', peer_level_enabled=True,
                                                 auto_restart=False, stall_seconds='90', server_id=12,
                                                 private_desktop=False, hide_after_battle=False,
                                                 peer_vip_enabled=False, min_peer_vip=9)
        view.save.assert_called_once_with()

    def test_saved_peer_level_is_loaded_into_editable_setting(self):
        def string_var(master, value=''):
            variable = Mock()
            variable.get.return_value = value
            variable.set.side_effect = lambda new_value: setattr(variable.get, 'return_value', new_value)
            return variable

        plugin = Mock()
        plugin.session.policy.chapters = {}
        form_scrollbar = Mock()
        module = 'macroflow.ui.app.adventure_plugin.'
        with ExitStack() as stack:
            stack.enter_context(patch(module + 'ModalDialog.__init__', return_value=None))
            stack.enter_context(patch(module + 'scrollable_dialog_body',
                                      return_value=(Mock(), Mock(), form_scrollbar)))
            stack.enter_context(patch(module + 'fit_scrollable_window_to_content'))
            stack.enter_context(patch(module + 'get_adventure_plugin', return_value=plugin))
            stack.enter_context(patch(module + 'load_selection', return_value=(
                [], [], 7, 75, True, 90, 1, False, False, True, 12, False, None)))
            stack.enter_context(patch(module + 'tk.StringVar', side_effect=string_var))
            stack.enter_context(patch(module + 'tk.BooleanVar', side_effect=string_var))
            for widget in ('Frame', 'Label', 'Treeview', 'Scrollbar', 'Button', 'Spinbox', 'Checkbutton', 'Combobox'):
                stack.enter_context(patch(module + 'ttk.' + widget))
            for method in ('bind', 'refresh'):
                stack.enter_context(patch.object(AdventureRoomDialog, method))
            view = AdventureRoomDialog(None, SimpleNamespace())
            self.assertEqual(view.min_peer_level.get(), '75')
            self.assertIs(view.peer_vip_enabled, True)
            self.assertIs(view.peer_level_enabled, False)
            self.assertEqual(view.min_peer_vip, 12)
            view.min_peer_level.set('90')
            view.tree.get_children.return_value = ()
            with patch(module + 'save_selection') as save:
                view.save()
            save.assert_called_once_with([], [], stay_minutes='7', min_peer_level='90', peer_level_enabled=False,
                                         auto_restart=True, stall_seconds='90', server_id=1,
                                         private_desktop=False, hide_after_battle=False,
                                         peer_vip_enabled=True, min_peer_vip=12)

    def test_settings_scroll_and_size_to_content_instead_of_a_fixed_box(self):
        # 固定 740×820 且不带滚动条时，高 DPI / 小屏会把底部控件裁掉（用户报告
        # 「显示不全」）：内容必须放进可滚动 Canvas，窗口按内容实际需求定尺寸。
        source = inspect.getsource(AdventureRoomDialog.__init__)
        self.assertIn('scrollable_dialog_body(', source)
        self.assertIn('fit_scrollable_window_to_content(', source)
        # pack 按顺序分配空间：屏幕放不下时最后挂的控件先被裁。选项区顶到底
        # 排成一大片，按钮若排在它后面就永远够不着。
        self.assertLess(
            source.index("buttons.pack(side='bottom'"),
            source.index("fit_scrollable_window_to_content("),
        )

    def test_option_hints_sit_on_their_own_line_so_nothing_is_cut_off(self):
        # 提示文字原来和控件挤在同一行，720 宽的窗口放不下右侧说明。
        source = inspect.getsource(AdventureRoomDialog.__init__)
        for hint in ('默认双线一区；启动时自动检测并接续流程', '默认 7 分钟，可填小数；从进房成功开始计时',
                     '默认 60 级，不含自己'):
            statements = []
            for text in source.splitlines():
                statements.append(text)
                if text.count('(') <= text.count(')'):
                    block = '\n'.join(statements)
                    if hint in block:
                        self.assertIn("anchor='w'", block, hint)
                        break
                    statements = []
            else:
                self.fail(f'未找到提示文字：{hint}')


if __name__ == '__main__':
    unittest.main()
