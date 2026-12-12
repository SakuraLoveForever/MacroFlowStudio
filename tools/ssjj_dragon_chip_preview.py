"""Preview the Dragon Rider chip preset from a local inventory CSV."""

import argparse
import csv
import json
from pathlib import Path
import sys


FIELDS = ("id", "color", "grade", "level")
PRESET = {"白": {"B", "C", "D"}, "绿": {"B", "C"}}
TARGET_LEVEL = 10


def build_preview(source):
    reader = csv.DictReader(source, strict=True)
    headers = reader.fieldnames or []
    if any(headers.count(field) != 1 for field in FIELDS):
        raise ValueError("CSV 表头必须包含且仅各出现一次 id, color, grade, level")

    candidates = []
    unmatched_count = 0
    for row in reader:
        chip_id, color, grade, level_text = ((row[field] or "").strip() for field in FIELDS)
        if None in row or not all((chip_id, color, grade, level_text)):
            raise ValueError(f"CSV 第 {reader.line_num} 行的字段数量有误或必填值为空")
        level = int(level_text) if level_text.isdecimal() else 0
        if level < 1:
            raise ValueError(f"CSV 第 {reader.line_num} 行的 level 必须是正整数")

        grade = grade.upper()
        if grade in PRESET.get(color, ()):
            candidates.append({
                "id": chip_id,
                "color": color,
                "grade": grade,
                "level": level,
                "levels_to_target": max(0, TARGET_LEVEL - level),
            })
        else:
            unmatched_count += 1

    return {
        "target_level": TARGET_LEVEL,
        "candidates": candidates,
        "unmatched_count": unmatched_count,
    }


def main():
    parser = argparse.ArgumentParser(description="预览白 B/C/D、绿 B/C 龙骑兵芯片距 10 级的差值")
    parser.add_argument("csv", type=Path, help="UTF-8 CSV，必需列为 id, color, grade, level")
    args = parser.parse_args()
    try:
        with args.csv.open(encoding="utf-8-sig", newline="") as source:
            report = build_preview(source)
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))

    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
