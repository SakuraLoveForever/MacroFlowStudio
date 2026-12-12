# 雷姆 UI 方案补齐

依据：已获用户确认的 `docs/superpowers/specs/2026-10-26-qt-rem-ui-design.md`、`docs/design/qt-rem-reference.png` 和本轮“继续直到完全符合方案”。本轮另获用户明确授权启动、截图、操作界面验收。

使用现有 PySide6 原生控件和业务回调，不添加主题框架，不改数据文件格式。当前 checkout 含要继续完成的 Qt 布局改动，直接复用并提交本任务相关文件，保留其他插件工作。

## 任务 1：模块弹窗

- 新增 `widgets/disclosure.py`：`Disclosure(title, content, expanded=False)`，原生可聚焦切换按钮、可见性和箭头同步；无持续动画。
- `module_editor.py` 移除标签页结构。单一滚动表单按基本信息、识别设置、成功后动作、超时处理排列，固定底部识别测试、取消、保存。
- 识别高级选项默认折叠；复查、保持、冷却、OCR 偏移完整保留。成功代码段、超时代码段折叠；纯动作、识图分类等既有可见性规则保留。
- 先写无窗口装配与折叠状态测试；保留并运行模块编辑/保存验证测试。

## 任务 2：工作流主区域

- 工作流库移入可切换的原生停靠面板，信息和运行高级选项默认折叠，避免占据主表宽高。
- 顶部运行、暂停、停止可直接操作，文件操作收入菜单；步骤表与运行日志上下分栏，初始比例约 1:1。
- `log_model.py`：QtCore 有界 4000 行模型，时间/类型/信息三列、级别前景色、文本与类型筛选，处理既有日志字符串；复用 context.logAppended 和 context.log_lines。
- `widgets/log_panel.py`：运行日志卡片，类型筛选、搜索、清空当前视图，表头与空状态，不产生第二套文件日志。
- 先测日志拆分、界限、筛选及信号/装配，再测现有工作流功能。

## 任务 3：侧栏和样式

- `app.py` 导航下方空间完整用于立绘，将目标窗口选择移至独立的底部工具区。立绘按高度呈现、水平居中裁切，避免小头像式的等比缩小，仍只出现在侧栏。
- 默认 1180×780 和最小窗口下检查实际留白；保留原生窗口缩放/DPI，不手写无边框窗口管理。
- `theme.py` 新分组、折叠、日志状态使用统一 8px 间距、8px 圆角、正文 10–11pt/辅助 9pt/分组 12pt。输入总高度 34–36px，危险动作保留语义。

## 任务 4：验收与交付

- 先运行相关测试，完成一次完整守卫测试；仅有新修复时重跑必要范围。
- 使用真实窗口对照参考：主工作流、模块编辑、折叠切换、搜索/类型筛选、最小窗口尺寸、侧栏不遮挡。不得触发真实宏执行或删除用户数据。
- 更新 `docs/design/qt-rem-acceptance.md`：逐项记录结果、截图与实际限制；不以后台测试代替观感验收。
- 提交本任务相关代码和验收记录，不构建、不打包、不 push。

## 开源复用筛选（2026-10-26）

GitHub API 本次核验；日期列是最近提交日期/最新 Release 日期，最新提交是否为实质业务维护需进一步审查，不据此宣称近期维护。

| 项目 | Stars | 提交 / 发布 | 许可 | 适配与取舍 |
|---|---:|---|---|---|
| [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) | 8141 | 2026-10-17 / 2024-10-20 v1.7.0 | [GPL-3.0](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/LICENSE) | Python Qt，支持扩展设置卡片；换用会引入整套 Fluent 视觉与许可核查，适配成本中。本轮仅参考设置折叠思路 |
| [PyQtDarkTheme](https://github.com/5yutan5/PyQtDarkTheme) | 757 | 2022-12-25 / 2022-12-25 v2.1.0 | [MIT](https://github.com/5yutan5/PyQtDarkTheme/blob/main/LICENSE.txt) | Python PySide/PyQt，提供通用深色主题；不能实现页面结构，和现有雷姆 QSS 重叠，整合成本中，不引入 |
| [QDarkStyleSheet](https://github.com/ColinDuquesnoy/QDarkStyleSheet) | 3090 | 2023-11-28 / 2023-11-28 v3.2.3 | [仓库复合许可，API 未识别](https://github.com/ColinDuquesnoy/QDarkStyleSheet/blob/master/LICENSE.rst) | Python Qt 多绑定主题，需另核资源许可；同样不能补齐布局，替换样式成本中，不引入 |

三个仓库均未归档。推荐直接使用已安装 PySide6 的 QToolButton、QScrollArea、QSplitter、QAbstractTableModel、QSortFilterProxyModel；无需安装候选库。只实现针对当前业务的折叠装配和日志显示，集成成本低，不复制候选代码。

## 执行记录

- 预检：模块折叠组件供模块编辑器和工作流高级选项共用；日志模型只依赖 QtCore，日志面板消费它；其他业务回调不更名。
- 决定：继续使用当前工作区；用户要求直接连续完成既定方案，不重复进行选型/方案审批。
- 决定：工作流库使用独立可打开的非模态 QDialog，替代计划中的停靠面板；现有页面为 QWidget，避免为一个库列表引入第二层 QMainWindow 停靠架构，保留同一列表和打开回调。
- 任务 1–3 已完成；布局/日志测试先失败后通过，真实 Qt 构造测试还发现并修复进程名复合控件调用错误、两个字段联动遗漏和状态栏 QSS 高度覆盖问题。
- 最小窗口检查发现 QStackedWidget 会把未显示脚本页的最小尺寸提示施加给主窗口；已将 stack 的尺寸策略设为 Ignored，保留主窗口明确的 1040×700 下限，并取消双重内容边距。
- 任务 4 已完成：最终源码全量守卫测试 2526 项、45 跳过、无失败（99.475 秒）；真实 Qt 专项 4 项通过；默认/最小窗口原生渲染检查通过，截图和验收表已保存。独立复核未发现剩余重要代码问题。
