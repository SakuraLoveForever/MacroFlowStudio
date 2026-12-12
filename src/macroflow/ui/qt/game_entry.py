"""Read-only, asynchronous entry inspection. Path input belongs to native pickers."""
import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget
from shiboken6 import isValid

from macroflow.services.game_entry import inspect_game_entry
from .widgets.common import standard_button, primary_button
from .widgets.flow import FlowLayout


class GameEntryDialog(QDialog):
    _completed = Signal(object, object, str, bool)

    def __init__(self, parent, source, *, running_probe, on_apply=None):
        super().__init__(parent)
        self.setWindowTitle('游戏入口与启动前检查')
        self.setWindowModality(Qt.WindowModal)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.resize(800, 550)
        self.setMinimumSize(400, 300)
        self.source = source
        self.running_probe = running_probe
        self.on_apply = on_apply
        self._request = None
        self._closed = False
        self._result = None
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        self.status = QLabel('准备检查…')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        root.addWidget(self.status)
        hint = QLabel('只读检查，不启动游戏、不修改登录缓存。实际登录沿用现有4399直登链路，不执行快捷方式附加参数。')
        hint.setObjectName('Muted')
        hint.setWordWrap(True)
        root.addWidget(hint)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(12)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.fields = {}
        for key, title in (('source', '导入来源'), ('target', '实际目标'), ('root', '安装目录'), ('component', '启动组件')):
            label = QLabel('—')
            label.setMinimumWidth(0)
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            label.setFocusPolicy(Qt.StrongFocus)
            label.setAccessibleName(title)
            form.addRow(title, label)
            self.fields[key] = label
        self.fields['source'].setText(str(source))
        body_layout.addLayout(form)
        self.checks = QLabel('检查中…')
        self.checks.setWordWrap(True)
        self.checks.setTextFormat(Qt.PlainText)
        self.checks.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        body_layout.addWidget(self.checks)
        body_layout.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)
        footer = QHBoxLayout()
        note = QLabel('确认后仅保存环境，不触发登录。' if on_apply else '检查不会修改已保存的环境。')
        note.setObjectName('Muted')
        note.setWordWrap(True)
        root.addWidget(note)
        footer.addStretch(1)
        actions = QWidget()
        buttons = FlowLayout(actions, spacing=8)
        self.recheck = standard_button('重新检查', self._start_check)
        buttons.addWidget(self.recheck)
        buttons.addWidget(standard_button('取消' if on_apply else '关闭', self.reject))
        self.use = primary_button('使用此入口')
        self.use.setVisible(on_apply is not None)
        self.use.setEnabled(False)
        self.use.clicked.connect(lambda: self._start_check(apply=True))
        buttons.addWidget(self.use)
        footer.addWidget(actions)
        root.addLayout(footer)
        self._completed.connect(self._finish_check, Qt.QueuedConnection)
        QTimer.singleShot(0, self._start_check)

    def _start_check(self, *, apply=False):
        if self._closed or self._request is not None:
            return
        token = self._request = object()
        self.use.setEnabled(False)
        self.recheck.setEnabled(False)
        self.status.setText('正在检查…')
        try:
            threading.Thread(target=self._run_check, args=(token, apply),
                             name='MacroFlowGameEntryCheck', daemon=True).start()
        except Exception as exc:
            self._finish_check(token, None, str(exc), apply)

    def _run_check(self, token, apply):
        result, error = None, ''
        try:
            result = inspect_game_entry(self.source, running_probe=self.running_probe)
        except Exception as exc:
            error = str(exc)
        # Parent destruction can delete the C++ dialog while the bounded check runs.
        try:
            if isValid(self):
                self._completed.emit(token, result, error, apply)
        except RuntimeError:
            pass

    def _finish_check(self, token, result, error, apply):
        if token is not self._request:
            return
        self._request = None
        self._result = result
        self.recheck.setEnabled(True)
        self.use.setEnabled(bool(result is not None and result.ok and self.on_apply))
        if error:
            self.status.setText('检查失败：' + error)
            self.checks.setText('未能完成检查，请重新检查或取消。')
            return
        for key, label in self.fields.items():
            value = getattr(result, key)
            text = str(value) if value is not None else '—'
            if key == 'component' and result.architecture:
                text += f' · {result.architecture}'
            label.setText(text)
        self.status.setText('环境检查通过' if result.ok else '环境检查未通过')
        self.checks.setText('\n\n'.join(
            f'{"通过" if item.ok else "阻断"} · {item.title}\n{item.detail}' for item in result.checks
        ) + '\n\n账号状态：登录时沿用原账号与区服验证；环境检查不代表账号登录成功。')
        if apply and result.ok and self.on_apply:
            try:
                self.on_apply(result)
            except Exception as exc:
                self.status.setText(f'保存入口失败：{exc}；原环境未更改。')
                return
            self.accept()

    def done(self, result):
        self._closed = True
        self._request = None
        super().done(result)
