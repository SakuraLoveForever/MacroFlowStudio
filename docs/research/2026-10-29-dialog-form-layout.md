# 编辑弹窗排版：GitHub 参考与落地

核验日期：2026-10-29。目标是改善现有 Windows / PySide6 编辑表单的对齐、密度和操作区层次，继续使用 `run.bat` 启动源码。

推荐复用现有 Qt 布局能力，参考 PyQt-Fluent-Widgets 的内容与操作区分隔、Qlementine 的统一尺寸规则，以及 qBittorrent 的原生表单和按钮栏。没有引入新依赖，也没有复制候选项目的代码或资源。

## 实时检索与比较

通过 GitHub API 搜索 `Qt widgets stars:>500`，并核验以下三个候选的仓库元数据、README、LICENSE、代码、近期提交和 Release。Qlementine Star 较少，但原生 Qt Widgets 尺寸规则与本次问题高度相关，因此纳入比较。三个仓库均未归档。

| 项目 | Star / 核验日期 | 实质代码维护 / 最新 Release | 许可证 | 技术栈与直接接入成本 | 本次采用方式与需调整部分 |
| --- | --- | --- | --- | --- | --- |
| [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) | 8,150 / 2026-10-29 | 2026-10-17，SwitchButton 实现；v1.7.0，2024-10-20 | [GPLv3](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/LICENSE)，README 另列商业授权 | Python / Qt；提供 PySide6 分支。作为库需安装对应发行包、替换控件和处理主题；中等成本 | 仅参考内容区 / 按钮区分离、统一间距；使用现有 QFrame、布局和主题实现。整体切换会扩大本次范围 |
| [Qlementine](https://github.com/oclero/qlementine) | 430 / 2026-10-29 | 2026-10-05，焦点框生命周期修复；v1.5.2，2026-10-05 | [MIT](https://github.com/oclero/qlementine/blob/dev/LICENSE) | C++ / Qt 6.8+，CMake 3.21+；README 使用 CMake 集成，本次未核实可直接安装的 Python 绑定。直接接入成本高 | 仅参考统一控件高度、留白和尺寸计算；用现有 PySide6 的字体度量和 QSS 完成，实施成本低 |
| [qBittorrent](https://github.com/qbittorrent/qBittorrent) | 41,190 / 2026-10-29 | 2026-10-26，HTTP 查询编码修复；release-5.3.0，2026-10-20 | [源码 GPLv2+，二进制 GPLv3+，含附加例外](https://github.com/qbittorrent/qBittorrent/blob/master/COPYING) | C++ / Qt / libtorrent；完整应用，不是 Python 表单库。整体集成成本高且不适用 | 仅参考原生表单、字段占满可用列、QDialogButtonBox；保留现有数据与回调 |

成本为本项目适配判断，不是经过验证的人日估算。PyQt-Fluent-Widgets 的近期提交比 GitHub 最新 Release 新，不能将两者日期混用。MIT 允许集成但须保留授权声明；GPL 项目如复制或链接需要另行评估分发义务。本次只参考布局思路，不复制实现。

## 原始实现依据

- [Fluent MessageBoxBase](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/qfluentwidgets/components/dialog_box/message_box_base.py)：内容与按钮使用独立布局，统一间距。本项目采用更紧凑的 16 px 外边距，不照搬其 24 px 留白。
- [Fluent SettingCard](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/qfluentwidgets/components/settings/setting_card.py)：文字与操作分别组织，行内垂直对齐。
- [Qlementine QStyle](https://github.com/oclero/qlementine/blob/dev/lib/src/style/QlementineStyle.cpp)：通过 theme 的 spacing / controlHeight 统一控件尺寸。
- [qBittorrent RSSFeedDialog](https://github.com/qbittorrent/qBittorrent/blob/master/src/gui/rss/rssfeeddialog.ui)：原生布局和独立 QDialogButtonBox。
- [Fluent 安装及绑定说明](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/README.md)、[Qlementine 构建要求](https://github.com/oclero/qlementine/blob/dev/README.md)、[qBittorrent 依赖概览](https://github.com/qbittorrent/qBittorrent/blob/master/README.md)。

本地查询原始结果保留在 `.tmp/dialog-layout-research/`，不随源码提交。

## 本次落地

- `fit_dialog` 统一 16 px 外边距、12 px 区域间距、底部细分隔线；紧凑窗口保留至少 380 px 的阅读宽度，同时受屏幕可用区域约束。
- 共用表单采用左对齐标签和一致列宽；长标签最多占 144 px 后换行。普通下拉框填满字段列，固定宽度的单位选择器保留紧凑尺寸。
- 数字输入框至少 112 px，并按范围内最长数字测量；保留数值右对齐和独立单位。日历内部年份编辑器明确排除，避免重新引入裁切问题。
- 坐标 X / Y 保留同一行，屏幕取点按钮紧邻坐标区域；鼠标按住时间、额外延迟等单位统一放在值旁边。
- 定时插件的名称、周期、检测间隔、触发条件和模块统一排成表单，选服和进程缺失弹窗使用同一套规则。
- 共用入口覆盖动作、模块、触发条件、路线、工作流步骤、冒险设置及相关设置弹窗；长表单仍滚动内容，保存 / 取消操作留在底部。

## 验证边界

遵守项目约定，不创建应用窗口、不截图、不执行可见界面检查。验证使用后台事件 / 布局策略测试、动作字段与坐标保存回归、源码编译检查及全量后台测试。实际视觉效果未进行界面验收，不能将后台策略测试称为截图验收。

工作区相关测试运行 56 项，55 项通过、1 项因需要 Qt 窗口跳过；全量运行 3096 项，3005 项通过、91 项按后台规则跳过，无失败或错误。独立暂存快照另行验证共用布局、字段保留、日历和主题；日志位于 `.tmp/test-logs/dialog-layout-*.log`。
