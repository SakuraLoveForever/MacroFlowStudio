"""Built-in workflow plugins expressed through the existing guard engine."""

PROCESS_ABSENCE_RESTART = "process_absence_restart"
PLUGIN_WAIT_DEFAULT_SECONDS = 120
PLUGIN_WAIT_MAX_SECONDS = 3600
PLUGIN_ENTRY_WAIT_DEFAULT_SECONDS = 3

BACKGROUND_GAME_PLUGINS = {
    'king_scuffle_afk': ('王者乱斗托管', '对应王者乱斗的“开启托管”；登录冒险大厅后后台开启一次，等待服务器确认'),
    'lobby_popup_cleanup': ('后台弹窗清理', '关闭资讯和精彩活动；确认活动消失或连续两帧已在干净大厅后完成，不切前台'),
    'lobby_chat_collapse': ('后台收起聊天', '后台点击聊天入口收起右侧聊天面板；已收起时直接完成，不切前台'),
    'lobby_adventure_open': ('后台打开冒险模式', '后台点击冒险入口并持续确认首页；最多等待 2 分钟，不切前台'),
}

def visible_background_plugins():
    """插件页与「添加插件」菜单列出的后台插件（当前全部可见）。"""
    return dict(BACKGROUND_GAME_PLUGINS)


def plugin_wait_options(config: dict) -> dict:
    config = config if isinstance(config, dict) else {}
    blocking = config.get("block_until_success", False)
    if not isinstance(blocking, bool):
        raise ValueError("插件阻塞直到执行成功选项必须是布尔值。")
    timeout = config.get("wait_timeout_seconds", PLUGIN_WAIT_DEFAULT_SECONDS)
    if type(timeout) is not int or not 1 <= timeout <= PLUGIN_WAIT_MAX_SECONDS:
        raise ValueError("插件检测等待时间必须是 1 到 3600 秒。")
    entry_enabled = config.get('entry_wait_enabled', False)
    if not isinstance(entry_enabled, bool):
        raise ValueError('插件进入等待选项必须是布尔值。')
    entry_seconds = config.get('entry_wait_seconds', PLUGIN_ENTRY_WAIT_DEFAULT_SECONDS)
    if (isinstance(entry_seconds, bool) or not isinstance(entry_seconds, int)
            or not 1 <= entry_seconds <= PLUGIN_WAIT_MAX_SECONDS):
        raise ValueError('插件进入等待时间必须是 1 到 3600 整数秒。')
    return {"wait_timeout_seconds": timeout, "block_until_success": blocking,
            'entry_wait_enabled': entry_enabled, 'entry_wait_seconds': entry_seconds}


def process_absence_config(process_name: str, duration_ms: int = 60000) -> dict:
    if not isinstance(process_name, str):
        raise ValueError("请从进程名库选择进程；可先在库中从运行列表选取或使用鼠标抓取。")
    name = process_name.strip()
    if not name or any(char in name for char in '/\\\x00\r\n'):
        raise ValueError("请从进程名库选择进程；可先在库中从运行列表选取或使用鼠标抓取。")
    if type(duration_ms) is not int or not 1 <= duration_ms <= 86400000:
        raise ValueError("连续未检测到的时长请输入大于 0、最多 1440 分钟的时间。")
    return {"plugin": PROCESS_ABSENCE_RESTART, "process_name": name, "duration_ms": duration_ms}


def process_absence_guard_config(config: dict) -> dict:
    settings = process_absence_config(config.get("process_name", ""), config.get("duration_ms", 60000))
    return {
        "name": "进程缺失重启", "recognize": "process",
        "process_name": settings["process_name"], "interval_ms": 500,
        "run_code_on_timeout": True,
        "not_found_timeout_ms": settings["duration_ms"],
        "on_timeout_actions": [{"type": "restart_workflow", "restart_workflow_target_row": 1,
                                "restart_workflow_restore_repeats": True}],
        "plugin": PROCESS_ABSENCE_RESTART,
    }


def process_absence_label(config: dict) -> str:
    settings = process_absence_config(config.get("process_name", ""), config.get("duration_ms", 60000))
    minutes = settings["duration_ms"] / 60000
    return f"插件 · 进程缺失重启 · {settings['process_name']} · 连续 {minutes:g} min 未检测到 → 从第 1 行重启"
