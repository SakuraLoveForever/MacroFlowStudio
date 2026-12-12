# Macro 控制台升级：复用决策

查询日期：2026-12-02（Asia/Shanghai）。本阶段只研究和设计，不安装、升级依赖，不修改应用代码。

## 结论

沿用 Python 3.13、PySide6 Essentials 6.12.0、PySide6-Fluent-Widgets 1.11.3。以 UI UX Pro Max 的设计系统流程为主参考，使用现有 Qt 模型、信号、控件与图标；不引入 Web 栈，不迁移 Rust，不整体替换日志控件。

| 上游 | Star（本次 GitHub API） | 维护 / 发布 | 许可与采用方式 | 适配成本 / 风险 |
|---|---:|---|---|---|
| [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) / Next Level Builder | 156865 | 2026-12-01 有颜色处理代码修复；API latest release v2.15.0，2026-08-13 | [MIT](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill/blob/main/LICENSE)；参考语义 token、层级、间距、状态及可读性流程，不加入运行时 | 低；目录含移动端建议，须筛除触摸/手机导航等不适用要求 |
| [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) / zhiyiYo | 8188 | 2026-11-01 有 FluentSkin 实质功能提交；API latest release v1.7.0，2024-10-20，不能当作当前 PySide6 包版本 | [GPLv3](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/LICENSE)；本地包同为 GPLv3；继续使用已装 1.11.3 的按钮、输入框等，统一现有主题 | 低至中；不同分支/包版本不等同 GitHub release，分发仍须履行现有许可义务 |
| [Qt for Python 镜像](https://github.com/pyside/pyside-setup) / Qt for Python Team | 138 | 2026-12-01 有 iOS 部署代码提交；GitHub 无 latest release，实际版本以本地包/Qt 上游为准 | 本地 Essentials 元数据为 LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only；官方主源为 [code.qt.io](https://code.qt.io/cgit/pyside/pyside-setup.git/) | 低；这是现有核心依赖，镜像星数不反映成熟度；新增模块需单独核对许可和 Essentials 是否包含 |

以上三个仓库查询时均未归档。日期为接口返回日期，不用最新文档提交冒充代码维护。没有为了凑高 Star 候选选择无关 React 框架。API 原始元数据在本机 `.tmp/macro-upgrade-20261202/upstream-research.json`；近期提交摘要在同目录 `*-commits.json`。

## 实际能力与本项目映射

- [Qt QAbstractItemModel](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QAbstractItemModel.html)：保留模型/视图和成批行插入。当前 `pages/logs.py` 已有 `_LogModel.extend`、批量删除和刷新计时器；不是尚待实现的优化。增量更新须保留选择、滚动锚点、来源及日志顺序。
- [Qt QThread](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QThread.html)：耗时工作与控件更新分离，跨线程结果使用 queued signals；不要在工作线程调用 QWidget，不用 `terminate()` 粗暴取消。先审查现有任务线程/取消协议，再决定缺失部分；不额外套一层通用任务框架。
- [Qt QPropertyAnimation](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QPropertyAnimation.html)：只对确有收益的局部状态使用短动画，重复交互中断旧动画，减少动态效果时直接最终态。120–220 ms 是设计初值，不是已测帧率或强制操作延迟。
- [Qt QPlainTextEdit](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QPlainTextEdit.html)：官方提供追加纯文本及最大块数。但本项目日志已是多列模型且带来源/等级/过滤，不为这项能力替换成文本框，以免损失功能。
- [UI UX Pro Max 官方流程](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill/blob/main/src/ui-ux-pro-max/templates/base/skill-content.md)：先分析产品/平台，再形成统一设计系统；本次按桌面 Qt 约束人工整理为 `design-system/macro/MASTER.md`，不宣称运行了其 CLI 生成器。沿用 Tabler/Fluent 图标，不另装 Lucide。

## 后续最小落地与验证

1. 先审阅当前基线，选择可复现且结果可对照的热点。纯逻辑用同一数据集、重复次数、解释器及后台约束复测；线程改变另测取消、重复启动及迟到回调。
2. 蓝图批准后，先统一 shell 和共享 token，再逐页迁移工作台、库、编辑器、日志及设置。每阶段单独独立审查，不一次重写所有页面。
3. 不调整现有依赖版本；若发现版本缺陷，重新查对应分支 Issue/PR 并做最小复现再决策。当前未认定任何上游缺陷，未采用未经验证的补丁。
4. 本阶段图像是设计蓝图；后台逻辑测试不能证明实际窗口响应、DPI 排版或动画帧率。运行时视觉与交互验收留待人工确认。
