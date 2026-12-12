"""仓库一键开启：挂接大厅、从登录快照取库存、直接发协议开礼包（不模拟点击）。"""
import queue
import threading
import tkinter as tk

import psutil
import ttkbootstrap as ttk

from macroflow.execution.warehouse_bridge import WarehouseBridge
from macroflow.execution.warehouse_protocol import (
    TYPE_LABELS, WarehouseInventory, read_cache, write_cache,
)
from macroflow.ui.dialogs.base import ModalDialog
from .base import px, pad

ATTACH_INTERVAL = 2.0


def lobby_pid():
    for process in psutil.process_iter(['name', 'pid']):
        if (process.info['name'] or '').lower() == 'airlobbypreloader.exe':
            return process.info['pid']
    return None


class WarehousePlugin:
    """Owns the Frida bridge and one background worker; Tk only reads snapshots."""

    def __init__(self, app):
        self.app = app
        self.inventory = WarehouseInventory(persist=self.persist)
        cached = read_cache()
        if cached:
            self.inventory.load(cached['items'], cached['captured'])
        self.bridge = WarehouseBridge(self.inventory)
        self.stop_event = threading.Event()
        self.messages = queue.SimpleQueue()
        self.closed = False
        threading.Thread(target=self.watch_lobby, name='MacroFlowWarehouseAttach', daemon=True).start()

    @staticmethod
    def persist(captured, items):
        try:
            write_cache(items, captured)
        except OSError:
            pass  # 缓存只影响下次启动的便利性。

    def watch_lobby(self):
        """大厅随时可能重启（重新登录），始终重新挂接以便截获登录快照。"""
        while not self.closed:
            try:
                if self.bridge.session is None:
                    pid = lobby_pid()
                    if pid is not None:
                        try:
                            self.bridge.connect(pid)
                            self.messages.put(f'已挂接游戏大厅 PID {pid}')
                        except Exception as exc:
                            self.messages.put(f'挂接大厅失败：{exc}')
            except Exception as exc:
                self.messages.put(f'挂接大厅失败：{exc}')
            # 关闭时不必再等满一个轮询间隔（挂接尝试可能刚失败）。
            self.stop_event.wait(ATTACH_INTERVAL)

    def busy(self):
        worker = getattr(self.app, 'worker', None)
        recorder = getattr(self.app, 'recorder', None)
        return ((worker is not None and worker.is_alive())
                or self.app.player.running or self.app.player.paused
                or (recorder is not None and recorder.running)
                or bool(getattr(self.app, '_hotkey_script_running', False)))

    def start(self):
        if self.closed:
            raise RuntimeError('插件已关闭')
        if self.busy():
            raise RuntimeError('请先停止正在执行的脚本、工作流或录制')
        if self.bridge.session is None:
            raise RuntimeError('尚未挂接游戏大厅，请先启动并登录游戏大厅')
        if self.bridge.socket is None:
            raise RuntimeError('尚未识别大厅业务连接，请在大厅里稍等片刻')
        if not self.inventory.snapshot()['ready']:
            raise RuntimeError(self.inventory.reason)
        self.stop_event.clear()

        def send(name, params):
            if self.stop_event.is_set() or self.closed:
                raise InterruptedError('已停止')
            self.bridge.send(name, params)

        def execute():
            try:
                count = self.inventory.open_all(send, self.stop_event,
                    progress=lambda total: self.messages.put(f'已确认开启 {total} 个'))
                self.messages.put(f'完成：共开启 {count} 个礼包')
            except InterruptedError:
                self.messages.put('已停止')
            except Exception as exc:
                self.messages.put(str(exc))

        self.messages.put('正在开启仓库中的礼包，F12 可停止')
        self.app.worker = threading.Thread(target=execute, name='MacroFlowWarehouseOpen', daemon=True)
        self.app.worker.start()

    def stop(self):
        self.stop_event.set()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.stop()

        def disconnect():
            try:
                self.bridge.close()
            except Exception:
                pass  # 进程已退出时没有可卸载的钩子。
        threading.Thread(target=disconnect, name='MacroFlowWarehouseDetach', daemon=True).start()


