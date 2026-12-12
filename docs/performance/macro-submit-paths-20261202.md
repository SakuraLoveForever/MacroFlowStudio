# Macro 保存与提交路径：受控 owner 基线

日期：2026-12-02。产品基线 `18c83c1d`（任务前既有dirty保留，以输入hash定义实际树）。本阶段只增加诊断工具、后台合同和证据，不修改产品、UI、存储或线程策略。等待fresh reviewer，不自作验收结论。

## 1. 测量范围与限制

本报告测量实际 `AppContext.save_script/save_workflow/refresh_library` 绑定方法及设置目录提交handler的同步调用片段，但**没有构造AppContext、窗口或运行事件循环**。受控 `SimpleNamespace` 仅提供方法所需状态与信号：信号发射/通知是计时的空接收函数，不能当作真实Qt事件分发、页面重建或绘制成本。实际ScriptSession/WorkflowSession、文件写入、备份、设置持久化、完整discover与catalog均使用产品实现。

为避免写用户真实文档，测量在每负载独立的新 `.tmp/macro-submit-paths/<run>/round-*/<workload>/` 数据树中进行。复制实际scripts/workflows/imports的全部`.py/.json/.txt/.lua/.toml`，含sidecar、导入manifest及原件Lua；不复制无关媒体。已读取当前设置，所有自定义分类目录值为空；不为假设外部配置实现通用映射。诊断拒绝仓库外配置根，不静默改成另一负载。

`storage.BASE_DIR/SCRIPTS_DIR/WORKFLOWS_DIR/IMAGES_DIR/SETTINGS_PATH/OVERWRITTEN_BACKUPS_DIR`共同指向该sandbox。保存target、native副本、sidecar与backup都来自该树；不会将Path谓词伪造成原生路径。每个sandbox在保存前完整规范化对照真实库和catalog全部字段（258项、147stage）；保存后再实际全量读取对照已发布结果。仅实际数据根前缀替换为`<DATA>`，保留非路径字符串/源文本/字段，不以任意反斜线替换掩盖差异。

## 2. 真实路径与样本定义

| 负载 | 实际调用与写入 | 扫描语义 |
|---|---|---|
| native_same_path | 加载真实原生`.py`副本，在source buffer末尾追加一条注释；调用AppContext.save_script(None) | 保存服务不全刷新，context原生路径分支完整重建catalog |
| script_save_as | 新真实ScriptSession含固定ID的合法delay动作，保存到sandbox scripts新JSON | persist_settings后callback全discover+catalog |
| workflow_new | 新真实WorkflowSession保存到sandbox workflows新JSON | 当前save_workflow_document的新entry回调是refresh_library()，**没有传workflow_path**，全discover+catalog |
| workflow_existing | 先建立并发现相同路径entry（setup不计时），修改workflow名称后调用save_workflow | 保存/persist_settings后仅workflowChanged；不扫描，作为正确快路径对照 |
| workflow_path_refresh | setup先真实保存/发现workflow，再直接调用refresh_library(workflow_path=target) | 这是现有独立增量API，不冒称当前save_workflow会调用它；library剔除旧path再追加entry，但仍全catalog |
| directory_submit | 原SettingsPage._configure_script_directories，dialog批准/values是mock，值为第一分类的相同默认目录绝对路径；真实mkdir/赋值/save_settings/refresh | 测目录提交保存与扫描链，不测对话框打开/交互；目录位置语义不改变，全discover+catalog |

新建/导入的其它入口静态核对：ScriptsPage新建自动跑图写源后同步refresh再open_script；导入bundle后同步refresh；WorkflowsPage Python新建/另存为在open_workflow后同步refresh。本报告没有执行这些导入/业务对话框，使用共同实际refresh片段推导风险，不把未测入口报成端到端实测。

## 3. 方法与资源口径

