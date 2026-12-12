"""Inspect saved failures and run offline recognition and motion diagnostics."""
from __future__ import annotations

from functools import partial
import json
import logging
from pathlib import Path
import re


_RUN_ID = re.compile(r'[0-9a-f]{32}')


def _failure_directories():
    from .core import storage

    root = storage.BASE_DIR / 'logs'
    return root / 'execution-failures', root / 'daily-reward-failures'


def _latest_failure_path():
    candidates = [
        path for directory in _failure_directories() for path in directory.glob('*.json')
        if _RUN_ID.fullmatch(path.stem) and path.is_file()
    ]
    if not candidates:
        raise FileNotFoundError('没有已保存的故障记录。')
    return max(candidates, key=lambda path: (path.stat().st_mtime_ns, path.name)).resolve()


def _inspect_failure_path(source):
    run_id = source.lower()
    if _RUN_ID.fullmatch(run_id):
        for directory in _failure_directories():
            path = directory / f'{run_id}.json'
            if path.is_file():
                return path
        raise FileNotFoundError(f'未找到运行编号 {run_id} 的故障记录。')
    return Path(source)


def _read_failure(path):
    from .core.run_diagnostics import EXECUTION_FAILURE_FORMAT
    from .execution.receipt_replay import DAILY_REWARD_FAILURE_FORMAT

    with path.open(encoding='utf-8-sig') as source:
        record = json.load(source)
    if not isinstance(record, dict) or record.get('format') not in (
        EXECUTION_FAILURE_FORMAT, DAILY_REWARD_FAILURE_FORMAT,
    ):
        raise ValueError('文件不是 MacroFlow 故障记录。')
    return record


def _latest(_args, on_step):
    from .core.run_diagnostics import run_step

    path = run_step(on_step, 'locate_failure', _latest_failure_path)
    return run_step(on_step, 'read_failure', _read_failure, path) | {'path': str(path)}


def _inspect(args, on_step):
    from .core.run_diagnostics import run_step

    path = run_step(on_step, 'locate_failure', _inspect_failure_path, args.source)
    return run_step(on_step, 'read_failure', _read_failure, path)


def _ocr(args, on_step):
    from .execution.recognition_replay import replay_ocr

    logger = logging.getLogger('RapidOCR')
    previous = logger.disabled
    # Keep the offline command's stderr as JSONL even during model initialization.
    logger.disabled = True
    try:
        return replay_ocr(args.image, region=args.region, expected=args.expected, match_mode=args.match_mode,
                          on_step=on_step)
    finally:
        logger.disabled = previous


def _navigation(args, on_step):
    from .execution.motion_replay import replay_navigation

    return replay_navigation(args.path, args.target, algorithm=args.algorithm, on_step=on_step)


def _aim(args, on_step):
    from .execution.motion_replay import replay_aim

    return replay_aim(args.path, on_step=on_step)


def _run_diagnostic(args, *, step_output):
    with step_output('project-diagnostics', getattr(args, 'save_logs', False),
                     diagnostic=args.diagnostic) as on_step:
        try:
            result = args.diagnostic_action(args, on_step)
        except (OSError, ValueError, OverflowError, RuntimeError):
            return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


def add_project_diagnostics(parser, step_output):
    commands = parser.add_subparsers(dest='diagnostic', required=True)
    parser.set_defaults(handler=partial(_run_diagnostic, step_output=step_output))

    latest = commands.add_parser('latest', help='查看最近的已保存故障记录')
    latest.set_defaults(diagnostic_action=_latest)
    inspect = commands.add_parser('inspect', help='按运行编号或文件查看故障记录')
    inspect.add_argument('source', help='完整运行编号或本地 JSON 文件')
    inspect.set_defaults(diagnostic_action=_inspect)

    ocr = commands.add_parser('ocr', help='在本地图片上复现文字识别')
    ocr.add_argument('image', type=Path, help='已保存的图片')
    ocr.add_argument('--region', nargs=4, type=int, metavar=('LEFT', 'TOP', 'WIDTH', 'HEIGHT'))
    ocr.add_argument('--expected', default='', help='期望文字')
    ocr.add_argument('--match-mode', choices=('contains', 'equals'), default='contains')
    ocr.set_defaults(diagnostic_action=_ocr)

    navigation = commands.add_parser('navigation', help='计算记录位置到目标的转向和到达判定')
    navigation.add_argument('path', type=Path, help='战斗回放 JSON 文件')
    navigation.add_argument('--target', nargs=3, type=float, required=True, metavar=('X', 'Y', 'Z'))
    navigation.add_argument('--algorithm', choices=('astar', 'dijkstra'), default='astar')
    navigation.set_defaults(diagnostic_action=_navigation)

    aim = commands.add_parser('aim', help='在记录帧上复现目标选择和视角误差')
    aim.add_argument('path', type=Path, help='瞄准帧 JSON 文件')
    aim.set_defaults(diagnostic_action=_aim)
    for command in (ocr, navigation, aim):
        command.add_argument('--save-logs', action='store_true', help='保存步骤到 logs/project-diagnostics/')
