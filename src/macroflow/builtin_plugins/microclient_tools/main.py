"""微端窗口助手：安装后常驻，面板只留几个开关（缩放屏蔽 / 窗口整理 / 保活 / 防退出 / 自动修复）。

安装、解除、状态都由 macroflow.services.resident_services 的 microclient_tools 服务托管；
这里保留 main(ctx) 供命令行一次性执行：按当前勾选做一次窗口整理并打印补丁状态。
"""
from pathlib import Path

from macroflow.execution.microclient_tools_guard import feature_flags, guard_settings
from macroflow.execution.microclient_window_tools import MicroClientWindowTools, main_window, patch_inventory

PLUGIN = {
    "name": "微端窗口助手",
    "description": "缩放屏蔽、窗口整理、后台保活、防 6 秒关闭、自动修复代理补丁",
}

DEFAULTS = {
    "scaling_guard": True,
    "hide_auxiliary": True,
    "lock_size": False,
    "keepalive": False,
    "block_exit": False,
    "auto_repair": True,
    "target_size": [1920, 1080],
    "client_dir": "",
    "keepalive_interval_ms": 2000,
}


def load_config(folder=None):
    import json

    path = Path(folder or __file__).parent / "config.json"
    config = dict(DEFAULTS)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return config
    if isinstance(data, dict):
        for key in config:
            if key in data:
                config[key] = data[key]
    return config


def run(ctx, source=None):
    config = load_config()
    flags = feature_flags(config)
    tools = MicroClientWindowTools(source=source) if source is not None else MicroClientWindowTools()
    tools.interval_ms = float(config.get("keepalive_interval_ms") or 2000)
    windows = tools.snapshot()
    main = main_window(windows)
    if main is None:
        ctx.log("未找到微端主窗口（MicroClient.exe 未运行或窗口未创建）。")
    elif flags["window_ops"]:
        hidden = tools.hide_auxiliary(windows)
        ctx.log(f"隐藏附属窗口 {len(hidden)} 个")
        if flags["lock_size"]:
            outcome = tools.lock_client_size(flags["target_size"])
            ctx.log("客户区已对齐目标尺寸" if outcome.get("changed")
                    else f"客户区未调整：{outcome.get('reason', '')}")
    if flags["keepalive"] and main is not None:
        action = tools.keepalive_tick(force=True)
        ctx.log(f"保活：{action or '无需处理'}")

    folder = tools.source.process_path(main.hwnd) if main is not None else ""
    client = Path(folder).parent if folder else None
    entries = patch_inventory(client)
    ctx.log("补丁状态：" + ("、".join(entry["name"] for entry in entries) if entries else "未装代理"))
    ctx.log(f"缩放屏蔽 {'开' if flags['scaling'] else '关'}，守卫配置 {guard_settings(config)}")


def main(ctx):
    run(ctx)
