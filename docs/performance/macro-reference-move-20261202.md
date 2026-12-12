# Task16：引用迁移响应优化

基点：e1e163b2，整体审计第2轮FAIL证据保留。阶段实现第2轮独立验收PASS；整体需求仍待最终审计，不是运行时视觉验收声明。

## 已确认热点
真实ScriptsPage.save在索引取消/full欠账后重命名：owner994.6622ms，排队反馈995.838ms。251份Python引用解析382.2353ms、零改写；9份JSON35.4112ms，仅1份变更；整段6次JSON写入5.8997ms。fresh discover约550ms。日志 `.tmp/test-logs/macro-reference-move-breakdown.log`，原始分解 `.tmp/macro-reference-move/breakdown-1796208357696585500.json`。

## 实施边界与所有权
专用service只读worker预计算引用重写计划；context owner提交真实保存、引用写盘及内存迁移。取消在提交前无写入；代次/session/目标失效终止，不自动无限重试。普通非移动保存仍同步快速完成。计划错误保留原写入顺序及部分成功错误，不先报假成功。

owned：新增services/script_reference_prepare.py；必要script_document_save、script_references、script_files/storage纯准备能力；context、pages/scripts、script_editor_window的实际调用者；相关clean tests、benchmark及本报告。无布局/样式更改；不回滚他人dirty；不提交。

## 调用链及bool语义
1. ScriptsPage.save按钮：真实完成后同步文档控件及成功提示。
2. ScriptsPage.save_as：真实完成后提示另存成功。
3. _confirm_discard：pending不放行新建/打开/关闭原文档，等待真实完成或明确拒绝。
4. import_bundle：保存前置未完成时不导入。
5. export_bundle：保存前置未完成时不导出。
6. save_if_dirty/start脚本及执行选区：真实完成前不启动。
7. 独立源码窗save：真实完成后refresh/通知。
8. 独立源码窗open_in_code：真实完成前不打开外部文件。
9. 独立源码窗_apply_properties：pending不能误触发失败回滚覆盖正在保存buffer。
10. context源码加载/执行前内部save_script：保留明确同步API；另提供UI异步request入口。

## 验收与TDD
先以纯service红灯覆盖准备只读、输出字节一致、错误顺序、取消与重复提交。再以QtCore验证owner/worker线程、排队反馈、旧结果/关闭不回调、实际页面pending及所有bool依赖。保留Task15联合736项回归。冻结源码后同环境五对普通与多引用负载，报告owner、反馈、总完成、CPU/RSS及完整结果；owner写盘若仍秒级立即报告，不预造分片框架。

## 官方复用调研
沿用已有Python threading.Thread/Event及Qt queued Signal/Slot，不新增依赖。Qt官方明确queued槽在receiver所属线程执行，避免BlockingQueuedConnection。参考 https://doc.qt.io/qtforpython-6.10/overviews/qtdoc-threads-qobject.html 与 https://doc.qt.io/qtforpython-6/tutorials/basictutorial/signals_and_slots.html 。官方开源上游 https://github.com/pyside/pyside-setup 持续维护，PySide LGPLv3/GPL或商业许可；只用现有依赖能力，不复制上游代码。无需安装新的线程库或迁移技术栈。

## 验证限制
禁止可见/离屏GUI、完整AppContext、游戏/输入执行。仅headless runner、QtCore与mock控件。蓝图不等于运行时视觉验收。历史失败日志保留。


## 最终写入口地图（集中核查）

| 实际路径 | 提交期间 | 准备期间及说明 |
|---|---|---|
| context.save_script / save_workflow | 明确拒绝冲突提交；本轮私有steps继续原顺序 | 普通保存仍同步；其它成功写入使准备代次失效 |
| 主页面保存/另存 | request重复提交只显示忙反馈，不假成功或笼统失败 | 返回False代表尚未完成；完成回调更新文档 |
| 主页面打开/新建/关闭/导出/执行 | 编辑页原生禁用；context执行/文档切换API与实际入口guard | pending导航/关闭/导出保持原文档；取消后或完成后可重试 |
| 工作流_new / _save_python_source / JSON保存 | 共用_can_edit包含真实提交状态，modal返回后仍复核 | 工作流实际保存invalidate；full/元数据刷新使旧准备失效 |
| Scripts/Workflows/Runner三ZIP导入 | 文件选择前及选择后、事务前guard | 实际写前_invalidate_library_refresh；取消文件选择不失效 |
| Settings目录提交 | 打开对话前与接受后guard | 允许准备期间修改目录；使旧计划准确终止 |
| Modules批量插入/删除与引用明细删除 | 每个实际文档写入口guard；选择后再复核 | 写前invalidate，防旧只读计划覆盖后来文档 |
| 模块对象编辑 / 插件参数 | 不一刀切禁用 | 模块仓库在最终owner阶段读取最新数据；插件plugin_settings独立资源不写计划文档 |
| 独立源码窗保存/外部编辑/属性 | 编辑区禁用；真实API及关闭guard | 外部编辑/关闭在pending明确拒绝；属性表单三态，真实Signal完成后才accept |
| MainWindow/Runner closeEvent | 提交期间ignore且解释真实状态 | 准备期间shutdown关闭只读worker，销毁后不回调 |
| _persist_drafts定时器 | 跳过中间提交状态 | 完成后原定时更新继续；不持久化半份移动草稿 |
| 自动恢复快照/日志/图片/插件独立文件 | 不新增无关写屏障 | 不属于本轮资料库引用文档写计划；真实游戏任务未运行 |

