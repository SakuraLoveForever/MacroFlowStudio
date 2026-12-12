"""Print the converted battle-input plan for a saved JSON script."""

import argparse
import json
import sys
from pathlib import Path

from macroflow.execution.ssjj_background_replay import convert_battle_replay


def main(argv=None):
    parser = argparse.ArgumentParser(description='离线查看 JSON 脚本的战斗后台输入转换结果')
    parser.add_argument('script', type=Path, help='普通录制或脚本的 JSON 文件')
    script = parser.parse_args(argv).script
    if script.suffix.lower() != '.json':
        parser.error('请选择 JSON 脚本文件。')
    try:
        # Read the source rows directly so reporting uses the original indices.
        data = json.loads(script.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict) or not isinstance(data.get('actions'), list):
            raise ValueError('JSON 脚本必须包含动作数组。')
        plan = convert_battle_replay(data['actions'])
    except (OSError, ValueError) as exc:
        parser.exit(2, f'{exc}\n')
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
