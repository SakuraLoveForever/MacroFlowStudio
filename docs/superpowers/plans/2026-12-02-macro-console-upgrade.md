# Macro 性能与控制台升级实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. 每个候选使用 independent-dev-review 的 implementer 与 fresh reviewer；主智能体验收后提交。

**Goal:** 更快、更清晰、更精致、更顺手，保持现有业务结果、取消与运行策略正确。

**Architecture:** 沿用 Python / Qt / Fluent、现有业务服务与任务状态。先优化已测扫描热点，再按已展示蓝图改造壳层与工作台，随后逐页补齐；禁止大规模无依据重写。

**Tech Stack:** Windows Python 3.13、PySide6-Essentials 6.12.0、Fluent 1.11.3；依赖版本不变。

**Spec:** `design-system/macro/MASTER.md`；基线 `docs/performance/macro-upgrade-20261202-baseline.md`。

## 授权与全局约束

- 后续明确确认：用户回复“确认，按推荐蓝图实施”，并更新目标为自主推进、无需再次逐项批准。两组已展示的脚本/多任务及模块/插件/日志/设置/管理主页面蓝图现已批准；保留原禁止可见/离屏GUI验证与不改业务语义限制。

## Task 8：已批准脚本与多任务页面实施

候选2第2轮独立审查PASS：文档命令/概览/执行选项、embedded队列表/添加区与三档重排已落地；原回调与standalone路径保留。首轮viewport最小宽反馈及dirty提示漏更新已修复。独立195项189pass/6skip，imports/compile通过，额外4探针通过；实际GUI/DPI/键盘仍未验，扩展/中间全量红项留档，详见设计目录implementation.md。下一阶段按已批准辅助页面蓝图继续。

先落地`macro-editor-20261202`的文档命令带、脚本文档概览与原独立源码入口、执行选项、多任务步骤/全局模块与添加区、三档重排/正文滚动。复用原控件/菜单/会话/保存运行回调，不删除隐藏编辑器业务，不改源码窗与业务弹窗内部。只做必要局部布局状态，不加通用UI框架。稳定选择/滚动按真实action/step标识保持；空只读/dirty/运行/停止/错误状态保留真实判断，不假进度。先红绿后台mock与QtCore契约，涵盖构造装配、窄窗分支、已有入口、保存失败/只读/忙状态与模型选择，不创建QWidget。实现范围脚本/工作流页面、必要app壳层对接及clean测试；fresh reviewer PASS后提交。真实视觉/DPI/键盘/动画仍报告未验。

- 用户在审阅蓝图后的回复“你需要独立判断，使用你推荐的方式进行下去即可”作为推荐方案及已展示蓝图的继续实施授权。未展示的新布局先形成可审核蓝图，保留审批边界。
- 复用当前 `private-work` checkout；大量既有脏文件不得恢复、替换或混入提交。此处不新建丢失当前业务改动的干净 worktree。
- 不启动或操作可见 UI，不通过离屏 QWidget 绕过 `tests/run_headless.py`。仅后台测试、编译和纯逻辑/模型测量；不能宣称运行时视觉或帧率已验证。
- 默认 `run.bat` 源码交付，不构建 EXE/ZIP，不 push。
- 日志 `.tmp/test-logs/`，诊断 `.tmp/macro-upgrade-20261202/`，长期工具 `tools/`。
- 不假进度、不固定等待、不减少验证/日志来制造提速。性能采样不与其它主动测试/渲染并发。

## Review Focus

1. Windows 路径大小写、UNC、盘符、目录边界、保留目录及符号链接：与当前 pathlib 语义等价。
2. 扫描期间和两次扫描之间新增/修改/删除/改名：不返回失效缓存，保留分类、排序、去重及错误处理。
3. start/stop 快速交替与旧 run 回调：停止清理未完成不得启新任务；错误不能被状态刷新清空。
4. 原生复杂工作流与首次/循环预设：保留只读/编辑路径、快捷键、目标窗口与私有桌面策略。
5. 600×312、820×480、字体放大：执行入口可达，滚动容器不遮挡正文；未运行的 Qt 渲染标明缺口。