只读阶段可取消；进入实际提交后按钮文案“正在提交”，取消禁用。每个queued槽只写一份真实计划文档；最终模块、活会话/历史、快捷键、settings与旧源删除保持原顺序。无固定等待或嵌套processEvents；测试工具的QCore event loop/诊断deadline不属于产品等待。

同步调用者通过同一个专用保存steps生成器同步消费，保留Path返回及原异常。一次保存最多有原pending_move重试与新dirty移动两段真实yield；第二段重新做只读准备但保持提交guard，不是失效重试循环。代次/session/目标失效终止，不自动重取。

## 阶段内实证与保留失败

- 新纯准备模块先缺模块红灯，随后只读/完整JSON合同通过；一次测试命令误写不存在test_script_references模块及JSON转义断言失误均留档。
- 真实1000引用探索：同步owner提交675.1368ms，证明单纯“解析移线程”不足。扩展逐文件queued后1003切片最大6.6366ms、总1035.3053ms，提交期间1001次反馈执行；只作探索，不是最终五对收益。探针首轮变量同名导致统计TypeError亦保留。
- 两段move原型误把第二个yield当完成mock(None)，正式红灯后修复为每个真实yield完整准备/提交，绿灯保留。
- source buffer同步改变category的完整workflow引用先红（关卡路径与实际挑战目标不符），将同步放到冻结前并核实际yield目标后绿。最初只断言目标类别的不足测试曾绿；补完整引用后才暴露缺陷，未伪造早期红灯。
- 重复请求曾触发保存失败回调，改为真实忙反馈；取消为info状态而非保存失败。
- validation失败曾取消先前required full后无人续建，正式_pending None红灯后异常路径恢复真实full请求，绿灯。
- 属性弹窗把None统一当保存失败，正式上层3合同先红（1fail/2errors），现三态+实际完成Slot；保留buffer不回滚并在完成/失败/取消恢复控件。
- pending外部编辑曾打开旧文件，实际入口红灯后guard绿灯；提交期间真实三导入/目录/关闭/保存/执行入口已做QtCore+mock回归。
- 广联合阶段出现真实旧fixture协议缺口，分别保留14、20、12个errors原报告；只迁移真实idle/请求接口，不改业务断言或skip。以上均是中间版，最终冻结后另行完整验证。

## 额外原生能力核对

Qt QWidget官方说明禁用父控件会隐式禁用其子控件，重新启用不会覆盖子控件自身的显式禁用状态。MainWindow依原_update_controls重算业务可用性，未无差别启用所有按钮；独立源码窗和属性表单有自己的真实状态与销毁连接。来源 https://doc.qt.io/qt-6/qwidget.html 。后台mock不能证明真实键盘/焦点/DPI与所有窗口渲染。


## review1候选同负载五对测量（已被返工版取代，不是最终收益）

最终run：`paired-1796220418705742100`，三负载各五对，30个fresh guarded进程；每对交替before/current顺序，非并行。26份测前产品/测试/driver/before文件SHA在测前与采后全等；1678份来源输入、逐样本loaded字节及全部23760份sandbox文件身份经checker核对。before为e1e163b2 context与scripts冻结方法，使用当前共享保存服务的同步完整消费入口；不是运行整个历史应用。工作负载均真实临时文件，不写用户文档、不执行游戏或脚本。

| 负载 | owner before/current ms | 最长owner切片中位 before/current ms | 总完成 before/current ms | 进程CPU before/current ms |
|---|---:|---:|---:|---:|
| normal：真实库引用迁移 | 1781.5487 / 7.2088 | 1781.5487 / 19.0813 | 3706.0866 / 3514.4892 | 3484.375 / 3390.625 |
| many_1000：另加1000份受影响JSON | 4530.0502 / 12.3918 | 4530.0502 / 21.2337 | 6721.4024 / 7811.3284 | 6265.625 / 7062.5000 |
| large_10000：单JSON一万引用 | 5313.9524 / 16.2837 | 5313.9524 / 83.2349 | 7240.0565 / 7164.5350 | 6890.625 / 6734.375 |

