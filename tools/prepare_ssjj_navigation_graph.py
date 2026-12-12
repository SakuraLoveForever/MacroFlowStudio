"""Prepare local Dijkstra resources from a statically parsed ZeusTool source graph."""
import argparse
import json
from pathlib import Path

from macroflow.execution.ssjj_navigation_planner import prepare_navigation_graph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--map-id', required=True, type=int)
    parser.add_argument('--map-version', required=True)
    args = parser.parse_args()
    result = prepare_navigation_graph(args.source, map_id=args.map_id, map_version=args.map_version)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
