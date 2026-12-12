"""Inspect one row-list recognition action on a saved image."""
from __future__ import annotations

from contextlib import redirect_stdout
import json
from pathlib import Path
import sys


def _diagnose_action(args) -> int:
    from .core import storage
    from .services.actions import validate_action

    try:
        script_path = storage.resolve_path(args.script)
        if script_path.suffix.lower() != '.json':
            raise ValueError('请选择保存为 JSON 的脚本。')
        script = storage.load_script(script_path)
        if not 1 <= args.row <= len(script.actions):
            raise ValueError(f'脚本没有第 {args.row} 行。')
        action = script.actions[args.row - 1]
        if not isinstance(action, dict) or action.get('type') != 'row_list_condition_click':
            raise ValueError(f'脚本第 {args.row} 行不是列表行条件点击动作。')
        problems = validate_action(action)
        if problems:
            raise ValueError(' '.join(problems))
        for side in ('left_condition', 'right_condition'):
            condition = action.get(side)
            if not isinstance(condition, dict) or str(condition.get('type', '')).strip() not in (
                    'image', 'text', 'number'):
                raise ValueError(f'{side} 需要图片、文字或数字条件。')
        image = Path(args.image).resolve()
        if not image.is_file():
            raise ValueError(f'图片不存在：{image}')
    except (OSError, ValueError, AttributeError, TypeError, OverflowError) as exc:
        print(f'无法诊断脚本第 {args.row} 行。{exc}', file=sys.stderr)
        return 2

    from cv2 import error as OpenCVError
    from .services.row_diagnostic import run_row_list_diagnostic

    try:
        with redirect_stdout(sys.stderr):
            result = run_row_list_diagnostic(action, image_path=str(image))
    except (OSError, ValueError, RuntimeError, OpenCVError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    payload = {key: value for key, value in result.items() if key != 'image_array'}
    print(json.dumps({**payload, 'script_row': args.row}, ensure_ascii=False))
    return 0


def add_action_diagnostics(commands, positive_int) -> None:
    diagnose = commands.add_parser('diagnose', help='用本地图片诊断列表行条件点击')
    diagnose.add_argument('script', metavar='SCRIPT', help='保存为 JSON 的脚本')
    diagnose.add_argument('--row', required=True, type=positive_int, metavar='N', help='脚本动作行号，从 1 开始')
    diagnose.add_argument('--image', required=True, metavar='SCREENSHOT', help='已保存的整屏图片')
    diagnose.set_defaults(handler=_diagnose_action)