表中均为五样本中位数，保留所有原始不利样本，不能相加重算wall。CPU为整个进程（含worker），不是owner CPU。many_1000总完成约增加16.2%、CPU约增加12.7%，这是逐文件调度与事件处理的真实代价，不能称所有业务总执行更快。目标是消除秒级连续owner阻塞；不删任何必要引用发现、解析、写入或校验。

峰值working set中位MiB：normal142.89→144.44，many145.31→145.96，large147.18→147.33；RSS起点/终点和每个样本见final-summary.json。无GPU占用或真实帧率结论。

current每个normal/large样本有2次、每个many样本有1001次QtCore反馈在真实提交期间执行。初始返回及每个真实queued commit槽均计入最长切片，不只测首个请求返回。单大JSON原子写入不可在文件内部中断，最长切片中位83.2349ms仍高于60fps预算，不能称真实窗口始终60fps；未为此引入新文件格式或通用分片框架。全样本切片/反馈原始记录均保留。

完整有序library/catalog、会话snapshot/path/dirty、全部文档bytes及备份内容逐对相同。settings仅归一sandbox绝对路径，备份仅归一随机名称并保留完整bytes和数量；完整raw写盘清单保留真实文件名/hash。摘要不替代raw，checker缺失raw即失败。

证据：`final-evidence.json.gz`是原始evidence.json的无损gzip（节省重复输入清单空间）；`final-summary.json`含样本时间/资源/切片/反馈与raw SHA；`check_evidence.py`先核gzip和raw完全一致，再调用driver检查完整input/loaded/sandbox/成对输出。所有完整raw输出及sandbox留在`.tmp/macro-reference-move/paired-1796220418705742100/`；没有把无关dirty源全量归档进Git，因此这些附件不是可独立脱离本机raw复核的全源码快照。

## 实际命令与最终验证

PowerShell环境：`$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"`；`$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"`。

- `C:/Python313/python.exe tools/benchmark_reference_move.py`：exit0，30样本及完整checker通过；入口日志`.tmp/test-logs/macro-reference-final-paired-resumed.log`。
- 按`.tmp/macro-reference-move/integrated-command.json`精确命令：**784 tests，OK(skipped=85)**，imports/tests/compile全exit0，报告`1796220991153028400`，入口`macro-reference-resumed-integrated.log`。包含driver三项负合同（bytes变化、摘要变化/缺raw、遗漏实际文件拒收）；不从N减skip推算成功数，不宣称全仓绿。
- `C:/Python313/python.exe docs/performance/macro-reference-move-20261202/check_evidence.py`：结果另见`macro-reference-resumed-evidence-check.log`，要求全部raw存在。

## 中断及装配错误留档

旧最终采样`paired-1796212279419067700`因用户暂停中断，仅normal五对及many before一份完成，缺最终evidence.json；进程已退出后才开启新完整run。旧目录及`macro-reference-final-paired.log`保留，不把其中较好样本混算。三负载单对smoke`paired-1796211924785512300`和更早探索同样不替代最终五对。

证据装配首次小脚本误把disk_output的files/backups结构当hex列表，TypeError明确退出；未改采样raw或产品。修正摘要结构后重新装配，完整raw及26份来源身份不变。

## 未验证/交付边界

本阶段待fresh独立review，不自发PASS或提交。没有GUI/离屏控件/完整AppContext/真实游戏/EXE/ZIP验证。QtCore事件反馈和mock控件合同不是真实绘制、键盘/焦点或高DPI验收。导航/关闭/导出/执行在pending时明确拒绝并保留原文档，真实保存完成后用户重试；不把未完成请求当成功。原子提交期间不可取消并如实显示正在提交，准备期可通过原取消入口取消；后台错误和部分成功均保留。


## 第1轮独立验收FAIL与精确返工

review1保持30文件首末SHA一致，确认context.start_recording实际入口未检查保存准备/提交，F8/toggle也绕过UI禁用，真实queued提交期间mock recording.start被调用1次并修改session。原独立probe `.tmp/macro-reference-review1/record_probe.py` 和失败日志`macro-reference-review1-record-probe3.log`保留。

