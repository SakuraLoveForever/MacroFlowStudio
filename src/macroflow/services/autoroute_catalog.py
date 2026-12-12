"""Group archived autoroutes with native documents installed for that stage."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
import re

from macroflow.core import storage
from .library import LibraryItem, _check_cancelled


@dataclass(frozen=True, slots=True)
class AutorouteStage:
    chapter: str
    name: str
    originals: tuple[Path, ...]
    native_choices: tuple[LibraryItem, ...]


def _natural_order(text: str) -> tuple:
    return tuple(int(part) if index % 2 else part.casefold()
                 for index, part in enumerate(re.split(r'(\d+)', text)))


def _has_actions(path: Path, cancelled=None) -> bool:
    _check_cancelled(cancelled)
    try:
        if path.suffix.lower() != '.py':
            result = bool(storage.load_script(path, strict=True).actions)
        else:
            from macroflow.script_metadata import plan_call, plan_entry

            tree = storage.read_python_entry(path)
            entry = plan_entry(tree)
            if entry is None:
                result = True
            else:
                _, call, _ = plan_call(tree, entry)
                result = bool(call.args)
    except InterruptedError:
        raise
    except (OSError, SyntaxError, TypeError, ValueError):
        result = False
    _check_cancelled(cancelled)
    return result


def autoroute_catalog(
    library: Iterable[LibraryItem], root: Path | None = None, *, cancelled=None,
) -> tuple[AutorouteStage, ...]:
    """Read archive folders and link only files already in the native script library.

    Original variants remain data paths. Native documents must be installed in
    this archive's 原生/<chapter>/<stage> directory.
    """
    _check_cancelled(cancelled)
    root = Path(root) if root is not None else storage.SCRIPTS_DIR / '自动跑图'
    native_root = (root / '原生').resolve()
    originals = defaultdict(list)
    for path in (root / '原件').glob('*/*/*.lua'):
        _check_cancelled(cancelled)
        if path.is_file():
            originals[path.parent.parent.name, path.parent.name].append(path)
        _check_cancelled(cancelled)
    native = {}
    for item in library:
        _check_cancelled(cancelled)
        if (item.kind == 'script' and item.path.suffix.lower() in {'.json', *storage.SCRIPT_SOURCE_SUFFIXES}
                and item.path.is_file()):
            native[item.path.resolve()] = item
        _check_cancelled(cancelled)
    by_stage = defaultdict(list)
    for path, item in native.items():
        _check_cancelled(cancelled)
        if path.is_relative_to(native_root):
            parts = path.relative_to(native_root).parts
            if len(parts) >= 2:
                by_stage[Path(*parts[:2])].append((path, item))
    result = []
    for (chapter, name), sources in sorted(
        originals.items(), key=lambda entry: _natural_order('/'.join(entry[0])),
    ):
        _check_cancelled(cancelled)
        choices = [item for path, item in by_stage[Path(chapter, name)] if _has_actions(path, cancelled)]
        result.append(AutorouteStage(
            chapter=chapter,
            name=name,
            originals=tuple(sorted(sources, key=lambda path: _natural_order(path.name))),
            native_choices=tuple(sorted(choices, key=lambda item: _natural_order(item.name + '/' + str(item.path)))),
        ))
    _check_cancelled(cancelled)
    return tuple(result)
