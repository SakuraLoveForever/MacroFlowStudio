"""Workflow document persistence independent of the Qt authoring shell."""
from pathlib import Path

from macroflow.core import storage
from macroflow.services.library import LibraryItem
from macroflow.services.session import WorkflowSession, workflow_save_target


def save_workflow_document(session: WorkflowSession, path: str | Path | None = None, *,
                           settings: dict, library, persist_settings, workflow_changed,
                           refresh_library, log) -> Path:
    """Save before publishing its path; refresh only changed library metadata."""
    moved_from = None
    if path is not None:
        target = Path(path)
    else:
        target, moved_from = workflow_save_target(session.path, session.workflow.name)
    saved = session.save(target)
    if moved_from is not None and Path(moved_from) != saved:
        try:
            Path(moved_from).unlink()
        except OSError:
            log(f"删除旧工作流文件失败：{moved_from}")
    settings.pop("workflow_draft", None)
    settings["workflow_path"] = storage.display_path(saved)
    persist_settings()
    entry = LibraryItem(
        kind="workflow", path=saved, name=saved.stem,
        category=storage.script_category_from_dir(saved, settings),
        detail=str(saved.parent.relative_to(storage.BASE_DIR))
        if saved.is_relative_to(storage.BASE_DIR) else str(saved.parent),
    )
    if entry in library:
        # Saving steps changes the document, not the script/autoroute catalog.
        workflow_changed()
    else:
        refresh_library()
    return saved
