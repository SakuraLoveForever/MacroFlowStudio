"""Inspect ZeusTool queue identities and saved scheduling fields offline."""

import configparser
import json
from pathlib import Path
import re
import stat
import struct
import zlib

from . import ssjj_room_catalog
from .adventure_rooms import load_catalog
from .ssjj_rift_catalog import CHAPTERS, DIFFICULTIES


_MISSION_MASK = b"msj2026#"
_MISSION_HEADER = struct.Struct("<4sII")
_SOURCE_LIMIT = 1024 * 1024
_CATALOG_LIMIT = 4 * 1024 * 1024
_QUEUE_ROW_LIMIT = 4096
_ROUTE_ENTRY_LIMIT = 8192
_ROUTE_PREFIX = "[自动跑图]"
_MAX_SIGNED_INT32 = 0x7fffffff
_SAVED_PROGRESS = re.compile(r"([0-9]{1,10})/([0-9]{1,10})\[([0-9]{1,10})s\]")


def _read_bytes(path: Path) -> bytes:
    if not path.is_file():
        raise ValueError(f"没有找到文件：{path.name}")
    with path.open("rb") as handle:
        data = handle.read(_SOURCE_LIMIT + 1)
    if len(data) > _SOURCE_LIMIT:
        raise ValueError(f"{path.name} 超过 1 MiB 读取限制。")
    return data


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("JSON 对象中有重复字段。")
    return fields


def _invalid_constant(_value):
    raise ValueError("JSON 数值必须为有限值。")


def _read_json(data: bytes, label: str):
    try:
        return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_fields,
                          parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{label} 不是有效的 JSON。") from exc


