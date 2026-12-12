"""Settings dialog generated from a local plugin's declarative schema.

plugin.json 里的 "settings" 决定这里长什么样：每个 group 一张卡片，布尔项是勾选框 + 说明，
数值/分辨率/目录在右侧对齐。保存写回插件目录的 config.json。
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QSpinBox, QVBoxLayout,
    QWidget,
)

from macroflow.core.plugin_config import config_path, defaults, grouped_fields, load_values, save_values
from .theme import SPACE
from .widgets import ghost_button, primary_button
from .widgets.common import Card, muted
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_scroll


# 常见玩家分辨率；其他尺寸用「用当前窗口」自动补一条。
SIZE_PRESETS = (
    (1024, 768), (1280, 720), (1366, 768), (1600, 900), (1920, 1080), (2560, 1440),
)
LABEL_WIDTH = 96


def size_label(size) -> str:
    return f'{int(size[0])} × {int(size[1])}'


def _spin(minimum, maximum, value, *, step=1, width=104):
    spin = QSpinBox()
    spin.setRange(int(minimum), int(maximum))
    spin.setSingleStep(int(step) or 1)
    spin.setValue(int(value))
    spin.setAlignment(Qt.AlignRight)
    spin.setFixedSize(width, 32)
    spin.setProperty('_layout_managed', True)
    return spin


def _size_combo(value=None):
    """常用分辨率下拉；配置里的非预设值自动补成一项，不用手抄数字。"""
    combo = QComboBox()
    combo.setFixedHeight(32)
    combo.setMinimumWidth(150)
    for width, height in SIZE_PRESETS:
        combo.addItem(size_label((width, height)), (width, height))
    if value:
        select_size(combo, value)
    return combo


def select_size(combo, size):
    """Pick the matching preset, adding a custom entry for anything else."""
    width, height = int(size[0]), int(size[1])
    for index in range(combo.count()):
        data = combo.itemData(index)
        if data and int(data[0]) == width and int(data[1]) == height:
            combo.setCurrentIndex(index)
            return index
    combo.addItem(f'{width} × {height}', (width, height))
    combo.setCurrentIndex(combo.count() - 1)
    return combo.count() - 1


class PluginConfigDialog(QDialog):
    """One scrollable page of grouped cards; every control is generated from the schema."""

    def __init__(self, plugin, parent=None):
        super().__init__(parent)
        self.plugin = plugin
        self.fields = list((plugin.settings or {}).get("fields") or [])
        self.controls: dict[str, QWidget] = {}
        self.captions: dict[str, QLabel] = {}
        self.setWindowTitle((plugin.settings or {}).get("title") or plugin.name)

        layout = QVBoxLayout(self)
        description = str(getattr(plugin, "description", "") or "").strip()
        if description and description != plugin.name:
            self.subtitle_label = muted(description)
            layout.addWidget(self.subtitle_label)
        else:
            self.subtitle_label = None
        scroll, body = plugin_scroll(spacing=SPACE)
        scroll.setObjectName('DialogBody')
        layout.addWidget(scroll)
        self._build(body)

        self.note_label = muted('')
        layout.addWidget(self.note_label)
        row = QHBoxLayout()
        row.setSpacing(SPACE)
        self.reset_button = ghost_button('恢复默认', self.reset_to_defaults)
        self.save_button = primary_button('保存', self.accept)
        cancel = ghost_button('取消', self.reject)
        row.addWidget(self.reset_button)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(self.save_button)
        layout.addLayout(row)

        if plugin.has_settings:
            self.read_values(load_values(plugin.path, self.fields))
        self._apply_dependencies()
        fit_plugin_dialog(self, width=620, height=560)

    # ---- build -------------------------------------------------------
    def _build(self, body):
        if not self.fields:
            body.addWidget(muted('这个插件没有可配置项。'))
            return
        for group, fields in grouped_fields(self.fields):
            card = Card(group)
            rows = QWidget()
            column = QVBoxLayout(rows)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(12)
            for field in fields:
                column.addWidget(self._row(field))
            card.add(rows)
            body.addWidget(card)
        body.addStretch(1)

    def _caption(self, field, control):
        label = QLabel(field.get('label') or field['key'])
        label.setBuddy(control)
        label.setFixedWidth(LABEL_WIDTH)
        label.setWordWrap(True)
        self.captions[field['key']] = label
        return label

    def _inline_row(self, field, control):
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        line.addWidget(self._caption(field, control), 0)
        line.addWidget(control, 0)
        line.addStretch(1)
        return row

    def _row(self, field):
        key = field['key']
        kind = field.get('type')
        hint = field.get('hint') or ''
        if kind == 'bool':
            box = QCheckBox(field.get('label') or key)
            if hint:
                box.setToolTip(hint)      # 说明放悬停提示，不再占一行
            self.controls[key] = box
            return box
        if kind == 'int':
            control = _spin(field.get('min', 0), field.get('max', 600000), field.get('default', 0),
                            step=field.get('step', 1))
            control.setAccessibleName(field.get('label') or key)
            control.setToolTip(hint)
            extra = muted(field['unit']) if field.get('unit') else None
        elif kind == 'folder':
            control = QLineEdit()
            control.setPlaceholderText(hint or '留空自动查找')
            control.setFixedHeight(32)
            extra = None
        elif kind == 'choice':
            control = QComboBox()
            control.setFixedHeight(32)
            control.setMinimumWidth(150)
            for option in field.get('options') or []:
                control.addItem(option['label'], option['value'])
            control.setAccessibleName(field.get('label') or key)
            control.setToolTip(hint)
            self.controls[key] = control
            return self._inline_row(field, control)
        elif kind == 'text':
            control = QLineEdit()
            control.setPlaceholderText(hint)
            control.setFixedHeight(32)
            extra = None
        else:
            control = _size_combo(field.get('default') or (1920, 1080))
            control.setAccessibleName(field.get('label') or key)
            control.setToolTip(hint)
            extra = None
        self.controls[key] = control

        wrapper = QWidget()
        column = QVBoxLayout(wrapper)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        line = QHBoxLayout()
        line.setSpacing(8)
        line.addWidget(self._caption(field, control), 0)
        line.addWidget(control, 0)
        if kind == 'folder':
            line.addWidget(ghost_button('浏览…', lambda _checked=False, e=control, h=hint:
                                        self.pick_folder(e, h)))
            line.addWidget(ghost_button('打开', lambda _checked=False, e=control: self.open_folder(e)))
        elif kind == 'size':
            line.addWidget(ghost_button('用当前窗口', lambda _checked=False, c=control:
                                        self.capture_client_size(c)))
        if extra is not None:
            line.addWidget(extra)
        line.addStretch(1)
        column.addLayout(line)
        return wrapper

    def _apply_dependencies(self):
        """字段可以声明 enabled_by：依赖的勾选关掉时，这些控件置灰不可改。"""
        for field in self.fields:
            source_key = field.get('enabled_by')
            if not source_key:
                continue
            source = self.controls.get(source_key)
            target = self.controls.get(field['key'])
            if source is None or target is None or not hasattr(source, 'toggled'):
                continue
            target.setEnabled(source.isChecked())
            if field['key'] in self.captions:
                self.captions[field['key']].setEnabled(source.isChecked())
            source.toggled.connect(target.setEnabled)
            if field['key'] in self.captions:
                source.toggled.connect(self.captions[field['key']].setEnabled)

    # ---- helpers -----------------------------------------------------
    def pick_folder(self, edit, hint=""):
        start = edit.text().strip() or os.path.expanduser('~')
        chosen = QFileDialog.getExistingDirectory(self, '选择微端目录', start)
        if chosen:
            edit.setText(os.path.normpath(chosen))

    def open_folder(self, edit):
        path = edit.text().strip()
        if not path:
            self._note('还没有设置目录；留空时守护会自己找。')
            return
        try:
            os.startfile(path)
        except OSError as exc:
            self._note(f'打不开：{exc}')

    def capture_client_size(self, combo):
        try:
            from macroflow.execution.microclient_window_tools import MicroClientWindowTools, main_window

            window = main_window(MicroClientWindowTools().snapshot())
        except (OSError, RuntimeError) as exc:
            self._note(f'读取失败：{exc}')
            return
        if window is None:
            self._note('没找到微端窗口，先把游戏开到主界面再点。')
            return
        width, height = window.client_size
        if width <= 0 or height <= 0:
            self._note('微端窗口还没有客户区，稍后再试。')
            return
        select_size(combo, (width, height))
        self._note(f'已选择当前客户区 {width} × {height}')

    def _note(self, text):
        self.note_label.setText(text)

    # ---- values ------------------------------------------------------
    def read_values(self, values):
        for field in self.fields:
            key = field["key"]
            control = self.controls.get(key)
            if control is None:
                continue
            value = values.get(key, field.get('default'))
            kind = field.get('type')
            if kind == 'bool':
                control.setChecked(value is True)
            elif kind == 'int':
                control.setValue(int(value))
            elif kind == 'choice':
                index = control.findData(str(value))
                control.setCurrentIndex(index if index >= 0 else 0)
            elif kind in ('text', 'folder'):
                control.setText(str(value or ''))
            else:
                if isinstance(value, (list, tuple)) and len(value) >= 2:
                    select_size(control, (int(value[0]), int(value[1])))

    def values(self) -> dict:
        result = {}
        for field in self.fields:
            key = field["key"]
            control = self.controls.get(key)
            if control is None:
                continue
            kind = field.get('type')
            if kind == 'bool':
                result[key] = control.isChecked()
            elif kind == 'int':
                result[key] = control.value()
            elif kind == 'choice':
                result[key] = str(control.currentData() or field.get('default') or '')
            elif kind in ('text', 'folder'):
                result[key] = control.text().strip()
            else:
                data = control.currentData()
                result[key] = ([int(data[0]), int(data[1])] if data
                               else list(field.get('default') or (1920, 1080)))
        return result

    # ---- actions -----------------------------------------------------
    def reset_to_defaults(self):
        self.read_values(defaults(self.fields))
        self._apply_dependencies()
        self._note('已恢复默认值，点「保存」生效。')

    def accept(self):
        save_values(self.plugin.path, self.fields, self.values())
        super().accept()

    def config_path(self):
        return config_path(self.plugin.path)


def open_plugin_config(page, plugin):
    """Open the generated settings dialog for one local plugin."""
    dialog = PluginConfigDialog(plugin, page)
    try:
        if dialog.exec() and page is not None:
            page.banner.show_message(f'{plugin.name} 设置已保存。', 'success', 4000)
        elif page is not None:
            page.banner.show_message(f'{plugin.name} 设置未保存。', 'info', 3000)
    finally:
        dialog.deleteLater()
