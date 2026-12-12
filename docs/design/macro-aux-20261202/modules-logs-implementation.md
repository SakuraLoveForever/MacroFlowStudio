# Task 9：模块 / 日志主页面实施候选

状态：前两轮 fresh reviewer 均返回 FAIL，第三候选已重新冻结，交协调者安排最后一轮 fresh reviewer。本文不是独立验收结论，也不是真实 GUI 验收。

基线：`05d091f7`；工作目录 `E:\dev\my_projects\Vibe Coding\Macro`。仅实施已批准的模块三图和日志两图，不改原蓝图、source-map、MASTER、业务弹窗、壳层执行路由或已有 dirty 文件。不提交、不推送、不打包。

## 候选范围

- `src/macroflow/ui/qt/pages/modules.py`
- `src/macroflow/ui/qt/pages/logs.py`
- `tests/test_qt_module_log_console.py`（新增）
- `tests/test_qt_module_workspace.py`（首轮审查后获准迁移的 clean fixture）
- `tests/test_qt_logs_clear.py`（首轮审查后获准迁移的 clean fixture）
- `tests/test_qt_startup_imports.py`（第二轮审查后获准独占修复的 clean 装配 fixture）
- 本文件（新增）

首轮四文件 SHA-256 清单保留于 `.tmp/macro-module-log/candidate-sha256.json`，第二轮六文件清单保留于 `.tmp/macro-module-log/candidate-round2-sha256.json`。第三候选七文件清单另存 `.tmp/macro-module-log/candidate-round3-sha256.json`。没有共享 `models.py`、theme 或其他 dirty fixture 修改，没有新增依赖。

## 复用与取舍

重新核对 Qt 官方 [QItemSelectionModel](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QItemSelectionModel.html) 与 [QScrollArea](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QScrollArea.html)：使用原生选择模型恢复当前项与行选择；model reset 后不继续使用旧 index。保留当前 ModuleTableModel 和双 ModuleFilterProxy，在页面层按稳定模块 key 映射新 index，而不是再读一遍磁盘。

滚动继续采用项目已有 `scroll_page` / Qt widgetResizable 能力，页头和命令带复用 PageHeader、ResponsiveRow、FlowLayout。FlowLayout 的既有 Qt BSD 适配与许可证原样保留；未引入网页组件或动画库。选择已有 PySide6/Fluent 原语，而不是增加另一套模型、日志存储或通用 UI 框架。

## 模块页映射

| 能力 | 当前候选 |
| --- | --- |
| 刷新、新建 | 页头“刷新内存列表”“新建模块”，连接原 `_reload` / `_create`；刷新不进入编辑器，不清草稿 |
| 类别、搜索、类型 | 原两个 tab、两个代理与对应类型下拉保留；搜索仍匹配名称、key、模板等原字段 |
| 单行编辑、更多 | tab 命令带；单行选择与勾选集合分离，无当前项禁用所有单行操作 |
| 批量 | 全选、部分勾选、真实勾选计数、启用所选、禁用所选；目标仍裁到可见动作 key；识别 tab 隐藏批量控件 |
| 测试识别 | 独立按钮和原测试单元格入口，不执行动作；没有识别条件时显示说明，不凭空登记“通过”；模块已替换/删除时丢弃旧回调 |
| 九列 | 不删除字段；识别 tab 仍只隐藏无意义的勾选列。大窗完整顺序；普通/紧凑顺序为勾选、名称、分类、识别、状态、测试、区域、阈值、修改时间，右侧表内横滚 |
| 排序 | 修改时间默认倒序，原表头排序入口保留 |
| 详情 | 当前模块名称、可选取的 key 与操作语义；大窗直达编辑/引用/加入/删除，小窗通过常驻编辑/更多完成同一操作 |
| 更多 | 复制、启停、加入脚本、查看引用、从脚本移除、撤销移除、模板区域、图像采用情况、删除全部保留 |
| 右键 | 识别测试、可能实际执行动作的“测试指定次数”、复制、分类切换、全局转换/复制原样保留；次数窗及限制不改 |
| 业务窗 | 原编辑器、脚本选择、引用表、模板区域、图像采用（含全部/已采用/未采用筛选）内部原样 |
| 刷新状态 | 对两表保存 current key、top key/像素偏移、横纵滚动；reset 后恢复仍存在且可见的 current key，删除/换类后不选下一条；保留仍有效勾选，测试缓存依原模型清空，不冒充复测 |

