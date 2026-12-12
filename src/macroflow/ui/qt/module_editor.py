"""Compact editors for strict recognition and action module objects."""
from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PIL import Image
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QBoxLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QScrollArea,
    QTabBar, QProgressBar,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import module_schema as schema
from macroflow.core import storage
from macroflow.core.image_match import capture_bgr
from macroflow.services.actions import action_summary, validate_action
from .action_editor import RegionEdit
from .process_names import ProcessNameField
from .module_branch_editor import ModuleBranchEditor
from .module_recognition import start_recognition_test
from .module_execution import start_module_action_test
from .screen import flash_region, hidden_app_windows, pick_region
from .theme import PALETTE, tabler_icon
from .widgets import NoticeBanner, ghost_button, standard_button
from .widgets.common import migrated_button, hbox, section_title, separator
from .widgets.numeric import numeric_field

RECOGNIZE_OPTIONS = [
    ("image", "图像识别"),
    ("text", "文字识别"),
    ("number", "数字识别"),
    ("process", "进程检测"),
]
RECOGNITION_FIELDS = {
    "recognize", "template", "region", "threshold", "expected_text", "match_mode", "process_name",
}
ACTION_FIELDS = {
    "recognition_key", "start_delay_ms", "match_interval_ms", "interval_ms", "hold_enabled", "hold_ms",
    "expected_number", "on_success_actions", "on_timeout_actions",
}


def _spin(value: Any, minimum: int, maximum: int, suffix: str = "") -> QSpinBox:
    widget = QSpinBox()
    widget.setRange(minimum, maximum)
    try:
        widget.setValue(int(value or 0))
    except (TypeError, ValueError):
        widget.setValue(minimum)
    if suffix:
        widget.setSuffix(suffix)
    return widget


