"""Install the exact exported Rift minimaps used by the route catalog."""

import hashlib
import json
import tempfile
from pathlib import Path


def prepare_minimaps(root: Path) -> int:
    catalog = root / 'src' / 'macroflow' / 'execution' / 'ssjj_rift_maps.json'
    maps = json.loads(catalog.read_text(encoding='utf-8'))
    exports = root / '研究' / 'SSJJ-map-analysis' / 'output' / 'maps'
    destination = root / '.deps' / 'ssjj-navmesh' / 'minimaps'
    images = {}
    for map_id, entry in maps.items():
        version = entry['version']
        source = exports / f'maps_map{map_id}' / version / entry['image']
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry['sha256']:
            raise ValueError(f'地图 {map_id} 的图片与投影配置不匹配')
        images[destination / f'{map_id}-{version}.png'] = data

    destination.mkdir(parents=True, exist_ok=True)
    for path, data in images.items():
        if path.is_file() and path.read_bytes() == data:
            continue
        with tempfile.NamedTemporaryFile(dir=destination, suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_bytes(data)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return len(images)


if __name__ == '__main__':
    count = prepare_minimaps(Path(__file__).resolve().parents[2])
    print(f'已准备 {count} 张次元裂隙小地图')
