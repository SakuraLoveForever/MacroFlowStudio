"""Current native collection data and deterministic compose/activate planning."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import zlib
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import urlopen
import xml.etree.ElementTree as ET
import tempfile
import time

ZONE = timezone(timedelta(hours=8))
TABLES = ('rpg_favorite', 'rpg_favorite_ability', 'rpg_favorite_classification',
          'rpg_favorite_catalog', 'storage_exchange', 'shop_compositePackItem')


def _rows(value):
    return list(value.values()) if isinstance(value, Mapping) else list(value)


def _verified_resource(path):
    path = Path(path)
    raw = path.read_bytes()
    expected = re.search(r'_([0-9a-f]{32})(?:\[\d+\])?\.bin$', path.name)
    if expected is None or hashlib.md5(raw).hexdigest() != expected[1]:
        raise ValueError(f'游戏配置文件哈希不符：{path.name}')
    return raw, hashlib.sha256(raw).hexdigest()


def _resource_amf(path):
    """Validate and unwrap the current local resource without decoding its AMF."""
    raw, digest = _verified_resource(path)
    decoded = bytearray(raw)
    key = b'3.1415'
    for index, offset in enumerate(range(91, len(decoded), 1024)):
        decoded[offset] ^= key[5 - index % 6]
    data = zlib.decompress(zlib.decompress(decoded))
    return data, digest


def read_resource(path):
    """Keep complete Py3AMF objects for the resource maintenance tools."""
    import pyamf
    data, digest = _resource_amf(path)
    return next(pyamf.decode(data, encoding=pyamf.AMF3)), digest


def _resource_digest(name):
    match = re.search(r'_([0-9a-f]{32})\.(?:bin|xml)$', name)
    if match is None:
        raise ValueError('当前游戏资源文件名没有有效的内容哈希')
    return match[1]


def _cached_resource(url, cache, digest, opener):
    name = urlsplit(url).path.rsplit('/', 1)[-1]
    if _resource_digest(name) != digest:
        raise ValueError('当前资源索引与文件名哈希不一致')
    target = cache / name
    if target.exists():
        raw = target.read_bytes()
    else:
        with opener(url, timeout=30) as response:
            raw = response.read()
    if hashlib.md5(raw).hexdigest() != digest:
        raise ValueError(f'游戏资源哈希不符：{name}')
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(raw)
        temporary.replace(target)
    return target


def _current_resources(pid, cache_dir, opener):
    import psutil
    if pid is None:
        from .lobby_rewards import lobby_pid
        pid = lobby_pid()
    if pid is None:
        raise RuntimeError('等待正在运行的游戏大厅以核对配置版本')
    paras = Path(psutil.Process(pid).exe()).parent / 'paras.dat'
    parameters = json.loads(paras.read_text(encoding='utf-8-sig'))
    original = urlsplit(parameters['resurl'])
    base = urlunsplit(('https', original.netloc, original.path.rstrip('/') + '/', '', ''))
    config_name = parameters['resConfigFileName']
    if re.fullmatch(r'res_config_[0-9a-f]{32}\.xml', config_name) is None:
        raise ValueError('当前大厅资源索引名称无效')
    cache = Path(cache_dir) if cache_dir is not None else Path(os.environ['LOCALAPPDATA']) / 'MacroFlowStudio/collection-resources'
    cache.mkdir(parents=True, exist_ok=True)
    config = _cached_resource(urljoin(base, 'config/' + config_name), cache,
                              _resource_digest(config_name), opener)
    document = ET.fromstring(config.read_bytes())
    paths = []
    for tag in ('gameDataBin', 'gameDataOtherBin'):
        node = document.find('.//' + tag)
        if node is None:
            raise ValueError(f'当前游戏资源索引缺少 {tag}')
        url = urljoin(base, node.attrib['url'])
        if urlsplit(url).scheme != 'https' or urlsplit(url).netloc != original.netloc:
            raise ValueError('游戏配置资源不属于当前大厅资源域名')
        paths.append(_cached_resource(url, cache, node.attrib['md5'], opener))
    return paths


def _decode_catalog_worker(paths, source, destination, connection):
    """Decode only resource files in a fresh process, never game/session objects."""
    try:
        try:
            from _macroflow_amf import extract_tables
        except ImportError as exc:
            raise RuntimeError('藏品原生解析模块未就绪；请运行 powershell -ExecutionPolicy Bypass '
                               '-File tools/build_native_amf.ps1。' + str(exc)) from exc
        tables = {}
        for path in paths:
            data, digest = _resource_amf(path)
            if digest != source[path]:
                raise ValueError('藏品资源解析期间文件内容已变化')
            tables.update(json.loads(extract_tables(data, list(TABLES))))
        with open(destination, 'w', encoding='utf-8') as output:
            json.dump(dict(source=source, tables=tables), output, ensure_ascii=False)
        connection.send(None)
    except Exception as exc:
        connection.send(f'{type(exc).__name__}: {exc}')
    finally:
        connection.close()


def _decode_catalog_process(paths, source, destination, stopped):
    """Return the exit code only when the child exits without a result."""
    spawn = multiprocessing.get_context('spawn')
    parent, child = spawn.Pipe(duplex=False)
    process = spawn.Process(target=_decode_catalog_worker,
                            args=(paths, source, str(destination), child), daemon=True)
    try:
        process.start()
        child.close()
        while True:
            if stopped is not None and stopped.is_set():
                raise InterruptedError('藏品自动合成激活已停止')
            if parent.poll(.02):
                try:
                    error = parent.recv()
                except EOFError:
                    process.join()
                    return process.exitcode
                if error is not None:
                    raise RuntimeError(f'藏品资源解析失败：{error}')
                return None
            if not process.is_alive():
                process.join()
                return process.exitcode
    finally:
        parent.close()
        child.close()
        if process.pid is not None:
            if process.is_alive():
                process.terminate()
            process.join()
            process.close()


def load_catalog(paths=None, *, pid=None, cache_dir=None, opener=None, stopped=None):
    """Validate current resources; reuse six derived tables or decode outside the UI process."""
    def check_stopped():
        if stopped is not None and stopped.is_set():
            raise InterruptedError('藏品自动合成激活已停止')

    def read_catalog(path):
        payload = json.loads(path.read_text('utf-8'))
        if payload['source'] != source:
            raise ValueError('藏品派生配置来源与当前资源不一致')
        return CollectionCatalog(payload['tables'], source=source)

    check_stopped()
    if paths is None:
        paths = _current_resources(pid, cache_dir, opener or urlopen)
    paths = [str(Path(path).resolve()) for path in paths]
    source = {path: _verified_resource(path)[1] for path in paths}
    # Version the derived format and bind it to the exact ordered source set.
    key = hashlib.sha256(json.dumps(list(source.items())).encode('utf-8')).hexdigest()
    cache = Path(cache_dir) if cache_dir is not None else Path(paths[0]).parent
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / f'collection-catalog-v1-{key}.json'
    check_stopped()
    if target.exists():
        catalog = read_catalog(target)
        check_stopped()
        return catalog
    with tempfile.NamedTemporaryFile(dir=cache, suffix='.tmp', delete=False) as output:
        temporary = Path(output.name)
    try:
        for attempt in range(2):
            check_stopped()
            exit_code = _decode_catalog_process(paths, source, temporary, stopped)
            if exit_code is None:
                break
            # The native allocator aborts with this Windows status under memory
            # pressure. Other crashes and normal decode errors are not retried.
            if attempt == 0 and exit_code & 0xffffffff == 0xc0000409:
                if stopped is not None:
                    stopped.wait(.1)
                else:
                    time.sleep(.1)
                continue
            raise RuntimeError(f'藏品资源解析进程异常退出：{exit_code} '
                               f'(0x{exit_code & 0xffffffff:08X})；'
                               '若系统内存不足，请释放内存后刷新重试')
        check_stopped()
        catalog = read_catalog(temporary)
        check_stopped()
        temporary.replace(target)
        return catalog
    finally:
        temporary.unlink(missing_ok=True)


def _stamp(value):
    # The native resource uses Beijing wall-clock dates, occasionally with 24:00.
    day, clock = value.split(' ')
    rollover = clock.startswith('24:')
    parsed = datetime.fromisoformat(day + ' ' + ('00:' + clock[3:] if rollover else clock))
    return (parsed.replace(tzinfo=ZONE) + timedelta(days=int(rollover))).timestamp()


def stock_amounts(items, *, now):
    """StorageBean.expiredTime is a millisecond Unix timestamp in this client."""
    amounts = defaultdict(int)
    for item in items:
        expires = item.get('expiredTime', 0)
        if expires and expires <= now * 1000:
            continue
        amounts[item['type'], item['tid']] += item['amount']
    return dict(amounts)


class CollectionCatalog:
    def __init__(self, tables, *, source=None):
        for name in TABLES:
            if not isinstance(tables.get(name), Mapping):
                raise ValueError(f'藏品配置表缺失：{name}')
        self.source = dict(source or {})
        self.classifications = sorted((dict(r) for r in tables['rpg_favorite_classification'].values()),
                                      key=lambda r: (r['order'], r['id']))
        self.directories = sorted((dict(r) for r in tables['rpg_favorite_catalog'].values()),
                                  key=lambda r: (r['order'], r['id']))
        self._directories = {r['id']: r for r in self.directories}
        self._classes = {r['id']: r for r in self.classifications}
        exchanges = {row['favoriteLine']: row for row in tables['storage_exchange'].values()
                     if row.get('favoriteLine') is not None}
        products = defaultdict(list)
        for row in tables['shop_compositePackItem'].values():
            if row.get('resultType') == 1:
                products[row['packId']].append(row)
        self.favorites = []
        for raw in tables['rpg_favorite'].values():
            if raw.get('isTemp'):
                continue  # Temporary activity favorites belong to a different activation set.
            row = dict(raw)
            ability = tables['rpg_favorite_ability'][str(raw['abilityId'])]
            if ability['num'] <= 0:
                raise ValueError(f'藏品激活材料不一致：{raw["id"]}')
            row['required'] = ability['num']
            row['activation_tid'] = ability['tid']
            row['recipe'] = None
            # exchangeLine is a separate probabilistic replacement, not synthesis.
            if raw.get('syntheticLine'):
                recipe = exchanges[raw['syntheticLine']]
                outputs = products[recipe['packId']]
                if (recipe.get('favoriteRate') != '100%' or len(outputs) != 1
                        or (outputs[0]['type'], outputs[0]['tid']) != (raw['type'], raw['tid'])
                        or outputs[0]['num'] <= 0):
                    raise ValueError(f'藏品合成产物未确定：{raw["id"]}')
                inputs = [(r['type'], r['tid'], r['amount']) for r in _rows(recipe['inputItems'])]
                if not inputs or any(amount <= 0 for _, _, amount in inputs):
                    raise ValueError(f'藏品合成材料无效：{raw["id"]}')
                row['recipe'] = dict(id=recipe['id'], inputs=inputs, output=outputs[0]['num'],
                                     starts_at=_stamp(recipe['startTime']), ends_at=_stamp(recipe['endTime']))
            directory = self._directories[row['catalogId']]
            row['classification_name'] = self._classes[row['classification']]['name']
            row['directory_name'] = directory['name']
            row['chapter_id'] = directory.get('parentDirectory', directory['id'])
            row['tier_order'] = directory['order']
            self.favorites.append(row)
        self.favorites.sort(key=lambda r: (self._classes[r['classification']]['order'],
                                           r['chapter_id'], r['tier_order'], r['order'], r['id']))
        self.by_id = {r['id']: r for r in self.favorites}
        self.by_item = {(r['type'], r['tid']): r for r in self.favorites}
        for row in self.favorites:
            row['directory_path'] = self.directory_path(row['id'])
        # Native resources are immutable for this catalog; retain their sorted
        # descendant membership instead of walking every favorite on each poll.
        self._directory_entries = {key: [] for key in self._directories}
        for row in self.favorites:
            current = row['catalogId']
            while current:
                self._directory_entries[current].append(row)
                current = self._directories[current].get('parentDirectory')

    def directory_path(self, favorite_id):
        """Use the favorite's native parent chain, excluding the synthetic All root."""
        current = self.by_id[favorite_id]['catalogId']
        names = []
        while current and current != 1:
            directory = self._directories[current]
            names.append(directory['name'])
            current = directory.get('parentDirectory')
        return ' / '.join(reversed(names))

    def select(self, *, classification=0, directory=0):
        if classification and classification not in self._classes:
            raise ValueError('藏品分类不存在')
        if directory and directory not in self._directories:
            raise ValueError('藏品目录不存在')
        entries = self._directory_entries[directory] if directory else self.favorites
        return [r for r in entries if not classification or r['classification'] == classification]

    def _roots(self, row, seen=()):
        key = row['type'], row['tid']
        recipe = row['recipe']
        if recipe is None or key in seen:
            return (key,)
        roots = set()
        for kind, tid, _ in recipe['inputs']:
            source = self.by_item.get((kind, tid))
            roots.update(self._roots(source, (*seen, key)) if source is not None else ((kind, tid),))
        return tuple(sorted(roots))

    def dependencies(self, row, seen=()):
        """All activation/recipe items reachable through a favorite's material chain."""
        key = row['type'], row['tid']
        items = {key, (3, row['activation_tid'])}
        if key in seen or row['recipe'] is None:
            return items
        for kind, tid, _ in row['recipe']['inputs']:
            items.add((kind, tid))
            source = self.by_item.get((kind, tid))
            if source is not None:
                items.update(self.dependencies(source, (*seen, key)))
        return items

    def next_action(self, active, amounts, *, now, classification=0, directory=0, deferred=(), blocked_items=()):
        selected = self.select(classification=classification, directory=directory)
        tiers = {}
        for row in selected:
            if row['classification'] == 11 and row['id'] not in active:
                group = row['chapter_id'], self._roots(row)
                tiers[group] = min(tiers.get(group, row['tier_order']), row['tier_order'])
        blocked_items = set(blocked_items)
        eligible = [r for r in selected if r['id'] not in active and not self.dependencies(r) & blocked_items
                    and (r['classification'] != 11
                    or r['tier_order'] == tiers[r['chapter_id'], self._roots(r)])]
        # Existing finished items always activate before spending any other materials.
        for row in eligible:
            if (amounts.get((row['type'], row['tid']), 0) >= 1
                    and amounts.get((3, row['activation_tid']), 0) >= row['required']
                    and ('activate', row['id']) not in deferred):
                return dict(kind='activate', favorite=row, count=1,
                            inputs=[(3, row['activation_tid'], row['required'])])

        def produce(row, seen=()):
            key = row['type'], row['tid']
            recipe = row['recipe']
            if (recipe is None or key in seen or not recipe['starts_at'] <= now <= recipe['ends_at']
                    or ('compose', recipe['id']) in deferred):
                return None
            if any((kind, tid) == key for kind, tid, _ in recipe['inputs']):
                return None  # Native drop-only records may contain a self-referencing 1:1 recipe.
            for kind, tid, amount in recipe['inputs']:
                source = self.by_item.get((kind, tid))
                if source is not None and source['id'] not in active:
                    return None
                if amounts.get((kind, tid), 0) < amount:
                    return produce(source, (*seen, key)) if source is not None else None
            return dict(kind='compose', favorite=row, count=1, inputs=recipe['inputs'])

        for row in eligible:
            action = produce(row)
            if action is not None:
                return action
        return None