页内刷新不重建控件、不重新连接信号。表格列宽重算先于恢复滚动。批量保存失败恢复原 registry 并显示真实错误，编辑器草稿不参与刷新。

## 日志页映射

| 能力 | 当前候选 |
| --- | --- |
| 页头 | 寻路小地图开关、清空视图、更多；清空继续原确认/取消，不更改磁盘或 context store |
| 搜索 | 原全文角色匹配来源、级别、原文；不增加独立来源/级别过滤器 |
| 跟随 | 自动滚动偏好与真实历史阅读分开；状态展示实时跟随/历史阅读/关闭偏好与新增计数；返回底部不改变保存偏好 |
| 批接收 | 保留原 60ms single-shot timer、四来源 bounded history 和 proxy persistent anchor；仍按批更新模型/计数/阅读状态，不逐条刷新控件 |
| 锚点 | 批插入/保留数裁切时恢复幸存 top index 与像素偏移、横位置；QtCore 测试覆盖幸存选择不被逐批插入/删除清空 |
| 更多 | 打开日志目录、导出全部保留行、每来源保留条数与磁盘清理周期；导出包含搜索隐藏行和多行原文，取消保存不写文件 |
| 定位 | 保留 `focus_message`、`focus_latest_error`、复制及完整提示；定位历史日志不更改跟随偏好 |
| 地图 | 仍是 NavigationMinimapPanel，寻路数据业务不改。紧凑首视口默认隐藏；用户主动显示时保留选择，不够并排则纵向排列 |
| 已有边界 | 更改保留条数仍走原 model.replace/reset。此候选不宣称保留数变化后任意旧索引或选区都保持；无关偏好刷新不再强行回底 |

两页正文独立滚动，不参与固定 shell footer；底栏仍由原 `task_kind` 路由执行已有脚本/工作流。空态、禁用、真实错误、选择与 accessibleName 使用原生控件语义；按钮不新增动画、轮询或假进度。模块页切换紧凑布局时调整 Tab 链；实际键盘和读屏仍未验。

## 三档布局后台契约

以 600/820/1280 客户区对应的正文宽度进行 mock 契约测试，重排宽度来自 **scroll.viewport().width() 扣 body layout margins**，不是内容自身 width/minimumSizeHint 的反馈值。模块/日志筛选行同时考虑 minimumSizeHint/sizeHint、minimumWidth 和 spacing。viewport Resize 触发重排；控件/连接复用，不在 resize 中重建。

模块紧凑时先表格、后批量/测试/详情，外层向下滚动；普通窗批量带在表前；大窗九列和详情直达按钮。日志小地图按可用宽度横向/纵向，默认紧凑隐藏。字号放大依既有 Qt point size 和内容提示，允许换行与滚动，不硬缩字。本段是后台布局/调用契约，不是实际像素截图证明。

## 实际验证记录

所有 Python 命令均使用 `C:/Python313/python.exe`，环境：

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
```

1. 现状基线（实施前）：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_module_tabs tests.test_qt_module_library tests.test_qt_module_category tests.test_qt_module_delete tests.test_qt_module_recognition_test tests.test_qt_module_workspace tests.test_qt_logs_clear tests.test_qt_log_follow_and_mini_anchor tests.test_qt_log_scroll_response tests.test_qt_log_store
```

exit 0；54 tests，skipped 18。日志 `.tmp/test-logs/module-log-baseline.log`。

2. TDD 红灯：`& C:/Python313/python.exe tests/run_headless.py tests.test_qt_module_log_console`。首轮 exit 1；10 tests，2 failures + 7 errors，覆盖原缺失的稳定 key 恢复、勾选计数、新装配/重排和阅读状态接口；日志 `module-log-red.log`。首次实现后同命令 exit 1、1 error，mock 装配发现拆分方法后 `NoticeReporter(context)` 局部名失效，改为 `self.context`；日志 `module-log-green-first.log`。失败记录保留，未削弱断言。随后组合 64 tests / skipped 18 / exit 0，日志 `module-log-green-second.log`。

