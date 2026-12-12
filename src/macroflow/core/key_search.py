"""Key/mouse action search helpers shared by the Tk and Qt editors.

Extracted from ``macroflow.ui.app.summaries`` so the Qt editor can use it
without importing the Tk UI package.
"""

from __future__ import annotations


def key_action_matches(
    action: dict, query: str = "", state: str = "all", query_kind: str = "",
) -> bool:
    """Return whether an input action matches a key/mouse query and state."""
    kind = str(action.get("type", ""))
    if kind not in {"key", "key_press", "mouse_button", "click", "repeat_click"}:
        return False
    normalized_kind = str(query_kind or "").strip().casefold()
    if normalized_kind not in {"", "key", "mouse"}:
        normalized_kind = ""
    is_mouse_action = kind in {"mouse_button", "click", "repeat_click"}
    if normalized_kind == "key" and is_mouse_action:
        return False
    if normalized_kind == "mouse" and not is_mouse_action:
        return False
    state_aliases = {
        "全部": "all", "按下": "down", "抬起": "up", "Press": "press",
    }
    normalized_state = state_aliases.get(str(state), str(state).casefold())
    if kind in {"key_press", "click", "repeat_click"}:
        action_state = "press"
    else:
        action_state = "down" if bool(action.get("down")) else "up"
    if normalized_state not in {"", "all"} and normalized_state != action_state:
        return False
    needle = str(query or "").strip().casefold()
    if not needle:
        return True
    if kind in {"mouse_button", "click", "repeat_click"}:
        button = str(action.get("button", "left")).strip().casefold()
        button_name = {
            "left": "左键", "right": "右键", "middle": "中键",
        }.get(button, button)
        if normalized_kind == "mouse":
            return needle in {button, button_name.casefold()}
        return needle in button or needle in button_name.casefold()
    name = str(action.get("name", "")).strip().casefold()
    vk = str(action.get("vk", "")).strip().casefold()
    if normalized_kind == "key":
        return needle in {name, vk}
    return needle in name or needle in vk


def set_matching_key_action_delays(
    actions: list[dict], query: str, state: str, delay_ms: int, query_kind: str = "",
) -> list[int]:
    """Set delay_ms for matching key actions and return their indices."""
    if not str(query or "").strip():
        return []
    delay = max(0, int(delay_ms))
    changed: list[int] = []
    for index, action in enumerate(actions):
        if key_action_matches(action, query, state, query_kind=query_kind):
            action["delay_ms"] = delay
            changed.append(index)
    return changed
