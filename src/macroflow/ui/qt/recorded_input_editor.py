"""Native editor for one folded 录制动作 row (its recorded input steps)."""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from macroflow.core.models import ensure_action_ids

from .action_editor import ActionListEditor, record_hook
from .widgets import NoticeBanner, standard_button


class RecordedInputEditor(QWidget):
    """Recorded steps table + an in-place re-record button.

    The step list itself is the shared ActionListEditor, so every recorded
    key/mouse/delay step can be edited with the normal native action dialog.
    Re-recording uses the shell recorder through the injected record hook and
    replaces the whole step list when F8 stops it.
    """

    def __init__(self, steps: list[dict] | None = None, *,
                 module_objects: dict[str, dict] | None = None,
                 scripts: list | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        self.editor = ActionListEditor(
            "录制内容（每一步都能单独编辑、上下移动或删除）",
            module_objects=module_objects,
            actions=[dict(item) for item in (steps or []) if isinstance(item, dict)],
            scripts=scripts,
        )
        layout.addWidget(self.editor)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(standard_button("重新录制", self._record_again))
        row.addStretch(1)
        layout.addLayout(row)

    def _record_again(self) -> None:
        hook: Callable[[Callable[[list[dict]], None]], bool] | None = record_hook()
        if hook is None:
            self.banner.show_message(
                "当前窗口无法直接录制，请先在脚本页点“录制动作”。", "warning", 5000)
            return
        try:
            started = hook(self._replace_steps)
        except Exception as exc:  # noqa: BLE001 - recorder failures are user-facing
            self.banner.show_message(f"无法开始录制：{exc}", "error", 5000)
            return
        if not started:
            self.banner.show_message("无法开始录制，请先停止运行或结束现有录制。", "warning", 5000)
            return
        self.banner.show_message("重新录制中… 按 F8 停止后替换下面的步骤。", "info", 5000)

    def _replace_steps(self, steps: list[dict]) -> None:
        ensure_action_ids(steps)
        self.editor.set_actions([dict(step) for step in steps])
        self.banner.show_message(f"已重新录制 {len(steps)} 步。", "success", 5000)

    def set_module_objects(self, objects: dict[str, dict]) -> None:
        self.editor.set_module_objects(objects)

    def value(self) -> dict[str, Any]:
        return {"steps": self.editor.actions()}
