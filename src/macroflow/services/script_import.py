"""Copy a contiguous action range from one script into another.

The source jumps that still use legacy row numbers are migrated to action ids
before the range is copied, so jumps pointing outside the range are reported
instead of silently inserting broken targets.
"""
from __future__ import annotations

import copy
from typing import Any

from macroflow.core.models import (
    ACTION_ID_KEY,
    JUMP_TARGET_KEYS,
    clone_actions_with_new_ids,
    ensure_action_ids,
)

ROW_JUMP_FIELDS = (
    ("jump_row", "jump_action_id"),
    ("timeout_jump_row", "timeout_jump_action_id"),
    ("found_jump_row", "found_jump_action_id"),
    ("equal_jump_row", "equal_jump_action_id"),
    ("not_equal_jump_row", "not_equal_jump_action_id"),
)


def expanded_action_range(source_actions: list[dict[str, Any]], start_row: int,
                         end_row: int) -> list[dict[str, Any]]:
    """Return new-id copies of rows start_row..end_row (1-based, inclusive)."""
    start_row, end_row = int(start_row), int(end_row)
    if not 1 <= start_row <= end_row <= len(source_actions):
        raise ValueError("插入行号超出脚本范围。")
    prepared = copy.deepcopy(source_actions)
    ensure_action_ids(prepared)
    for index, action in enumerate(prepared, start=1):
        for row_field, target_field in ROW_JUMP_FIELDS:
            if action.get(target_field) or row_field not in action:
                continue
            try:
                target_row = int(action[row_field])
            except (TypeError, ValueError):
                continue
            if 1 <= target_row <= len(prepared):
                action[target_field] = prepared[target_row - 1][ACTION_ID_KEY]
    selected = prepared[start_row - 1:end_row]
    source_ids = {str(action.get(ACTION_ID_KEY) or "") for action in prepared}
    selected_ids = {str(action.get(ACTION_ID_KEY) or "") for action in selected}
    outside = source_ids - selected_ids
    if any(str(action.get(field) or "").strip() in outside
           for action in selected for field in JUMP_TARGET_KEYS):
        raise ValueError("所选行有跳转指向范围外的行，请把目标行也包含进来。")
    return clone_actions_with_new_ids(selected)
