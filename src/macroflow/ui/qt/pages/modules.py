"""Module management page: repository CRUD, filtering, batch script edits and tests."""
from __future__ import annotations

from ..widgets.dock_notice import NoticeReporter

import copy
import uuid
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelectionModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QBoxLayout,
    QComboBox,
    QDialog,
    QFileDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import storage
from macroflow.core import module_schema
from macroflow.services import module_library
from macroflow.ui.app.constants import SCRIPT_CATEGORY_LABELS
from ..action_editor import RegionEdit
from ..controls import ElidedTextDelegate
from ..models import MODULE_CATEGORY_LABELS, MODULE_TIME_COLUMN, ModuleFilterProxy, ModuleTableModel
from ..module_editor import ModuleEditorDialog
from ..module_recognition import start_recognition_test
from ..module_execution import start_module_action_test
from ..template_regions import TemplateRegionsDialog
from ..widgets.flow import FlowLayout
from ..widgets.common import PageHeader, ResponsiveRow, muted
from ..widgets.category_pages import scroll_page
from ..widgets.dialog import open_delete_confirmation, fit_dialog
from ..widgets import ghost_button, primary_button, standard_button

REGION_COLUMN = 3


class _SelectAllCheckBox(QCheckBox):
    def nextCheckState(self) -> None:
        self.setCheckState(Qt.Unchecked if self.checkState() == Qt.Checked else Qt.Checked)


def _new_key() -> str:
    return "module_" + uuid.uuid4().hex[:12]


def moved_category(obj: dict, key: str, target: str) -> dict:
    """Return a copy of one module object moved into another category."""
    changed = copy.deepcopy(obj)
    if obj.get('category') == 'special' or target == 'special':
        raise ValueError('特殊模块不能切换类型')
    if target == 'recognition':
        return module_schema.new_recognition_module(**{
            field: copy.deepcopy(obj[field]) for field in module_schema.RECOGNITION_DEFAULTS
            if field in obj and field not in ('category', 'module_kind')})
    return module_schema.new_action_module(**{
        field: copy.deepcopy(obj[field]) for field in module_schema.ACTION_DEFAULTS
        if field in obj and field not in ('category', 'module_kind')}, category=target)


def duplicated_global(obj: dict, key: str, target: str) -> dict:
    """Return an independent copy of a global module in the other global category."""
    changed = copy.deepcopy(obj)
    changed["category"] = target
    if not str(changed.get("name") or "").strip():
        changed["name"] = Path(str(changed.get("template") or key).replace("\\", "/")).stem
    return changed


def _error_summary(errors: list[tuple[Path, str]], limit: int = 3) -> str:
    shown = "；".join(f"{Path(path).name}：{message}" for path, message in errors[:limit])
    more = f" 等 {len(errors)} 个失败" if len(errors) > limit else ""
    return f"{shown}{more}"


class ScriptPickDialog(QDialog):
    """Checklist over configured scripts for batch module edits.

    Passing usage_counts switches to the remove flow: scripts already
    referencing the module are pre-checked and labelled with their row count.
    """

    def __init__(self, scripts: list[Path], title: str, parent: QWidget | None = None, *,
                 settings: dict | None = None,
                 usage_counts: dict[Path, int] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(660, 540)
        self._paths = [Path(path) for path in scripts]
        self._usage = dict(usage_counts or {})
        self._categories: dict[Path, str] = {}
        for path in self._paths:
            try:
                self._categories[path] = storage.script_category_for_path(path, settings)
            except Exception:  # noqa: BLE001 - unreadable script falls back to level
                self._categories[path] = "level"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        self.count_label = QLabel(f"共 {len(self._paths)} 个脚本，勾选后执行：{title}")
        layout.addWidget(self.count_label)
        filters = QHBoxLayout()
        filters.addWidget(QLabel("分类："))
        self.category_combo = QComboBox()
        counts: dict[str, int] = {}
        for category in self._categories.values():
            counts[category] = counts.get(category, 0) + 1
        self.category_combo.addItem(f"全部 {len(self._paths)}", "all")
        for key, label in SCRIPT_CATEGORY_LABELS.items():
            self.category_combo.addItem(f"{label} {counts.get(key, 0)}", key)
        self.category_combo.currentIndexChanged.connect(lambda _index: self._fill())
        self._title = title
        filters.addWidget(self.category_combo)
        filters.addStretch(1)
        layout.addLayout(filters)
        self.list = QListWidget()
        self.list.itemChanged.connect(self._remember_check)
        layout.addWidget(self.list, 1)
        self._checked: set[Path] = {
            path for path, count in self._usage.items() if count}
        self._fill()
        actions = QHBoxLayout()
        actions.addWidget(ghost_button("全选", lambda: self._check_all(True)))
        actions.addWidget(ghost_button("全不选", lambda: self._check_all(False)))
        actions.addStretch(1)
        layout.addLayout(actions)
        buttons = QDialogButtonBox()
        cancel = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        confirm = buttons.addButton("执行", QDialogButtonBox.AcceptRole)
        confirm.setObjectName("Primary")
        cancel.clicked.connect(self.reject)
        confirm.clicked.connect(self.accept)
        layout.addWidget(buttons)
        fit_dialog(self, width=640, height=500)

    def _fill(self) -> None:
        category = str(self.category_combo.currentData() or "all")
        self._filling = True
        self.list.clear()
        for path in self._paths:
            if category != "all" and self._categories.get(path) != category:
                continue
            count = self._usage.get(path, 0)
            try:
                label = storage.load_script(path).name or path.stem
            except (OSError, ValueError, TypeError):
                label = path.stem
            if self._usage:
                label += f"（{count} 行）" if count else "（未使用）"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, str(path))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            if path in self._checked:
                item.setCheckState(Qt.Checked)
            else:
                item.setCheckState(Qt.Unchecked)
            self.list.addItem(item)
        self._filling = False
        # 「共 N 个」跟着筛选走：换分类后报的是当前列表长度，不是全量。
        self.count_label.setText(f"共 {self.list.count()} 个脚本，勾选后执行：{self._title}")

    def _remember_check(self, item: QListWidgetItem) -> None:
        if getattr(self, "_filling", False):
            return
        path = Path(str(item.data(Qt.UserRole)))
        if item.checkState() == Qt.Checked:
            self._checked.add(path)
        else:
            self._checked.discard(path)

    def _check_all(self, checked: bool) -> None:
        for row in range(self.list.count()):
            item = self.list.item(row)
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)

    def selected(self) -> list[Path]:
        return [path for path in self._paths if path in self._checked]

    def checked_first(self) -> Path | None:
        selected = self.selected()
        return selected[0] if selected else None