仅在start_recording原已录制分支后复用reject_pending_script_save，阻止prepare/commit中启动新录制；不改变toggle_recording先停止已有录制的语义。新正式3合同覆盖直接start、toggle、普通F8、focus-F8、准备与实际queued提交，以及原停止分支。首次3 tests/9 failures，`macro-reference-review1-recording-red.log`。首次返工3 tests/1 failure来自测试hotkey_playback SimpleNamespace缺player导致最终save_settings失败，保留green.log；fixture换真实Mock宿主形状后3 tests OK，`macro-reference-review1-recording-green2.log`。原独立probe原样重跑1 test OK，`macro-reference-review1-original-probe-green.log`。未弱化断言或把系统录制实际启动用于验证，所有平台输入函数均mock。

热键同类session修改审计：F9/F10保存及运行经过既有save_script/save_workflow和start_script/start_workflow守卫；F12停止路径保留。坐标录制写独立坐标记录文件，不改script_session；绑定键脚本运行独立播放器，不写活session，未为本缺陷扩加无关屏障。未执行实际键鼠/游戏任务。

review1旧run `paired-1796220418705742100`及其raw原样保留，但源码已变，以上旧表不混入本轮最终收益。原组装附件另保留`.tmp/macro-reference-move/review1-assembled/`，旧测前/候选manifest分别保留`premeasure-code-review1.json`、`review1-candidate-sha256.json`。

## review2候选：最终同源五对与验证

新run `paired-1796221709181321300`，仍三负载各五对、30 fresh guarded进程，无并行性能负载；26份测前来源采后全等。driver未修改，26源中仅context及正式QtCore合同变化。完整checker仍为1678 inputs / 30 samples / 23760 sandbox files，附件final-evidence.json.gz、final-summary.json现准确对应此新run。

| 负载 | owner before/current ms | 最长切片中位 before/current ms | 总完成 before/current ms | 进程CPU before/current ms |
|---|---:|---:|---:|---:|
| normal | 1116.4157 / 7.7876 | 1116.4157 / 8.2552 | 2202.4257 / 2187.9149 | 2171.875 / 2171.875 |
| many_1000 | 2280.7484 / 7.5631 | 2280.7484 / 8.6969 | 3597.8329 / 4026.7716 | 3531.2500 / 3937.5000 |
| large_10000 | 2421.0722 / 6.7954 | 2421.0722 / 44.5294 | 3493.2592 / 3486.8114 | 3453.1250 / 3453.1250 |

这些是本轮exclusive同环境配对中位，不与旧轮耗时混算。many总完成增加约11.9%、CPU约11.5%，不冒称全业务更快。大文件原子写仍约44.5ms不可分片切片，不宣称60fps。current提交期间normal/large每样本2次、many每样本1001次反馈继续执行。峰值working set中位MiB normal142.86→143.68、many145.61→145.54、large147.15→147.80；RSS及全样本见摘要。完整输出/文档bytes/备份/会话与最终索引一致；归一规则及raw要求同上。

返工后联合准确命令`.tmp/macro-reference-move/integrated-command.json`：**787 tests，OK(skipped=85)**，imports/tests/compile全exit0，报告`1796221679045799000`，入口`macro-reference-review1-rework-integrated.log`。最终采样入口`macro-reference-review2-final-paired.log` exit0；新checker日志`macro-reference-review2-evidence-check.log`。产品/测试采样后不再更改，待fresh第2轮review，不自行PASS或提交。真实GUI/离屏/完整AppContext/游戏/打包仍未执行。

补充录制回归：`tests/run_headless.py tests.test_qt_recording_filter tests.test_qt_recording_fold tests.test_ssjj_recording_hotkey`，exit0、OK，无skip；精确数量见`macro-reference-review2-recording-regression.log`。原录制/停止与坐标热键合同保留。30候选文件范围不变、27 Python编译及19 tracked diff-check和新增文字空白检查通过。


## 第2轮独立验收：PASS

冻结30文件首末SHA全等。独立准确联合787 tests，OK(skipped=85)，imports/tests/compile均exit0，报告1796222152486536300；原录制探针模块37 tests OK（含导入合同），独立真实写盘失败/重试探针1 test OK，checker核1678 inputs / 30 samples / 23760 files。录制直接入口/F8/focus-F8/toggle准备及提交期拒绝新录制，已有停止语义保留；失败释放提交保护、保留旧源及pending_move，重试完成引用更新与旧源删除。证据`.tmp/test-logs/macro-reference-review2-*`与`.tmp/macro-reference-review2/retry_probe.py`。首轮FAIL和旧样本继续保留，最终收益只采用review2同源run。

本次PASS限定Task16源码与允许的后台验证；未运行GUI/离屏/完整AppContext/真实录制或游戏/打包/全量测试。多文档总耗时及CPU增加、单大文件原子切片和人工验收清单不得省略。
