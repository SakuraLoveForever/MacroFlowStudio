"""Read teammates from the native scoreboard and published minimap markers."""
from collections import Counter
from struct import unpack


def _list_snapshot(reader, address):
    if not address:
        return (), lambda: None

    def header():
        return (reader.ptr(reader.field(address, '_items')),
                reader.u32(reader.field(address, '_size')),
                reader.u32(reader.field(address, '_version')))

    array, size, version = header()
    if not 0 <= size <= 512 or (size and (not array or reader.u32(array + 24) < size)):
        raise RuntimeError('队友面板列表结构无效')
    entries = unpack(f'<{size}Q', reader.read(array + 32, size * 8)) if size else ()

    def check():
        if header() != (array, size, version):
            raise RuntimeError('队友面板在采样期间变化')

    return entries, check


def _team_names(own_name, sides):
    counts = Counter(name for side in sides for name in side if name)
    if not own_name or counts[own_name] != 1:
        return ()
    side = next(side for side in sides if own_name in side)
    return tuple(name for name in side if name and name != own_name and counts[name] == 1)


def _point(reader, item):
    point = unpack('<3f', reader.read(reader.field(item, '<Position>k__BackingField'), 12))
    return point if all(-1e8 < coord < 1e8 for coord in point) else None


def _visible_marker(reader, item):
    flags = tuple(reader.read(reader.field(item, f'<{name}>k__BackingField'), 1)
                  for name in ('MyTeam', 'IsBot', 'SceneObj', 'IsHideNameAndHp'))
    if flags == (b'\x01', b'\x00', b'\x00', b'\x00'):
        return reader.ptr(reader.field(item, '<Name>k__BackingField'))
    return None


def read_teammates(reader, pve, shared, read_string):
    """Snapshot only the local side and the coordinates the HUD already publishes."""
    local_slot = reader.static(reader.ui) + reader.fields(reader.ui)['MyPlayerEntity']
    local_player = reader.ptr(local_slot)
    own_info = pve.component_map(reader, local_player)['BasicInfoComponent']
    current_slot = reader.field(own_info, 'Current')
    current = reader.ptr(current_slot)
    name_slot = reader.field(current, '_playerName')
    own_name_ref = reader.ptr(name_slot)
    own_name = read_string(reader, own_name_ref)
    entities, check_entities = pve.context_entities(reader, shared, 'battleRoom')
    components = {}
    for entity in entities:
        for name, component in pve.component_map(reader, entity).items():
            if name in ('PlayerInfoComponent', 'MapInfoComponent'):
                if name in components:
                    raise RuntimeError('队友面板组件不唯一')
                components[name] = component

    roster = components['PlayerInfoComponent']
    checks = []
    name_checks = []

    def read_list(component, name):
        slot = reader.field(component, name)
        address = reader.ptr(slot)
        entries, check = _list_snapshot(reader, address)
        checks.append((slot, address, check))
        return entries

    sides = []
    for side in ('Team1', 'Team2'):
        names = []
        for entry in read_list(roster, side):
            if not entry or reader.classname(reader.classof(entry)) != 'OneKillInfoData':
                raise RuntimeError('队伍名单结构无效')
            slot = reader.field(entry, '_playerName')
            address = reader.ptr(slot)
            name_checks.append((slot, address))
            names.append(read_string(reader, address))
        sides.append(names)
    names = _team_names(own_name, sides)
    positions = {name: set() for name in names}
    if names and (minimap := components.get('MapInfoComponent')) is not None:
        for item in read_list(minimap, 'ImageList'):
            if not item or reader.classname(reader.classof(item)) != 'SmallMapImageComponent':
                continue
            name_ref = _visible_marker(reader, item)
            if not name_ref or (name := read_string(reader, name_ref)) not in positions:
                continue
            point = _point(reader, item)
            if point is not None and _visible_marker(reader, item) == name_ref:
                positions[name].add(point)

    check_entities()
    for slot, address, check in checks:
        if reader.ptr(slot) != address:
            raise RuntimeError('队友面板列表在采样期间变化')
        check()
    if any(reader.ptr(slot) != address for slot, address in name_checks):
        raise RuntimeError('队伍名单在采样期间变化')
    if (reader.ptr(local_slot) != local_player or reader.ptr(current_slot) != current
            or reader.ptr(name_slot) != own_name_ref):
        raise RuntimeError('本机角色在队友采样期间变化')
    return tuple((name, next(iter(points)) if len(points) == 1 else None)
                 for name, points in positions.items())
