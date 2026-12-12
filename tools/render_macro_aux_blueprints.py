"""Render review-only auxiliary page blueprints with the existing Pillow canvas.

No application imports, windows, or runtime state. --check validates frozen assets.
"""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

from PIL import Image

from render_macro_editor_blueprints import (
    C, FONTS, S, Canvas, contrast, digest, verify_geometry,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/design/macro-aux-20261202"
HELPER = ROOT / "tools/render_macro_editor_blueprints.py"
SOURCES = ["src/macroflow/ui/qt/" + name for name in (
    "app.py", "pages/modules.py", "pages/plugins.py", "pages/logs.py",
    "pages/settings.py", "models.py", "navigation_minimap.py", "log_highlighter.py",
    "widgets/category_pages.py", "module_editor.py", "template_regions.py",
)]
SOURCES += ["src/macroflow/core/workflow_plugins.py", "src/macroflow/core/log_preferences.py"]
MAPPING = {
    "module-tabs-filter-actions": ("pages/modules.py", "ModulesPage.__init__"),
    "module-refresh-memory": ("pages/modules.py", "ModulesPage._reload"),
    "module-bulk-visible-only": ("pages/modules.py", "ModulesPage._sync_bulk_controls"),
    "module-columns": ("models.py", "ModuleTableModel"),
    "module-delete-confirmation": ("pages/modules.py", "ModulesPage._delete"),
    "plugin-categories": ("pages/plugins.py", "PluginsPage._populate_categories"),
    "plugin-back-position": ("pages/plugins.py", "PluginsPage._close_plugin_settings"),
    "plugin-parameters": ("pages/plugins.py", "PluginSettingsPanel.__init__"),
    "plugin-discovery": ("pages/plugins.py", "PluginsPage._reload_external"),
    "log-search-source-level": ("pages/logs.py", "LogsPage.__init__"),
    "log-history-anchor": ("pages/logs.py", "LogsPage._flush_pending"),
    "log-clear-view-not-disk": ("pages/logs.py", "LogsPage._clear"),
    "log-export-hidden-retained": ("pages/logs.py", "LogsPage._export"),
    "settings-seven-categories": ("pages/settings.py", "SettingsPage._populate_categories"),
    "settings-reduce-motion": ("pages/settings.py", "SettingsPage._set_reduce_motion"),
    "management-thirteen-aliases": ("app.py", "MainWindow.open_management_tool"),
    "management-four-panels": ("app.py", "MainWindow._build_management_tools"),
    "management-delay-snapshot": ("app.py", "MainWindow._run_delayed_task"),
    "management-room-action": ("app.py", "MainWindow._configure_room_action"),
    "shared-run-dispatch": ("app.py", "MainWindow.run_current"),
    "shared-run-enabled": ("app.py", "MainWindow._update_controls"),
}
ALIASES = {
    "脚本库": "scripts", "脚本调试": "scripts", "脚本录制": "scripts + recording_button focus",
    "预设与存档": "workflows", "脚本仓库": "delay.repository", "简易编辑": "scripts",
    "图像识别修正": "delay.recognition", "坐标修正": "settings.坐标记录",
    "房间设置": "delay.rooms", "任务房间设置": "plugins.adventure",
    "延迟启动": "delay.delay", "脚本运行记录": "logs", "动作模块": "modules",
}
CATEGORIES = ["录制与执行", "目标窗口", "快捷键", "目录与说明", "坐标记录", "新建默认值", "私有桌面"]


def save(c, name):
    data = dict(name=name, logical=[c.w, c.h], pixels=list(c.im.size), texts=c.texts,
                controls=c.controls, glyph_and_control_overlap=0,
                elided_or_clipped_text=0, missing_glyphs=0)
    if hasattr(c, "body_start"):
        data.update(body_start=c.body_start, body_region=c.body_region)
    verify_geometry(data)
    c.im.save(OUT / name)
    data["sha256"] = digest(OUT / name)
    return data


def shell(w, h, route):
    c = Canvas(w, h)
    wide = w >= 1100
    rail, head, foot = (176, 48, 64) if wide else (64 if w >= 720 else 48, 40, 52)
    c.rect(0, 0, w, head, "rail", radius=0)
    c.text(16, 14 if wide else 12, "MACRO", 100, 22, 15 if wide else 12, "accent", True)
    c.text(rail+24 if wide else 126, 16 if wide else 13, route+" · 候选蓝图", 230, 20, 12)
    c.button(w-222, 8 if wide else 5, 122, "命令 Ctrl+K", h=32 if wide else 30)
    c.button(w-88, 8 if wide else 5, 72, "设置", "hover" if route == "设置" else "normal", h=32 if wide else 30)
    c.rect(0, head, rail, h-head, "rail", radius=0)
    for i, label in enumerate(["工作台", "多任务", "脚本", "模块", "插件", "管理"]):
        y = head+12+i*(28 if h < 400 else 42)
        if label == route:
            c.rect(4, y, rail-8, 27 if h < 400 else 34, "tint")
            c.rect(4, y+5, 3, 18, "accent", radius=1)
        c.text(24 if wide else 9 if rail == 64 else 5, y+8, label,
               rail-30 if wide else rail-10, 18, 12 if wide else 10,
               "accent" if label == route else "muted")
    c.text(24 if wide else 9 if rail == 64 else 5, h-30, "日志",
           rail-30 if wide else rail-10, 18, 11, "accent" if route == "日志" else "muted")
    c.rect(rail, h-foot, w-rail, foot, "rail", radius=0)
    c.text(rail+16, h-foot+20, "就绪", 44, 18, 12, "success", True)
    c.text(rail+70, h-foot+21, "示例工作流", 116, 18, 11, "muted")
    bx = w-318
    c.button(bx, h-foot+(16 if wide else 11), 98, "运行", "primary")
    c.button(bx+110, h-foot+(16 if wide else 11), 76, "暂停", "disabled")
    c.button(bx+198, h-foot+(16 if wide else 11), 104, "停止 F12", "disabled")
    x = rail+(24 if wide else 16 if w >= 720 else 12)
    c.body_start = [len(c.texts), len(c.controls)]
    c.body_region = [x, head, w, h-foot]
    return c, x, w-x-(24 if wide else 16 if w >= 720 else 12), head+16


def search(c, x, y, w, label):
    c.rect(x, y, w, 30, "bg", "border", 5)
    c.text(x+10, y+8, label, w-20, 18, 12, "muted")
    c.controls.append(dict(label=label, bounds=[x, y, x+w, y+30]))


def horizontal_scroll(c, x, y, w, fraction=.7):
    c.rect(x, y, w, 8, "bg", radius=0)
    c.rect(x+2, y+2, w-4, 4, "line", radius=1)
    c.rect(x+2, y+2, round((w-4)*fraction), 4, "muted", radius=1)


def module_table(c, x, y, aw, rows, wide):
    widths = [28, aw-688, 108, 64, 142, 56, 64, 76, 150] if wide else [28, aw-414, 110, 64, 64, 148]
    labels = ["勾选", "名称", "分类", "识别", "区域", "阈值", "状态", "测试", "修改时间"] if wide else ["勾选", "名称", "分类", "识别", "状态", "测试"]
    c.rect(x, y, aw, 28+rows*36, "card", "line")
    c.rect(x+1, y+1, aw-2, 27, "raised", radius=0)
    xx = x
    for label, width in zip(labels, widths):
        c.text(xx+5, y+8, label, width-8, 18, 10, "muted")
        xx += width
    for i in range(rows):
        yy = y+28+i*36
        if not i:
            c.rect(x+2, yy+1, aw-4, 34, "tint", radius=3)
            c.rect(x+2, yy+5, 3, 24, "accent", radius=1)
        values = ["", "示例全局检测" if not i else f"示例条件切换 {i}", "脚本全局" if not i else "切换模块", "动作", "示例识别条件", "—", "启用", "未测试", "2026-12-02 09:00"] if wide else ["", "示例全局检测" if not i else "示例条件切换", "脚本全局" if not i else "切换模块", "动作", "启用", "未测试"]
        xx = x
        for j, (value, width) in enumerate(zip(values, widths)):
            if not j:
                c.check(xx+7, yy+10, "", 14)
            else:
                c.text(xx+5, yy+12, value, width-8, 18, 10, "accent" if not i else "text")
            xx += width
    if not wide:
        horizontal_scroll(c, x, y+28+rows*36, aw)


def modules(w, h):
    c, x, aw, y = shell(w, h, "模块")
    small, wide = h < 400, w >= 1100
    c.text(x, y+5, "动作模块", aw-260, 24, 17, bold=True)
    c.button(x+aw-244, y, 134, "刷新内存列表")
    c.button(x+aw-98, y, 98, "新建模块", "primary")
    y += 38 if small else 42
    c.button(x, y, 112, "识别模块")
    c.button(x+124, y, 112, "动作模块", "hover")
    c.button(x+aw-162, y, 70, "编辑")
    c.button(x+aw-80, y, 80, "更多")
    y += 38 if small else 40
    search(c, x, y, aw-176, "搜索名称、键或模板路径")
    c.field(x+aw-164, y, 164, "全部动作分类")
    y += 36 if small else 40
    if not small:
        c.check(x+4, y+8, "全选", 72)
        c.text(x+88, y+10, "示例勾选 6 项" if wide else "示例勾选 2 项", 136, 18, 11, "accent")
        c.button(x+236, y, 100, "启用所选")
        c.button(x+348, y, 100, "禁用所选")
        c.button(x+aw-112, y, 112, "测试识别")
        y += 42
    module_table(c, x, y, aw, 6 if wide else 2 if not small else 1, wide)
    yy = y+28+(6 if wide else 2 if not small else 1)*36+18
    if small:
        c.text(x, yy-4, "横滚其余字段；批操作与选中详情在下方。", aw-12, 16, 10, "muted")
        c.scroll(w-7, 48, h-108)
    else:
        c.text(x, yy, "选中详情 · 示例全局检测", aw, 22, 13, bold=True)
        c.text(x, yy+28, "识别测试不执行动作。区域 / 阈值 / 修改时间可横滚；动作模块阈值为 —。" if not wide else "示例键：module_example · 勾选用于批操作；当前选中行用于编辑与识别测试。", aw, 20, 11, "muted")
        if wide:
            c.button(x, yy+72, 108, "编辑模块")
            c.button(x+120, yy+72, 108, "查看引用")
            c.button(x+240, yy+72, 108, "加入脚本")
            c.button(x+360, yy+72, 108, "删除模块", "danger")
            c.text(x, yy+126, "刷新仅重放 context.module_objects；不是从磁盘重新加载。", aw, 20, 12, "muted")
            c.text(x, yy+164, "识别 tab 隐藏勾选列与批操作；未测试不等于识别成功。", aw, 20, 12, "muted")
            c.text(x, yy+202, "内容均为示例；删除 / 移除引用仍需原确认，取消不落盘。", aw, 20, 11, "muted")
    return save(c, f"modules-{w}x{h}.png")


def plugins(w, h):
    c, x, aw, y = shell(w, h, "插件")
    small = h < 400
    c.text(x, y+5, "插件", aw-200, 24, 17, bold=True)
    c.button(x+aw-184, y, 104, "插件目录")
    c.button(x+aw-68, y, 68, "刷新")
    y += 42
    search(c, x, y, aw-180, "搜索插件名称或说明")
    c.field(x+aw-168, y, 168, "全部分类")
    y += 42
    if small:
        c.text(x, y, "后台入口 · 内置", aw, 18, 11, "muted")
        c.rect(x, y+24, aw, 34, "tint", "accent")
        c.text(x+12, y+35, "冒险自动进房", aw-164, 18, 12, "accent", True)
        c.text(x+aw-146, y+35, "同步当前冒险大厅", 136, 18, 11, "muted")
        c.scroll(x+aw-5, y+26, 30)
        c.button(x, y+72, 130, "打开插件", "primary")
        c.button(x+142, y+72, 76, "选择")
        c.text(x+232, y+82, "详情与其它分组向下滚动", aw-240, 18, 10, "muted")
        c.scroll(w-7, 48, h-108)
    else:
        lw = 358
        rw = aw-lw-16
        dx = x+lw+16
        c.rect(x, y, lw, 204, "card", "line")
        c.text(x+12, y+12, "后台入口", lw-24, 20, 12, "muted", True)
        for i, (name, status) in enumerate([("冒险自动进房", "同步当前冒险大厅"), ("后台弹窗清理", "就绪"), ("后台收起聊天", "就绪")]):
            yy = y+42+i*42
            if not i:
                c.rect(x+4, yy, lw-8, 38, "tint")
                c.rect(x+4, yy+8, 3, 22, "accent", radius=1)
            c.text(x+14, yy+12, name, 176, 20, 12, "accent" if not i else "text")
            c.text(x+202, yy+13, status, lw-214, 18, 10, "muted")
        c.text(x+12, y+178, "示例列表 · 来源 / 状态保留", lw-24, 18, 10, "muted")
        c.scroll(x+lw-6, y+40, 126)
        c.text(dx, y+10, "冒险自动进房", rw, 24, 16, bold=True)
        c.text(dx, y+45, "后台入口 · 内置", rw, 18, 11, "accent")
        c.paragraph(dx, y+76, "设置关卡筛选与退出条件；F12 停止并返回大厅，F7 显示或隐藏游戏。", rw-8, 12, "muted", 24)
        c.button(dx, y+152, 120, "打开插件", "primary")
        c.button(dx+132, y+152, 76, "选择")
        c.text(x, y+222, "常驻与工具 / 奖励与制作 / 工作流设置 / 本地插件", aw, 20, 12, "muted")
        c.text(x, y+254, "参数页返回恢复列表位置与触发按钮焦点；未保存参数不承诺保留。", aw, 20, 11, "muted")
    return save(c, f"plugins-{w}x{h}.png")


def logs(w, h):
    c, x, aw, y = shell(w, h, "日志")
    small = h < 400
    c.text(x, y+5, "运行日志", aw-320, 24, 17, bold=True)
    c.button(x+aw-304, y, 128, "隐藏小地图" if not small else "显示小地图")
    c.button(x+aw-164, y, 80, "清空视图", "danger")
    c.button(x+aw-72, y, 72, "更多")
    y += 42
    search(c, x, y, aw-144, "搜索来源、级别或正文")
    c.check(x+aw-128, y+8, "自动滚动", 120)
    y += 42
    c.text(x, y+7, "历史阅读 · 保持当前位置", aw-128, 20, 12, "warning")
    c.button(x+aw-116, y, 116, "返回底部")
    y += 40
    tw = aw if small else aw-184
    count = 1 if small else 4
    c.rect(x, y, tw, 28+count*32, "card", "line")
    c.rect(x+1, y+1, tw-2, 27, "raised", radius=0)
    for dx, text, width in [(8, "时间", 88), (104, "类型", 54), (166, "内容", tw-174)]:
        c.text(x+dx, y+8, text, width, 18, 10, "muted")
    messages = [("09:41:20", "信息", "[示例] 正在执行任务", "text"), ("09:41:21", "警告", "[示例] 未找到目标", "warning"), ("09:41:22", "错误", "[示例] 读取文件失败", "danger"), ("09:41:23", "完成", "[示例] 执行完成", "success")]
    for i, (stamp, level, message, color) in enumerate(messages[:count]):
        yy = y+39+i*32
        c.text(x+8, yy, stamp, 88, 18, 11, "muted")
        c.text(x+104, yy, level, 54, 18, 11, color)
        c.text(x+166, yy, message, tw-174, 18, 11, color)
    c.scroll(x+tw-5, y+30, count*32-4)
    if not small:
        mx = x+tw+12
        c.rect(mx, y, 172, 156, "card", "line")
        c.text(mx+12, y+14, "导航小地图", 148, 20, 12, bold=True)
        c.text(mx+12, y+46, "未寻路", 148, 20, 11, "muted")
        c.text(mx+28, y+83, "等待寻路数据", 132, 20, 12, "muted")
        c.text(mx+12, y+125, "计划 / 实走 · 红门 / 接战点", 148, 18, 10, "muted")
        c.text(x, y+176, "四来源统一时间线；来源与完整原文仍可从提示 / 复制查看。", aw, 20, 11, "muted")
        c.text(x, y+206, "清空不删磁盘；导出全部保留行（含搜索隐藏行）。", aw, 20, 11, "muted")
    else:
        c.text(x, y+68, "来源见提示；更多含导出 / 保留数 / 清理周期。", aw-12, 16, 10, "muted")
    return save(c, f"logs-{w}x{h}.png")


def settings(w, h):
    c, x, aw, y = shell(w, h, "设置")
    small = h < 400
    c.text(x, y+5, "软件设置", aw-268, 24, 17, bold=True)
    c.text(x+aw-250, y+9, "文字大小", 68, 18, 11, "muted")
    c.button(x+aw-170, y, 36, "−")
    c.text(x+aw-120, y+9, "100%", 58, 18, 12)
    c.button(x+aw-46, y, 36, "+")
    y += 44
    if small:
        widths = [138, 122, 112, 132]
        xx = x
        for label, width in zip(CATEGORIES[:4], widths):
            c.button(xx, y, width, label, "hover" if label == CATEGORIES[0] else "normal", 28)
            xx += width+8
        xx = x
        for label, width in zip(CATEGORIES[4:], (138, 138, 132)):
            c.button(xx, y+36, width, label, h=28)
            xx += width+8
        c.text(x, y+78, "录制与提示", aw, 22, 13, bold=True)
        c.check(x, y+110, "快捷键提示音", 158)
        c.button(x+178, y+103, 100, "测试声音")
        c.button(x+290, y+103, 100, "测试飞书")
        c.scroll(w-7, 48, h-108)
    else:
        navw = 154
        for i, label in enumerate(CATEGORIES):
            c.button(x, y+i*40, navw, label, "hover" if not i else "normal", 32)
        rx, rw = x+navw+20, aw-navw-20
        c.text(rx, y+3, "录制与提示", rw, 24, 15, bold=True)
        c.check(rx, y+44, "快捷键提示音", 164)
        c.button(rx+180, y+37, 90, "测试声音")
        c.button(rx+282, y+37, 90, "测试飞书")
        c.rect(rx, y+84, rw, 1, "line", radius=0)
        c.check(rx, y+106, "显示录制小窗", 170)
        c.check(rx+198, y+106, "显示执行小窗", rw-198)
        c.check(rx, y+146, "执行小窗靠边隐藏", 212)
        # The unchecked boxes illustrate existing Boolean settings, not new controls.
        for xx, yy, label, width in [(rx, y+186, "始终置顶主窗口", rw), (rx, y+226, "减少动效", rw)]:
            c.rect(xx, yy, 14, 14, "bg", "border", 3)
            c.text(xx+22, yy, label, width-22, 20, 12)
            c.controls.append(dict(label=label+"（未选）", bounds=[xx, yy, xx+width, yy+16]))
        c.text(rx, y+272, "关闭 / 小窗位置及执行行为继续向下滚动。", rw, 20, 11, "muted")
        c.scroll(w-7, 48, h-108)
    return save(c, f"settings-{w}x{h}.png")


def management(w, h):
    c, x, aw, y = shell(w, h, "管理")
    small = h < 400
    c.text(x, y+5, "管理 · 延迟启动", aw-164, 24, 17, bold=True)
    c.button(x+aw-152, y, 152, "管理功能 · 13 项")
    y += 44
    if small:
        bw = (aw-8)/2
        for i, label in enumerate(("延迟启动", "脚本仓库", "房间设置", "图像识别修正")):
            c.button(x+(i%2)*(bw+8), y+(i//2)*36, bw, label, "hover" if not i else "normal", 28)
        y += 80
        c.text(x, y+5, "等待秒数", 80, 20, 12, "muted")
        c.field(x+92, y, 110, "30 秒", numeric=True)
        c.text(x+220, y+8, "1–86400 秒 · 当前工作流", aw-228, 18, 11, "muted")
        c.button(x, y+40, 112, "开始等待", "primary")
        c.button(x+124, y+40, 112, "取消等待", "disabled")
        c.text(x+252, y+49, "F12 取消；详情下滚", aw-264, 18, 11, "muted")
        c.scroll(w-7, 48, h-108)
    else:
        bw = (aw-24)/4
        for i, label in enumerate(("延迟启动", "脚本仓库", "房间设置", "图像识别修正")):
            c.button(x+i*(bw+8), y, bw, label, "hover" if not i else "normal")
        y += 50
        c.text(x, y, "启动当前工作流", aw, 24, 16, bold=True)
        c.text(x, y+38, "示例工作流 · 等待期间可取消；F12 同样取消。", aw, 22, 12, "muted")
        c.text(x, y+86, "等待秒数", 88, 20, 12, "muted")
        c.field(x+104, y+78, 126, "30 秒", numeric=True)
        c.text(x+246, y+87, "范围 1–86400 秒", aw-254, 18, 11, "muted")
        c.button(x, y+132, 132, "开始等待", "primary")
        c.button(x+144, y+132, 132, "取消等待", "disabled")
        c.text(x, y+188, "任务变化 / 执行器忙时跳过；到时才走原工作流保存与运行流程。", aw, 20, 11, "muted")
        c.text(x, y+220, "管理别名继续复用原页面；四个工具区不创建新文档会话。", aw, 20, 11, "muted")
    return save(c, f"management-{w}x{h}.png")


def source_map():
    files = {}
    for rel in SOURCES:
        raw = (ROOT / rel).read_bytes()
        tree = ast.parse(raw.decode("utf-8-sig"))
        symbols = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                symbols.append(dict(name=node.name, line=node.lineno, end=node.end_lineno))
                symbols.extend(dict(name=node.name+"."+sub.name, line=sub.lineno, end=sub.end_lineno)
                               for sub in node.body if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(dict(name=node.name, line=node.lineno, end=node.end_lineno))
        controls = [dict(line=node.lineno, call=ast.unparse(node.func), strings=[arg.value for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)])
                    for node in ast.walk(tree) if isinstance(node, ast.Call)
                    and any(isinstance(arg, ast.Constant) and isinstance(arg.value, str) for arg in node.args)
                    and any(key in ast.unparse(node.func) for key in ("button", "Button", "Action", "QLabel", "CheckBox", "addItem", "addTab", "setText"))]
        files[rel] = dict(sha256=digest(ROOT / rel), symbols=symbols, controls=controls)
    mapping = {}
    for key, (file, symbol) in MAPPING.items():
        rel = "src/macroflow/ui/qt/"+file
        matches = [item for item in files[rel]["symbols"] if item["name"] == symbol]
        assert len(matches) == 1, (key, symbol)
        mapping[key] = dict(file=rel, symbol=symbol, location=matches[0])
    return dict(kind="static owning-source snapshot; not runtime coverage", files=files,
                mapping=mapping, management_aliases=ALIASES, settings_categories=CATEGORIES)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        evidence = json.loads((OUT / "asset-checks.json").read_text(encoding="utf-8"))
        snapshot = json.loads((OUT / "source-map.json").read_text(encoding="utf-8"))
        assert evidence["generator_sha256"] == digest(Path(__file__))
        assert evidence["canvas_helper_sha256"] == digest(HELPER)
        for item in evidence["font_files"]:
            assert digest(Path(item["path"])) == item["sha256"]
        assert snapshot == source_map(), "Owning source or mapping changed"
        for data in evidence["images"]:
            path = OUT / data["name"]
            assert digest(path) == data["sha256"]
            with Image.open(path) as im:
                im.load()
                assert list(im.size) == data["pixels"]
            assert data["pixels"] == [value*S for value in data["logical"]]
            verify_geometry(data)
        assert evidence["contrast"] == contrast()
        print(f"CHECK OK: {len(evidence['images'])} PNG; {len(snapshot['files'])} owning hashes; geometry rechecked; min contrast {min(contrast().values())}:1")
        return
    OUT.mkdir(parents=True, exist_ok=True)
    # Freeze and validate owners before drawing any page.
    snapshot = source_map()
    images = [page(w, h) for w, h in ((820, 480), (600, 312))
              for page in (modules, plugins, logs, settings, management)]
    images.append(modules(1280, 800))
    sheet = Canvas(1280, 1136)
    sheet.text(24, 18, "模块 / 插件 / 日志 / 设置 / 管理", 1232, 36, 24, bold=True)
    sheet.text(24, 66, "推荐结构 · 纯 Pillow 蓝图 · 非运行截图 · 待独立复核与用户确认", 1232, 24, 13, "muted")
    for i, page in enumerate(("modules", "plugins", "logs", "settings", "management")):
        y = 112+i*192
        sheet.text(24, y, f"{page} · 820×480", 680, 20, 12, "accent")
        sheet.text(740, y, "600×312 · 首视口", 516, 20, 12, "muted")
        for name, x, pw, ph in [(f"{page}-820x480.png", 24, 276, 162), (f"{page}-600x312.png", 740, 276, 144)]:
            with Image.open(OUT / name) as im:
                sheet.im.paste(im.resize((pw*S, ph*S), Image.Resampling.LANCZOS), (x*S, (y+24)*S))
        sheet.text(320, y+40, {
            "modules": "批量勾选与单行详情分离",
            "plugins": "分类 / 列表 / 详情 / 原业务入口",
            "logs": "历史锚点与自动跟随分别表达",
            "settings": "七类设置，不铺满巨型卡片",
            "management": "13 个别名，四个真实工具区",
        }[page], 392, 22, 13, bold=True)
        sheet.text(320, y+80, "完整图见同目录；总览不作字号验收。", 392, 20, 11, "muted")
    sheet.text(24, 1094, "底栏保留当前 task_kind 执行；子窗布局未覆盖。放大先重排 / 换行 / 滚动，不硬缩字。", 1232, 22, 12, "muted")
    images.append(save(sheet, "contact-sheet.png"))
    (OUT / "source-map.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    evidence = dict(kind="Pillow proposal asset checks only; no application execution",
                    scale=S, generator_sha256=digest(Path(__file__)), canvas_helper_sha256=digest(HELPER),
                    font_files=[dict(path=str(path), sha256=digest(path)) for path in FONTS],
                    contrast=contrast(), images=images)
    (OUT / "asset-checks.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(f"RENDER OK: {len(images)} PNG; no text elision/clipping/peer overlap; min contrast {min(contrast().values())}:1")


if __name__ == "__main__":
    main()
