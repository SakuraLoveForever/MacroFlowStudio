# 插件主页面实施记录

日期：2026-12-02。实现基线：`05d091f7`，当前候选待独立验收，未提交。用户已明确确认推荐辅助页面蓝图；本阶段按 [批准的蓝图与字段映射](README.md#插件) 及 [MASTER](../../../design-system/macro/MASTER.md) 实施。两张插件 PNG 是设计预览，不是运行截图。

## 范围与复用

本阶段仅重组 `PluginsPage` 的主 catalog、导航、详情与上下文操作。保留原 `PluginSettingsPanel` 和业务子窗内部布局、参数字段、服务/协议/执行机制，不将选择等同运行。没有新增依赖、缓存、后台框架、动画或 timer。

复用项目已使用的 PySide6/Fluent Widgets、`scroll_page`、PageHeader、FlowLayout。设计方法沿用 [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) 的语义状态与信息层级，不集成 Web 组件。协调者实施前核对 Qt 官方 [QScrollArea](https://doc.qt.io/qt-6/qscrollarea.html) 的 widgetResizable/滚动与焦点能力、[QBoxLayout](https://doc.qt.io/qt-6/qboxlayout.html) 的方向与最小尺寸规则；本轮同时核对 [QTreeWidgetItem](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QTreeWidgetItem.html) 的分组、flags、隐藏、跨列及展开能力。使用原生分类项，不另造列表模型。

## 原入口与候选位置

| 原能力 | 当前候选与保留边界 |
| --- | --- |
| 插件目录、刷新、搜索、六个分类选项 | 页头目录/真实刷新；独立搜索/分类行。全部、后台入口、常驻与工具、奖励与制作、工作流设置、本地插件全部保留，搜索仍名称或说明，无虚构收藏/热度 |
| 列表名称/来源/状态 | 原 QTreeWidget 三列，五个不可选分类标题；无可见子项时标题隐藏；来源与完整状态 tooltip 保留。标题固定展开，不能折叠成看似无项目 |
| 选中、详情、上下文动作 | 普通/宽窗左列表右详情与动作；紧凑窗列表后操作，再详情。选择仅发 `pluginSelected` 并显示原提示；未启动、就绪、运行、结束/错误来自原业务，不伪造进度 |
| 后台入口 | 原四后台配置入口及冒险独立窗口；等待/时限/阻塞/预检/保存/立即运行/停止/取消全部走原回调与 guard |
| 常驻、奖励、制作、工具与工作流设置 | 原所有 rows/builders 与回调保留。安装/解除、清理、画面模式、恢复、结束微端、诊断及设置仍按服务真实能力出现；没有通过切页触发新游戏动作 |
| 本地脚本/外部插件 | discover、seeding 及一次性常驻服务恢复语义保留；脚本运行/设置/文件夹和内存重载条件保留。刷新仍重新发现，不伪装成内存刷新 |
| 内嵌参数页返回 | 原 panel 仍 deleteLater，不承诺草稿保留。保留搜索/分类/选中、列表滚动；新增保留独立正文滚动。打开参数页回正文顶部，返回恢复触发按钮焦点与两个滚动位置 |
| 刷新选择/锚点 | 用稳定 plugin key 保留仍存在且可见的项；列表首项或分类标题保留像素偏移与横位置。原来外部项被重建时，用原动作文字定位同插件的新按钮恢复焦点，消失/无同动作则回列表 |
| 消失/无匹配 | 删除插件后不自动选择另一插件、不显示旧动作；有其它可见项显示“请选择插件”，过滤无匹配显示“没有匹配的插件”，禁用选择。用户主动搜索/切分类仍可按原习惯定位首个匹配；`select_plugin` 仍清搜索/回全部并定位，未知键不关闭当前编辑器 |

源码 AST 比较记录 `.tmp/macro-plugin-console/method-diff.json`：67 个原方法中 57 个不变；10 个变化集中在构造、catalog/filter/selection、resize、内嵌导航和 discover 的列表状态恢复。`PluginSettingsPanel` 全部原方法与所有业务执行/停止/保存方法未改变。AST 相同不是运行正确性的替代证据。

## 桌面布局与状态契约

- 原生正文 QScrollArea 与 shell 底栏分离；不改默认 820×480 或最小 600×312，不增加移动端布局。
- 使用 viewport 宽减正文 margins，而非被内容最小宽撑大的 body.width；搜索和分类行使用 minimum/sizeHint，双列使用真实最小提示与桌面下限。字体变大可重排并滚动，不硬缩文字。
- 以 600/820/1280 对应的正文宽测试纵向/横向来回切换；只在模式改变时调整原 action_panel 的布局位置，不重建控件、不重复连接。header 同样按独立宽度 reflow。
- 上下文 action_box 继续用原 FlowLayout；返回底部/动画之类能力没有混入插件。原 1000ms 状态 timer 与 show/hide 生命周期不变。
- 类别/列表/当前上下文按钮/选择的 Tab 链按当前控件更新。QScrollArea 原生聚焦滚入负责正文可达；实际键盘、读屏与焦点滚入仍未运行验收。
- 列表改为原生 ScrollPerPixel，保证 top item 的像素偏移与 scrollbar 单位一致。分类标题是稳定字典中的原生 item，刷新只重建原本就会重建的外部 rows。

## 验证命令与结果

环境均为 Windows 后台，Python `C:/Python313/python.exe`：

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
```

### 基线与保留红项

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_plugin_catalog tests.test_qt_plugin_tabs tests.test_plugin_settings_controls tests.test_qt_external_plugin_guards
```

原产品未修改时：19 tests，4 errors、5 skips，exit 1。日志 `.tmp/test-logs/plugin-console-baseline.log`。4 errors 均为 `test_qt_external_plugin_guards` 的旧 SimpleNamespace fixture 缺 `context._apply_background_policy`，与本页 UI 改造无关；未修改该 fixture、context 或 guard/执行逻辑，不将它计为通过。

新增首轮 `tests.test_qt_plugin_console`：5 tests，1 failure、2 errors，exit 1；原页面缺 reflow/anchor 等新接口，日志 `plugin-console-red.log`。实施后5条通过。扩充真实 `_reload_external/_add_catalog_row/_filter_plugins` 调用测试时，两次发现测试 Mock 未提供 detail/status 字符串（`plugin-console-expanded-second.log`、`plugin-console-expanded-third.log`），已修正 fixture，未放松断言；此后13条通过。最终新增15条，无 skip；全部执行真实页面方法，原生 widget 与服务副作用均 mock，不声称运行过 native QTree 或真实窗口。

曾扩大执行 `tests.test_qt_startup_imports tests.test_qt_plugin_console tests.test_plugin_page_visibility tests.test_compact_shell_and_plugins`：27 tests，3 errors，exit 1，日志 `plugin-console-startup-expanded.log`。其中两处为 Task 9 模块页新装配的旧 fixture，另一处为插件新 viewport 几何未配置；协调者统一交 Task 9 实现者迁移 clean `test_qt_startup_imports.py`，避免并发写同文件。本候选未编辑它；最后命令已带此文件重跑通过，不能据此抹去原失败。

### 最终相关检查

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_qt_plugin_console tests.test_qt_startup_imports tests.test_qt_plugin_catalog tests.test_qt_plugin_tabs tests.test_plugin_settings_controls tests.test_plugin_cards tests.test_plugin_page_visibility tests.test_plugin_page_excludes_interval tests.test_background_game_plugin_ui tests.test_background_plugin_guards tests.test_qt_plugin_dialog tests.test_qt_plugin_config_dialog tests.test_plugin_settings_validation tests.test_plugin_settings_concurrency --timeout 180
```

imports/tests/compile 全部 exit 0；**110 tests，95 pass、15 skips**。报告 `.tmp/test-logs/dev-check-related-1796192212149946100.json`，完整分项日志同名前缀，调用摘要 `plugin-console-final2-dev-check.log`。之前103条检查亦通过（报告 `1796191982563528800`、`1796192125616343300`），不是新增分组与startup最终证据。

新增15条覆盖独立 viewport 与 sizeHint 重排、三档来回切换不重建、构造信号/timer、像素/分组锚点、真实 discover 重建时的 key/焦点/一次恢复、移除不误选、空状态、内嵌设置返回、显式选择、Tab链、分类标题/过滤。clean `test_qt_plugin_catalog.py` 仅迁移移除后空态与正文布局契约，原业务断言保留；该旧 GUI 子进程测试本次仍被 runner 跳过，没有增 skip 或将它冒称通过。

限定 diff-check 与新文本 whitespace 检查均 exit 0。候选4文件 SHA-256 与当前 shared startup fixture 的只读依赖摘要记录在 `.tmp/macro-plugin-console/candidate-sha256.json`。等待协调者安排 fresh reviewer。

## 未验与性能边界

未创建 QApplication/QGuiApplication/QWidget/Tk，包括 offscreen；未初始化完整 AppContext，未发送游戏输入/协议，未启动软件界面。未跑全量、EXE/ZIP、真实 DPI/多屏、像素/字体截断、键盘/读屏或动画帧率。预览蓝图、mock 装配和通过的后台契约不等于运行时视觉验收。

本阶段未改变 discover 执行成本、状态服务或线程模型，未做本页性能比较，**不宣称切页/刷新实际耗时或资源占用已经降低**。原 discover/showEvent 的磁盘与服务副作用及真实 UI 响应成本仍需适合的独立测量；不通过移除必要工作制造加速。

## 独立验收结论

第1轮独立review PASS，限获准后台范围。reviewer自行运行完整related：110项、95通过、15跳过，imports/tests/compile全部exit0，报告`.tmp/test-logs/dev-check-related-1796192407029993700.json`。独立3条边界全部通过：过滤保留选择、无匹配清空、失效锚点不误选，以及带信号屏蔽语义的刷新恢复；探针`.tmp/macro-plugin-console-review1/review_boundaries.py`，日志`.tmp/test-logs/plugin-console-review1-boundaries.log`。候选4文件及startup依赖首末hash一致，67项原方法中57项AST未变，参数面板和执行/停止/保存方法全部未变。旧catalog测试迁移保留业务断言，无新增skip。

独立再次运行external_plugin_guards仍3项4errors，缺fixture `_apply_background_policy`，已核对该调用存在于基线，当前候选未更改执行路径；保留`.tmp/test-logs/plugin-console-review1-existing-guards.log`。未验证GUI/offscreen、DPI、键盘/读屏、游戏、全量、性能及打包；不宣称全仓绿、运行时视觉通过或本阶段性能加速。
