"""Update on-disk references after a script is moved."""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from macroflow.core import storage
from macroflow.services.library import LibraryItem


def remap_references_on_disk(
    source: Path,
    saved: Path,
    library: Iterable[LibraryItem],
    workflow_path: Path | None,
) -> dict[Path, str]:
    """Remap saved documents and modules, then return the same mapping for the editor."""
    replacements = {source.resolve(): storage.display_path(saved)}
    paths = {item.path for item in library if item.kind in {"script", "workflow"}}
    paths.add(saved)
    if workflow_path is not None:
        paths.add(workflow_path)
    for path in sorted(paths):
        if path == source:
            continue
        if path.suffix.casefold() == ".json":
            storage.remap_script_references_in_file(path, replacements)
        elif path.suffix.casefold() == ".py":
            from macroflow.script_files import remap_action_plan_references

            remap_action_plan_references(path, replacements)
    storage.remap_module_script_references(replacements)
    return replacements
