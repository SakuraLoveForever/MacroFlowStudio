"""Unified session logs with source provenance and severity labels."""
from __future__ import annotations

from ..widgets.dock_notice import NoticeReporter

import os
import re
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPersistentModelIndex, QSortFilterProxyModel,
                            Qt, QTimer)
from PySide6.QtGui import QActionGroup, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QBoxLayout, QButtonGroup, QDialog, QFileDialog, QHBoxLayout,
                               QHeaderView, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from macroflow.core.log_preferences import LOG_CLEANUP_DAYS, LOG_LINE_LIMITS, log_preferences
from macroflow.ui.qt.controls import PageCheckBox, full_text_tip
from macroflow.ui.qt.log_highlighter import LOG_LEVEL_ROLE, LOG_LEVELS, LogItemDelegate
from macroflow.ui.qt.theme import PALETTE
from macroflow.ui.qt.widgets.common import PageHeader, ResponsiveRow, muted, standard_button, migrated_button
from macroflow.ui.qt.widgets.category_pages import scroll_page
from macroflow.ui.qt.widgets.table import SelectionTableView
from macroflow.ui.qt.widgets.search import SearchField
from macroflow.ui.qt.widgets.dialog import confirmation_dialog

_SOURCES = {"event": "事件日志", "trace": "执行明细", "workflow": "工作流全局", "script": "脚本全局"}
_SEARCH_ROLE = Qt.ItemDataRole.UserRole + 2
_DAY_MS = 24 * 60 * 60 * 1000
_STAMP = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]\s*|^(\d{2}:\d{2}:\d{2}\.\d{3}) \| ")
_REPEAT_STAMP = re.compile(r"^\s*↳ 上一行（\[(\d{2}:\d{2}:\d{2})\]")
_CURSOR = re.compile(r"^\[鼠标 [^\]]*\]\s*")


def _level(text: str) -> str:
    if text.startswith("全局检测处理完成"):
        return "info"
    if text.startswith("全局检测：模块["):
        text = text.partition("] · ")[2]
    if text.startswith("[完成]"):
        return "success"
    if any(word in text for word in ("错误", "失败", "异常", "Traceback (most recent call last)")):
        return "error"
    if text.startswith("[结束]") and not any(word in text for word in ("停止", "取消", "中断")):
        return "error"
    if any(word in text for word in ("警告", "超时", "未找到", "未命中", "不存在")):
        return "warning"
    if any(word in text for word in ("执行完成", "录制完成", "已完成", "已成功", "成功：")):
        return "success"
    return "info"


@dataclass(eq=False, slots=True)
class _LogEntry:
    source: str
    raw: str
    time: str
    message: str
    level: str
    order: int = 0

    @classmethod
    def parse(cls, source: str, text: str, previous_time: str = ""):
        prefix = _STAMP.match(text)
        repeat = _REPEAT_STAMP.match(text)
        time = (prefix[1] or prefix[2]) if prefix else (repeat[1] if repeat else previous_time)
        message = text[prefix.end():] if prefix else text
        if source == "event":
            message = _CURSOR.sub("", message, count=1)
        return cls(source, text, time, message, _level(message))

    @property
    def export_line(self) -> str:
        return f"[{_SOURCES[self.source]}] {self.raw}"


def _milliseconds(time: str) -> int:
    hours, minutes, seconds = time.split(":")
    whole, _, fraction = seconds.partition(".")
    return ((int(hours) * 60 + int(minutes)) * 60 + int(whole)) * 1000 + int(fraction or 0)


