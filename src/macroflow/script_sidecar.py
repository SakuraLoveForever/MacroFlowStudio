"""Keep editing scripts written with the original .py.meta format."""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path

from .core import storage
from .core.models import ACTION_ID_KEY, JUMP_TARGET_KEYS, MacroScript
from .core.action_parameters import CHALLENGE_AIM, CREATE_AND_JOIN_ROOM
from .script_code import (
    _BUILTIN_LABELS, _FACTORIES, _JUMP_NAMES, _LABEL, _MODULE, _PASSWORD,
    _SCRIPT_PATH, _defaults, _key_argument,
)
from .script_source import atomic_write, fingerprint, named_binding
from .script_metadata import script_metadata_path
from .core.library_model import is_script_name
from .services.library import ScriptReferences


_MODULE_FIELDS = {
    "module_key", "module_ref", "module_name", "module_category",
    "template", "region", "region_mode",
}


def _saved_behavior(row: dict) -> str:
    fields = {key: value for key, value in row.items()
              if key not in {ACTION_ID_KEY, "call", "kind", "selector", "label"}}
    return json.dumps(fields, ensure_ascii=False, sort_keys=True)


def _edited_row_positions(parsed, saved_rows, assignments):
    """Match changed rows within equal-length gaps bounded by unchanged calls."""
    anchors = [(-1, -1), *sorted(assignments.items()), (len(parsed), len(saved_rows))]
    if any(left >= right for (_, left), (_, right) in zip(anchors, anchors[1:])):
        return {}
    return {
        current: previous
        for (current_start, old_start), (current_end, old_end) in zip(anchors, anchors[1:])
        if current_end - current_start == old_end - old_start
        for current, previous in zip(range(current_start + 1, current_end), range(old_start + 1, old_end))
        if parsed[current][2]["type"] == saved_rows[previous].get("kind")
    }


def _selector(value: dict) -> tuple:
    kind = value["type"]
    if _MODULE in value:
        name = value[_MODULE]
        if not isinstance(name, str):
            raise ValueError("模块名称必须是字符串。")
        return (kind, name)
    return (kind,) if kind == CREATE_AND_JOIN_ROOM else ()


def _assign_saved_rows(parsed, saved_rows):
    """Reserve every matching saved row once, before considering weaker matches."""
    by_call = defaultdict(deque)
    by_label = {}
    for index, row in enumerate(saved_rows):
        by_call[row["call"]].append(index)
        if row.get("label"):
            by_label[row["label"]] = index
    counts = Counter(key for _, key, _ in parsed)
    for key, indices in by_call.items():
        if 0 < counts[key] < len(indices) and len({_saved_behavior(saved_rows[i]) for i in indices}) > 1:
            raise ValueError("无法辨认删除或修改的是哪一条同名动作，请给这些动作添加不同的标签后重新保存。")

    exact = {index: by_call[key].popleft() for index, (_, key, _) in enumerate(parsed) if by_call[key]}
    assigned = dict(exact)
    taken = set(exact.values())
    for index, (line, _, value) in enumerate(parsed):
        label = value.get(_LABEL, "")
        if not isinstance(label, str):
            raise ValueError(f"第 {line} 行：无效的动作标签：{label}")
        previous = by_label.get(label)
        if index not in assigned and previous is not None and previous not in taken:
            assigned[index] = previous
            taken.add(previous)
    positioned = _edited_row_positions(parsed, saved_rows, assigned)
    assigned.update(positioned)
    taken.update(positioned.values())

    available = defaultdict(list)
    for index, row in enumerate(saved_rows):
        if "selector" in row and index not in taken:
            available[tuple(row["selector"])].append(index)
    unmatched = defaultdict(list)
    for index, (_, _, value) in enumerate(parsed):
        if index not in assigned and (selector := _selector(value)) in available:
            unmatched[selector].append(index)
    for selector, current in unmatched.items():
        previous = available[selector]
        if len(current) != 1 or len(previous) != 1:
            line = parsed[current[0]][0]
            raise ValueError(f"第 {line} 行：无法确定哪条同名动作沿用原来的模块绑定或建房参数。")
        assigned[current[0]] = previous[0]
    return exact, assigned


