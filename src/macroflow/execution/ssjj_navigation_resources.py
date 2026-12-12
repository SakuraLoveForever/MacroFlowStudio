"""Map identities and locally prepared navigation resources for the room catalogue."""
from functools import cache
from hashlib import file_digest
import json
from pathlib import Path
import re

from macroflow.core import storage

from .ssjj_room_catalog import ROOM_CHANNELS, room_entries


MAP_EXPORTS = Path('研究/SSJJ-map-analysis/output/maps')
RESOURCE_INDEX = Path('.deps/ssjj-navigation-maps.json')


@cache
def navigation_map_choices():
    labels = {47: '丧尸围城', 109000: '摸金战场'}
    for category, _ in ROOM_CHANNELS:
        for entry in room_entries(category):
            if entry.map_id is not None:
                labels.setdefault(entry.map_id, entry.choice_label or entry.label)
    exports = storage.BASE_DIR / MAP_EXPORTS
    for folder in sorted(exports.glob('maps_map*')):
        number = folder.name.removeprefix('maps_map')
        if not number.isdecimal() or int(number) in labels:
            continue
        for metadata_path in folder.glob('*/metadata.json'):
            try:
                metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if metadata.get('bundle') == f'maps/map{int(number)}' and metadata.get('cache_hash') == metadata_path.parent.name:
                labels[int(number)] = f'地图 {int(number)}'
                break
    return tuple(labels.items())


@cache
def pinned_map_versions():
    path = Path(__file__).with_name('ssjj_rift_maps.json')
    versions = {int(key): value['version'] for key, value in json.loads(path.read_text(encoding='utf-8')).items()}
    versions.update({47: 'dcdbb6b964f42b5b58e26e7cf7cc910b', 109000: '2ddc41d0ddd89afdd4b05d5b069bfa94'})
    return versions


def map_resource_spec(map_id, *, root=None):
    if type(map_id) is not int or map_id <= 0:
        raise ValueError('请选择有效地图编号。')
    root = storage.BASE_DIR if root is None else Path(root)
    path = root / RESOURCE_INDEX
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('maps'), dict):
                raise ValueError('格式无效')
            spec = data['maps'].get(str(map_id))
        except (OSError, ValueError) as exc:
            raise ValueError(f'地图 {map_id} 的本机导航资源索引损坏：{exc}') from exc
        if not isinstance(spec, dict):
            raise ValueError(f'地图 {map_id} 尚未准备导航资源。')
    else:
        version = pinned_map_versions().get(map_id)
        if version is None:
            raise ValueError(f'地图 {map_id} 尚未准备导航资源。')
        spec = {'map_version': version}
    version = spec.get('map_version')
    if not isinstance(version, str) or not re.fullmatch('[0-9a-f]{32}', version):
        raise ValueError(f'地图 {map_id} {spec.get("geometry_error", "缺少当前地图版本的几何资源。")}')
    return spec


def geometry_relative_path(map_id, *, root=None):
    spec = map_resource_spec(map_id, root=root)
    folder = MAP_EXPORTS / f'maps_map{map_id}' / spec['map_version']
    subdir = spec.get('geometry_subdir', '')
    if subdir not in ('', 'navigation'):
        raise ValueError(f'地图 {map_id} 的派生几何目录无效。')
    return folder / subdir if subdir else folder


def file_hash(path):
    with Path(path).open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def navigation_resources(map_id, *, root=None, require_mesh=True):
    root = storage.BASE_DIR if root is None else Path(root)
    spec = map_resource_spec(map_id, root=root)
    folder = root / geometry_relative_path(map_id, root=root)
    geometry_path = folder / 'geometry.json'
    try:
        geometry = json.loads(geometry_path.read_text(encoding='utf-8'))
        source_folder = root / MAP_EXPORTS / f'maps_map{map_id}' / spec['map_version']
        metadata = json.loads((source_folder / 'metadata.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'地图 {map_id} {spec.get("geometry_error", "缺少可用的地图几何导出。")}') from exc
    if metadata.get('bundle') != f'maps/map{map_id}' or metadata.get('cache_hash') != spec['map_version']:
        raise ValueError(f'地图 {map_id} 的几何导出地图编号不匹配。')
    expected = spec.get('geometry_sha256')
    if expected and file_hash(geometry_path) != expected:
        raise ValueError(f'地图 {map_id} 的几何导出与导航资源版本不匹配。')
    mesh_file = Path(spec.get('mesh_file', f'.deps/ssjj-navmesh/{map_id}.navmesh'))
    if mesh_file.is_absolute() or '..' in mesh_file.parts or mesh_file.parts[:2] != ('.deps', 'ssjj-navmesh'):
        raise ValueError(f'地图 {map_id} 的导航网格路径无效。')
    mesh = root / mesh_file
    if require_mesh:
        if not mesh.is_file() or spec.get('mesh_error'):
            raise ValueError(f'地图 {map_id} {spec.get("mesh_error", "缺少导航网格，请准备地图导航资源。")}')
        expected = spec.get('mesh_sha256')
        if expected and file_hash(mesh) != expected:
            raise ValueError(f'地图 {map_id} 的导航网格版本不匹配。')
    return {'map_id': map_id, 'spec': spec, 'folder': folder, 'geometry': geometry,
            'metadata': metadata, 'image_folder': source_folder, 'mesh': mesh}
