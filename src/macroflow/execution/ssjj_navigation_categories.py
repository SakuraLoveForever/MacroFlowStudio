"""Navigation map filters from the game-derived lobby catalogue.

Use the same client channel/map tables as room creation, not Zeus mission tasks.
The all-maps entry also retains local navigation exports outside those channels.
"""
from .ssjj_navigation_resources import navigation_map_choices
from .ssjj_room_catalog import ROOM_CHANNELS, room_entries, room_group_parent


def navigation_map_categories() -> tuple[tuple[str | None, str], ...]:
    """Return all maps followed by the game lobby channels in their source order."""
    return ((None, "全部地图"),) + ROOM_CHANNELS


def navigation_map_groups(category: str | None, parent_id: int | None = None) -> tuple[tuple[int, str], ...]:
    """Return real mode/chapter branches, or the submodes of a real parent.

    Keep the source order. Only parents used as actual race/sub-race settings
    are expanded; virtual XML grouping nodes do not become extra UI levels.
    """
    groups = {}
    for entry in room_entries(category):
        parent = room_group_parent(category, entry.group_id)
        if parent_id is None:
            group_id, label = parent or (entry.group_id, entry.group_label)
        elif parent is not None and parent[0] == parent_id:
            group_id, label = entry.group_id, entry.group_label
        else:
            continue
        groups.setdefault(group_id, label)
    return tuple(groups.items())


def navigation_maps_for_category(category: str | None = None,
                                 group_id: int | None = None) -> tuple[tuple[int, str], ...]:
    """Read channel membership from game data; retain canonical names and order.

    Rules/difficulties can repeat a map within a channel. Deduplicate only there;
    a map supported by multiple game channels remains selectable in each one.
    Maps outside the channel catalogue stay available through all maps.
    An optional mode/chapter ID restricts the list before deduplication; real
    parent modes include all their children in the original source order.
    """
    choices = navigation_map_choices()
    if category is None:
        return choices if group_id is None else ()
    names = dict(choices)
    map_ids = {}
    for entry in room_entries(category):
        if entry.map_id not in names:
            continue
        if group_id is not None and entry.group_id != group_id:
            parent = room_group_parent(category, entry.group_id)
            if parent is None or parent[0] != group_id:
                continue
        map_ids.setdefault(entry.map_id, names[entry.map_id])
    return tuple(map_ids.items())
