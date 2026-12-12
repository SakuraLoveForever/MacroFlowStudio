"""QtCore-only table models for the Rem authoring shell.

The models are deliberately free of QApplication/QtWidgets so their contracts
can be tested headlessly.  They read the same sessions and service summaries
used by the execution side; no Tk variables or compatibility layer exist here.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QColor
from .theme import PALETTE
from .mojin_entry import MOJIN_LABEL, is_mojin_script

from macroflow.services.actions import action_row_index, action_summary, module_display_name
from macroflow.core.key_search import key_action_matches
from macroflow.services.workflow import PLUGIN_LABELS


MODULE_TIME_COLUMN = 7
ROW_RUN_LABEL = "执行此行一次"


def module_modified_text(obj: dict) -> str:
    """'2026-10-09T10:00:00' -> '2026-10-09 10:00:00' (missing stays a dash)."""
    raw = str(obj.get("modified_at") or "").strip()
    if not raw:
        return "—"
    return raw.replace("T", " ")[:19]


def _action_recognition_text(obj: dict, objects: dict[str, dict]) -> str:
    key = str(obj.get("recognition_key") or "").strip()
    if not key or not obj.get("recognition_enabled", True):
        return "直接执行"
    label = module_display_name({"module_key": key}, objects)
    if label not in {"模块已失效", "未命名模块"}:
        return label
    tail = key.replace("\\", "/").rsplit("/", 1)[-1]
    return tail.rsplit(".", 1)[0] or label


def _region_text(raw: Any) -> str:
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            x, y, w, h = (int(value) for value in raw)
        except (TypeError, ValueError):
            return "无效"
        if w > 0 and h > 0:
            return f"({x},{y}) {w}×{h}"
    return "全屏"


class ActionTableModel(QAbstractTableModel):
    """Actions of one ScriptSession (or a plain list for dialog code lists)."""

    HEADERS = ("#", "类型", "参数", "延迟")
    RUN_COLUMN = len(HEADERS)

    def __init__(self, session: Any = None, actions: list[dict] | None = None,
                 module_objects: dict | None = None, parent=None, *, row_run: bool = False) -> None:
        super().__init__(parent)
        self._session = session
        self._headers = (*self.HEADERS, "") if row_run else self.HEADERS
        self._actions = list(actions) if actions is not None else []
        self._action_rows = action_row_index(self._actions)
        self._module_objects = module_objects or {}

    # ---- data plumbing ----
    def set_session(self, session: Any) -> None:
        self.beginResetModel()
        self._session = session
        self.endResetModel()

    def set_actions(self, actions: list[dict]) -> None:
        snapshot = list(actions)
        rows = action_row_index(snapshot)
        self.beginResetModel()
        self._session = None
        self._actions = snapshot
        self._action_rows = rows
        self.endResetModel()

    def set_module_objects(self, objects: dict | None) -> None:
        self._module_objects = objects or {}
        if self.rowCount():
            self.dataChanged.emit(
                self.index(0, 0), self.index(self.rowCount() - 1, self.columnCount() - 1),
                [Qt.DisplayRole],
            )

    def _current_actions(self) -> list[dict]:
        return self._session.actions if self._session is not None else self._actions

    def actions(self) -> list[dict]:
        return list(self._current_actions())

    def action_at(self, row: int) -> dict | None:
        actions = self._current_actions()
        return actions[row] if 0 <= row < len(actions) else None

    def summarize(self, action: dict) -> tuple[str, str, str]:
        rows = self._action_rows
        if self._session is not None and str(action.get("type") or "") == "jump":
            # Live sessions also allow edits in place without a model reset.
            rows = action_row_index(self._session.actions)
        kind, detail, delay = action_summary(action, rows, self._module_objects)
        if action.get("type") == "python_script" and is_mojin_script(detail):
            return "脚本", MOJIN_LABEL, delay
        return kind, detail, delay

    # ---- QAbstractTableModel ----
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._current_actions())

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._headers)

    def headerData(self, section: int, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= section < len(self._headers):
            return self._headers[section]
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        action = self.action_at(index.row())
        if action is None:
            return None
        column = index.column()
        if column == self.RUN_COLUMN and role in (Qt.ToolTipRole, Qt.AccessibleTextRole):
            return ROW_RUN_LABEL
        if role == Qt.DisplayRole:
            if column == self.RUN_COLUMN:
                return None
            if column == 0:
                return str(index.row() + 1)
            return self.summarize(action)[column - 1]
        if role == Qt.TextAlignmentRole and column in (0, 3):
            return int(Qt.AlignCenter)
        if role == Qt.UserRole:
            return action
        return None


class ActionFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._text = ""
        self._kind = ""
        self._input_kind = ""
        self._input_state = "all"

    def set_input_filter(self, kind: str, state: str) -> None:
        self._input_kind, self._input_state = kind, state
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_text(self, text: str) -> None:
        self._text = text.strip().casefold()
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_kind(self, kind: str) -> None:
        self._kind = str(kind or "")
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, ActionTableModel):
            return True
        action = model.action_at(source_row)
        if action is None:
            return False
        if self._kind and str(action.get("type") or "") != self._kind:
            return False
        if self._input_kind or self._input_state != "all":
            return key_action_matches(action, self._text, self._input_state, query_kind=self._input_kind)
        if not self._text:
            return True
        kind, detail, delay = model.summarize(action)
        haystack = " ".join((kind, detail, delay, str(action.get("type") or ""))).casefold()
        return self._text in haystack


class WorkflowTableModel(QAbstractTableModel):
    HEADERS = ("#", "类型", "名称", "次数", "间隔", "启用", "", "超时", "状态")
    ENABLED_COLUMN = 5
    RUN_COLUMN = 6
    TIMEOUT_COLUMN = 7
    STATUS_COLUMN = 8
    stepEnabledChanged = Signal(int)

    def __init__(self, session: Any = None, module_objects: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self._steps: list[dict] = []
        self._module_objects = module_objects or {}
        self._enable_editable = True
        self.step_statuses: dict[str, str] = {}

    def set_session(self, session: Any) -> None:
        self.beginResetModel()
        self._session = session
        self.endResetModel()

    def set_steps(self, steps: list[dict]) -> None:
        self.beginResetModel()
        self._session = None
        self._steps = steps
        self.endResetModel()

    def set_module_objects(self, objects: dict | None) -> None:
        self._module_objects = objects or {}
        if self.rowCount():
            self.dataChanged.emit(
                self.index(0, 0), self.index(self.rowCount() - 1, self.columnCount() - 1),
                [Qt.DisplayRole],
            )

    def _current_steps(self) -> list[dict]:
        return self._session.steps if self._session is not None else self._steps

    def steps(self) -> list[dict]:
        return list(self._current_steps())

    def step_at(self, row: int) -> dict | None:
        steps = self._current_steps()
        return steps[row] if 0 <= row < len(steps) else None

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._current_steps())

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def set_enable_editable(self, editable: bool) -> None:
        if self._enable_editable == editable:
            return
        self._enable_editable = editable
        if self.rowCount():
            self.dataChanged.emit(self.index(0, self.ENABLED_COLUMN),
                                  self.index(self.rowCount() - 1, self.ENABLED_COLUMN),
                                  [Qt.CheckStateRole])

    def flags(self, index: QModelIndex):
        flags = super().flags(index)
        if index.isValid() and index.column() == self.ENABLED_COLUMN:
            if self._enable_editable and self._session is not None:
                return flags | Qt.ItemIsUserCheckable
            return flags & ~Qt.ItemIsEnabled
        return flags

    def setData(self, index: QModelIndex, value, role=Qt.EditRole) -> bool:
        if (role != Qt.CheckStateRole or not self._enable_editable or self._session is None
                or not index.isValid() or index.column() != self.ENABLED_COLUMN):
            return False
        state = value.value if isinstance(value, Qt.CheckState) else value
        if type(state) is not int or state not in (Qt.Checked.value, Qt.Unchecked.value):
            return False
        step = self.step_at(index.row())
        enabled = state == Qt.Checked.value
        if step is None or bool(step.get("enabled", True)) == enabled:
            return False
        if not self._session.update_step(index.row(), {**step, "enabled": enabled}):
            return False
        self.dataChanged.emit(index, index, [Qt.CheckStateRole])
        status = self.index(index.row(), self.STATUS_COLUMN)
        self.dataChanged.emit(status, status, [Qt.DisplayRole])
        self.stepEnabledChanged.emit(index.row())
        return True

    def headerData(self, section: int, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return None

    @staticmethod
    def _kind_label(step: dict) -> str:
        kind = str(step.get("kind") or "")
        if kind in ("", "script") and not step.get("script"):
            action = step.get("action")
            if isinstance(action, dict) and action.get("type") == "ssjj_account_login":
                return "账号直登"
        return {"module": "模块", "plugin": "插件", "global_module": "全局模块"}.get(kind, "脚本")

    @staticmethod
    def _detail(step: dict, objects: dict) -> str:
        kind = str(step.get("kind") or "")
        if kind == "plugin":
            plugin = str(step.get("plugin") or "")
            return PLUGIN_LABELS.get(plugin, plugin or "未设置")
        if kind == "module":
            action = step.get("action") if isinstance(step.get("action"), dict) else {}
            return module_display_name(action, objects)
        if kind == "global_module":
            config = step.get("config") if isinstance(step.get("config"), dict) else {}
            return module_display_name(config, objects)
        path = str(step.get("script") or "")
        if is_mojin_script(path):
            return MOJIN_LABEL
        if not path and isinstance(step.get("action"), dict):
            try:
                kind, detail, _delay = action_summary(step["action"], module_objects=objects)
            except (OverflowError, TypeError, ValueError):
                return "动作 · 配置有误"
            if step["action"].get("type") == "ssjj_account_login":
                return detail or kind
            return f"{kind} · {detail}" if detail else kind
        from pathlib import Path
        return Path(path.replace("\\", "/")).stem or "未设置脚本"

    @staticmethod
    def _format_quantity(value, minimum: int, unit: str) -> str:
        try:
            count = max(minimum, int(value or minimum))
            return f"{count} {unit}"
        except (OverflowError, TypeError, ValueError):
            return "配置有误"

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        step = self.step_at(index.row())
        if step is None:
            return None
        if index.column() == self.RUN_COLUMN and role in (Qt.ToolTipRole, Qt.AccessibleTextRole):
            return ROW_RUN_LABEL if step.get("kind") != "global_module" else None
        if index.column() == self.ENABLED_COLUMN and role == Qt.CheckStateRole:
            return Qt.Checked if step.get("enabled", True) else Qt.Unchecked
        if role == Qt.DisplayRole:
            column = index.column()
            if column == 0:
                return str(index.row() + 1)
            if column == 1:
                return self._kind_label(step)
            if column == 2:
                return self._detail(step, self._module_objects)
            if column == 3:
                if step.get("kind") == "global_module":
                    return "常驻"
                return "仅一次" if step.get("unlimited") else self._format_quantity(step.get("repeats", 1), 0, "次")
            if column == 4:
                if step.get("kind") == "global_module":
                    return "—"
                return self._format_quantity(step.get("repeat_interval_ms"), 0, "ms")
            if column == self.TIMEOUT_COLUMN:
                if step.get("kind") not in (None, "script", "module"):
                    return "—"
                seconds = step.get("timeout_seconds", 0)
                return f"{seconds:g} s" if seconds else "默认"
            if column == self.STATUS_COLUMN:
                if not step.get("enabled", True):
                    return "已停用"
                return self.step_statuses.get(step.get("step_id", ""), "待运行")
        if role == Qt.TextAlignmentRole and index.column() in (0, 3, 5):
            return int(Qt.AlignCenter)
        if role == Qt.UserRole:
            return step
        return None


MODULE_CATEGORY_LABELS = {
    "switch": "切换模块",
    "recognition": "识别模块",
    "workflow_global": "工作流全局",
    "script_global": "脚本全局",
    "special": "特殊模块",
}
MODULE_RECOGNIZE_LABELS = {
    "image": "图像",
    "text": "文字",
    "number": "数字",
    "process": "进程",
}


class WorkflowSectionProxy(QSortFilterProxyModel):
    """One workflow section, with local numbering and explicit source-row mapping."""

    def __init__(self, globals_only: bool, parent=None):
        super().__init__(parent)
        self.globals_only = globals_only

    def filterAcceptsRow(self, row, parent):
        step = self.sourceModel().step_at(row) or {}
        return (step.get('kind') == 'global_module') == self.globals_only

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and index.column() == 0 and role == Qt.DisplayRole:
            return str(index.row() + 1)
        return super().data(index, role)


class ModuleTableModel(QAbstractTableModel):
    HEADERS = ("名称", "分类", "识别", "区域", "阈值", "状态", "测试", "修改时间", "勾选")
    CHECK_COLUMN = 8

    def __init__(self, objects: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self._objects: dict[str, dict] = dict(objects or {})
        self._tests: dict[str, tuple[bool, str]] = {}
        self._checked: set[str] = set()

    def set_objects(self, objects: dict) -> None:
        self.beginResetModel()
        self._objects = dict(objects)
        self._checked.intersection_update(
            key for key, obj in objects.items() if obj.get('module_kind') == 'action'
        )
        self._tests.clear()
        self.endResetModel()

    def objects(self) -> dict[str, dict]:
        return dict(self._objects)

    def checked_keys(self) -> set[str]:
        return set(self._checked)

    def set_checked_keys(self, keys: set[str]) -> None:
        checked = {key for key in keys if self._objects.get(key, {}).get('module_kind') == 'action'}
        if checked == self._checked:
            return
        self._checked = checked
        if self.rowCount():
            self.dataChanged.emit(self.index(0, self.CHECK_COLUMN),
                                  self.index(self.rowCount() - 1, self.CHECK_COLUMN),
                                  [Qt.CheckStateRole])

    def flags(self, index):
        flags = super().flags(index)
        if (index.isValid() and index.column() == self.CHECK_COLUMN
                and (self.obj_at(index.row()) or {}).get('module_kind') == 'action'):
            flags |= Qt.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.EditRole):
        if (role != Qt.CheckStateRole or not index.isValid() or index.column() != self.CHECK_COLUMN
                or (self.obj_at(index.row()) or {}).get('module_kind') != 'action'):
            return False
        key = self.key_at(index.row())
        checked = self.checked_keys()
        if value in (Qt.Checked, Qt.Checked.value):
            checked.add(key)
        else:
            checked.discard(key)
        self.set_checked_keys(checked)
        return True

    def key_at(self, row: int) -> str:
        keys = list(self._objects)
        return keys[row] if 0 <= row < len(keys) else ""

    def obj_at(self, row: int) -> dict | None:
        key = self.key_at(row)
        return self._objects.get(key) if key else None

    def set_test_result(self, key: str, ok: bool, text: str) -> None:
        self._tests[key] = (bool(ok), str(text))
        for row in range(self.rowCount()):
            if self.key_at(row) == key:
                left = self.index(row, 0)
                right = self.index(row, self.columnCount() - 1)
                self.dataChanged.emit(left, right, [Qt.DisplayRole, Qt.ToolTipRole, Qt.BackgroundRole])
                break

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._objects)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        key = self.key_at(index.row())
        obj = self._objects.get(key) or {}
        if index.column() == self.CHECK_COLUMN and role == Qt.CheckStateRole:
            if obj.get('module_kind') == 'action':
                return Qt.Checked if key in self._checked else Qt.Unchecked
            return None
        if index.column() == 5 and role == Qt.BackgroundRole:
            return QColor(PALETTE.success_fill if obj.get('enabled', True) else PALETTE.danger_fill)
        if index.column() == 5 and role == Qt.ForegroundRole:
            return QColor(PALETTE.text)
        if index.column() == 6 and role == Qt.BackgroundRole:
            result = self._tests.get(key)
            if result is not None:
                return QColor(PALETTE.success_fill if result[0] else PALETTE.danger_fill)
        if index.column() == 6 and role == Qt.ForegroundRole:
            return QColor(PALETTE.text)
        if role == Qt.DisplayRole:
            column = index.column()
            if column == 0:
                return module_display_name({'module_key': key}, self._objects)
            if column == 1:
                return MODULE_CATEGORY_LABELS.get(str(obj.get("category") or ""), "切换模块")
            if column == 2:
                if obj.get("module_kind") == "action":
                    return "动作"
                return MODULE_RECOGNIZE_LABELS.get(str(obj.get("recognize") or "image"), "图像")
            if column == 3:
                if obj.get("module_kind") == "action":
                    return _action_recognition_text(obj, self._objects)
                return _region_text(obj.get("region") or [])
            if column == 4:
                if obj.get("module_kind") == "action":
                    return "—"
                try:
                    return f"{round(float(obj.get('threshold', 0.85)) * 100)}%"
                except (TypeError, ValueError):
                    return "0.85"
            if column == 5:
                return "启用" if obj.get("enabled", True) else "停用"
            if column == 6:
                result = self._tests.get(key)
                return "未测试" if result is None else ("通过" if result[0] else "未通过")
            if column == MODULE_TIME_COLUMN:
                return module_modified_text(obj)
        if role == Qt.UserRole and index.column() == MODULE_TIME_COLUMN:
            return str(obj.get("modified_at") or "")
        if role == Qt.ToolTipRole:
            if index.column() == 6:
                result = self._tests.get(key)
                return result[1] if result else "单击本单元格测试当前桌面的识别条件，不执行动作"
            return None
        if role == Qt.TextAlignmentRole and index.column() in (4, 5, 6, MODULE_TIME_COLUMN):
            return int(Qt.AlignCenter)
        if role == Qt.UserRole:
            return {"key": key, "object": obj}
        return None


class ModuleFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._text = ""
        self._category = ""
        self._kind = ""
        self._recognize = ""

    def set_text(self, text: str) -> None:
        self._text = text.strip().casefold()
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_category(self, category: str) -> None:
        self._category = str(category or "")
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_kind(self, kind: str) -> None:
        self._kind = str(kind or "")
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def set_recognize(self, recognize: str) -> None:
        self._recognize = str(recognize or "")
        self.beginFilterChange()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def lessThan(self, left, right) -> bool:
        if left.column() == MODULE_TIME_COLUMN:
            return str(left.data(Qt.UserRole) or "") < str(right.data(Qt.UserRole) or "")
        return super().lessThan(left, right)

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, ModuleTableModel):
            return True
        obj = model.obj_at(source_row) or {}
        if self._kind and str(obj.get("module_kind") or "") != self._kind:
            return False
        if self._category and str(obj.get("category") or "") != self._category:
            return False
        if self._recognize and str(obj.get("recognize") or "") != self._recognize:
            return False
        if not self._text:
            return True
        haystack = " ".join((
            model.key_at(source_row), str(obj.get("name") or ""),
            str(obj.get("template") or ""), str(obj.get("recognition_key") or ""),
            str(obj.get("process_name") or ""), str(obj.get("category") or ""),
            str(obj.get("module_kind") or ""),
        )).casefold()
        return self._text in haystack


# 定时插件运行状态里表示“没在按计划跑”的三个取值；界面只按它们决定红/绿。
INTERVAL_STATUS_DISABLED = "未启用"
INTERVAL_STATUS_WAITING_CONFIG = "待配置"
INTERVAL_STATUS_STOPPED = "已停止，下次执行时恢复"


class IntervalPluginTableModel(QAbstractTableModel):
    """Interval-condition plugins: one row per saved config, live status column."""

    HEADERS = ("名称", "周期", "条件", "触发", "状态")

    def __init__(self, service=None, parent=None) -> None:
        super().__init__(parent)
        self._service = service

    def set_service(self, service) -> None:
        self.beginResetModel()
        self._service = service
        self.endResetModel()

    def _live_status(self, config: dict) -> str:
        key = str(config.get("id") or "")
        status = self._service.status(key) if self._service is not None else ""
        return str(status or INTERVAL_STATUS_STOPPED)

    def configs(self) -> list[dict]:
        return self._service.configs() if self._service is not None else []

    def config_at(self, row: int) -> dict | None:
        configs = self.configs()
        return configs[row] if 0 <= row < len(configs) else None

    def refresh_status(self) -> None:
        # 状态列（= 启用状态列）的底色跟着运行状态重新判定，所以两个角色都要刷。
        if self.rowCount():
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self.rowCount() - 1, self.columnCount() - 1),
                [Qt.DisplayRole, Qt.ToolTipRole, Qt.ForegroundRole, Qt.BackgroundRole],
            )

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.configs())

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal and 0 <= section < len(self.HEADERS):
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        config = self.config_at(index.row())
        if config is None:
            return None
        # 状态列整格只用底色表示：绿 = 正在按计划跑，红 = 没在跑
        # （停用、待配置、本轮已停止）。文字只有「启用」/「停用」两个词。
        if index.column() == 4 and role == Qt.BackgroundRole:
            running = self._live_status(config) not in (
                INTERVAL_STATUS_DISABLED, INTERVAL_STATUS_WAITING_CONFIG,
                INTERVAL_STATUS_STOPPED,
            )
            return QColor(PALETTE.success_fill if running else PALETTE.danger_fill)
        if index.column() == 4 and role == Qt.ForegroundRole:
            return QColor(PALETTE.text)
        key = str(config.get("id") or "")
        if role == Qt.DisplayRole:
            column = index.column()
            if column == 0:
                return str(config.get("name") or "未命名插件")
            if column == 1:
                hours, rest = divmod(int(config.get("interval_ms", 0) or 0), 3600000)
                return f"{hours} h {rest // 60000} min"
            if column == 2:
                condition = config.get("condition") if isinstance(config.get("condition"), dict) else {}
                return str(condition.get("module_key") or "未选择")
            if column == 3:
                return "成功时" if config.get("trigger_on") == "success" else "失败时"
            if column == 4:
                return "启用" if config.get("enabled") else "停用"
        if role == Qt.ToolTipRole:
            return "\n".join((
                self._live_status(config),
                f"间隔检测 {int(config.get('recheck_ms', 0) or 0)} ms",
                f"{len(config.get('actions') or [])} 个动作",
            ))
        if role == Qt.TextAlignmentRole and index.column() in (1, 3):
            return int(Qt.AlignCenter)
        if role == Qt.UserRole:
            return config
        return None
