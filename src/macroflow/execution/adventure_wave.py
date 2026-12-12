"""Read wave progress published by the JinWu battle HUD."""

import struct


def read_adventure_wave(reader):
    def sample(entities, check):
        for entity in entities:
            for component in reader.components(entity):
                if reader.classname(reader.classof(component)) != 'RpgTanlanJinWuComponent':
                    continue
                total_at = reader.field(component, 'TotalWave')
                current_at = reader.field(component, 'Wave')
                shown_at = reader.field(component, 'IsUIShow')
                start = min(total_at, current_at, shown_at)
                size = max(total_at + 4, current_at + 4, shown_at + 1) - start

                def read_values():
                    data = reader.read(start, size)
                    total, = struct.unpack_from('<i', data, total_at - start)
                    current, = struct.unpack_from('<i', data, current_at - start)
                    return current, total, data[shown_at - start]

                values = read_values()
                confirmed = read_values()
                check((entity,))
                current, total, shown = values
                if shown == 1 and 0 < current <= total and values == confirmed:
                    return current, total
                return None
        check()
        return None

    _, wave = reader._read_rift_context('gameRule', sample)
    return wave