## Task 1：扫描热点与基线测试接入

**Files:** `src/macroflow/services/library.py`、实际分类 owner `src/macroflow/core/script_paths.py`（无需修改storage）；新增 `tests/test_library_discovery_performance.py`；`tests/test_workflow_run_state.py` 仅修已复现 fixture；报告 `docs/performance/macro-library-optimization-20261202.md`。

**Interfaces:** `discover_library(settings=None, *, studio_scripts=False) -> list[LibraryItem]` 不变。输出顺序、路径、名称、分类、详情及验证行为全部保留。

- [x] 保存本阶段原文件，冻结对照实现和真实负载指纹。
- [x] 读取 Python 3.13 官方 pathlib 文档/实现；针对局部路径关系热点击中最小标准库方案，不使用未证实缓存。
- [x] 先补路径边界/大小写/保留目录/文件变化等价测试，运行现有库测试建立对照。
- [x] 最小实现，仅保留端到端有实测收益的改动；AST 仍完整校验，不执行用户脚本。
- [x] 已有 `_sync_global_selection` fixture 缺失先独立复现，核查真实调用后仅补真实测试替身职责，不删断言。
- [x] 同解释器同资料库交错 before/after 至少5对，计时外校验完整输出摘要，记录wall/CPU/RSS及噪声。保留失败样本，不套用历史1.37s计算收益。
- [x] `tools/dev_check.py related tests.test_library_category_index tests.test_process_library tests.test_module_library_performance tests.test_library_discovery_performance tests.test_workflow_run_state`，并覆盖脚本类别/命名引用等实际调用。
- [x] fresh reviewer 独立验收 PASS；实施轮20.10%、独立轮18.58%局部完整扫描收益，87/87回归，两轮各自比较不混算；提交由主协调执行。

## Task 2：已展示壳层与工作台

**Files:** `ui/qt/theme.py`、`app.py`、`task_workbench.py`、对应新后台测试。具体实施前记录实际调用/测试映射。

- [x] 按已确认蓝图重组常驻导航、主配置、真实状态/日志摘要、固定执行栏；不是仅换色。
- [x] 保留 `DEFAULT_SIZE=820×480`、`MIN_SIZE=600×312`，使用原生布局按实际宽度适配；共享语义token不散落硬编码。
- [x] 保留原有业务回调、控件对象/数据类型、配置持久化和快捷键语义，既有用户脏文件不纳入提交。
- [x] 补纯逻辑/静态结构及 mock 控件回归，验证任务状态/禁用/取消/旧事件和布局契约；所有真实视觉结论仍未验证。
- [x] 第3轮 fresh reviewer PASS；78项OK含5skip，imports/compile通过；旧unified及全量红/超时仍保留。主协调据此单独提交。

## Task 3：页面、交互与剩余性能覆盖

### 下一优先子任务：显式资料库刷新不阻塞调用线程

**Task 3a 已完成后台验收：** 第2轮独立审查 PASS，193/193 相关测试、imports/compile 通过；首轮发现的单包权限错误截断后续扫描已修复并保留红绿证据。完整258项输出一致；最终五对采样请求返回中位0.8541ms，完整同步816.4542ms/后台1015.3496ms，后台总完成更慢，不声称吞吐提升。详见 `docs/performance/macro-library-refresh-20261202.md`。初始扫描及其余页面/路径仍待后续覆盖。

实测优化后完整扫描仍约0.54秒，`AppContext.refresh_library` 同步完成，工作台初始化和脚本工具栏手动刷新仍会在UI调用路径上承担这部分成本。仅改变路径关系并未解决此项响应问题。下一实现先区分手动刷新与文档保存的同步一致性，不盲改全部保存调用为异步。

