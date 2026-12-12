"""Read the current Mojin growth panel and upgrade through its normal shortcuts."""
from __future__ import annotations

from dataclasses import dataclass
import struct
from time import monotonic

from macroflow.input.wininput import send_key


MAP_ID = 109000
PANEL_KEY = ord('P')
PANEL_TIMEOUT = 1.0
KEY_HOLD_SECONDS = .05
POLL_SECONDS = .04


@dataclass(frozen=True)
class GrowthState:
    panel_id: int
    visible: bool
    user_closed: bool
    gold: int
    levels: tuple[int, int]
    max_levels: tuple[int, int]
    need_golds: tuple[int, int]


def read_growth(reader, pve):
    shared_slot = reader.static(reader.contexts) + reader.fields(reader.contexts)['_sharedInstance']
    shared = reader.ptr(shared_slot)
    if not shared or reader.map_id() != MAP_ID:
        raise pve.SnapshotChanged('摸金升级状态不在当前地图')
    entities, check = pve.context_entities(reader, shared, 'gameRule')
    matches = [(entity, value) for entity in entities
               if (value := pve.component_map(reader, entity).get('MoJin2026Component'))]
    if len(matches) != 1:
        raise pve.SnapshotChanged('未读取到唯一的摸金升级组件')
    entity, component = matches[0]

    def scalar(name, fmt):
        return struct.unpack(fmt, reader.read(reader.field(component, name), struct.calcsize(fmt)))[0]

    def sample():
        arrays = []
        addresses = []
        for name in ('levels', 'maxLevels', 'needGolds'):
            address = reader.ptr(reader.field(component, name))
            if not address or reader.ptr(address + 24) != 4:
                raise pve.SnapshotChanged('摸金升级数组尚未就绪')
            addresses.append(address)
            arrays.append(struct.unpack('<4i', reader.read(address + 32, 16))[1:3])
        return (tuple(addresses), scalar('panelId', '<i'), scalar('growthPanelVisible', '<B'),
                scalar('userClosedPanel', '<B'), scalar('gold', '<i'), *arrays)

    first = sample()
    _, panel_id, visible, user_closed, gold, levels, max_levels, need_golds = first
    check((entity,))
    if (sample() != first or reader.ptr(shared_slot) != shared or reader.map_id() != MAP_ID
            or pve.component_map(reader, entity).get('MoJin2026Component') != component
            or visible not in (0, 1) or user_closed not in (0, 1) or panel_id < 0 or gold < 0
            or max_levels != (9, 3)
            or not all(0 <= level <= maximum for level, maximum in zip(levels, max_levels))
            or not all(cost >= 0 or (cost == -1 and level == maximum)
                       for cost, level, maximum in zip(need_golds, levels, max_levels))):
        raise pve.SnapshotChanged('摸金升级数据无效或在采样期间变化')
    check((entity,))
    return GrowthState(panel_id, bool(visible), bool(user_closed), gold, levels, max_levels, need_golds)


def _next_upgrade(state):
    for index, (level, maximum, cost) in enumerate(zip(state.levels, state.max_levels, state.need_golds)):
        if level < maximum:
            return index if 0 < cost <= state.gold else None
    return None


def _tap(key, wait, key_input=None):
    send = send_key if key_input is None else key_input
    try:
        send(key, True)
        wait(KEY_HOLD_SECONDS)
    finally:
        send(key, False)


def try_upgrade(read, allowed, wait, *, key_input=None):
    """Return the shortcut and its confirmed new level after at most one purchase.

    The caller supplies a same-battle guard, accepting an unlocked cursor only
    after our opening key, and a stop-aware wait. A transient read may return None.
    """
    if not allowed(False) or (initial := read()) is None or initial.visible:
        return None
    wanted = _next_upgrade(initial)
    if wanted is None or not allowed(False):
        return None
    _tap(PANEL_KEY, wait, key_input)

    opened_id = initial.panel_id + 1
    deadline = monotonic() + PANEL_TIMEOUT
    while monotonic() < deadline and allowed(True):
        opened = read()
        if opened is not None:
            if opened.panel_id == opened_id and opened.visible and not opened.user_closed:
                break
            if opened.panel_id != initial.panel_id or opened.visible:
                return None
        wait(POLL_SECONDS)
    else:
        return None

    current = opened
    try:
        if _next_upgrade(opened) != wanted or not allowed(True):
            return None
        _tap(ord('1') + wanted, wait, key_input)
        deadline = monotonic() + PANEL_TIMEOUT
        while monotonic() < deadline and allowed(True):
            current = read()
            if current is not None:
                if current.panel_id != opened_id:
                    return None
                if current.levels[wanted] == opened.levels[wanted] + 1:
                    return wanted + 1, current.levels[wanted]
                if not current.visible or current.user_closed:
                    return None
            wait(POLL_SECONDS)
        return None
    finally:
        needs_close = current is None or (current.panel_id == opened_id and current.visible)
        if needs_close and allowed(True):
            current = read()
            if (current is not None and current.panel_id == opened_id and current.visible
                    and not current.user_closed and allowed(True)):
                _tap(PANEL_KEY, wait, key_input)
