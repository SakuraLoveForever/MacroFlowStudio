"""Native step editor for workflow rows: script, module, plugin, global guard."""
from __future__ import annotations

from .widgets.numeric import FormLayout as QFormLayout, numeric_field

import copy
from math import ceil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QMessageBox,
    QSpinBox,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import storage
from macroflow.core.models import DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS, ensure_action_ids
from macroflow.core.workflow_plugins import (
    BACKGROUND_GAME_PLUGINS,
    PROCESS_ABSENCE_RESTART,
)
from macroflow.services.actions import action_defaults, action_row_index, action_summary, validate_action
from macroflow.services.workflow import PLUGIN_LABELS
from macroflow.services.plugin_settings import get_plugin_settings
from .action_editor import ACCOUNT_ALIAS_ROLE, fill_account_combo, fill_server_combo
from .image_preview import open_template_image, template_image_path
from .theme import CONTROL_HEIGHT, SPACE
from .widgets import NoticeBanner, ghost_button, primary_button, standard_button
from .widgets.common import ResponsiveRow, muted
from .widgets.dialog import DialogPages, fit_dialog

STEP_KINDS = (
    ("script", "脚本"),
    ("module", "模块"),
    ("plugin", "插件"),
    ("global_module", "全局模块"),
    ("account_login", "账号直登"),
)
ACCOUNT_LOGIN = "ssjj_account_login"


def is_account_login_step(step: dict) -> bool:
    action = step.get("action")
    return (str(step.get("kind") or "script") == "script" and not step.get("script")
            and isinstance(action, dict) and action.get("type") == ACCOUNT_LOGIN)


def new_account_login_step(account_id: str = "", *, account_alias: str = "", server_id: int = 0) -> dict:
    action = action_defaults(ACCOUNT_LOGIN)
    action.update(account_id=str(account_id or ""), account_alias=str(account_alias or "") if account_id else "",
                  server_id=int(server_id or 0))
    ensure_action_ids([action])
    return {"kind": "script", "script": "", "action": action, "repeats": 1, "unlimited": False}

PLUGIN_KEYS = tuple(PLUGIN_LABELS)


def build_module_action(key: str, obj: dict, modules: dict[str, dict] | None = None) -> dict:
    from macroflow.core.modules import module_action_for_key
    binding = module_action_for_key(key, str(obj.get('category') or 'switch'), obj, modules)
    action = action_defaults("image_match")
    action.update(binding)
    action["module_name"] = str(obj.get("name") or "")
    return action


def build_global_action(key: str, obj: dict, modules: dict[str, dict] | None = None) -> dict:
    return build_module_action(key, obj, modules)


def repeat_start_choices(actions: list[dict], saved: str = "") -> list[tuple[str, str]]:
    """Row choices for "第 2 次起从指定行开始"; keeps a stale id when the script is gone."""
    choices: list[tuple[str, str]] = [("始终从第 1 行开始", "")]
    for index, action in enumerate(actions):
        kind, detail, _delay = action_summary(action, action_rows=action_row_index(actions))
        choices.append((f"第 {index + 1} 行 · {kind} · {detail}", str(action.get("action_id") or "")))
    if saved and not actions:
        choices.append(("原来的起始行（脚本当前不可用）", saved))
    return choices