- 预期 owner：`services/library.py`（协作取消检查）、新的小型刷新服务（单worker所有权）、`ui/qt/context.py`（queued signal收取结果）、已批准的工作台/刷新按钮状态。
- 手动刷新立刻返回，保留已有列表，显示真实“正在刷新”；同一入口在运行时可请求取消，不产生重复worker。
- 使用现有Python线程/Qt queued signal能力，工作线程不触及控件。完整结果在owner线程一次发布，不发布半份库。取消/失败保留旧库并显示真实原因。
- 取消在扫描自然边界检查；不强杀线程、不用固定等待、不等待动画。关闭和同步保存/目录变化使旧结果失效，迟到回调不得覆盖较新的资料库。
- 保留保存等现有同步调用契约，避免调用者保存后读取旧目录状态；初始化启动和其他慢路径继续单独测量，不假称所有I/O已移出主线程。
- 红绿测试：重复请求只启动一次、取消前/中/后、异常、线程启动失败、关闭后回调、同步更新期间旧结果、完整输出等价；使用真实Thread和Event做有界同步验证，不用sleep制造通过。
- 性能：在受限后台环境测同一完整扫描的总时长、请求返回延迟和结果摘要；允许QtCore事件循环但不构造窗口。响应返回不等于任务完成，区分两项数据，真实窗口帧率仍未测。
- 此子任务必须在Task2提交后启动，防止同时改app/task_workbench。改动前更新精确计划、官方能力检索；候选fresh reviewer审查并单独提交。

**实施接口与文件（Task2已提交1be33975后）**：`services/library_refresh.py` 中 `LibraryRefresh` 管理一个worker/Event，`start(settings) -> bool`、`cancel() -> bool`、`finish(token, items, error)` 在owner线程接收，`running`提供真实状态；回调由context内部Qt信号转交。`discover_library(..., cancelled=None)` 在遍历自然边界响应取消，标准 `InterruptedError` 表达取消，默认现有同步调用保持原结果。`AppContext.start_library_refresh()` / `cancel_library_refresh()` 与 `libraryRefreshChanged` 负责显式刷新UI状态，原 `refresh_library(...)` 保留同步保存一致性并使旧异步结果失效。脚本工具栏刷新按钮与工作台初始化入口只在该子任务切换新API，显示真实刷新/取消状态，完整结束再提示完成，不提前宣称成功。

**精确验证文件**：新增 `tests/test_library_refresh.py`（真实Thread/Event与注入loader，不创建窗口）、`tests/test_qt_library_refresh.py`（context信号/owner提交的mock接入）、补 `tests/test_macro_console_shell.py` 中新按钮状态；沿用库发现、保存服务、python-workflow、核心生命周期相关测试。新增功能红测覆盖请求及时返回、并发单worker、完成/取消/异常/关闭迟到回调、同步保存失效和Qt owner发布；性能工具/报告记录真实请求返回、总完成时间、wall/CPU/RSS和输出一致性，不能用睡眠loader作为性能收益证据。

- [ ] 梳理脚本、多任务、模块、插件、管理、设置、日志完整功能映射；新增布局先补蓝图。
- Task 3b 诊断已独立审查PASS：`docs/performance/macro-page-paths-20261202.md`给出页面功能/状态与未覆盖内部窗口映射，11个真实QtCore/业务切片各5轮，933输入hash一致。新热点为`libraryChanged`直连embedded工作流页同步重建`autoroute_catalog`，中位432.6366ms、184次AST解析；后台扫描并未消除该owner发布成本。下一优先范围：复用现有单worker处理此目录重建，保留同步保存契约、原解析/排序/取消和旧结果失效，不加跨扫描AST缓存。此记录不是产品实现完成；页面视觉、内部弹窗和GUI切页成本仍未验。
- [ ] 保留选择/焦点/滚动锚点；错误、加载、空、成功、禁用、hover、focus及键盘操作逐项覆盖。
- [ ] Qt轻量可打断过渡120–220ms初值；操作不等待动画，减少动态效果直接最终态，闲置不持续重绘。
- [ ] 补主要路径后台可测数据与资源用量，重点验证业务耗时/阻塞推断/视觉响应三者边界。
- [ ] 分批独立验收与提交，最终汇总实际前后收益、功能验证、运行时人工检查清单。

## 完成判定

### Task 9：模块与日志主页面实施

第3轮独立review PASS；116项96通过/20跳过，imports/compile通过，独立4条真实QtCore边界通过。前两轮搜索tail及延迟range缺陷已修复并保留红绿证据；两份clean旧布局fixture已迁移，startup装配fixture补齐。详见辅助设计目录modules-logs-implementation.md。实际GUI与每批显式布局成本未测，未声称全仓绿或性能收益。

