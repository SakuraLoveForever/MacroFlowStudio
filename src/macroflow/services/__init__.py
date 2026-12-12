"""UI-independent services shared by the Qt front end and background tests."""

__all__ = [
    "ACTION_GROUPS",
    "ACTION_SPECS",
    "LibraryItem",
    "ScriptSession",
    "WorkflowSession",
    "action_defaults",
    "action_spec",
    "action_summary",
    "discover_library",
    "recognize_module_once",
    "validate_action",
]


def __getattr__(name: str):
    """Load a service only when a caller requests its public entry point."""
    if name in {"ACTION_GROUPS", "ACTION_SPECS", "action_defaults", "action_spec"}:
        from macroflow.core import action_catalog

        value = getattr(action_catalog, name)
    elif name in {"action_summary", "validate_action"}:
        from . import actions

        value = getattr(actions, name)
    elif name == "LibraryItem":
        from macroflow.core.library_model import LibraryItem

        value = LibraryItem
    elif name == "discover_library":
        from .library import discover_library

        value = discover_library
    elif name == "recognize_module_once":
        from .module_probe import recognize_module_once

        value = recognize_module_once
    elif name in {"ScriptSession", "WorkflowSession"}:
        from . import session

        value = getattr(session, name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
