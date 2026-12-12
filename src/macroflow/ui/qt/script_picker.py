"""Cascading script choices for the Studio toolbar and open dialog."""
from collections import Counter
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from macroflow.core import storage
from macroflow.services.library import SCRIPT_TYPE_LABELS, script_type_for_picker
from macroflow.execution.ssjj_room_catalog import room_entries
from .widgets import ghost_button, primary_button, standard_button
from .widgets.dialog import fit_dialog


MAINLINE_TYPE = "mainline"
CHAPTER_KEYWORDS = ("工业", "城市", "玛雅", "沙漠", "海岛", "地狱", "霓虹", "村庄", 
                    "教堂", "古堡", "采石场", "新纪")
OTHER_CHAPTER = "其它"
_NAME_PREFIXES = ("主线", "扫荡")


def script_chapter(name: str) -> str:
    """主线脚本按名字里的关卡字头分章：先去掉「主线/扫荡」前缀，再按关键词命中。"""
    text = str(name or "").strip()
    trimmed = True
    while trimmed:
        trimmed = False
        for prefix in _NAME_PREFIXES:
            if text.startswith(prefix):
                text = text[len(prefix):]
                trimmed = True
    for chapter in CHAPTER_KEYWORDS:
        if chapter in text:
            return chapter
    return OTHER_CHAPTER


def chapter_choices(library, script_type) -> list[str]:
    """该类型下实际出现的章节，按关键词顺序排列，最后补「其它」。"""
    seen = {script_chapter(item.name) for item in library
            if item.kind == "script" and (not script_type or item.category == script_type)}
    ordered = [chapter for chapter in CHAPTER_KEYWORDS if chapter in seen]
    if OTHER_CHAPTER in seen:
        ordered.append(OTHER_CHAPTER)
    return ordered


def script_choices(library, script_type, active=None, active_type="", chapter=""):
    entries = {item.path: (item.name, item.category) for item in library
               if item.kind == "script" and item.path.suffix.lower() != '.lua'}
    if active is not None:
        path, script = active.path, active.script
        name = path.stem if path is not None and path.suffix.lower() in storage.SCRIPT_SOURCE_SUFFIXES else script.name
        if path is None or path.suffix.lower() != '.lua':
            entries[path] = name, active_type
    selected = [(path, name) for path, (name, category) in entries.items()
                if (not script_type or category == script_type)
                and (not chapter or script_chapter(name) == chapter)]
    counts = Counter(name for _, name in selected)
    labels = []
    for path, name in selected:
        caption = name
        if counts[name] > 1:
            caption += f" · {storage.display_path(path.parent)}" if path is not None else " · 草稿"
        labels.append((path, caption))
    counts = Counter(label for _, label in labels)
    return [(path, f"{label} · {path.name}" if counts[label] > 1 and path is not None else label)
            for path, label in labels]


def active_script_type(library, active, settings=None):
    if active is None:
        return ""
    path, script = active.path, active.script
    typed = script.settings.get("script_type")
    if storage.is_python_logic_script(script, path):
        typed = script.actions[0].get("dependencies", {}).get("script_type")
    category = next((item.category for item in library if item.kind == "script" and item.path == path), "")
    return category or script_type_for_picker(path, name=script.name, category=script.settings.get("category", ""),
                                              script_type=typed, settings=settings)


def script_type_combo(*, include_all):
    combo = QComboBox()
    combo.setAccessibleName("脚本类型")
    combo.setProperty("_layout_managed", True)
    combo.setMinimumWidth(96)
    if include_all:
        combo.addItem("全部", "")
    for key, label in SCRIPT_TYPE_LABELS.items():
        combo.addItem(label, key)
    return combo


def script_combo():
    combo = QComboBox()
    combo.setProperty("_layout_managed", True)
    combo.setMinimumWidth(90)
    combo.setAccessibleName("选择脚本")
    return combo


def refresh_script_combo(combo, choices, selected):
    previous = combo.blockSignals(True)
    try:
        combo.clear()
        combo.addItems([label for _, label in choices])
        combo.setPlaceholderText("请选择脚本" if choices else "此类型没有脚本")
        combo.setCurrentIndex(selected)
    finally:
        combo.blockSignals(previous)
    # 下拉列表按最长名字撑开，别让「工业1跑图」被截成「工业1...」。
    labels = [label for _, label in choices]
    try:
        view = combo.view()
        view.setTextElideMode(Qt.TextElideMode.ElideNone)
        metrics = combo.fontMetrics()
        widest = max((metrics.horizontalAdvance(label) for label in labels), default=0)
        needed = widest + 56        # 留出内边距和滚动条
        view.setMinimumWidth(min(max(needed, 180), 560))
        # 闭合状态只给有限宽度：名字靠 tooltip 补全，控件本身不许把工具条挤换行。
        combo.setMinimumWidth(min(max(widest, 96), 132))
    except (AttributeError, TypeError, ValueError):
        pass  # 测试用的假控件没有字体度量，跳过宽度自适应


def _labeled(label_text, control):
    layout = QVBoxLayout()
    layout.setSpacing(4)
    label = QLabel(label_text)
    label.setBuddy(control)
    layout.addWidget(label)
    layout.addWidget(control)
    return layout