按已批准辅助页面蓝图实现ModulesPage与LogsPage，先保留原回调/模型/代理和列语义，再重组命令/筛选/批操作/详情及日志跟随状态。模块以稳定key恢复仍存在且可见的选择/滚动锚点，删除不误选其它对象，勾选/当前行分开；刷新仍内存重放，测试结果不伪造保留。日志保留批次合并、四来源、全文过滤、清空仅视图/导出全部保留行、原寻路小地图；返回底部与历史阅读准确显示，不强制改变跟随偏好。不重造日志框架，不改磁盘/执行业务。视口独立宽度与sizeHint驱动重排，避免内容最小宽反馈；无GUI/offscreen验证。产品限两页、必要模型小修需先明确，new后台回归及clean fixture；独立review PASS后提交。其余插件/设置/管理下批。

### Task 10：插件主页面实施

第1轮独立review PASS；110项95通过/15跳过，imports/compile通过，独立3条边界通过。原参数面板及执行/停止/保存方法未改，旧catalog测试契约准确迁移。既有external_plugin_guards fixture红项保留，未宣称全仓绿、GUI验收或性能加速。详见辅助设计目录plugins-implementation.md。

按已批准插件820/600蓝图重组主catalog的搜索分类、列表、详情及上下文动作，独立正文viewport宽度驱动普通并排/窄窗堆叠。保留全部五分类、选择仅发信号、服务能力动作及既有内嵌参数面板业务；刷新保持真实discover和必要服务语义，不借UI改版擅自改服务生命周期。按存在的插件键保持选择/滚动，消失项清空旧动作；返回参数页恢复原列表和触发焦点，不承诺deleteLater后的未保存草稿。select_plugin原定位语义不改。产品限pages/plugins.py，新增后台回归及确有冲突的clean旧布局fixture；不动共享主题或内部业务子窗。先相关基线与TDD，再imports/tests/compile、独立review；仅PASS后提交。QtCore/mock验证不冒充GUI/DPI/键盘实测；不增加依赖、轮询、假进度或未经测量的性能结论。复用依据：Qt官方QScrollArea的widgetResizable/ensureWidgetVisible与QBoxLayout的setDirection、minimum尺寸约束，UI UX Pro Max只作为已记录设计系统方法参考。

### Task 11：设置与管理主页面实施

第2轮独立review PASS；125项103通过/22跳过，imports/compile通过；原滚动探针2/2、新几何顺序探针2/2通过。首轮非当前类别跨宽窄丢锚点已修复。实施曾误启4个offscreen测试子进程，已退出且保留报告；Task12修复runner并独立PASS后字体测试正确skip，未作视觉验收。详见settings-management-implementation.md及docs/headless-subprocess-20261202.md。

按已批准设置/管理蓝图完成七分类导航、普通侧栏/紧凑换行与独立正文滚动；保留所有设置字段及原回调，不添加不存在的设置搜索，不改变子窗内部。沿用CategoryPages导航接口，切类/缩放不重建表单或丢输入。管理13别名原路由与四工具区局部导航一致，延迟启动布局保留真实session/snapshot、busy及取消业务；其它三panel原内容纳入滚动，不扩大为未展示内部重设计。仅settings.py、category_pages.py及app.py管理局部和必要clean测试；先相关基线/TDD，覆盖startup、shell路由、减少动效与设置契约，再fresh独立审查PASS提交。实际QtCore/mock检查不冒充真实视觉/DPI/键盘验收。原生QListView wrapping/flow、QFormLayout WrapLongRows、QScrollArea及现有FlowLayout足够，不新增依赖/定时器/框架。

### Task 7：按需加载批量脚本排序依赖

第2轮独立review PASS：产品仅按需导入pypinyin，45相关测试/排序与driver合同、imports/compile通过。最终完整冻结213源335输入五对：app剩余import429.620→270.072ms，首次批扫描703.396→857.614ms，合计1121.719→1126.317ms；这是推迟可选成本，首次操作更慢，无总成本改善证据。首轮缺三源冻结的失败与旧样本保留，详见`docs/performance/macro-startup-imports-20261202.md`。

