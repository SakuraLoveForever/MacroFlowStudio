"""Studio plugin configuration."""
import copy
from decimal import Decimal, InvalidOperation
import os
import threading
import uuid
import tkinter as tk
from tkinter import font as tkfont, messagebox
import ttkbootstrap as ttk
from ttkbootstrap.scrolled import ScrolledFrame

from macroflow.core.external_plugins import (PLUGINS_DIR, discover_plugins,
                                             remove_plugin as delete_plugin_file)
from macroflow.core.storage import registered_module_object
from macroflow.core.workflow_plugins import BACKGROUND_GAME_PLUGINS
from macroflow.execution.memory_plugin import plugin as memory_plugin
from macroflow.ui.dialogs.base import ModalDialog, Tooltip
from macroflow.ui.dialogs.plugin_actions import ActionListEditor
from macroflow.ui.dialogs.segments import choose_module_binding, module_display_name
from .base import pad, px
from .disconnect_monitor import add_disconnect_monitor, get_disconnect_monitor, set_disconnect_monitor_enabled
from .constants import (COLOR_BG, COLOR_SURFACE, COLOR_HOVER, COLOR_BORDER,
                        COLOR_BLUE, COLOR_TEXT, COLOR_MUTED, COLOR_GREEN,
                        FONT_FAMILY, FONT_BODY)


INTERVAL_UNITS = {"h": 3600000, "min": 60000, "s": 1000}


def interval_ms(value, unit):
    try:
        number, multiplier = Decimal(str(value)), INTERVAL_UNITS[unit]
        if not number.is_finite() or not Decimal(1000) / multiplier <= number <= Decimal(31536000000) / multiplier:
            raise ValueError
        return int(number * multiplier)
    except (InvalidOperation, KeyError, ValueError, OverflowError):
        raise ValueError("间隔须为 1 秒至 365 天") from None


