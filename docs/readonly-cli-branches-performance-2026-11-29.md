# 只读 CLI：按实际分支加载工作流标签

## 改动范围

仅调整两处已有 Python import 的位置：

- `cli_settings._show_plugin_config`：`PLUGIN_LABELS` 放进真正需要标签的全部插件列表分支。
- `services.library.execution_preview`：`workflow_step_label` 放进真正需要工作流标签的 workflow 分支。

显式读取一个后台插件配置、预览 JSON/Python 脚本，不再为了未使用的标签初始化工作流、播放器和视觉依赖。全部插件列表、工作流预览仍使用原 owner、原标签和完整依赖。未复制常量/schema/API，未增加库、缓存或兼容别名，未裁剪普通 CLI 注册与 46 项动作目录。

日常继续使用 `run.bat`；本次未构建或打包 EXE。

## 正式实现与回归

基线为 `c197fc6c` 加原有 dirty checkout。精确原始字节、状态和 1,133 个 Python 源码/测试哈希保存在本机 `.tmp/perf-remaining-20261129/readonly-cli-implementation/baseline.json` 与 `before/`。两处修改保留全部非 import AST、完整 import/alias 多重集、注释和换行惯例。其余原有 Python 文件未变。

新增 `tests/test_readonly_cli_imports.py`，复用已有 `tests.test_cli_local_imports.install_probe_guards`，在全新子进程中使用真实模块和完整普通 CLI：

- 真正空 `{}` 及指定字段的插件配置；配置形状/字段类型错误。
- 空动作及 delay JSON 预览；Python 源码只做验证/元数据预览，顶层抛错哨兵不执行。
- 语法错误、文档形状错误的异常类型、完整输出和状态。
- 先走轻分支，再首次请求 workflow/all-plugin 标签；保留原 owner 和实际依赖。
- 工作流 Python 的 CLI 提示先于标签导入；直接工作流预览保留原验证顺序。

只允许父测试创建的临时夹具；子进程拒绝写入、真实配置/账号缓存读取、服务/插件/播放器构造、线程/子进程/网络、界面、输入及截图。未读取真实用户配置，未执行脚本、工作流、插件或游戏。