启动守卫预热后的app导入五fresh中位453.784ms；module_library的pypinyin为可选批量脚本操作排序依赖，非ModulesPage默认构造/刷新/modified_at排序所需。首次pypinyin导入中位113.683ms、RSS约49.78MiB。最小候选仅移到pinyin_sort_key使用处，不做LazyLoader框架/线程，不把eager page导入移动到构造冒充收益。代价是首次加入/移除/查看引用操作同步承担该导入，现有无额外busy反馈，必须明确报告而非总耗时消失。先红绿验证同样排序，再5对fresh旧新app与首次真实排序切片比较；源码/输出一致且有实测净收益才保留，fresh review PASS后提交。不改待审批页面UI。

### Task 6：任务启动与停止分段测量

诊断已第3轮独立review PASS，见`docs/performance/macro-task-latency-20261202.md`。五fresh×九负载覆盖受控真实服务调度、事件、取消与外部wait/join确认settle，补显式stop返回后区间；真实业务runner/active supervisor/GUI仍未测。受控局部未发现支持产品优化的热点，因此不为了改代码而改。context仍有同步持久化与插件锁风险，仅静态已证实，不把人为锁hold当自然性能。75项相关及imports/compile通过；前两轮诊断证据缺口修复、失败留档。新页面蓝图仍待用户确认。

### Task 5：日志写盘重复目录检查

本阶段已独立审查PASS：仅新文件才mkdir，逐条open/write/close不变。五对事件1000条中位166.489→119.380ms，三流mixed3000调用1176.346→817.798ms；输出字节一致。独立文件flush批次不利样本保留，不称全场景提速。新11项、related75pass/2skip与imports/compile通过，详见`docs/performance/macro-log-writer-20261202.md`。新页面蓝图仍待用户确认，未改页面UI。

Task4新页面蓝图仍待用户批准，自动续行不算批准；不改其UI布局。当前日志诊断已隔离真实临时文件写入：1000 unique事件中位148.749ms，独立profile显示每条mkdir产生重复目录检查（1000次mkdir、999次is_dir/stat）。先采用最小候选：_append保留exists判新文件，仅新文件时mkdir，仍每条open/write/close；不加持久句柄/队列/缓存，不推迟磁盘可见性，不改变CLI链接检查与去重。先边界红绿，再5对同轮完整字节/返回串一致比较wall/CPU/RSS；保留删除重建、空文件、外部改写、失败恢复、线程安全。无确证收益则不提交产品优化。独立review PASS后仅提交本阶段范围。

### Task 3c：解除刷新发布时的路线目录阻塞

**已完成本阶段后台验收，第3轮独立审查PASS。** 单worker构建完整library/catalog，owner只发布，保留同步保存与取消/失效；首次及同步路径仍同步。实库5对完整结果一致，owner切片中位772.6281→0.1113ms，总完成1791.7077→1809.4097ms，不声称总加速或GUI帧率。主相关188项187pass/1skip，imports/compile通过；扩展238项仍有3个已核对HEAD旧问题，详见`docs/performance/macro-catalog-refresh-20261202.md`。前两轮fixture迁移与QCore测试生命周期缺陷已修复并保留失败记录。

依据Task3b同负载catalog中位432.6366ms，扩展现有LibraryRefresh单worker产出完整library与autoroute catalog；context在owner线程原子赋值后发既有libraryChanged，工作流页只消费已发布catalog，不在槽中重读文件。首次构造与同步保存继续同步计算完整配对数据，保留原保存后可读契约；不做跨次AST缓存，不改业务选择/排序/验证语义，不增加worker或通用任务框架。页面布局、文案和交互入口不变，无新UI设计。