3. 新增覆盖扩至 21 tests。`module-log-expanded-first.log` 为当时 18 tests exit 0；`module-log-columns-headless.log` 为 21 tests exit 0（之后仅增强列重排断言，最终 dev_check 已覆盖）。新套件没有 GUI skip。组合命令在第1条模块列表前加 `tests.test_qt_module_log_console`，曾运行 75 tests / skipped 18 / exit 0，日志 `module-log-final-headless.log`；最终源码与测试以第4条为准。

4. 最终冻结前：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_qt_module_log_console tests.test_qt_module_tabs tests.test_qt_module_library tests.test_qt_module_category tests.test_qt_module_delete tests.test_qt_module_recognition_test tests.test_qt_module_workspace tests.test_qt_module_editor tests.test_qt_module_editor_compact tests.test_qt_logs_clear tests.test_qt_log_follow_and_mini_anchor tests.test_qt_log_scroll_response tests.test_qt_log_store --timeout 180
```

imports exit 0；tests exit 0，107 tests / skipped 20；compile exit 0。包括开发契约/状态测试、21 条新回归及相关模块/日志测试。报告 `.tmp/test-logs/dev-check-related-1796191124700850000.json`，对应 `-imports.log`、`-tests.log`、`-compile.log`；调用摘要 `module-log-freeze-dev-check.log`。此前两次 dev_check 亦全部 exit 0，报告 `1796190984586006400`（新增构造契约前）、`1796191039100741100`（最终列重排前），不将它们当最终候选证据。

新增测试使用真实 QtCore model/proxy/QItemSelectionModel 验证 reset 后 key 恢复、删除不误选、勾选、四来源插入/裁切、过滤与导出；界面装配/resize 用 Mock 控件与原方法执行，不是仅检查 AST 字符串。自建 QCoreApplication 有 owned cleanup，不销毁外部既有 app。未创建 QApplication/QGuiApplication/QWidget/Tk 或完整 AppContext，没有离屏窗口、截图、游戏输入/协议或性能采样。

## 跳过与未验

首轮 20 个 skipped 来自现有 GUI/桌面识别/隐藏窗口子进程测试，被允许的 headless runner 拦截。首轮 `test_qt_module_workspace` 仍含窄窗隐藏列/无横滚旧布局断言，与已批准九列横滚契约不一致，独立审查要求迁移；本次对获准的 clean fixture 更新该契约，详情见下节。没有新增 skip，也没有把未执行的 GUI 测试写成通过；未修改旧 dirty 测试。

未跑全量（任务明确要求按风险取相关检查），未运行 UI、真实键盘/读屏/DPI/字体上下界/跨屏/动画帧率或实际游戏执行，未构建 EXE/ZIP。后台 mock/QtCore 证据不等于真实视觉验收，也不构成 GUI 性能收益结论。待协调者提供完整候选给 fresh reviewer 后继续。

## 首轮 FAIL 与第二轮返工

独立审查确认两项问题，首轮版本不具有 PASS：

1. 日志筛选期间屏蔽瞬时滚动通知后，没有按最终滚动范围重新计算 `_following_tail`。40 行、5 行视口从 35/35 筛到 5/5，再清搜索恢复到 5/35 时，首轮仍显示“实时跟随 / 已在底部”，返回底部禁用，下一批有强滚风险。原证据 `.tmp/macro-module-log/review1_checks.py` 和 `.tmp/test-logs/module-log-review1-search-boundary.log` 原样保留。
2. 两个 clean GUI fixture 的旧几何断言没有迁移：模块窄窗隐藏列和强制无横滚、普通窗删除按钮直达、日志全部表格需在页面矩形内并占 55% 高度，与批准后的九列横滚 / 仅宽窗详情直达 / 正文滚动契约冲突。

重新查阅 Qt 官方 [QAbstractSlider](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QAbstractSlider.html) 的 range/value 语义：范围变化和数值变化不是同一事件，范围恢复不保证 value 再次改变。采用最小修复：搜索完成后直接读取当前 scrollbar value/maximum，通过既有 `_scroll_position_changed` 更新真实状态，不改自动滚动偏好，不增加 timer 或滚动操作。识别目标原地替换假设已由 reviewer 撤回；本次没有为其添加防御补丁。

正式回归 `test_filter_then_clear_reconciles_tail_before_the_next_live_batch` 使用真实 QtCore proxy 的 rowsInserted/rowsRemoved 信号模拟原生范围 clamp，完整断言 35/35 → 5/5 → 5/35，历史文案、返回底部启用、下一批保持 5/36、不调用 scrollToBottom、保留已勾选偏好且不保存新偏好。

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_module_log_console.LogConsoleTests.test_filter_then_clear_reconciles_tail_before_the_next_live_batch
```

