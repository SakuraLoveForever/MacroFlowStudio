"""Diagnose SSJJ launcher, lobby and Unity battle updates without starting the game."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys

import psutil

from macroflow.execution.memory_plugin import MemoryPluginUnavailable, import_plugin
from macroflow.execution.process_close import named_processes
from macroflow.execution.ssjj_rift_catalog import STAGE_PRIORITY


# Reference bytes previously recorded in game-page-investigation.md,
# ssjj-aim-lock.md, research/ssjj-pve/2026-10-15-useful-fields.md, and
# research/2026-11-07-adventure-sweep-protocol.md. A match is static evidence.
REFERENCES = {
    'AirLobbyPreloader.exe': 'f59d1fb6a1d7410f58d596db82bac236539702e0e4755edd11cb94fba590815b',
    'Lobby.swf': '660dc3fb45ea37b8033a51f51de2910046aa36711835cde82eb4433a3aa73011',
    'UnityPlayer.dll': '99023e248f50b35ca5ce254d9567317603d32b85bd3df8dd916a68caf083a43f',
    'SSJJEntitas_Library.dll': '6c919a7fa5bbf98c4a475ca4c6f09319327ec475fe736010c6a6a0d4a60bb6dc',
    'SSJJ.Contract.dll': '4e25088059c86b9eeacfec34de722879753f2d9d6bac686b7c0d29342f76ad94',
}
LAUNCHER_FILES = ('WDlauncher.exe', 'HD_WDlauncher.exe', 'MicroClient64/MicroClient.exe')
LOBBY_FILES = ('Lobby/AirLobbyPreloader.exe', 'Lobby/AirLobbyPreloader.swf')
BATTLE_EXE = 'SSJJ_BattleClient_Unity.exe'
MONO_DLL = 'MonoBleedingEdge/EmbedRuntime/mono-2.0-bdwgc.dll'
BATTLE_FILES = (
    BATTLE_EXE, 'UnityPlayer.dll', MONO_DLL,
    f'{Path(BATTLE_EXE).stem}_Data/Managed/SSJJEntitas_Library.dll',
    f'{Path(BATTLE_EXE).stem}_Data/Managed/SSJJ.Contract.dll',
)
PROCESS_STAGES = {
    'wdlauncher.exe': 'launcher', 'hd_wdlauncher.exe': 'launcher', 'microclient.exe': 'launcher',
    'airlobbypreloader.exe': 'lobby', 'unitylobby.exe': 'lobby', BATTLE_EXE.casefold(): 'battle',
}
READ_ERRORS = (RuntimeError, OSError, LookupError, AttributeError, UnicodeError, struct.error, psutil.Error)


def _file_check(root, relative, stage, *, source=None, mono_checker=None):
    path = root / relative if source is None else source
    report = {'stage': stage, 'file': relative}
    expected = REFERENCES.get(Path(relative).name)
    if expected:
        report['reference_sha256'] = expected
    is_mono = path.name.casefold() == 'mono-2.0-bdwgc.dll'
    try:
        with path.open('rb') as stream:
            before = os.fstat(stream.fileno())
            if is_mono and mono_checker is not None:
                data = stream.read()
                digest = hashlib.sha256(data).hexdigest()
            else:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            after = path.stat()
            if (not os.path.samestat(before, after)
                    or (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size)):
                return dict(report, status='unavailable', reason='文件在读取期间被更新')
    except FileNotFoundError:
        return dict(report, status='missing')
    except OSError as exc:
        return dict(report, status='unavailable', reason=type(exc).__name__)
    report['sha256'] = digest
    report['status'] = 'fingerprinted' if expected is None else (
        'matches_reference' if expected == digest else 'changed'
    )
    if is_mono:
        if mono_checker is None:
            report.update(layout_status='not_checked', layout_reason='缺少本机内存插件的布局校验器')
        else:
            report['layout_status'] = 'matches_reference' if mono_checker(data) else 'changed'
    return report


def _battle_checks(process):
    checks = {
        'battle_map': {'status': 'not_checked'},
        'battle_position': {'status': 'not_checked'},
        'battle_outcome': {'status': 'not_checked'},
    }
    try:
        if not process.is_running():
            raise RuntimeError('战斗进程在绑定前退出')
        with import_plugin().SSJJReader() as reader:
            if reader.pid != process.pid or not process.is_running():
                raise RuntimeError('战斗进程在绑定期间变化')
            checks['battle_reader'] = {'status': 'observed'}
            try:
                map_id = reader.map_id()
                checks['battle_map'] = {'status': 'observed', 'map_id': map_id}
            except READ_ERRORS as exc:
                checks['battle_map'] = {'status': 'unavailable', 'reason': str(exc)}
                if not process.is_running():
                    raise RuntimeError('战斗进程在读取期间退出') from exc
                return checks
            try:
                pose = reader.snapshot_stable()
                checks['battle_position'] = {'status': 'observed'} if pose.map_id == map_id else {
                    'status': 'pending', 'reason': '战斗地图在读取期间变化',
                }
            except READ_ERRORS as exc:
                checks['battle_position'] = {'status': 'unavailable', 'reason': str(exc)}
            if map_id not in STAGE_PRIORITY:
                checks['battle_outcome']['reason'] = '当前地图不在已核对的裂隙章节'
            else:
                try:
                    outcome = reader.read_rift_outcome()
                    if reader.map_id() != map_id:
                        checks['battle_outcome'] = {'status': 'pending', 'reason': '战斗地图在读取期间变化'}
                    elif outcome is None:
                        checks['battle_outcome'] = {'status': 'pending', 'reason': '客户端尚未发布本局胜负'}
                    else:
                        checks['battle_outcome'] = {'status': 'observed', 'won': outcome}
                except READ_ERRORS as exc:
                    checks['battle_outcome'] = {'status': 'unavailable', 'reason': str(exc)}
            if not process.is_running():
                raise RuntimeError('战斗进程在读取期间退出')
    except READ_ERRORS as exc:
        return {
            'battle_reader': {'status': 'unavailable', 'reason': str(exc)},
            **{key: {'status': 'not_checked'} for key in checks if key != 'battle_reader'},
        }
    return checks


def _live_report(root):
    processes = {stage: [] for stage in ('launcher', 'lobby', 'battle')}
    battles = []
    for process in named_processes(set(PROCESS_STAGES)):
        try:
            path = Path(process.exe()).resolve()
            stage = PROCESS_STAGES.get(path.name.casefold())
            if not stage or not path.is_relative_to(root) or not process.is_running():
                continue
        except (psutil.Error, OSError):
            continue
        processes[stage].append({'pid': process.pid, 'file': path.relative_to(root).as_posix()})
        if stage == 'battle':
            battles.append(process)
    for group in processes.values():
        group.sort(key=lambda process: process['pid'])
    checks = {'lobby_protocol': {
        'status': 'not_checked', 'reason': '已识别的大厅进程无法证明房间与奖励协议，诊断不连接大厅',
    }}
    if len(battles) == 1:
        checks.update(_battle_checks(battles[0]))
    else:
        checks['battle_reader'] = {
            'status': 'unavailable' if battles else 'pending',
            'reason': '发现多个同安装目录的战斗进程' if battles else '未发现该安装目录的现有 Unity 对局',
        }
    return {'processes': processes, 'checks': checks}


def build_report(game_dir, *, live=False, lobby_swf=None):
    root = game_dir.resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    files = [_file_check(root, name, 'launcher') for name in LAUNCHER_FILES]
    files.extend(_file_check(root, name, 'lobby') for name in LOBBY_FILES)
    lobby_builds = sorted(p for p in (root / 'UnityLobby').glob('[0-9]*')
                          if p.name.isascii() and p.name.isdecimal() and p.is_dir())
    for build in lobby_builds:
        files.append(_file_check(root, (build / 'UnityLobby.exe').relative_to(root).as_posix(), 'lobby'))
    if lobby_swf is not None:
        files.append(_file_check(root, 'Lobby.swf', 'lobby_protocol_reference', source=lobby_swf))
    battle_builds = sorted(p for p in (root / 'battle').glob('*_64')
                           if re.fullmatch(r'[0-9]+_64', p.name) and p.is_dir())
    mono_checker = None
    if any((build / MONO_DLL).is_file() for build in battle_builds):
        try:
            mono_checker = getattr(import_plugin(), 'compatible_mono', None)
        except MemoryPluginUnavailable:
            pass
    for build in battle_builds:
        files.extend(_file_check(root, (build / name).relative_to(root).as_posix(), 'battle',
                                 mono_checker=mono_checker) for name in BATTLE_FILES)
    report = {'files': files}
    if live:
        report['live'] = _live_report(root)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_dir', type=Path, help='4399 安装目录')
    parser.add_argument('--lobby-swf', type=Path, help='可选，手工指定要与已核对大厅样本对照的文件')
    parser.add_argument('--live', action='store_true', help='只读核对该安装目录已存在的进程和 Unity 对局')
    args = parser.parse_args(argv)
    try:
        report = build_report(args.game_dir, live=args.live, lobby_swf=args.lobby_swf)
    except OSError as exc:
        parser.exit(1, f'无法读取游戏目录：{exc}\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
