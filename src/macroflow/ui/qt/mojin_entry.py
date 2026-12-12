"""Shared authoring entry for the existing internal Mojin script."""
from pathlib import Path

MOJIN_SCRIPT_PATH = "scripts/python/摸金战场.py"
MOJIN_LABEL = "摸金战场（内部验证）"


def is_mojin_script(path: str) -> bool:
    return Path(path.replace("\\", "/")).parts[-3:] == Path(MOJIN_SCRIPT_PATH).parts
