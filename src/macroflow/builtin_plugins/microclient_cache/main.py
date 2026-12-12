"""微端缓存清理（常驻）：安装后在后台盯着 MicroClient.exe，退出即清理页面缓存。

插件卡片上的「安装 / 解除」由 macroflow.services.resident_services 的 microclient_cache 服务托管：
安装写进 app_settings 并立刻启动守护，下次打开软件自动恢复；解除停掉守护并取消持久化。

这里保留 main(ctx)，供命令行 plugin run 微端缓存清理 做一次性清理，行为和以前一致。
"""
from macroflow.execution import cache_guard

PLUGIN = {
    "name": "微端缓存清理",
    "description": "微端退出后自动删除 Microclient_64 页面缓存（保留 Cookie 与 Local Storage）",
}


def main(ctx):
    profile = cache_guard.profile_directory()
    ctx.log(f"微端缓存目录：{profile}")
    removed = cache_guard.clear_cache(profile)
    if not removed:
        ctx.log("没有需要清理的微端缓存。")
        return
    listing = "、".join(removed[:8]) + (" 等" if len(removed) > 8 else "")
    ctx.log(f"已清理 {len(removed)} 项微端缓存：{listing}")
