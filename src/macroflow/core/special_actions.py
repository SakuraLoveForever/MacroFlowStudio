"""Human-readable provenance shared by workflow restart log sinks."""


def workflow_restart_reason(action: dict) -> str:
    return str(action.get('trigger_reason') or '').strip() or '直接执行重新执行工作流动作'


def special_action_log(label: str, action: dict, detail: str = '') -> str:
    source = str(action.get('trigger_module') or '').strip()
    if not source:
        source = '脚本直接执行'
    reason = str(action.get('trigger_reason') or '直接执行特殊动作').strip()
    script = str(action.get('trigger_script') or '').strip()
    context = f'；所在脚本：{script}' if script else ''
    return (f'特殊模块：{label}；触发模块：{source}；原因：{reason}'
            f'{context}' + (f'；{detail}' if detail else '') + '。')
