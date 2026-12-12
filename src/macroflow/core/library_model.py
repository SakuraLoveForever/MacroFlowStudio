"""Pure document-library values shared by discovery and source references."""
from dataclasses import dataclass
from pathlib import Path

from .script_paths import SCRIPT_SOURCE_SUFFIXES


@dataclass(frozen=True, slots=True)
class LibraryItem:
    kind: str
    path: Path
    name: str
    category: str = ""
    detail: str = ""

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.path}"


def is_script_name(reference: str) -> bool:
    """Bare names omit both the directory and the script file extension."""
    return (bool(reference) and "/" not in reference and "\\" not in reference
            and not Path(reference).drive
            and Path(reference).suffix.casefold() not in {".json", *SCRIPT_SOURCE_SUFFIXES})
