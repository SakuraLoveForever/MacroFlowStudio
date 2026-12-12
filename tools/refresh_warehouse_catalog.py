"""Extract real packName labels from two explicitly selected local game cache files.

Uses the project's existing optional Py3AMF dependency; never starts the game,
attaches a process, downloads resources, or reads login/session payloads.
"""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from macroflow.execution.collection_catalog import read_resource


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game_data", type=Path)
    parser.add_argument("game_data_other", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    tables = {}
    sources = {}
    for path in (args.game_data, args.game_data_other):
        data, checksum = read_resource(path)
        tables.update(data)
        sources[path.name] = checksum
    ordinary = dict(tables["shop_pack"])
    ordinary.update(tables["shop_pack_v2"])
    catalog = {
        "source": {"files_sha256": sources, "field": "packName",
                   "ordinary_table": "shop_pack + shop_pack_v2", "rune_table": "shop_runes_pack"},
        "4": {str(key): row["packName"] for key, row in ordinary.items()},
        "21": {str(key): row["packName"] for key, row in tables["shop_runes_pack"].items()},
    }
    if any(not isinstance(name, str) or not name.strip()
           for kind in ("4", "21") for name in catalog[kind].values()):
        raise ValueError("Game resource contains an empty packName")
    payload = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    args.output.write_bytes(gzip.compress(payload, mtime=0))
    print(f"Ordinary packs: {len(catalog['4'])}; rune packs: {len(catalog['21'])}")


if __name__ == "__main__":
    main()
