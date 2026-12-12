from __future__ import annotations

from macroflow.core.models import ACTION_ID_KEY, JUMP_TARGET_KEYS, MacroScript, clone_actions_with_new_ids, ensure_action_ids, is_global_script, new_action_id
from macroflow.core.storage import archive_overwritten_script, available_script_path, display_path, load_script, script_category_for_path, registered_module_object, remap_hotkey_script_bindings, resolve_path, save_script
from macroflow.ui.dialogs.actions import ClickDialog, CloseAppDialog, DurationDialog, JumpActionDialog, KeyActionDialog, KeySequenceDialog, MouseMoveDialog, OpenAppDialog, RepeatClickDialog, ScrollDialog, ScrollSequenceDialog, SetResolutionActionDialog, TurnActionDialog, edit_action
from macroflow.ui.dialogs.app_dialogs import ScriptDirectoriesDialog, ScriptRangeInsertDialog
from macroflow.ui.dialogs.windows import WindowPicker
from macroflow.ui.dialogs.base import vk_to_key_name
from macroflow.ui.dialogs.module_objects import ModulePickerDialog, TemplateRegionManagerDialog
from macroflow.ui.dialogs.recognition import GlobalDetectDialog, MultiConditionClickDialog, OcrCompareActionDialog, RowListConditionClickDialog, RowListDiagnosticResultDialog, RowRecognitionResultDialog
from macroflow.input.input_guard import InputCapturer
from pathlib import Path
import copy
from tkinter import filedialog, messagebox, simpledialog
import sys
import threading
import time
import tkinter as tk

from .base import pad, script_category_key, script_category_label
from .constants import ACTION_TREE_COLUMNS, COLOR_RED, COLOR_SURFACE, COLOR_TEXT
from .script_edit import ActionEditHistory, ActionRowIndex, RowEdit, action_id_of, action_row_values, module_objects_snapshot, reconcile_action_rows
from .startup import instance_command, spawn_new_instance
from .summaries import key_action_matches, set_matching_key_action_delays


from macroflow.core.modules import module_action_for_key, module_diagnostic_scope

