"""Group archived autoroutes with native documents installed for that stage."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
import re

from macroflow.core import storage
from .library import LibraryItem


@dataclass(frozen=True, slots=True)
class AutorouteStage:
    chapter: str
    name: str
    originals: tuple[Path, ...]
    native_choices: tuple[LibraryItem, ...]


def _natural_order(text: str) -> tuple:
    return tuple(int(part) if index % 2 else part.casefold()
                 for index, part in enumerate(re.split(r'(\d+)', text)))


def _has_actions(path: Path) -> bool:
    try:
        if path.suffix.lower() != '.py':
            return bool(storage.load_script(path, strict=True).actions)
        from macroflow.script_source import plan_call, plan_entry

        tree = storage.read_python_entry(path)
        entry = plan_entry(tree)
        if entry is None:
            return True
        _, call, _ = plan_call(tree, entry)
        return bool(call.args)
    except (OSError, SyntaxError, TypeError, ValueError):
        return False


def autoroute_catalog(
    library: Iterable[LibraryItem], root: Path | None = None,
) -> tuple[AutorouteStage, ...]:
    """Read archive folders and link only files already in the native script library.

    Original variants remain data paths. Native documents must be installed in
    this archive's 原生/<chapter>/<stage> directory.
    """
    root = Path(root) if root is not None else storage.SCRIPTS_DIR / '自动跑图'
    native_root = (root / '原生').resolve()
    originals = defaultdict(list)
    for path in (root / '原件').glob('*/*/*.lua'):
        if path.is_file():
            originals[path.parent.parent.name, path.parent.name].append(path)
    native = {
        item.path.resolve(): item for item in library
        if item.kind == 'script' and item.path.suffix.lower() in {'.json', *storage.SCRIPT_SOURCE_SUFFIXES}
        and item.path.is_file()
    }
    by_stage = defaultdict(list)
    for path, item in native.items():
        if path.is_relative_to(native_root):
            parts = path.relative_to(native_root).parts
            if len(parts) >= 2:
                by_stage[Path(*parts[:2])].append((path, item))
    result = []
    for (chapter, name), sources in sorted(
        originals.items(), key=lambda entry: _natural_order('/'.join(entry[0])),
    ):
        choices = [item for path, item in by_stage[Path(chapter, name)] if _has_actions(path)]
        result.append(AutorouteStage(
            chapter=chapter,
            name=name,
            originals=tuple(sorted(sources, key=lambda path: _natural_order(path.name))),
            native_choices=tuple(sorted(choices, key=lambda item: _natural_order(item.name + '/' + str(item.path)))),
        ))
    return tuple(result)