实现范围：services/autoroute_catalog.py、library_refresh.py、ui/qt/context.py、pages/workflows.py，相关clean测试与新回归；变更前确认dirty边界。catalog遍历/解析自然边界支持协作取消，异常不发布半份数据；关闭、同步保存、设置变化和旧token保持原失效规则。原始Lua目录与全部候选文件加入测量输入，不只扫描库hash。先红绿测试，再至少5对旧/新同负载比较worker总完成与owner发布切片，输出library/catalog完整字段摘要一致；QtCore证据不等于GUI帧率。记录CPU/RSS及噪声，实施后fresh reviewer，PASS才提交。

整个目标不得因局部热点优化或文档完成而结束。全部应用改造、相关后台验证、独立审查及本次提交完成后，再逐项审计原始需求。真实视觉等禁止自动运行的验收只报告缺口，不伪称已达成。

## Task 12 / 13：验证边界修复及最终复测

Task12已提交bf924b36，第2轮独立PASS：runner拦截明确Qt平台配置子进程，包含Windows环境变量名大小写；65 tests，OK(skipped=2)，独立原失败探针2/2通过，普通纯QtCore子进程允许。设置阶段误启动4个离屏子进程的事实与原报告保留，不把之后skip当视觉通过。

9f2ca825后的联合回归：81个指定目标，652 tests，OK(skipped=65)，imports/tests/compile全部exit0；报告1796195000157599000，完整命令.tmp/macro-final-audit/integrated-command.json。仍不是全量绿。

Task13使用既有before快照与真实当前产品，独占执行五对真实资料库及四种日志负载，保留完整输出/输入hash/CPU/RSS及不利样本；不覆盖旧证据，不测mock绘制时间冒充GUI收益。新driver必要时先故障合同红绿，完成后fresh独立审查。最终再逐项核对需求与未验证清单，不因本段计划而宣称目标完成。

Task13已提交a1272c5e，第1轮独立PASS：最终完整库258项692.9154→568.5975ms(-17.94%)，四日志负载-25.36%至-30.47%，完整结果一致；96相关、两独立证据探针通过。追加测量driver合同后的最终联合回归82目标661 tests、OK(skipped=66)（独立计数598成功/63测试级skip/3类级skip），imports/tests/compile均exit0，报告1796195810577598800。最后仅做交付证据与原要求逐项审计，未声明GUI/全量/整应用性能通过。

## Task 14审计结论与Task 15提交路径性能

最终审计第1轮FAIL：保存/新建/导入/目录提交依然在owner同步discover+catalog，不能把已完成手动worker刷新当作全部主要路径优化。context.save_script与refresh_library、settings目录保存、scripts新建/导入、workflows提交需先受控测量分段：必要持久化、扫描/catalog、owner状态发布与反馈。测量不构造完整AppContext或GUI，不写用户真实文档，不执行脚本；用真实会话/存储与临时文件或只读真实库组成同负载，明确模拟边界。证明热点后再在保持保存成功语义/正确catalog/旧token失效/取消关闭/重复提交下最小复用已有worker或准确增量更新，先TDD再fresh review。不无依据迁栈/加缓存，也不把等待扫描的时间藏成假成功。

审计还修正联合统计：661 tests包含63测试skip；另外3类级skip不计testsRun，所以精确成功598而非595。历史阶段报告的N-M推导不再用作成功数证据；新汇总采用unittest原总数/skip口径，原日志不改。整体目标保持active。

### Task15a已完成 / Task15b实施范围

Task15a诊断提交8f3b201b，第1轮独立PASS，71 tests/OK(skipped=1)。内容相同sandbox五fresh：native同路径440.7961ms（catalog432.5264ms），另存为987.7919ms，新workflow1018.3959ms，已有workflow4.2930ms无扫描，workflow_path独立API430.1615ms，目录提交1019.3229ms。全部写盘隔离、完整输出一致；这确认索引重建为主要owner热点，不支持把全部必要文件持久化迁线程。

下一最小实现保留真实保存/备份/引用迁移及会话dirty语义，针对保存后的discover/catalog复用现有单worker和queued原子发布。所有context刷新入口须逐一核调用后的同步依赖；新建/open后settings变化、活跃worker取消后的必需后续刷新、连续提交合并、晚到结果、关闭、显式取消与错误、独立workflow_path外部路径语义不可丢。保留快速已有workflow不扫描。存盘成功与索引更新中/失败分开反馈，不等worker才让UI返回、不隐藏失败、不假完成。若仅workflow元数据变更可证明无需重建catalog，则准确局部更新，不能删必要校验或当跨扫描缓存。以原批准现有状态/通知/取消控件反馈，不重新改布局或添框架。