class WarehouseDialog(ModalDialog):
    def __init__(self, parent, app):
        super().__init__(parent, '仓库一键开启', width=680, height=470, defer_show=True)
        self.app = app
        self.plugin = WarehousePlugin(app)
        app._warehouse_plugin = self.plugin
        self.job = None
        self.status = tk.StringVar(master=self, value='正在寻找游戏大厅')
        self.link = tk.StringVar(master=self, value='')
        self.summary = tk.StringVar(master=self, value='')
        body = ttk.Frame(self, padding=px(14))
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='直接在后台发开箱请求，按服务器确认逐个继续，不需要点击仓库界面。',
                  wraplength=px(620)).pack(anchor='w')
        ttk.Label(body, text=('仓库数据只在大厅登录时下发，工具会一直挂在大厅上自动截获；'
                              '若已登录后打开本窗口且列表为空，请在大厅退出登录再登录一次。'
                              '自选箱需要先选奖励，暂不自动开启。'),
                  wraplength=px(620), style='Muted.TLabel').pack(anchor='w', pady=pad(5, 10))
        ttk.Label(body, textvariable=self.link).pack(anchor='w')
        ttk.Label(body, textvariable=self.summary).pack(anchor='w', pady=pad(8, 6))
        self.tree = ttk.Treeview(body, columns=('kind', 'name', 'count'), show='headings', height=8)
        self.tree.heading('kind', text='类型')
        self.tree.heading('name', text='物品')
        self.tree.heading('count', text='数量')
        self.tree.column('kind', width=px(110))
        self.tree.column('name', width=px(390))
        self.tree.column('count', width=px(100), anchor='center')
        self.tree.pack(fill='both', expand=True)
        controls = ttk.Frame(body)
        controls.pack(fill='x', pady=pad(12, 8))
        self.open_button = ttk.Button(controls, text='一键开启全部', command=self.open_all, bootstyle='success')
        self.open_button.pack(side='left')
        ttk.Button(controls, text='停止（F12）', command=self.plugin.stop, bootstyle='danger-outline').pack(side='right')
        ttk.Label(body, textvariable=self.status, wraplength=px(620)).pack(anchor='w')
        self.bind('<Destroy>', self.destroyed, add='+')
        app.root.bind('<Destroy>', self.root_destroyed, add='+')
        self.refresh()

    def open_all(self):
        try:
            self.plugin.start()
        except Exception as exc:
            self.status.set(str(exc))

    def refresh(self):
        while not self.plugin.messages.empty():
            self.status.set(self.plugin.messages.get())
        snap = self.plugin.inventory.snapshot()
        busy = self.plugin.busy()
        pid = self.plugin.bridge.pid
        if pid is None:
            self.link.set('状态：等待游戏大厅进程（启动或重新登录后自动挂接）')
        elif self.plugin.bridge.socket is None:
            self.link.set(f'状态：已挂接大厅 PID {pid}，等待业务连接')
        else:
            self.link.set(f'状态：已挂接大厅 PID {pid}，正在后台监听')
        items = snap['items'] if snap['ready'] else []
        openable = self.plugin.inventory.openable()
        packs = sum(item['amount'] for item in openable)
        self.open_button.configure(state='normal' if not busy and openable else 'disabled')
        self.summary.set(f'{len(openable)} 组可开启物品，共 {packs} 个；{snap["reason"]}')
        rows = [(TYPE_LABELS.get(i['type'], '物品'), f"编号 {i['tid']}", i['amount']) for i in items]
        if rows != getattr(self, '_rows', None):
            self.tree.delete(*self.tree.get_children())
            for row in rows:
                self.tree.insert('', 'end', values=row)
            self._rows = rows
        self.job = self.after(300, self.refresh)

    def root_destroyed(self, event):
        if event.widget is self.app.root:
            self.plugin.close()

    def destroyed(self, event):
        if event.widget is self:
            if self.job is not None:
                self.after_cancel(self.job)
            self.plugin.close()
            if self.app.__dict__.get('_warehouse_plugin') is self.plugin:
                self.app._warehouse_plugin = None


def open_warehouse_plugin(app):
    WarehouseDialog(app.root, app).show()