def interval_display(milliseconds):
    for unit, multiplier in INTERVAL_UNITS.items():
        if milliseconds % multiplier == 0:
            return str(milliseconds // multiplier), unit
    return str(Decimal(milliseconds) / 1000), "s"


def period_ms(hours, minutes):
    try:
        hours, minutes = Decimal(str(hours)), Decimal(str(minutes))
        if (not hours.is_finite() or not minutes.is_finite()
                or not 0 <= hours <= 8760 or not 0 <= minutes < 60):
            raise ValueError
        total = hours * 3600000 + minutes * 60000
        if not 1000 <= total <= 31536000000:
            raise ValueError
        return int(total.to_integral_value())
    except (InvalidOperation, ValueError, OverflowError):
        raise ValueError("周期须为 1 秒至 365 天，分钟须小于 60") from None


def period_display(milliseconds):
    hours, remaining = divmod(milliseconds, 3600000)
    minutes = Decimal(remaining) / 60000
    return str(hours), format(minutes.normalize(), 'f')


def recognition_condition(binding):
    key = str(binding.get("module_key") or "")
    from macroflow.core.modules import recognition_module_for_key
    from macroflow.core.storage import load_module_objects
    try:
        module = recognition_module_for_key(key, load_module_objects())
    except ValueError as exc:
        raise ValueError("请选择图片或文字识别模块。") from exc
    if module.get("recognize") not in ("image", "text"):
        raise ValueError("请选择图片或文字识别模块。")
    return {**copy.deepcopy(binding), "type": "ocr_match" if module.get("recognize") == "text" else "image_match"}


class IntervalPluginForm:
    def __init__(self, parent, app, plugin_id=None):
        from .plugins_runtime import get_interval_plugins
        self.app, self.parent = app, parent
        self.new = plugin_id is None
        plugins = get_interval_plugins(app)
        if self.new:
            from macroflow.execution.interval_plugin import IntervalConditionPlugin
            self.plugin = IntervalConditionPlugin()
            self.plugin.configure({'id': uuid.uuid4().hex, 'name': f'定时插件 {len(plugins) + 1}',
                                   'enabled': True, 'interval_ms': 3600000,
                                   'condition': None, 'actions': []})
        else:
            self.plugin = plugins[plugin_id]
        self.draft = copy.deepcopy(self.plugin.config)
        self.name = tk.StringVar(master=app.root, value=self.draft["name"])
        self.enabled = tk.BooleanVar(master=app.root, value=self.draft["enabled"])
        hours, minutes = period_display(self.draft["interval_ms"])
        self.hours = tk.StringVar(master=app.root, value=hours)
        self.minutes = tk.StringVar(master=app.root, value=minutes)
        retry_number, retry_unit = interval_display(self.draft["recheck_ms"])
        self.recheck_number = tk.StringVar(master=app.root, value=retry_number)
        self.recheck_unit = tk.StringVar(master=app.root, value=retry_unit)
        self.trigger_on = tk.StringVar(master=app.root, value="成功" if self.draft['trigger_on'] == 'success' else "失败")
        self.condition_name = tk.StringVar(master=app.root)
        self.actions_name = tk.StringVar(master=app.root)
        self.status = tk.StringVar(master=app.root)
        self.job = None
        card = ttk.Frame(parent, padding=px(14))
        card.pack(fill="both", expand=True)
        heading = ttk.Frame(card)
        heading.pack(fill="x", pady=pad(0, 12))
        ttk.Label(heading, text="名称").pack(side="left")
        ttk.Entry(heading, textvariable=self.name).pack(side="left", fill="x", expand=True, padx=pad(10, 0))
        controls = ttk.Frame(card)
        controls.pack(fill="x")
        ttk.Checkbutton(controls, text="启用", variable=self.enabled,
                        command=None if self.new else self.save).pack(side="left")
        ttk.Label(controls, text="周期").pack(side="left", padx=pad(18, 6))
        ttk.Entry(controls, textvariable=self.hours, width=5).pack(side="left")
        ttk.Label(controls, text="h").pack(side="left", padx=pad(4, 8))
        ttk.Entry(controls, textvariable=self.minutes, width=5).pack(side="left")
        ttk.Label(controls, text="min").pack(side="left", padx=pad(4, 0))
        save_button = ttk.Button(controls, text="确定" if self.new else "保存",
                                 command=self.save, bootstyle="primary")
        save_button.pack(side="right")
        retry = ttk.Frame(card)
        retry.pack(fill="x", pady=pad(8, 0))
        ttk.Label(retry, text="间隔检测").pack(side="left")
        ttk.Entry(retry, textvariable=self.recheck_number, width=6).pack(side="left", padx=pad(6, 4))
        ttk.Combobox(retry, textvariable=self.recheck_unit, values=tuple(INTERVAL_UNITS), state="readonly", width=4).pack(side="left")
        ttk.Label(retry, text="识别").pack(side="left", padx=pad(12, 4))
        ttk.Combobox(retry, textvariable=self.trigger_on, values=("成功", "失败"), state="readonly", width=4).pack(side="left")
        ttk.Label(retry, text="时执行").pack(side="left", padx=pad(4, 0))
        condition = ttk.Frame(card)
        condition.pack(fill="x", pady=pad(12, 0))
        ttk.Label(condition, text="条件").pack(side="left")
        ttk.Label(condition, textvariable=self.condition_name, wraplength=px(280)).pack(side="left", padx=pad(10, 0))
        ttk.Button(condition, text="选择模块", command=self.select_condition,
                   style="CompactGhost.TButton").pack(side="right")
        actions = ttk.Frame(card)
        actions.pack(fill="x", pady=pad(12, 0))
        ttk.Label(actions, textvariable=self.actions_name).pack(side="left")
        ttk.Button(actions, text="编辑", command=self.edit_actions,
                   style="CompactGhost.TButton").pack(side="right")
        ttk.Label(card, textvariable=self.status, style="Muted.TLabel").pack(anchor="w", pady=pad(12, 0))
        self.refresh_labels()
        from macroflow.ui.save_state import SaveState
        self.save_state = SaveState(parent, save_button, self.save_values, new=self.new)
        self.save_state.watch(self.name, self.enabled, self.hours, self.minutes,
                              self.recheck_number, self.recheck_unit, self.trigger_on)
        parent.bind("<Destroy>", self.destroyed, add="+")
        self.refresh_status()

    def save_values(self):
        return (self.name.get().strip(), bool(self.enabled.get()), self.hours.get(),
                self.minutes.get(), self.recheck_number.get(), self.recheck_unit.get(),
                self.trigger_on.get(), self.draft)

    def refresh_labels(self):
        condition = self.draft.get("condition") or {}
        self.condition_name.set(module_display_name(str(condition.get("module_key") or "")))
        self.actions_name.set(f"代码块（{len(self.draft['actions'])} 行）")

    def select_condition(self):
        binding = choose_module_binding(self.parent, categories=("recognition", "switch", "workflow_global", "script_global"))
        if binding is None:
            return
        try:
            self.draft["condition"] = recognition_condition(binding)
        except ValueError as exc:
            self.app._notify("无法选择模块", str(exc))
            return
        self.refresh_labels()

    def edit_actions(self):
        actions = ActionListEditor(self.parent, self.app, self.draft["actions"]).show()
        if actions is not None:
            self.draft["actions"] = actions
            self.refresh_labels()

    def save(self):
        from .plugins_runtime import save_interval_plugin
        try:
            config = {**copy.deepcopy(self.draft), "name": self.name.get().strip(), "enabled": bool(self.enabled.get()),
                      "interval_ms": period_ms(self.hours.get(), self.minutes.get()),
                      "recheck_ms": interval_ms(self.recheck_number.get(), self.recheck_unit.get()),
                      "trigger_on": {"成功": "success", "失败": "failure"}[self.trigger_on.get()]}
            if config["enabled"] and config.get("condition") is not None:
                config["condition"] = recognition_condition(config["condition"])
            save_interval_plugin(self.app, config)
        except (ValueError, OSError) as exc:
            if not self.new:
                self.enabled.set(bool(self.plugin.config["enabled"]))
            self.app._notify("无法保存插件", str(exc))
            return
        if self.new:
            from .plugins_runtime import get_interval_plugins
            self.plugin = get_interval_plugins(self.app)[config['id']]
            self.new = False
            self.parent.destroy()
            return
        self.draft = copy.deepcopy(self.plugin.config)
        self.status.set(self.plugin.status())
        state = self.__dict__.get('save_state')
        if state is not None:
            state.saved()

    def refresh_status(self):
        if not self.new:
            self.enabled.set(bool(self.plugin.config["enabled"]))
        self.status.set('点击确定后创建插件' if self.new else self.plugin.status())
        self.job = self.parent.after(1000, self.refresh_status)

    def destroyed(self, event):
        if event.widget is self.parent and self.job is not None:
            self.parent.after_cancel(self.job)
            self.job = None


class PluginSettingsDialog(ModalDialog):
    def __init__(self, parent, app, plugin_id=None):
        from .plugins_runtime import get_interval_plugins
        title = ('新增定时插件' if plugin_id is None else
                 "战斗端断线检测" if plugin_id == "disconnect" else get_interval_plugins(app)[plugin_id].config['name'])
        super().__init__(parent, title, width=560, height=370, defer_show=True)
        if plugin_id != "disconnect":
            self.form = IntervalPluginForm(self, app, plugin_id)
            if plugin_id is None:
                ttk.Button(self, text="取消", command=self.destroy).pack(anchor="e", padx=px(14), pady=px(8))
            else:
                ttk.Button(self, text="删除插件", bootstyle="danger-outline",
                           command=lambda: self.delete_plugin(app, plugin_id)).pack(anchor="e", padx=px(14), pady=px(8))
        else:
            body = ttk.Frame(self, padding=px(14))
            body.pack(fill="both", expand=True)
            add_disconnect_monitor(body, app)
            ttk.Button(body, text="保存", command=app.save_sidebar_config,
                       style="CompactGhost.TButton", state='disabled').pack(anchor="e")

    def delete_plugin(self, app, plugin_id):
        from .plugins_runtime import delete_interval_plugin
        if not messagebox.askyesno("删除插件", "确定删除这个定时插件？", parent=self):
            return
        try:
            delete_interval_plugin(app, plugin_id)
        except OSError as exc:
            app._notify("无法删除插件", str(exc))
            return
        self.destroy()


class PluginCard(tk.Canvas):
    """固定尺寸插件卡片；超长标题/描述截断，悬停显示全文。"""

    WIDTH = px(240)
    HEIGHT = px(112)
    INSET = px(12)

    def __init__(self, parent, title, edit, toggle=None, run=None, menu=None):
        super().__init__(parent, width=self.WIDTH, height=self.HEIGHT, background=COLOR_BG,
                         autostyle=False, highlightthickness=0, borderwidth=0,
                         takefocus=True, cursor="hand2")
        self.title, self.edit, self.toggle, self.run, self.menu = title, edit, toggle, run, menu
        self.detail, self.status, self.enabled = "", "未启用", False
        self.hover = False
        self._tooltip_text = ""
        self.enabled_var = tk.BooleanVar(master=self, value=False)
        self.checkbox = None
        if toggle is not None:
            self.checkbox = ttk.Checkbutton(self, variable=self.enabled_var, style="Plugin.TCheckbutton",
                                            command=lambda: self.toggle(bool(self.enabled_var.get())))
            self.checkbox.place(x=self.INSET, y=self.INSET)
            self.checkbox.bind("<Button-3>", self._context_menu)
        self.bind("<Configure>", self._draw)
        self.bind("<Button-3>", self._context_menu)
        self.bind("<Return>", self._primary)
        self.bind("<space>", self._primary)
        if run is not None:
            self.bind("<Button-1>", self._primary)
        self.bind("<Enter>", lambda _event: self._hover(True))
        self.bind("<Leave>", lambda _event: self._hover(False))
        self.bind("<FocusIn>", self._draw)
        self.bind("<FocusOut>", self._draw)
        Tooltip(self, lambda: self._tooltip_text, anchor=self, wraplength=px(320))

    def _context_menu(self, event):
        self.focus_set()
        if self.menu is not None:
            self.menu(event)
        else:
            self.edit()

    def _primary(self, _event=None):
        self.focus_set()
        (self.run if self.run is not None else self.edit)()

    def _hover(self, value):
        self.hover = value
        self._draw()

    def update_status(self, detail, status, enabled):
        state = (detail, status, enabled)
        if state != (self.detail, self.status, self.enabled):
            self.detail, self.status, self.enabled = state
            if self.checkbox is not None:
                self.enabled_var.set(enabled)
                self.checkbox.configure(style="PluginEnabled.TCheckbutton" if enabled else "Plugin.TCheckbutton")
            self._draw()

    def _fit_text(self, x, y, width, max_height, text, fill, font):
        item = self.create_text(x, y, anchor="nw", text=text, width=max(1, width),
                                fill=fill, font=font)
        if self.bbox(item)[3] - y <= max_height:
            return item, False
        low, high, clipped = 0, len(text), ""
        while low < high:
            middle = (low + high + 1) // 2
            candidate = text[:middle].rstrip() + "…"
            self.itemconfigure(item, text=candidate)
            if self.bbox(item)[3] - y <= max_height:
                low, clipped = middle, candidate
            else:
                high = middle - 1
        self.itemconfigure(item, text=clipped or "…")
        return item, True

    def _draw(self, _event=None):
        self.delete("all")
        width = max(self.WIDTH, self.winfo_width())
        radius, inset = px(12), self.INSET
        line = tkfont.Font(root=self, font=(FONT_FAMILY, FONT_BODY)).metrics("linespace")
        gap = px(6)
        checkbox_width = 0
        checkbox_height = 0
        if self.checkbox is not None:
            checkbox_width = self.checkbox.winfo_reqwidth() + px(8)
            checkbox_height = self.checkbox.winfo_reqheight()
        title_x = inset + checkbox_width
        title_bottom = inset + max(line, checkbox_height)
        title, title_cut = self._fit_text(
            title_x, inset, width - title_x - inset, max(line, checkbox_height),
            self.title, COLOR_TEXT, (FONT_FAMILY, FONT_BODY))
        detail_y = title_bottom + gap
        detail, detail_cut = self._fit_text(
            inset, detail_y, width - 2 * inset, line * 2,
            self.detail, COLOR_MUTED, (FONT_FAMILY, FONT_BODY))
        status_y = self.HEIGHT - inset - line
        self._fit_text(inset, status_y, width - 2 * inset, line, self.status,
                       COLOR_GREEN if self.enabled else COLOR_MUTED,
                       (FONT_FAMILY, FONT_BODY))
        if title_cut or detail_cut:
            self._tooltip_text = "\n".join(part for part in (self.title, self.detail) if part)
        else:
            self._tooltip_text = ""
        points = (radius, 1, width-radius, 1, width-1, 1, width-1, radius,
                  width-1, self.HEIGHT-radius, width-1, self.HEIGHT-1, width-radius, self.HEIGHT-1,
                  radius, self.HEIGHT-1, 1, self.HEIGHT-1, 1, self.HEIGHT-radius, 1, radius, 1, 1)
        background = self.create_polygon(points, smooth=True, splinesteps=20,
                                         fill=COLOR_HOVER if self.hover else ("#142C25" if self.enabled else COLOR_SURFACE),
                                         outline=COLOR_BLUE if self.focus_get() == self else (COLOR_GREEN if self.enabled else COLOR_BORDER),
                                         width=px(1))
        self.tag_lower(background)



class PluginsPage(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, style="App.TFrame")
        self.app = app
        get_disconnect_monitor(app)
        ttk.Style().configure("Plugin.TCheckbutton", background=COLOR_SURFACE)
        ttk.Style().configure("PluginEnabled.TCheckbutton", background="#142C25")
        header = ttk.Frame(self, style="App.TFrame")
        header.pack(fill="x")
        titles = ttk.Frame(header, style="App.TFrame")
        titles.pack(side="left")
        ttk.Label(titles, text="插件", style="PageTitle.TLabel").pack(anchor="w")
        ttk.Label(titles, text="全部内置与本地插件；点击卡片使用，右键查看设置",
                  style="PageSubtitle.TLabel").pack(anchor="w", pady=pad(1, 0))
        from .warehouse_plugin import open_warehouse_plugin
        ttk.Button(header, text="仓库一键开启", command=lambda: open_warehouse_plugin(app),
                   style="Ghost.TButton").pack(side="right", padx=pad(8, 0))
        from .rewards_plugin import open_rewards_plugin
        ttk.Button(header, text="冒险/月卡领取", command=lambda: open_rewards_plugin(app),
                   style="Ghost.TButton").pack(side="right", padx=pad(8, 0))
        ttk.Button(header, text="插件目录", command=self.open_plugins_dir,
                   style="Ghost.TButton").pack(side="right", padx=pad(8, 0))
        self.grid_body = ScrolledFrame(self, autohide=True, padding=0, bootstyle="dark")
        self.grid_body.pack(fill="both", expand=True, pady=pad(12, 0))
        self._columns, self.job, self.cards = 0, None, []
        self.entries, self.external_status = [], {}
        self.grid_body.bind("<Configure>", self.relayout, add="+")
        self.bind("<Destroy>", self.destroyed, add="+")
        self.rebuild_cards()
        self.refresh_status()

    def rebuild_cards(self):
        for card in self.cards:
            card.destroy()
        self.entries = [
            ("disconnect", ""), ("game_server", ""), ("process_absence_restart", ""),
            ("adventure", ""), ("warehouse", ""),
        ] + [(kind, "") for kind in BACKGROUND_GAME_PLUGINS] + [
            ("external", plugin) for plugin in discover_plugins()
        ]
        cards = []
        for kind, value in self.entries:
            if kind == "disconnect":
                cards.append(PluginCard(self.grid_body, "战斗端断线检测",
                                        lambda: self.edit('disconnect'),
                                        toggle=lambda enabled: self.toggle_enabled('disconnect', enabled),
                                        menu=lambda event: self.card_menu(event, "disconnect", "")))
            elif kind in BACKGROUND_GAME_PLUGINS:
                open_plugin = lambda key=kind: self.open_background_game(key)
                cards.append(PluginCard(self.grid_body, BACKGROUND_GAME_PLUGINS[kind][0],
                                        open_plugin, run=open_plugin))
            elif kind == "game_server":
                cards.append(PluginCard(self.grid_body, "后台选服进入游戏",
                                        self.app.add_game_server_workflow_step,
                                        run=self.app.add_game_server_workflow_step))
            elif kind == "process_absence_restart":
                cards.append(PluginCard(self.grid_body, "进程缺失重启",
                                        self.app._add_process_absence_plugin,
                                        run=self.app._add_process_absence_plugin))
            elif kind == "warehouse":
                cards.append(PluginCard(self.grid_body, "仓库一键开启", self.open_warehouse,
                                        run=self.open_warehouse))
            elif kind == "adventure":
                cards.append(PluginCard(self.grid_body, "冒险自动进房", self.open_adventure,
                                        run=self.open_adventure))
            else:
                plugin = value
                cards.append(PluginCard(
                    self.grid_body, plugin.name,
                    lambda plugin=plugin: self.reveal_plugin(plugin),
                    run=(lambda plugin=plugin: self.run_plugin(plugin)) if plugin.kind == "script" else None,
                    menu=lambda event, plugin=plugin: self.card_menu(event, "external", plugin)))
        self.cards = cards
        for column in range(3):
            self.grid_body.columnconfigure(column, weight=0)
        self._columns = 0
        self.relayout()
        self.refresh_cards()

    def add_plugin(self):
        PluginSettingsDialog(self.app.root, self.app).show()
        self.rebuild_cards()

    def open_adventure(self):
        from .adventure_plugin import open_adventure_plugin
        open_adventure_plugin(self.app)
        self.refresh_cards()

    def open_warehouse(self):
        from .warehouse_plugin import open_warehouse_plugin
        open_warehouse_plugin(self.app)
        self.refresh_cards()

    def open_rewards(self):
        from .rewards_plugin import open_rewards_plugin
        open_rewards_plugin(self.app)
        self.refresh_cards()

    def open_background_game(self, kind):
        from .background_game_plugin import open_background_game_plugin
        open_background_game_plugin(self.app, kind)
        self.refresh_cards()

    def open_plugins_dir(self):
        try:
            os.startfile(str(PLUGINS_DIR))
        except OSError as exc:
            self.app._notify("无法打开插件目录", str(exc))

    def run_plugin(self, plugin):
        self.external_status[str(plugin.path)] = "运行中…"
        self.refresh_cards()
        action = {"type": "python_script", "path": str(plugin.entry or plugin.path)}

        def execute():
            try:
                self.app.player.play([action], script_name=f"插件 · {plugin.name}", activate_target=False)
                result = "已停止" if self.app.player.stop_event.is_set() else "完成"
            except Exception as exc:  # noqa: BLE001 - 插件失败要回显在卡片上
                result = f"失败：{exc}"
            self._settle_plugin(plugin, result)

        self.app.worker = threading.Thread(target=execute, name="MacroFlowExternalPlugin", daemon=True)
        self.app.worker.start()

    def _settle_plugin(self, plugin, result):
        def settle():
            self.external_status[str(plugin.path)] = result
            self.refresh_cards()
        try:
            self.app._ui(settle)
        except (AttributeError, RuntimeError, tk.TclError):
            self.external_status[str(plugin.path)] = result

    def card_menu(self, event, kind, value):
        menu = tk.Menu(self, tearoff=False)
        if kind == "disconnect":
            enabled = bool(self.app.disconnect_monitor_enabled)
            menu.add_command(label="编辑设置…", command=lambda: self.edit('disconnect'))
            menu.add_command(label="停用" if enabled else "启用",
                             command=lambda: self.toggle_enabled('disconnect', not enabled))
        else:
            plugin = value
            if plugin.kind == "script":
                menu.add_command(label="运行", command=lambda: self.run_plugin(plugin))
            elif plugin.kind == "memory":
                menu.add_command(label="重新加载", command=self.reload_memory_plugin)
            menu.add_command(label="打开所在文件夹", command=lambda: self.reveal_plugin(plugin))
            menu.add_separator()
            menu.add_command(label="移除插件…", command=lambda: self.remove_external_plugin(plugin))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def reload_memory_plugin(self):
        memory_plugin.reload()
        self.refresh_cards()

    def reveal_plugin(self, plugin):
        target = plugin.path if plugin.path.is_dir() else plugin.path.parent
        try:
            os.startfile(str(target))
        except OSError as exc:
            self.app._notify("无法打开文件夹", str(exc))

    def remove_external_plugin(self, plugin):
        if not messagebox.askyesno("移除插件", f"确定从插件目录删除「{plugin.name}」？", parent=self.app.root):
            return
        try:
            delete_plugin_file(plugin)
        except (OSError, ValueError) as exc:
            self.app._notify("无法移除插件", str(exc))
            return
        self.external_status.pop(str(plugin.path), None)
        self.rebuild_cards()

    def edit(self, plugin_id):
        PluginSettingsDialog(self.app.root, self.app, plugin_id).show()
        self.rebuild_cards()

    def toggle_enabled(self, plugin_id, enabled):
        from .plugins_runtime import save_interval_plugin
        try:
            if plugin_id == 'disconnect':
                set_disconnect_monitor_enabled(self.app, enabled)
                self.app.save_sidebar_config()
            else:
                save_interval_plugin(self.app, {**self.plugins[plugin_id].config, 'enabled': enabled})
        except (ValueError, OSError) as exc:
            self.app._notify("无法保存插件", str(exc))
        self.refresh_cards()

    def relayout(self, event=None):
        width = event.width if event is not None else self.grid_body.winfo_width()
        columns = max(1, min(3, (width - px(12)) // (PluginCard.WIDTH + px(12))))
        if columns == self._columns:
            return
        for column in range(max(columns, self._columns)):
            self.grid_body.columnconfigure(column, weight=0)
        self._columns = columns
        for index, card in enumerate(self.cards):
            card.grid(row=index // columns, column=index % columns, sticky="nw",
                      padx=px(6), pady=px(6))

    def refresh_cards(self):
        for (kind, value), card in zip(self.entries, self.cards):
            if kind == 'disconnect':
                enabled = bool(self.app.disconnect_monitor_enabled)
                card.update_status("战斗端连接", "已启用" if enabled else "未启用", enabled)
            elif kind in BACKGROUND_GAME_PLUGINS:
                from .background_game_plugin import task_state
                state = task_state(self.app, kind)
                card.update_status(BACKGROUND_GAME_PLUGINS[kind][1], state['status'], state['running'])
            elif kind == 'game_server':
                card.update_status('确认进入所选区服后继续下一行',
                                   '点击配置并添加到工作流', False)
            elif kind == 'process_absence_restart':
                card.update_status('指定进程持续缺失时，从第 1 行重新执行',
                                   '点击配置并添加到工作流全局监控', False)
            elif kind == 'warehouse':
                card.update_status('后台读取仓库，批量开启普通礼包和符文包',
                                   '点击打开仓库插件', False)
            elif kind == 'adventure':
                plugin = self.app.__dict__.get('_adventure_room_plugin')
                state = plugin.snapshot() if plugin is not None else {'running': False, 'status': '点击选择章节与排序'}
                card.update_status('后台混房，超时自动返回大厅', state['status'], state['running'])
            else:
                plugin = value
                detail = plugin.description or str(plugin.path)
                if plugin.kind == "memory":
                    available = memory_plugin.is_available()
                    card.update_status(detail, "已加载" if available else "未安装", available)
                else:
                    status = self.external_status.get(str(plugin.path), "点击卡片运行")
                    card.update_status(detail, status, status.startswith(("运行中", "完成")))

    def refresh_status(self):
        self.refresh_cards()
        self.job = self.after(1000, self.refresh_status)

    def destroyed(self, event):
        if event.widget is self and self.job is not None:
            self.after_cancel(self.job)
            self.job = None


def build_plugins_page(parent, app):
    app.plugins_page = PluginsPage(parent, app)
    app.plugins_page.pack(fill="both", expand=True)
