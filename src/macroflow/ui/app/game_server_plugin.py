"""Finite workflow step for the official background server entry URL."""
import tkinter as tk

import ttkbootstrap as ttk

from macroflow.execution.adventure_recovery import SERVERS, server_id_value
from macroflow.execution.game_server import enter_game_server
from macroflow.ui.dialogs.base import ModalDialog, pad


class GameServerDialog(ModalDialog):
    def __init__(self, parent, config=None):
        super().__init__(parent, '后台选服进入游戏', width=410, height=210, defer_show=True)
        self.server = tk.StringVar(self, value=SERVERS[server_id_value((config or {}).get('server_id', 1))])
        body = ttk.Frame(self, padding=pad(16))
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='游戏区服').pack(anchor='w')
        ttk.Combobox(body, values=list(SERVERS.values()), textvariable=self.server,
                     state='readonly', width=20).pack(fill='x', pady=pad(6, 12))
        ttk.Label(body, text='确认进入所选区服后继续下一行。').pack(anchor='w')
        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=pad(12, 0))
        ttk.Button(buttons, text='保存步骤', command=self.accept).pack(side='right')
        ttk.Button(buttons, text='取消', command=self.destroy).pack(side='right', padx=pad(0, 8))

    def accept(self):
        self.result = {'server_id': next(key for key, name in SERVERS.items() if name == self.server.get())}
        self.destroy()


def run_game_server_workflow(app, config):
    def progress(message):
        app._ui(app._set_execution_progress, message)
        app._ui(app._log, message)

    enter_game_server(config.get('server_id', 1),
                      stopped=lambda: app.workflow_stop.is_set() or app.player.stop_event.is_set(),
                      wait=app._guard_wait,
                       progress=progress,
                       paused_seconds=lambda: app.player._pause_clock_snapshot()[1] + app.player._guard_handling_seconds)
