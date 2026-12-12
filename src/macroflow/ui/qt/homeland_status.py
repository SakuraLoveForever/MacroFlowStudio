"""Plain status/history formatting shared by workbench and chest pages."""
import math
import time


def duration_text(seconds):
    hours, remainder = divmod(max(0, math.ceil(seconds)), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}'


def time_text(stamp):
    if stamp is None:
        return '待同步'
    try:
        return time.strftime('%m-%d %H:%M:%S', time.localtime(stamp))
    except (OverflowError, OSError, TypeError, ValueError):
        return '时间无效'


def _claim_text(state):
    stamp = state.get('last_claimed_at')
    last = '尚无成功领取' if stamp is None else f'{time_text(stamp)} · 成功'
    return f'最近领取：{last} · 累计 {state.get("cycles", 0)} 次'


def recipe_status_text(state):
    phases = {'making': '制作中', 'claimable': '待领取', 'waiting': '等待同步',
              'failed': '已停止', 'stopped': '已暂停'}
    remaining = state.get('next_action_in')
    timer = '' if remaining is None else f' · 剩余 {duration_text(remaining)}'
    return (f'{phases[state["phase"]]}{timer}\n{_claim_text(state)}\n'
            f'下一次领取：{time_text(state.get("ready_at"))}')


def chest_status_text(state):
    remaining = state.get('next_action_in')
    timer = '' if remaining is None else f' · 剩余 {duration_text(remaining)}'
    if state.get('retry_in') is not None:
        timer += f' · 下次重试 {duration_text(state["retry_in"])}'
    return (f'{state["status"]}{timer}\n{_claim_text(state)}\n'
            f'下一次领取：{time_text(state.get("ready_at"))}')


def history_rows(history, catalog=None, *, chest=False):
    catalog = catalog or {}
    rows = []
    for event in reversed(history):
        kind = event['kind']
        action = {'started': '制作 / 续造', 'claimed': '领取', 'failed': '停止'}[kind]
        detail = event.get('detail')
        result = detail if isinstance(detail, str) and detail else ('成功' if kind == 'claimed' else '已确认' if kind == 'started' else '失败')
        row = (time_text(event['at']), action, result)
        if not chest:
            recipe_id = event.get('recipe_id')
            name = catalog.get(recipe_id, {}).get('name', '')
            row = (row[0], f'#{recipe_id} {name}', *row[1:])
        rows.append(row)
    return rows
