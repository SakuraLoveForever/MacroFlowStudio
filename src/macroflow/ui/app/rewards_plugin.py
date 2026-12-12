"""冒险日志 / 月卡福利领取：后台发协议，不点界面（与仓库一键开启同一套挂接）。"""
import threading
import tkinter as tk

import ttkbootstrap as ttk

from macroflow.execution.lobby_rewards import DEFAULT_TIMEOUT, LobbyRewards
from macroflow.ui.dialogs.base import ModalDialog
from .base import pad, px

REFRESH_INTERVAL = 500


class RewardsDialog(ModalDialog):
    def __init__(self, parent, app):
        super().__init__(parent, '冒险日志 / 月卡福利', width=620, height=380, defer_show=True)
        self.app = app
        self._rows = None
        self.rewards = LobbyRewards()
        app._lobby_rewards = self.rewards
        self.job = None
        self.status = tk.StringVar(master=self, value='正在寻找游戏大厅')
        self.summary = tk.StringVar(master=self, value='')
        body = ttk.Frame(self, padding=px(14))
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='后台直接发领取请求，按服务器确认逐个继续，不需要点冒险日志或月卡界面。',
                  wraplength=px(580)).pack(anchor='w')
        ttk.Label(body, text=('事件库列表只在大厅登录时下发；若打开本窗口时没准备好，请在大厅退出登录再登录一次。'),
                  wraplength=px(580), style='Muted.TLabel').pack(anchor='w', pady=pad(5, 10))
        ttk.Label(body, textvariable=self.status).pack(anchor='w')
        ttk.Label(body, textvariable=self.summary).pack(anchor='w', pady=pad(8, 6))
        self.listbox = tk.Listbox(body, height=8, borderwidth=0, highlightthickness=0,
                                  background='#0F1B22', foreground='#E7F0F4')
        self.listbox.pack(fill='both', expand=True)
        controls = ttk.Frame(body)
        controls.pack(fill='x', pady=pad(12, 8))
        self.free_button = ttk.Button(controls, text='领取全部免费事件', command=self.claim_all,
                                      bootstyle='success')
        self.free_button.pack(side='left')
        self.month_button = ttk.Button(controls, text='领取月卡福利', command=self.claim_month,
                                       bootstyle='success')
        self.month_button.pack(side='left', padx=pad(8, 0))
        ttk.Button(controls, text='刷新列表', command=self.refresh_list,
                   bootstyle='secondary-outline').pack(side='left')
        self.bind('<Destroy>', self.destroyed, add='+')
        app.root.bind('<Destroy>', self.root_destroyed, add='+')
        threading.Thread(target=self.rewards.watch_lobby, name='MacroFlowRewardsWatch',
                         daemon=True).start()
        self.refresh()

    def claim_all(self):
        # 客户端 gainForFree 只领服务器列表第 1 条，领完自动补位，所以一律领下标 0；
        # 界面上的选中行不作数（那是 id 字段，不是下标）。
        self._run(self.rewards.claim_all_free_events, (), '正在领取免费事件')

    def claim_month(self):
        self._run(self.rewards.claim_month_card, (), '正在领取月卡福利')

    def refresh_list(self):
        self._run(self.rewards.refresh, (), '正在刷新事件库')

    def _run(self, target, args, label):
        self._busy(self.free_button, self.month_button)
        self.status.set(label + '，F12 可停止')

        def work():
            try:
                target(*args)
            except Exception as exc:
                self.rewards.messages.append(str(exc))

        # 领取本身在后台线程等服务器确认，主线程继续轮询快照。
        threading.Thread(target=work, name='MacroFlowRewardsClaim', daemon=True).start()

    def _busy(self, *buttons):
        def done():
            for button in buttons:
                button.configure(state='normal')
        for button in buttons:
            button.configure(state='disabled')
        self.after(REFRESH_INTERVAL, done)

    def refresh(self):
        while self.rewards.messages:
            self.status.set(self.rewards.messages.pop(0))
        snap = self.rewards.snapshot()
        bridge = self.rewards.bridge
        pid = getattr(bridge, 'pid', None)
        if pid is None:
            self.status.set(f'状态：等待游戏大厅进程；{snap["reason"]}')
        elif getattr(bridge, 'socket', None) is None:
            self.status.set(f'状态：已挂接大厅 PID {pid}，等待业务连接')
        self.summary.set(f'{snap["event_count"]} 个免费事件待领；{snap["reason"]}')
        rows = [f'{index}. {event.get("name") or "未命名事件"}'
                for index, event in enumerate(snap['events'])]
        if rows != getattr(self, '_rows', None):
            self.listbox.delete(0, 'end')
            for row in rows:
                self.listbox.insert('end', row)
            self._rows = rows
        self.free_button.configure(state='normal' if snap['ready'] else 'disabled')
        self.month_button.configure(state='normal' if snap['ready'] else 'disabled')
        self.job = self.after(REFRESH_INTERVAL, self.refresh)

    def root_destroyed(self, event):
        if event.widget is self.app.root:
            self.rewards.close()

    def destroyed(self, event):
        if event.widget is self:
            if self.job is not None:
                self.after_cancel(self.job)
            self.rewards.close()
            if self.app.__dict__.get('_lobby_rewards') is self.rewards:
                self.app._lobby_rewards = None


def open_rewards_plugin(app):
    RewardsDialog(app.root, app).show()