class _LogModel(QAbstractTableModel):
    columns = ("时间", "类型", "内容")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries: list[_LogEntry] = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.columns[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        entry = self.entries[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return (entry.time or "—", LOG_LEVELS[entry.level][0], entry.message)[index.column()]
        if role == LOG_LEVEL_ROLE:
            return entry.level
        if role == _SEARCH_ROLE:
            return f"{LOG_LEVELS[entry.level][0]} {entry.export_line}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return full_text_tip(f"{_SOURCES[entry.source]}\n{entry.raw}")
        if role == Qt.ItemDataRole.ForegroundRole and index.column() == 2 and '特殊模块：' in entry.message:
            return QColor(PALETTE.special)
        return None

    def replace(self, entries):
        self.beginResetModel()
        self.entries = entries
        self.endResetModel()

    def append(self, entry):
        row = len(self.entries)
        self.beginInsertRows(QModelIndex(), row, row)
        self.entries.append(entry)
        self.endInsertRows()

    def extend(self, entries):
        if not entries:
            return
        row = len(self.entries)
        self.beginInsertRows(QModelIndex(), row, row + len(entries) - 1)
        self.entries.extend(entries)
        self.endInsertRows()

    def remove_first(self, count):
        """一次删掉最旧的若干行：逐行 remove 会让整表不停重排，滚动就卡。"""
        count = min(int(count), len(self.entries))
        if count <= 0:
            return
        self.beginRemoveRows(QModelIndex(), 0, count - 1)
        del self.entries[:count]
        self.endRemoveRows()

    def remove_expired(self, cutoffs):
        last = len(self.entries)
        while last:
            last -= 1
            entry = self.entries[last]
            if entry.order >= cutoffs[entry.source]:
                continue
            first = last
            while first and self.entries[first - 1].order < cutoffs[self.entries[first - 1].source]:
                first -= 1
            self.beginRemoveRows(QModelIndex(), first, last)
            del self.entries[first:last + 1]
            self.endRemoveRows()
            last = first

    def remove(self, entry):
        row = self.entries.index(entry)
        self.beginRemoveRows(QModelIndex(), row, row)
        self.entries.pop(row)
        self.endRemoveRows()


class _LogFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.level_filter = "all"

    def set_level_filter(self, level: str) -> None:
        if level != self.level_filter:
            self.level_filter = level
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        if not super().filterAcceptsRow(source_row, source_parent):
            return False
        if self.level_filter == "all":
            return True
        idx = self.sourceModel().index(source_row, 0, source_parent)
        return idx.data(LOG_LEVEL_ROLE) == self.level_filter


class LogsPage(QWidget):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        prefs = log_preferences(context.settings)
        self._limit = prefs['limit']
        self._sequence = 0
        self._history = self._load_history()
        self._pending = []
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(60)
        self._flush_timer.timeout.connect(self._flush_pending)
        self._following_tail = True
        self._unread_count = 0
        self._updating_logs = False
        self._build_console()

    def _build_console(self):
        context = self.context
        prefs = log_preferences(context.settings)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget()
        self.body.setMinimumWidth(0)
        self.body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        layout = self.body_layout = QVBoxLayout(self.body)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        self.header = header = PageHeader("运行日志")
        self.count = muted("")
        clear = migrated_button("清空视图")
        clear.setObjectName("Danger")
        clear.setAccessibleName("清空全部运行日志视图")
        clear.clicked.connect(self._clear)
        header.add_action(clear)
        more = migrated_button("更多")
        more.setAccessibleName("更多日志操作")
        header.add_action(more)
        layout.addWidget(header)

        menu = QMenu(more)
        menu.setToolTipsVisible(True)
        open_dir = menu.addAction("打开日志目录", self._open_directory)
        open_dir.setToolTip("完整日志按日期保存，根据所选周期自动清理旧日志。")
        self.export_action = menu.addAction("导出全部日志", self._export)
        self.export_action.setToolTip("导出表格保留的所有日志，包含搜索时隐藏的记录。")
        menu.addSeparator()
        limits = menu.addMenu("最近日志条数")
        limits.menuAction().setToolTip("每个来源分别保留所选数量的最近记录。")
        self.limit_actions = self._preference_menu(
            limits, LOG_LINE_LIMITS, "条", self._limit,
            lambda value: context.set_log_preferences(limit=value),
        )
        cleanup = menu.addMenu("日志自动清理周期")
        cleanup.menuAction().setToolTip("每隔所选天数清理同样天数以前的日志；当前会话与恢复文件保留。")
        self.cleanup_actions = self._preference_menu(
            cleanup, LOG_CLEANUP_DAYS, "天", prefs['cleanup_days'],
            lambda value: context.set_log_preferences(cleanup_days=value),
        )
        more.setMenu(menu)

        filters = self.filter_row = QBoxLayout(QBoxLayout.LeftToRight)
        filters.setSpacing(8)
        self.search = SearchField()
        self.search.setPlaceholderText("搜索来源、级别或正文")
        self.search.setAccessibleName("搜索运行日志来源、级别或正文")
        self.search.setMinimumWidth(120)
        self.autoscroll = PageCheckBox("自动滚动")
        self.autoscroll.setChecked(prefs['autoscroll'])
        self.autoscroll.setAccessibleName("自动滚动偏好")
        filters.addWidget(self.search, 1)
        filters.addWidget(self.autoscroll)
        layout.addLayout(filters)

        level_row = QHBoxLayout()
        level_row.setSpacing(6)
        self.level_group = QButtonGroup(self)
        self.level_group.setExclusive(True)
        self.level_pills: dict[str, QPushButton] = {}
        for lkey, llabel in (("all", "全部"), ("info", "常规"), ("success", "成功"), ("warning", "警告"), ("error", "错误")):
            pill = QPushButton(llabel)
            pill.setObjectName("StudioFilterPill")
            pill.setCheckable(True)
            pill.setAutoDefault(False)
            pill.setCursor(Qt.PointingHandCursor)
            self.level_group.addButton(pill)
            self.level_pills[lkey] = pill
            pill.clicked.connect(lambda _c=False, lvl=lkey: self._set_level_filter(lvl))
            level_row.addWidget(pill)
        level_row.addStretch(1)
        self.level_pills["all"].setChecked(True)
        layout.addLayout(level_row)

        self.reading_state = muted("")
        self.reading_state.setAccessibleName("日志阅读状态")
        self.reading_row = ResponsiveRow(self.reading_state)
        self.return_bottom_button = standard_button("返回底部", self._return_to_bottom)
        self.reading_row.actions.addWidget(self.return_bottom_button)
        layout.addWidget(self.reading_row)
        self.notice = NoticeReporter(context)

        self.model = _LogModel(self)
        self.proxy = _LogFilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.proxy.setFilterRole(_SEARCH_ROLE)
        self.table = SelectionTableView()
        self.table.setAccessibleName("全部运行日志")
        self.table.setModel(self.proxy)
        self.table.setItemDelegate(LogItemDelegate(self.table))
        self.table.setAlternatingRowColors(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setVerticalScrollMode(SelectionTableView.ScrollMode.ScrollPerItem)
        self.table.setProperty("studio_smooth_scroll", False)
        self.table.verticalScrollBar().valueChanged.connect(self._scroll_position_changed)
        self.table.verticalScrollBar().rangeChanged.connect(self._scroll_range_changed)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        columns = self.table.horizontalHeader()
        columns.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        columns.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        columns.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 109)
        self.table.setColumnWidth(1, 69)
        self.table.setStyleSheet(f"""
            QTableView {{ border-radius: 8px; }}
            QTableView::item {{ padding: 0px 8px; }}
            QTableView::item:selected {{ background: {PALETTE.accent_soft}; }}
            QHeaderView::section:horizontal {{ border-left: none; border-right: none; height: 23px; }}
        """)
        copy = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        copy.setContext(Qt.ShortcutContext.WidgetShortcut)
        copy.activated.connect(self._copy_selection)
        self.table.setMinimumWidth(0)
        self.table.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.table.setMinimumHeight(140)
        layout.addWidget(self.table, 1)
        self.empty_state = muted("")
        self.empty_state.setAccessibleName("日志列表状态")
        layout.addWidget(self.empty_state)
        layout.addWidget(self.count)
        layout.addWidget(muted("四来源统一时间线；来源与完整原文见提示 / 复制。清空不删磁盘；导出含搜索隐藏行。"))
        self.scroll = scroll_page(self.body)
        self.scroll.setAccessibleName("运行日志正文")
        self.scroll.viewport().installEventFilter(self)
        outer.addWidget(self.scroll)

        self.model.replace(self._visible_history())
        self._sync_count()
        self._resume_scroll(self.autoscroll.isChecked())
        self.search.textChanged.connect(self._search_changed)
        self.autoscroll.toggled.connect(self._resume_scroll)
        self.autoscroll.toggled.connect(lambda checked: context.set_log_preferences(autoscroll=checked))
        context.logAppended.connect(self._on_event)
        context.traceAppended.connect(self._on_trace)
        context.globalAppended.connect(self._on_global)
        context.logPreferencesChanged.connect(self._sync_preferences)

    def _set_level_filter(self, level: str) -> None:
        self.proxy.set_level_filter(level)
        if hasattr(self, "_sync_count"):
            self._sync_count()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._reflow_console()

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize:
            self._reflow_console()
        return super().eventFilter(watched, event)

    def _reflow_console(self):
        margin = 24 if self.width() >= 1000 else 12 if self.width() < 640 else 16
        self.body_layout.setContentsMargins(margin, 12, margin, 12)
        margins = self.body_layout.contentsMargins()
        width = self.scroll.viewport().width() - margins.left() - margins.right()
        self.header._reflow(width)
        self.reading_row._reflow(width)
        required = (max(120, self.search.minimumSizeHint().width(), self.search.minimumWidth())
                    + max(self.autoscroll.sizeHint().width(), self.autoscroll.minimumWidth())
                    + self.filter_row.spacing())
        self.filter_row.setDirection(QBoxLayout.LeftToRight if width >= required else QBoxLayout.TopToBottom)
        self.table.setMinimumHeight(100 if self.width() < 640 else 140)

    def _load_history(self):
        sources = {"event": self.context.log_lines, "trace": self.context.trace_lines,
                   "workflow": self.context.global_lines['workflow'], "script": self.context.global_lines['script']}
        history = {source: deque(maxlen=max(LOG_LINE_LIMITS)) for source in sources}
        now = _milliseconds(datetime.now().strftime('%H:%M:%S.%f')[:-3])
        for source, lines in sources.items():
            entries = history[source]
            for line in lines:
                entries.append(_LogEntry.parse(source, str(line), entries[-1].time if entries else ""))
        # The context retains separate strings for older records. Reconstruct their
        # order from local timestamps and keep input ordering for equal timestamps.
        ranked = sorted((entry for entries in history.values() for entry in entries),
                        key=lambda entry: -((now - _milliseconds(entry.time)) % _DAY_MS) if entry.time else -_DAY_MS)
        for self._sequence, entry in enumerate(ranked, 1):
            entry.order = self._sequence
        return history

    def _visible_history(self):
        return sorted((entry for entries in self._history.values() for entry in list(entries)[-self._limit:]),
                      key=lambda entry: entry.order)

    @staticmethod
    def _preference_menu(menu, choices, unit, selected, on_changed):
        group = QActionGroup(menu)
        actions = {}
        for value in choices:
            action = menu.addAction(f"{value} {unit}")
            action.setCheckable(True)
            action.setData(value)
            group.addAction(action)
            actions[value] = action
        actions[selected].setChecked(True)
        group.triggered.connect(lambda action: on_changed(action.data()))
        return actions

    def _sync_preferences(self):
        prefs = log_preferences(self.context.settings)
        self._flush_pending()
        self.limit_actions[prefs['limit']].setChecked(True)
        self.cleanup_actions[prefs['cleanup_days']].setChecked(True)
        was_autoscroll = self.autoscroll.isChecked()
        blocked = self.autoscroll.blockSignals(True)
        self.autoscroll.setChecked(prefs['autoscroll'])
        self.autoscroll.blockSignals(blocked)
        if self._limit != prefs['limit']:
            self._limit = prefs['limit']
            self.model.replace(self._visible_history())
            self._sync_count()
        if was_autoscroll != prefs['autoscroll']:
            self._resume_scroll(prefs['autoscroll'])
        self._sync_reading_state()

    def _on_event(self, text: str) -> None:
        self._receive("event", text)

    def _on_trace(self, text: str) -> None:
        self._receive("trace", text)

    def _on_global(self, scope: str, text: str) -> None:
        self._receive("workflow" if scope == "workflow" else "script", text)

    def _receive(self, source: str, text: str) -> None:
        """先把日志攒起来，60 ms 合并一次刷新：逐条插入会让滚动一卡一卡的。"""
        history = self._history[source]
        entry = _LogEntry.parse(source, text, history[-1].time if history else "")
        self._sequence += 1
        entry.order = self._sequence
        history.append(entry)
        self._pending.append(entry)
        if not self.autoscroll.isChecked() or not self._following_tail:
            self._unread_count += 1
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_pending(self) -> None:
        self._flush_timer.stop()
        pending, self._pending = self._pending, []
        if not pending:
            return
        following = self.autoscroll.isChecked() and self._following_tail
        top = QPersistentModelIndex(self.proxy.index(self.table.rowAt(0), 0))
        offset = self.table.visualRect(QModelIndex(top)).top() if top.isValid() else 0
        vertical = self.table.verticalScrollBar().value()
        horizontal = self.table.horizontalScrollBar().value()
        self._updating_logs = True
        cutoffs = {source: entries[-min(self._limit, len(entries))].order
                   for source, entries in self._history.items() if entries}
        self.model.remove_expired(cutoffs)
        self.model.extend([entry for entry in pending if entry.order >= cutoffs[entry.source]])
        # Resolve Qt's delayed row layout once per batch before restoring the reader's anchor.
        self.table.doItemsLayout()
        self._sync_count()
        if following:
            self.table.scrollToBottom()
        elif top.isValid():
            self.table.scrollTo(QModelIndex(top), SelectionTableView.ScrollHint.PositionAtTop)
            if self.table.verticalScrollMode() == SelectionTableView.ScrollMode.ScrollPerPixel:
                bar = self.table.verticalScrollBar()
                bar.setValue(bar.value() - offset)
        else:
            self.table.verticalScrollBar().setValue(vertical)
        self.table.horizontalScrollBar().setValue(horizontal)
        self._updating_logs = False
        self._scroll_position_changed(self.table.verticalScrollBar().value())

    def _scroll_position_changed(self, value: int) -> None:
        if self._updating_logs:
            return
        self._following_tail = value == self.table.verticalScrollBar().maximum()
        if self._following_tail:
            self._unread_count = 0
        self._sync_reading_state()

    def _scroll_range_changed(self, _minimum: int, _maximum: int) -> None:
        self._scroll_position_changed(self.table.verticalScrollBar().value())

    def _sync_reading_state(self):
        if self._following_tail and self.autoscroll.isChecked():
            text = "实时跟随 · 已在底部"
        elif self._following_tail:
            text = "已在底部 · 自动滚动已关闭"
        else:
            text = "历史阅读 · 保持当前位置"
        if self._unread_count:
            text += f" · 新增 {self._unread_count} 条"
        self.reading_state.setText(text)
        self.return_bottom_button.setEnabled(not self._following_tail or bool(self._unread_count))

    def _return_to_bottom(self):
        self._flush_pending()
        self._following_tail = True
        self._unread_count = 0
        self.table.scrollToBottom()
        self._sync_reading_state()

    def _resume_scroll(self, checked: bool) -> None:
        if checked:
            self._return_to_bottom()
        else:
            self._scroll_position_changed(self.table.verticalScrollBar().value())

    def _search_changed(self, text: str) -> None:
        self._updating_logs = True
        self.proxy.setFilterFixedString(text.strip())
        self.table.doItemsLayout()
        self._updating_logs = False
        self._sync_count()
        self._scroll_position_changed(self.table.verticalScrollBar().value())

    def _sync_count(self) -> None:
        self.count.setText(f"全部 · {self.proxy.rowCount()} 条")
        self.export_action.setEnabled(self.model.rowCount() > 0)
        empty = self.proxy.rowCount() == 0
        self.empty_state.setVisible(empty)
        self.empty_state.setText("没有匹配的日志，请调整搜索。" if self.model.rowCount()
                                 else "暂无运行日志；新日志会在此显示。")

    def _focus(self, match) -> bool:
        self._flush_pending()
        for row in range(len(self.model.entries) - 1, -1, -1):
            if match(self.model.entries[row]):
                self.search.clear()
                index = self.proxy.mapFromSource(self.model.index(row, 2))
                self.table.setCurrentIndex(index)
                self.table.selectRow(index.row())
                self.table.scrollTo(index, SelectionTableView.ScrollHint.PositionAtCenter)
                self._scroll_position_changed(self.table.verticalScrollBar().value())
                return True
        return False

    def focus_message(self, text: str) -> bool:
        needle = text.strip().casefold()
        return bool(needle) and self._focus(lambda entry: needle in entry.raw.casefold())

    def focus_latest_error(self) -> bool:
        return self._focus(lambda entry: entry.level == "error")

    def _copy_selection(self) -> None:
        selection = self.table.selectionModel().selectedRows()
        if selection:
            entries = (self.model.entries[self.proxy.mapToSource(index).row()] for index in selection)
            QApplication.clipboard().setText("\n".join(entry.export_line for entry in entries))

    def _clear(self) -> None:
        if not self.model.entries and not self._pending:
            return
        dialog = confirmation_dialog(self.window(), "清空运行日志？", "将清空当前窗口显示的日志，磁盘上的完整日志仍可查看。", confirm_text="清空")
        confirmed = dialog.exec() == QDialog.Accepted
        dialog.deleteLater()
        if confirmed:
            self._flush_timer.stop()
            for history in self._history.values():
                history.clear()
            self._pending.clear()
            self._unread_count = 0
            self.model.replace([])
            self._sync_count()
            self.table.scrollToTop()
            self._resume_scroll(self.autoscroll.isChecked())

    def _export(self) -> None:
        self._flush_pending()
        if not self.model.entries:
            return
        text = "\n".join(entry.export_line for entry in self.model.entries)
        path, _ = QFileDialog.getSaveFileName(
            self, "导出全部日志", str(Path.home() / "macroflow-log.txt"),
            "文本文件 (*.txt);;所有文件 (*)",
        )
        if not path:
            return
        try:
            Path(path).write_text(text, encoding="utf-8")
        except OSError as exc:
            self.notice.show_message(f"导出失败：{exc}", "error")
            return
        self.notice.show_message(f"日志已导出到 {path}", "success")

    def _open_directory(self) -> None:
        directory = Path(self.context.log_store.directory)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(directory))
        except OSError as exc:
            self.notice.show_message(f"打开日志目录失败：{exc}", "error")
