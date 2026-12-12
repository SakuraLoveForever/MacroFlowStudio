"""One modeless source editor per script session in the current application."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QVBoxLayout

from macroflow.core import storage
from macroflow.core.external_plugins import PLUGINS_DIR, discover_plugins
from macroflow.services.script_properties import read_script_properties, update_script_properties
from .action_editor import ActionDialog, ActionListEditor
from .python_source_editor import PythonSourceEditor
from .widgets import standard_button
from .widgets.dock_notice import NoticeReporter


class ScriptEditorWindow(QDialog):
    def __init__(self, context, session, parent=None):
        super().__init__(parent)
        self.context = context
        self.session = session
        self.banner = NoticeReporter(context)
        self.setWindowFlags(Qt.Window | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        self.setMinimumSize(720, 480)
        self.resize(1100, 740)
        self.setSizeGripEnabled(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.python_editor = PythonSourceEditor(self.save, self.open_in_code)
        self.python_editor.toolbar.insertWidget(4, standard_button('脚本属性', self.open_properties))
        layout.addWidget(self.python_editor, 1)
        # Keep the existing picker/insertion flow out of the source-only layout.
        self.action_editor = ActionListEditor(
            '', module_objects=context.module_objects, insert_plugins=True,
            on_changed=self._actions_changed, parent=self,
        )
        self.action_editor.hide()
        self.python_editor.add_action_button.clicked.connect(self._add_source_action)
        self.python_editor.actionRequested.connect(self._edit_source_action)
        context.libraryRefreshChanged.connect(self._refresh_save_state)
        self.refresh()

    def _refresh_save_state(self):
        self.python_editor.setEnabled(not self.context.script_save_committing)

    def refresh(self):
        session = self.session
        session.refresh_python_source()
        location = storage.display_path(session.path) if session.path else session.script.name
        self.setWindowTitle(f'{session.script.name} · 脚本源码')
        self.python_editor.bind(session.source_buffer, location, session=session)
        self.python_editor.add_action_button.setEnabled(not session.is_python_logic_source)

    def save(self):
        session = self.session
        try:
            target = session.path if session is not self.context.script_session else None
            if session is not self.context.script_session and (session.path is None or session.path.suffix.lower() != '.py'):
                path, _ = QFileDialog.getSaveFileName(
                    self, '保存脚本源码', str(session.source_path), '脚本 (*.py)')
                if not path:
                    return False
                target = Path(path if path.lower().endswith('.py') else path + '.py')
            def completed(saved):
                self.refresh()
                self.context.scriptChanged.emit()
                self.banner.show_message('脚本已保存。', 'success', 4000)
            return self.context.request_save_script(
                target, document=session, completed=completed, receiver=self,
                failed=lambda exc: self.banner.show_message(f'保存失败：{exc}', 'error', 6000))
        except (OSError, SyntaxError, TypeError, ValueError) as exc:
            self.banner.show_message(f'保存失败：{exc}', 'error', 6000)
            return False

    def open_in_code(self):
        if self.context.reject_pending_script_save():
            return
        from macroflow.execution.python_editor import open_python_editor

        if self.session.path is None:
            if not self.save():
                return
        try:
            open_python_editor(self.session.path)
        except (OSError, RuntimeError) as exc:
            self.banner.show_message(f'打开外部编辑器失败：{exc}', 'error', 5000)
            return
        if self.session.dirty:
            self.banner.show_message('外部编辑器打开的是磁盘版本，当前修改仍保留在源码窗口。', 'info', 6000)

    def open_properties(self):
        from .script_properties_dialog import ScriptPropertiesDialog

        try:
            properties = read_script_properties(self.session.source_buffer.text)
            if not properties:
                self.banner.show_message('此脚本尚未声明 SCRIPT_PROPERTIES 属性。', 'info', 5000)
                return
            parent = self if self.isVisible() else self.parentWidget()
            dialog = ScriptPropertiesDialog(properties, self._apply_properties, self.context.module_objects, parent,
                                            save_context=self.context)
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
        except (OSError, SyntaxError, TypeError, ValueError) as exc:
            self.banner.show_message(f'打开脚本属性失败：{exc}', 'error', 6000)

    def _apply_properties(self, values):
        if self.context.reject_pending_script_save():
            return None
        buffer = self.session.source_buffer
        previous = buffer.text
        buffer.text = update_script_properties(previous, values)
        self.python_editor.refresh_source()
        result = self.save()
        if result is True:
            return True
        if result is None:
            # Keep the requested buffer while preparation is pending. The
            # property dialog waits for the real completion signal.
            return None
        buffer.text = previous
        self.python_editor.refresh_source()
        return False

    def _add_source_action(self):
        session = self.session
        if session.is_python_logic_source:
            return
        try:
            session.synchronize_source()
            self.action_editor.set_module_objects(self.context.module_objects)
            self.action_editor.set_actions(session.actions)
            line = self.python_editor.code.textCursor().blockNumber() + 1
            preceding = [span.index + 1 for span in session.source_actions() if span.line <= line]
            self.action_editor.show_add_dialog(index=max(preceding, default=0))
        except (OSError, SyntaxError, TypeError, ValueError) as exc:
            self.banner.show_message(f'请先修正脚本代码：{exc}', 'error', 5000)

    def _actions_changed(self, actions):
        self.session.checkpoint()
        self.session.script.actions = actions
        self.session.source_buffer
        self.python_editor.refresh_source()
        self.context.scriptChanged.emit()

    def _edit_source_action(self, span):
        session = self.session
        try:
            current = session.source_actions()
            selected = next((value for value in current
                             if value.start == span.start and value.source == span.source), None)
            if selected is None:
                raise ValueError('代码已变化，请重新打开这个动作。')
            action = selected.action
            if action.get('type') == 'python_script' and action.get('path') and PLUGINS_DIR.is_dir():
                path = storage.resolve_path(action['path']).resolve()
                plugin = next((plugin for plugin in discover_plugins(PLUGINS_DIR)
                               if plugin.kind == 'script' and plugin.has_settings
                               and (plugin.entry or plugin.path).resolve() == path), None)
                if plugin is not None:
                    from .plugin_config_dialog import open_plugin_config

                    open_plugin_config(self, plugin)
                    return
            dialog = ActionDialog(self, action, actions=[item.action for item in current],
                                  module_objects=self.context.module_objects)
            try:
                if dialog.exec() == QDialog.Accepted:
                    session.replace_source_action(selected, dialog.value())
                    self.python_editor.refresh_source()
                    self.context.scriptChanged.emit()
                    self.banner.show_message('动作参数已写回代码。', 'success', 4000)
            finally:
                dialog.deleteLater()
        except (OSError, SyntaxError, TypeError, ValueError) as exc:
            self.banner.show_message(f'编辑动作失败：{exc}', 'error', 5000)

    def confirm_close(self):
        if self.context.reject_pending_script_save():
            return False
        if not self.session.dirty:
            return True
        answer = QMessageBox.question(
            self, '未保存的脚本', f'{self.session.script.name} 有未保存的修改，先保存吗？',
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save,
        )
        if answer == QMessageBox.Cancel:
            return False
        if answer == QMessageBox.Save:
            return self.save()
        # Reload the shared session, so discarded text cannot reappear on reopening.
        from macroflow.services.session import ScriptSession

        try:
            fresh = (ScriptSession.load(self.session.path) if self.session.path
                     else ScriptSession.new(self.session.script.name))
        except (OSError, SyntaxError, TypeError, ValueError) as exc:
            self.banner.show_message(f'重新读取脚本失败：{exc}', 'error', 5000)
            return False
        self.session.script = fresh.script
        self.session.history = fresh.history
        self.session.pending_move = None
        self.session._source_buffer = None
        self.session._source_snapshot = None
        self.session._source_revision = fresh._source_revision
        self.refresh()
        self.context.scriptChanged.emit()
        return True

    def closeEvent(self, event):
        if self.confirm_close():
            event.accept()
        else:
            event.ignore()

    def reject(self):
        # QDialog's Escape path must use the same dirty-state confirmation.
        self.close()
