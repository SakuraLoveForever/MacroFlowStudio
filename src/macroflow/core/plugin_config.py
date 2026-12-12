"""Local plugin settings: a small declarative schema and its JSON config file.

目录插件可以在 plugin.json 里声明 "settings"，插件页据此生成带勾选框的设置面板，
面板保存到同目录的 config.json。这里只做纯数据部分（校验、默认值、读写），不依赖 Qt。
"""
from __future__ import annotations

import json
import os
from pathlib import Path


CONFIG_NAME = "config.json"
FIELD_TYPES = ("bool", "int", "text", "size", "folder", "choice")
DEFAULT_GROUP = "通用"


def _text(value) -> str:
    return str(value or "").strip()


def _number(field, value, default):
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    minimum = field.get("min")
    maximum = field.get("max")
    if isinstance(minimum, int):
        number = max(minimum, number)
    if isinstance(maximum, int):
        number = min(maximum, number)
    return number


def _size(value, default):
    raw = value if isinstance(value, (list, tuple)) else ()
    try:
        width, height = int(raw[0]), int(raw[1])
    except (TypeError, ValueError, IndexError, OverflowError):
        return list(default)
    if width <= 0 or height <= 0:
        return list(default)
    return [width, height]


def normalize_field(raw, *, index=0):
    """Validate one schema field and fill the defaults the UI needs."""
    if not isinstance(raw, dict):
        raise ValueError(f"设置字段 #{index + 1} 必须是对象")
    key = _text(raw.get("key"))
    if not key or not all(char.isalnum() or char == "_" for char in key):
        raise ValueError(f"设置字段 #{index + 1} 的 key 只能包含字母、数字和下划线")
    kind = _text(raw.get("type") or "bool").lower()
    if kind not in FIELD_TYPES:
        raise ValueError(f"设置字段 {key} 的类型不支持：{kind}")
    label = _text(raw.get("label")) or key
    field = {
        "key": key,
        "label": label,
        "type": kind,
        "group": _text(raw.get("group")) or DEFAULT_GROUP,
        "hint": _text(raw.get("hint")),
    }
    enabled_by = _text(raw.get("enabled_by"))
    if enabled_by:
        field["enabled_by"] = enabled_by
    if kind == "bool":
        field["default"] = raw.get("default", True) is True
    elif kind == "int":
        minimum = raw.get("min")
        maximum = raw.get("max")
        field["min"] = int(minimum) if isinstance(minimum, int) else 0
        field["max"] = int(maximum) if isinstance(maximum, int) else 600_000
        if field["max"] < field["min"]:
            field["max"] = field["min"]
        default = _number(field, raw.get("default", field["min"]), field["min"])
        field["default"] = default
        field["step"] = max(1, int(raw.get("step") or 1)) if isinstance(raw.get("step") or 1, int) else 1
        field["unit"] = _text(raw.get("unit"))
    elif kind == "choice":
        options = []
        for item in raw.get("options") or []:
            if not isinstance(item, dict):
                continue
            value = _text(item.get("value"))
            if not value:
                continue
            options.append({"value": value, "label": _text(item.get("label")) or value})
        if not options:
            raise ValueError(f"设置字段 {key} 的 choice 需要 options")
        field["options"] = options
        default = _text(raw.get("default")) or options[0]["value"]
        if default not in {option["value"] for option in options}:
            default = options[0]["value"]
        field["default"] = default
    elif kind in ("text", "folder"):
        field["default"] = _text(raw.get("default"))
    else:
        default_size = raw.get("default") or [1920, 1080]
        field["default"] = _size(default_size, [1920, 1080])
        field["min"] = 1
        field["max"] = 16384
    return field


def normalize_schema(schema) -> list[dict]:
    """Turn the manifest block into a deterministic, de-duplicated field list."""
    if not isinstance(schema, dict):
        return []
    raw_fields = schema.get("fields")
    if not isinstance(raw_fields, list):
        return []
    fields: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_fields):
        try:
            field = normalize_field(raw, index=index)
        except ValueError:
            continue
        if field["key"] in seen:
            continue
        seen.add(field["key"])
        fields.append(field)
    return fields


def schema_title(schema, fallback="插件设置") -> str:
    if isinstance(schema, dict):
        title = _text(schema.get("title"))
        if title:
            return title
    return fallback


def grouped_fields(fields) -> list[tuple[str, list[dict]]]:
    """Group fields in first-appearance order, keeping declaration order inside a group."""
    groups: list[tuple[str, list[dict]]] = []
    index: dict[str, int] = {}
    for field in fields:
        name = field.get("group") or DEFAULT_GROUP
        if name not in index:
            index[name] = len(groups)
            groups.append((name, []))
        groups[index[name]][1].append(field)
    return groups


def coerce_value(field, value):
    kind = field.get("type")
    if kind == "bool":
        return value is True
    if kind == "int":
        return _number(field, value, field.get("default", 0))
    if kind in ("text", "folder"):
        return _text(value)
    if kind == "choice":
        allowed = {option["value"] for option in field.get("options") or []}
        text = _text(value)
        return text if text in allowed else field.get("default")
    return _size(value, field.get("default") or [1920, 1080])


def defaults(fields) -> dict:
    return {field["key"]: coerce_value(field, field.get("default")) for field in fields}


def config_path(plugin_dir) -> Path:
    return Path(plugin_dir) / CONFIG_NAME


def read_raw(plugin_dir) -> dict:
    path = config_path(plugin_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_values(plugin_dir, fields) -> dict:
    """Defaults overlaid with whatever is on disk; unknown keys stay out of the result."""
    values = defaults(fields)
    raw = read_raw(plugin_dir)
    for field in fields:
        if field["key"] in raw:
            values[field["key"]] = coerce_value(field, raw[field["key"]])
    return values


def save_values(plugin_dir, fields, values) -> dict:
    """Merge schema fields into config.json while keeping unrelated keys the plugin owns."""
    if not isinstance(values, dict):
        raise ValueError("插件设置必须是对象")
    folder = Path(plugin_dir)
    merged = read_raw(folder)
    result = {}
    for field in fields:
        key = field["key"]
        result[key] = coerce_value(field, values.get(key, field.get("default")))
        merged[key] = result[key]
    folder.mkdir(parents=True, exist_ok=True)
    path = config_path(folder)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return result


def reset_values(plugin_dir, fields) -> dict:
    """Write schema defaults back, leaving unrelated keys untouched."""
    return save_values(plugin_dir, fields, defaults(fields))
