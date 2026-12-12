"""Raw ClientRpgUserInfo task eligibility, based on the decoded client protocol.

RpgTaskProgressBean.isFinish compares value >= taskInfo.targetValue. Exact
top-bar parity also needs the unavailable rpg_task table: its custom-task and
configured time filters and target overrides cannot be inferred from this
payload. In particular, wire startTime/endTime are not used as time filters.
"""
from collections.abc import Mapping
from math import isfinite


def _number(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and (isinstance(value, int) or isfinite(value)))


def completed_adventure_tasks(info: Mapping) -> list[dict]:
    """Return unique finished, unclaimed standard task ids and display names."""
    progress = info.get("rpgTaskProgressMap")
    if not isinstance(progress, Mapping):
        return []
    completed = info.get("completedTaskSet", ())
    if not isinstance(completed, (list, tuple)):
        return []
    seen = {value for value in completed if isinstance(value, int) and not isinstance(value, bool)}
    result = []
    for key, bean in progress.items():
        if not isinstance(bean, Mapping):
            raise ValueError(f'普通任务 {key} 数据无效，未确认是否可领取')
        task = bean.get("taskInfo")
        if not isinstance(task, Mapping):
            raise ValueError(f'普通任务 {key} 缺少目标数据，未确认是否可领取')
        # RpgTaskInfo.taskType is an int slot initialized to 0 in the client.
        # AMF objects decoded as mappings do not supply omitted slot defaults.
        task_id, task_type = task.get("id"), task.get("taskType", 0)
        if not isinstance(task_id, int) or isinstance(task_id, bool) or task_id <= 0:
            raise ValueError(f'普通任务 {key} 编号无效，未确认是否可领取')
        if task_id in seen:
            continue
        if not isinstance(task_type, int) or isinstance(task_type, bool):
            raise ValueError(f'普通任务 {task_id} 分类无效，未确认是否可领取')
        if task_type in (2, 3, 4, 19):
            continue
        value, target = bean.get("value"), task.get("targetValue")
        if not _number(value) or not _number(target) or target < 0:
            raise ValueError(f'普通任务 {task_id} 进度或目标无效，未确认是否可领取')
        if value < target:
            continue
        name = task.get("name", "")
        result.append({"id": task_id, "name": name if isinstance(name, str) else ""})
        seen.add(task_id)
    return result