class OpenScriptDialog(QDialog):
    def __init__(self, library, script_type="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("打开脚本")
        self._library = library
        self.selected_path = None
        layout = QVBoxLayout(self)
        self.type_combo = script_type_combo(include_all=True)
        self.type_combo.setCurrentIndex(max(0, self.type_combo.findData(script_type)))
        self.chapter_combo = QComboBox()
        self.chapter_combo.setProperty("_layout_managed", True)
        self.chapter_combo.setMinimumWidth(116)
        self.chapter_combo.setAccessibleName("脚本章节")
        self.scripts = script_combo()
        row = QHBoxLayout()
        row.addLayout(_labeled("类型", self.type_combo))
        self.chapter_layout = _labeled("章节", self.chapter_combo)
        row.addLayout(self.chapter_layout)
        row.addLayout(_labeled("脚本", self.scripts), 1)
        layout.addLayout(row)
        buttons = QHBoxLayout()
        browse = standard_button("浏览文件…", self._browse)
        browse.setAutoDefault(False)
        buttons.addWidget(browse)
        buttons.addStretch(1)
        cancel = ghost_button("取消", self.reject)
        cancel.setAutoDefault(False)
        buttons.addWidget(cancel)
        self.open_button = primary_button("打开", self.accept)
        self.open_button.setDefault(True)
        buttons.addWidget(self.open_button)
        layout.addLayout(buttons)
        self.type_combo.currentIndexChanged.connect(self._type_changed)
        self.chapter_combo.currentIndexChanged.connect(self._refilter)
        self._type_changed()
        # 主线多一个「章节」下拉，480 会把脚本下拉挤窄，统一放到 560。
        fit_dialog(self, width=560)

    def _type_changed(self, _index: int = -1):
        script_type = str(self.type_combo.currentData() or "")
        mainline = script_type == MAINLINE_TYPE
        for index in range(self.chapter_layout.count()):
            widget = self.chapter_layout.itemAt(index).widget()
            if widget is not None:
                widget.setVisible(mainline)
        if mainline:
            previous = self.chapter_combo.currentText() if self.chapter_combo.count() else ""
            blocked = self.chapter_combo.blockSignals(True)
            try:
                self.chapter_combo.clear()
                self.chapter_combo.addItem("全部章节", "")
                for chapter in chapter_choices(self._library, script_type):
                    self.chapter_combo.addItem(chapter, chapter)
                target = self.chapter_combo.findText(previous)
                self.chapter_combo.setCurrentIndex(max(0, target))
            finally:
                self.chapter_combo.blockSignals(blocked)
        self._refilter()

    def _refilter(self, _index: int = -1):
        script_type = self.type_combo.currentData()
        chapter = str(self.chapter_combo.currentData() or "") if script_type == MAINLINE_TYPE else ""
        self.choices = script_choices(self._library, script_type, chapter=chapter)
        refresh_script_combo(self.scripts, self.choices, 0 if self.choices else -1)
        self.open_button.setEnabled(bool(self.choices))

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "打开脚本", str(storage.SCRIPTS_DIR), "脚本 (*.json *.py *.txt)")
        if path:
            self.selected_path = path
            super().accept()

    def accept(self):
        index = self.scripts.currentIndex()
        if 0 <= index < len(self.choices):
            self.selected_path = self.choices[index][0]
            super().accept()


class NewScriptDialog(QDialog):
    def __init__(self, script_type="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建脚本")
        layout = QVBoxLayout(self)
        self.type_combo = script_type_combo(include_all=False)
        index = self.type_combo.findData(script_type)
        self.type_combo.setCurrentIndex(index if index >= 0 else self.type_combo.findData("level"))
        selection = QHBoxLayout()
        label = QLabel("类型")
        label.setFixedWidth(48)
        label.setBuddy(self.type_combo)
        selection.addWidget(label)
        selection.addWidget(self.type_combo, 1)
        layout.addLayout(selection)
        self.content_combo = QComboBox()
        self.content_combo.addItem('空白脚本', 'blank')
        self.content_combo.addItem('自动跑图', 'autoroute')
        content = QHBoxLayout()
        content_label = QLabel('内容')
        content_label.setFixedWidth(48)
        content_label.setBuddy(self.content_combo)
        content.addWidget(content_label)
        content.addWidget(self.content_combo, 1)
        layout.addLayout(content)
        self._stage_row = QWidget()
        stage = QHBoxLayout(self._stage_row)
        stage.setContentsMargins(0, 0, 0, 0)
        stage_label = QLabel('关卡')
        stage_label.setFixedWidth(48)
        self.stage_combo = QComboBox()
        self.stage_combo.setAccessibleName('自动跑图关卡')
        self.stage_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.stage_combo.setMinimumContentsLength(20)
        for entry in room_entries('adventure'):
            if entry.transport == 'rpg':
                self.stage_combo.addItem(f'{entry.group_label} / {entry.choice_label}', entry.key)
        stage_label.setBuddy(self.stage_combo)
        stage.addWidget(stage_label)
        stage.addWidget(self.stage_combo, 1)
        layout.addWidget(self._stage_row)
        self.content_combo.currentIndexChanged.connect(self._content_changed)
        self._stage_row.hide()
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = ghost_button("取消", self.reject)
        cancel.setAutoDefault(False)
        buttons.addWidget(cancel)
        create = primary_button("新建", self.accept)
        create.setDefault(True)
        buttons.addWidget(create)
        layout.addLayout(buttons)
        fit_dialog(self, width=420, height=178)

    def _content_changed(self, *_args):
        automatic = self.content_kind == 'autoroute'
        self._stage_row.setVisible(automatic)
        self.resize(420, 220 if automatic else 178)

    @property
    def script_type(self):
        return self.type_combo.currentData()

    @property
    def content_kind(self):
        return self.content_combo.currentData()

    @property
    def autoroute_mode(self):
        return self.stage_combo.currentData()