class ModuleReferencesDialog(QDialog):
    """Show script rows referencing one module; delete selected or all."""

    def __init__(self, references: list[dict], name: str, parent: QWidget | None = None,
                 open_callback=None, *, context) -> None:
        super().__init__(parent)
        self.context = context
        self.references = list(references)
        self.open_callback = open_callback
        self.changed = False
        self.setWindowTitle("模块引用")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        self.reference_label = QLabel(f"「{name}」被 {len(self.references)} 个脚本行引用；双击可打开脚本。")
        self.reference_label.setWordWrap(True)
        layout.addWidget(self.reference_label)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["脚本", "行", "动作"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.doubleClicked.connect(lambda _index: self._jump())
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        actions.addWidget(standard_button("打开脚本", self._jump))
        actions.addWidget(standard_button("删除选中引用", self._remove_selected))
        actions.addWidget(ghost_button("删除全部引用", self._remove_all))
        actions.addStretch(1)
        layout.addLayout(actions)
        buttons = QDialogButtonBox()
        close = buttons.addButton("关闭", QDialogButtonBox.AcceptRole)
        close.clicked.connect(self.accept)
        layout.addWidget(buttons)
        self._fill()
        fit_dialog(self, width=680, height=480)

    def _fill(self) -> None:
        self.table.setRowCount(len(self.references))
        names = {}
        for row, reference in enumerate(self.references):
            action = reference.get("action") or {}
            from macroflow.services.actions import action_summary
            kind, detail, _delay = action_summary(action)
            path = Path(reference.get("path") or "")
            if path not in names:
                try:
                    names[path] = storage.load_script(path).name or path.stem
                except (OSError, ValueError, TypeError):
                    names[path] = path.stem
            values = (names[path], str(int(reference.get("index", 0)) + 1), f"{kind} · {detail}")
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, row)
                self.table.setItem(row, column, item)
        label = getattr(self, "reference_label", None)
        if label is not None:
            label.setText(f"引用 {len(self.references)} 个脚本行；双击可打开脚本。")

    def _selected_references(self) -> list[dict]:
        rows = sorted({self.table.item(index.row(), 0).data(Qt.UserRole)
                       for index in self.table.selectionModel().selectedRows()})
        return [self.references[row] for row in rows if 0 <= row < len(self.references)]

    def _jump(self) -> None:
        selected = self._selected_references()
        if not selected or self.open_callback is None:
            return
        reference = selected[0]
        action = reference.get("action") or {}
        self.open_callback(str(reference.get("path")), str(action.get("action_id") or ""))
        self.accept()

    def _delete(self, references: list[dict]) -> None:
        if not references or self.context.reject_script_reference_commit():
            return
        self.context._invalidate_library_refresh()
        changed, _untouched, errors = module_library.remove_module_references(references)
        if changed:
            remaining = [ref for ref in self.references if ref not in references]
            self.references = remaining
            self.changed = True
            self._fill()
            if errors:
                QMessageBox.warning(self, "部分引用未删除", _error_summary(errors))
        elif errors:
            QMessageBox.warning(self, "删除失败", _error_summary(errors))

    def _remove_selected(self) -> None:
        selected = self._selected_references()
        if not selected:
            QMessageBox.information(self, "删除引用", "请先选中要删除的引用行。")
            return
        answer = QMessageBox.question(
            self, "删除引用", f"删除选中的 {len(selected)} 个引用行？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self._delete(selected)

    def _remove_all(self) -> None:
        if not self.references:
            return
        answer = QMessageBox.question(
            self, "删除全部引用", f"删除全部 {len(self.references)} 个引用行？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self._delete(list(self.references))


class ImageInventoryDialog(QDialog):
    """识图文件夹里的图片采用情况，可把未采用的图片直接建成模块。"""

    def __init__(self, page: "ModulesPage", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page = page
        self.setWindowTitle("图像采用情况")
        self.resize(760, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)
        heading = QLabel("图像采用情况")
        heading.setObjectName("PageTitle")
        layout.addWidget(heading)
        self.dir_label = QLabel("")
        self.dir_label.setObjectName("Muted")
        self.dir_label.setWordWrap(True)
        layout.addWidget(self.dir_label)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["图片", "采用状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.doubleClicked.connect(lambda _index: self._edit())
        layout.addWidget(self.table, 1)
        filters = QHBoxLayout()
        filters.addWidget(QLabel("查看："))
        self.filter_combo = QComboBox()
        for value, label in (("all", "全部图片"), ("adopted", "已采用"), ("unused", "未采用")):
            self.filter_combo.addItem(label, value)
        self.filter_combo.currentIndexChanged.connect(lambda _index: self._reload())
        filters.addWidget(self.filter_combo)
        filters.addStretch(1)
        layout.addLayout(filters)
        actions = QHBoxLayout()
        actions.addWidget(standard_button("选择识图文件夹", self._choose_dir))
        actions.addWidget(ghost_button("刷新", self._reload))
        actions.addWidget(standard_button("采用为模块", self._adopt))
        actions.addWidget(standard_button("编辑模块", self._edit))
        actions.addStretch(1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        self._items: list[dict] = []
        self.images_dir = storage.load_module_images_dir()
        self._reload()
        fit_dialog(self, width=720, height=540)

    def _reload(self) -> None:
        self.images_dir = storage.load_module_images_dir()
        self.dir_label.setText(f"识图文件夹：{self.images_dir}")
        from macroflow.services.module_library import image_inventory

        self._items = image_inventory(
            self.page.context.module_objects, self.images_dir,
            str(self.filter_combo.currentData() or "all"),
        )
        self.table.setRowCount(len(self._items))
        for row, item in enumerate(self._items):
            name = Path(str(item.get("path") or "")).name
            self.table.setItem(row, 0, QTableWidgetItem(name))
            status = str(item.get("status") or "")
            names = [
                str((self.page.context.module_objects.get(key) or {}).get("name") or key)
                for key in (item.get("module_keys") or [])
            ]
            if names:
                status = f"{status}：{'、'.join(names)}"
            self.table.setItem(row, 1, QTableWidgetItem(status))
            self.table.item(row, 0).setToolTip(str(item.get("path") or ""))
        if self._items:
            self.table.selectRow(0)

    def _choose_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择识图文件夹", str(self.images_dir))
        if not path:
            return
        self.images_dir = storage.save_module_images_dir(path)
        self._reload()

    def _selected(self) -> dict | None:
        row = self.table.currentRow()
        return self._items[row] if 0 <= row < len(self._items) else None

    def _adopt(self) -> None:
        item = self._selected()
        if item is None:
            QMessageBox.information(self, "图像采用情况", "先选择一张图片。")
            return
        if item.get("module_key"):
            QMessageBox.information(self, "图像采用情况", "这张图片已经被模块采用，可以直接编辑该模块。")
            return
        template = self.page._blank_template()
        template["template"] = str(item.get("path") or "")
        template["name"] = Path(str(item.get("path") or "")).stem
        key = _new_key()
        dialog = ModuleEditorDialog(self, template, modules=self.page.context.module_objects,
                                    context=self.page.context,
                                    on_modules_changed=self.page.context.save_edited_modules)
        if dialog.exec() != QDialog.Accepted:
            return
        self.page.context.module_objects[key] = dialog.value()
        self.page.context.save_modules()
        self._reload()
        self.page._select_key(key)

    def _edit(self) -> None:
        item = self._selected()
        if item is None:
            QMessageBox.information(self, "图像采用情况", "先选择一张图片。")
            return
        keys = list(item.get("module_keys") or [])
        if len(keys) > 1:
            QMessageBox.information(
                self, "图像采用情况",
                f"这张图片已被 {len(keys)} 个模块使用，请到模块列表按名称编辑。",
            )
            return
        if not keys:
            self._adopt()
            return
        self.page._edit_object(str(keys[0]))
        self._reload()


class ModulesPage(QWidget):
    openScriptRequested = Signal(str, str)

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._removed: tuple[str, dict, int] | None = None
        self._delete_confirmation = None
        self._column_sizes_dirty = True
        self.model = ModuleTableModel(context.module_objects, self)
        self.recognition_proxy = ModuleFilterProxy(self)
        self.recognition_proxy.setSourceModel(self.model)
        self.recognition_proxy.set_kind("recognition")
        self.action_proxy = ModuleFilterProxy(self)
        self.action_proxy.setSourceModel(self.model)
        self.action_proxy.set_kind("action")
        self.recognition_proxy.setSortCaseSensitivity(Qt.CaseInsensitive)
        self._build_console()

    def _build_console(self) -> None:
        self._compact_layout = None
        self._columns_wide = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget()
        self.body.setMinimumWidth(0)
        self.body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        layout = self.body_layout = QVBoxLayout(self.body)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        self.header = PageHeader("动作模块")
        self.refresh_button = standard_button("刷新内存列表", self._reload)
        self.refresh_button.setToolTip("重放当前内存模块，不从磁盘重新加载，不影响编辑器草稿。")
        self.create_button = primary_button("新建模块", self._create)
        self.header.add_action(self.refresh_button)
        self.header.add_action(self.create_button)
        layout.addWidget(self.header)

        self.tabs = QTabBar()
        self.tabs.setAccessibleName("模块类别")
        self.tabs.setExpanding(False)
        self.tabs.addTab("识别模块")
        self.tabs.addTab("动作模块")
        self.tab_commands = ResponsiveRow(self.tabs)
        self.edit_button = edit = standard_button("编辑", self._edit)
        self.tab_commands.actions.addWidget(edit)
        layout.addWidget(self.tab_commands)

        filters_row = self.filter_row = QBoxLayout(QBoxLayout.LeftToRight)
        filters_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索名称、键或模板路径")
        self.search_edit.setMinimumWidth(120)
        self.search_edit.setAccessibleName("搜索模块名称、键或模板路径")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._set_filter_text)
        filters_row.addWidget(self.search_edit, 1)

        self.recognition_mode_combo = QComboBox()
        self.recognition_mode_combo.setAccessibleName("识别模块类型")
        self.recognition_mode_combo.addItem("全部类型", "")
        for value, label in (("image", "图片"), ("text", "文字"), ("number", "数字"), ("process", "进程")):
            self.recognition_mode_combo.addItem(label, value)
        self.recognition_mode_combo.currentIndexChanged.connect(self._set_filter_recognition)
        self.action_type_combo = QComboBox()
        self.action_type_combo.setAccessibleName("动作模块分类")
        self.action_type_combo.addItem("全部类型", "")
        for value, label in (("switch", "切换"), ("workflow_global", "工作流全局"),
                             ("script_global", "脚本全局"), ("special", "特殊")):
            self.action_type_combo.addItem(label, value)
        self.action_type_combo.currentIndexChanged.connect(self._set_filter_action_type)
        self.filters = QStackedWidget()
        self.filters.addWidget(self.recognition_mode_combo)
        self.filters.addWidget(self.action_type_combo)
        filters_row.addWidget(self.filters)
        self.test_button = test = standard_button("测试识别", self._test)
        test.setToolTip("只检查识别条件，不执行动作。")
        self.more_button = more = standard_button("更多")
        menu = QMenu(more)
        row_actions = [
            menu.addAction(label, callback) for label, callback in (
                ("复制", self._duplicate), ("启用 / 停用", self._toggle),
                ("加入脚本", self._batch_add), ("查看引用", self._show_references),
                ("从脚本移除", self._batch_remove),
            )
        ]
        self.undo_action = menu.addAction("撤销移除", self._undo_remove)
        self.undo_action.setEnabled(False)
        menu.addSeparator()
        menu.addAction("模板区域", self._template_regions)
        menu.addAction("图像采用情况", self._image_inventory)
        menu.addSeparator()
        row_actions.append(menu.addAction("删除", self._delete))
        more.setMenu(menu)
        self.tab_commands.actions.addWidget(more)
        layout.addLayout(filters_row)
        self.banner = NoticeReporter(self.context)

        self.bulk_controls = QWidget(self)
        bulk_row = FlowLayout(self.bulk_controls)
        self.select_all_checkbox = _SelectAllCheckBox("全选")
        self.select_all_checkbox.setTristate(True)
        self.select_all_checkbox.setAccessibleName("勾选当前可见动作模块")
        self.select_all_checkbox.clicked.connect(self._select_all_actions)
        self.enable_selected_button = standard_button("启用所选", lambda: self._set_selected_enabled(True))
        self.disable_selected_button = standard_button("禁用所选", lambda: self._set_selected_enabled(False))
        self.checked_count = muted("已勾选 0 项")
        for control in (self.select_all_checkbox, self.checked_count,
                        self.enable_selected_button, self.disable_selected_button):
            bulk_row.addWidget(control)
        self.test_commands = ResponsiveRow(self.bulk_controls)
        self.test_commands.actions.addWidget(test)
        layout.addWidget(self.test_commands)

        self.tables = QStackedWidget()
        self.recognition_view = self._build_module_view(self.recognition_proxy, "识别模块")
        self.action_view = self._build_module_view(self.action_proxy, "动作模块")
        self.tables.addWidget(self.recognition_view)
        self.tables.addWidget(self.action_view)
        self.tables.setMinimumWidth(0)
        self.tables.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.tables.setMinimumHeight(140)
        layout.addWidget(self.tables, 1)
        self.empty_state = muted("")
        self.empty_state.setAccessibleName("模块列表状态")
        layout.addWidget(self.empty_state)
        self.detail_title = QLabel("选中详情 · 未选择模块")
        self.detail_title.setObjectName("SectionTitle")
        self.detail_title.setWordWrap(True)
        self.detail_title.setAccessibleName("当前选中模块")
        layout.addWidget(self.detail_title)
        self.detail_text = muted("勾选用于批操作；当前选中行用于编辑与识别测试。")
        self.detail_text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        layout.addWidget(self.detail_text)
        detail_commands = FlowLayout()
        detail_edit = standard_button("编辑模块", self._edit)
        references = standard_button("查看引用", self._show_references)
        add = standard_button("加入脚本", self._batch_add)
        delete = standard_button("删除模块", self._delete)
        delete.setObjectName("Danger")
        for button in (detail_edit, references, add, delete):
            detail_commands.addWidget(button)
        self.detail_buttons = (detail_edit, references, add, delete)
        layout.addLayout(detail_commands)
        layout.addWidget(muted("识别测试不执行动作。区域、阈值、修改时间可横滚查看；刷新仅重放内存列表。"))
        self._row_controls = (edit, test, detail_edit, references, add, delete, *row_actions)
        self.scroll = scroll_page(self.body)
        self.scroll.setAccessibleName("模块管理正文")
        self.scroll.viewport().installEventFilter(self)
        outer.addWidget(self.scroll)
        self.tabs.currentChanged.connect(self._show_section)
        self.tabs.currentChanged.connect(self._sync_bulk_controls)
        self.context.modulesChanged.connect(self._reload)
        self.model.dataChanged.connect(self._module_data_changed)

        for view in (self.recognition_view, self.action_view):
            view.selectionModel().currentChanged.connect(self._sync_selection)
        self.tables.currentChanged.connect(self._sync_selection)
        self.model.modelReset.connect(self._sync_selection)
        self._sync_selection()
        self._sync_bulk_controls()

    def _sync_selection(self, *_args) -> None:
        key = self._current_key()
        obj = self.context.module_objects.get(key)
        for control in self._row_controls:
            control.setEnabled(obj is not None)
        self.detail_title.setText(f"选中详情 · {obj.get('name') or key}" if obj is not None
                                  else "选中详情 · 未选择模块")
        self.detail_text.setText(
            f"键：{key} · 勾选用于批操作；当前选中行用于编辑与识别测试。" if obj is not None
            else "请选择一行查看详情；勾选只用于启用、禁用批操作。")
        count = self._view_for().model().rowCount()
        self.empty_state.setText("没有匹配的模块，请调整筛选或新建模块。" if not count else "")
        self.empty_state.setVisible(not count)

    def _show_section(self, index: int) -> None:
        self.filters.setCurrentIndex(index)
        self.tables.setCurrentIndex(index)

    def _set_filter_text(self, text: str) -> None:
        self.recognition_proxy.set_text(text)
        self.action_proxy.set_text(text)
        self._sync_bulk_controls()
        self._invalidate_column_sizes()
        self._sync_selection()

    def _set_filter_recognition(self) -> None:
        mode = str(self.recognition_mode_combo.currentData() or "")
        self.recognition_proxy.set_recognize(mode)
        self._invalidate_column_sizes()
        self._sync_selection()

    def _set_filter_action_type(self) -> None:
        self.action_proxy.set_category(str(self.action_type_combo.currentData() or ""))
        self._sync_bulk_controls()
        self._invalidate_column_sizes()
        self._sync_selection()

    def _build_module_view(self, proxy: ModuleFilterProxy, title: str) -> QTableView:
        view = QTableView()
        view.setAccessibleName(title)
        view.setModel(proxy)
        header = view.horizontalHeader()
        header.setSortIndicator(MODULE_TIME_COLUMN, Qt.DescendingOrder)
        view.setSortingEnabled(True)
        view.setSelectionBehavior(QTableView.SelectRows)
        view.setSelectionMode(QTableView.SingleSelection)
        view.setAlternatingRowColors(True)
        view.verticalHeader().setVisible(False)
        view.verticalHeader().setDefaultSectionSize(max(23, view.fontMetrics().height() + 6))
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setMinimumSectionSize(48)
        view.setMinimumWidth(0)
        view.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        if proxy is self.action_proxy:
            header.moveSection(header.visualIndex(ModuleTableModel.CHECK_COLUMN), 0)
        else:
            view.setColumnHidden(ModuleTableModel.CHECK_COLUMN, True)
        view.setColumnWidth(REGION_COLUMN, 96)
        view.setItemDelegate(ElidedTextDelegate(view))
        view.doubleClicked.connect(lambda index, target=view: self._row_double_clicked(index, target))
        view.clicked.connect(lambda index, target=view: self._table_clicked(index, target))
        view.setContextMenuPolicy(Qt.CustomContextMenu)
        view.customContextMenuRequested.connect(
            lambda position, target=view: self._context_menu(position, target)
        )
        return view

    # ---- repository ----------------------------------------------------
    def _template_regions(self) -> None:
        dialog = TemplateRegionsDialog(self.context, self)
        if dialog.exec() != QDialog.Accepted:
            return
        dialog.apply()
        self.banner.show_message("模板搜索区域已保存。", "success", 5000)

    def _reload(self) -> None:
        states = []
        for view in (self.recognition_view, self.action_view):
            proxy = view.model()
            current = view.currentIndex()
            top = proxy.index(view.rowAt(0), 0)
            key = self.model.key_at(proxy.mapToSource(current).row()) if current.isValid() else ""
            top_key = self.model.key_at(proxy.mapToSource(top).row()) if top.isValid() else ""
            states.append((view, key, top_key, view.visualRect(top).top() if top.isValid() else 0,
                           view.verticalScrollBar().value(), view.horizontalScrollBar().value()))
        self.model.set_objects(self.context.module_objects)
        self._invalidate_column_sizes()
        rows = {self.model.key_at(row): row for row in range(self.model.rowCount())}
        for view, key, top_key, offset, vertical, horizontal in states:
            proxy = view.model()
            selection = view.selectionModel()
            selection.clear()
            index = proxy.mapFromSource(self.model.index(rows[key], 0)) if key in rows else QModelIndex()
            selection.setCurrentIndex(index, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
            top = proxy.mapFromSource(self.model.index(rows[top_key], 0)) if top_key in rows else QModelIndex()
            if top.isValid():
                view.scrollTo(top, QTableView.PositionAtTop)
                if view.verticalScrollMode() == QTableView.ScrollPerPixel:
                    bar = view.verticalScrollBar()
                    bar.setValue(bar.value() - offset)
            else:
                view.verticalScrollBar().setValue(vertical)
            view.horizontalScrollBar().setValue(horizontal)
        self._sync_bulk_controls()
        self._sync_selection()

    def _visible_action_keys(self) -> set[str]:
        return {self.model.key_at(self.action_proxy.mapToSource(self.action_proxy.index(row, 0)).row())
                for row in range(self.action_proxy.rowCount())}

    def _sync_bulk_controls(self) -> None:
        self.bulk_controls.setVisible(self.tabs.currentIndex() == 1)
        visible = self._visible_action_keys()
        checked = self.model.checked_keys() & visible
        self.model.set_checked_keys(checked)
        self.checked_count.setText(f"已勾选 {len(checked)} 项")
        state = Qt.Checked if visible and checked == visible else Qt.PartiallyChecked if checked else Qt.Unchecked
        self.select_all_checkbox.setCheckState(state)
        self.select_all_checkbox.setEnabled(bool(visible))
        self.enable_selected_button.setEnabled(bool(checked))
        self.disable_selected_button.setEnabled(bool(checked))

    def _select_all_actions(self) -> None:
        self.model.set_checked_keys(self._visible_action_keys() if self.select_all_checkbox.isChecked() else set())

    def _set_selected_enabled(self, enabled: bool) -> None:
        previous = self.context.module_objects
        updated = dict(previous)
        for key in self.model.checked_keys() & self._visible_action_keys():
            obj = previous[key]
            if bool(obj.get('enabled', True)) != enabled:
                updated[key] = {**obj, 'enabled': enabled}
        if updated == previous:
            return
        self.context.module_objects = updated
        try:
            self.context.save_modules()
        except OSError as exc:
            self.context.module_objects = previous
            self._reload()
            self.banner.show_message(f"模块保存失败：{exc}", "error", 5000)
            return
        self.banner.show_message("已启用所选模块。" if enabled else "已禁用所选模块。", "success", 5000)

    def _module_data_changed(self, _top, _bottom, roles) -> None:
        self._sync_bulk_controls()
        if roles != [Qt.CheckStateRole]:
            self._invalidate_column_sizes()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._reflow_console()
        self._resize_columns()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._reflow_console()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize:
            self._reflow_console()
        return super().eventFilter(watched, event)

    def _reflow_console(self) -> None:
        margin = 24 if self.width() >= 1000 else 12 if self.width() < 640 else 16
        self.body_layout.setContentsMargins(margin, 12, margin, 12)
        margins = self.body_layout.contentsMargins()
        width = self.scroll.viewport().width() - margins.left() - margins.right()
        self.header._reflow(width)
        self.tab_commands._reflow(width)
        self.test_commands._reflow(width)
        required = (max(120, self.search_edit.minimumSizeHint().width(), self.search_edit.minimumWidth())
                    + max(self.filters.sizeHint().width(), self.filters.minimumWidth())
                    + self.filter_row.spacing())
        self.filter_row.setDirection(QBoxLayout.LeftToRight if width >= required else QBoxLayout.TopToBottom)
        # At minimum size the table stays first; bulk commands remain below it in the same scroll body.
        compact = self.width() < 640
        if self._compact_layout != compact:
            self._compact_layout = compact
            self.body_layout.insertWidget(5 if compact else 3, self.test_commands)
            controls = [self.refresh_button, self.create_button, self.tabs, self.edit_button,
                        self.more_button, self.search_edit, self.recognition_mode_combo, self.action_type_combo]
            batch = [self.select_all_checkbox, self.enable_selected_button,
                     self.disable_selected_button, self.test_button]
            tables = [self.recognition_view, self.action_view]
            controls.extend(tables + batch if compact else batch + tables)
            controls.extend(self.detail_buttons)
            for previous, following in zip(controls, controls[1:]):
                self.setTabOrder(previous, following)
        wide = self.width() >= 1000
        if self._columns_wide != wide:
            self._columns_wide = wide
            order = (8, 0, 1, 2, 3, 4, 5, 6, 7) if wide else (8, 0, 1, 2, 5, 6, 3, 4, 7)
            for view in (self.recognition_view, self.action_view):
                header = view.horizontalHeader()
                for visual, column in enumerate(order):
                    current = header.visualIndex(column)
                    if current != visual:
                        header.moveSection(current, visual)
                header.setSectionResizeMode(0, QHeaderView.Stretch if wide else QHeaderView.Fixed)
                if not wide:
                    view.setColumnWidth(0, 240)
            for button in self.detail_buttons:
                button.setVisible(wide)
        self.tables.setMinimumHeight(100 if compact else 140)

    def _invalidate_column_sizes(self, *_args) -> None:
        self._column_sizes_dirty = True
        self._resize_columns()

    def _resize_columns(self) -> None:
        if not self._column_sizes_dirty or not self.isVisible():
            return
        self._column_sizes_dirty = False
        # The action table can show a long recognition binding in the region column.
        for view in (self.recognition_view, self.action_view):
            for column in range(1, self.model.columnCount()):
                if column != REGION_COLUMN:
                    view.resizeColumnToContents(column)

    def _view_for(self, view: QTableView | None = None) -> QTableView:
        return view or self.tables.currentWidget()

    def _source_row(self, view: QTableView | None = None) -> int:
        view = self._view_for(view)
        index = view.currentIndex()
        if not index.isValid():
            return -1
        proxy = view.model()
        return proxy.mapToSource(index).row()

    def _current_key(self, view: QTableView | None = None) -> str:
        row = self._source_row(view)
        return self.model.key_at(row) if row >= 0 else ""

    def _select_key(self, key: str) -> None:
        obj = self.context.module_objects.get(key)
        if obj is None:
            return
        self.tabs.setCurrentIndex(0 if obj.get('module_kind') == 'recognition' else 1)
        for row in range(self.model.rowCount()):
            if self.model.key_at(row) == key:
                source = self.model.index(row, 0)
                view = self._view_for()
                proxy = view.model()
                index = proxy.mapFromSource(source)
                if not index.isValid():
                    search = self.search_edit.text()
                    self.search_edit.clear()
                    index = proxy.mapFromSource(source)
                    if not index.isValid():
                        self.filters.currentWidget().setCurrentIndex(0)
                        self.search_edit.setText(search)
                        index = proxy.mapFromSource(source)
                        if not index.isValid():
                            self.search_edit.clear()
                            index = proxy.mapFromSource(source)
                if index.isValid():
                    view.setCurrentIndex(index)
                    view.scrollTo(index)
                return

    def open_key(self, key: str) -> bool:
        """Public entry used by the --edit-module startup argument."""
        if key not in self.context.module_objects:
            return False
        self._select_key(key)
        return self._edit_object(key)

    def _edit(self, view: QTableView | None = None) -> None:
        key = self._current_key(view)
        if not key:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        self._edit_object(key)

    def _edit_object(self, key: str) -> bool:
        obj = self.context.module_objects.get(key)
        if obj is None:
            return False
        dialog = ModuleEditorDialog(self, obj, modules=self.context.module_objects, key=key,
                                    context=self.context,
                                    on_modules_changed=self.context.save_edited_modules)
        if dialog.exec() != QDialog.Accepted:
            return False
        view = self._view_for()
        scroll = view.verticalScrollBar().value()
        self.context.module_objects[key] = dialog.value()
        self.context.save_modules()
        self._select_key(key)
        active = self._view_for()
        if active is view and active.currentIndex().isValid():
            active.verticalScrollBar().setValue(scroll)
            active.scrollTo(active.currentIndex())
        active.setFocus(Qt.OtherFocusReason)
        self.banner.show_message("模块已保存。", "success", 5000)
        return True

    def _image_inventory(self) -> None:
        ImageInventoryDialog(self, self).exec()

    @staticmethod
    def _blank_template() -> dict:
        return module_schema.new_recognition_module(name="新识别模块")

    def _create(self) -> None:
        key = _new_key()
        kind, ok = QInputDialog.getItem(
            self, "新建模块", "模块类型", ["识别模块", "动作模块"], 0, False
        )
        if not ok:
            return
        template = (self._blank_template() if kind == "识别模块"
                    else module_schema.new_action_module(name="新动作模块"))
        dialog = ModuleEditorDialog(self, template, modules=self.context.module_objects,
                                    context=self.context,
                                    on_modules_changed=self.context.save_edited_modules)
        if dialog.exec() != QDialog.Accepted:
            return
        self.context.module_objects[key] = dialog.value()
        self.context.save_modules()
        self._select_key(key)
        self.banner.show_message("模块已创建。", "success", 5000)

    def _duplicate(self) -> None:
        key = self._current_key()
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        clone = copy.deepcopy(obj)
        clone["name"] = str(obj.get("name") or "模块") + " 副本"
        new_key = _new_key()
        self.context.module_objects[new_key] = clone
        self.context.save_modules()
        self._select_key(new_key)
        self.banner.show_message("已复制模块。", "success", 5000)

    def _toggle(self, view: QTableView | None = None) -> None:
        key = self._current_key(view)
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        obj["enabled"] = not bool(obj.get("enabled", True))
        self.context.save_modules()
        self._select_key(key)
        self.banner.show_message("已启用模块。" if obj["enabled"] else "已停用模块。", "success", 5000)

    def _row_double_clicked(self, index, view: QTableView | None = None) -> None:
        if index.column() == ModuleTableModel.CHECK_COLUMN:
            return
        view = self._view_for(view)
        if index.column() == ModuleTableModel.HEADERS.index("状态"):
            self._toggle(view)
        else:
            self._edit(view)

    def _delete(self) -> None:
        if self._delete_confirmation is not None:
            return
        key = self._current_key()
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        def finished(confirmed):
            self._delete_confirmation = None
            if not confirmed:
                return
            if self.context.module_objects.get(key) is not obj:
                self.banner.show_message("模块已变化，请重新选择后删除。", "warning", 5000)
                return
            self._removed = (key, copy.deepcopy(obj), list(self.context.module_objects).index(key))
            self.context.module_objects.pop(key)
            self.context.save_modules()
            self.undo_action.setEnabled(True)
            self.banner.show_message("模块已删除，可撤销。", "success", 5000)

        self._delete_confirmation = open_delete_confirmation(
            self, "删除模块",
            f"确定删除模块「{obj.get('name') or key}」？可用“撤销移除”恢复。",
            on_finished=finished,
        )

    def _undo_remove(self) -> None:
        if self._removed is None:
            return
        key, obj, position = self._removed
        if key in self.context.module_objects:
            self.banner.show_message("同名模块已存在，无法撤销。", "warning", 5000)
            return
        items = list(self.context.module_objects.items())
        items.insert(min(position, len(items)), (key, obj))
        self.context.module_objects.clear()
        self.context.module_objects.update(items)
        self._removed = None
        self.undo_action.setEnabled(False)
        self.context.save_modules()
        self._select_key(key)
        self.banner.show_message("已恢复模块。", "success", 5000)

    # ---- script batches -------------------------------------------------
    def _script_files(self) -> list[Path]:
        return module_library.configured_script_files(self.context.settings)

    def _pick_scripts(self, title: str, *,
                      usage_counts: dict[Path, int] | None = None) -> list[Path] | None:
        scripts = self._script_files()
        if not scripts:
            self.banner.show_message("没有找到可用脚本，请先配置脚本目录或新建脚本。", "warning", 5000)
            return None
        dialog = ScriptPickDialog(scripts, title, self,
                                  settings=self.context.settings,
                                  usage_counts=usage_counts)
        if dialog.exec() != QDialog.Accepted:
            return None
        selected = dialog.selected()
        if not selected:
            self.banner.show_message("未勾选任何脚本。", "warning", 5000)
            return None
        return selected

    def _batch_add(self) -> None:
        if self.context.reject_script_reference_commit():
            return
        key = self._current_key()
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        paths = self._pick_scripts(f"把「{obj.get('name') or key}」加入脚本")
        if paths is None or self.context.reject_script_reference_commit():
            return
        self.context._invalidate_library_refresh()
        category = str(obj.get("category") or "switch")
        added, skipped, errors = module_library.prepend_module_to_scripts(key, category, paths)
        self.context.refresh_library()
        detail = f"已插入 {added} 个脚本"
        if skipped:
            detail += f"，跳过 {len(skipped)} 个全局脚本"
        if errors:
            detail += f"；失败 {len(errors)} 个：{_error_summary(errors)}"
        self.banner.show_message(detail, "success" if added else "warning", 5000)

    def _batch_remove(self) -> None:
        if self.context.reject_script_reference_commit():
            return
        key = self._current_key()
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        counts = module_library.module_usage_counts(key, self._script_files())
        paths = self._pick_scripts(
            f"从脚本移除「{obj.get('name') or key}」", usage_counts=counts)
        if paths is None or self.context.reject_script_reference_commit():
            return
        self.context._invalidate_library_refresh()
        removed, untouched, errors = module_library.remove_module_from_scripts(key, paths)
        self.context.refresh_library()
        detail = f"已从 {removed} 个脚本移除"
        if untouched:
            detail += f"，{len(untouched)} 个脚本未引用"
        if errors:
            detail += f"；失败 {len(errors)} 个：{_error_summary(errors)}"
        self.banner.show_message(detail, "success" if removed else "warning", 5000)

    def _show_references(self) -> None:
        key = self._current_key()
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        references = module_library.find_module_references(key, self._script_files())
        if not references:
            self.banner.show_message("该模块当前没有被脚本行引用。", "info", 5000)
            return
        dialog = ModuleReferencesDialog(
            references, str(obj.get("name") or key), self, context=self.context,
            open_callback=lambda path, action_id: self.openScriptRequested.emit(path, action_id or ""),
        )
        dialog.exec()
        if dialog.changed:
            self.context.refresh_library()
            self.banner.show_message("引用已删除。", "success", 5000)

    # ---- recognition test ------------------------------------------------
    # ---- context menu ---------------------------------------------------
    def _context_menu(self, position, view: QTableView | None = None) -> None:
        view = self._view_for(view)
        index = view.indexAt(position)
        if not index.isValid():
            return
        view.setCurrentIndex(index)
        key = self._current_key(view)
        obj = self.context.module_objects.get(key)
        if obj is None:
            return
        menu = QMenu(self)
        menu.addAction("识别测试", self._test)
        menu.addAction("复制", self._duplicate)
        menu.exec(view.viewport().mapToGlobal(position))

    def _move_category(self, key: str, target: str) -> None:
        obj = self.context.module_objects.get(key)
        if obj is None or str(obj.get("category") or "switch") == target:
            return
        if obj.get('module_kind') == 'recognition' and target != 'recognition' and any(
                module.get('recognition_key') == key for module in self.context.module_objects.values()):
            self.banner.show_message('此识别模块仍被动作模块引用，请先解除引用。', 'error', 6000)
            return
        draft = moved_category(obj, key, target)
        dialog = ModuleEditorDialog(self, draft, modules=self.context.module_objects, key=key,
                                    context=self.context,
                                    on_modules_changed=self.context.save_edited_modules)
        if dialog.exec() == QDialog.Accepted:
            self.context.module_objects[key] = dialog.value()
            self.context.save_modules()
            self._select_key(key)

    def _move_global(self, key: str, target: str, copy_object: bool) -> None:
        obj = self.context.module_objects.get(key)
        if obj is None:
            return
        changed = duplicated_global(obj, key, target)
        if not copy_object:
            self.context.module_objects[key] = changed
            new_key = key
        else:
            new_key = _new_key()
            self.context.module_objects[new_key] = changed
        self.context.save_modules()
        self._select_key(new_key)
        label = "脚本全局" if target == "script_global" else "工作流全局"
        self.banner.show_message(
            f"已{'复制' if copy_object else '移动'}为{label}。", "success", 5000)

    def _test(self, view: QTableView | None = None) -> None:
        key = self._current_key(view) if view else self._current_key()
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("请先选择一个模块。", "warning", 5000)
            return
        try:
            if obj.get('module_kind') == 'action':
                if not start_module_action_test(self, self.context, obj, self.context.module_objects, key=key,
                        on_result=lambda result, error: self._show_test_result(key, result, error),
                        on_cancel=lambda: self.banner.show_message('模块测试已停止', 'info', 5000)):
                    self.banner.show_message('正在运行、录制或测试，请先停止。', 'warning', 5000)
                return
            if self.context.playback.running or self.context.recording.running:
                self.banner.show_message('正在运行或录制，请先停止。', 'warning', 5000)
                return
            target = module_schema.resolve_recognition(obj, self.context.module_objects)
        except Exception as exc:  # noqa: BLE001 - surface probe failures in the page
            self._show_test_result(key, None, exc)
            return
        if target is None:
            self.banner.show_message("此模块没有识别条件；识别测试不执行动作。", "info", 5000)
            return
        def finished(result, error):
            if self.context.module_objects.get(key) is obj:
                self._show_test_result(key, result, error)
        if not start_recognition_test(
                self, target, finished,
                lambda: self.banner.show_message("识别测试已停止", "info", 5000)):
            self.banner.show_message("上一项识别测试尚未结束", "warning", 5000)

    def _show_test_result(self, key, result, error) -> None:
        if error is not None:
            ok, text = False, str(error)
            notice, tone = f"识别失败：{text}", "error"
        else:
            ok, text = result
            notice, tone = (f"识别成功：{text}", "success") if ok else (f"未识别：{text}", "warning")
        self.model.set_test_result(key, ok, text)
        self.banner.show_message(notice, tone, 5000)

    def _table_clicked(self, index, view: QTableView) -> None:
        if index.column() != ModuleTableModel.HEADERS.index("测试"):
            return
        self._test(view)