def load_legacy_plan(source: Path, parsed, metadata: dict, *, references: ScriptReferences | None = None) -> MacroScript:
    """Read a literal action plan without executing any code in its source file."""
    saved_rows = metadata.get("rows", [])
    exact_rows, assigned = _assign_saved_rows(parsed, saved_rows)
    labels = dict(_BUILTIN_LABELS)
    occurrences = defaultdict(int)
    unresolved = []
    actions = []
    reserved_ids = {row[ACTION_ID_KEY] for row in saved_rows if row.get(ACTION_ID_KEY)}
    references = ScriptReferences() if references is None else references
    expected_scripts = {row["script_name"].casefold(): storage.BASE_DIR / row["script_target"]
                        for row in saved_rows if "script_name" in row}
    for index, (line, key, value) in enumerate(parsed):
        occurrences[key] += 1
        selector = _selector(value)
        label = value.pop(_LABEL, "")
        if not isinstance(label, str) or (label and label in labels):
            raise ValueError(f"第 {line} 行：重复或无效的动作标签：{label}")
        name = value.pop(_MODULE, None)
        script_path = value.pop(_SCRIPT_PATH, None)
        explicit_password = value.pop(_PASSWORD, False)
        kind = value["type"]
        exact = index in exact_rows
        row = saved_rows[assigned[index]] if index in assigned else {}
        saved = row if exact or tuple(row.get("selector", ())) == selector else {}
        if name is not None:
            try:
                binding = saved["binding"] if "binding" in saved else named_binding(name, kind)
            except ValueError as exc:
                raise ValueError(f"第 {line} 行：{exc}") from None
            value = {**_defaults(kind), **binding, **value}
        if not explicit_password and "room_password" in saved.get("hidden", {}):
            value["room_password"] = saved["hidden"]["room_password"]
        if script_path is not None:
            if not isinstance(script_path, str):
                raise ValueError(f"第 {line} 行：脚本名称或路径必须是字符串。")
            original = row.get("script") if exact else None
            if is_script_name(script_path) or original is None:
                expected = expected_scripts.get(script_path.casefold())
                try:
                    target = references.resolve(script_path, source.parent, expected=expected)
                except ValueError as exc:
                    raise ValueError(f"第 {line} 行：{exc}") from None
                if (original is None or (expected is not None and expected.resolve() != target)
                        or storage.resolve_path(original).resolve() != target):
                    original = str(target)
            value["script"] = original
        for field in row.get("missing", ()):
            if exact:
                value.pop(field, None)
        if exact:
            value.update(row.get("hidden", {}))
            for path, fields in row.get("nested_ids", ()):
                child = value
                for key_part in path:
                    child = child[key_part]
                child.update(fields)
        if row.get(ACTION_ID_KEY) is not None:
            value[ACTION_ID_KEY] = row[ACTION_ID_KEY]
        elif ACTION_ID_KEY not in row or label:
            anchor = label or f"{key}:{occurrences[key]}"
            seed = f"{source.resolve()}:{anchor}"
            generated = sha256(seed.encode()).hexdigest()[:32]
            while generated in reserved_ids:
                generated = sha256(generated.encode()).hexdigest()[:32]
            reserved_ids.add(generated)
            value[ACTION_ID_KEY] = generated
        if label:
            labels[label] = value[ACTION_ID_KEY]
        preserved = row.get("preserved_jumps", ()) if exact else ()
        for target in JUMP_TARGET_KEYS:
            dest = value.get(target)
            if dest and target not in preserved:
                unresolved.append((line, value, target, dest))
        actions.append(value)

    for line, value, target, name in unresolved:
        if not isinstance(name, str) or name not in labels:
            raise ValueError(f"第 {line} 行：跳转目标不存在：{name}")
        value[target] = labels[name]
    fields = {"name": source.stem, **metadata.get("script", {})}
    return MacroScript(actions=actions, **fields)


def _same(value, default) -> bool:
    return type(value) is type(default) and value == default


def _separate_nested_ids(value, path, extra):
    if isinstance(value, list):
        return [_separate_nested_ids(item, [*path, i], extra) for i, item in enumerate(value)]
    if not isinstance(value, dict):
        return value
    ids = {key: val for key, val in value.items() if key in {ACTION_ID_KEY, *JUMP_TARGET_KEYS}}
    if ids:
        extra.append([path, ids])
    return {key: _separate_nested_ids(val, [*path, key], extra) for key, val in value.items() if key not in ids}


def _code_call(name, args, options):
    arguments = [repr(arg) for arg in args]
    arguments.extend(f"{key}={value!r}" for key, value in options.items())
    return f"{name}({', '.join(arguments)})"