def _valid_label(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 255 and value.isprintable()


def _read_missions(path: Path):
    packed = _read_bytes(path)
    if len(packed) < _MISSION_HEADER.size:
        raise ValueError("mission.dat 缺少 MSJ1 文件头。")
    data = bytes(value ^ _MISSION_MASK[index % len(_MISSION_MASK)] for index, value in enumerate(packed))
    magic, size, crc = _MISSION_HEADER.unpack_from(data)
    if magic != b"MSJ1" or not 0 < size <= _CATALOG_LIMIT:
        raise ValueError("mission.dat 文件头无效或声明大小超限。")
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(data[_MISSION_HEADER.size:], max_length=size + 1)
    except zlib.error as exc:
        raise ValueError("mission.dat 压缩流无效。") from exc
    if (not decoder.eof or decoder.unused_data or decoder.unconsumed_tail
            or len(raw) != size or zlib.crc32(raw) != crc):
        raise ValueError("mission.dat 大小、压缩流结尾或 CRC 校验失败。")

    catalog = _read_json(raw, "mission.dat")
    invalid = "mission.dat 目录结构无效。"
    if not isinstance(catalog, dict):
        raise ValueError(invalid)
    missions = {}
    for group, levels in catalog.items():
        if not _valid_label(group) or not isinstance(levels, dict):
            raise ValueError(invalid)
        for level, difficulties in levels.items():
            if not _valid_label(level) or not isinstance(difficulties, dict):
                raise ValueError(invalid)
            for difficulty, entry in difficulties.items():
                if (not _valid_label(difficulty) or not isinstance(entry, dict)
                        or set(entry) not in ({"eid", "aid"}, {"eid", "aid", "mode"})):
                    raise ValueError(invalid)
                if any(type(value) is not int or not 0 <= value <= _MAX_SIGNED_INT32 for value in entry.values()):
                    raise ValueError(invalid)
                missions[group, level, difficulty] = entry["eid"], entry["aid"]
    return missions


def _is_link(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _route_assets(root: Path):
    index = {}
    pending = [root]
    seen = 0
    while pending:
        folder = pending.pop()
        try:
            info = folder.lstat()
        except FileNotFoundError:
            continue
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            continue
        for path in folder.iterdir():
            seen += 1
            if seen > _ROUTE_ENTRY_LIMIT:
                raise ValueError("自动跑图目录超出扫描条目限制。")
            info = path.lstat()
            if _is_link(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and path.suffix.casefold() == ".txt":
                index.setdefault(path.stem.casefold(), []).append(path)
    return index


def _checked_indexed_route(path: Path, root: Path) -> Path | None:
    try:
        if not path.is_relative_to(root):
            return None
        info = path.lstat()
        if _is_link(info) or not stat.S_ISREG(info.st_mode):
            return None
        for folder in path.parents:
            info = folder.lstat()
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                return None
            if folder == root:
                break
        expected = root.parent.resolve(strict=True) / path.relative_to(root.parent)
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return resolved if resolved == expected else None


def _profile_indexed_route(path: Path, root: Path) -> dict:
    from .zeustool_routes import profile_zeustool_route

    resolved = _checked_indexed_route(path, root)
    return profile_zeustool_route(resolved) if resolved is not None else {"status": "unreadable"}


def _route_matches(label, assets):
    if not isinstance(label, str) or not label.startswith(_ROUTE_PREFIX) or not label.endswith("_"):
        return None
    name = label[len(_ROUTE_PREFIX):-1]
    if not _valid_label(name) or name in {".", ".."} or any(char in '/\\:"<>|?*' for char in name):
        return None
    return assets.get(name.casefold(), ())


def _route_status(label, assets, root, profiles):
    matches = _route_matches(label, assets)
    if matches is None:
        return {"status": "invalid_reference"}
    if len(matches) == 1:
        path, = matches
        result = {"status": "matched", "asset": path.name}
        if profiles is not None:
            if path not in profiles:
                profiles[path] = _profile_indexed_route(path, root)
            result.update(relative_path=path.relative_to(root.parent).as_posix(), profile=profiles[path])
        return result
    if matches:
        return {"status": "ambiguous", "matches": len(matches)}
    return {"status": "missing"}


def _macroflow_match(difficulty_id, multiple_id, adventure, unlocks):
    tier = DIFFICULTIES.get(difficulty_id)
    if tier is not None:
        if max(1, multiple_id) == tier.multiple_id:
            stage = tier.stage
            return {"status": "known_rift", "macroflow": {
                "chapter": CHAPTERS[stage.chapter_id], "chapter_id": stage.chapter_id,
                "level": stage.name, "map_id": stage.map_id, "rank": tier.rank,
            }}
        return {"status": "source_only", "reason": "multiplier_not_in_macroflow"}

    difficulty = adventure.get(str(difficulty_id))
    if difficulty is None:
        return {"status": "source_only", "reason": "difficulty_not_in_macroflow"}
    if (multiple_id > 1 and (str(difficulty_id), multiple_id) not in unlocks
            and not any(row["id"] == multiple_id for row in difficulty["multiples"])):
        return {"status": "source_only", "reason": "multiplier_not_in_macroflow"}
    return {"status": "exact_adventure", "macroflow": {
        "chapter_id": difficulty["chapter_id"], "level_id": difficulty["level_id"],
        "level": difficulty["name"], "difficulty": difficulty["difficulty_name"],
    }}


def _room_reference_index():
    index = {}
    # Adventure and activity options are RPG difficulty IDs.
    for channel in ("adventure", "activity"):
        for entry in ssjj_room_catalog.room_entries(channel):
            for difficulty_id, label in entry.options:
                index.setdefault(difficulty_id, {})[channel, entry.key] = (entry, label)
    return index


def _room_reference(difficulty_id, multiple_id, index):
    matches = index.get(difficulty_id)
    if not matches:
        return {"status": "missing"}
    if len(matches) > 1:
        return {"status": "ambiguous", "matches": len(matches)}
    (channel, key), (entry, difficulty) = next(iter(matches.items()))
    reference = {
        "status": "matched", "channel": channel, "key": key, "map_id": entry.map_id,
        "group": entry.group_label, "level": entry.choice_label, "difficulty": difficulty,
    }
    if channel == "adventure" and multiple_id > 1:
        listed = multiple_id in ssjj_room_catalog.adventure_multiplier_ids(difficulty_id)
        reference["multiplier_status"] = "listed" if listed else "not_listed"
    return reference


def _nonnegative_int32(value) -> int | None:
    return value if type(value) is int and 0 <= value <= _MAX_SIGNED_INT32 else None


def _read_route_factions(path: Path) -> dict[str, int]:
    settings = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=False,
                                        empty_lines_in_values=False)
    try:
        settings.read_string(_read_bytes(path).decode("gb18030"))
    except (OSError, ValueError, configparser.Error):
        return {}
    settings.defaults().clear()
    factions = {}
    for section in settings.sections():
        if _route_matches(section, {}) is None:
            continue
        value = settings.get(section, "阵营", fallback="")
        if re.fullmatch(r"[0-9]{1,10}", value):
            code = _nonnegative_int32(int(value))
            if code is not None:
                factions[section] = code
    return factions


def _saved_progress(task, planned_runs):
    if "sr" not in task:
        return {"status": "missing"}
    value = task["sr"]
    if value == "待执行":
        return {"status": "pending"}
    match = _SAVED_PROGRESS.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        return {"status": "unrecognized"}
    displayed_runs, total_runs, displayed_seconds = map(int, match.groups())
    if not (0 < total_runs <= _MAX_SIGNED_INT32 and displayed_runs <= total_runs
            and displayed_seconds <= _MAX_SIGNED_INT32):
        return {"status": "unrecognized"}
    return {
        "status": "snapshot",
        "displayed_runs": displayed_runs,
        "total_runs": total_runs,
        "displayed_seconds": displayed_seconds,
        "matches_planned_runs": total_runs == planned_runs if planned_runs is not None else None,
    }


def _read_queue(path: Path) -> list:
    if path.suffix.casefold() != ".ls2":
        raise ValueError("请选择 .ls2 队列文件。")
    queue = _read_json(_read_bytes(path), "ZeusTool 队列")
    if not isinstance(queue, list):
        raise ValueError("ZeusTool 队列必须为 JSON 数组。")
    if len(queue) > _QUEUE_ROW_LIMIT:
        raise ValueError(f"ZeusTool 队列超过 {_QUEUE_ROW_LIMIT} 条。")
    return queue


def _mission_selector(task):
    selector = tuple(task.get(field) for field in ("st", "sm", "sh"))
    return selector if all(_valid_label(value) for value in selector) else None


def mojin_route_from_queue(path: Path, row: int | None) -> tuple[Path, str]:
    """Resolve one Mojin task's route inside the queue's local route tree."""
    from .mojin_route import MOJIN_MAP_ID

    if type(row) is not int or row < 1:
        raise ValueError("导入 .ls2 队列时，请用 --row 指定从 1 开始的队列行号。")
    queue = _read_queue(path)
    if row > len(queue):
        raise ValueError(f"--row 超出队列范围（共 {len(queue)} 行）。")
    task = queue[row - 1]
    if not isinstance(task, dict):
        raise ValueError(f"队列第 {row} 行不是有效的任务。")
    selector = _mission_selector(task)
    if selector is None:
        raise ValueError(f"队列第 {row} 行的关卡引用无效。")
    mission = _read_missions(path.with_name("mission.dat")).get(selector)
    if mission is None:
        raise ValueError(f"队列第 {row} 行无法匹配有效关卡。")
    reference = _room_reference(*mission, _room_reference_index())
    if reference.get("channel") != "activity" or reference.get("map_id") != MOJIN_MAP_ID:
        raise ValueError(f"队列第 {row} 行无法唯一匹配摸金活动地图 {MOJIN_MAP_ID}。")

    root = path.with_name("自动跑图")
    matches = _route_matches(task.get("ss"), _route_assets(root))
    if matches is None:
        raise ValueError(f"队列第 {row} 行的路线引用无效。")
    if not matches:
        raise ValueError(f"找不到队列第 {row} 行的路线文件。")
    if len(matches) > 1:
        raise ValueError(f"队列第 {row} 行的路线文件重名，无法唯一匹配。")
    source, = matches
    resolved = _checked_indexed_route(source, root)
    if resolved is None:
        raise ValueError(f"无法安全读取队列第 {row} 行的路线文件。")
    return resolved, source.relative_to(path.parent).as_posix()


def inspect_zeustool_queue(path: Path, *, inspect_routes: bool = False) -> dict:
    """Preview all rows in an LS2 queue without running or exporting a workflow."""
    queue = _read_queue(path)
    missions = _read_missions(path.with_name("mission.dat"))
    route_root = path.with_name("自动跑图")
    assets = _route_assets(route_root)
    route_factions = _read_route_factions(path.with_name("ssjj_scs.ini"))
    profiles = {} if inspect_routes else None
    catalog = load_catalog()
    unlocks = {pair for unlock in catalog["multiple_unlock_nodes"] for pair in unlock["difficulty_multiples"].items()}
    room_index = _room_reference_index()
    room_reference_summary = {"matched": 0, "ambiguous": 0, "missing": 0}
    summary = {"exact_adventure": 0, "known_rift": 0, "source_only": 0, "unresolved": 0}
    rows = []
    for number, task in enumerate(queue, 1):
        row = {"row": number}
        if not isinstance(task, dict):
            row.update(status="unresolved", reason="invalid_queue_row", route={"status": "invalid_reference"})
        else:
            planned_runs = _nonnegative_int32(task.get("ur"))
            row["source_schedule"] = {
                "planned_runs": planned_runs,
                "saved_progress": _saved_progress(task, planned_runs),
                "timeout_value": _nonnegative_int32(task.get("to")),
            }
            row["route"] = _route_status(task.get("ss"), assets, route_root, profiles)
            if row["route"]["status"] != "invalid_reference" and task["ss"] in route_factions:
                row["source_route_faction_code"] = route_factions[task["ss"]]
            selector = _mission_selector(task)
            if selector is None:
                row.update(status="unresolved", reason="invalid_mission_selector")
            elif selector not in missions:
                row.update(status="unresolved", reason="mission_not_found")
            else:
                chapter, level, difficulty = selector
                difficulty_id, multiple_id = missions[selector]
                row.update(chapter=chapter, level=level, difficulty=difficulty,
                           difficulty_id=difficulty_id, multiple_id=multiple_id)
                row.update(_macroflow_match(difficulty_id, multiple_id, catalog["difficulties"], unlocks))
                reference = _room_reference(difficulty_id, multiple_id, room_index)
                row["room_reference"] = reference
                room_reference_summary[reference["status"]] += 1
        summary[row["status"]] += 1
        rows.append(row)
    return {"row_count": len(rows), "summary": summary,
            "room_reference_summary": room_reference_summary, "rows": rows}