后台命令使用：

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:MACROFLOW_DISABLE_FEISHU = '1'
& C:/Python313/python.exe -B tests/run_headless.py tests.test_readonly_cli_imports
```

| 检查 | 实测结果 |
| --- | --- |
| 未改生产源码时运行新测试 | 8 tests；11 个预期 subtest failures，均检出未使用的 workflow/player/vision 导入；退出 1 |
| 移动两处 import 后 | 8 tests；全部通过；退出 0 |
| 空插件夹具明确改成真正 `{}` 后重跑 | 8 tests；全部通过，4.040 秒；退出 0 |
| 7 个相关旧模块，修改前 | 86 tests；1 个已有 failure；退出 1 |
| 同 7 个模块加新测试，修改后 | 94 tests；同 1 个已有 failure；退出 1 |
| 两处生产源码及新测试的 `compile(bytes, filename, 'exec')` | 通过，不写 bytecode |

相关旧模块命令：

```powershell
& C:/Python313/python.exe -B tests/run_headless.py tests.test_cli_settings tests.test_cli_documents tests.test_cli_local_imports tests.test_cli_interval tests.test_qt_services tests.test_qt_python_workflow tests.test_library_category_index tests.test_readonly_cli_imports
```

已有 failure 为 `tests.test_qt_services.ActionCatalogueTests.test_every_action_has_unique_menu_placement_and_nonempty_summary`：当前已有 dirty 动作分组与旧测试预期不同。修改前后 identity、完整 traceback 和消息逐字相同；本次未改动作目录或旧测试。原日志分别为 `.tmp/test-logs/readonly-cli-relevant-before.log`、`readonly-cli-relevant-after.log`，未将这组回归报告为全通过。

## 性能证据边界

历史临时原型在 `.tmp/perf-remaining-20261129/cli-readonly-branches/`，保留原始 38 子进程结果。它的两组 wall 中位数为显式插件配置 450.154 → 274.539 ms、delay 脚本预览 460.419 → 275.422 ms，每组五对均更快。这是选择正式实施的证据，不替代实际生产源码验收。

正式 A/B 使用本次 `before/` 原始字节与当前真实生产文件；两侧都在原 `spec.origin`/`__file__` 下 source-compile，保留真实 `BASE_DIR`/资源。复用同一只读 guard、完整 parser 和 owned fixtures，不通过 owner 预热、更小目录或 stub 降低成本。测量前先验完整输出/异常/状态合同，再各跑五对交错 fresh process；四个独立 importtime 子进程仅用于归因。

### 正式生产源码 A/B

协调者授予独占窗口后执行：

```powershell
& C:/Python313/python.exe -u -B '.tmp/perf-remaining-20261129/readonly-cli-implementation/run_assessment.py' --exclusive-approved
```

控制器及全部 38 子进程正常结束、退出 0：14 项完整合同、20 个交错配对计时样本、4 个独立 importtime。没有超时、重试、删样本或 guard 违例。含两处真实生产文件、新测试在内共 1,134 个源码/测试哈希、夹具和测量 harness 的前后快照一致。完整日志为 `.tmp/test-logs/readonly-cli-assessment-20261129-180812.log`；本机正式目录另存 `results.json`、`observations.jsonl`、`analysis.json`、`assessment.md` 和逐子进程 stdout/stderr。

| 命令 | Before wall 最小 / 中位 / 最大 ms | 当前生产 wall 最小 / 中位 / 最大 ms | 中位减少 |
| --- | ---: | ---: | ---: |
| `config plugin lobby_popup_cleanup` | 454.719 / 474.830 / 495.069 | 275.940 / 278.977 / 288.772 | 195.853 ms，41.25% |
| `library preview script`，delay JSON | 443.140 / 459.168 / 475.347 | 277.304 / 281.278 / 324.709 | 177.890 ms，38.74% |

全部配对 wall 原样保留：

| 分支 / 对次 | Before ms | 当前生产 ms |
| --- | ---: | ---: |
| plugin / 1 | 457.528 | 275.940 |
| plugin / 2 | 454.719 | 278.977 |
| plugin / 3 | 474.830 | 288.772 |
| plugin / 4 | 478.152 | 287.788 |
| plugin / 5 | 495.069 | 278.847 |
| script / 1 | 457.265 | 277.304 |
| script / 2 | 443.140 | 281.278 |
| script / 3 | 475.347 | 324.709 |
| script / 4 | 469.146 | 278.903 |
| script / 5 | 459.168 | 317.431 |

| 中位边界 ms | Plugin before / 当前 | Script before / 当前 |
| --- | ---: | ---: |
| CLI import | 12.842 / 14.109 | 13.140 / 13.488 |
| Entry | 368.381 / 195.315 | 357.881 / 198.666 |
| Main | 324.679 / 154.867 | 315.984 / 156.535 |
| Handler | 163.850 / 0.385 | 161.238 / 1.640 |

两分支均五对全更快，但没有把原 CLI import 的轻微变慢隐去。Before 的 workflow 首次 import 中位分别为 163.300 / 159.117 ms。优化命令的 workflow、player、cv2、NumPy、MSS 模块从 1、13、94、89、7 个变为均未加载；实际动作目录仍为 46 项，PSUtil 仍为 5 个。收益没有转移到 parser 注册或提前预热。

负向控制保留实际标签及完整依赖。工作流预览单次合同 wall 为 450.785 → 484.306 ms（+7.44%）；全部插件列表为 475.250 → 478.003 ms，两者当前样本都更慢，未丢弃。单点不足以估计稳定退化幅度，也未排除性能退化；不能据源码改动小就宣称所有路径性能不变。协调者计划在全量结束后的独占窗口，由新上下文 reviewer 对这两个真实分支各做五对交错复测，并保留本轮不利首样本历史。此项性能不确定性仍待复测。

正式 14 合同的完整 stdout/stderr、内部异常类型/文本、CLI 状态和夹具读取顺序均等价；错误输入仍返回 CLI 状态 2，probe 的退出 0 只表示这些断言通过。

真实 isolated-index 检查已完成：在独立 `GIT_INDEX_FILE` 中执行 `git read-tree HEAD`、对两处源码/新测试/本文/计划/协调者 coverage 文档执行 `git add -- ...`，再执行 `git diff --cached --check`，均退出 0。三个新维护文件真实纳入 staged 检查，不靠 unstaged diff 漏过 EOF；真实 index 前后 SHA 相同，仍为空。证据为正式目录 `candidate-check.json` 和 `.tmp/test-logs/readonly-cli-isolated-index-final-v2.log`。

以上是实现交接时的记录，当时协调者全量回归和新上下文独立复查尚待完成。后续结果如下；本报告不自行签发验收结论，也不宣称全量通过。

进程 wall 包括解释器、guard、应用、序列化和退出；entry 从真实 CLI import 前开始；handler 为原只读 handler。未扣除 guard 开销，未声称清空 OS 缓存、裸启动或实时游戏性能。工作流/all-plugin 分支仍需要初始化，不宣称免费或加速；327 地图选项未在本次新增测试中单独调用。

## 独立复查与负向控制配对

Fresh reviewer 第1轮独立重跑94项相关测试，仍仅同一个旧动作分组failure；冻结before的86项复现同一failure，完整异常文本相同。3条导入契约通过；1134个Python文件编译通过；非import AST、全部import aliases、注释与EOL核对通过。独立6文件隔离index真实staged检查通过，真实index未改。

独占窗口共54个新child：14个完整CLI合同，加四条entry各5组交错fresh-process pair（40个计时child）。全部退出0、guard0，所有source/test/fixtures/harness/6候选文件hash前后相同。保留首次合同点及每个不利样本，不使用前轮原型数字计算本轮倍率。

| 完整普通CLI分支 | Before中位ms | 当前中位ms | 判断 |
| --- | ---: | ---: | --- |
| 显式plugin config | 458.417 | 283.284 | 耗时减少38.204% |
| Script delay preview | 477.032 | 280.699 | 耗时减少41.157% |
| Genuine workflow preview | 506.846 | 487.750 | 3快/2慢；未见系统性实质退化，不声称提速 |
| 全部plugin列表 | 514.660 | 477.943 | 3快/2慢；未见系统性实质退化，不声称提速 |

工作流/全部plugin的独立首次合同点458.864→472.392、461.069→498.918ms同样保留。计时中的不利candidate点包括531.864ms及538.668ms。有限样本不保证任意环境下无退化；它们没有支持实现阶段单次7.44%变慢属于稳定退化的结论。真正分支仍加载原workflow/player/vision，优化分支仅省掉不使用的初始化。完整数据在`readonly-cli-review1/results.json`及`observations.jsonl`。

## 全量结果与新出现断言的边界

协调者原full runner完成**8835 tests / 398.399s，64 failures、151 errors、278 skips**，test process退出1/401.737s；导入检查退出0。原始日志`.tmp/test-logs/dev-check-full-1795946954566859500-tests.log`。测试失败后dev_check自身compile阶段没有执行，不能借此宣称整仓green；上述编译由独立检查另行完成。

与上轮8827项相比，虽然同为215个FAIL/ERROR出现次数，实际是**保留213、新出现2、消失2**。新增为`AdventureWorkflowTimeoutTests.test_guard_restart_with_pending_owner_replays_setup_without_host_handoff`的line475 `playback.running`断言，以及`HomelandCraftingTests.test_application_owned_listener_resumes_saved_recipe_and_closes_cleanly`的line614 listener存活断言。之前的automatic-handoff及private key_press两个存活断言此次未出现，不计作本优化修复。共有身份5条文本差异为set顺序、Mock/function地址与tmp路径；原始日志保留，包括一段非UTF8原生输出。文本对照对非法字节显示转义并统一换行；原始字节另行完整保留，不从转义文本推断逐字节相等。见`readonly-cli-implementation/full-comparison-canonical-text.json`。

实现者和reviewer各自独立执行了同origin、精确frozen-before/current的自然两test配对，双方均通过。相同owned worker target返回后100ms退出延迟模型，双方两版本均准确复现两个原断言。见证状态为finished=true/thread_alive=true及closed=true/close_done=false/listener_alive=true；两个修改helper调用数均0。使用原headless guards及不改逻辑的原断言委托观察器；只运行fake-IO playback/homeland线程和严格unbound的watch线程，禁止binding/startup/desktop及native外部IO。四个有效run均0guard、0源码/测试/文档hash变化、0剩余线程，owned stores保持不变。

实现者首个误拒绝unbound watcher的guard失败另行保留，原诊断writer也被挡下，没有落入真实root日志；该失败不算liveness归因样本。最后放行的是原watch `_run/close`且binding/lobby_startup/desktop均None，不替换其生命周期行为。完整证据分别在`readonly-cli-regression/report.md`和`readonly-cli-review1/`。

这些对照证明同一生命周期窗口在本批之前就存在，**不证明原full当次的精确调度原因、概率不变或所有旧failure根因已审清**。未修改playback、homeland、原失败test或其timeout/断言。最终独立签收与六文件hash见fresh reviewer的报告；只有最新候选PASS才提交。本阶段不关闭整个性能目标，也不表示GUI/游戏运行性能已验证。
