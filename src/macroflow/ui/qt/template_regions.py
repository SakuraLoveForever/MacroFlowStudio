"""Template search-region manager shared by the module page and action editors."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .action_editor import RegionEdit
from .widgets.dialog import fit_dialog


class TemplateRegionsDialog(QDialog):
    """Review and edit the search region registered for every template image."""

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.setWindowTitle("模板区域管理")
        self.resize(760, 480)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("每张模板图片对应一个搜索区域；框选后保存即写入模块仓库。"))
        self.rows: list[tuple[str, RegionEdit]] = []
        table = QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["模板", "模块名称", "搜索区域"])
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 160)
        table.setColumnWidth(1, 130)
        table.verticalHeader().setDefaultSectionSize(42)
        table.verticalHeader().setVisible(False)
        for key, obj in context.module_objects.items():
            if obj.get("module_kind") != "recognition" or obj.get("recognize") != "image":
                continue
            template = str(obj.get("template") or "").strip()
            if not template:
                continue
            row = table.rowCount()
            table.insertRow(row)
            table.setItem(row, 0, QTableWidgetItem(template))
            table.setItem(row, 1, QTableWidgetItem(str(obj.get("name") or key)))
            editor = RegionEdit(obj.get("region") or [])
            table.setCellWidget(row, 2, editor)
            self.rows.append((key, editor))
        layout.addWidget(table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        fit_dialog(self, width=720, height=480)

    def apply(self) -> None:
        for key, editor in self.rows:
            region = editor.value()
            if region:
                self.context.module_objects[key]["region"] = region
        self.context.save_modules()
