"""Internal settings fields for selecting classic mainline sweep stages."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from macroflow.services.adventure_mainline_selection import MainlineSelection


def _selection_table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(21)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    table.setFixedHeight(146)
    return table


class MainlineSelectionFields(QWidget):
    """Edit a local selection and expose the resulting level IDs."""

    def __init__(self, parent=None, *, selection: MainlineSelection | None = None):
        super().__init__(parent)
        self._selection = selection if selection is not None else MainlineSelection()
        chapters = self._selection.chapters
        self._chapter_rows = {chapter.id: row for row, chapter in enumerate(chapters)}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        limit = QHBoxLayout()
        limit.addWidget(QLabel('用卡数量'))
        limit.addWidget(QLabel('游戏 MAX'))
        limit.addStretch(1)
        layout.addLayout(limit)

        lists = QHBoxLayout()
        lists.setSpacing(5)
        self._chapters = _selection_table(['章节', '已选'])
        self._chapters.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._chapters.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self._chapters.setMinimumWidth(130)
        self._chapters.setAccessibleName('主线章节')
        lists.addWidget(self._chapters, 2)
        self._stages = _selection_table(['关卡', ''])
        self._stages.setAccessibleName('当前章节关卡')
        lists.addWidget(self._stages, 5)
        layout.addLayout(lists)
        self._summary = QLabel()
        layout.addWidget(self._summary)

        self._chapters.setRowCount(len(chapters))
        for row, chapter in enumerate(chapters):
            item = QTableWidgetItem(chapter.name)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            self._chapters.setItem(row, 0, item)
            self._chapters.setItem(row, 1, QTableWidgetItem())
            self._update_chapter(row)
        if chapters:
            self._chapters.setCurrentCell(0, 0)
            self._show_chapter(0)
        self._update_summary()
        self._chapters.currentCellChanged.connect(lambda row, *_: self._show_chapter(row))
        self._chapters.itemChanged.connect(self._chapter_changed)
        self._stages.itemChanged.connect(self._stage_changed)

    def selected_level_ids(self) -> tuple[int, ...]:
        return self._selection.selected_level_ids()

    def _show_chapter(self, row: int) -> None:
        chapters = self._selection.chapters
        chapter = chapters[row] if 0 <= row < len(chapters) else None
        with QSignalBlocker(self._stages):
            self._stages.clearContents()
            self._stages.horizontalHeaderItem(0).setText(f'{chapter.name}关卡' if chapter else '关卡')
            stages = chapter.stages if chapter else ()
            rows = (len(stages) + 1) // 2
            self._stages.setRowCount(rows)
            for index, stage in enumerate(stages):
                column, stage_row = divmod(index, rows)
                item = QTableWidgetItem(stage.name)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                item.setData(Qt.UserRole, (chapter.id, stage.id))
                selected = self._selection.is_stage_selected(chapter.id, stage.id)
                item.setCheckState(Qt.Checked if selected else Qt.Unchecked)
                self._stages.setItem(stage_row, column, item)

    def _update_chapter(self, row: int) -> None:
        chapter = self._selection.chapters[row]
        selected, total = self._selection.chapter_count(chapter.id)
        state = Qt.Unchecked if not selected else Qt.Checked if selected == total else Qt.PartiallyChecked
        with QSignalBlocker(self._chapters):
            self._chapters.item(row, 0).setCheckState(state)
            self._chapters.item(row, 1).setText(f'{selected}/{total}')

    def _update_summary(self) -> None:
        counts = [self._selection.chapter_count(chapter.id)[0] for chapter in self._selection.chapters]
        self._summary.setText(f'已选 {sum(count > 0 for count in counts)} 章 · {sum(counts)} 关')

    def _chapter_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.row()
        chapter = self._selection.chapters[row]
        self._selection.set_chapter(chapter.id, item.checkState() != Qt.Unchecked)
        self._update_chapter(row)
        if row == self._chapters.currentRow():
            self._show_chapter(row)
        self._update_summary()

    def _stage_changed(self, item: QTableWidgetItem) -> None:
        chapter_id, level_id = item.data(Qt.UserRole)
        self._selection.set_stage(chapter_id, level_id, item.checkState() == Qt.Checked)
        self._update_chapter(self._chapter_rows[chapter_id])
        self._update_summary()
