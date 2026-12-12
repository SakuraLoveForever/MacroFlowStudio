"""Qt-free script saving, relocation and reference updates.

AppContext supplies persistence/notification callbacks; this module owns filesystem
ordering so moves can be reproduced and tested without constructing the shell.
"""
from __future__ import annotations

from pathlib import Path

from macroflow.core import storage
from macroflow.services import script_references
from macroflow.services.session import (
    ScriptSession, script_category_directory, script_save_target, script_session_category,
)

def save_script_document(session: ScriptSession, path: str | Path | None = None, *,
                         current_document: bool, separate_document: bool,
                         settings: dict, library, source_changed, persist_settings,
                         refresh_library, finish_move) -> Path:
    steps = script_save_steps(
        session, path, current_document=current_document, separate_document=separate_document,
        settings=settings, library=library, source_changed=source_changed,
        persist_settings=persist_settings, refresh_library=refresh_library)
    while True:
        try:
            moving_session = next(steps)
        except StopIteration as done:
            return done.value
        finish_move(moving_session)


def script_save_steps(session: ScriptSession, path: str | Path | None = None, *,
                         current_document: bool, separate_document: bool,
                         settings: dict, library, source_changed, persist_settings,
                         refresh_library):
    active_session = session
    original_path = session.path
    if session._source_buffer is not None:
        session.source_buffer
    if active_session.is_text_source and active_session._source_buffer is None:
        if path is None:
            raise ValueError("文本脚本请用记事本编辑并保存。")
        if Path(path).suffix.casefold() != ".py":
            raise ValueError("文本脚本只能另存为 .py。")
        session = ScriptSession.load(active_session.path)
    elif (path is not None and session.path is not None
          and (storage.BASE_DIR / Path(path)).resolve() != session.path and session.refresh_python_source()):
        source_changed()
    if session._source_buffer is not None and session._source_buffer.dirty and not session.is_python_logic_source:
        session.synchronize_source()
    if session.is_python_logic_source:
        target = session.path if path is None else (storage.BASE_DIR / Path(path)).resolve()
        if (target != session.path or session.dirty) and target.is_file():
            storage.archive_overwritten_script(target)
        saved = session.save(target)
        if current_document:
            settings.pop("editor_draft", None)
            settings["last_script_path"] = storage.display_path(saved)
        persist_settings()
        if saved != original_path or not any(item.kind == 'script' and item.path == saved for item in library):
            refresh_library()
        return saved
    if path is None and session.path is not None and session.path.suffix.casefold() == ".py" and not session.dirty:
        if session.refresh_python_source():
            source_changed()
        return session.path
    errors = session.validation_errors()
    if errors:
        raise ValueError("\n".join(errors[:8]))
    if session.pending_move is not None:
        _, saved = session.pending_move
        yield session
        if path is None and not session.history.dirty:
            refresh_library()
            return saved
    target, moved_from = script_document_target(session, path, settings=settings, separate_document=separate_document)
    if (moved_from is not None and Path(moved_from).suffix.casefold() == '.json'
            and target.suffix.casefold() == '.py'):
        if storage.archive_overwritten_script(moved_from) is None:
            raise OSError('原脚本备份失败，尚未转换为 Python。')
    if target.is_file():
        storage.archive_overwritten_script(target)
        if target.suffix.casefold() == ".py":
            from macroflow.script_metadata import script_metadata_path

            storage.archive_overwritten_script(script_metadata_path(target))
    if session._source_buffer is None or not session._source_buffer.dirty:
        session.script.settings["category"] = (
            storage.script_category_from_dir(target, settings) or script_session_category(session, settings)
        )
        session.script.settings.pop("script_type", None)
    saved = session.save(target)
    if session is not active_session:
        active_session.script = session.script
        active_session.mark_saved(saved)
    if current_document:
        settings.pop("editor_draft", None)
        settings["last_script_path"] = storage.display_path(saved)
    if moved_from is not None and Path(moved_from) != saved:
        session.pending_move = moved_from, saved
        yield session
    else:
        persist_settings()
    if saved != original_path or not any(item.kind == 'script' and item.path == saved for item in library):
        refresh_library()
    # Guard keys follow embedded action IDs, so saving to another path
    # preserves their identity without resetting runtime state.
    return saved


def script_document_target(session, path=None, *, settings, separate_document):
    moved_from = None
    if path is not None:
        target = (storage.BASE_DIR / Path(path)).resolve()
        if (separate_document and session.path is not None and session.path.suffix.casefold() != '.py'
                and target.suffix.casefold() == '.py' and session._source_buffer is not None):
            moved_from = session.path
    else:
        category = script_session_category(session, settings)
        folder = script_category_directory(settings, category)
        if (session.path is not None and session.path.is_relative_to(folder.resolve())
                and storage.script_category_from_dir(session.path, settings) == category):
            folder = session.path.parent
        if (session.path is not None and session.path.suffix.casefold() == '.json'
                and session._source_buffer is not None and session._source_buffer.dirty):
            target = storage.available_script_path(session.script.name, folder, suffix='.py')
            moved_from = session.path
        else:
            target, moved_from = script_save_target(session.path, session.script.name, folder)
    return target, moved_from


def finish_script_move(session: ScriptSession, *, remap, persist_settings, refresh_library) -> None:
    assert session.pending_move is not None
    source, saved = session.pending_move
    try:
        if not saved.is_file():
            raise FileNotFoundError(f"移动目标不存在：{saved}")
        remap(source, saved)
        persist_settings()
        source.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        refresh_library()
        raise ValueError(f"已保存到新位置，保留旧脚本 {source}，可再次保存重试：{exc}") from exc
    session.pending_move = None


def remap_document_references(source: Path, saved: Path, *, workflow, library, modules,
                              sessions, hotkey_bindings, settings, modules_changed,
                              hotkeys_updated, workflow_changed, disk_remap=None) -> None:
    replacements = (disk_remap or script_references.remap_references_on_disk)(
        source, saved, library, workflow.path if workflow is not None else None,
    )
    if storage.remap_script_references(modules, replacements):
        modules_changed()
    seen = set()
    for session in sessions:
        if session is None or id(session) in seen:
            continue
        seen.add(id(session))
        storage.remap_script_references(session.actions, replacements)
        storage.remap_script_references(session.script.settings, replacements)
        session.history.remap_script_references(replacements)
    updated = storage.remap_hotkey_script_bindings(hotkey_bindings, source, saved)
    if updated:
        hotkeys_updated(updated)
    if workflow is not None and not workflow.is_python_source:
        workflow.history.remap_script_references(replacements)
        if storage.remap_script_references({"steps": workflow.steps}, replacements):
            if workflow.dirty:
                settings["workflow_draft"] = workflow.to_draft()
            workflow_changed()
