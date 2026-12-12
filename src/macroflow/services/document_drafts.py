"""Restore editor documents and update their drafts without a UI dependency."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from macroflow.core import storage
from macroflow.services.session import ScriptSession, WorkflowSession


def restore_script(
    settings: dict[str, Any],
    current: ScriptSession | None,
    set_loaded_category: Callable[[ScriptSession], None],
) -> ScriptSession | None:
    draft = settings.get("editor_draft")
    if isinstance(draft, dict):
        try:
            session = ScriptSession.from_draft(draft)
            category = session.script.settings.get("category")
            session.history.dirty = not session.is_python_logic_source
            if session.path is not None and category not in storage.SCRIPT_CATEGORY_LABELS:
                set_loaded_category(session)
            return session
        except (ValueError, TypeError, KeyError):
            settings.pop("editor_draft", None)
    if current is not None:
        return current
    path = str(settings.get("last_script_path") or "")
    if path and storage.resolve_path(path).exists():
        try:
            session = ScriptSession.load(path)
            set_loaded_category(session)
            return session
        except (OSError, SyntaxError, ValueError, KeyError):
            return None
    return None


def restore_workflow(
    settings: dict[str, Any],
    current: WorkflowSession | None,
) -> WorkflowSession | None:
    draft = settings.get("workflow_draft")
    if isinstance(draft, dict):
        try:
            session = WorkflowSession.from_draft(draft)
            session.history.dirty = True
            return session
        except (ValueError, TypeError, KeyError):
            settings.pop("workflow_draft", None)
    if current is not None:
        return current
    path = str(settings.get("workflow_path") or "")
    if path and storage.resolve_path(path).exists():
        try:
            return WorkflowSession.load(path)
        except (OSError, ValueError, KeyError):
            return None
    return None


def update_drafts(
    settings: dict[str, Any],
    script: ScriptSession | None,
    workflow: WorkflowSession | None,
    *,
    recovery_pending: bool,
) -> bool:
    """Update draft settings and report whether settings need saving."""
    # 没有当前文档就把对应草稿一起撤掉，否则 _restore_documents 下次启动
    # 会把已经关闭/被替换掉的文档又读回来（草稿优先于 last_script_path）。
    changed = False
    if script is None or (script.is_python_logic_source and not script.dirty):
        if settings.pop("editor_draft", None) is not None:
            changed = True
    elif script.dirty:
        settings["editor_draft"] = script.to_draft()
        changed = True
    # 看门狗恢复要接手的工作流还没进界面，草稿里存的是用户手里那份：写进去
    # 的话，下次启动 _restore_documents 会把它当成当前文档放回编辑器，用户
    # 一编辑一保存，被打断的那份就被盖掉了。
    if workflow is None or workflow.is_python_source or recovery_pending:
        if settings.pop("workflow_draft", None) is not None:
            changed = True
    elif workflow.dirty:
        settings["workflow_draft"] = workflow.to_draft()
        changed = True
    return changed
