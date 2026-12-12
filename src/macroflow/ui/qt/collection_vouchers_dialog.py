"""Approved two-level native collection scope; online execution stays in the service."""
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit, QTabWidget, QVBoxLayout

from macroflow.core.collection_voucher_preview import CollectionVoucherPreview

from .homeland_dialog import history_table, update_history
from .widgets import Card, ghost_button, muted, primary_button
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_page


def secondary_directories(directories, primary=0):
    """Zero at either level means all entries below that level."""
    return [row for row in directories if (row.get('parentDirectory') == primary if primary
            else row.get('parentDirectory') not in (None, 1))]


def selected_directory(primary, secondary):
    return secondary or primary


def _fill_combo(combo, rows, first):
    current = combo.currentData() or 0
    options = [(first, 0), *((f'{row["name"]}  {row["active"]} / {row["total"]}', row['id']) for row in rows)]
    if [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())] == options:
        return
    combo.blockSignals(True)
    combo.clear()
    for label, key in options:
        combo.addItem(label, key)
    index = combo.findData(current)
    combo.setCurrentIndex(index if index >= 0 else 0)
    combo.blockSignals(False)


def realtime_log_output():
    output = QPlainTextEdit()
    output.setReadOnly(True)
    output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    output.setMaximumBlockCount(500)
    output.setPlaceholderText('开始处理后，这里按时间显示分类、藏品与合成 / 激活结果。')
    output.setAccessibleName('藏品实时日志')
    return output


class CollectionVouchersWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        self.service = context.collection_vouchers_service
        model = getattr(context, 'collection_vouchers_preview', None)
        if model is None:
            model = context.collection_vouchers_preview = CollectionVoucherPreview()
        self.model = model
        self.setWindowTitle('藏品大全')
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        settings = plugin_page(self.tabs, '配方与库存')
        plan = plugin_page(self.tabs, '合成与激活')
        logs = plugin_page(self.tabs, '实时日志')
        self.log_sequence = 0
        self.log_output = realtime_log_output()
        logs.addWidget(self.log_output, 1)

        source = Card('实时数据来源')
        self.runtime_source = muted('等待同步当前客户端配置和实时账号')
        self.runtime_source.setWordWrap(True)
        self.runtime_source.setTextFormat(Qt.PlainText)
        source.add(self.runtime_source)
        source.add(muted('在线执行使用本次登录库存及游戏配置；历史快照仅查看。'))
        settings.addWidget(source)
        preview = Card('离线快照预览 · 不发送请求')
        self.provenance = muted('')
        self.provenance.setWordWrap(True)
        self.provenance.setTextFormat(Qt.PlainText)
        self.next_step = muted('')
        self.next_step.setWordWrap(True)
        self.preview_status = muted('')
        self.preview_table = history_table(['章节 / 凭证', '已激活 / 总数', '材料归属', '预览动作', '状态'])
        preview.add(self.provenance)
        preview.add(self.preview_status)
        preview.add(self.next_step)
        self.import_button = ghost_button('导入快照', self._import_snapshot)
        preview.add(self.import_button)
        preview.add(self.preview_table, 1)
        settings.addWidget(preview, 1)

        selectors = QHBoxLayout()
        self.primary_combo, self.secondary_combo = QComboBox(), QComboBox()
        self.primary_combo.setAccessibleName('藏品一级目录')
        self.secondary_combo.setAccessibleName('藏品二级目录')
        self.primary_combo.addItem('全部', 0)
        self.secondary_combo.addItem('全部二级目录', 0)
        selectors.addWidget(QLabel('一级'))
        selectors.addWidget(self.primary_combo, 1)
        selectors.addWidget(QLabel('二级'))
        selectors.addWidget(self.secondary_combo, 1)
        plan.addLayout(selectors)
        summary = Card('实时进度')
        self.summary_label = muted('等待同步')
        summary.add(self.summary_label)
        plan.addWidget(summary)
        progress = Card('所选范围 · 原生目录进度')
        self.progress_table = history_table(['目录 / 藏品', '已激活 / 总数', '处理状态'])
        self.progress_table.setAccessibleName('藏品合成与激活实时进度')
        progress.add(self.progress_table, 1)
        plan.addWidget(progress, 1)
        rules = Card('执行规则')
        rules.add(muted('已有成品先激活；低阶激活后升阶；逐步确认回执。'))
        plan.addWidget(rules)
        self.status_label = muted('')
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        actions = QHBoxLayout()
        self.start_button = primary_button('开始自动合成激活', self._start)
        self.stop_button = ghost_button('停止', self.service.stop)
        self.refresh_button = ghost_button('刷新状态', self._request_refresh)
        actions.addWidget(self.start_button)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.refresh_button)
        actions.addStretch(1)
        actions.addWidget(ghost_button('关闭面板', self.close))
        layout.addLayout(actions)
        self.primary_combo.currentIndexChanged.connect(self._primary_changed)
        self.secondary_combo.currentIndexChanged.connect(self.refresh)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.tabs.setCurrentIndex(1)
        self.refresh()
        fit_plugin_dialog(self, width=640, height=560)

    def _primary_changed(self):
        self.secondary_combo.blockSignals(True)
        self.secondary_combo.setCurrentIndex(0)
        self.secondary_combo.blockSignals(False)
        self.refresh()

    def _scope(self):
        return selected_directory(self.primary_combo.currentData() or 0,
                                  self.secondary_combo.currentData() or 0)

    def _start(self):
        try:
            self.service.start(directory=self._scope())
        except (ValueError, RuntimeError) as exc:
            self.status_label.setText(str(exc))
            return
        self.refresh()

    def _request_refresh(self):
        try:
            self.service.request_refresh()
        except RuntimeError as exc:
            self.status_label.setText(str(exc))

    def _import_snapshot(self):
        path, _ = QFileDialog.getOpenFileName(self, '导入藏品配方与库存快照', '', 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            self.model.import_file(path)
        except ValueError as error:
            self.preview_status.setText(str(error))
            return
        self.refresh()
        self.tabs.setCurrentIndex(0)

    def _append_logs(self, entries):
        pending = [entry for entry in entries if entry['sequence'] > self.log_sequence]
        if not pending:
            return
        scroll = self.log_output.verticalScrollBar()
        position = scroll.value()
        at_bottom = position >= scroll.maximum()
        self.log_output.appendPlainText('\n'.join(entry['text'] for entry in pending))
        self.log_sequence = pending[-1]['sequence']
        scroll.setValue(scroll.maximum() if at_bottom else position)

    def refresh(self):
        state = self.service.snapshot(directory=self._scope())
        self._append_logs(state['logs'])
        _fill_combo(self.primary_combo, state['primary'],
                    f'全部  {state["active_count"]} / {state["total"]}')
        _fill_combo(self.secondary_combo,
                    secondary_directories(state['directories'], self.primary_combo.currentData() or 0),
                    '全部二级目录')
        self.summary_label.setText(f'全部 {state["active_count"]} / {state["total"]}  ·  '
                                   f'所选 {state["scope_active"]} / {state["scope_total"]}  ·  '
                                   f'累计合成 {state["composed"]}，激活 {state["activated"]}')
        self.status_label.setText(state['status'])
        self.runtime_source.setText(f'账号：{state["account"] or "等待核对"} · '
                                    f'{"本次登录实时库存" if state["live"] else "等待重新登录同步实时库存"}\n'
                                    '目录和配方来自当前 GameData，普通藏品与关卡凭证均包含。')
        update_history(self.progress_table, state['rows'])
        self.start_button.setEnabled(state['loaded'] and not state['busy'])
        self.stop_button.setEnabled(state['busy'])
        self.refresh_button.setEnabled(not state['busy'])
        self.primary_combo.setEnabled(not state['busy'])
        self.secondary_combo.setEnabled(not state['busy'])
        preview = self.model.snapshot()
        self.provenance.setText(preview['provenance'])
        self.preview_status.setText(preview['status'])
        self.next_step.setText(preview['next_step'])
        update_history(self.preview_table, preview['rows'])


def open_collection_vouchers_window(context, parent=None):
    window = getattr(context, 'collection_vouchers_window', None)
    if window is None:
        window = CollectionVouchersWindow(context, parent)
        context.collection_vouchers_window = window
    window.refresh()
    window.show()
    window.raise_()
    window.activateWindow()
    if not context.collection_vouchers_service.busy():
        context.collection_vouchers_service.request_refresh()
    return window
