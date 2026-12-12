"""Print the same route ordinals consumed by native numbered action plans."""
import argparse
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / '.deps'), str(ROOT / 'src')]

from macroflow.execution.ssjj_numbered_route import route_slot_points
from macroflow.execution.ssjj_navigation_slots import ROUTE_SLOT_LABELS
from macroflow.execution.ssjj_navigation_resources import RESOURCE_INDEX, navigation_map_choices
from macroflow.core import storage


def main(argv=None):
    parser = argparse.ArgumentParser(description='列出脚本可用的节点编号；只读，不连接游戏。')
    parser.add_argument('map_id', type=int, nargs='?', help='地图编号，例如 100001（工业1）')
    parser.add_argument('--maps', action='store_true', help='列出已准备默认路网的地图名称和编号')
    parser.add_argument('--slot', type=int, choices=tuple(ROUTE_SLOT_LABELS), default=1,
                        help='1=路线1，2=路线2')
    args = parser.parse_args(argv)
    try:
        if args.maps:
            if args.map_id is not None:
                parser.error('--maps 与地图编号分开使用。')
            registry = json.loads((storage.BASE_DIR / RESOURCE_INDEX).read_text(encoding='utf8'))
            names = dict(navigation_map_choices())
            rows = [dict(map_id=int(key), name=names.get(int(key), f'地图 {key}'))
                    for key, spec in registry['maps'].items() if spec.get('graph_file')]
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return
        if args.map_id is None:
            parser.error('请指定地图编号；先用 --maps 查看名称和编号。')
        points, source_ids = route_slot_points(args.map_id, args.slot)
        if not points:
            raise ValueError('路线槽没有编号点，请先保存路线。')
    except (OSError, ValueError) as error:
        parser.error(str(error))
    rows = [dict(number=number, position=list(point),
                 **({'source_id': source_ids[number - 1]} if source_ids else {}))
            for number, point in enumerate(points, 1)]
    print(json.dumps(dict(map_id=args.map_id, route_slot=args.slot,
                         route=ROUTE_SLOT_LABELS[args.slot], points=rows), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
