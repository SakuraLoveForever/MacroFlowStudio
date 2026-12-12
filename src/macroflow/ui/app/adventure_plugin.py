"""Chapter checkboxes and drag ordering for background adventure room joining."""
import tkinter as tk
import ttkbootstrap as ttk

from macroflow.execution.adventure_plugin import (AdventureRoomPlugin, load_selection, save_selection,
                                                 current_adventure_config, save_adventure_workflow_config)
from macroflow.execution.adventure_recovery import SERVERS
from macroflow.ui.dialogs.base import (
    ModalDialog, fit_scrollable_window_to_content, scrollable_dialog_body,
)
from .base import pad, px


def get_adventure_plugin(app):
    plugin = app.__dict__.get('_adventure_room_plugin')
    if plugin is None:
        plugin = AdventureRoomPlugin(app, paused=lambda: bool(getattr(app.__dict__.get('player'), 'paused', False)))
        app._adventure_room_plugin = plugin
        app.root.bind('<Destroy>', lambda event: plugin.close() if event.widget is app.root else None, add='+')
    return plugin


def run_adventure_workflow(app, config):
    """Own a continuous adventure step until workflow stop or a plugin failure."""
    from macroflow.execution.player import (AdvanceToNextWorkflowStep, EndCurrentScriptRepeatRequest, EndCurrentScriptRequest,
                                           GuardJumpRequest, JumpToCurrentScriptLastAction,
                                           PlaybackStopped)
    if app.workflow_stop.is_set() or app.player.stop_event.is_set():
        return
    plugin = get_adventure_plugin(app)
    config = current_adventure_config()
    plugin.start(chapters=config['chapters'], stay_minutes=config.get('stay_minutes', 7),
                 min_peer_level=config.get('min_peer_level', 60),
                 peer_level_enabled=config.get('peer_level_enabled', True),
                 peer_vip_enabled=config.get('peer_vip_enabled', True),
                 min_peer_vip=config.get('min_peer_vip', 7),
                 room_only=True, auto_restart=False,
                 stall_seconds=config['stall_seconds'], server_id=config['server_id'],
                 private_desktop=config.get('private_desktop', False),
                 hide_after_battle=config.get('hide_after_battle', False))
    previous = None
    abandoned = False
    try:
        while not app.workflow_stop.is_set() and not app.player.stop_event.is_set():
            app.player.wait_while_paused()
            if app.workflow_stop.is_set() or app.player.stop_event.is_set():
                return
            app._workflow_heartbeat()
            hit = app._evaluate_global_guards()
            if hit is not None:
                try:
                    app.player.handle_guard_hit(hit)
                except (EndCurrentScriptRequest, EndCurrentScriptRepeatRequest, JumpToCurrentScriptLastAction,
                        AdvanceToNextWorkflowStep, GuardJumpRequest) as request:
                    # 冒险步骤没有下一步可跳、也没有可结束的脚本段落：处理段要求
                    # 结束时必须真的停下来，否则请求被吞掉、冒险继续后台挂机。
                    raise RuntimeError(
                        f'冒险挂机：全局检测处理段要求{type(request).__name__}，'
                        '冒险步骤无法跳转，已停止'
                    ) from None
            state = plugin.snapshot()
            if app.workflow_stop.is_set() or app.player.stop_event.is_set():
                return
            if not state['running']:
                raise RuntimeError(
                    f'冒险自动进房已停止（已加载 {int(state.get("room_count") or 0)} 个房间）：{state["status"]}',
                )
            message = f'已加载 {int(state.get("room_count") or 0)} 个房间 · {state["status"]}'
            if message != previous:
                app._ui(app._set_execution_progress, f'冒险挂机 · {message} · F12 停止工作流')
                previous = message
            app.workflow_stop.wait(.2)
    except PlaybackStopped:
        if not (app.workflow_stop.is_set() or app.player.stop_event.is_set()):
            abandoned = True
            raise
    finally:
        if abandoned:
            # Unwound by a global restart: the old room is abandoned, not returned to.
            plugin.stop_without_return(abandon=True)
        else:
            plugin.stop()