class ModuleEditorDialog(QDialog):
    """Edit one strict schema object without exposing obsolete fields."""

    def __init__(self, parent: QWidget | None, obj: dict, *, modules: dict[str, dict] | None = None,
                 key: str = "",
                  context=None,
                 on_modules_changed: Callable[[dict[str, dict]], dict[str, dict] | None] | None = None) -> None:
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModal)
        self.setProperty("compact_forms", False)
        self.setProperty("compact_module_editor", False)
        self.setObjectName("ModuleEditor")
        self.setStyleSheet(f"""
            QDialog#ModuleEditor QPushButton,
            QDialog#ModuleEditor QLineEdit,
            QDialog#ModuleEditor QComboBox,
            QDialog#ModuleEditor QAbstractSpinBox {{ border-radius: 8px; }}
            QDialog#ModuleEditor QLineEdit,
            QDialog#ModuleEditor QComboBox,
            QDialog#ModuleEditor QPushButton {{ min-height: 22px; padding: 4px 8px; }}
            QFrame#ModuleEditorCard,
            QFrame#ModuleBranchPanel {{
                background: {PALETTE.surface};
                border: 1px solid {PALETTE.border};
                border-radius: 8px;
            }}
            QLabel#ModuleEditorTitle {{ font-size: 18px; font-weight: 700; }}
            QLabel#ModuleScopeHint {{ color: {PALETTE.warning}; }}
            QFrame#ModuleBranchPanel QTableView {{ border-radius: 8px; }}
            QTabBar#ModuleBranches::tab, QTabBar#ModuleRecognitionModes::tab, QTabBar#ModuleWorkspace::tab {{
                color: {PALETTE.text_2};
                background: {PALETTE.surface_alt};
                border: 1px solid {PALETTE.border};
                border-radius: 8px;
                min-width: 62px;
                min-height: 22px;
                margin-right: 6px;
                padding: 4px 8px;
            }}
            QTabBar#ModuleBranches::tab:selected, QTabBar#ModuleRecognitionModes::tab:selected, QTabBar#ModuleWorkspace::tab:selected {{
                color: {PALETTE.text}; background: {PALETTE.selection};
            }}
            QTabBar#ModuleBranches::tab:hover {{ border-color: {PALETTE.border_strong}; }}
            QTabBar#ModuleBranches::tab {{ min-width: 134px; }}
            QTabBar#ModuleRecognitionModes::tab {{ min-width: 96px; }}
            QTabBar#ModuleWorkspace::tab {{ min-width: 110px; }}
        """)
        self.on_modules_changed = on_modules_changed
        self.context = context
        self.key = key
        self.modules = modules if modules is not None else {}
        self.object = copy.deepcopy(dict(obj))
        self.original = copy.deepcopy(self.object)
        self.module_kind = str(self.object.get("module_kind") or "recognition")
        if self.module_kind not in {"recognition", "action"}:
            self.module_kind = "recognition"
        self.setWindowTitle("编辑模块" if key else "新建模块")
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(16)
        self.banner = NoticeBanner()
        self.editor_pairs = []
        self._test_busy = False
        self._test_status = '未测试'
        self.header_card = QFrame()
        self.header_card.setObjectName('ModuleEditorCard')
        header = QGridLayout(self.header_card)
        header.setContentsMargins(16, 12, 16, 14)
        header.setHorizontalSpacing(16)
        header.setVerticalSpacing(8)
        for column, caption in enumerate(('模块名称', '模块类型')):
            label = QLabel(caption)
            label.setObjectName('Muted')
            header.addWidget(label, 0, column)
        self.name_edit = QLineEdit(str(self.object.get("name") or ""))
        self.name_edit.setMinimumWidth(0)
        header.addWidget(self.name_edit, 1, 0)
        self.category_combo = QComboBox()
        self._special = self.object.get('category') == 'special'
        categories = [('recognition', '识别模块'), ('switch', '切换模块'),
                      ('workflow_global', '工作流全局'), ('script_global', '脚本全局')]
        if self._special:
            categories = [('special', '特殊模块 · 重启工作流')]
        for value, label in categories:
            self.category_combo.addItem(label, value)
        category = 'recognition' if self.module_kind == 'recognition' else self.object.get('category', 'switch')
        self.category_combo.setCurrentIndex(max(0, self.category_combo.findData(category)))
        self.category_combo.setEnabled(not self._special)
        self.enabled_check = QCheckBox('启用')
        self.enabled_check.setChecked(bool(self.object.get('enabled', True)))
        self.category_combo.setMaximumWidth(240)
        header.addWidget(self.category_combo, 1, 1)
        header.addWidget(self.enabled_check, 1, 2)
        header.setColumnStretch(0, 3)
        header.setColumnStretch(1, 1)
        root.addWidget(self.header_card)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("DialogBody")
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.recognition_body = self._build_recognition_body()
        self.action_body = self._build_action_body()
        self.special_body = QLabel('从工作流第一行重新执行；清除上一轮的局部检测和插件效果。')
        self.special_body.setWordWrap(True)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(16)
        for page in (self.recognition_body, self.action_body, self.special_body):
            body_layout.addWidget(page)
        self.scroll.setWidget(body)
        self.scroll.viewport().installEventFilter(self)
        root.addWidget(self.scroll, 1)
        notice_host = QWidget()
        notice_host.setMinimumHeight(36)
        notices = QVBoxLayout(notice_host)
        notices.setContentsMargins(0, 0, 0, 0)
        notices.addWidget(self.banner)
        self.test_hint = QLabel()
        self.test_hint.setObjectName('Muted')
        self.test_hint.setWordWrap(True)
        notices.addWidget(self.test_hint)
        root.addWidget(notice_host)
        self.sample_progress = QProgressBar()
        self.sample_progress.setRange(0, 0)
        self.sample_progress.setTextVisible(False)
        self.sample_progress.setFixedHeight(4)
        self.sample_progress.setAccessibleName('正在识别截图')
        self.sample_progress.setStyleSheet(f'QProgressBar {{ background: transparent; border: none; min-height: 4px; max-height: 4px; }} '
                                          f'QProgressBar::chunk {{ background: {PALETTE.accent}; border-radius: 2px; }}')
        self.sample_progress.hide()
        root.addWidget(self.sample_progress)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.desktop_test = migrated_button("识别测试")
        self.desktop_test.setAutoDefault(False)
        self.desktop_test.clicked.connect(self._test)
        footer.addWidget(self.desktop_test)
        self.sample_test = migrated_button("试测截图")
        self.sample_test.setAutoDefault(False)
        self.sample_test.setIcon(tabler_icon("photo"))
        self.sample_test.clicked.connect(self._test_sample)
        footer.addWidget(self.sample_test)
        footer.addStretch(1)
        footer.addWidget(ghost_button("取消", self.reject))
        self.save_button = migrated_button("保存模块", primary=True)
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._save)
        footer.addWidget(self.save_button)
        root.addLayout(footer)
        self.category_combo.currentIndexChanged.connect(self._change_type)
        self._sync_visibility()

    def _row(self, label: str, widget: QWidget, *, form: QFormLayout) -> None:
        caption = QLabel(label)
        caption.setObjectName('Muted')
        form.addRow(caption, numeric_field(widget))

    @staticmethod
    def _card(title, parent=None):
        card = QFrame(parent)
        card.setObjectName('ModuleEditorCard')
        card.setMinimumWidth(0)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(section_title(title, card))
        return card, layout

    @staticmethod
    def _form():
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        return form

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'scroll') and hasattr(self, 'editor_pairs'):
            self._reflow_editor()

    def eventFilter(self, watched, event):
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize:
            self._reflow_editor()
        return super().eventFilter(watched, event)

    def _reflow_editor(self):
        direction = QBoxLayout.LeftToRight if self.scroll.viewport().width() >= 840 else QBoxLayout.TopToBottom
        for layout in self.editor_pairs:
            if layout.direction() != direction:
                layout.setDirection(direction)
        compact = direction == QBoxLayout.TopToBottom
        binding_direction = QBoxLayout.LeftToRight if compact else QBoxLayout.TopToBottom
        if self.binding_layout.direction() != binding_direction:
            self.binding_layout.setDirection(binding_direction)
            self.binding_card.setMaximumWidth(16777215 if compact else 260)
            self.binding_details.setVisible(not compact)

    def _resize_to_contents(self) -> None:
        # Propagate changed child hints before measuring the scroll area's body.
        for widget in (self.branch_panel, self.action_body, self.recognition_body):
            widget.updateGeometry()
        first_fit = not self.property('_initial_position_set')
        if first_fit:
            area = self.screen().availableGeometry()
            width, height = (760, 520) if self.module_kind == 'recognition' else (1000, 632)
            self.resize(min(width, area.width() - 40), min(height, area.height() - 72))
            self.move(area.left() + max(0, (area.width() - self.width()) // 2), area.top() + 24)
            self.setProperty('_initial_position_set', True)
            self.name_edit.setFocus(Qt.OtherFocusReason)
        self._reflow_editor()

    @staticmethod
    def _set_row_visible(form: QFormLayout, widget: QWidget, visible: bool) -> None:
        for row in range(form.rowCount()):
            field_item = form.itemAt(row, QFormLayout.FieldRole)
            if field_item is None or field_item.widget() is None:
                continue
            field = field_item.widget()
            if field is not widget and not field.isAncestorOf(widget):
                continue
            form.setRowVisible(row, visible)
            return

    def _build_recognition_body(self) -> QWidget:
        rules, rules_layout = self._card('识别规则')
        self.recognition_form = form = self._form()
        self.recognize_combo = QComboBox(rules)
        for value, label in RECOGNIZE_OPTIONS:
            self.recognize_combo.addItem(label, value)
        self.recognize_combo.setCurrentIndex(max(0, self.recognize_combo.findData(
            str(self.object.get('recognize') or 'image'))))
        self.recognize_combo.hide()
        self.recognize_tabs = QTabBar()
        self.recognize_tabs.setObjectName('ModuleRecognitionModes')
        self.recognize_tabs.setDrawBase(False)
        self.recognize_tabs.setExpanding(False)
        self.recognize_tabs.setFocusPolicy(Qt.StrongFocus)
        for label in ('图像', '文字', '数字', '进程'):
            self.recognize_tabs.addTab(label)
        self.recognize_tabs.setCurrentIndex(self.recognize_combo.currentIndex())
        self.recognize_tabs.currentChanged.connect(self.recognize_combo.setCurrentIndex)
        self.recognize_combo.currentIndexChanged.connect(self.recognize_tabs.setCurrentIndex)
        rules_layout.addWidget(self.recognize_tabs)
        rules_layout.addLayout(form)

        self.template_edit = QLineEdit(str(self.object.get('template') or ''))
        self.template_edit.setPlaceholderText('请选择模板图片')
        self.template_edit.setMinimumWidth(0)
        self.template_host = QWidget()
        template_stack = QVBoxLayout(self.template_host)
        template_stack.setContentsMargins(0, 0, 0, 0)
        template_stack.setSpacing(12)
        template_stack.addWidget(self.template_edit)
        template_row = QHBoxLayout()
        template_row.setSpacing(12)
        template_row.addWidget(standard_button('选择图片', self._browse_template))
        template_row.addWidget(standard_button('截图新建', self._capture_template))
        self.recognition_preview_button = standard_button('预览模板', self._preview_template)
        self.recognition_preview_button.setAutoDefault(False)
        template_row.addWidget(self.recognition_preview_button)
        template_row.addStretch(1)
        template_stack.addLayout(template_row)
        self._row('模板图片', self.template_host, form=form)

        self.region_edit = RegionEdit(self.object.get('region') or [])
        self.threshold_spin = _spin(round(float(self.object.get('threshold', .85)) * 100), 10, 100, '%')
        self.region_host = QWidget()
        region_layout = QVBoxLayout(self.region_host)
        region_layout.setContentsMargins(0, 0, 0, 0)
        region_layout.setSpacing(8)
        region_layout.addWidget(QLabel('识别区域（x, y, 宽, 高）'))
        region_layout.addWidget(self.region_edit)
        self.threshold_host = QWidget()
        threshold_layout = QVBoxLayout(self.threshold_host)
        threshold_layout.setContentsMargins(0, 0, 0, 0)
        threshold_layout.setSpacing(8)
        threshold_layout.addWidget(QLabel('最低相似度'))
        threshold_layout.addWidget(numeric_field(self.threshold_spin))
        region_row = QHBoxLayout()
        region_row.setSpacing(16)
        region_row.addWidget(self.region_host, 3)
        region_row.addWidget(self.threshold_host, 1)
        rules_layout.addLayout(region_row)
        self.expected_edit = QLineEdit(str(self.object.get('expected_text') or ''))
        self.expected_edit.setPlaceholderText('留空表示只要求识别到文字')
        self._row('期望文字', self.expected_edit, form=form)
        self.match_combo = QComboBox()
        self.match_combo.addItem('包含', 'contains')
        self.match_combo.addItem('完全相等', 'equals')
        self.match_combo.setCurrentIndex(max(0, self.match_combo.findData(str(self.object.get('match_mode') or 'contains'))))
        self._row('匹配方式', self.match_combo, form=form)
        self.process_edit = ProcessNameField(str(self.object.get('process_name') or ''))
        self._row('进程名', self.process_edit, form=form)
        self.process_hint = QLabel('进程识别不需要图片模板或框选区域。')
        self.process_hint.setObjectName('Muted')
        self.process_hint.setWordWrap(True)
        rules_layout.addWidget(self.process_hint)
        rules_layout.addStretch(1)
        self.template_edit.textChanged.connect(self._template_changed)
        for edit in (self.name_edit, self.region_edit.edit, self.expected_edit, self.process_edit.edit):
            edit.textChanged.connect(self._sync_readiness)
        self.recognize_combo.currentIndexChanged.connect(self._sync_visibility)
        return rules

    def _template_changed(self, *_args):
        # Availability only: decoding belongs to the explicitly opened dialog.
        self.recognition_preview_button.setEnabled(bool(self.template_edit.text().strip()))
        self._sync_readiness()

    def _sync_readiness(self, *_args):
        if self.module_kind != 'recognition' or self._special:
            return
        mode = self._current_recognize()
        template_ready = mode != 'image' or bool(self.template_edit.text().strip())
        self.recognition_preview_button.setEnabled(mode == 'image' and template_ready)
        try:
            self.validate(self._draft(), self.modules)
            problem = ''
        except ValueError as exc:
            problem = str(exc)
        ready = not problem
        self.sample_test.setEnabled(ready and not self._test_busy)
        self.desktop_test.setEnabled(ready and not self._test_busy)
        self.save_button.setEnabled(ready)
        self.save_button.setToolTip(problem)
        self.test_hint.setText('缺少模板：请先选择图片或截图新建。' if not template_ready else
                               self._test_status + (' · 仅检查进程是否存在，不执行动作' if mode == 'process' else
                                                    ' · 仅识别，不执行动作'))

    def _build_action_body(self) -> QWidget:
        body = QWidget()
        pair = QBoxLayout(QBoxLayout.LeftToRight, body)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(16)
        self.editor_pairs.append(pair)
        self.binding_card = QFrame()
        self.binding_card.setObjectName('ModuleEditorCard')
        self.binding_card.setMinimumWidth(0)
        self.binding_layout = QBoxLayout(QBoxLayout.TopToBottom, self.binding_card)
        self.binding_layout.setContentsMargins(16, 16, 16, 16)
        self.binding_layout.setSpacing(12)
        self.binding_layout.addWidget(section_title('关联识别', self.binding_card))
        pair.addWidget(self.binding_card, 1)
        self.recognition_combo = QComboBox()
        self.recognition_combo.setMinimumWidth(0)
        self.recognition_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.recognition_combo.addItem('（未选择识别模块）', '')
        for module_key, module in sorted(self.modules.items(), key=lambda item: str(item[1].get('name') or item[0]).casefold()):
            if module.get('module_kind') == 'recognition':
                self.recognition_combo.addItem(str(module.get('name') or module_key), module_key)
        self.recognition_combo.setCurrentIndex(max(0, self.recognition_combo.findData(str(self.object.get('recognition_key') or ''))))
        self._selected_recognition_key = str(self.recognition_combo.currentData() or '')
        self.binding_layout.addWidget(self.recognition_combo, 1)
        self.edit_recognition_button = standard_button('编辑识别', self._edit_recognition)
        self.preview_template_button = standard_button('预览模板', self._preview_template)
        self.preview_template_button.setAutoDefault(False)
        self.edit_recognition_button.setAutoDefault(False)
        binding_actions = QWidget()
        buttons = QHBoxLayout(binding_actions)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.edit_recognition_button)
        buttons.addWidget(self.preview_template_button)
        self.binding_layout.addWidget(binding_actions)
        self.binding_details = QWidget()
        details = QVBoxLayout(self.binding_details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(16)
        self.recognition_hint = QLabel('动作以所选识别模块为触发条件。更换识别模块时同步名称。')
        self.recognition_hint.setObjectName('Muted')
        self.recognition_hint.setWordWrap(True)
        details.addWidget(self.recognition_hint)
        details.addWidget(separator())
        details.addWidget(section_title('启用与引用', self.binding_details))
        self.scope_hint = QLabel('库中启用不等于已加入流程。工作流全局模块需在对应工作流引用。')
        self.scope_hint.setObjectName('Muted')
        self.scope_hint.setWordWrap(True)
        details.addWidget(self.scope_hint)
        details.addStretch(1)
        self.binding_layout.addWidget(self.binding_details, 4)
        workspace = QFrame(body)
        workspace.setObjectName('ModuleEditorCard')
        workspace.setMinimumWidth(0)
        workspace_layout = QVBoxLayout(workspace)
        workspace_layout.setContentsMargins(16, 16, 16, 16)
        workspace_layout.setSpacing(16)
        pair.addWidget(workspace, 3)
        self.workspace_tabs = QTabBar()
        self.workspace_tabs.setObjectName('ModuleWorkspace')
        self.workspace_tabs.setDrawBase(False)
        self.workspace_tabs.setExpanding(False)
        self.workspace_tabs.setFocusPolicy(Qt.StrongFocus)
        self.workspace_tabs.addTab('动作分支')
        self.workspace_tabs.addTab('检测设置')
        workspace_layout.addWidget(self.workspace_tabs)
        workspace_layout.addWidget(separator())
        self.workspace_pages = QStackedWidget()
        workspace_layout.addWidget(self.workspace_pages, 1)
        self.branch_panel = QWidget()
        self.branch_panel.setMinimumWidth(0)
        self.workspace_pages.addWidget(self.branch_panel)
        timing = QWidget()
        timing_layout = QVBoxLayout(timing)
        timing_layout.setContentsMargins(0, 0, 0, 0)
        timing_layout.setSpacing(16)
        self.workspace_pages.addWidget(timing)
        self.action_form = self._form()
        self.start_delay_spin = _spin(self.object.get("start_delay_ms", 500), 0, 86400000, " ms")
        self.match_interval_spin = _spin(self.object.get('match_interval_ms', 100), 0, 86400000, ' ms')
        self.interval_spin = _spin(self.object.get("interval_ms", 3000), 100, 10000, " ms")
        self.hold_check = QCheckBox('持续操作')
        self.hold_check.setChecked(bool(self.object.get('hold_enabled', False)))
        self.hold_spin = _spin(int(self.object.get('hold_ms', 3000)) // 1000, 1, 86400, ' s')
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(14)
        timing_layout.addLayout(grid)

        def timing_field(caption, editor):
            host = QWidget()
            fields = QVBoxLayout(host)
            fields.setContentsMargins(0, 0, 0, 0)
            fields.setSpacing(6)
            label = QLabel(caption) if isinstance(caption, str) else caption
            if isinstance(caption, str):
                label.setObjectName('Muted')
            fields.addWidget(label)
            fields.addWidget(numeric_field(editor))
            return host

        grid.addWidget(timing_field('进入前等待', self.start_delay_spin), 0, 0)
        grid.addWidget(timing_field('检测间隔', self.interval_spin), 0, 1)
        self.match_interval_host = timing_field('多位置点击间隔', self.match_interval_spin)
        grid.addWidget(self.match_interval_host, 1, 0)
        grid.addWidget(timing_field(self.hold_check, self.hold_spin), 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        timing_layout.addLayout(self.action_form)
        timing_hint = QLabel('工作流全局需加入对应工作流；这里不改变引用关系。')
        timing_hint.setWordWrap(True)
        timing_hint.setObjectName('Muted')
        timing_layout.addWidget(timing_hint)
        timing_layout.addStretch(1)
        self.hold_check.toggled.connect(self._sync_visibility)
        self.expected_number_spin = _spin(self.object.get("expected_number"), -2147483648, 2147483647)
        self._row("比较数字", self.expected_number_spin, form=self.action_form)

        self.success_editor = ModuleBranchEditor('成功动作', self.object.get('on_success_actions') or [], self.modules)
        self.timeout_editor = ModuleBranchEditor('失败动作', self.object.get('on_timeout_actions') or [], self.modules)
        branches = QVBoxLayout(self.branch_panel)
        branches.setContentsMargins(0, 0, 0, 0)
        branches.setSpacing(12)
        self.pages = QTabBar()
        self.pages.setObjectName('ModuleBranches')
        self.pages.setDrawBase(False)
        self.pages.setExpanding(False)
        self.pages.setElideMode(Qt.ElideRight)
        self.pages.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.pages.setFocusPolicy(Qt.StrongFocus)
        self.pages.addTab('识别成功 · ' + self.success_editor.summary())
        self.pages.addTab('识别失败 · ' + self.timeout_editor.summary())
        branch_header = QHBoxLayout()
        branch_header.setSpacing(6)
        branch_header.addWidget(self.pages, 1)
        self.branch_modes = QStackedWidget()
        self.branch_pages = QStackedWidget()
        for editor in (self.success_editor, self.timeout_editor):
            self.branch_modes.addWidget(editor.mode)
            self.branch_pages.addWidget(editor)
        branch_header.addWidget(self.branch_modes)
        branches.addLayout(branch_header)
        branches.addWidget(self.branch_pages, 1)
        self.selected_action_label = QLabel()
        self.selected_action_label.setObjectName("Muted")
        self.selected_action_label.setWordWrap(False)
        self.selected_action_label.setTextFormat(Qt.PlainText)
        self.selected_action_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.selected_action_label.setFixedHeight(30)
        branches.addWidget(self.selected_action_label)
        self.workspace_tabs.currentChanged.connect(self._show_workspace)
        self.pages.currentChanged.connect(self._show_branch)
        for editor in (self.success_editor, self.timeout_editor):
            editor.contentChanged.connect(lambda e=editor: self._branch_changed(e))
            editor.complex.view.selectionModel().currentChanged.connect(
                lambda _current, _previous, e=editor: self._branch_changed(e))
        self.recognition_combo.activated.connect(self._recognition_selected)
        self.recognition_combo.currentIndexChanged.connect(self._sync_visibility)
        return body

    def _recognition_selected(self, *_args) -> None:
        key = str(self.recognition_combo.currentData() or '')
        bound = self.modules.get(key, {})
        if key != self._selected_recognition_key and self.module_kind == 'action' and bound.get('module_kind') == 'recognition':
            self.name_edit.setText(str(bound.get('name') or key))
        self._selected_recognition_key = key
        self._sync_visibility()

    def _show_workspace(self, index: int) -> None:
        position = self.scroll.verticalScrollBar().value()
        self.workspace_pages.setCurrentIndex(index)
        self.scroll.widget().layout().activate()
        self.scroll.verticalScrollBar().setValue(position)
        QTimer.singleShot(0, self, lambda: self.scroll.verticalScrollBar().setValue(position))

    def _show_branch(self, index: int) -> None:
        position = self.scroll.verticalScrollBar().value()
        self.branch_pages.setCurrentIndex(index)
        self.branch_modes.setCurrentIndex(index)
        self._branch_changed((self.success_editor, self.timeout_editor)[index])
        self.scroll.widget().layout().activate()
        self.scroll.verticalScrollBar().setValue(position)
        QTimer.singleShot(0, self, lambda: self.scroll.verticalScrollBar().setValue(position))

    def _branch_changed(self, editor: ModuleBranchEditor) -> None:
        index = 0 if editor is self.success_editor else 1
        summary = ('识别成功 · ' if index == 0 else '识别失败 · ') + editor.summary()
        self.pages.setTabText(index, summary)
        self.pages.setTabToolTip(index, summary)
        if self.action_body.isHidden() or editor.isHidden():
            return
        complex_editor = editor.complex
        row = complex_editor.view.currentIndex().row()
        action = None if complex_editor.isHidden() else complex_editor.model.action_at(row)
        if action:
            title, parameters, delay = action_summary(action, module_objects=self.modules)
            self.selected_action_label.setText(" · ".join((title, parameters, delay)))
            self.selected_action_label.setToolTip(self.selected_action_label.text())
        else:
            self.selected_action_label.setText('')
            self.selected_action_label.setToolTip('')
        complex_editor.updateGeometry()
        editor.updateGeometry()

    def _current_recognize(self) -> str:
        return str(self.recognize_combo.currentData() or "image")

    def _sync_visibility(self) -> None:
        category = str(self.category_combo.currentData())
        self.setWindowTitle('编辑识别模块' if self.module_kind == 'recognition' else '编辑动作模块')
        self.recognition_body.setVisible(self.module_kind == 'recognition' and not self._special)
        self.action_body.setVisible(self.module_kind == 'action' and not self._special)
        self.special_body.setVisible(self._special)
        if self.module_kind == "recognition":
            mode = self._current_recognize()
            for widget, visible in (
                (self.template_host, mode == "image"),
                (self.expected_edit, mode == "text"),
                (self.match_combo, mode == "text"),
                (self.process_edit, mode == "process"),
            ):
                self._set_row_visible(self.recognition_form, widget, visible)
            self.region_host.setVisible(mode in {'image', 'text', 'number'})
            self.threshold_host.setVisible(mode == 'image')
            self.process_hint.setVisible(mode == 'process')
            self.sample_test.setVisible(mode in {'image', 'text', 'number'})
            self._sync_readiness()
            self._resize_to_contents()
            return
        bound = self.modules.get(str(self.recognition_combo.currentData() or ""), {})
        image = bound.get('recognize') == 'image'
        self.preview_template_button.setVisible(image)
        self.preview_template_button.setEnabled(image and bool(str(bound.get('template') or '').strip()))
        self.edit_recognition_button.setEnabled(bool(bound))
        self.desktop_test.setEnabled((self._special or bool(bound)) and not self._test_busy)
        self.test_hint.setText(self._test_status + ' · 测试按识别结果执行成功或失败分支')
        self.preview_template_button.setToolTip('预览所选图片模板' if bound.get('recognize') == 'image'
                                                else '请先选择图片识别模块')
        self.match_interval_host.setVisible(bound.get('recognize') in ('image', 'text', 'number'))
        self.interval_spin.setMinimum(100 if bound.get("recognize") == "image" else 1000)
        self._set_row_visible(self.action_form, self.expected_number_spin, bound.get('recognize') == 'number')
        self.interval_spin.setEnabled(category in ('workflow_global', 'script_global'))
        self.hold_spin.setEnabled(self.hold_check.isChecked())
        self.success_editor.set_recognition(bound)
        self.timeout_editor.set_recognition(bound)
        self.save_button.setEnabled(self._special or bool(self.recognition_combo.currentData()))
        self.sample_test.setVisible(False)
        self._resize_to_contents()

    def _change_type(self):
        category = str(self.category_combo.currentData())
        if self.original.get('module_kind') == 'recognition' and category != 'recognition' and self.key:
            references = [str(module.get('name') or key) for key, module in self.modules.items()
                          if module.get('recognition_key') == self.key]
            if references:
                self.banner.show_message('此识别模块仍被引用：' + '、'.join(references) + '；请先解除引用。', 'error', 7000)
                self.category_combo.setCurrentIndex(self.category_combo.findData('recognition'))
                return
        self.module_kind = 'recognition' if category == 'recognition' else 'action'
        self._sync_visibility()

    def _edit_recognition(self) -> None:
        key = str(self.recognition_combo.currentData() or "")
        if key and key in self.modules:
            dialog = ModuleEditorDialog(self, self.modules[key], modules=self.modules, key=key,
                                        context=self.context,
                                        on_modules_changed=self.on_modules_changed)
            if dialog.exec() == QDialog.Accepted:
                updated = {**self.modules, key: dialog.value()}
                try:
                    reloaded = self.on_modules_changed(updated) if self.on_modules_changed else None
                except Exception as exc:
                    self.banner.show_message(f"保存识别模块失败：{exc}", 'error', 7000)
                    return
                self.modules = reloaded if reloaded is not None else updated
                self.recognition_combo.setItemText(self.recognition_combo.currentIndex(),
                                                   str(self.modules[key].get('name') or key))
                for branch in (self.success_editor, self.timeout_editor):
                    branch.complex.set_module_objects(self.modules)
                self._sync_visibility()

    def _browse_template(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择模板图片", str(storage.IMAGES_DIR), "图片 (*.png *.jpg *.jpeg *.bmp)")
        if path:
            self.template_edit.setText(str(storage.display_path(path)))
            self._template_changed()

    def _preview_template(self) -> None:
        from .image_preview import open_template_image, template_image_path
        try:
            obj = ({'module_kind': 'recognition', 'recognize': self._current_recognize(),
                    'template': self.template_edit.text().strip()}
                   if self.module_kind == 'recognition' else
                   {'module_kind': 'action', 'recognition_key': self.recognition_combo.currentData()})
            path = template_image_path(obj, self.modules)
            open_template_image(self, path)
        except (OSError, ValueError) as exc:
            self.banner.show_message(str(exc), 'error', 5000)

    def _capture_template(self) -> None:
        try:
            with hidden_app_windows(self):
                region = pick_region(self, "按住左键拖到区域右下角，松开保存；Esc 取消")
                if not region:
                    return
                screen, _origin = capture_bgr(tuple(region))
            storage.save_module_images_dir()
            path = Path(storage.IMAGES_DIR) / ("template_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".png")
            Image.fromarray(screen[:, :, ::-1]).save(path)
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(f"截图失败：{exc}", "error", 5000)
            return
        self.template_edit.setText(str(storage.display_path(path)))
        self.region_edit.set_value(region)
        self._template_changed()

    def _draft(self) -> dict:
        if self._special:
            return schema.new_action_module(name=self.name_edit.text().strip(),
                enabled=self.enabled_check.isChecked(), category='special',
                on_success_actions=[{'type': 'restart_workflow'}])
        if self.module_kind == "recognition":
            obj = schema.new_recognition_module(
                name=self.name_edit.text().strip(), enabled=self.enabled_check.isChecked(),
                module_kind="recognition", category="recognition", recognize=self._current_recognize(),
                template=self.template_edit.text().strip(), region=self.region_edit.value(),
                threshold=self.threshold_spin.value() / 100.0, expected_text=self.expected_edit.text(),
                match_mode=str(self.match_combo.currentData() or "contains"), process_name=self.process_edit.value(),
            )
        else:
            obj = schema.new_action_module(
                name=self.name_edit.text().strip(), enabled=self.enabled_check.isChecked(),
                category=str(self.category_combo.currentData()), module_kind="action",
                recognition_key=str(self.recognition_combo.currentData() or ""),
                start_delay_ms=self.start_delay_spin.value(),
                match_interval_ms=self.match_interval_spin.value(),
                interval_ms=(self.interval_spin.value() if self.category_combo.currentData() in ('workflow_global', 'script_global')
                             else (200 if self.modules.get(str(self.recognition_combo.currentData()), {}).get('recognize') == 'image' else 1000)),
                hold_enabled=self.hold_check.isChecked(), hold_ms=self.hold_spin.value() * 1000,
                expected_number=(self.expected_number_spin.value()
                                 if self.modules.get(str(self.recognition_combo.currentData() or ""), {}).get("recognize") == "number"
                                 else None),
                on_success_actions=self.success_editor.actions(), on_timeout_actions=self.timeout_editor.actions(),
            )
        return obj

    @staticmethod
    def validate(obj: dict, modules: dict[str, dict] | None = None) -> None:
        schema.validate_module(obj, modules or {}, validate_action=validate_action)

    def _test(self) -> None:
        try:
            obj = self._draft()
            if obj.get('module_kind') == 'action':
                self._set_test_busy(True)
                if not start_module_action_test(self, self.context, obj, self.modules, key=self.key,
                                                on_result=self._show_test_result, on_cancel=self._cancel_test):
                    self._set_test_busy(False)
                    self.banner.show_message('正在运行、录制或测试，请先停止。', 'warning', 5000)
                return
            if self.context is not None and (self.context.playback.running or self.context.recording.running):
                self.banner.show_message('正在运行或录制，请先停止。', 'warning', 5000)
                return
            self.validate(obj, self.modules)
            target = schema.resolve_recognition(obj, self.modules) if obj.get("module_kind") == "action" else obj
        except Exception as exc:  # noqa: BLE001
            self._show_test_result(None, exc)
            return
        if target is None:
            self.banner.show_message("前置识别已关闭，当前没有识别条件。", "info", 5000)
            return
        self._set_test_busy(True)
        if not start_recognition_test(self, target, self._show_test_result, self._cancel_test):
            self._set_test_busy(False)
            self.banner.show_message("上一项识别测试尚未结束", "warning", 5000)

    def _set_test_busy(self, busy: bool) -> None:
        self._test_busy = busy
        if busy:
            self._test_status = '测试中'
            self.test_hint.setText('测试中 · 将按识别结果执行动作' if self.module_kind == 'action' else
                                   '测试中 · 仅识别，不执行动作')
        elif self._test_status == '测试中':
            self._test_status = '未测试'
        self.desktop_test.setEnabled(not busy)
        self.sample_test.setEnabled(not busy)
        self.desktop_test.setText('执行中…' if busy else '识别测试')
        if not busy:
            self._sync_visibility()

    def _cancel_test(self) -> None:
        self._test_status = '停止'
        self._set_test_busy(False)
        self.banner.show_message('模块测试已停止', 'info', 5000)

    def _test_sample(self) -> None:
        if self.context is not None and (self.context.playback.running or self.context.recording.running):
            self.banner.show_message('正在运行或录制，请先停止。', 'warning', 5000)
            return
        try:
            draft = self._draft()
            self.validate(draft, self.modules)
            target = schema.resolve_recognition(draft, self.modules) if draft.get('module_kind') == 'action' else draft
        except ValueError as exc:
            self._show_test_result(None, exc)
            return
        if target is None or target.get('recognize') in {'none', 'process'} or target.get('pure_action'):
            self.banner.show_message('截图试测仅适用于图像、文字或数字识别。', 'info')
            return
        path, _ = QFileDialog.getOpenFileName(self, '选择试测截图', '', '图片 (*.png *.jpg *.jpeg *.bmp *.webp)')
        if not path:
            return
        self._set_test_busy(True)
        self.sample_test.setText('正在识别…')
        if not QApplication.instance().property('ui_reduce_motion'):
            self.sample_progress.show()
        if not start_recognition_test(self, target, self._finish_sample, self._cancel_sample, image_path=path):
            self._reset_sample()
            self.banner.show_message('上一项识别测试尚未结束', 'warning')

    def _reset_sample(self) -> None:
        self.sample_progress.hide()
        self.sample_test.setText('试测截图')
        self._set_test_busy(False)

    def _finish_sample(self, result, error) -> None:
        self._reset_sample()
        self._show_test_result(result, error)

    def _cancel_sample(self) -> None:
        self._test_status = '停止'
        self._reset_sample()
        self.banner.show_message('截图试测已停止', 'info')

    def _show_test_result(self, result, error) -> None:
        self._test_status = '错误' if error is not None else '通过' if result[0] else '未命中'
        self._set_test_busy(False)
        if error is not None:
            self.banner.show_message(str(error), "error", 5000)
        else:
            ok, text = result
            self.banner.show_message(("识别成功：" if ok else "未识别：") + text, "success" if ok else "warning", 5000)

    def _save(self) -> None:
        try:
            obj = self._draft()
            self.validate(obj, self.modules)
        except Exception as exc:  # noqa: BLE001
            self.banner.show_message(str(exc), "error", 5000)
            return
        self.object = obj
        self.accept()

    def value(self) -> dict:
        return copy.deepcopy(self.object)
