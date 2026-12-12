"""Canonical script-directory classification without storage or presentation dependencies."""
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath


SCRIPT_SOURCE_SUFFIXES = (".py", ".txt")


def _path_parts(path: Path) -> tuple[str, ...]:
    """Match pathlib's lexical case rules without constructing parent paths."""
    return tuple(part.lower() for part in path.parts) if isinstance(path, PureWindowsPath) else path.parts


@dataclass(frozen=True, slots=True)
class ScriptCategoryIndex:
    """One ordered snapshot of category roots for lexical path classification."""

    roots: tuple[tuple[str, Path], ...]
    imported_labels: tuple[tuple[str, str], ...]
    _root_parts: tuple[tuple[str, tuple[str, ...]], ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, '_root_parts', tuple((category, _path_parts(root))
                                                    for category, root in self.roots))

    def category(self, resolved: Path) -> str:
        parts = _path_parts(resolved)
        for category, root in self._root_parts:
            if parts[:len(root)] == root:
                return category
        return ""

    def imported_category(self, resolved: Path, imports: Path) -> str:
        root = _path_parts(imports)
        if _path_parts(resolved)[:len(root)] == root:
            parts = resolved.parts[len(root):]
            if len(parts) >= 4 and parts[1] == "scripts":
                return next((key for key, label in self.imported_labels if label == parts[2]), "")
        return ""