class AdventureRoomDialog(ModalDialog):
    def __init__(self, parent, app, *, workflow=False, config=None):
        super().__init__(parent, '冒险自动进房', width=740, height=560 if workflow else 820, defer_show=True)
        self.for_workflow = workflow
        self.plugin = None if workflow else get_adventure_plugin(app)
        self.job = None
        self.dragged = None
        from macroflow.execution.adventure_rooms import load_catalog
        chapters = ({int(chapter['id']): chapter for chapter in load_catalog()['chapters']}
                    if workflow else self.plugin.session.policy.chapters)
        (order, selected, minutes, min_peer_level, auto_restart, stall_seconds, server_id,
         private_desktop, hide_after_battle, peer_vip_enabled, min_peer_vip, peer_level_enabled,
         difficulty_ids) = load_selection(
            list(chapters))
        if workflow:
            config = current_adventure_config()
        if config is not None:
            selected = list(config['chapters'])
            minutes, min_peer_level = config['stay_minutes'], config['min_peer_level']
        order = sorted(chapters)
        self.selected = set(selected)
        self.chapters = chapters
        self.status = tk.StringVar(master=self)
        self.link = tk.StringVar(master=self)
        self.save_status = tk.StringVar(master=self)
        self.stay_minutes = tk.StringVar(master=self, value=f'{minutes:g}')
        self.min_peer_level = tk.StringVar(master=self, value=str(min_peer_level))
        self.auto_restart = tk.BooleanVar(master=self, value=auto_restart)
        self.private_desktop = tk.BooleanVar(master=self, value=private_desktop)
        self.hide_after_battle = tk.BooleanVar(master=self, value=hide_after_battle)
        self.peer_vip_enabled, self.min_peer_vip = peer_vip_enabled, min_peer_vip
        self.peer_level_enabled = peer_level_enabled
        self.stall_seconds = tk.StringVar(master=self, value=str(stall_seconds))
        self.server = tk.StringVar(master=self, value=SERVERS[server_id])
        # 内容按 pack 顺序顶到底排下来，小屏或高 DPI 下必然超过一屏：放进带滚动
        # 条的 Canvas 里，底部按钮行先按 side='bottom' 占位，屏幕再矮也点得到。
        body, _form_canvas, form_scrollbar = scrollable_dialog_body(self, padding=14)
        ttk.Label(body, text='勾选要挂机的章节，按住章节名上下拖动调整先后顺序。',
                  wraplength=px(680)).pack(anchor='w')
        ttk.Label(body, text='飞升 → 专家7～专家1 → 噩梦 → 困难 → 普通；新纪主线同难度倍率从大到小。',
                  wraplength=px(680), style='Muted.TLabel').pack(anchor='w', pady=pad(4, 0))
        ttk.Label(body, text='自动跳过不符合条件的房间；达到停留时间后等待本局结算再换房。',
                  wraplength=px(680), style='Muted.TLabel').pack(anchor='w', pady=pad(4, 10))
        grid = ttk.Frame(body)
        grid.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(grid, columns=('checked', 'order', 'chapter'), show='headings', height=11,
                                 selectmode='browse')
        for key, title, width in [('checked', '选择', 60), ('order', '顺序', 60), ('chapter', '章节', 480)]:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=px(width), anchor='w' if key == 'chapter' else 'center', stretch=key == 'chapter')
        bar = ttk.Scrollbar(grid, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side='left', fill='both', expand=True)
        bar.pack(side='right', fill='y')
        for key in order:
            self.tree.insert('', 'end', iid=str(key))
            self.redraw_row(str(key))
        self.renumber()
        self.tree.bind('<Button-1>', self.press, add='+')
        self.tree.bind('<B1-Motion>', self.drag, add='+')
        self.tree.bind('<ButtonRelease-1>', self.release, add='+')
        self.tree.bind('<space>', self.toggle_keyboard, add='+')
        options = ttk.Frame(body)
        options.pack(fill='x', pady=pad(7, 8))
        ttk.Button(options, text='全选', command=lambda: self.select_all(True), style='Ghost.TButton').pack(side='left')
        ttk.Button(options, text='全不选', command=lambda: self.select_all(False), style='Ghost.TButton').pack(side='left')
        ttk.Label(options, textvariable=self.save_status, style='Muted.TLabel').pack(side='right')
        # 说明文字换到控件下方单独一行：原来跟控件挤在同一行里，720 宽的窗口
        # 放不下，右侧说明直接被裁掉（「显示不全」）。
        if not workflow:
            advanced = ttk.Frame(body)
            server = ttk.Frame(advanced)
            server.pack(fill='x', pady=pad(0, 8))
            server_row = ttk.Frame(server)
            server_row.pack(fill='x')
            ttk.Label(server_row, text='游戏区服').pack(side='left')
            control = ttk.Combobox(server_row, values=list(SERVERS.values()), state='readonly',
                                   textvariable=self.server, width=16)
            control.pack(side='left', padx=pad(8, 5))
            control.bind('<<ComboboxSelected>>', lambda event: self.save(), add='+')
            ttk.Label(server, text='默认双线一区；启动时自动检测并接续流程', style='Muted.TLabel').pack(anchor='w')
        timeout = ttk.Frame(body)
        timeout.pack(fill='x', pady=pad(0, 10))
        timeout_row = ttk.Frame(timeout)
        timeout_row.pack(fill='x')
        ttk.Label(timeout_row, text='房间最长停留时间').pack(side='left')
        control = ttk.Spinbox(timeout_row, from_=1 / 60, to=10080, increment=0.5,
                              textvariable=self.stay_minutes, width=8, command=self.save)
        control.pack(side='left', padx=pad(8, 5))
        control.bind('<FocusOut>', lambda event: self.save(), add='+')
        control.bind('<Return>', lambda event: self.save(), add='+')
        ttk.Label(timeout_row, text='分钟').pack(side='left')
        ttk.Label(timeout, text='默认 7 分钟，可填小数；从进房成功开始计时',
                  style='Muted.TLabel').pack(anchor='w')
        peer_level = ttk.Frame(body)
        peer_level.pack(fill='x', pady=pad(0, 5))
        peer_level_row = ttk.Frame(peer_level)
        peer_level_row.pack(fill='x')
        ttk.Label(peer_level_row, text='队友最低冒险等级').pack(side='left')
        control = ttk.Spinbox(peer_level_row, from_=1, to=10000, increment=1,
                              textvariable=self.min_peer_level, width=8, command=self.save)
        control.pack(side='left', padx=pad(8, 5))
        control.bind('<FocusOut>', lambda event: self.save(), add='+')
        control.bind('<Return>', lambda event: self.save(), add='+')
        ttk.Label(peer_level_row, text='级').pack(side='left')
        ttk.Label(peer_level, text='默认 60 级，不含自己', style='Muted.TLabel').pack(anchor='w')
        ttk.Label(body, text='其他玩家全部低于此等级时退出，资料未就绪先等待。只剩自己时等待超过10秒，无人加入则退出。',
                  wraplength=px(680), style='Muted.TLabel').pack(anchor='w', pady=pad(0, 10))
        if not workflow:
            ttk.Button(body, text='高级设置', command=lambda: advanced.pack_forget()
                       if advanced.winfo_manager() else advanced.pack(fill='x')).pack(anchor='w')
            recovery = ttk.Frame(advanced)
            recovery.pack(fill='x', pady=pad(0, 5))
            ttk.Checkbutton(recovery, text='卡住后自动重启游戏', variable=self.auto_restart,
                            command=self.save).pack(side='left')
            ttk.Label(recovery, text='    加载/过渡卡住时限').pack(side='left')
            control = ttk.Spinbox(recovery, from_=20, to=1800, increment=5,
                                  textvariable=self.stall_seconds, width=6, command=self.save)
            control.pack(side='left', padx=pad(5, 5))
            control.bind('<FocusOut>', lambda event: self.save(), add='+')
            control.bind('<Return>', lambda event: self.save(), add='+')
            ttk.Label(recovery, text='秒（20～1800，默认 90）').pack(side='left')
            private = ttk.Frame(advanced)
            private.pack(fill='x', pady=pad(0, 5))
            ttk.Checkbutton(private, text='使用私有桌面', variable=self.private_desktop,
                            command=self.save).pack(side='left')
            ttk.Checkbutton(advanced, text='原生桌面：进入战斗后自动隐藏窗口（默认关闭）',
                            variable=self.hide_after_battle, command=self.save).pack(anchor='w')
            ttk.Label(advanced, text='默认不勾选：游戏在普通桌面运行。勾选后游戏窗口在独立后台桌面隐藏运行，可按 F7 显示/隐藏。'
                                 '进房回包不代表 Unity 已就绪；检测到客户端选择 Flash 时会停止并报错。',
                      wraplength=px(680), style='Muted.TLabel').pack(anchor='w', pady=pad(0, 10))
            ttk.Label(advanced, text='启动会先检查游戏当前进度：没有客户端才启动游戏，已在大厅就接续当前进度，正在战斗则等待本局结束。入口按「资讯叉叉、精彩活动叉叉、聊天」的顺序清理遮挡，再点冒险板块并识别冒险首页；优先后台点击，无法完成时会显示并激活游戏，正常进入冒险首页后再后台进房。游戏窗口默认在普通桌面；私有桌面无法读取入口时会停止并提示。客户端卡死会自动重启，次数不设上限；登录失效或验证码会停止并提示，F12 可取消。',
                      wraplength=px(680), style='Muted.TLabel').pack(anchor='w', pady=pad(0, 5))
        if not workflow:
            ttk.Label(body, textvariable=self.link, wraplength=px(680)).pack(anchor='w')
        ttk.Label(body, textvariable=self.status, wraplength=px(580 if workflow else 680)).pack(anchor='w', pady=pad(5, 8))
        # 说明文字先按 side='bottom' 占位，按钮行再占位：这样按钮始终压在
        # 内容之上、说明文字之下，窗口被压扁时先裁说明而不是按钮。
        ttk.Label(body, text=('使用冒险插件的共享配置，保存此处设置也会更新插件；执行时读取最新配置，F12 停止整个工作流。' if workflow else
                             '区服、章节、顺序、停留时间和队友等级自动保存；修改后下次开始生效。关闭设置窗口会继续后台混房，F12 可停止。'),
                  wraplength=px(680), style='Muted.TLabel').pack(side='bottom', anchor='w', pady=pad(8, 0))
        buttons = ttk.Frame(body)
        buttons.pack(side='bottom', fill='x')
        self.start_button = ttk.Button(buttons, text='保存步骤' if workflow else '启动',
                                      command=self.accept_workflow if workflow else self.start, bootstyle='success')
        self.start_button.pack(side='left')
        if workflow:
            ttk.Button(buttons, text='取消', command=self.destroy).pack(side='right')
            self.save_status.set('执行到此步骤后持续挂机；F12 停止整个工作流')
        else:
            ttk.Button(buttons, text='显示/隐藏游戏（F7）', command=self.toggle_display).pack(side='left', padx=pad(8, 0))
            ttk.Button(buttons, text='停止（F12）', command=self.plugin.stop, bootstyle='danger-outline').pack(side='right')
        fit_scrollable_window_to_content(self, parent, body, form_scrollbar, align_top=True)
        self.bind('<Destroy>', self.destroyed, add='+')
        if not workflow:
            self.refresh()

    def redraw_row(self, item):
        key = int(item)
        chapter = self.chapters[key]
        label = f'第 {key} 章 · {chapter["name"]}'
        if chapter['map_type'] == 27:
            label += '（新纪主线）'
        self.tree.item(item, values=('☑' if key in self.selected else '☐', self.tree.index(item) + 1, label))

    def renumber(self):
        for item in self.tree.get_children():
            self.redraw_row(item)

    def press(self, event):
        item = self.tree.identify_row(event.y)
        self.dragged = None
        if not item:
            return
        if self.tree.identify_column(event.x) == '#1':
            self.toggle(item)
            return 'break'
        self.dragged = item

    def toggle(self, item):
        key = int(item)
        if key in self.selected:
            self.selected.remove(key)
        else:
            self.selected.add(key)
        self.redraw_row(item)
        self.save()

    def toggle_keyboard(self, event):
        if self.tree.focus():
            self.toggle(self.tree.focus())
        return 'break'

    def drag(self, event):
        if not self.dragged:
            return
        target = self.tree.identify_row(event.y)
        if target and target != self.dragged:
            self.tree.move(self.dragged, '', self.tree.index(target))
        if event.y < px(25):
            self.tree.yview_scroll(-1, 'units')
        elif event.y > self.tree.winfo_height() - px(20):
            self.tree.yview_scroll(1, 'units')

    def release(self, event):
        if self.dragged:
            self.dragged = None
            self.renumber()
            self.save()

    def select_all(self, enabled):
        self.selected = set(self.chapters) if enabled else set()
        self.renumber()
        self.save()

    def save(self):
        if self.for_workflow:
            self.save_status.set('步骤设置将在「保存步骤」后写入工作流')
            return
        order = [int(i) for i in self.tree.get_children()]
        try:
            save_selection(order, [key for key in order if key in self.selected],
                           stay_minutes=self.stay_minutes.get(), min_peer_level=self.min_peer_level.get(),
                           peer_level_enabled=self.peer_level_enabled,
                           auto_restart=self.auto_restart.get(), stall_seconds=self.stall_seconds.get(),
                           server_id=self.selected_server_id(),
                           private_desktop=self.private_desktop.get(),
                           hide_after_battle=self.hide_after_battle.get(),
                           peer_vip_enabled=self.peer_vip_enabled, min_peer_vip=self.min_peer_vip)
            self.save_status.set('已保存')
        except (OSError, ValueError) as exc:
            self.save_status.set(f'保存失败：{exc}')

    def selected_server_id(self):
        name = self.server.get()
        for server_id, label in SERVERS.items():
            if name == label:
                return server_id
        raise ValueError('请选择列表中的有效区服')

    def accept_workflow(self):
        from macroflow.execution.adventure_rooms import stay_minutes_value, min_peer_level_value
        try:
            chapters = [int(i) for i in self.tree.get_children() if int(i) in self.selected]
            if not chapters:
                raise ValueError('请至少勾选一个章节')
            self.result = dict(chapters=chapters, stay_minutes=stay_minutes_value(self.stay_minutes.get()),
                               min_peer_level=min_peer_level_value(self.min_peer_level.get()))
            self.result = save_adventure_workflow_config(self.result)
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))
            return
        self.destroy()

    def start(self):
        self.save()
        try:
            self.plugin.start([int(i) for i in self.tree.get_children() if int(i) in self.selected],
                              stay_minutes=self.stay_minutes.get(), min_peer_level=self.min_peer_level.get(),
                              peer_level_enabled=self.peer_level_enabled,
                              auto_restart=self.auto_restart.get(), stall_seconds=self.stall_seconds.get(),
                              server_id=self.selected_server_id(),
                              private_desktop=self.private_desktop.get(),
                              hide_after_battle=self.hide_after_battle.get(),
                              peer_vip_enabled=self.peer_vip_enabled, min_peer_vip=self.min_peer_vip)
        except (RuntimeError, ValueError) as exc:
            self.plugin.session.status = str(exc)
            self.status.set(str(exc))

    def toggle_display(self):
        self.status.set(self.plugin.toggle_game_desktop())
        if self.job is not None:
            self.after_cancel(self.job)
        self.refresh()

    def refresh(self):
        state = self.plugin.snapshot()
        link = (f'已接入冒险频道 · 已同步 {state["room_count"]} 个房间' if state['connected'] else
                '已挂接游戏大厅 · 正在识别连接' if state['pid'] is not None else '等待游戏大厅启动')
        if state['running'] and state['remaining_seconds'] is not None:
            minutes, seconds = divmod(int(state['remaining_seconds']), 60)
            link += f' · 本房剩余 {minutes:02}:{seconds:02} 后自动返回'
        link += f'\n当前状态：{state["page_label"]} · 本次重启 {state["restart_count"]}/2'
        if state['running']:
            if state.get('game_visible'):
                link += '\n游戏界面已显示，按 F7 隐藏'
            elif state.get('game_desktop'):
                link += '\n游戏界面在后台隐藏运行，按 F7 显示'
            elif state.get('private_desktop'):
                link += '\n接管的游戏在前台运行，F7 只切换后台桌面窗口'
            else:
                link += '\n游戏窗口在普通桌面显示（未使用私有桌面）'
        settlement = state.get('settlement')
        if settlement and settlement not in state['status']:
            link += '\n' + settlement
        if state['recovery_error']:
            link += '\n自动重启不可用：' + state['recovery_error']
        if state['login_cache_status']:
            link += '\n' + state['login_cache_status']
        self.link.set(link)
        self.status.set(state['status'])
        self.start_button.configure(state='disabled' if state['running'] and not self.for_workflow else 'normal')
        self.job = self.after(400, self.refresh)

    def destroyed(self, event):
        if event.widget is self and self.job is not None:
            self.after_cancel(self.job)
            self.job = None


def open_adventure_plugin(app):
    AdventureRoomDialog(app.root, app).show()