class ScriptsMixin:
    """Studio authoring behavior."""

    @property
    def _action_rows(self) -> ActionRowIndex:
        """本次刷新的行索引（动作 ID → 行号 + 模块配置快照）。"""
        index = getattr(self, "action_row_index", None)
        if index is None:
            index = self.action_row_index = ActionRowIndex(
                self.script.actions, module_objects_snapshot(),
            )
        return index

    @property
    def _action_history(self) -> ActionEditHistory:
        history = getattr(self, "action_edit_history", None)
        if history is None:
            history = self.action_edit_history = ActionEditHistory()
        return history

    @property
    def action_undo_stack(self) -> list[list[dict]]:
        """撤销栈（视图；历史由 ``_action_history`` 拥有）。"""
        return self._action_history.undo

    @action_undo_stack.setter
    def action_undo_stack(self, value) -> None:
        self._action_history.undo = list(value)

    @property
    def action_redo_stack(self) -> list[list[dict]]:
        """重做栈（视图；历史由 ``_action_history`` 拥有）。"""
        return self._action_history.redo

    @action_redo_stack.setter
    def action_redo_stack(self, value) -> None:
        self._action_history.redo = list(value)

    def _has_undo_steps(self) -> bool:
        return bool(self._action_history.undo)

    def _has_redo_steps(self) -> bool:
        return bool(self._action_history.redo)

    def _refresh_action_segment_bar(self, _event=None) -> None:
        """动作列表选中一段时，在最左边画出那根实心竖条。"""
        self._refresh_row_segment_bar(self.action_tree, "action_segment_painted")

    def _reload_action_row_index(self) -> ActionRowIndex:
        """重读模块配置并重建行号表——只在打开 / 替换数据集时调用。"""
        index = ActionRowIndex(self.script.actions, module_objects_snapshot())
        self.action_row_index = index
        return index

    def rebuild_action_tree(self):
        """整表重建：打开 / 替换数据集，或撤销这类整体替换时使用。"""
        self._reset_row_segment_bar("action_segment_painted")
        self.action_tree.delete(*self.action_tree.get_children())
        index = self._reload_action_row_index()
        detail_texts = []
        for row, action in enumerate(self.script.actions):
            values = action_row_values(action, row, index)
            detail_texts.append(values[3])
            self.action_tree.insert("", "end", iid=str(row), values=values)
        self._autosize_tree_column(self.action_tree, "detail", 590, detail_texts)
        self._finish_action_tree_refresh()

    def _finish_action_tree_refresh(self):
        total = len(self.script.actions)
        self.record_count_var.set(f"{total} 个动作")
        if total == 0:
            self.empty_action_hint.place(relx=0.5, rely=0.45, anchor="center")
        else:
            self.empty_action_hint.place_forget()
        self._sync_global_script_marker()
        self._update_action_edit_button()

    def _set_action_row(self, row: int) -> None:
        """按当前数据重画一行（行号、摘要、延时）。"""
        if not 0 <= row < len(self.script.actions):
            return
        iid = str(row)
        if not self.action_tree.exists(iid):
            return
        values = action_row_values(self.script.actions[row], row, self._action_rows)
        column_names = tuple(
            column[0] if isinstance(column, (tuple, list)) else column
            for column in ACTION_TREE_COLUMNS
        )
        # mark 列由片段竖条单独维护，这里不覆盖。
        for column, value in zip(column_names, values):
            if column != "mark":
                self.action_tree.set(iid, column, value)

    def _refresh_action_rows(self, rows) -> None:
        """只重画受影响的行（默认：全部行——调用方应尽量给出小集合）。"""
        for row in sorted(set(rows)):
            self._set_action_row(row)
        self._finish_action_tree_refresh()

    def _refresh_one_action_row(self, row: int) -> None:
        """单行编辑后的刷新：数据行号没变，只重画这一行。"""
        self._action_rows.module_objects = module_objects_snapshot()
        self._set_action_row(row)
        self._finish_action_tree_refresh()

    def _sync_action_rows(self, old_ids: list[str]) -> None:
        """按动作 ID 对齐列表与数据：只重画变化点到末尾的那一段。

        ``old_ids`` 是编辑前的动作 ID 序列（旧行数由它的长度得到）。
        """
        index = self._action_rows
        new_ids = [action_id_of(action) for action in self.script.actions]
        index.refresh(self.script.actions, module_objects_snapshot())
        edit = reconcile_action_rows(old_ids, new_ids)
        if edit.structural:
            self._apply_row_edit(edit, old_count=len(old_ids))
            # 结构变了：行号与跳转提示整段平移，按受影响范围重画。
            for row in edit.changed:
                self._set_action_row(row)
        else:
            # 只有被替换的那一行内容变了。
            self._set_action_row(getattr(self, "_last_edited_row", 0))
        self._finish_action_tree_refresh()

    def _apply_row_edit(self, edit: RowEdit, old_count: int) -> None:
        """把 reconcile 的结果落到 Treeview 上。

        iid 就是数据行号，所以插入 / 删除后，变化点之后的每一行都换了 iid——
        直接 move 会让 iid 与行号对不上。这里清掉受影响的那一段再按新顺序插回
        去：单行编辑（无结构变化）不会走到这里；插入、删除、移动只重画变化点
        到末尾的那一段，不重建整个列表。
        """
        touched = [pos for pos, _ in edit.insert] + [pos for pos, _ in edit.move]
        touched += [pos for _, pos in edit.move] + list(edit.delete)
        start = max(0, min(touched) - 1) if touched else 0
        for position in range(start, max(old_count, len(self.script.actions))):
            iid = str(position)
            if self.action_tree.exists(iid):
                self.action_tree.delete(iid)
        for new_row in range(start, len(self.script.actions)):
            values = action_row_values(
                self.script.actions[new_row], new_row, self._action_rows,
            )
            self.action_tree.insert("", new_row, iid=str(new_row), values=values)

    def _sync_global_script_marker(self):
        # v1.68 起普通脚本可内嵌全局模块行（global_detect + jump_row），
        # 它们不代表全局脚本；只有类别为全局或带触发条件才标记为全局脚本。
        category = self.script.settings.get("category", "level")
        is_global = bool(self.script.settings.get("trigger"))
        self.script.is_global = is_global
        marker = "◈ 旧全局触发脚本" if is_global else ""
        self.global_script_marker.configure(text=marker)
        self._refresh_global_trigger_section()

    def _refresh_global_trigger_section(self):
        """全局脚本显示"触发条件 + 语句体"区块；普通脚本隐藏。"""
        if not getattr(self, "trigger_section", None):
            return
        if self.script.is_global:
            self.trigger_section.pack(fill="x")
            trigger = self.script.settings.get("trigger") or {}
            summary = self._trigger_summary(trigger)
            self.trigger_summary_var.set(summary)
            self.trigger_summary_label.configure(
                foreground=COLOR_RED if not trigger.get("template") else COLOR_TEXT,
            )
            if trigger.get("template"):
                self.clear_trigger_button.pack(side="right", padx=pad(6, 0))
            else:
                self.clear_trigger_button.pack_forget()
        else:
            self.trigger_section.pack_forget()

    def _trigger_summary(self, trigger: dict) -> str:
        """触发条件的摘要文本（用于脚本编辑器的触发条件区块）。"""
        template = str(trigger.get("template", ""))
        if not template:
            return "未配置触发条件（编辑后保存，识别成功即触发执行语句体）"
        parts = [Path(template).name]
        region = trigger.get("region") or []
        mode = str(trigger.get("region_mode", ""))
        if mode == "template":
            parts.append("区域：模板")
        elif mode == "window":
            parts.append("区域：目标窗口")
        elif mode == "custom" or len(region) == 4:
            try:
                parts.append("区域：" + ",".join(str(int(part)) for part in region))
            except (TypeError, ValueError):
                pass
        else:
            parts.append("区域：全屏")
        try:
            parts.append(f"持续超过 {int(trigger.get('hold_ms', 1000))} ms")
        except (TypeError, ValueError):
            pass
        return " · ".join(parts)

    def _edit_global_trigger(self):
        trigger = dict(self.script.settings.get("trigger") or {})
        config = GlobalDetectDialog(self.root, trigger, require_click=False).show()
        if config is None:
            return
        config.pop("type", None)
        self.script.settings["trigger"] = config
        self._mark_dirty()
        self._sync_global_script_marker()
        self._set_status("触发条件已更新：识别成功后依次执行脚本内的所有动作", "success")

    def _clear_global_trigger(self):
        self.script.settings.pop("trigger", None)
        self._mark_dirty()
        self._sync_global_script_marker()

    def _reset_script_editor(self):
        """把脚本编辑器重置为空白新脚本（不清除撤销打开栈）。"""
        self.script = self._blank_script_with_activation_draft()
        self.script_path = None
        self.script_requires_new_file = False
        self.script_name_var.set(self.script.name)
        self.record_mode_var.set("auto")
        self.script_category_var.set("关卡")
        self.dirty = False
        self._clear_action_undo()
        self.rebuild_action_tree()
        self._refresh_coordinate_scale_status()
        self._sync_activation_ui_from_script()

    def new_script(self):
        if self.dirty and not self._confirm_discard_unsaved_edits("新建脚本"):
            return
        self._reset_script_editor()
        self.undo_open_stack = []
        self._update_undo_open_button()
        self._set_status("已新建脚本", "success")

    def close_script(self):
        """关闭当前脚本：保留一份快照供撤销打开恢复，然后清空编辑器。"""
        history = self._action_history
        snapshot = {
            "script": copy.deepcopy(self.script),
            "script_path": self.script_path,
            "script_requires_new_file": self.script_requires_new_file,
            "name": self.script_name_var.get(),
            "category": self.script_category_var.get(),
            "dirty": self.dirty,
            "action_undo": copy.deepcopy(history.undo),
            "action_redo": copy.deepcopy(history.redo),
        }
        history = getattr(self, "undo_open_stack", None)
        if history is None:
            history = self.undo_open_stack = []
        history.append(snapshot)
        if len(history) > 10:
            del history[:-10]
        self._reset_script_editor()
        self._update_undo_open_button()
        self._set_status("已关闭脚本，可撤销打开", "success")
        self._log("关闭脚本，可撤销打开")

    def undo_open_script(self):
        """撤销上次的关闭/打开操作，恢复关闭前的脚本及其编辑状态。"""
        history = getattr(self, "undo_open_stack", [])
        if not history:
            self._update_undo_open_button()
            return
        snapshot = history.pop()
        self.script = snapshot["script"]
        self.script_path = snapshot["script_path"]
        self.script_requires_new_file = snapshot["script_requires_new_file"]
        self.script_name_var.set(snapshot["name"])
        self.script_category_var.set(snapshot["category"])
        self.dirty = snapshot["dirty"]
        history = self._action_history
        history.undo = snapshot["action_undo"]
        history.redo = snapshot.get("action_redo", [])
        self.rebuild_action_tree()
        self._refresh_coordinate_scale_status()
        self._sync_activation_ui_from_script()
        self._update_undo_button()
        self._update_redo_button()
        self._update_undo_open_button()
        self._set_status("已撤销打开，恢复关闭前的脚本", "success")

    def _update_undo_open_button(self):
        button = getattr(self, "undo_open_button", None)
        if button is not None:
            button.configure(
                state="normal" if getattr(self, "undo_open_stack", []) else "disabled",
            )

    def open_new_window(self):
        """Launch a second MacroFlow instance starting with a new script."""
        try:
            args = instance_command()
            args.append("--new-script")
            spawn_new_instance(args)
        except Exception as exc:
            self._notify("无法新开窗口", str(exc))
            return
        self._log("已新开一个 MacroFlow 窗口（新建脚本）。")
        self._set_status("已新开窗口", "success")

    def _show_action_context_menu(self, event):
        """动作列表右键菜单：从此行运行 / 单独执行这一行 / 循环执行选中的片段。"""
        row_id = self.action_tree.identify_row(event.y)
        if not row_id:
            return
        # 右键落在已选中的一段里就保留这段选中（「循环执行片段」用它定片段）；
        # 落在别处则只选中右键那一行，避免执行错行。
        if row_id not in self.action_tree.selection():
            self.action_tree.selection_set(row_id)
        index = int(row_id)
        if index >= len(self.script.actions):
            return
        action = self.script.actions[index]
        segment = self._selected_row_segment(self.action_tree)
        menu = tk.Menu(
            self.root, tearoff=False,
            background=COLOR_SURFACE, foreground=COLOR_TEXT,
            activebackground="#1D4358", activeforeground="#FFFFFF",
            borderwidth=1, relief="solid",
        )
        menu.add_command(
            label="▶ 从此行开始运行",
            command=lambda: self.run_current_script(start_index=index, partial_run=True),
        )
        menu.add_command(
            label="▶ 单独执行此动作…",
            command=lambda: self.run_single_action_with_count(index),
        )
        if segment is not None:
            menu.add_command(
                label="▶ 循环执行片段…",
                command=self.run_action_segment,
            )
        if str(action.get("type")) == "script_ref":
            menu.add_separator()
            menu.add_command(
                label="⇪ 在新窗口打开引用的脚本",
                command=lambda: self.open_referenced_script_in_new_window(action),
            )
            menu.add_command(
                label="✎ 在当前编辑器打开",
                command=lambda: self._open_workflow_script_in_editor(action),
            )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def open_referenced_script_in_new_window(self, action: dict):
        """Launch a second MacroFlow window loading the referenced script."""
        ref_value = str(action.get("script", "")).strip()
        if not ref_value:
            self._notify("引用脚本无效", "该引用动作没有脚本路径。")
            return
        ref_path = resolve_path(ref_value)
        if not ref_path.is_file():
            self._notify("引用脚本不存在", f"找不到文件：{ref_value}")
            return
        try:
            args = instance_command()
            args += ["--open-script", str(ref_path)]
            spawn_new_instance(args)
        except Exception as exc:
            self._notify("无法新开窗口", str(exc))
            return
        self._log(f"已在新窗口打开引用的脚本：{ref_path}")
        self._set_status(f"已在新窗口打开 {ref_path.name}", "success")

    def run_single_action_with_count(self, index: int):
        """右键「单独执行此动作…」：先问次数（默认 1 次），再单独执行这一行动作。

        次数是这一行的调用次数：引用脚本行执行一次仍按动作里保存的内部执行
        次数跑，录制动作、识图、连点等动作自身的参数也照常生效。
        """
        repeats = self._ask_repeats(
            "单独执行此动作", "这一行的动作要单独执行几次？",
        )
        if repeats is None:
            return
        self.run_current_script(start_index=index, single_action_repeats=repeats)

    def run_action_segment(self):
        """右键「▶ 循环执行片段…」：把选中的这一段动作循环执行指定次数。

        片段 = 列表里选中的第一行到最后一行（左边那根实心竖条就是它）；
        次数是这一段循环几轮，每一轮按顺序把这段里的动作各跑一次。
        """
        segment = self._selected_row_segment(self.action_tree)
        if segment is None:
            self._notify("循环执行片段", "请先选中片段的第一行到最后一行（至少两行）。")
            return
        first, last = segment
        repeats = self._ask_repeats(
            "循环执行片段", f"第 {first + 1}-{last + 1} 行动作要循环执行几次？",
        )
        if repeats is None:
            return
        self.run_current_script(segment=segment, segment_repeats=repeats)

    def _show_workflow_context_menu(self, event):
        """工作流表格右键菜单：执行这一行 / 循环执行选中的片段 / 打开它的脚本。"""
        row_id = self.workflow_tree.identify_row(event.y)
        if not row_id:
            return
        # 右键落在已选中的一段里就保留这段选中（「循环执行片段」用它定片段）；
        # 落在别处则只选中右键那一行，避免执行错行。
        if row_id not in self.workflow_tree.selection():
            self.workflow_tree.selection_set(row_id)
        index = int(row_id)
        steps = self._workflow_only_steps()
        if index >= len(steps):
            return
        step = steps[index]
        has_script = bool(str(step.get("script", "")).strip())
        module_key = self._workflow_module_key(step) if step.get("kind") == "module" else ""
        segment = self._selected_row_segment(self.workflow_tree)
        if not has_script and not module_key and segment is None:
            return
        menu = tk.Menu(
            self.root, tearoff=False,
            background=COLOR_SURFACE, foreground=COLOR_TEXT,
            activebackground="#1D4358", activeforeground="#FFFFFF",
            borderwidth=1, relief="solid",
        )
        if has_script:
            menu.add_command(
                label="▶ 单独执行此步骤…",
                command=lambda: self.run_workflow_step_with_count(step),
            )
        if segment is not None:
            menu.add_command(
                label="▶ 循环执行片段…",
                command=self.run_workflow_segment,
            )
        if has_script:
            menu.add_command(
                label="⇪ 在新窗口打开脚本",
                command=lambda: self.open_referenced_script_in_new_window(step),
            )
            menu.add_command(
                label="✎ 在当前编辑器打开",
                command=lambda: self._open_workflow_script_in_editor(step),
            )
        elif module_key:
            menu.add_command(
                label="编辑",
                command=lambda: self._open_module_object_editor(module_key),
            )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def run_workflow_step_with_count(self, step: dict):
        """右键「单独执行此步骤…」：先问次数（默认 1 次），再单独跑这一行的脚本。

        次数只作用于这一次单独执行：工作流行自己保存的剩余次数照旧不扣减。
        """
        repeats = self._ask_repeats(
            "单独执行此步骤", "这一行的脚本要单独执行几次？",
        )
        if repeats is None:
            return
        self.run_referenced_script_alone(step, repeats)

    def run_workflow_segment(self):
        """右键「▶ 循环执行片段…」：把选中的这一段步骤循环执行指定次数。

        片段 = 表格里选中的第一行到最后一行（左边那根实心竖条就是它）；
        每一轮里这些行按顺序各执行一次，且不扣减各行自己保存的剩余次数。
        """
        segment = self._selected_row_segment(self.workflow_tree)
        if segment is None:
            self._notify("循环执行片段", "请先选中片段的第一行到最后一行（至少两行）。")
            return
        first, last = segment
        repeats = self._ask_repeats(
            "循环执行片段", f"第 {first + 1}-{last + 1} 行要循环执行几次？",
        )
        if repeats is None:
            return
        self.run_workflow(segment=segment, segment_repeats=repeats)

    def _open_workflow_script_in_editor(self, step: dict):
        """Load a referenced script into the current editor after confirming edits."""
        ref_value = str(step.get("script", "")).strip()
        ref_path = resolve_path(ref_value)
        if not ref_path.is_file():
            self._notify("脚本不存在", f"找不到文件：{ref_value}")
            return
        # 未保存修改的处理统一在 load_script_into_editor 里问一次（保存/放弃/取消）。
        self.load_script_into_editor(ref_path)

    def run_referenced_script_alone(self, ref: dict, repeats: int = 1):
        """单独运行一份被引用脚本（工作流右键「单独执行此步骤…」的入口）。"""
        return self._run_detection_entrypoint(
            self._run_referenced_script_alone_impl, ref, max(1, int(repeats)),
        )

    def _run_referenced_script_alone_impl(self, ref: dict, repeats: int = 1):
        """加载被引用脚本单独执行指定次数，不扣减工作流次数。

        使用该脚本自己的前置窗口与录屏设置（同打开脚本按 F9），
        目标窗口沿用当前编辑器绑定，与工作流执行保持一致。
        """
        script_value = str(ref.get("script", "")).strip()
        script_path = resolve_path(script_value)
        if not script_path.is_file():
            self._notify("脚本不存在", f"找不到文件：{script_value}")
            return
        try:
            script = load_script(script_path)
        except Exception as exc:
            self._notify("无法加载脚本", f"脚本解析失败：{exc}")
            return
        if self.recorder is not None and self.recorder.running:
            self.stop_recording()
        if self.worker and self.worker.is_alive():
            self._notify("正在运行", "已有脚本或工作流正在执行。")
            return
        trigger = dict(script.settings.get("trigger") or {})
        if not script.actions and not trigger.get("template"):
            self._notify("没有动作", f"脚本 {script.name} 没有动作，无法执行。")
            return
        self._begin_detection_run()
        self._ensure_detection_worker()
        try:
            hwnd = self._bound_hwnd()
        except BaseException:
            self._shutdown_detection_worker()
            raise
        activation_enabled = bool(script.settings.get("activation_window_enabled", False))
        activation_signature = script.settings.get("activation_window")
        if isinstance(activation_signature, dict) and activation_signature.get("title"):
            activation_signature = {
                "title": str(activation_signature.get("title", "")),
                "class_name": str(activation_signature.get("class_name", "")),
                "process_path": str(activation_signature.get("process_path", "")),
            }
        else:
            activation_signature = None
        activation_hwnd = None
        try:
            activation_hwnd = self._execution_activation_hwnd(
                hwnd, activation_enabled, activation_signature,
            )
        except RuntimeError:
            self._log("前置窗口未打开，已跳过前置窗口，继续执行脚本。")
        focus_enabled = bool(self.focus_mode_enabled_var.get())
        activate_target = bool(self.activate_target_enabled_var.get())
        self.execution_focus_requested = focus_enabled
        source_screen = dict(script.settings.get("recorded_screen", {})) or None
        self.workflow_stop.clear()
        self._sound("run_start")
        self._hide_main_for_execution()
        self.execution_started_at = time.perf_counter()
        self._set_execution_progress(
            f"单独测试 · {script.name} · 共执行 {repeats} 次 · 正在准备 · F12 停止")
        workflow = getattr(self, "workflow", None)
        self.worker = threading.Thread(
            target=self._run_script_worker,
            args=(list(script.actions), repeats, hwnd, activation_hwnd,
                  source_screen, focus_enabled, activate_target, 0),
            kwargs={
                "trigger": trigger, "script_name": script.name,
                "script_globals_enabled": (
                    bool(self.partial_script_globals_var.get())
                    if hasattr(self, "partial_script_globals_var") else True
                ),
                "workflow_global_modules": (
                    [dict(module) for module in self._global_module_steps()]
                    if not hasattr(self, "partial_workflow_globals_var")
                    or self.partial_workflow_globals_var.get() else []
                ),
                "start_resolution": dict(getattr(workflow, "start_resolution", None) or {}),
                "end_resolution": dict(getattr(workflow, "end_resolution", None) or {}),
                "activation_interval_ms": int(script.settings.get("activation_window_interval_ms", 0)),
            },
            daemon=True,
        )
        self.worker.start()
        self._show_execution_mini()
        self._append_mini_step(f"单独执行测试：脚本 {script.name}，共 {repeats} 次。")

    def _load_startup_script(self, path: Path):
        if not path.is_file():
            self._notify("无法打开引用脚本", f"文件不存在：{path}")
            return
        self.load_script_into_editor(path)

    def _restore_editor_draft(self, draft: dict) -> bool:
        """Restore an editor snapshot captured during the previous shutdown."""
        raw_script = draft.get("script") if isinstance(draft, dict) else None
        if not isinstance(raw_script, dict):
            return False
        try:
            script = MacroScript.from_dict(raw_script)
            ensure_action_ids(script.actions)
        except (TypeError, ValueError, KeyError):
            return False

        self.script = script
        raw_path = str(draft.get("script_path", "") or "").strip()
        self.script_path = resolve_path(raw_path) if raw_path else None
        self.script_requires_new_file = bool(draft.get("script_requires_new_file", False))
        self.script_name_var.set(script.name)
        self.record_mode_var.set("auto")
        self.script_category_var.set(script_category_label(
            script_category_for_path(
                self.script_path, getattr(self, "app_settings", None), script,
            )
        ))
        self.dirty = bool(draft.get("dirty", False))
        self._clear_action_undo()
        self.undo_open_stack = []
        self._update_undo_open_button()
        self.rebuild_action_tree()
        self._refresh_coordinate_scale_status()
        self._sync_activation_ui_from_script()
        self._set_status(f"已恢复上次编辑状态：{script.name}", "success")
        self._log(f"已恢复上次关闭时的编辑状态：{script.name}")
        return True

    def _restore_last_editor_state(self) -> None:
        draft = self.app_settings.get("editor_draft")
        if isinstance(draft, dict) and self._restore_editor_draft(draft):
            return
        self._load_last_script()

    def _load_last_script(self):
        """启动时恢复上次关闭时脚本编辑页正在编辑的脚本。

        记录值在每次设置持久化时写入（含关闭应用），因此总能反映
        上次退出时编辑器打开的文件；文件已不存在时静默跳过。
        """
        raw = str(self.app_settings.get("last_script_path", "")).strip()
        if not raw:
            return
        path = resolve_path(raw)
        if not path.is_file():
            self._log(f"上次编辑的脚本已不存在，跳过恢复：{raw}")
            return
        self.load_script_into_editor(path)

    def _script_category_changed(self, _event=None):
        label = self.script_category_var.get()
        self.script.settings["category"] = script_category_key(label)
        self._mark_dirty()
        self._sync_global_script_marker()
        self._set_status(f"脚本类别已改为：{label}", "success")

    def _set_insert_position(self, above: bool):
        self._apply_insert_position(
            self.insert_position_var, self.insert_above_button, self.insert_below_button, above,
        )

    def open_template_region_manager(self):
        """打开统一的"模板区域"管理模块：查看/修改每个模板图片登记的搜索区域。

        识图与全局识图共用同一份登记（template_regions.json），选中模板时自动导入。
        """
        TemplateRegionManagerDialog(self.root).show()
        self.rebuild_action_tree()
        if getattr(self, "workflow_tree", None) is not None:
            self.rebuild_workflow_tree()

    def jump_to_module_reference(self, path: Path, action_index: int):
        """Open a script and select the referenced module row in the editor."""
        path = Path(path)
        if not path.exists():
            self._notify("引用脚本不存在", f"找不到文件：{path}")
            return
        self.load_script_into_editor(path)
        index = int(action_index)

        def select_row():
            tree = getattr(self, "action_tree", None)
            if tree is None or not 0 <= index < len(self.script.actions):
                return
            row = str(index)
            tree.selection_set(row)
            tree.focus(row)
            tree.see(row)

        self.root.after_idle(select_row)

    def _configure_script_directories(self):
        values = ScriptDirectoriesDialog(
            self.root,
            level_dir=self.level_scripts_dir_var.get(),
            level_pack_dir=self.level_pack_scripts_dir_var.get(),
            switch_dir=self.switch_scripts_dir_var.get(),
            direction_dir=self.direction_scripts_dir_var.get(),
        ).show()
        if not values:
            return
        self.level_scripts_dir_var.set(values["level_dir"])
        self.level_pack_scripts_dir_var.set(values["level_pack_dir"])
        self.switch_scripts_dir_var.set(values["switch_dir"])
        self.direction_scripts_dir_var.set(values["direction_dir"])
        self._level_scripts_dir().mkdir(parents=True, exist_ok=True)
        self._level_pack_scripts_dir().mkdir(parents=True, exist_ok=True)
        self._switch_scripts_dir().mkdir(parents=True, exist_ok=True)
        self._direction_scripts_dir().mkdir(parents=True, exist_ok=True)
        self._persist_sidebar_settings()
        self._set_status("脚本保存目录已更新", "success")
        self._log(
            f"关卡目录：{self._level_scripts_dir()}；关卡封装目录：{self._level_pack_scripts_dir()}；"
            f"切换目录：{self._switch_scripts_dir()}；方向目录：{self._direction_scripts_dir()}",
        )

    def open_script(self):
        initial_dir = self._script_category_dir()
        path = filedialog.askopenfilename(
            parent=self.root, initialdir=initial_dir, title="打开脚本",
            filetypes=[("MacroFlow 脚本 / Python", "*.json *.py"), ("所有文件", "*.*")],
        )
        if path:
            self.load_script_into_editor(Path(path))

    def _confirm_discard_unsaved_edits(self, action: str) -> bool:
        """编辑器有未保存修改时，先问清楚怎么处理再继续。

        以前这种情况只在屏幕上飘一条提示就直接返回：用户点开文件对话框、双击
        脚本，对话框关了、脚本没换，提示一闪而过，看起来就是「双击没反应」；
        编辑器本身也没有任何「未保存」标记，用户根本不知道被什么挡住了。
        现在明确给出三条路：保存后继续 / 放弃修改继续 / 留在当前脚本。
        """
        name = self.script_name_var.get().strip() or self.script.name or "当前脚本"
        answer = messagebox.askyesnocancel(
            "当前修改尚未保存",
            f"当前脚本「{name}」有未保存的修改。\n\n"
            f"是：保存后{action}\n"
            f"否：放弃修改，直接{action}\n"
            "取消：留在当前脚本",
            parent=self.root,
        )
        if answer is None:
            return False
        if answer:
            # 保存失败（或用户在保存流程里取消）时不继续，避免改动被默默丢掉。
            return self.save_current_script() is not None
        return True

    def load_script_into_editor(self, path: Path) -> bool:
        if getattr(self, "dirty", False) and not self._confirm_discard_unsaved_edits(
            f"打开「{Path(path).stem}」",
        ):
            return False
        try:
            self.script = load_script(path)
            ensure_action_ids(self.script.actions)
            # 文件名是脚本引用和工作流定位脚本的唯一外部身份。
            # 脚本在目录中被改名后，JSON 内旧的 name 不能继续覆盖编辑器名称，
            # 否则保存会再次按旧名称写回/移动文件。
            path = Path(path)
            self.script.name = path.stem
            self.script_path = None if path.suffix.lower() == ".py" else path
            self.script_requires_new_file = path.suffix.lower() == ".py"
            self.script_name_var.set(self.script.name)
            self.record_mode_var.set("auto")
            # 类别显示脚本自己的类别：以所在目录为准（保存时按类别进目录），
            # 文件不在任何脚本目录内才用脚本里保存的类别。
            self.script_category_var.set(script_category_label(
                script_category_for_path(
                    path, getattr(self, "app_settings", None), self.script,
                )
            ))
            self.dirty = False
            self._clear_action_undo()
            self.undo_open_stack = []
            self._update_undo_open_button()
            self.rebuild_action_tree()
            self._refresh_coordinate_scale_status()
            self._sync_activation_ui_from_script()
            self._set_status(f"已打开 {path.name}", "success")
            self._log(f"打开脚本：{path}")
            return True
        except Exception as exc:
            self._notify("打开失败", str(exc))
            return False

    def save_current_script(self):
        recorder = getattr(self, "recorder", None)
        if recorder is not None and recorder.running:
            # 录制中的动作在 recorder.actions 里，编辑器动作列表是空的；
            # 此时保存会写出一个永远为空内容的“已保存”文件。
            self._notify("正在录制", "请先停止录制（F8）再保存脚本。")
            return None
        name = self.script_name_var.get().strip() or "未命名脚本"
        self.script.name = name
        self.script.settings = self._current_script_settings()
        category_var = getattr(self, "script_category_var", None)
        category_label = category_var.get() if category_var is not None else "关卡"
        self.script.settings["category"] = script_category_key(category_label)
        ensure_action_ids(self.script.actions)
        self.script.is_global = is_global_script(self.script.to_dict())
        self._refresh_coordinate_scale_status()
        if category_label == "关卡封装":
            target_dir = self._level_pack_scripts_dir()
        elif category_label == "切换":
            target_dir = self._switch_scripts_dir()
        elif category_label == "方向":
            target_dir = self._direction_scripts_dir()
        else:
            target_dir = self._level_scripts_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        target = self.script_path
        moved_from = None
        if self.script_requires_new_file:
            target = available_script_path(name, target_dir)
        elif target is None or target.stem != name:
            # 改名：保存成功后删除旧文件，避免孤儿文件与陈旧引用
            # （与“类别变化”分支的 moved_from 语义一致）。
            moved_from = target
            target = available_script_path(name, target_dir)
        elif target.parent != target_dir:
            # 类别变化（或脚本应归入其他目录）：保存到新目录并移走旧位置的文件。
            moved_from = target
            target = available_script_path(name, target_dir)
        try:
            if target.is_file():
                # 覆盖已存在的脚本文件：自动把旧版本归档到备份目录。
                archive = archive_overwritten_script(target)
                if archive:
                    self._log(f"覆盖前已备份旧版本：{display_path(archive)}")
            self.script_path = save_script(self.script, target)
            self.script_requires_new_file = False
            self.dirty = False
            self._clear_action_undo()
            hotkey_bindings_updated = 0
            if (
                moved_from is not None
                and moved_from != self.script_path
                and category_label == "方向"
            ):
                hotkey_bindings_updated = remap_hotkey_script_bindings(
                    self.hotkey_scripts, moved_from, self.script_path,
                )
                if hotkey_bindings_updated:
                    self._apply_hotkey_bindings()
                    self._refresh_hotkey_summary()
                    self._persist_sidebar_settings()
            self.refresh_script_files()
            if getattr(self, "workflow_tree", None) is not None:
                self.rebuild_workflow_tree()
            if moved_from is not None and moved_from != self.script_path:
                try:
                    moved_from.unlink()
                except OSError:
                    pass
            if moved_from is not None:
                self._set_status(f"已保存并移动到 {self.script_path.parent.name}/{self.script_path.name}", "success")
                self._log(f"保存脚本并移动：{moved_from} → {self.script_path}")
                if hotkey_bindings_updated:
                    self._log(f"已同步 {hotkey_bindings_updated} 个快捷键脚本绑定")
            else:
                self._set_status(f"已保存 {self.script_path.name}", "success")
                self._log(f"保存脚本：{self.script_path}")
            return self.script_path
        except Exception as exc:
            self._notify("保存失败", str(exc))
            return None

    def refresh_script_files(self):
        pass

    def _selected_action_index(self) -> int | None:
        selected = self.action_tree.selection()
        return int(selected[0]) if selected else None

    def _clear_captured_search_query_kind(self, *_args):
        """Manual edits switch the search back to fuzzy cross-type matching."""
        self._key_search_query_kind = ""

    def _set_search_capture_buttons_state(self, state: str):
        button = getattr(self, "input_search_capture_button", None)
        if button is None:
            return "break"
        try:
            button.configure(state=state)
        except tk.TclError:
            pass

    def start_input_search_capture(self):
        """Capture the next physical key or mouse button for input search."""
        if getattr(self, "_input_search_capturer", None) is not None:
            return "break"
        self._set_search_capture_buttons_state("disabled")
        self.key_search_match_var.set("请按下要搜索的键或鼠标按键…按 Esc 取消")

        def on_input(kind, value):
            try:
                self.root.after(0, self._apply_captured_search_input, kind, value)
            except tk.TclError:
                pass

        def on_cancel():
            try:
                self.root.after(0, self._cancel_search_capture)
            except tk.TclError:
                pass

        capturer = InputCapturer(on_input, on_cancel)
        self._input_search_capturer = capturer
        if not capturer.start():
            self._input_search_capturer = None
            self._set_search_capture_buttons_state("normal")
            self.key_search_match_var.set("无法捕获键鼠输入")
        return "break"

    def _apply_captured_search_input(self, kind: str, value):
        query_kind = str(kind).strip().casefold()
        if query_kind == "mouse":
            value = {
                "left": "左键", "right": "右键", "middle": "中键",
            }.get(str(value).strip().casefold(), str(value))
        else:
            query_kind = "key"
            value = vk_to_key_name(int(value))
        self.key_search_var.set(value)
        self._key_search_query_kind = query_kind
        self._finish_search_capture()
        self._search_key_actions(1)

    def _cancel_search_capture(self):
        self._finish_search_capture()
        self.key_search_match_var.set("已取消键鼠检测")

    def _finish_search_capture(self):
        capturer = getattr(self, "_input_search_capturer", None)
        self._input_search_capturer = None
        if capturer is not None:
            try:
                capturer.stop()
            except Exception:
                pass
        self._set_search_capture_buttons_state("normal")

    def _search_key_actions(self, direction: int = 1):
        state = {
            "全部": "all", "按下": "down", "抬起": "up", "Press": "press",
        }.get(self.key_search_state_var.get(), "all")
        query = self.key_search_var.get()
        query_kind = getattr(self, "_key_search_query_kind", "")
        matches = [
            index for index, action in enumerate(self.script.actions)
            if key_action_matches(action, query, state, query_kind=query_kind)
        ]
        if not query.strip() and state == "all":
            matches = []
        self.key_search_match_var.set(f"匹配 {len(matches)} 项" if matches else "未找到")
        if not matches:
            return "break"
        current = self._selected_action_index()
        if current in matches:
            position = matches.index(current)
            target = matches[(position + (1 if direction >= 0 else -1)) % len(matches)]
        else:
            target = matches[0] if direction >= 0 else matches[-1]
        if target < len(self.script.actions):
            self.action_tree.selection_set(str(target))
            self.action_tree.focus(str(target))
            self.action_tree.see(str(target))
        return "break"

    def _clear_key_search(self):
        self._finish_search_capture()
        self.key_search_var.set("")
        self._key_search_query_kind = ""
        self.key_search_state_var.set("全部")
        self.key_search_delay_var.set("0")
        self.key_search_match_var.set("")

    def _set_matching_key_action_delays(self):
        query = self.key_search_var.get().strip()
        if not query:
            self.key_search_match_var.set("请先输入按键")
            return "break"
        try:
            delay = int(self.key_search_delay_var.get().strip())
            if delay < 0:
                raise ValueError
        except (TypeError, ValueError):
            self._notify("参数错误", "统一前延时请输入不小于 0 的整数毫秒值")
            return "break"
        state = {
            "全部": "all", "按下": "down", "抬起": "up", "Press": "press",
        }.get(self.key_search_state_var.get(), "all")
        query_kind = getattr(self, "_key_search_query_kind", "")
        candidate_indices = [
            index for index, action in enumerate(self.script.actions)
            if key_action_matches(action, query, state, query_kind=query_kind)
        ]
        if not candidate_indices:
            self.key_search_match_var.set("未找到")
            return "break"
        self._checkpoint_action_edit()
        changed = set_matching_key_action_delays(
            self.script.actions, query, state, delay, query_kind=query_kind,
        )
        self._mark_dirty()
        # 只重画延时真的改了的行。
        for row in changed:
            self._set_action_row(row)
        self.key_search_match_var.set(f"已统一 {len(changed)} 项为 {delay} ms")
        if changed and changed[0] < len(self.script.actions):
            self.action_tree.selection_set(str(changed[0]))
            self.action_tree.focus(str(changed[0]))
            self.action_tree.see(str(changed[0]))
        return "break"

    def _select_all_actions(self, _event=None):
        """Select every action row when Ctrl+A is pressed in the script list."""
        rows = self.action_tree.get_children()
        if rows:
            self.action_tree.selection_set(*rows)
            self.action_tree.focus(rows[0])
            self.action_tree.see(rows[0])
        return "break"

    def _update_undo_button(self):
        button = getattr(self, "undo_button", None)
        if button is not None:
            button.configure(state="normal" if self._has_undo_steps() else "disabled")

    def _update_redo_button(self):
        button = getattr(self, "redo_button", None)
        if button is not None:
            button.configure(state="normal" if self._has_redo_steps() else "disabled")

    def _clear_action_undo(self):
        self.action_edit_history = ActionEditHistory()
        self._update_undo_button()
        self._update_redo_button()

    def _checkpoint_action_edit(self, rows=None):
        """记录一次编辑前的动作列表。

        ``rows`` 给出这次只改了哪几行时用行级记录（成本与动作总数无关）；
        不给（插入 / 删除 / 移动这类结构变化）时记录整表快照。
        """
        history = self._action_history
        had_redo = bool(history.redo)
        if rows is not None and len(rows) == 1:
            history.checkpoint_row(self.script.actions, int(rows[0]))
        else:
            history.checkpoint(self.script.actions)
        if had_redo and not history.redo:
            # 新的编辑使“重做”历史失效：撤销之后改动作，重做栈作废。
            self._update_redo_button()
        self._update_undo_button()

    def _undo_redo_action_edit(self, redo: bool):
        """撤销/重做脚本编辑。

        行级记录只装回被改动的那一行，但行号与跳转提示可能整体平移，
        所以这里按整表重画——撤销本身是低频操作，正确性优先。
        """
        history = self._action_history
        selected = self._selected_action_index()
        step = history.step(self.script.actions, redo)
        if step is None:
            if redo:
                self._update_redo_button()
            else:
                self._update_undo_button()
            return
        self.script.actions = step[0]
        self._mark_dirty()
        self.rebuild_action_tree()
        if self.script.actions and selected is not None:
            restored_index = min(selected, len(self.script.actions) - 1)
            self.action_tree.selection_set(str(restored_index))
            self.action_tree.see(str(restored_index))
        self._update_undo_button()
        self._update_redo_button()
        self._set_status("已重做上一次脚本编辑" if redo else "已撤销上一次脚本编辑", "success")

    def _insert_action(self, action: dict):
        index = self._selected_action_index()
        position_var = getattr(self, "insert_position_var", None)
        position = position_var.get() if position_var is not None else "below"
        if position == "above":
            insert_at = index if index is not None else 0
        else:
            insert_at = len(self.script.actions) if index is None else index + 1
        action = dict(action)
        action[ACTION_ID_KEY] = new_action_id()
        old_ids = [action_id_of(item) for item in self.script.actions]
        self._checkpoint_action_edit()
        self.script.actions.insert(insert_at, action)
        self._mark_dirty()
        self._sync_action_rows(old_ids)
        self.action_tree.selection_set(str(insert_at))
        self.action_tree.see(str(insert_at))
        return insert_at

    def add_delay(self):
        value = DurationDialog(self.root, "插入延时", "延时时间：", 500).show()
        if value is not None:
            self._insert_action({"type": "delay", "ms": value, "delay_ms": 0})

    def add_wait_mobs_absent(self):
        value = DurationDialog(self.root, "等待小怪消失",
                               "连续未检测到小怪才继续（含精英，不含 BOSS）：", 5000).show()
        if value is not None:
            self._insert_action({"type": "ssjj_wait_mobs_absent", "duration_ms": value, "delay_ms": 0})

    def add_page(self):
        from macroflow.ui.dialogs.page_action import PageActionDialog
        ensure_action_ids(self.script.actions)
        action = PageActionDialog(
            self.root, actions=self.script.actions,
        ).show()
        if action:
            self._insert_action(action)

    def add_rebind_window(self):
        self._insert_action({"type": "rebind_window", "delay_ms": 0})

    def add_activate_window(self):
        selected = WindowPicker(
            self.root, title="选择要前置的窗口", confirm_text="前置此窗口",
        ).show()
        if selected:
            self._insert_action({
                "type": "activate_window",
                "window": {
                    "title": selected.title,
                    "class_name": selected.class_name,
                    "process_path": selected.process_path,
                },
                "delay_ms": 0,
            })

    def add_jump(self):
        ensure_action_ids(self.script.actions)
        action = JumpActionDialog(self.root, actions=self.script.actions).show()
        if action:
            self._insert_action(action)

    def add_key(self):
        action = KeyActionDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_key_sequence(self):
        action = KeySequenceDialog(self.root).show()
        if action:
            self._insert_action(action)

    def open_ssjj_coordinates(self):
        """用户自己要的浮窗：手动打开后执行结束不再收回。"""
        self._ssjj_panel_auto_opened = False
        self._ensure_ssjj_coordinate_panel()

    def show_ssjj_panel_for_route(self):
        """键鼠连续路线开始执行时自动显示游戏监测浮窗。

        用户自己开着的浮窗保持原样；这次由执行自动打开的记下来，执行结束后收回。
        """
        panel = getattr(self, '_ssjj_coordinates', None)
        if panel is not None and panel.window.winfo_exists():
            panel.show()
            return
        self._ensure_ssjj_coordinate_panel()
        self._ssjj_panel_auto_opened = True

    def close_ssjj_panel_after_run(self):
        """执行结束：只收回这次由执行自动打开的浮窗，用户自己开的保持显示。"""
        if not getattr(self, '_ssjj_panel_auto_opened', False):
            return
        self._ssjj_panel_auto_opened = False
        panel = getattr(self, '_ssjj_coordinates', None)
        if panel is not None and not panel.closed:
            panel.close()

    def _ensure_ssjj_coordinate_panel(self):
        from macroflow.execution.memory_plugin import MemoryPluginUnavailable, plugin
        panel = getattr(self, '_ssjj_coordinates', None)
        if panel is not None and panel.window.winfo_exists():
            panel.show()
            return
        try:
            panel = plugin.create_coordinate_panel(self)
        except MemoryPluginUnavailable as exc:
            self._set_status("未安装本地内存插件", "danger")
            self._log(str(exc))
            return
        self._ssjj_coordinates = panel

    def _quit_app(self):
        panel = getattr(self, '_ssjj_coordinates', None)
        if panel is not None and panel.window.winfo_exists() and not panel.prepare_exit():
            self._notify('路线尚未保存', '请先在游戏坐标浮窗中插入路线，或取消无效录制。')
            return
        return super()._quit_app()

    def add_python_script(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="选择 脚本逻辑脚本（main(ctx)）",
            initialdir=self._script_category_dir(), filetypes=[("脚本", "*.py")],
        )
        if path:
            try:
                self._insert_action(load_script(path).actions[0])
            except Exception as exc:
                self._notify("脚本无效", str(exc))

    def add_text(self):
        text = simpledialog.askstring("插入文本", "要输入的文本：", parent=self.root)
        if text is not None:
            self._insert_action({"type": "text", "text": text, "char_delay_ms": 15, "delay_ms": 0})

    def add_notice(self):
        text = simpledialog.askstring("添加浮动提醒", "提醒会显示 3 秒，脚本不会暂停。\n提醒文字：", parent=self.root)
        if text is not None and text.strip():
            self._insert_action({
                "type": "notice", "text": text.strip(),
                "duration_ms": 3000, "delay_ms": 0,
            })

    def add_mouse_move(self):
        action = MouseMoveDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_click(self):
        action = ClickDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_turn(self):
        action = TurnActionDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_repeat_click(self):
        action = RepeatClickDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_scroll(self):
        action = ScrollDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_scroll_sequence(self):
        action = ScrollSequenceDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_ocr_compare(self):
        ensure_action_ids(self.script.actions)
        action = OcrCompareActionDialog(
            self.root, actions=self.script.actions,
        ).show()
        if action:
            self._insert_action(action)

    def add_multi_condition_click(self):
        action = MultiConditionClickDialog(self.root).show()
        if action:
            self._insert_action(action)

    def test_row_list_condition_click(self, action: dict, on_complete=None,
                                      cancel_event=None, source="screen"):
        """Run a one-shot, non-clicking diagnostic scan for a row-list action.

        ``source`` selects the frame under test: ``"screen"`` captures the
        current screen, ``"image"`` reads the action's chosen test image.
        """
        def reject(message: str) -> None:
            if on_complete is not None:
                on_complete(None, message, 0, False)

        if getattr(self, "worker", None) and self.worker.is_alive():
            self._notify("无法测试识别", "当前已有脚本正在执行，请先停止执行。")
            reject("当前已有脚本正在执行")
            return
        if getattr(self, "_row_list_diagnostic_running", False):
            self._notify("无法测试识别", "当前已有列表逐行识别诊断正在执行，请稍候。")
            reject("当前已有列表逐行识别诊断正在执行")
            return
        image_source = str(source) == "image"
        image_path = str(action.get("screenshot_path", "")).strip() if image_source else ""
        if image_source and not image_path:
            self._notify("无法测试识别", "请先点「选择图片…」选一张整屏截图。")
            reject("未选择测试图片")
            return
        cancel_event = cancel_event or threading.Event()
        started_at = time.perf_counter()
        self._row_list_diagnostic_running = True
        # 选图测试不截当前屏幕，无需隐藏窗口或绑定游戏窗口。
        need_screen = not image_source
        hwnd = self._bound_hwnd() if need_screen else None
        source_label = "当前屏幕" if need_screen else "选择的图片"
        self._log(f"列表逐行识别诊断：开始识别全部行（{source_label}，不会点击）。")
        result_lines: list[str] = []
        try:
            hidden_states = (
                self._hide_macroflow_windows_for_diagnostic() if need_screen else None
            )
        except Exception as exc:
            self._row_list_diagnostic_running = False
            self._row_list_diagnostic_kind = ""
            self._notify("无法测试识别", str(exc))
            reject(str(exc))
            return

        def run_diagnostic():
            error = None
            diagnostic_result = None
            original_wait = self.player.on_ocr_engine_wait
            self.player.on_ocr_engine_wait = lambda: (
                not cancel_event.is_set()
                and (original_wait() if original_wait else True)
            )
            try:
                diagnostic_result = self.player._diagnose_row_list_condition_click(
                    action, hwnd, result_sink=result_lines.append,
                    image_path=image_path or None,
                )
            except Exception as exc:
                error = exc
            finally:
                self.player.on_ocr_engine_wait = original_wait
                self._ui(
                    self._finish_row_list_diagnostic,
                    result_lines,
                    error,
                    hidden_states,
                    diagnostic_result,
                    on_complete,
                    started_at,
                    cancel_event,
                )

        threading.Thread(target=run_diagnostic, daemon=True).start()

    def _macroflow_diagnostic_window_candidates(self) -> list[tk.Misc]:
        """Collect every Tk top-level owned by MacroFlow for a short hide cycle."""
        windows: list[tk.Misc] = []
        seen: set[str] = set()

        def add(widget) -> None:
            if widget is None:
                return
            try:
                top = widget.winfo_toplevel()
                if not top.winfo_exists():
                    return
                key = str(top.winfo_id())
            except (AttributeError, tk.TclError):
                return
            if key not in seen:
                seen.add(key)
                windows.append(top)

        def visit(widget) -> None:
            add(widget)
            try:
                children = widget.winfo_children()
            except (AttributeError, tk.TclError):
                return
            for child in children:
                visit(child)

        visit(self.root)
        for attribute in ("mini_window", "execution_notice_window", "cursor_tracking_mini"):
            add(getattr(self, attribute, None))
        return windows

    def _hide_macroflow_windows_for_diagnostic(self) -> list[tuple[tk.Misc, str]]:
        """Hide MacroFlow windows while leaving the bound external window untouched."""
        try:
            self._row_list_diagnostic_grab_window = self.root.grab_current()
        except tk.TclError:
            self._row_list_diagnostic_grab_window = None
        grab_window = self._row_list_diagnostic_grab_window
        if grab_window is not None:
            try:
                grab_window.grab_release()
            except tk.TclError:
                pass

        hidden_states: list[tuple[tk.Misc, str]] = []
        for window in self._macroflow_diagnostic_window_candidates():
            try:
                state = str(window.state())
                if state == "withdrawn":
                    continue
                hidden_states.append((window, state))
                window.withdraw()
            except tk.TclError:
                continue
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass
        return hidden_states

    def _restore_macroflow_windows_after_diagnostic(
            self, hidden_states: list[tuple[tk.Misc, str]]) -> None:
        """Restore exactly the MacroFlow windows that were visible before scanning."""
        for window, state in hidden_states:
            try:
                if not window.winfo_exists():
                    continue
                window.deiconify()
                if state != "normal":
                    window.state(state)
            except tk.TclError:
                continue
        # The recognition dialog is still waiting in its original modal loop.
        # Its grab was released before hiding so the new result window remains
        # usable; the dialog itself is restored as an ordinary window.
        self._row_list_diagnostic_grab_window = None
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def _finish_row_list_diagnostic(
            self, result_lines: list[str], error: Exception | None,
            hidden_states: list[tuple[tk.Misc, str]] | None, diagnostic_result=None,
            on_complete=None, started_at: float | None = None,
            cancel_event=None) -> None:
        """Restore the app and show the completed diagnostic in a new window."""
        elapsed_ms = round(max(0.0, time.perf_counter() - (started_at or time.perf_counter())) * 1000)
        cancelled = bool(cancel_event is not None and cancel_event.is_set())
        if hidden_states is not None:
            self._restore_macroflow_windows_after_diagnostic(hidden_states)
        self._row_list_diagnostic_running = False
        if on_complete is not None:
            matched_rows = 0
            if isinstance(diagnostic_result, dict):
                cells = diagnostic_result.get("cells", [])
                by_row = {}
                left_column = int(diagnostic_result.get("left_column", -1)) + 1
                right_column = int(diagnostic_result.get("right_column", -1)) + 1
                for cell in cells:
                    by_row.setdefault(cell.get("row"), {})[cell.get("column")] = cell.get("matched")
                matched_rows = sum(
                    bool(values.get(left_column)) and bool(values.get(right_column))
                    for values in by_row.values()
                )
            on_complete(
                {"matched_rows": matched_rows} if diagnostic_result is not None else None,
                "已取消" if cancelled else error,
                elapsed_ms,
                cancelled,
            )
        if cancelled:
            return
        if isinstance(diagnostic_result, dict):
            RowRecognitionResultDialog(
                self.root, diagnostic_result, error,
            ).show()
        else:
            RowListDiagnosticResultDialog(
                self.root, list(result_lines), error,
            ).show()

    def add_row_list_condition_click(self):
        ensure_action_ids(self.script.actions)
        dialog = RowListConditionClickDialog(self.root, actions=self.script.actions)
        dialog.on_test = self.test_row_list_condition_click
        action = dialog.show()
        if action:
            self._insert_action(action)

    def add_open_app(self):
        action = OpenAppDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_close_app(self):
        action = CloseAppDialog(self.root).show()
        if action:
            self._insert_action(action)

    def add_set_resolution(self):
        action = SetResolutionActionDialog(
            self.root, settings={"resolution_styles": self.resolution_styles},
        ).show()
        if action:
            self._insert_action(action)

    def add_block(self):
        self._insert_action({"type": "block", "delay_ms": 0})

    def add_global_detect(self):
        # 普通脚本内嵌全局模块行：播放到该行时启用全局检测，触发后跳转到脚本第 N 行。
        # 全局脚本的触发条件在"触发条件"区块配置，不能添加模块行。
        if self.script.settings.get("trigger"):
            self._notify(
                "不能添加",
                "全局脚本在“触发条件”区块配置识别设置，不需要也不能添加全局模块行。",
            )
            return
        ensure_action_ids(self.script.actions)
        action = GlobalDetectDialog(self.root, jump=True, actions=self.script.actions).show()
        if action:
            self._insert_action(action)

    def add_module(self):
        """打开模块选择窗口，把选中的模块对象 / 特殊动作插入脚本。

        支持在选择器中用 Ctrl / Shift 多选；每个模块仍单独经过自身需要的
        行级配置窗口。多选插入时保持列表顺序，向上插入时反向调用底层插入
        方法以抵消插入位置变化。
        """
        ensure_action_ids(self.script.actions)
        selected = ModulePickerDialog(
            self.root, actions=self.script.actions, multi_select=True,
        ).show()
        if not selected:
            return
        selected_actions = selected if isinstance(selected, list) else [selected]
        configured_actions = []
        for action in selected_actions:
            if action.get("module_ref") and action.get("module_category") in (
                    "script_global", "global", "special") and self.script.settings.get("trigger"):
                self._notify(
                    "不能添加",
                    "全局脚本在“触发条件”区块配置识别设置，不能添加全局模块行。",
                )
                continue
            module_key = str(action.get("module_key") or action.get("template", ""))
            module_obj = registered_module_object(module_key)
            if module_obj and module_obj.get("recognize") == "number":
                configured = edit_action(
                    self.root, action, all_actions=self.script.actions,
                )
                if configured is None:
                    continue
                action = configured
            if action.get("module_ref") and action.get("module_category") in (
                    "workflow_global", "script_global", "global"):
                configured = GlobalDetectDialog(
                    self.root, action, jump=True, actions=self.script.actions,
                ).show()
                if configured is None:
                    continue
                action = configured
            configured_actions.append(action)

        position_var = getattr(self, "insert_position_var", None)
        position = position_var.get() if position_var is not None else "below"
        if position == "above":
            configured_actions.reverse()
        for action in configured_actions:
            self._insert_action(action)

    def edit_selected_action(self):
        index = self._selected_action_index()
        if index is None:
            self._notify("编辑动作", "请先选择一条动作。")
            return
        if self.script.actions[index].get("type") in (
                "restart_workflow", "end_current_script", "block",
        ):
            self._set_status("特殊模块为固定动作，无需编辑", "success")
            return
        ensure_action_ids(self.script.actions)
        updated = edit_action(
            self.root, self.script.actions[index], self.script.actions,
            on_row_list_test=self.test_row_list_condition_click,
            settings={"resolution_styles": self.resolution_styles},
        )
        if updated:
            # 只改了这一行：撤销记录也只留这一行，不动其它行、不重新测量列宽。
            self._checkpoint_action_edit([index])
            self.script.actions[index] = updated
            self._mark_dirty()
            self._refresh_one_action_row(index)
            self.action_tree.selection_set(str(index))

    def _update_action_edit_button(self, _event=None):
        button = getattr(self, "edit_action_button", None)
        if button is None:
            return
        index = self._selected_action_index()
        editable = (
            index is not None
            and index < len(self.script.actions)
            and self.script.actions[index].get("type") not in (
                "restart_workflow", "end_current_script", "block",
            )
        )
        button.configure(state="normal" if editable else "disabled")

    def delete_actions(self):
        selected = sorted((int(item) for item in self.action_tree.selection()), reverse=True)
        if not selected:
            self._notify("删除动作", "请先选择一行或多行动作。")
            return
        next_selection = max(0, min(selected) - 1)
        old_ids = [action_id_of(item) for item in self.script.actions]
        self._checkpoint_action_edit()
        for index in selected:
            if index < len(self.script.actions):
                self.script.actions.pop(index)
        self._mark_dirty()
        self._sync_action_rows(old_ids)
        if self.script.actions:
            # Prefer the previous row; deleting the first row selects its successor.
            next_selection = min(next_selection, len(self.script.actions) - 1)
            item = str(next_selection)
            self.action_tree.selection_set(item)
            self.action_tree.focus(item)
            self.action_tree.see(item)
        self._set_status(f"已删除 {len(selected)} 行动作，可使用撤销恢复", "success")

    def copy_selected_actions_down(self):
        selected = sorted({int(item) for item in self.action_tree.selection()})
        if not selected:
            self._notify("向下复制", "请先选择一行或连续多行动作。")
            return
        if selected != list(range(selected[0], selected[-1] + 1)):
            self._notify("无法复制", "请选择连续的多行动作后再复制。")
            return
        if selected[-1] >= len(self.script.actions):
            return
        copies = clone_actions_with_new_ids(self.script.actions[selected[0]:selected[-1] + 1])
        insert_at = selected[-1] + 1
        old_ids = [action_id_of(item) for item in self.script.actions]
        self._checkpoint_action_edit()
        self.script.actions[insert_at:insert_at] = copies
        self._mark_dirty()
        self._sync_action_rows(old_ids)
        copied_rows = [str(index) for index in range(insert_at, insert_at + len(copies))]
        if copied_rows:
            self.action_tree.selection_set(*copied_rows)
            self.action_tree.see(copied_rows[-1])
        self._set_status(f"已向下复制 {len(copies)} 行动作", "success")

    def _insert_script_position(self) -> int | None:
        """计算插入位置；未选中行且脚本已有动作时提示并返回 None。"""
        selected = sorted({int(item) for item in self.action_tree.selection()})
        if not selected and self.script.actions:
            self._notify("插入脚本", "请先选择插入位置所在的动作行。")
            return None
        position_var = getattr(self, "insert_position_var", None)
        position = position_var.get() if position_var is not None else "below"
        if position == "above":
            return selected[0] if selected else 0
        return min(len(self.script.actions), selected[-1] + 1) if selected else 0

    def _pick_script_files(self) -> list[Path] | None:
        """文件多选 + 校验每个文件都可解析为 MacroFlow 脚本。"""
        selected = filedialog.askopenfilenames(
            parent=self.root,
            initialdir=self._script_category_dir(),
            title="选择要插入的脚本（可 Ctrl/Shift 多选）",
            filetypes=[("MacroFlow 脚本 / Python", "*.json *.py"), ("所有文件", "*.*")],
        )
        if not selected:
            return None
        paths = [Path(path) for path in selected]
        for path in paths:
            try:
                # Validate every selected file before changing the current script.
                load_script(path)
            except Exception as exc:
                self._notify("无法插入脚本", f"{path.name}：{exc}")
                return None
        return paths

    @staticmethod
    def _script_reference_action(path: Path) -> dict:
        ref_action = {
            "type": "script_ref",
            "script": display_path(path),
            "repeats": 1,
            "delay_ms": 0,
            "after_delay_ms": 0,
        }
        ref_action[ACTION_ID_KEY] = new_action_id()
        return ref_action

    @staticmethod
    def _expanded_script_actions(path: Path) -> list[dict]:
        """逐行复制一个脚本，重建行 ID 并同步映射跳转引用。"""
        return clone_actions_with_new_ids(load_script(path).actions)

    def _insert_script_actions(self, insert_at: int, actions: list[dict]):
        old_ids = [action_id_of(item) for item in self.script.actions]
        self._checkpoint_action_edit()
        self.script.actions[insert_at:insert_at] = actions
        self._mark_dirty()
        self._sync_action_rows(old_ids)
        selected_rows = [
            str(index) for index in range(insert_at, insert_at + len(actions))
        ]
        if selected_rows:
            self.action_tree.selection_set(*selected_rows)
            self.action_tree.see(selected_rows[-1])

    def _insert_script(self, expanded: bool):
        """插入脚本：expanded=False 插入一行引用动作（实时读取原脚本），
        expanded=True 逐行复制到当前位置（插入后可单独修改）。"""
        insert_at = self._insert_script_position()
        if insert_at is None:
            return
        paths = self._pick_script_files()
        if paths is None:
            return
        if expanded:
            actions = []
            for path in paths:
                actions.extend(self._expanded_script_actions(path))
            self._insert_script_actions(insert_at, actions)
            self._notify(
                "已逐行插入脚本",
                f"{len(paths)} 个脚本 · 共 {len(actions)} 行插入到第 {insert_at + 1} 行，插入后可单独修改",
            )
        else:
            actions = [self._script_reference_action(path) for path in paths]
            self._insert_script_actions(insert_at, actions)
            if len(paths) == 1:
                detail = (
                    f"{paths[0].stem} · 执行时实时读取该脚本 · "
                    f"插入到第 {insert_at + 1} 行"
                )
            else:
                detail = (
                    f"共 {len(paths)} 个脚本 · 执行时实时读取原脚本 · "
                    f"插入到第 {insert_at + 1} 行起"
                )
            self._notify("已插入脚本引用", detail)

    @staticmethod
    def _expanded_action_range(source_actions: list[dict], start_row: int,
                               end_row: int) -> list[dict]:
        if not 1 <= start_row <= end_row <= len(source_actions):
            raise ValueError("插入行号超出脚本范围。")
        prepared = copy.deepcopy(source_actions)
        # 先按完整源脚本迁移旧版行号跳转，再截取区间并重建区间内的动作 ID。
        ensure_action_ids(prepared)
        selected = prepared[start_row - 1:end_row]
        for action in selected:
            for row_field, target_field in (
                ("jump_row", "jump_action_id"),
                ("timeout_jump_row", "timeout_jump_action_id"),
                ("found_jump_row", "found_jump_action_id"),
                ("equal_jump_row", "equal_jump_action_id"),
                ("not_equal_jump_row", "not_equal_jump_action_id"),
            ):
                if action.get(target_field) or row_field not in action:
                    continue
                try:
                    target_row = int(action[row_field])
                except (TypeError, ValueError):
                    continue
                if 1 <= target_row <= len(prepared):
                    action[target_field] = prepared[target_row - 1][ACTION_ID_KEY]
        source_ids = {action_id_of(action) for action in prepared}
        selected_ids = {action_id_of(action) for action in selected}
        if any(str(action.get(field, "")).strip() in source_ids - selected_ids
               for action in selected for field in JUMP_TARGET_KEYS):
            raise ValueError("所选行有跳转指向范围外的行，请把目标行也包含进来。")
        return clone_actions_with_new_ids(selected)

    def _insert_script_range(self):
        """Preview a script and copy a chosen contiguous row range into this script."""
        insert_at = self._insert_script_position()
        if insert_at is None:
            return
        selected = filedialog.askopenfilename(
            parent=self.root,
            initialdir=self._script_category_dir(),
            title="选择要插入指定行的脚本",
            filetypes=[("MacroFlow 脚本 / Python", "*.json *.py"), ("所有文件", "*.*")],
        )
        if not selected:
            return
        path = Path(selected)
        try:
            script = load_script(path)
            if not script.actions:
                self._notify("无法插入脚本", f"{path.name} 没有动作行。")
                return
            preview_actions = copy.deepcopy(script.actions)
            ensure_action_ids(preview_actions)
            action_rows = ActionRowIndex(preview_actions, module_objects_snapshot())
            rows = [action_row_values(action, index, action_rows)
                    for index, action in enumerate(preview_actions)]
        except Exception as exc:
            self._notify("无法插入脚本", f"{path.name}：{exc}")
            return
        selected_range = ScriptRangeInsertDialog(self.root, path.name, rows).show()
        if selected_range is None:
            return
        start_row, end_row = selected_range
        try:
            actions = self._expanded_action_range(preview_actions, start_row, end_row)
        except ValueError as exc:
            self._notify("无法插入脚本", str(exc))
            return
        self._insert_script_actions(insert_at, actions)
        detail = (f"{path.name} 第 {start_row}–{end_row} 行，共 {len(actions)} 行"
                  f"插入到当前脚本第 {insert_at + 1} 行")
        self._notify("已插入脚本指定行", detail)

    def move_action(self, offset: int):
        """整体上移/下移选中的动作行。

        连续多选时把这一整段当作一个块移动一行（块内顺序不变），单行选中就是
        与相邻行交换——两种情况走同一条“摘出再插入”的路径。
        """
        selected = sorted({int(item) for item in self.action_tree.selection()})
        if not selected:
            return
        if selected != list(range(selected[0], selected[-1] + 1)):
            self._notify("无法移动", "请选择连续的多行动作后再移动。")
            return
        start, end = selected[0], selected[-1]
        target = start + offset
        # 已经在脚本首/末行：整块无处可去（单行与多行同一条边界判断）。
        if target < 0 or end + offset >= len(self.script.actions):
            return
        block = self.script.actions[start:end + 1]
        old_ids = [action_id_of(item) for item in self.script.actions]
        self._checkpoint_action_edit()
        del self.script.actions[start:end + 1]
        self.script.actions[target:target] = block
        self._mark_dirty()
        self._sync_action_rows(old_ids)
        rows = [str(index) for index in range(target, target + len(block))]
        if rows:
            self.action_tree.selection_set(*rows)
            # 上移看块首（新露出的上一行）、下移看块尾，避免整块滚出视野。
            self.action_tree.see(rows[0] if offset < 0 else rows[-1])
        if len(block) > 1:
            self._set_status(
                f"已整体{'上移' if offset < 0 else '下移'} {len(block)} 行动作", "success",
            )


    def run_script_from_selected_action(self):
        selected = sorted(int(item) for item in self.action_tree.selection())
        if not selected:
            self._notify("从选中行运行", "请先选择一行动作。")
            return
        self.run_current_script(start_index=selected[0], partial_run=True)

    def run_module_object_test(self, module_key: str, repeats: int = 1):
        """Run one saved module as a standalone live-reference action."""
        return self._run_detection_entrypoint(
            self._run_module_object_test_impl, module_key, max(1, int(repeats)),
        )

    def _run_module_object_test_impl(self, module_key: str, repeats: int = 1):
        """Start a module-only run without changing the current script or workflow."""
        module_obj = registered_module_object(str(module_key))
        if module_obj is None:
            self._notify("模块不存在", f"找不到模块：{module_key}")
            return
        if self.recorder is not None and self.recorder.running:
            self.stop_recording()
        if self.worker and self.worker.is_alive():
            self._notify("正在运行", "已有脚本或工作流正在执行。")
            return
        self._cancel_workflow_recovery()
        self._save_activation_interval()

        category = str(module_obj.get("category") or "switch")
        # 全局模块在独立测试时按普通识别动作执行一次完整识别/动作链；否则注册
        # 为脚本守卫后会一直常驻，且已禁用模块会在注册阶段被过滤，无法诊断。
        action_category = "special" if category == "special" else "switch"
        with module_diagnostic_scope(module_key):
            action = module_action_for_key(module_key, action_category, module_obj)
        name = str(module_obj.get("name") or "").strip() or Path(
            str(module_obj.get("template") or module_key).replace("\\", "/"),
        ).stem or "未命名模块"
        repeats = max(1, int(repeats))

        self._begin_detection_run()
        self._ensure_detection_worker()
        hwnd = self._bound_hwnd()
        activation_enabled, activation_signature = self._activation_settings_from_script()
        activation_hwnd = None
        try:
            activation_hwnd = self._execution_activation_hwnd(
                hwnd, activation_enabled, activation_signature,
            )
        except RuntimeError:
            self._log("前置窗口未打开，已跳过前置窗口，继续执行模块测试。")
        focus_enabled = bool(self.focus_mode_enabled_var.get())
        activate_target = bool(self.activate_target_enabled_var.get())
        self.execution_focus_requested = focus_enabled
        source_screen = dict(self.script.settings.get("recorded_screen", {})) or None
        self.workflow_stop.clear()
        self.execution_started_at = time.perf_counter()
        self._set_execution_progress(
            f"模块测试 · {name} · 共执行 {repeats} 次 · 正在准备 · F12 停止"
        )
        def run_module_test():
            with module_diagnostic_scope(module_key):
                self._run_script_worker(
                    [action], repeats, hwnd, activation_hwnd, source_screen,
                    focus_enabled, activate_target, 0,
                    trigger={}, script_name=f"模块测试：{name}", single_action=True,
                    activation_interval_ms=int(self.script.settings.get("activation_window_interval_ms", 0)),
                )

        self.worker = threading.Thread(target=run_module_test, daemon=True)
        self.worker.start()
        self._sound("run_start")
        self._hide_main_for_execution()
        self._show_execution_mini()
        self._append_mini_step(f"独立测试模块 {name}，共 {repeats} 次。")