使用现有CPython3.13.2、psutil7.2.2、标准库，没有新依赖。复用项目已有benchmark的fresh受限子进程/完整输入hash方法；本次联网核对官方[perf_counter_ns/process_time_ns](https://docs.python.org/3.13/library/time.html#time.perf_counter_ns)、[psutil memory_info](https://psutil.readthedocs.io/en/latest/#psutil.Process.memory_info)、[cProfile/pstats](https://docs.python.org/3.13/library/profile.html)。Qt官方[Threads and QObjects](https://doc.qt.io/qt-6/threads-qobject.html)及[QAbstractItemModel线程约束](https://doc.qt.io/qt-6/qabstractitemmodel.html#thread-safety)支持下一阶段继续复用现有worker产出数据、owner发布，不把session/GUI模型挪到worker。

五个fresh子进程各按同一六负载顺序运行一次，另一个fresh子进程独立profile。每负载sandbox复制/初始扫描/参考结果和保存后的完整校验在wall计时外；原source buffer编辑也在计时外（模拟用户已完成编辑后按保存）。owner计时涵盖真实保存调用返回前全部工作。阶段wrapper记录document_save、persist_settings、discover、catalog及空通知函数的调用次数和wall；阶段可能嵌套，**不相加各中位数推导总耗时**。函数wrapper/计时本身有小开销，未减去估计值。profile覆盖整个harness含复制和校验，故其总时间/AST总数不是提交片段本身的成本，profile样本不纳入五轮中位数。

CPU是进程process_time（Windows量化可大于短wall），RSS delta只是两个端点，不是峰值。peak_wset是该fresh进程从启动起累计峰值，包含guard导入、sandbox setup与之前负载；不冒称某个保存操作的独占峰值。复制/预扫描使OS缓存较暖，和原目录路径长度不同；因此这是相同内容sandbox的同步调用基线，不与前轮原目录568.5975ms直接混算加速比。

## 4. 正确性与身份

- native源完整encoded bytes逐字节读回相等，不只查注释标记；所有保存session snapshot与真实reload完整字段相等，dirty清除、path和返回值准确。
- 保存后完整discover+catalog重新计算，与实际发布结果对照。workflow_path API的library顺序按其真实“移除旧条目再append”语义保留：完整字段排序比较，catalog顺序全等；没有宣称它保持全扫描顺序。
- 设置文件真实JSON读回与host.settings全字典相等；document/backup/sidecar以及复制输入的实际路径/文件hash保留在raw。所有输出目录为新sandbox，真实输入清单及已加载模块在各worker前后/跨轮校验。
- 新无量测合同覆盖非路径文本不被规范化、完整工作负载集合、输出漂移、输入漂移、资源统计、外部根拒绝、真实保存失败时不持久化/不刷新。现有document-save/guard-identity tests另覆盖移动/失败重试等业务顺序；本阶段不重写它们。

## 结果：已确认的热点（不是优化收益）

最终run为`1796197408755044800`，五个fresh计时进程，另一个独立profile进程。六负载各5条样本无剔除；1669输入、678已加载文件跨轮hash一致。完整数据：[final-evidence.json](macro-submit-paths-20261202/final-evidence.json)，完整规范化输出：[final-complete-output.json](macro-submit-paths-20261202/final-complete-output.json)。

| 负载 | owner wall中位ms | wall范围ms | document_save中位ms | settings persist中位ms | discover中位ms | catalog中位ms | CPU中位ms | RSS delta中位bytes |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| native_same_path | 440.7961 | 438.6845–457.1124 | 3.7994 | 1.5701 | — | 432.5264 | 421.875 | 180224 |
| script_save_as | 987.7919 | 959.8960–1010.7560 | 1.2254 | 1.6571 | 558.7001 | 427.2882 | 984.375 | 94208 |
| workflow_new | 1018.3959 | 982.9899–1054.7180 | 1.3340 | 1.7459 | 566.6194 | 436.8875 | 1000.000 | 196608 |
| workflow_existing | 4.2930 | 3.9953–5.7211 | 0.9843 | 1.5666 | — | — | 0.000 | 0 |
| workflow_path_refresh | 430.1615 | 423.6057–484.3199 | — | — | — | 428.4392 | 421.875 | 1507328 |
| directory_submit | 1019.3229 | 1013.0589–1105.2151 | — | 1.6555 | 545.3216 | 453.8637 | 1000.000 | -1486848 |

这批样本明确区分必要保存与索引成本：native同路径源保存约440.8ms，其中全catalog约432.5ms；另存为/新workflow/目录提交约0.99–1.02秒，主体是discover+catalog。已存在workflow同路径保存仅约4.3ms且无扫描，不能一刀切改造所有保存。独立workflow_path API约430.2ms，仍被catalog支配。

全部五轮每个主要段均为1次调用，未测得双扫描。空信号接收函数的中位耗时约0.001ms量级，**仅说明诊断函数本身开销，不能外推真实UI槽/布局成本**。分段wrapper为嵌套时钟，统计中位数不具有可加性；总wall以实际外层保存调用为准。五fresh进程累计peak_wset等全部原样保留在JSON，未计算成每操作峰值。

独立profile共约27.8秒，涵盖六次setup/复制/保存后校验，提交函数本身约4秒量级累计；`read_python_entry/ast.parse/compile`占主要可见工作，但其全harness计数包含校验而非只保存。不得用该profile时间代替上表无profiler采样，完整[final-profile.txt](macro-submit-paths-20261202/final-profile.txt)保留。

## 5. 后续最小改造建议（尚未实施）

确认热点后首选保持文档写入/备份/会话mark_saved/设置持久化顺序不变，只将需要全discover/catalog的索引构建复用现有LibraryRefresh单worker；或者对确切已写路径进行完整正确的增量计算，避免每次完整AST。优先单worker方案，既有取消和queued owner发布可复用，不加跨扫描缓存、Rust或第二套repository。

须先解决真实一致性约束：

1. 新建自动跑图在refresh后open_script会改last_script_path；当前_finish_library_refresh比较整个settings，机械异步替换会使正确扫描因无关设置更新被discard。应明确扫描输入身份而非盲删一致性校验。
2. 提交发生时旧worker必须失效，但running旧worker尚未finish时start会返回False；不能丢掉后续必需重建，也不能让多worker交错发布半份library/catalog。coalesce/restart规则需以真实请求测试，不加固定等待。
3. 保存返回成功意味着文档/设置持久化成功，不应假称“索引已刷新”；若索引异步失败，保留已保存文件、旧完整snapshot并反馈实际错误。后续执行对刚保存的具体path仍须可用，catalog选择/默认状态不得跳到失效项。
4. workflow既有同路径entry已经不扫描，不应为了统一异步反而增加工作。独立workflow_path增量只减少discover，仍有全catalog，不能称其全部快路径。
5. pending_move成功链为remap引用、保存设置、删除旧文件；失败时保留两份、refresh后抛出“已保存新位置/保留旧脚本”错误。回调改造必须保留这类部分成功语义、重试与guard IDs。静态路径未发现正常样本中的双扫描；不把可能性写成已复现事实。
6. 取消/关闭/设置目录更改/连续保存/旧token/错误路径都要TDD；owner只发布完整配对snapshot，不能worker直接修改QObject模型或可变session。

## 6. 验证记录与未验

本阶段未运行GUI/offscreen、QApplication/QGuiApplication/QWidget/Tk、完整AppContext、游戏/真实任务、真实用户日志或EXE/ZIP；此前整体任务的offscreen偏差仍保留在上游报告，本阶段没有重复该操作。不测真实窗口响应、帧率、DPI、键盘/读屏或日志view布局成本。

实际采样、红绿、相关检查和冻结身份在下方完成记录。没有产品优化前后收益，本阶段只形成下一实现的基线。

### 实际命令与全部失败记录

统一环境：

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
& C:/Python313/python.exe tests/run_headless.py tests.test_submit_path_baseline
& C:/Python313/python.exe tools/benchmark_submit_paths.py
& C:/Python313/python.exe docs/performance/macro-submit-paths-20261202/check_evidence.py
& C:/Python313/python.exe tools/dev_check.py related tests.test_submit_path_baseline tests.test_script_document_save tests.test_workflow_document_save tests.test_qt_library_refresh tests.test_qt_catalog_refresh tests.test_qt_save_guard_identity tests.test_script_source_gutter.ScriptSourceGutterTests.test_real_settings_handlers_retain_dirty_source_and_write_live_settings tests.test_script_source_gutter.ScriptSourceGutterTests.test_native_source_manual_edit_is_validated_before_disk_write tests.test_script_source_gutter.ScriptSourceGutterTests.test_save_as_rebases_only_reference_literal_and_adopts_saved_buffer --timeout 180
```

1. 初始无量测合同：缺driver ImportError，exit1、1 error；`.tmp/test-logs/submit-path-contract-red.log`。实现后8 tests、OK(skipped=1)，`submit-path-contract-green-first.log`。
2. 第一次driver调用：run`1796196959960015600` round0错误，fixture使用不存在的`wait`动作，产品正确拒绝。日志`submit-path-driver-first.log`和`submit-path-1796196959960015600-0.log`。改为产品合法delay动作，不修改验证规则。
3. 第二次：run`1796196988256080400` round0完整保存文档断言失败，新session未设置trigger而reload会规范化加入`trigger={}`。在真实fixture显式给出该有效字段，不从比较中删除字段；`submit-path-driver-second.log`及对应round0日志保留。
4. 首次完整采样run`1796197028051213700` exit0，五fresh+profile；`submit-path-driver-third.log`。随后发现规范化不应替换非路径正文反斜线、native源应完整bytes/reload而不只检查注释标记，因此该轮**不作为最终基线**。无前缀的evidence/artifacts/complete-output/profile附件是原轮记录，原`.tmp`全数据保留，不与final-*混算，也不声称它们能通过当前driver hash复核。
5. 非路径正文合同先红：1 test/1 failure，`submit-path-normalize-red.log`；修复仅根路径前缀规范化、加强完整源验证并记录document_save段。最终无量测合同9 tests、OK(skipped=1)，`submit-path-contract-final.log`。只有显式采样env下measurement worker才运行，普通相关检查的这一skip不是隐藏失败。
6. 最终整轮重新采样run`1796197408755044800` exit0，driver/test均与输入manifest最终hash一致；总入口`submit-path-driver-final.log`及`submit-path-1796197408755044800-{0,1,2,3,4,profile}.log`，六个worker各1 test通过。30无profiler样本+6独立profile样本全部保留。
7. 首次扩大related命令误写不存在的`tests.test_script_source_buffer`，并含完整`tests.test_script_source_gutter`。93 tests、3 errors、skipped1，imports exit0、tests exit1、compile因fail-fast未执行；报告`.tmp/test-logs/dev-check-related-1796197311191900500.json`。一项是诊断命令拼写错误；另外两项旧clean fixture缺`_source_window`，对应`test_canceling_a_source_parameter_dialog_keeps_the_document_clean`和`test_page_gutter_handler_applies_the_existing_parameter_dialog_to_its_source_call`。当前与HEAD的产品路径均已有该字段依赖，非本阶段产品回归；未修改这两个fixture、不删除测试或新增skip。此红项保留，不将最终较窄集合当全gutter suite通过。
8. 上列最终精确related命令：**71 tests，OK(skipped=1)**；imports/tests/compile均exit0，报告`.tmp/test-logs/dev-check-related-1796197605469654000.json`，入口`submit-path-related-final.log`。证据checker exit0：`CHECK OK: 1669 inputs; 678 loaded files; 44 raw artifacts; 30 timing samples + 6 separate profiled samples`，日志`submit-path-evidence-check-final.log`。checker不重新测量，只读校验所有raw/完整输出/实际sandbox写入文件hash/当前输入和loaded身份/统计。

证据checker与文档在采样后生成，不冒称也冻结在采样前输入中。所有临时样本均在新run目录，无覆盖旧失败/原采样。未运行全量；最终验证不等于全仓通过。候选manifest由协调者交fresh reviewer，未自行commit/push。

## 独立验收

第1轮fresh reviewer PASS，限诊断基线。14候选首末hash一致；完整related71 tests、OK(skipped=1)，imports/tests/compile全exit0，报告`.tmp/test-logs/dev-check-related-1796197784509403800.json`。checker核1669输入、678loaded、44raw、30timing及6独立profile通过。额外2探针重算统计、raw集合、事件/阶段次数，确认native保存精确为原字节加注释、实际backup为原源、所有写入在sandbox。探针`.tmp/macro-submit-paths-review1/review_evidence.py`，日志`.tmp/test-logs/macro-submit-paths-review1-independent.log`。精确compile及限定diff-check通过。未重采/GUI/offscreen/fullAppContext/游戏/全量/打包；此PASS不代表提交路径优化已经实现。