修复前 exit 1、1 failure：`.tmp/test-logs/module-log-round2-search-red.log`。修复后同命令 exit 0：`module-log-round2-search-green.log`。首轮审查和本轮红灯没有覆盖或删除。

clean fixture 迁移保留原业务断言与测试方法，不增加 skip：模块仍检查 tab/搜索顺序、九列、表头顺序、实际溢出有横滚、紧凑外层可滚至详情、当前选择启用删除、普通窗菜单删除及大窗按钮直达；日志仍检查四来源时间线、全文过滤、定位、颜色、清空与导出，几何改验正文归属、viewport 可滚至控件、紧凑纵滚，不要求整个表始终在第一屏。仅修改 GUI 脚本，未运行它们。对应无 GUI 装配/重排契约加强了 scroll_page、最小宽为 0、三档批量位置、宽窗按钮状态与 splitter 最小高度断言。

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_module_log_console tests.test_qt_module_workspace tests.test_qt_logs_clear
```

exit 0，31 tests / skipped 9；22 条新后台回归全部运行，9 条原 GUI 用例仍由 runner 拦截。日志 `.tmp/test-logs/module-log-round2-fixtures-headless.log`。最终相关 dev_check 见本节冻结验证补记；其余未验项与上文相同。

第二轮冻结验证：再次运行上文第4条完整 `tools/dev_check.py related ... --timeout 180` 命令，imports/tests/compile 均 exit 0；108 tests / skipped 20，包含22条新后台回归。报告 `.tmp/test-logs/dev-check-related-1796191775462567800.json`，对应 `-imports.log`、`-tests.log`、`-compile.log`；调用摘要 `.tmp/test-logs/module-log-round2-final-dev-check.log`。限定六文件 `git diff --check` exit 0，六文件逐行 trailing whitespace 检查通过；清单 `.tmp/macro-module-log/candidate-round2-sha256.json`。首轮 manifest、review 脚本及失败日志全部保留。GUI fixture 的真实几何/交互验证仍未运行；未扩大到全量、GUI/offscreen、完整 AppContext、游戏、提交、推送或打包。

## 第二轮 FAIL 与第三候选返工

第二轮 reviewer 的真实 Qt 延迟布局边界推翻了“同步 model signals 后立即读 range 已足够”的假设。原探针 `.tmp/macro-module-log-review2/review2_boundaries.py` 与失败日志 `.tmp/test-logs/module-log-review2-deferred-range-only.log` 保留：过滤后 range 可能由事件循环稍后更新；清搜索从 5/5 增长到 5/35 时 value 不变，不产生 valueChanged，旧实现仍误报跟随，下一批 `scrollToBottom` 一次。前两轮候选均没有 PASS。

核对 Qt 6.12 官方源码 [QTableView::rowCountChanged / updateGeometries](https://github.com/qt/qtbase/blob/v6.12.0/src/widgets/itemviews/qtableview.cpp) 与 [QAbstractItemView::doItemsLayout](https://github.com/qt/qtbase/blob/v6.12.0/src/widgets/itemviews/qabstractitemview.cpp)，本次使用两项现有原生能力：

- 搜索过滤与非空日志批次中，分别在 `_updating_logs` 保护期间调用一次 `table.doItemsLayout()`，同步真实布局，再恢复锚点/读取范围。不是逐条日志重排；空批次不调用，也不添加定时器或固定等待。
- 监听 scrollbar `rangeChanged`，与 valueChanged 共用真实位置判定。窗口/内容范围变化但 value 不变时也更新阅读状态；内部批次的瞬时范围变化仍受 `_updating_logs` 保护，不提前取消本来在尾部的跟随。

这是纠正时序的真实布局成本：每次过滤与每个非空60ms合并批次新增一次显式原生布局同步。未进行性能采样，不宣称日志速度、CPU或GUI收益；保留已有批接收/历史锚点/横位置，没有另建日志框架。

新增正式 QtCore 回归同时覆盖“事件延迟 layout + range-only”与“原生显式同步 layout”两种时序：范围收缩、扩大、空结果、清搜索、下一批保持历史、关闭偏好、返回底部不改偏好、窗口范围增减、批内 rangeChanged 不丢 tail，以及一次批布局而不是逐条布局。真实 QObject 信号、proxy/model 和 QCoreApplication 事件循环运行；控件仍是 Mock，没有 QApplication/QWidget 或 offscreen。

正式红灯命令：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_module_log_console.LogConsoleTests.test_deferred_filter_clear_and_empty_results_reconcile_before_next_batch tests.test_qt_startup_imports
```

