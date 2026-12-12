"""Canonical script-directory classification without storage or presentation dependencies."""
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ScriptCategoryIndex:
    """One ordered snapshot of category roots for lexical path classification."""

    roots: tuple[tuple[str, Path], ...]
    imported_labels: tuple[tuple[str, str], ...]

    def category(self, resolved: Path) -> str:
        for category, root in self.roots:
            if resolved.is_relative_to(root):
                return category
        return ""

    def imported_category(self, resolved: Path, imports: Path) -> str:
        if resolved.is_relative_to(imports):
            parts = resolved.relative_to(imports).parts
            if len(parts) >= 4 and parts[1] == "scripts":
                return next((key for key, label in self.imported_labels if label == parts[2]), "")
        return ""