def _render_action(raw, labels, destination, module_objects, references, *, display_label=""):
    kind = raw["type"]
    defaults = _defaults(kind)
    values = dict(raw)
    row = {ACTION_ID_KEY: values.pop(ACTION_ID_KEY, None), "kind": kind}
    label = labels.get(row[ACTION_ID_KEY]) or display_label
    if label:
        row["label"] = label
    name, args = "action", [kind]
    options = {}
    hidden = {}
    if kind == "click" and {"x", "y"} <= values.keys():
        name, args = "click", [values.pop("x"), values.pop("y")]
    elif kind in {"key", "key_press"} and type(values.get("vk")) is int and 1 <= values["vk"] <= 255:
        raw_code = values["vk"]
        key = _key_argument(raw_code)
        if kind == "key_press":
            name, args = "press", [key]
            values.pop("vk")
        elif type(values.get("down")) is bool:
            name, args = ("key_down" if values.pop("down") else "key_up"), [key]
            values.pop("vk")
            if values.get("name") == str(key):
                values.pop("name")
            elif "name" in values:
                options["name"] = values.pop("name")
    elif kind == "delay" and type(values.get("ms")) is int:
        name, args = "wait", [values.pop("ms")]
    elif kind == "script_ref" and isinstance(values.get("script"), str) and values["script"]:
        path = values.pop("script")
        target = storage.resolve_path(path).resolve()
        argument = references.shorten(target, destination.parent)
        name, args = "run_script", [argument]
        row["script"] = path
        if is_script_name(argument):
            row["script_name"] = argument
            row["script_target"] = storage.display_path(target)
        if type(values.get("after_delay_ms")) is int and values["after_delay_ms"] == 0:
            hidden["after_delay_ms"] = values.pop("after_delay_ms")
    elif kind in {"image_match", "global_detect"} and values.get("module_ref"):
        from .core.modules import action_module_name_for_key

        key = values.get("module_key") or values.get("template") or ""
        try:
            title = action_module_name_for_key(key, module_objects)
        except ValueError:
            title = module_objects.get(key, {}).get("name") or values.get("module_name") or Path(key).stem
        if title:
            name, args = ("global_module" if kind == "global_detect" else "module"), [title]
            row["binding"] = {field: values.pop(field) for field in sorted(_MODULE_FIELDS) if field in values}
            row["selector"] = [kind, title]
    elif kind == CREATE_AND_JOIN_ROOM:
        name, args = "create_room", []
        if "room_password" in values:
            password = values.pop("room_password")
            if password:
                hidden["room_password"] = password
                row["selector"] = [kind]
    elif kind == "ssjj_mojin_navigate" and isinstance(values.get("target"), list) and len(values["target"]) == 3:
        name, args = "navigate", values.pop("target")
    elif kind == CHALLENGE_AIM:
        name, args = "aim", []
    elif kind == "ssjj_account_login":
        account = values.pop("account_id", "")
        name, args = "account_login", ([account] if account else [])

    values.pop("type")
    for alias, field in _JUMP_NAMES.items():
        if field not in values:
            continue
        dest = values.pop(field)
        target = labels.get(dest) or next((name for name, value in _BUILTIN_LABELS.items() if value == dest), "")
        if target and kind == "jump" and field == "jump_action_id":
            name, args = "jump", [target]
        elif target:
            options[alias] = target
        else:
            hidden[field] = dest
            row.setdefault("preserved_jumps", []).append(field)

    extra = []
    for field, value in values.items():
        if field in defaults and _same(value, defaults[field]):
            continue
        key = "at_ms" if field == "recorded_at_ms" else field
        options[key] = _separate_nested_ids(value, [field], extra)
    if label:
        options["label"] = label
    if hidden:
        row["hidden"] = hidden
    if extra:
        row["nested_ids"] = extra
    constructed = _FACTORIES[name](*args, **options)
    row["call"] = fingerprint(name, args, options)
    missing = sorted(field for field in {*defaults, *constructed}
                     if field not in raw and not field.startswith("_source_"))
    if missing:
        row["missing"] = missing
    return name, _code_call(name, args, options), row


def render_legacy_source(script: MacroScript, destination: Path, *,
                         references: ScriptReferences | None = None) -> tuple[bytes, bytes | None]:
    """Render editable source and runtime metadata without modifying the original."""
    destination = Path(destination).resolve()
    module_objects = storage.load_module_objects() if any(a.get("module_ref") for a in script.actions) else {}
    references = ScriptReferences() if references is None else references
    targets = {value for row in script.actions for key, value in row.items()
               if key in JUMP_TARGET_KEYS and isinstance(value, str) and value}
    labels = {raw[ACTION_ID_KEY]: f"第 {index} 步" for index, raw in enumerate(script.actions, 1)
              if raw.get(ACTION_ID_KEY) in targets}
    rendered = [_render_action(raw, labels, destination, module_objects, references) for raw in script.actions]
    by_call = defaultdict(list)
    for index, (_, _, row) in enumerate(rendered):
        by_call[row["call"]].append(index)
    for indices in by_call.values():
        if len(indices) > 1 and len({_saved_behavior(rendered[i][2]) for i in indices}) > 1:
            for i in indices:
                rendered[i] = _render_action(script.actions[i], labels, destination, module_objects, references,
                                             display_label=f"第 {i + 1} 步")
    functions = sorted({"sequence", *(name for name, _, _ in rendered)})
    lines = [f"from macroflow.script_code import {', '.join(functions)}", "", "",
             "def build_script():", "    return sequence("]
    lines.extend(f"        {code}," for _, code, _ in rendered)
    lines.extend(("    )", ""))
    fields = script.to_dict()
    del fields["actions"]
    metadata = {"format": "macroflow-script-1", "script": fields, "rows": [row for _, _, row in rendered]}
    return "\n".join(lines).encode("utf-8"), json.dumps(
        metadata, ensure_ascii=False, indent=2, allow_nan=False,
    ).encode("utf-8")


def save_legacy_plan(script: MacroScript, target: Path, *, references: ScriptReferences | None = None) -> Path:
    source, metadata = render_legacy_source(script, target, references=references)
    target.parent.mkdir(parents=True, exist_ok=True)
    companion = script_metadata_path(target)
    previous = companion.read_bytes() if companion.is_file() else None
    atomic_write(companion, metadata)
    try:
        atomic_write(target, source)
    except BaseException:
        if previous is None:
            companion.unlink(missing_ok=True)
        else:
            atomic_write(companion, previous)
        raise
    return target