exit 1，6 tests，1 failure + 3 errors，日志 `.tmp/test-logs/module-log-round3-deferred-startup-red.log`。failure 复现 delayed range 导致 stale tail；3 errors 对应模块列宽/构造 fixture 以及并行 Task10 插件构造 fixture，未归为无关基线。

获准独占修复 `test_qt_startup_imports.py`：列宽回归使用真实 QtCore ModuleTableModel 并期待九列（仍验证隐藏不测量、显示仅测量一次），无选中项使用无效 QModelIndex，空 stack 模型 rowCount 设为0。`scroll_page` 的 viewport width 设为728，准确支撑 Task10 新装配的宽度算术；该修复已通知 Task10 实现者，不改插件产品或屏蔽其构造方法。所有原业务/装配断言保留，无新增 skip。

上述修复后初次组合28 tests exit0，日志 `module-log-round3-deferred-startup-green-first.log`。随后增强真实信号回归时，直接绑定 SimpleNamespace 方法触发 PySide weak-reference 夹具错误（3 errors），日志 `module-log-round3-expanded-green.log`；改用闭包转发到同一实际方法后30 tests exit0，日志 `module-log-round3-expanded-green-fixed.log`。再增加同步/延迟两种子情况，同命令组合仍30 tests exit0，日志 `module-log-round3-range-modes-green.log`。失败未覆盖、未删断言。

第三候选最终命令：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_qt_module_log_console tests.test_qt_startup_imports tests.test_qt_module_tabs tests.test_qt_module_library tests.test_qt_module_category tests.test_qt_module_delete tests.test_qt_module_recognition_test tests.test_qt_module_workspace tests.test_qt_module_editor tests.test_qt_module_editor_compact tests.test_qt_logs_clear tests.test_qt_log_follow_and_mini_anchor tests.test_qt_log_scroll_response tests.test_qt_log_store --timeout 180
```

imports/tests/compile 均 exit0；116 tests / skipped20，包含25条模块/日志新后台回归与5条 startup imports 装配检查。报告 `.tmp/test-logs/dev-check-related-1796192292018391600.json`，对应 `-imports.log`、`-tests.log`、`-compile.log`；调用摘要 `.tmp/test-logs/module-log-round3-final-dev-check.log`。七文件限定 diff-check exit0，trailing whitespace 检查通过；哈希见 `candidate-round3-sha256.json`。首两轮证据/manifest保留，第三候选等待 fresh reviewer，不把本记录当独立通过。

未验：GUI fixture 实际几何、Qt真实窗口布局/绘制时序、真实键盘/读屏/DPI、性能及游戏运行；无全量、GUI/offscreen、完整 AppContext、游戏输入/协议、commit/push/build。

## 独立验收结论

第3轮独立审查PASS，限获准后台范围。reviewer自行运行第三候选完整related命令：116项、96通过、20跳过，imports/tests/compile均exit0，报告`.tmp/test-logs/dev-check-related-1796192446315880100.json`。独立QObject scrollbar/真实proxy/事件循环4条边界全部通过，覆盖过滤后未drain立即收批次、正常跟随/关闭偏好、range-only/空结果、retention幸存锚点；探针`.tmp/macro-module-log-review3/review3_boundaries.py`，日志`.tmp/test-logs/module-log-review3-boundaries.log`。七候选首末hash一致，16项原业务方法AST与基线相同，两份旧布局fixture业务断言保留。前两轮失败及返工证据继续保留。

未验证实际GUI、DPI、键盘/读屏、绘制帧率、真实游戏、全量及打包；每批显式布局成本尚未测量，不声称本阶段性能加速或全仓测试通过。
