# 提交后资料库重建：异步发布与真实保存语义

日期：2026-12-02。产品基点`8f3b201b`；既有无关dirty保留。本候选产品范围为`core/storage.py`的一处暂存后缀、`services/library_refresh.py`、`ui/qt/context.py`，以及ScriptsPage/WorkflowsPage/RunnerWindow必要的提交边界和既有反馈接入。没有改变页面布局、最终存储格式、文档保存服务、业务动作或初始AppContext同步发现策略。**review1和review2均正式FAIL后已按证据返工，等待fresh review3；本记录不自作PASS结论，也不表示整体目标完成。**

## 1. 测量后选择的最小实现

Task15a已经确认保存后的discover/catalog是热点，而不是必要的文档写入：同轮基线原生保存约440.8ms（catalog约432.5ms）、另存为/新workflow/目录提交约1秒，已有workflow普通保存约4.3ms且没有扫描。本阶段保留真实同步保存、备份、引用迁移、settings持久化、会话/path/dirty与异常顺序，只处理提交后的索引。

优先复用原有`LibraryRefresh`单扫描worker、`threading.Event`与Qt queued信号。官方[Threads and QObjects](https://doc.qt.io/qt-6/threads-qobject.html)及[QAbstractItemModel线程约束](https://doc.qt.io/qt-6/qabstractitemmodel.html#thread-safety)规定GUI/模型仍由owner操作；worker只产出完整library/catalog值。没有新依赖、Rust、跨扫描AST缓存、通用队列框架、固定等待、假进度或新增产品定时器。

### 生命周期与一致性

| 路径 | 当前行为 |
|---|---|
| `start_library_refresh()` | 原显式刷新仍只在idle启动；重复显式start不创建第二个扫描。只有实际成功启动的明确full会重置旧overlay；拒绝/启动失败保留尚欠的overlay。 |
| `refresh_library()` | 必需提交请求立即返回；已有worker时使旧结果失效并合并一个最新pending，旧build结束/queued finish后才运行后继build。active或pending的full强度不会被catalog-only降级。 |
| 原生脚本同路径保存 | 保存服务原回调没有要求full时，仅在worker用冻结的library重建catalog；不额外discover。若先前已成功提交的full尚未成功发布，则升级full，不能用旧library抹去欠账。 |
| 其它另存为/新workflow/新建/导入/目录/模块批改后的full请求 | 复用上述共同入口，完整discover+catalog均在worker；只在完整成功后owner原子替换两字段、发`libraryChanged`。 |
| `workflow_path` | 原API只添加/替换workflow元数据，而autoroute只索引script；因此准确同步更新workflow entry并保留原catalog，不再解析全catalog。目录外路径仍可加入；没有强行改成full扫描丢掉它。 |
| 工作中的workflow增量 | 记录本轮overlay，避免较早worker覆盖新workflow entry；pending catalog重试保留它，之后明确full请求按原语义重置。取消/失败后欠full期间的overlay也保留，实际full成功后清除，不永久pin目录外文件。 |
| 扫描settings身份 | 仅`discover_library`及`storage.script_category_index`实际读取的`SCRIPT_CATEGORY_DIRS`各设置key；打开/保存文档产生的last path变化不再误丢有效结果。完成回调先比较最新已接受pending的身份；只有尚未被接受的新目录变化才触发最新full并重置overlay，不发布旧配置结果。 |
| 内部`invalidate` | 保存开始前仍使旧token失效。若先前成功提交已欠必需重建，即使后续保存验证/写入失败，也保留该必需后继任务。 |
| 用户取消 | 清除pending且取消当前结果，保存文件仍保留；发真实取消通知。欠full状态不冒充已同步，之后新提交/显式刷新可重试。有pending时原取消按钮保持可操作，不误显示为不可取消的“取消中”。 |
| 自动成功反馈 | required自动索引只发布真实libraryChanged/刷新状态，不额外覆盖保存/导入的业务反馈；明确manual刷新成功仍通知。完成结果携带原job required标识，不误读已启动后继job的状态。 |
| 错误 | 保留旧完整snapshot和已保存文档，独立报告索引错误，不将其变成文档保存失败或成功更新。线程启动立即失败用专用Qt queued信号，在保存handler真实成功提示之后展示错误，避免瞬间被“已保存”覆盖。新请求不吞掉旧启动错误。 |
| 关闭 | 取消active、清pending、不join阻塞owner；queued启动错误在service close后忽略，QObject销毁后由Qt移除接收事件。 |

`LibraryRefreshResult.full_scan`描述**实际完成的job**，不误用finish内已启动的下一pending类型清欠账。全扫描成功才清`_library_needs_scan`；catalog-only、workflow增量、取消、worker错误和start错误都不能清它。

review1指出真实顺序缺陷：active A→已提交目录full B→实际新建目录外workflow C。旧A的queued完成回调仍拿current B与active A比较，重复清掉B之后新产生的C overlay，导致文件保存成功但最终列表遗漏。独立审查用Deferred与真实Thread/Event、QtCore、实际Settings handler/New workflow共2 tests稳定失败，证据保留在`.tmp/macro-submit-refresh-review1/review_overlay_probe.py`和`.tmp/test-logs/macro-submit-refresh-review1-overlay-probe-both.log`。

最小修复在现有service增加专用`needs_settings(settings)`：有pending只比较最新pending身份；没有pending时仅未取消active对比其身份。context完成槽改用此判断，不复用供UI表示“仍可取消pending”的`cancelling`。因此旧A不会再次重置B之后的overlay，而A→pending B→current C尚未提交的真实新配置仍会替换pending、重置旧overlay。之后明确full入口仍按原语义移除目录外条目，没有永久pin、追加扫描循环或通用请求框架。

review2阻断来自未纳入前次相关集合的3个原clean旧fixture：`test_qt_save_targets.py`、`test_workflow_editor_responsiveness.py`、`test_script_editor_window.py`。其`SimpleNamespace`手工拼出的idle context缺新增`_library_needs_scan`，真实路径分别在引用迁移（3条）、新workflow快速entry更新（1条）、独立编辑窗JSON转换引用迁移（1条）报AttributeError。协调者联合原阶段集合得736 tests/errors5/skipped67；独立审查对原3模块31 tests/errors5，仅诊断替换基点两个方法后31 tests OK，确认是本次fixture迁移责任，而非既有旧红项。没有因此改产品为`getattr`兜底。

本轮仅在这5个实际fixture补齐与真实`_setup_library_refresh`相同的idle状态：`_library_needs_scan=False`、`_library_workflow_updates={}`，3文件共6行，没有改变业务断言或增加skip，产品源码保持review2候选原字节。3份测试属于1673测量inputs但不属于680 loaded；仍遵完整input冻结合同保留旧manifest与raw、重新冻结并重采五对及单例，不修改旧inputs冒充同版。

保存返回的`Path`继续表示文档/设置持久化成功；索引完成由真实`libraryChanged`/刷新状态表示，不把提前返回说成完整更新已完成。已有workflow同路径entry仍只发`workflowChanged`，没有为了统一代码而增加扫描。

### 不能省掉的引用迁移

真实回归发现：新workflow A已保存但索引未发布，切到B后移动A引用的script，若仍只遍历旧library会漏掉A。取消、worker失败、start失败后也可能idle但仍缺A，不能拿`running=False`当作snapshot新鲜。

因此仅在**执行磁盘引用迁移**且扫描仍running或欠full时，`_remap_moved_script`同步重新discover当前文档并合入本轮workflow entries，再完成原引用迁移事务；不重建catalog、不等待worker、不改原移动/备份/部分成功错误。此少见路径仍可能秒级阻塞，下面单例明确保留其成本。普通保存/新建/目录提交没有因此增加owner扫描。不能宣称所有提交已全异步或引用迁移成本消失。

### 实际写事务与错误反馈自查

- 三个现有导入入口（脚本页、多任务页、执行端）在用户选择文件后、实际bundle事务前invalidate旧扫描；选择取消不改变状态。真实bundle先写imports/<uuid>，若模块提交失败会回滚删除。若缺该边界，旧worker可以在事务中收录随后已删除的entry；本阶段用真实ZIP解析/写盘/回滚和QtCore门闩稳定复现并修复。required前债务随后重建，manual旧扫描仅discard；正常导入仍只有原来一次full request。
- WorkflowsPage保存Python源码/复制JSON成功后，立即request索引，再打开新文档。打开失败不撤销已完成持久化，不漏请求，原文档和错误/异常处理保留；正常路径不重复请求。可发现的Python源码写事务开始前亦invalidate，避免真实helper写入失败回滚后的旧worker悬空entry。
- `core.storage._write_json`原同目录暂存后缀`.json`会被后台discover当作workflow，即使正常已有workflow快路径保存成功，queued结果也可能包含已被replace移除的tmp*.json。本阶段在实际os.replace前门闩稳定复现；仅将暂存后缀改`.tmp`，复用项目已有atomic_write惯例，不改最终JSON、原子替换、重试或失败cleanup，也不为所有JSON快路径增加扫描/取消。
- 执行端原来未接收context.noticeRequested。现在构造一次连接到原NoticeBanner的bound Qt Slot；真实QtCore索引错误/取消可见，receiver销毁后自动断连。没有新增布局、动画、弹窗或全局通知队列；不把mock banner验证称作实际窗口渲染。
- 模块批加/批删/引用删除helper逐文件捕获并返回partial errors，页面总会refresh；Scripts新建原本是atomic_write后refresh-before-open。这些已核路径不另加事务框架或改写。

## 2. 同环境、完整负载配对

真实current调用当前产品；before为Git基点`8f3b201b`的[完整context快照](macro-submit-refresh-20261202/context.before.py)，与current使用相同当前共享存储/解析依赖（包括已修正的JSON暂存后缀）；因此性能对照隔离context提交/发布策略，不冒称同时运行整套旧产品。只构造`QObject`子类并装入所需数据，**不执行AppContext业务初始化**。before/current不是两套完整应用；该比较限定提交调用链。

复用Task15a内容相同sandbox：复制当前scripts/workflows/imports参与发现的文档、sidecar、原件Lua，所有保存/备份/settings写入均重定向到新`.tmp/macro-submit-refresh/<run>/...`。初始258项library/147stage与真实只读库规范化全字段对照。无媒体复制、无真实用户文档写入、无脚本执行。完整输入目录语义与原基线一致，当前无仓库外自定义分类根，不添加假设兼容映射。复制扩展名为.py/.json/.txt/.lua/.toml；已核本组原始discover/catalog及所选native session没有读取任何现存.meta，所选native没有.py.meta，因此不把未参与该组调用的全库.meta文件冒充已备份（只读核查`.tmp/macro-submit-refresh/metadata-read-audit.json`）。

五个fresh guarded子进程，每进程六负载各测before/current一对；偶数before先、奇数current先。同一pair内共享解释器、依赖与相同内容输入。无profiler，与其它主动测试/构建/渲染错开。真实文档写入在owner计时内，初始复制/参考扫描和事后完整校验在计时外。

- **owner wall**：实际保存/提交函数调用到返回，不包含之后索引完成等待。
- **total wall**：从同一开始点到完整queued owner发布/idle；真实QtCore信号槽参与，不含GUI页面槽/布局/绘制。
- 等待使用QtCore事件循环及20秒**诊断deadline**，不是产品固定等待或假进度；没有busy-spin代替等待。
- CPU字段为`process_time_ns`，包括该时间区间worker在内的整个进程CPU，**不是owner线程CPU**。Windows短时量化可能为0或大于短wall。
- RSS为提交前后端点delta；`peak_wset`是该fresh进程累计峰值，包含先前负载、复制、校验和原始数据处理，不是单操作峰值。不据此声称内存收益。

最终run：`1796206811355460400`；**1673输入、680已加载模块文件、60计时样本**，各worker前后及跨轮hash一致。before原字节由checker对照Git，不混用最早性能基线或其它轮次。

## 3. 最终同轮结果

| 负载 | before owner中位ms | current owner中位ms | before total中位ms | current total中位ms |
|---|---:|---:|---:|---:|
| native_same_path | 449.6242 | 9.4973 | 449.6701 | 442.6236 |
| script_save_as | 995.0904 | 5.0993 | 995.1344 | 982.3019 |
| workflow_new | 1019.5930 | 5.0395 | 1019.6567 | 1021.6970 |
| workflow_existing | 4.4277 | 4.6247 | 4.4801 | 4.7074 |
| workflow_path_refresh | 428.3568 | 2.0360 | 428.3958 | 2.0778 |
| directory_submit | 1023.7948 | 19.8834 | 1023.8344 | 1017.2396 |

主要收益是把已证实的索引工作移出提交owner路径，**不是把完整索引算得更快**。full完整总耗时大体相近且并非全都改善：新workflow从1019.6567升至1021.6970ms；已有workflow中位也从4.4801变为4.7074ms，但仍无扫描。全部范围和不利样本保留，不把调度/系统负载波动或部分下降称为吞吐提升。`workflow_path`例外：workflow entry不会影响script catalog，去掉不必要重建，真实完整总耗时从428.3958降至2.0778ms。已有workflow毫秒级且无扫描的正确快路径保留。

| 负载 | before/current owner范围ms | before/current total范围ms | before/current total进程CPU中位ms | before/current RSS delta中位bytes |
|---|---|---|---:|---:|
| native_same_path | 434.1154–457.1114 / 8.0275–11.3305 | 434.1779–457.1649 / 425.8631–497.9888 | 421.875 / 453.125 | 1626112 / 385024 |
| script_save_as | 946.7496–1032.8032 / 4.9116–5.3634 | 946.7943–1032.8689 / 973.9822–1007.9507 | 968.750 / 968.750 | 16384 / 208896 |
| workflow_new | 987.4855–1050.8109 / 4.6645–7.3238 | 987.5324–1050.8622 / 984.3315–1044.1004 | 1000.000 / 1015.625 | -57344 / 196608 |
| workflow_existing | 4.0517–4.6986 / 4.1763–4.8707 | 4.0924–4.7438 / 4.2412–4.9830 | 0.000 / 0.000 | 0 / 0 |
| workflow_path_refresh | 418.7527–435.0112 / 1.6545–2.2501 | 418.7924–435.0539 / 1.6893–2.2938 | 421.875 / 0.000 | -40960 / 0 |
| directory_submit | 1005.2841–1033.5194 / 19.7007–20.5889 | 1005.3331–1033.5590 / 1005.3075–1047.0603 | 984.375 / 1000.000 | 28672 / 167936 |

完整样本、阶段次数、事件、真实pending状态、RSS与累计peak都在[final-evidence.json](macro-submit-refresh-20261202/final-evidence.json)。提交附件[完整字段/逐文件字节摘要](macro-submit-refresh-20261202/final-output-summary.json)保留全部library/catalog/session字段，以及每个文档/备份的SHA、长度与数量；不把整棵脚本源码及无关dirty内容重复快照混入提交。原始完整bytes仍保留本机`.tmp`的60份输出，由raw清单记录路径/SHA。附件不是自包含源码快照；缺少raw时checker明确失败，不以摘要fallback冒称完成完整验证。

### 输出正确性

每个保存session的path、dirty、返回值、完整reload snapshot及native完整encoded源字节实际核对；settings JSON真实读回全字典对照。每样本结束后重新全discover/catalog与实际发布结果比较；workflow_path按其原“剔除旧entry再append”语义比较全字段，catalog顺序全等。

除settings中的sandbox根路径前缀引起的预期字节差异外，每个文档/备份完整bytes在pair内直接相等，跨轮完整输出digest稳定。settings的全部JSON字段完整对照，逐variant实际原文件SHA/长度见[settings原文件身份](macro-submit-refresh-20261202/settings-file-identities.json)，不声称不同绝对目录字节完全相同；仅实际根前缀规范化。普通文本、源代码、正则反斜线和所有字段都保留。备份随机文件名含时间戳/tempfile随机串，可能自身有下划线，因此按真实原目录分组比较**每份完整备份bytes与数量**；原始准确文件名和SHA逐项仍留在raw `written`清单。不把随机文件名伪称相同，不删除备份或只比数量。

原始66文件（60个完整输出+5份raw report+inputs）的SHA在[final-artifacts.json](macro-submit-refresh-20261202/final-artifacts.json)。checker只读重算统计、全部当前输入/加载文件/写入文件、raw与嵌入报告相等、阶段调用次数、全部输出及配对顺序；它不重新测量。

## 4. 必要迁移的单次交互序列

为覆盖真实“新workflow A尚未发布→切B→移动被A引用script”依赖，另测**每版本一次**的完整保存/迁移序列，不计入五对统计、不报告稳定加速比例。current的第一个扫描worker用`Event`门闩暂挂，确保A确实还未发布；移动返回后释放，真实queued发布后核完整最终状态。此门闩是可重现交错的诊断控制，不是产品等待。

| 单次序列 | before ms | current ms |
|---|---:|---:|
| 保存A返回 | 1090.7425 | 5.0761 |
| 随后移动本身owner | 1533.0466 | 1012.1479 |
| 整序列owner | 2623.8102 | 1017.2410 |
| 整序列到索引完成 | 2624.6869 | 1991.9612 |

current移动包含一次必要fresh discover **557.7911ms**及原磁盘引用迁移，总remap段约1004.5293ms；before在该序列已先完成A的同步scan，移动remap段约476.9610ms、之后还同步刷新。阶段嵌套，不能把各中位或单值相加重算总wall。新文件A在before/current均实际改到新script路径；旧source已删除、目标及备份保留；所有最终library/catalog/文档/备份完整bytes相等。

最终单例run`remap-1796207091571148400`。旧run`remap-1796200150921311300`、`remap-1796202696793917800`、`remap-1796204406687450500`、`remap-1796206048277787500`保留但不混算。原始证据：[remap-evidence.json](macro-submit-refresh-20261202/remap-evidence.json)，[完整字段/逐文件摘要](macro-submit-refresh-20261202/remap-output-summary.json)，[实际测量源码](macro-submit-refresh-20261202/remap_sequence.py)。其实际脚本原路径及SHA另冻结在单例inputs中；不冒称它曾属于五对采样前的输入集合。

## 5. 验证与失败记录

统一环境与最终实际命令：

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_submit_refresh tests.test_submit_refresh_benchmark
& C:/Python313/python.exe tools/benchmark_submit_refresh.py
& C:/Python313/python.exe docs/performance/macro-submit-refresh-20261202/check_evidence.py
& C:/Python313/python.exe tools/dev_check.py related tests.test_qt_submit_refresh tests.test_submit_refresh_benchmark tests.test_library_refresh tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_save_guard_identity tests.test_qt_startup_imports tests.test_macro_console_shell tests.test_qt_script_import tests.test_qt_workflow_start tests.test_qt_module_library tests.test_qt_task_workbench tests.test_qt_settings_management_console tests.test_storage_atomic_write tests.test_bundles tests.test_bundle_ui tests.test_module_storage_recovery --timeout 180
```

单例实际通过`.tmp/macro-submit-refresh/remap_sequence.py`由headless runner导入；其路径加入PYTHONPATH后执行`tests/run_headless.py remap_sequence.RemapSequence`。该脚本复制在上方附件供复现；再次运行生成新run，绝不覆盖原证据。

- 改造前相关基线：44 tests，OK，`submit-refresh-baseline.log`。
- 新10条合同先红：3 failures/7 errors，`submit-refresh-red.log`；初版10/10过，`submit-refresh-green-first.log`。
- 扩大60条时10失败，均指向旧同步/全settings身份/即时catalog断言；两份clean QtCore测试准确迁移到真实worker配置、真实目录key与等待完整发布，不删取消、错误、原生源完整行为断言。下一轮仍有2条save-as分支旧同步mock，修后60条OK。对应`submit-refresh-related-{first,second,third}.log`。
- 追加边界首轮14条3失败/1error：显式取消被discard吞通知、目录变更overlay清理缺口；1error为新测试块插入位置造成`seen`未定义，准确修正夹具，原日志保留。`submit-refresh-boundary-red.log`及`submit-refresh-boundary-green.log`。
- 真文件A/B引用漏迁移先1 failure，修后1 pass：`submit-refresh-remap-{red,green}.log`。
- 取消/worker/start错误后仍漏A、欠full降级及待办按钮不可取消，17条5 failures；修复债务标志、实际job full标识、可取消pending；首次绿仍1个overlay强度清理错误，修正后17条OK。`submit-refresh-cancelled-index-{red,green,green2}.log`。
- 第一次dev_check扩大174条1 failure/3 errors，来自clean workflow-start旧fixture没有新增context字段/仍要求即时列表；第二次176条2 errors来自clean guard-identity fixture缺欠账字段。准确迁移为真实服务+受控owner completion队列/显式状态，保留运行保存、guard ID、重命名/移动/另存为行为断言。第三次176 tests、OK(skipped=3)，imports/compile通过，报告`1796198851117438400`。前两失败报告`1796198629175312000`、`1796198820169058800`保留。
- pair driver时长顺序合同先1 failure（6 tests/skipped1），修后通过，`submit-refresh-benchmark-{red,green}.log`。测量worker只有明确采样env才运行，正常related的一项skip不隐藏产品失败。
- 初次配对run`1796199107910848000`在round1被完整bytes比较拒收：tempfile随机名含下划线，driver错误split导致备份语义key不同。增加随机名合同先红，再按父目录保留全部字节/数量，旧run不作为收益证据。
- 取消欠账idle新增外部workflow的overlay合同也先红，修后通过；与随机备份合同两失败同存`submit-refresh-final-boundaries-red.log`，修后green通过。active期间已overlay后取消/错误→idle→重试full另加正式双向合同，在已修代码上直接通过，不伪造红灯。
- 随后run`1796199306501339000`五对完整成功，但尚未修复线程启动错误被保存成功提示覆盖，**源版本已被替代，不用于最终表格**；raw/入口`submit-refresh-paired-final.log`全部保留。
- 实际save handler+NoticeReporter/NoticeState/MainWindow反馈链先2 tests/4 failures，修专用queued启动错误后通过；覆盖新请求不吞旧错及close/destroy。`submit-refresh-start-notice-{red,green}.log`。当时新合同30 tests、OK(skipped=1)，后续继续补齐集中自查。
- 中间完整related **189 tests，OK(skipped=4)**；imports/tests/compile全exit0，报告`1796199810616962600`，入口`submit-refresh-final-related.log`。不从testsRun减总skip推导成功数（setUpClass skip口径不同）。四份clean旧fixture只有当前行为/新增状态迁移，无新增skip或删业务测试。
- 五对run`1796199841698521400`全成功，入口`submit-refresh-paired-final-notice.log`，但随后集中自查发现导入rollback/JSON暂存文件等真实一致性缺口。该轮同样保留为被取代的源版本，不用于最终收益表；后续修复后整轮重采。
- 单例初次完整比较失败是workflow step_id随机fixture，固定真实step_id而不删除字段；`submit-refresh-remap-sequence-first.log`保留。最终`submit-refresh-remap-sequence-final.log`为1 test OK。
- 集中自查在真实bundle回滚中复现1个已删除entry被发布，临时probe `probe_failed_import.py` 与 `submit-refresh-failed-import-probe.log`保留。正式三入口导入/业务notice组先3 tests/7 failures，修复后3 tests通过：`submit-refresh-import-notices-{red,green}.log`。
- 自动成功反馈改为不覆盖业务反馈后，两条旧QtCore fixture仍要求自动成功notice，集中169条时2 failures；仅迁移该预期到无额外notice，原错误/取消断言保留。`submit-refresh-concentrated-first.log`保留，下一轮171 tests、OK(skipped=4)。
- Python保存/JSON复制“已写入后open失败”先2 tests/4 failures，顺序修正后2 tests通过：`submit-refresh-open-failure-{red,green}.log`。后续Python写前invalidate新增真实helper写错误回滚合同，在已修边界上直接通过，不伪造红灯。
- Runner源码自查确认没有notice接收连接后，新增构造实际连接片段与真实QObject bound Slot合同；真实索引错误、取消及receiver销毁后不调用mock banner均通过，不把仅emit存在或AST字符串匹配当成展示证明。
- 原子JSON正常保存实际暂存文件入库probe先1 failure；正式正常replace/失败cleanup两subcase先1 test/2 failures，`.tmp`暂存后缀修复后通过：`submit-refresh-atomic-json-{red,green}.log`。未改变最终文件/replace/原有重试，core文件修改前clean。
- 中间新合同 **39 tests，OK(skipped=1)**，`submit-refresh-frozen-contracts.log`；完整相关 **229 tests，OK(skipped=4)**，imports/tests/compile全exit0，报告`1796202261458744700`，`submit-refresh-complete-prefreeze.log`。该版五对run`1796202322803447300`及单例`remap-1796202696793917800`完整成功，但后续manual full入口的overlay合同补齐使源变化，故被最终整轮取代。入口`submit-refresh-paired-freeze.log`及`submit-refresh-remap-sequence-freeze.log`保留。
- 最后状态矩阵补齐明确manual full入口：欠账期间外部workflow overlay应在**成功启动明确full**时重置，而重复拒绝/线程start失败要保留。正式先红 **2 tests/1 failure**，`submit-refresh-manual-overlay-red.log`；只在成功start分支清overlay后，加manual/required起点与full/catalog-only/manual重复/settings变更的8格合同，**41 tests，OK(skipped=1)**，`submit-refresh-state-matrix-green.log`。完整相关 **231 tests，OK(skipped=4)**，imports/tests/compile全exit0，报告`1796203983810642900`，入口`submit-refresh-matrix-prefreeze.log`。不只核`context.refresh_library`一个入口。
- review1原候选14份产品/测试/driver/before字节SHA写入`.tmp/macro-submit-refresh/premeasure-code-sha256.json`；该版五对run`1796204015326691900`完整成功，入口`submit-refresh-paired-review-candidate.log`，单例`remap-1796204406687450500` **1 test OK**，入口`submit-refresh-remap-sequence-review-candidate.log`。装配证据时14份测前SHA再次全等。样本多次被取代均来自已经确认并修复的真实一致性/反馈缺口；所有旧run和失败日志保留，不挑旧轮更好数值混作最终收益。
- 报表小工具曾未设置PYTHONPATH导入psutil失败，不涉及采样；改为只读JSON的标准库生成表格，记录`submit-refresh-report-table-import-error.log`。摘要生成小工具也曾遗漏相同环境，`submit-refresh-summary-generation-import-error.log`保留；按上列环境重跑成功，不涉及测量。所有采样/验证本身均使用上列环境。
- review1原候选证据装配后只读checker通过：**1673 inputs、680 loaded、66 raw artifacts、60 samples、27340 sandbox files**，入口`submit-refresh-evidence-check-review-candidate.log`；完整raw缺失、摘要损坏均明确拒收的独立合同 **3 tests OK**，入口`submit-refresh-checker-contracts-review-candidate.log`。再次完整相关 **231 tests，OK(skipped=4)**，imports/tests/compile全exit0，报告`1796204551294255700`，入口`submit-refresh-review-candidate-related.log`。产品/测试/driver未再修改，无需以这些只读验证重采数据。

- review1正式FAIL：真实A→已提交目录full B→新建外部workflow C被旧A回调清overlay。独立probe **2 tests/2 failures**，原始`macro-submit-refresh-review1-overlay-probe-both.log`保留；review1旧候选五对`1796204015326691900`与单例`remap-1796204406687450500`是该版真实有效测量，但不再代表最终source，不混入本版收益。
- 正式返工新增Deferred/真实Thread两路及A→pending B→尚未提交current C负例，先 **3 tests/2 failures**，`submit-refresh-review1-rework-red.log`。service专用latest-work身份判断及context一行调用修复后 **3 tests OK**，`submit-refresh-review1-rework-green.log`；原独立probe原样重跑 **2 tests OK**，`submit-refresh-review1-original-probe-rework.log`。之后明确full移除外部条目的原语义在正式合同中继续核对。
- 返工测前完整相关 **234 tests，OK(skipped=4)**，imports/tests/compile全exit0，报告`1796205680691458600`，`submit-refresh-review1-prefreeze-related.log`；首轮234同样通过，报告`1796205625302488600`。14份源重新冻结，仅service/context/新合同测试较review1候选变化，旧源清单保留在`premeasure-code-before-review1-rework.json`，旧候选清单保留在`review1-candidate-sha256.json`。
- review2原候选source五对run`1796205717736524700`完整成功，`submit-refresh-paired-review2-candidate.log`；最终单例`remap-1796206048277787500` **1 test OK**，`submit-refresh-remap-sequence-review2-candidate.log`。采后证据装配再次核对14份测前SHA全等，之后仅证据/文字整理。
- review2原候选最终只读checker通过：**1673 inputs、680 loaded、66 raw artifacts、60 samples、27340 sandbox files**，`submit-refresh-evidence-check-review2-candidate.log`；checker负合同 **3 tests OK**，`submit-refresh-checker-contracts-review2-candidate.log`。最终完整相关 **234 tests，OK(skipped=4)**，imports/tests/compile全exit0，报告`1796206153263286500`，`submit-refresh-review2-candidate-related.log`。23份owned文件清单、16文件显式py_compile、新增文字空白检查及10份tracked owned diff-check通过，14份测前SHA仍全等。

- review2正式FAIL：协调者原阶段82 targets与新stage联合 **736 tests/errors5/skipped67**，报告`1796206266553120900`；准确命令保留在`.tmp/macro-submit-refresh/integrated-command.json`。独立审查原3模块 **31 tests/errors5**，`macro-submit-refresh-review2-additional-fixtures.log`；只诊断换回基点两个方法后 **31 tests OK**，`macro-submit-refresh-review2-baseline-fixtures.log`。这些证据原样保留。
- 本轮原3模块正式复跑 **31 tests/errors5**，`submit-refresh-review2-fixtures-red.log`；3份原clean fixture精确加6行真实idle/无欠账/空overlay初值后 **31 tests OK**，`submit-refresh-review2-fixtures-green.log`。业务断言、测试数量和skip均未改，未用产品兼容兜底掩盖fixture缺口。
- 主完整联合按原exact命令稳定两轮 **736 tests，OK(skipped=67)**，报告`1796206702977459000`、`1796206740218886000`，入口`submit-refresh-review2-integrated-green1.log`、`submit-refresh-review2-integrated-green2.log`；stage完整相关 **234 tests，OK(skipped=4)**，报告`1796206765857185300`，`submit-refresh-review2-fixtures-stage-prefreeze.log`。全部imports/tests/compile exit0。联合集合仍是允许的相关测试，不是全仓测试；67 skips如实保留，不作N-M推导。
- 原14份产品/测试/driver/before source字节全等，仅新增3份fixture来源，共17份测前SHA冻结；旧source与候选manifest分别保留为`premeasure-code-before-review2-fixtures.json`、`review2-candidate-sha256.json`。旧五对`1796205717736524700`和单例`remap-1796206048277787500`是旧input版本有效证据，不改旧inputs、不混作最终版。
- 最终input版五对run`1796206811355460400`完整成功，`submit-refresh-paired-review3-candidate.log`；最终单例`remap-1796207091571148400` **1 test OK**，`submit-refresh-remap-sequence-review3-candidate.log`。装配证据时17份测前SHA再次全等；本轮产品始终未改，采样后仅证据/文字整理。
- review3候选采后最终完整联合再次 **736 tests，OK(skipped=67)**，imports/tests/compile全exit0，报告`1796207150580075000`，`submit-refresh-review3-integrated-final.log`。只读checker **1673 inputs、680 loaded、66 raw artifacts、60 samples、27340 sandbox files**核对通过，`submit-refresh-evidence-check-review3-candidate.log`；checker负合同 **3 tests OK**，`submit-refresh-checker-contracts-review3-candidate.log`。26份owned最终清单、19文件显式py_compile、13份tracked owned diff-check及新增文字空白检查通过，17份测前SHA仍全等。没有将class skip从testsRun直接相减推导成功数。

证据checker、报告及摘要附件是采样后生成，不声称在采样前冻结；checker会重新核对raw、完整输出及现有输入。无需安装额外依赖。失败、取消、不利样本均保留，不覆盖原Task15a或前述旧run。

## 6. 未验证与保留边界

- 本阶段没有GUI/offscreen、QApplication/QGuiApplication/QWidget/Tk、完整AppContext、游戏/输入/协议、EXE/ZIP、push或全量测试。整体任务此前四个offscreen子进程误运行事实仍保留，不因此声称整个任务从未运行离屏。
- QtCore事件循环与数据发布不等于真实UI槽耗时、窗口响应、焦点、DPI、读屏、帧率或人工视觉验收；日志`doItemsLayout`成本也未测。
- 初始AppContext无窗口阶段仍同步扫描；必要保存/备份/引用迁移不迁worker。欠账或工作中移动需一次同步fresh discover，真实单例移动约1秒，不能隐去。
- 新建/导入/模块批改的其它文件I/O没有被本次共同refresh改造自动异步化；本次证据覆盖其公共索引调用链，未把未执行的业务对话框端到端说成实测。
- 当前验证限相关集合，不等于全仓绿；任务前dirty与已知全量旧红项未修复、未混入。

待协调者提供返工后的完整冻结候选给fresh review3最后一轮验收。未自行提交、推送或打包。


### 第3轮独立验收：PASS

冻结候选26文件 SHA-256 全等；独立联合检查736 tests，OK(skipped=67)，报告1796207415297714100；阶段检查234 tests，OK(skipped=4)，报告1796207596297751700。imports/tests/compile均exit0。原3个fixture模块31 tests OK，原首轮并发探针2 tests OK；checker核对1673 inputs / 680 loaded / 66 raw / 60 samples / 27340 sandbox files，负合同3 tests OK。审查者另行核对成对完整输出、保存字节、备份与引用迁移。首末26文件及17份测前来源hash一致。此前两轮FAIL和原证据保留。

此PASS仅覆盖Task15b。真实窗口交互、帧率、高DPI和游戏执行未验证；复杂引用迁移仍同步，整体需求另行审计。