实现先提出具体最小生命周期方案，经协调者核对后TDD；产品限context/library_refresh及必要保存服务和既有页面状态对接，clean相关fixtures准确迁移。每一步可运行；同一sandbox负载五对before/current比较owner返回、完整更新总完成、CPU/RSS、完整输出与失败语义；新driver不得改写Task15a证据。真正QtCore queued接收和受控事件门闩验线程/顺序，禁止固定等待或GUI。fresh reviewer PASS后才提交。

Task15b实施中实证补齐范围：新workflow未发布后移动引用需防漏迁移；索引取消/失败/启动失败仍保留full重建欠账，显式后续full与本轮workflow overlay按真实顺序处理。三导入入口在实际事务前invalidate，防ZIP回滚后发布悬空条目；workflow源码写入前同样invalidate。源码保存/复制写成功即请求刷新，后续open失败不丢索引工作。自动required成功仅更新状态不覆盖业务错误；启动失败经专用queued通知，Runner接入已有notice信号，不改布局。原子JSON暂存.json被真实并发discover收录的红灯已复现，允许core/storage.py仅改暂存后缀.tmp，最终格式/replace/清理不变。以上为复现问题的必要最小修复，不新增通用事务/缓存框架。复杂引用移动仍有必要同步fresh发现与磁盘迁移，单例单独测，不冒称所有提交都无阻塞。


Task15b第3轮独立PASS：26文件冻结一致；联合736 tests，OK(skipped=67)，阶段234 tests，OK(skipped=4)，imports/tests/compile均exit0。原并发探针2项、fixture31项、证据负合同3项通过。最终五对1796206811355460400：native owner449.6242→9.4973ms，另存995.0904→5.0993ms，新workflow1019.5930→5.0395ms，已有workflow4.4277→4.6247ms，workflow_path428.3568→2.0360ms，目录1023.7948→19.8834ms。完整索引后台执行不冒称总耗时同比下降；复杂引用迁移仍同步，真实GUI未验。整体目标待第2轮需求审计。


## Task16：引用迁移响应优化完成阶段验收

整体审计第2轮确认真实页面保存引用迁移仍有1033ms owner阻塞。实测主要为fresh discover与全部引用解析，因此采用只读worker准备、owner逐文件queued实际提交，保留原保存/备份/部分错误、pending_move两段真实移动与会话顺序。准备可取消、提交状态明确不可取消，实际冲突入口和UI pending依赖均核查；不使用固定等待或processEvents。首轮独立FAIL暴露F8录制绕过保护，真实入口guard及停止语义回归后第2轮PASS。

最终同源三负载各五对：normal最长owner切片1116.4157→8.2552ms；1000文档2280.7484→8.6969ms；单大文件2421.0722→44.5294ms。完整结果/备份/会话一致，提交间QtCore反馈实际执行；1000文档总完成3597.8329→4026.7716ms（+11.9%），CPU增加11.5%，不称业务全面提速或GUI60fps。独立联合787 tests，OK(skipped=85)，imports/tests/compile全部exit0，报告1796222152486536300；写盘失败重试探针及完整checker通过。整体第3轮需求审计待执行，真实GUI与全量绿仍未宣称。


## 最终源码交付审计

产品5e1c6b56，整体第3轮独立PASS。准确联合787 tests，OK(skipped=85)，imports/tests/compile全部exit0，报告1796222372215995500；失败重试探针及当前完整性能checker通过，1268份实现/测试/工具/设计文件首末未变。旧Task13 checker当前source身份不匹配如实记入汇总，原112附件hash仍全等，不把历史阶段测量冒充当前整应用复测。源码范围完成，人工GUI/DPI/键盘/真实任务清单及全仓红项/离屏偏差继续保留；不打包不push。最终文档见docs/performance/macro-upgrade-status-20261202.md和macro-delivery-validation-20261202.json。
