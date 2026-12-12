"""Validate countdown and roster samples from the local SSJJ reader."""

from .memory_plugin import plugin


def read_battle_state(reader, map_id):
    read = getattr(reader, 'read_rift_battle_state', None)
    if not callable(read):
        raise RuntimeError('本机 SSJJ 内存插件需要支持裂隙对局倒计时和在场人数读取')
    try:
        observed_map, (remaining, player_count) = read()
    except (plugin.SnapshotChanged, plugin.GameUnavailable):
        return None, None
    if observed_map != map_id:
        raise RuntimeError('地图已变化，停止裂隙导航')
    remaining = remaining if type(remaining) in (int, float) and 0 <= remaining <= 86400 else None
    player_count = player_count if type(player_count) is int and 1 <= player_count <= 64 else None
    return remaining, player_count
