"""Modern weekly task/chest eligibility from callbackGetWeeklyActiveTaskNew.

The client uses the same RpgTaskProgressBean.isFinish and completeTask for
weekly tasks and activity chests after the old weekly configuration expires.
"""
from collections.abc import Mapping

from macroflow.execution.adventure_tasks import _number


def completed_weekly_tasks(progress, completed):
    if not isinstance(progress, Mapping) or not isinstance(completed, (list, tuple)):
        raise ValueError('周活跃任务数据格式未知')
    if any(type(value) is not int or value <= 0 for value in completed):
        raise ValueError('周活跃已领奖任务编号无效')
    seen = set(completed)
    result = []
    for bean in progress.values():
        task = bean.get('taskInfo') if isinstance(bean, Mapping) else None
        if not isinstance(task, Mapping):
            raise ValueError('周活跃任务缺少目标数据')
        task_id, value, target = task.get('id'), bean.get('value'), task.get('targetValue')
        if (type(task_id) is not int or task_id <= 0 or not _number(value)
                or not _number(target) or target < 0):
            raise ValueError('周活跃任务进度或目标无效')
        task_type = task.get('type')
        if type(task_type) is not int:
            raise ValueError('周活跃任务类型无效')
        family = task.get('taskType')
        if type(family) is not int:
            raise ValueError('周活跃任务分类无效')
        # normalTaskListDic groups config rows by taskType, and the modern
        # weekly UI reads only group 19 before dividing tasks and chests.
        if family != 19:
            continue
        if task_id in seen or value < target:
            continue
        # RpgTaskProxy.buildTaskListNew divides type 305 into activity chests;
        # taskType is a distinct field and cannot identify these chests.
        result.append({'id': task_id, 'name': str(task.get('name') or ''),
                       'is_chest': task_type == 305})
        seen.add(task_id)
    return result
