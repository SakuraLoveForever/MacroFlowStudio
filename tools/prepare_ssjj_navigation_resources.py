"""Prepare version-bound local NavMeshes and literal ZeusTool routes for catalogue maps."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from macroflow.core import storage
from macroflow.execution.ssjj_navigation_resources import (
    MAP_EXPORTS, RESOURCE_INDEX, file_hash, navigation_map_choices, pinned_map_versions,
)
from macroflow.execution.zeustool_routes import _script_lines, _source_text, _read_graph, _point_segments, _validate_graph


# 工业2原件32/37行明确开门，40行明确路线终点。其余flag6的周期字段尚未完整解码。
# 与该关可编辑 POINT_ROLES 一致；只为这个确切录制哈希赋予角色，不推断其他全6路线。
_RECORDED_POINT_ROLES = {
    (100002, 'abc193b15ca23d83203a47f3a85894f1b08c0cbfcef0d9779d7e01525d7f684f'):
        ('walk', 'walk', 'walk', 'walk', 'walk', 'gate', 'walk',
         'walk', 'walk', 'walk', 'gate', 'walk', 'walk', 'finish'),
    # 工业3原件34/49行开门，51行终点；额外flag6不是额外门。
    (100003, '894ffae3365a7484129dec942faaf35c637fd58af446438f2bdb17f10ff7b88d'):
        ('walk', 'walk', 'walk', 'walk', 'walk', 'walk', 'walk',
         'walk', 'walk', 'walk', 'gate', 'walk', 'walk', 'walk',
         'walk', 'walk', 'walk', 'walk', 'walk', 'walk', 'walk',
         'walk', 'walk', 'walk', 'walk', 'gate', 'walk', 'finish'),
}


def prepare_source_graph(sources, map_id, version, geometry, mesh, output):
    nodes, edges, provenance = [], [], []
    signatures = set()
    # Recorded paths remain partial, even when combined with a loaded graph.
    has_recorded_nodes = False
    for source in sources:
        path = Path(source['path'])
        digest = file_hash(path)
        if digest != source['source_sha256']:
            raise ValueError(f'源文件已改变，请重新盘点：{path.name}')
        lines, calls = _script_lines(_source_text(path))
        details = {'path': str(path), 'sha256': digest, 'bindings': source.get('confirmed_static_bindings', ())}
        provenance.append(details)
        if calls['mi_loadGraphStr']:
            raw_nodes, raw_edges, _, declared = _read_graph(lines, calls['mi_loadGraphStr'])
            if declared not in (None, map_id):
                raise ValueError(f'源图声明地图与 {map_id} 不一致')
            signature = json.dumps([list(raw_nodes.items()), raw_edges], sort_keys=True)
            if signature not in signatures:
                signatures.add(signature)
                ids = {node: len(nodes) + index for index, node in enumerate(raw_nodes)}
                nodes.extend({'id': ids[node], **dict(zip('xyz', point))} for node, point in raw_nodes.items())
                edges.extend({**edge, 'a': ids[edge['a']], 'b': ids[edge['b']]} for edge in raw_edges)
        for segment in _point_segments(lines):
            points = segment['points']
            roles = _RECORDED_POINT_ROLES.get((map_id, digest))
            if roles is not None and len(roles) != len(points):
                raise ValueError('录制角色与来源路点数量不一致。')
            start = len(nodes)
            nodes.extend({'id': start + index, **dict(zip('xyz', point['position']))}
                         for index, point in enumerate(points))
            if points:
                has_recorded_nodes = True
            # Each literal segment remains a separate directed component. An
            # unimplemented point flag remains an action-required edge.
            edges.extend({'a': start + index, 'b': start + index + 1, 'dir': 1,
                          'act': points[index]['flag'] | points[index + 1]['flag'], 'cost': -1,
                          'source_point_flags': [points[index]['flag'], points[index + 1]['flag']],
                          **({'source_point_roles': list(roles[index:index + 2])} if roles is not None else {})}
                         for index in range(len(points) - 1))
    if not nodes:
        return None
    graph = {'version': 2, 'upAxis': 'z', 'map': map_id, 'nodes': nodes, 'edges': edges, 'zones': []}
    _validate_graph(graph)
    storage._write_json(output, {'map_id': map_id, 'map_version': version,
                        'resource_hashes': [file_hash(mesh), file_hash(geometry / 'geometry.json')],
                        'sources': provenance, 'partial': has_recorded_nodes, 'graph': graph})
    return {'nodes': len(nodes), 'edges': len(edges), 'sources': len(provenance)}


def prepare_resources(root, manifest, inventory, *, workers=2, map_ids=None, report_path=None):
    official = {}
    for item in ET.parse(manifest).getroot().iter('AssetBundle'):
        name = item.attrib.get('name', '')
        if name.startswith('maps/map') and name.removeprefix('maps/map').isdecimal():
            official[int(name.removeprefix('maps/map'))] = item.attrib['md5']
    previous_path = root / RESOURCE_INDEX
    previous = json.loads(previous_path.read_text(encoding='utf-8')) if previous_path.is_file() else {'version': 1, 'maps': {}}
    labels = dict(navigation_map_choices())
    ids = set(labels)
    ids.update(int(path.name.removeprefix('maps_map')) for path in (root / MAP_EXPORTS).glob('maps_map*')
               if path.name.removeprefix('maps_map').isdecimal())
    if map_ids is not None:
        ids = set(map_ids)
    node = shutil.which('node')
    if node is None:
        raise RuntimeError('缺少 Node.js。')
    source_rows = inventory.get('sources', ()) if inventory else ()
    results = []

    def prepare_one(map_id):
        version = official.get(map_id)
        spec = {'label': labels.get(map_id, f'地图 {map_id}'), 'map_version': version}
        row = {'map_id': map_id, 'spec': spec}
        if version is None:
            spec['geometry_error'] = '当前官方清单没有对应地图包。'
            return row
        folder = root / MAP_EXPORTS / f'maps_map{map_id}' / version
        geometry = folder
        if not (geometry / 'geometry.json').is_file() and (folder / 'navigation/geometry.json').is_file():
            geometry = folder / 'navigation'
            spec['geometry_subdir'] = 'navigation'
        if not (geometry / 'geometry.json').is_file():
            spec['geometry_error'] = ('只有碰撞导出，尚无可用导航表面。' if folder.is_dir()
                                      else '缺少当前官方版本的地图导出。')
            return row
        try:
            meta = json.loads((folder / 'metadata.json').read_text(encoding='utf-8'))
            if meta.get('bundle') != f'maps/map{map_id}' or meta.get('cache_hash') != version:
                raise ValueError('地图导出身份与官方清单不一致')
            spec['geometry_sha256'] = file_hash(geometry / 'geometry.json')
            images = [item for item in meta.get('images', ()) if item.get('name') == 'map']
            if len(images) == 1 and (folder / images[0]['file']).is_file():
                spec['image_sha256'] = file_hash(folder / images[0]['file'])
            else:
                spec['chart_error'] = '缺少小地图图像。'
            if not meta.get('minimap_config'):
                spec['chart_error'] = '缺少小地图坐标配置。'
            old = previous.get('maps', {}).get(str(map_id), {})
            legacy = root / '.deps/ssjj-navmesh' / f'{map_id}.navmesh'
            if old.get('map_version') == version and old.get('geometry_sha256') == spec['geometry_sha256'] and old.get('mesh_file'):
                mesh = root / old['mesh_file']
                reuse = mesh.is_file() and file_hash(mesh) == old.get('mesh_sha256')
            elif pinned_map_versions().get(map_id) == version and legacy.is_file() and not spec.get('geometry_subdir'):
                mesh, reuse = legacy, True
            else:
                mesh = (root / '.deps/ssjj-navmesh/maps' / str(map_id) / version
                        / spec['geometry_sha256'] / f'{map_id}.navmesh')
                reuse = False
            if not reuse:
                mesh.parent.mkdir(parents=True, exist_ok=True)
                command = [node, str(root / 'tools/ssjj_navmesh/bake.mjs'), str(geometry), str(mesh)]
                completed = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', timeout=180,
                                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                row['bake'] = {'command': command, 'exit_code': completed.returncode,
                               'stdout': completed.stdout.strip(), 'stderr': completed.stderr.strip()}
                if completed.returncode:
                    spec['mesh_error'] = completed.stderr.strip() or '生成导航网格失败。'
                    return row
            if file_hash(geometry / 'geometry.json') != spec['geometry_sha256']:
                raise ValueError('生成期间几何资源已更新，请重新准备该地图。')
            spec['mesh_file'] = mesh.relative_to(root).as_posix()
            spec['mesh_sha256'] = file_hash(mesh)
            matched = [source for source in source_rows
                       if map_id in source.get('static_map_ids', ())
                       or any(item.get('map_id') == map_id and item.get('status') == 'version_and_resource_hash_valid'
                              for item in source.get('existing_imports', ()))]
            if matched:
                identity = [spec['geometry_sha256'], spec['mesh_sha256'],
                            *[source['source_sha256'] for source in matched]]
                digest = sha256(json.dumps(identity).encode()).hexdigest()
                graph_path = root / '.deps/ssjj-navgraphs/maps' / str(map_id) / version / digest / f'{map_id}.json'
                graph_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    graph = prepare_source_graph(matched, map_id, version, geometry, mesh, graph_path)
                except (OSError, ValueError) as exc:
                    spec['graph_error'] = str(exc)
                    return row
                if graph:
                    spec['graph_file'] = graph_path.relative_to(root).as_posix()
                    row['graph'] = graph
            row['ready'] = True
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            spec['mesh_error'] = str(exc)
        return row

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(prepare_one, map_id) for map_id in sorted(ids)]
        for future in as_completed(futures):
            row = future.result()
            results.append(row)
            print(json.dumps({'completed': len(results), 'total': len(ids), 'map_id': row['map_id'],
                              'ready': row.get('ready', False), 'error': row['spec'].get('mesh_error')
                              or row['spec'].get('geometry_error') or row['spec'].get('graph_error')}, ensure_ascii=False), flush=True)
            if report_path is not None:
                storage._write_json(report_path, {'results': results, 'completed': len(results), 'total': len(ids)})
    maps = dict(previous.get('maps', {})) if map_ids is not None else {}
    maps.update({str(row['map_id']): row['spec'] for row in results})
    # Every new mesh and source graph is complete before the index switches.
    # Versioned destinations keep the previously published resources intact.
    storage._write_json(previous_path, {'version': 1, 'manifest_sha256': file_hash(manifest), 'maps': maps})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--inventory', type=Path)
    parser.add_argument('--map-id', type=int, action='append')
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    inventory = json.loads(args.inventory.read_text(encoding='utf-8')) if args.inventory else None
    results = prepare_resources(storage.BASE_DIR, args.manifest, inventory, workers=args.workers,
                                map_ids=args.map_id, report_path=args.report)
    ready = sum(bool(row.get('ready')) for row in results)
    print(json.dumps({'ready': ready, 'total': len(results)}, ensure_ascii=False))
    return 0 if ready == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