class AdventureRoomFields(QWidget):
    """Chapter and stage selection for Adventure."""

    def __init__(self, config: dict | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        config = dict(config or {})
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        priority = QWidget()
        sort_row = QHBoxLayout(priority)
        sort_row.setContentsMargins(0, 0, 0, 0)
        sort_label = QLabel('章节执行优先级')
        sort_row.addWidget(sort_label)
        self.chapter_sort_combo = QComboBox()
        sort_label.setBuddy(self.chapter_sort_combo)
        self.chapter_sort_combo.addItem('降序优先（后面的章节先打）', 'desc')
        self.chapter_sort_combo.addItem('升序优先（前面的章节先打）', 'asc')
        self.chapter_sort_combo.setCurrentIndex(1 if config.get('chapter_sort') == 'asc' else 0)
        self.chapter_sort_combo.setProperty('_layout_managed', True)
        self.chapter_sort_combo.setMaximumWidth(222)
        sort_row.addWidget(self.chapter_sort_combo, 1)
        sort_row.addStretch()
        toolbar = ResponsiveRow(priority)
        toolbar.action_box.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        toolbar.actions.addWidget(ghost_button('全选', lambda: self._check_all(True)))
        toolbar.actions.addWidget(ghost_button('全不选', lambda: self._check_all(False)))
        layout.addWidget(toolbar)
        self.chapter_list = QTreeWidget()
        self.chapter_list.setUniformRowHeights(True)
        self.chapter_list.setColumnCount(2)
        self.chapter_list.setHeaderLabels(['章节 / 关卡', '剩余挑战次数'])
        self.chapter_list.headerItem().setToolTip(1, '旧主线显示限次额度，新纪主线显示本关共用额度。')
        header = self.chapter_list.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.chapter_list.setFixedHeight(328)
        layout.addWidget(self.chapter_list)
        layout.addWidget(muted('展开章节可逐关勾选。同章优先进入符合条件的最高难度。'))
        self._fill_chapters(config.get("chapters") or [], config.get('difficulty_ids'))
        self.chapter_list.itemChanged.connect(self._chapter_item_changed)

    def _fill_chapters(self, selected, difficulty_ids=None) -> None:
        from macroflow.execution.adventure_rooms import load_catalog, stage_quota_info

        wanted: list[int] = []
        for raw in selected:
            try:
                key = int(raw)
            except (TypeError, ValueError):
                continue
            if key not in wanted:
                wanted.append(key)
        try:
            data = load_catalog()
            catalog = list(data.get("chapters") or [])
            difficulties = list(data.get('difficulties', {}).values())
        except (OSError, ValueError, KeyError, TypeError):
            catalog = []
            difficulties = []
        by_id = {}
        for chapter in catalog:
            try:
                by_id[int(chapter.get("id"))] = chapter
            except (TypeError, ValueError):
                continue
        stages_by_chapter = {}
        for row in difficulties:
            stages_by_chapter.setdefault(row['chapter_id'], {}).setdefault(row['level_id'], []).append(row)
        selected_difficulties = None if difficulty_ids is None else set(difficulty_ids)
        self._difficulty_items = {}
        self._quota_items = {}
        for key, chapter in sorted(by_id.items()):
            title = str(chapter.get("name") or "未知章节")
            label = f"第 {key} 章 · {title}"
            if int(chapter.get("map_type") or 0) == 27:
                label += "（新纪主线）"
            item = QTreeWidgetItem(self.chapter_list, [label, ''])
            item.setData(0, Qt.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            for level_id, rows in sorted(stages_by_chapter.get(key, {}).items()):
                keys = [row['id'] for row in rows]
                child = QTreeWidgetItem(item, [rows[0]['name'], '待同步'])
                child.setData(0, Qt.UserRole, level_id)
                child.setFlags(child.flags() | Qt.ItemIsUserCheckable)
                checked = key in wanted and (selected_difficulties is None or not selected_difficulties.isdisjoint(keys))
                child.setCheckState(0, Qt.Checked if checked else Qt.Unchecked)
                for difficulty_id in keys:
                    self._difficulty_items[difficulty_id] = child
                # Old mainline has one finite pool plus unlimited alternatives.
                # New mainline uses a single pool shared by the whole stage.
                quota = stage_quota_info(rows)
                if quota is not None:
                    self._quota_items[quota['id']] = child
            states = [item.child(i).checkState(0) for i in range(item.childCount())]
            state = (Qt.Checked if states and all(value == Qt.Checked for value in states)
                     else Qt.PartiallyChecked if any(value == Qt.Checked for value in states)
                     else Qt.Unchecked)
            item.setCheckState(0, state)
            item.setExpanded(False)

    def chapter_ids(self, checked_only: bool = True) -> list[int]:
        keys: list[int] = []
        for row in range(self.chapter_list.topLevelItemCount()):
            item = self.chapter_list.topLevelItem(row)
            if checked_only and item.checkState(0) == Qt.Unchecked:
                continue
            try:
                keys.append(int(item.data(0, Qt.UserRole)))
            except (TypeError, ValueError):
                continue
        return keys

    def difficulty_ids(self) -> list[int]:
        return [key for key, item in self._difficulty_items.items()
                if item.checkState(0) == Qt.Checked]

    def _chapter_item_changed(self, item, column) -> None:
        if column != 0:
            return
        previous = self.chapter_list.blockSignals(True)
        try:
            parent = item.parent()
            if parent is None:
                state = item.checkState(0)
                if state != Qt.PartiallyChecked:
                    for index in range(item.childCount()):
                        item.child(index).setCheckState(0, state)
            else:
                states = [parent.child(i).checkState(0) for i in range(parent.childCount())]
                state = (Qt.Checked if all(value == Qt.Checked for value in states)
                         else Qt.Unchecked if all(value == Qt.Unchecked for value in states)
                         else Qt.PartiallyChecked)
                parent.setCheckState(0, state)
        finally:
            self.chapter_list.blockSignals(previous)

    def reset_level_quotas(self) -> None:
        for item in self._quota_items.values():
            item.setText(1, '待同步')

    def update_level_quotas(self, rows) -> None:
        for row in rows:
            item = self._quota_items.get(row.get('difficulty_id'))
            if item is None:
                continue
            remaining = row.get('remaining')
            label = ('不限次数' if row.get('unlimited') else '待同步' if remaining is None
                     else f"{remaining} / {row['maximum']}")
            if item.text(1) != label:
                item.setText(1, label)

    def _check_all(self, checked: bool) -> None:
        state = Qt.Checked if checked else Qt.Unchecked
        previous = self.chapter_list.blockSignals(True)
        try:
            for row in range(self.chapter_list.topLevelItemCount()):
                item = self.chapter_list.topLevelItem(row)
                item.setCheckState(0, state)
                for index in range(item.childCount()):
                    item.child(index).setCheckState(0, state)
        finally:
            self.chapter_list.blockSignals(previous)
        if self.chapter_list.topLevelItemCount():
            self.chapter_list.itemChanged.emit(self.chapter_list.topLevelItem(0), 0)

    def errors(self) -> list[str]:
        return [] if self.difficulty_ids() else ["请至少勾选一个冒险关卡。"]

    def config(self) -> dict:
        return {
            "chapters": self.chapter_ids(True),
            'chapter_sort': self.chapter_sort_combo.currentData(),
            'difficulty_ids': self.difficulty_ids(),
        }


class WorkflowStepDialog(QDialog):
    def __init__(self, step: dict, *, module_objects: dict[str, dict],
                 scripts: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModal)
        self.setWindowTitle("编辑工作流步骤")
        # 标签与控件同一行（DontWrapRows），否则表单会被折成两行、拉出大块空白。
        self.setProperty("compact_forms", True)
        self._step = copy.deepcopy(step)
        self._modules = module_objects or {}
        self._scripts = [str(item) for item in scripts]
        self._global_keys = [
            key for key, obj in self._modules.items()
            if str(obj.get("category") or "") in ("workflow_global", "script_global")
        ]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(SPACE + 2)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        self.pages = DialogPages()
        layout.addWidget(self.pages, 1)
        content = self.pages.add_page("基本")
        timing = self.pages.add_page("高级")
        form = QFormLayout()
        content.addLayout(form)
        self._timing_rows: list[tuple[QFormLayout, int, str]] = []
        self._counts_card, counts_form = self._timing_card(content, "次数")
        self._waits_card, waits_form = self._timing_card(timing, "等待")
        self.timing_form = waits_form

        def add_timing(label, field, hint="", *, form=None, key="") -> int:
            target = form if form is not None else waits_form
            holder = QWidget()
            column = QVBoxLayout(holder)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(6)
            column.addWidget(numeric_field(field))
            if hint:
                caption = QLabel(hint)
                caption.setObjectName("Muted")
                caption.setWordWrap(True)
                column.addWidget(caption)
            row = target.rowCount()
            target.addRow(label, holder)
            if key:
                self._timing_rows.append((target, row, key))
            return row

        self.kind_combo = QComboBox()
        global_only = str(step.get("kind") or "script") == "global_module"
        for value, label in STEP_KINDS:
            if (value == "global_module") == global_only:
                self.kind_combo.addItem(label, value)
        kind = "account_login" if is_account_login_step(step) else str(step.get("kind") or "script")
        self.kind_combo.setCurrentIndex(max(0, self.kind_combo.findData(kind)))
        self.kind_combo.currentIndexChanged.connect(self._page_changed)
        form.addRow("步骤类型", self.kind_combo)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_script_page())
        self.stack.addWidget(self._build_module_page())
        self.stack.addWidget(self._build_plugin_page())
        self.stack.addWidget(self._build_global_page())
        self.stack.addWidget(self._build_account_login_page())
        form.addRow("执行内容", self.stack)

        self.enabled_check = QCheckBox("启用这个步骤")
        self.enabled_check.setProperty('statusControl', True)
        self.enabled_check.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.enabled_check.setChecked(bool(step.get("enabled", True)))
        form.addRow(self.enabled_check)

        repeats_row = QWidget()
        repeats_layout = QHBoxLayout(repeats_row)
        repeats_layout.setContentsMargins(0, 0, 0, 0)
        repeats_layout.setSpacing(8)
        self.repeats_spin = QSpinBox()
        self.repeats_spin.setRange(0, 999999)
        try:
            self.repeats_spin.setValue(int(step.get("repeats", 1)))
        except (TypeError, ValueError):
            self.repeats_spin.setValue(1)
        repeats_layout.addWidget(numeric_field(self.repeats_spin))
        self.reset_repeats_button = ghost_button("恢复原始次数", self._reset_repeats)
        repeats_layout.addWidget(self.reset_repeats_button)
        repeats_layout.addStretch(1)
        add_timing("剩余次数", repeats_row,
                   "每次执行完成后自动减一；减到 0 后跳过该行，直到手动恢复。",
                   form=counts_form, key="repeats")

        self.unlimited_check = QCheckBox("本次到达只执行一次，不扣剩余次数")
        self.unlimited_check.setChecked(bool(step.get("unlimited", False)))
        add_timing("", self.unlimited_check, form=counts_form, key="unlimited")

        self.before_spin = QSpinBox()
        self.before_spin.setRange(0, 86400)
        self.before_spin.setSingleStep(1)
        self.before_spin.setSuffix(" 秒")
        self.before_spin.setToolTip("到达本行后先等待，再开始执行或检测；此等待不占用插件最长检测时间。")
        try:
            self.before_spin.setValue(ceil(int(step.get("before_ms", 0)) / 1000))
        except (TypeError, ValueError):
            self.before_spin.setValue(0)
        add_timing("执行前等待", self.before_spin, "停在改动行后先等这么久，再开始执行或检测。",
                   key="before")

        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(0, 600_000)
        self.interval_spin.setSingleStep(500)
        self.interval_spin.setSuffix(" ms")
        try:
            self.interval_spin.setValue(int(step.get("repeat_interval_ms", DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS)))
        except (TypeError, ValueError):
            self.interval_spin.setValue(DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS)
        add_timing("重复间隔", self.interval_spin, "同一行连续执行之间的间隔。", key="interval")

        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(0, 86400000)
        self.timeout_spin.setDecimals(3)
        self.timeout_spin.setSuffix(" 秒")
        self.timeout_spin.setValue(float(step.get("timeout_seconds", 0) or 0))
        add_timing("任务超时", self.timeout_spin,
                   "0 沿用默认，不设自定义时限；超时后跳过本行剩余次数。", key="timeout")

        self.repeat_start_combo = QComboBox()
        self.repeat_start_combo.addItem("始终从第 1 行开始", "")
        add_timing("第 2 次起", self.repeat_start_combo,
                   "从脚本的指定行开始重复；只对脚本步骤生效。", key="repeat_start")


        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(ghost_button("取消", self.reject))
        buttons.addWidget(primary_button("保存步骤", self._accept))
        layout.addLayout(buttons)

        self._page_changed()
        self.pages.navigation.setVisible(not global_only)
        self._fit_stack()
        fit_dialog(self, width=480 if global_only else 640)
        self._ready = True
        self.pages.navigation.currentRowChanged.connect(lambda _row: self._on_page_switched())

    def _timing_card(self, page_layout, title: str):
        """一张分组卡片：标题 + 各自独立的表单，行可见性按步骤类型分别处理。"""
        card = QFrame()
        column = QVBoxLayout(card)
        column.setContentsMargins(10, 8, 10, 8)
        column.setSpacing(6)
        caption = QLabel(title)
        caption.setObjectName("SectionTitle")
        column.addWidget(caption)
        form = QFormLayout()
        column.addLayout(form)
        page_layout.addWidget(card)
        return card, form

    def _row_visible(self, key: str, kind: str) -> bool:
        if key in ("repeats", "unlimited", "interval"):
            return kind != "global_module"
        if key == "before":
            return kind not in ("global_module", "plugin")
        if key == "repeat_start":
            return kind == "script"
        if key == "timeout":
            return kind in ("script", "module", "account_login")
        return True

    def _apply_timing_visibility(self, kind: str) -> None:
        for form, row, key in self._timing_rows:
            form.setRowVisible(row, self._row_visible(key, kind))
        counts_visible = any(self._row_visible(key, kind)
                             for _form, _row, key in self._timing_rows
                             if key in ("repeats", "unlimited"))
        waits_visible = any(self._row_visible(key, kind)
                            for _form, _row, key in self._timing_rows
                             if key in ("before", "interval", "repeat_start", "timeout"))
        self._counts_card.setVisible(counts_visible)
        self._waits_card.setVisible(waits_visible)

    def _on_page_switched(self) -> None:
        self._fit_stack()
        self._resize_to_content()

    def _fit_stack(self) -> None:
        """QStackedWidget 的高度取所有页的最大值，会把当前页撑出大块空白；按当前页收。"""
        page = self.stack.currentWidget()
        if page is None:
            return
        layout = page.layout()
        width = self.stack.width()
        if layout is not None and layout.hasHeightForWidth() and width > 0:
            hint = layout.heightForWidth(width)
        else:
            hint = layout.sizeHint().height() if layout is not None else page.sizeHint().height()
        margins = page.contentsMargins()
        target = min(max(hint + margins.top() + margins.bottom(), 40), 480)
        if self.stack.height() != target or self.stack.minimumHeight() != target:
            self.stack.setFixedHeight(target)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._fit_stack()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_stack()

    # ---- pages --------------------------------------------------------
    def _build_script_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.script_combo = QComboBox()
        self.script_combo.setEditable(False)
        self.script_combo.setMinimumWidth(180)
        # 别让下拉框吃到整行宽度：控件固定 260，浏览按钮紧跟其后，剩下的空白留给 stretch。
        self.script_combo.setMaximumWidth(260)
        row.addWidget(self.script_combo)
        row.addWidget(standard_button("浏览", self._browse_script))
        row.addStretch(1)
        layout.addLayout(row)
        current = str(self._step.get("script") or "")
        self._refresh_scripts(current)
        if not current and isinstance(self._step.get("action"), dict) and self._step.get("kind", "script") == "script":
            self.script_combo.insertItem(0, "内嵌动作（保留原动作）", "")
            self.script_combo.setCurrentIndex(0)
        self.script_combo.currentIndexChanged.connect(lambda _index: self._refresh_repeat_start())
        return page

    def _refresh_repeat_start(self) -> None:
        if not hasattr(self, "repeat_start_combo"):
            return
        saved = str(self._step.get("repeat_start_action_id") or "")
        path = str(self.script_combo.currentData() or "")
        actions: list[dict] = []
        if path:
            try:
                actions = [dict(action) for action in storage.load_script(storage.resolve_path(path)).actions]
            except Exception:  # noqa: BLE001 - missing/broken script keeps the saved id
                actions = []
        self.repeat_start_combo.clear()
        for label, action_id in repeat_start_choices(actions, saved):
            self.repeat_start_combo.addItem(label, action_id)
        index = self.repeat_start_combo.findData(saved) if saved else 0
        self.repeat_start_combo.setCurrentIndex(max(0, index))

    def _refresh_scripts(self, current: str = "") -> None:
        self.script_combo.clear()
        paths = list(dict.fromkeys([current] + self._scripts if current else self._scripts))
        for path in paths:
            self.script_combo.addItem(Path(path.replace("\\", "/")).stem or path, path)
        if current:
            index = self.script_combo.findData(current)
            if index < 0:
                self.script_combo.addItem(current, current)
                index = self.script_combo.count() - 1
            self.script_combo.setCurrentIndex(index)
        self._refresh_repeat_start()

    def _browse_script(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择脚本", storage.display_path(storage.SCRIPTS_DIR), "脚本 (*.json *.py *.txt)",
        )
        if not path:
            return
        relative = storage.display_path(storage.resolve_path(path))
        index = self.script_combo.findData(relative)
        if index < 0:
            self.script_combo.addItem(Path(path).stem, relative)
            index = self.script_combo.count() - 1
        self.script_combo.setCurrentIndex(index)

    def _build_module_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.module_combo = QComboBox()
        self.module_combo.setMinimumWidth(180)
        for key, obj in sorted(self._modules.items(), key=lambda pair: str(pair[1].get("name") or pair[0])):
            if obj.get('module_kind') != 'action':
                continue
            if str(obj.get("category") or "") in ("workflow_global", "script_global"):
                continue
            self.module_combo.addItem(str(obj.get("name") or key), key)
        action = self._step.get("action") if isinstance(self._step.get("action"), dict) else {}
        current = str(action.get("module_key") or action.get("template") or "")
        index = self.module_combo.findData(current)
        if current and index < 0:
            self.module_combo.addItem(current, current)
            index = self.module_combo.count() - 1
        if index >= 0:
            self.module_combo.setCurrentIndex(index)
        self.module_preview_button = self._add_template_preview_row(layout, self.module_combo)
        self.module_hint = QLabel("模块动作会实时引用模块配置；修改模块后无需重建工作流步骤。")
        self.module_hint.setObjectName("Hint")
        self.module_hint.setWordWrap(True)
        layout.addWidget(self.module_hint)
        return page

    def _build_plugin_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.plugin_combo = QComboBox()
        for key in PLUGIN_KEYS:
            self.plugin_combo.addItem(PLUGIN_LABELS.get(key, key), key)
        plugin = str(self._step.get("plugin") or "")
        index = self.plugin_combo.findData(plugin)
        if index >= 0:
            self.plugin_combo.setCurrentIndex(index)
        self.plugin_combo.setEnabled(not bool(self._step.get("step_id")))
        self.plugin_combo.currentIndexChanged.connect(self._plugin_changed)
        layout.addWidget(self.plugin_combo)

        self.plugin_hint = QLabel("")
        self.plugin_hint.setWordWrap(True)
        layout.addWidget(self.plugin_hint)
        self._plugin_changed()
        return page

    def _plugin_changed(self) -> None:
        plugin = str(self.plugin_combo.currentData() or "")
        if plugin == 'ssjj_rift':
            self.plugin_hint.setText('统一使用「次元裂隙」插件页里的设置。')
            return
        config = get_plugin_settings(plugin)
        text = "参数统一在插件页面修改，所有工作流实时引用。"
        if plugin in BACKGROUND_GAME_PLUGINS:
            if config['entry_wait_enabled']:
                text += f"\n进入插件时等待：{config['entry_wait_seconds']} 秒；之后开始检测"
            if config['block_until_success']:
                text += "\n检测等待：阻塞直到执行成功；不受秒数限制，可随时停止"
            else:
                text += f"\n检测等待：{config['wait_timeout_seconds']} 秒；超时未检测到则跳过，继续下一项"
        if plugin == "game_server":
            text += f"\n服务器编号：{config['server_id']}；确认进入所选区服后继续下一步"
        elif plugin == PROCESS_ABSENCE_RESTART:
            text += f"\n监控进程：{config['process_name'] or '尚未设置'}；连续缺失：{config['duration_ms'] // 60000} 分钟"
        self.plugin_hint.setText(text)

    def _build_global_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.global_combo = QComboBox()
        self.global_combo.setMinimumWidth(180)
        for key in sorted(self._global_keys, key=lambda item: str(self._modules.get(item, {}).get("name") or item)):
            self.global_combo.addItem(str(self._modules[key].get("name") or key), key)
        config = self._step.get("config") if isinstance(self._step.get("config"), dict) else {}
        current = str(config.get("module_key") or "")
        index = self.global_combo.findData(current)
        if current and index < 0:
            self.global_combo.addItem(current, current)
            index = self.global_combo.count() - 1
        if index >= 0:
            self.global_combo.setCurrentIndex(index)
        self.global_preview_button = self._add_template_preview_row(layout, self.global_combo)
        hint = QLabel("全局模块常驻检测；识别到模板后执行模块配置的成功动作。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        return page

    def _build_account_login_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        action = self._step.get("action") if is_account_login_step(self._step) else action_defaults(ACCOUNT_LOGIN)

        account_label = QLabel("直登账号")
        self.account_login_combo = QComboBox()
        self.account_login_combo.setMinimumWidth(0)
        self.account_login_combo.setMinimumHeight(CONTROL_HEIGHT)
        self.account_login_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        account_label.setBuddy(self.account_login_combo)
        fill_account_combo(self.account_login_combo, str(action.get("account_id") or ""),
                           str(action.get("account_alias") or ""))
        layout.addWidget(account_label)
        layout.addWidget(self.account_login_combo)

        server_label = QLabel("目标区服")
        self.account_server_combo = QComboBox()
        self.account_server_combo.setMinimumWidth(0)
        self.account_server_combo.setMinimumHeight(CONTROL_HEIGHT)
        self.account_server_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        server_label.setBuddy(self.account_server_combo)
        fill_server_combo(self.account_server_combo, action.get("server_id", 0))
        layout.addWidget(server_label)
        layout.addWidget(self.account_server_combo)

        self.account_close_check = QCheckBox("启动前自动关闭运行中的微端/游戏")
        self.account_close_check.setChecked(action.get("close_existing", True) is not False)
        self.account_cache_check = QCheckBox("启动前清理微端页面缓存")
        self.account_cache_check.setChecked(action.get("clear_page_cache", True) is not False)
        self.account_wait_check = QCheckBox("启动后等待确认进入所选区服大厅")
        self.account_wait_check.setChecked(action.get("wait_for_lobby", True) is not False)
        for check in (self.account_close_check, self.account_cache_check, self.account_wait_check):
            check.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            layout.addWidget(check)

        dir_label = QLabel("微端目录")
        self.account_game_dir_edit = QLineEdit(str(action.get("game_dir") or ""))
        self.account_game_dir_edit.setMinimumWidth(0)
        self.account_game_dir_edit.setMinimumHeight(CONTROL_HEIGHT)
        self.account_game_dir_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.account_game_dir_edit.setPlaceholderText("留空自动使用多账号中心配置或自动探测")
        dir_label.setBuddy(self.account_game_dir_edit)
        layout.addWidget(dir_label)
        layout.addWidget(self.account_game_dir_edit)
        return page

    def _account_login_action(self) -> dict:
        base = self._step.get("action") if is_account_login_step(self._step) else {}
        action = {**action_defaults(ACCOUNT_LOGIN), **copy.deepcopy(base or {})}
        account_id = str(self.account_login_combo.currentData() or "")
        action.update(
            type=ACCOUNT_LOGIN,
            account_id=account_id,
            account_alias=str(self.account_login_combo.currentData(ACCOUNT_ALIAS_ROLE) or "") if account_id else "",
            server_id=int(self.account_server_combo.currentData() or 0),
            close_existing=self.account_close_check.isChecked(),
            clear_page_cache=self.account_cache_check.isChecked(),
            wait_for_lobby=self.account_wait_check.isChecked(),
            game_dir=self.account_game_dir_edit.text().strip(),
        )
        return action

    def _add_template_preview_row(self, layout, combo):
        def selected_path():
            obj = self._modules.get(str(combo.currentData() or ''), {})
            return template_image_path(obj, self._modules)

        def preview():
            try:
                open_template_image(self, selected_path())
            except (OSError, ValueError) as exc:
                self.banner.show_message(str(exc), 'error', 5000)

        button = standard_button('预览模板', preview)

        def refresh():
            try:
                selected_path()
            except (OSError, ValueError):
                button.hide()
            else:
                button.show()

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(combo, 1)
        row.addWidget(button)
        layout.addLayout(row)
        combo.currentIndexChanged.connect(refresh)
        refresh()
        return button

    # ---- state --------------------------------------------------------
    def _page_changed(self) -> None:
        kind = self.kind_combo.currentData()
        self.stack.setCurrentIndex(next(index for index, (value, _label) in enumerate(STEP_KINDS) if value == kind))
        self.pages.set_page_visible(1, kind != 'global_module')
        self._apply_timing_visibility(kind)
        self._fit_stack()
        self._resize_to_content()

    def _resize_to_content(self) -> None:
        """每个页签、每种步骤类型的内容不一样高：窗口跟着当前内容重算高度。"""
        if not getattr(self, "_ready", False) or self.property('editor_drawer') is True:
            return
        layout = self.layout()
        if layout is None:
            return
        layout.activate()
        screen = self.screen()
        limit = screen.availableGeometry().height() - 80 if screen is not None else 720
        self.resize(self.width(), min(max(layout.sizeHint().height(), 200), limit))

    def _reset_repeats(self) -> None:
        try:
            value = int(self._step.get("original_repeats", self._step.get("repeats", 1)))
        except (TypeError, ValueError):
            value = 1
        self.repeats_spin.setValue(max(0, value))

    def _accept(self) -> None:
        errors = self.validation_errors()
        if errors:
            self.banner.show_message(errors[0], "error", 5000)
            return
        self.accept()

    def validation_errors(self) -> list[str]:
        kind = str(self.kind_combo.currentData() or "")
        inline_action = self._step.get("kind", "script") == "script" and isinstance(self._step.get("action"), dict)
        if kind == "script" and not str(self.script_combo.currentData() or "").strip() and not inline_action:
            return ["请选择脚本。"]
        if kind == "module" and not str(self.module_combo.currentData() or "").strip():
            return ["请选择模块。"]
        if kind == "global_module" and not str(self.global_combo.currentData() or "").strip():
            return ["请选择全局模块。"]
        if kind == "plugin":
            plugin = str(self.plugin_combo.currentData() or "")
            if not plugin:
                return ["请选择插件。"]
        if kind == "account_login":
            errors = validate_action(self._account_login_action())
            if errors:
                return errors
        if self.interval_spin.value() < 0:
            return ["重复间隔不能为负数。"]
        return []

    def step(self) -> dict:
        kind = str(self.kind_combo.currentData() or "script")
        result = copy.deepcopy(self._step)
        for key in ("script", "action", "plugin", "config"):
            result.pop(key, None)
        if kind in ("script", "module", "account_login") and self.timeout_spin.value() > 0:
            result["timeout_seconds"] = self.timeout_spin.value()
        else:
            result.pop("timeout_seconds", None)
        result.update({
            "kind": "script" if kind == "account_login" else kind,
            "enabled": self.enabled_check.isChecked(),
            "repeats": int(self.repeats_spin.value()),
            "original_repeats": int(self._step.get("original_repeats", self.repeats_spin.value())),
            "repeat_interval_ms": int(self.interval_spin.value()),
            "unlimited": self.unlimited_check.isChecked(),
        })
        if kind != "plugin":
            result["before_ms"] = round(self.before_spin.value() * 1000)
        else:
            result.pop("before_ms", None)
        if kind == "script":
            result["script"] = str(self.script_combo.currentData() or "")
            if not result["script"] and isinstance(self._step.get("action"), dict):
                result["action"] = copy.deepcopy(self._step["action"])
        elif kind == "account_login":
            result["script"] = ""
            result["action"] = self._account_login_action()
        elif kind == "module":
            key = str(self.module_combo.currentData() or "")
            result["action"] = build_module_action(key, self._modules.get(key, {}), self._modules)
        elif kind == "global_module":
            key = str(self.global_combo.currentData() or "")
            result["config"] = build_global_action(key, self._modules.get(key, {}), self._modules)
            result["script"] = ""
            result["unlimited"] = True
            result["repeats"] = 1
        else:
            plugin = str(self.plugin_combo.currentData() or "")
            result["plugin"] = plugin
        repeat_start = str(self.repeat_start_combo.currentData() or "").strip()
        if repeat_start:
            result["repeat_start_action_id"] = repeat_start
        else:
            result.pop("repeat_start_action_id", None)
        if isinstance(result.get("action"), dict):
            ensure_action_ids([result["action"]])
        if isinstance(result.get("config"), dict):
            ensure_action_ids([result["config"]])
        return result


def new_script_step(path: str) -> dict:
    return {"kind": "script", "script": str(path), "repeats": 1, "unlimited": False}


def new_plugin_step(plugin: str = "game_server") -> dict:
    return {"kind": "plugin", "plugin": plugin, "repeats": 1, "unlimited": False}
