"""Find the daily artifact activity in a 4399 lobby resource version."""

from collections.abc import Mapping
from contextlib import ExitStack, contextmanager
from functools import lru_cache
import hashlib
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
import re
import ssl
from time import perf_counter
from traceback import extract_tb
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zlib

CDN = 'https://cdn.4399ssjj.com/s1/config/'
MANIFEST = re.compile(rb'res_config_([0-9a-f]{32})\.xml')
ACTIVITY_LIST = re.compile(r'config/activityList_([0-9a-f]{32})\.xml')
ACTIVITY_QUERY_SIZE = 128


class ArtifactCatalogError(ValueError):
    """An activity catalog step failed."""


@lru_cache(maxsize=1)
def _tls_context():
    context = ssl.create_default_context()
    context.set_alpn_protocols(['http/1.1'])
    if context.post_handshake_auth is not None:
        context.post_handshake_auth = True
    return context


@contextmanager
def _step(name, on_step):
    started = perf_counter()
    try:
        yield
    except (OSError, HTTPException, ValueError, ET.ParseError, zlib.error) as exc:
        if on_step is not None:
            elapsed_ms = round((perf_counter() - started) * 1000, 3)
            frame = next(frame for frame in reversed(extract_tb(exc.__traceback__)) if frame.filename == __file__)
            on_step({'step': name, 'ok': False, 'elapsed_ms': elapsed_ms,
                     'error_type': type(exc).__name__, 'error': str(exc),
                     'file': frame.filename, 'line': frame.lineno, 'function': frame.name})
        raise ArtifactCatalogError(str(exc)) from exc
    else:
        if on_step is not None:
            on_step({'step': name, 'ok': True, 'elapsed_ms': round((perf_counter() - started) * 1000, 3)})


def _load_resource(connection, path, digest):
    connection.request('GET', path)
    with connection.getresponse() as response:
        if not 200 <= response.status < 300:
            raise HTTPException(f'HTTP {response.status}')
        data = response.read()
    if hashlib.md5(data).hexdigest() != digest:
        raise ValueError('大厅活动资源校验失败')
    return data


def _candidate_ids(xml, label='神器精华免费领'):
    return tuple(sorted({
        int(activity_id)
        for group in ET.fromstring(xml)
        if group.findtext('btnIndex') == label and group.findtext('isTabShow') == '2'
        for activity_id in group.findtext('activity', '').split('|')
    }, reverse=True))


def fetch_artifact_candidates(version, *, label='神器精华免费领', on_step=None):
    """Resolve one resource version without reading a game process or using the cache."""
    with ExitStack() as resources:
        with _step('download_manifest', on_step):
            cdn = urlsplit(CDN)
            if cdn.scheme == 'https':
                connection = HTTPSConnection(cdn.hostname, cdn.port, timeout=8, context=_tls_context())
            else:
                connection = HTTPConnection(cdn.hostname, cdn.port, timeout=8)
            resources.callback(connection.close)
            manifest = _load_resource(connection, f'{cdn.path}res_config_{version}.xml', version)
        with _step('parse_manifest', on_step):
            resource = ET.fromstring(manifest).find('.//activityListXML')
            match = ACTIVITY_LIST.fullmatch(resource.get('url', '')) if resource is not None else None
            if match is None:
                raise ValueError('大厅配置缺少活动目录')
            digest = match[1]
        with _step('download_catalog', on_step):
            encoded = bytearray(_load_resource(connection, f'{cdn.path}activityList_{digest}.xml', digest))
    with _step('decode_catalog', on_step):
        key = b'3.1415'
        for index, offset in enumerate(range(91, len(encoded), 1024)):
            encoded[offset] ^= key[5 - index % 6]
        return _candidate_ids(zlib.decompress(encoded), label)


@lru_cache(maxsize=4)
def _load_artifact_candidates(version, label='神器精华免费领'):
    return fetch_artifact_candidates(version, label=label)


def daily_artifact_candidates(lobby_pid, *, label='神器精华免费领'):
    import psutil

    try:
        install = Path(psutil.Process(lobby_pid).exe()).parent.parent
        versions = MANIFEST.findall((install / 'myeasylog2.log').read_bytes())
        if not versions:
            raise ValueError('游戏启动日志缺少大厅资源版本')
        return _load_artifact_candidates(versions[-1].decode('ascii'), label)
    except (OSError, ValueError, ET.ParseError, zlib.error, psutil.Error) as exc:
        raise ValueError(f'{label}活动目录读取失败：{exc}') from exc


def free_makeup_card_id(row, epoch):
    """Accept a current free makeup-card activity with reward-only actions."""
    if not isinstance(row, Mapping) or row.get('pay') is not None:
        return None
    activity_id, window = row.get('id'), row.get('logicTimeRange')
    if (type(activity_id) is not int or not isinstance(window, Mapping)
            or window.get('type') != 'continuous'):
        return None
    start, end = window.get('startTime'), window.get('endTime')
    if not (type(start) in (int, float) and type(end) in (int, float) and start <= epoch <= end):
        return None
    actions, conditions = row.get('actions'), row.get('logicConditions')
    if (not isinstance(actions, (list, tuple)) or not actions
            or not all(isinstance(action, Mapping) and action.get('type') == 'sendPack' for action in actions)
            or not isinstance(conditions, (list, tuple)) or not conditions):
        return None
    return activity_id


def free_activity_id(row, epoch):
    """Accept only the current reward-only action with a once-per-day counter."""
    if not isinstance(row, Mapping) or row.get('name') not in ('神器碎片免费领', '神器精华免费领'):
        return None
    action_id, window = row.get('id'), row.get('logicTimeRange')
    if (type(action_id) is not int or row.get('pay') is not None or not isinstance(window, Mapping)
            or window.get('type') != 'continuous'):
        return None
    start, end = window.get('startTime'), window.get('endTime')
    if not (type(start) in (int, float) and type(end) in (int, float) and start <= epoch <= end):
        return None
    actions, conditions = row.get('actions'), row.get('logicConditions')
    if not (isinstance(actions, (list, tuple)) and len(actions) == 1
            and isinstance(conditions, (list, tuple)) and len(conditions) == 1):
        return None
    action, condition = actions[0], conditions[0]
    if not (isinstance(action, Mapping) and action.get('type') == 'sendPack'
            and isinstance(condition, Mapping)):
        return None
    period = condition.get('timeRange')
    if (isinstance(period, Mapping) and period.get('type') == 'today'
            and condition.get('type') == 'constant' and condition.get('dataType') == 7
            and condition.get('subDataType') == action_id and condition.get('operator') == '<'
            and condition.get('compareValue') == 1):
        return action_id
    return None
