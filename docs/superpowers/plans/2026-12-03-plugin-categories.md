# Plugin Categories Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 按用户已确认蓝图实现分类标题整行折叠，并清晰区分标题和插件内容。

**Architecture:** 复用现有QTreeWidget父分类/子插件及原生展开状态，不替换插件模型或执行服务。局部样式用现有颜色与字体体系；分类交互不得当作插件选择，不因刷新/搜索重置用户阅读状态。

**Tech Stack:** Python 3.13、现有PySide6/Qt Widgets；无新依赖。

**Spec:** docs/design/plugin-categories-20261203/README.md，用户2026-12-03回复“可以”批准preview.png。基点38b2b713。

## Global Constraints

- 仅插件列表分组；不改插件执行、全局快捷键和其它页面。
- 只读调研已核UI UX Pro Max与Qt官方QTreeWidget/QTreeView文档，沿用原生能力。
- 不构造GUI/离屏QApplication/QWidget/完整AppContext，不启动run.bat验证；仅项目允许的后台检查与QtCore/mock。
- 保留0a258bb9启动初始化修复：事件过滤器只能在依赖控件完整后安装。
- 日志放.tmp/test-logs/，临时材料放.tmp/plugin-categories/；不混入无关dirty，不打包不push。

## Review Focus

- 箭头与整行点击不能各自翻转一次导致无效；分类双击不能触发插件或非预期重复展开。
- 折叠包含当前插件的组、用键盘聚焦分类，不丢插件选择/详情/状态。
- 搜索临时展开，清空恢复；刷新及状态定时更新不打断手动折叠。
- 空分类、被过滤/删除的插件、折叠组的滚动锚点须符合原有选择清理语义。
- 构造事件提前到达、字体缩放、标题样式被全局QSS覆盖等边界必须检查；后台绘图合同不作真实GUI证明。

## Task 1：原生分类折叠与层级样式

**Files:**
- Modify: src/macroflow/ui/qt/pages/plugins.py
- Create: tests/test_qt_plugin_categories.py（如现有console测试足以覆盖可沿用，不强制新抽象）
- Modify when required: tests/test_qt_plugin_console.py、tests/test_qt_plugin_construction.py
- Document: docs/design/plugin-categories-20261203/README.md、design-system/macro/MASTER.md、本计划。

**Interfaces:** 现有category heading及_catalog_rows、_filter_plugins、_selection_changed、_capture_catalog_anchor/_restore_catalog_anchor；保持插件key、3列来源/状态、动作按钮及调用者接口不变。具体局部事件/绘制辅助只为本列表服务，不另造通用组件框架。

- [x] 添加失败回归：标题/箭头单次切换、独立各组、键盘Enter/Space/左右键、分类不是插件、原插件点击不变。
- [x] 后台运行新测试确认真实缺口；保留失败日志。
- [x] 最小实施原生展开行为和标题/内容字重、背景、箭头、缩进、悬停/焦点；不使用每行widget或固定延时。
- [x] 补齐搜索前后状态、刷新/切页、隐藏选中项、空组及锚点回归；失败先修根因，不加猜测兜底。
- [x] 运行构造期事件回归和相关插件/壳层检查，必要fixture迁移保留业务断言。用tools/dev_check.py related覆盖imports/tests/compile。
- [x] 检查最终diff、记录真实已验/未验边界；冻结候选交fresh独立reviewer，最多3轮，PASS后仅提交本任务文件。

预期验证命令：C:/Python313/python.exe tools/dev_check.py related tests.test_qt_plugin_categories tests.test_qt_plugin_console tests.test_qt_plugin_construction tests.test_qt_plugin_catalog tests.test_qt_plugin_tabs tests.test_qt_runner_plugins tests.test_macro_console_shell。按实际新增模块名调整，不虚报未运行项。


## 第3轮当时结论（已被追加审查纠正）

第1轮修复刷新自动展开，第2轮修复原生选中高亮丢失；第3轮仍发现Fusion原生键盘NoUpdate gate阻断分类focus，独立1test1failure，未通过。已达三轮上限，不追加审查、不提交产品、不把158tests相关绿灯作为完整验收。待修复边界及复现见implementation.md，当前工作区是未提交候选，非完成版本。

## 用户追加授权与键盘修复续行

2026-12-03用户明确要求“继续修复插件分类的键盘导航问题，不要因为三轮审查上限停在半成品。这次允许追加审查，验证通过后再提交”。上一节是当时的失败状态，当前已恢复实施并获准追加独立验收；此前三轮FAIL证据不删除，不宣称已经通过。

- [x] 按Qt6.12完整键盘路径核实：实际Fusion hint为1，第3轮硬编码False为误判；未增加任何style包装或改动全局样式对象所有权。
- [x] 正式红绿覆盖原生gate及后续selection写入，Up/Down/Home/End/PageUp/PageDown跨组、普通插件行与Ctrl导航，不能直接setCurrentIndex跳过真实条件。
- [x] 保留前两轮鼠标折叠/刷新/搜索/原生高亮修复与构造期事件回归，运行相关检查及旧探针，明确未运行GUI。
- [x] 新冻结候选交fresh reviewer追加独立验收，通过后提交全部本任务相关改动，不push。


## 最终状态：源码实现及追加独立验收完成

追加fresh审查PASS：161 tests，OK(skipped=3)，imports/tests/compile全0，报告1796230894028091600；独立探针3 tests OK，构造期事件回归非skip，五候选文件首末一致。第3轮误判经实际Fusion QObject hint查询和完整键盘尾部合同纠正，原失败保留，不伪造产品修复。此前两轮真实问题已修复并保持回归。按用户要求仅提交本任务文件、不push；真实GUI视觉/DPI/读屏等仍待人工确认。
