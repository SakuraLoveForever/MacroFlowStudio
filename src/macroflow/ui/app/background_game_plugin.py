"""Shared controls for finite background game operations."""
import threading
import tkinter as tk

import ttkbootstrap as ttk

from macroflow.core.workflow_plugins import BACKGROUND_GAME_PLUGINS
from macroflow.execution.background_game_actions import GameConnectionLost, run_background_game_action
from macroflow.execution.player import PlaybackStopped
from macroflow.services.plugin_settings import get_plugin_settings
from macroflow.ui.dialogs.base import ModalDialog, pad


def task_state(app, kind):
    return app.__dict__.get('_background_game_status', {}).get(
        kind, {'running': False, 'status': '点击打开，立即运行或加入工作流'})


def run_background_game_workflow(app, kind, *, standalone=False):
    states = app.__dict__.setdefault('_background_game_status', {})
    title = BACKGROUND_GAME_PLUGINS[kind][0]
    stopped = lambda: app.workflow_stop.is_set() or app.player.stop_event.is_set()

    def progress(message):
        states[kind] = {'running': True, 'status': message}
        app._ui(app._log, f'{title}：{message}')

    def wait(seconds):
        if standalone:
            app.player.wait_while_paused()
            return not app.player.stop_event.wait(seconds) and not stopped()
        return app._guard_wait(seconds)

    states[kind] = {'running': True, 'status': '准备后台操作，F12 停止'}
    try:
        run_background_game_action(kind, stopped=stopped, wait=wait, progress=progress,
                                   paused_seconds=lambda: app.player._pause_clock_snapshot()[1] + app.player._guard_handling_seconds,
                                   **get_plugin_settings(kind))
        if stopped():
            states[kind]['status'] = '已停止'
    except GameConnectionLost as exc:
        if stopped():
            states[kind]['status'] = '已停止'
            return
        states[kind]['status'] = f'连接中断：{exc}'
        if not standalone and app._on_restart_workflow_request({
                'type': 'restart_workflow', 'restart_workflow_target_row': 1,
                'restart_workflow_restore_repeats': True,
                'trigger_module': title, 'trigger_reason': str(exc)}):
            raise PlaybackStopped() from exc
        raise
    except InterruptedError:
        states[kind]['status'] = '已停止'
        if not stopped():
            raise
    except Exception as exc:
        if stopped():
            states[kind]['status'] = '已停止'
            return
        states[kind]['status'] = f'失败：{exc}'
        raise
    finally:
        states[kind]['running'] = False


def start_background_game(app, kind):
    worker = getattr(app, 'worker', None)
    recorder = getattr(app, 'recorder', None)
    adventure = app.__dict__.get('_adventure_room_plugin')
    if ((worker is not None and worker.is_alive()) or app.player.running or app.player.paused
            or (recorder is not None and recorder.running)
            or getattr(app, '_hotkey_script_running', False)
            or (adventure is not None and adventure.snapshot()['running'])):
        raise RuntimeError('请先停止脚本、工作流、录制或冒险挂机，再测试后台插件')
    app.workflow_stop.clear()
    app.player.stop_event.clear()
    app.execution_focus_requested = False

    def execute():
        try:
            run_background_game_workflow(app, kind, standalone=True)
        except Exception as exc:
            app._ui(app._log, f'{BACKGROUND_GAME_PLUGINS[kind][0]}失败：{exc}')

    app.worker = threading.Thread(target=execute, name='MacroFlowBackgroundGame', daemon=True)
    app.worker.start()


class BackgroundGameDialog(ModalDialog):
    def __init__(self, parent, app, kind):
        title, description = BACKGROUND_GAME_PLUGINS[kind]
        super().__init__(parent, title, width=580, height=330, defer_show=True)
        self.app, self.kind, self.job = app, kind, None
        body = ttk.Frame(self, padding=pad(16))
        body.pack(fill='both', expand=True)
        ttk.Label(body, text=description, wraplength=480).pack(anchor='w')
        ttk.Label(body, text='先登录游戏并保留一个大厅。F12 停止；关闭此窗口不停止任务。',
                  wraplength=480).pack(anchor='w', pady=pad(8, 0))
        self.status = tk.StringVar(self)
        ttk.Label(body, textvariable=self.status, wraplength=480).pack(anchor='w', pady=pad(12, 0))
        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=pad(16, 0))
        ttk.Button(buttons, text='立即运行', command=self.start).pack(side='right')
        ttk.Button(buttons, text='加入工作流', command=self.add_step).pack(side='right', padx=pad(0, 8))
        ttk.Button(buttons, text='停止', command=self.stop).pack(side='left')
        self.bind('<Destroy>', self.destroyed, add='+')
        self.refresh()

    def start(self):
        try:
            start_background_game(self.app, self.kind)
        except RuntimeError as exc:
            self.app._notify('无法启动后台插件', str(exc))

    def add_step(self):
        self.app.add_background_game_workflow_step(self.kind)
        self.destroy()

    def stop(self):
        if task_state(self.app, self.kind)['running']:
            self.app.workflow_stop.set()
            self.app.player.stop()

    def refresh(self):
        self.status.set(task_state(self.app, self.kind)['status'])
        self.job = self.after(300, self.refresh)

    def destroyed(self, event):
        if event.widget is self and self.job is not None:
            self.after_cancel(self.job)
            self.job = None


def open_background_game_plugin(app, kind):
    BackgroundGameDialog(app.root, app, kind).show()
