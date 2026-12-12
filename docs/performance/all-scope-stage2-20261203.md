# 全范围阶段二完整回归检查点（2026-12-03）

## 结论与冻结范围

检查点 HEAD 为 **`a28ab15613177c2541a619f740bf68f9cf5b6963`**。四项全局目标保持进行中：有一个实际局部热点收益、26 个基线失败标题消失及新生成回归；**没有全产品 100 倍、代码减半、全部历史 bug 属性化或全部不变量证明的证据**。阶段二的全功能矩阵仍未完成。

本次只汇总既有日志、Git 差异、源码哈希与注册表发现记录，没有另跑测试、性能基准、UI、游戏、输入或协议。前期报告保持原样；本文是新检查点，不改写它们当时的结果。

## 六个已提交批次

基于首阶段完整基线 `680d363e`，截至本检查点的精确六个提交如下。各批由协调者取得独立 PASS 后提交；该批验收范围见各自报告，不扩大为全产品验收。

| 提交 | 内容 |
|---|---|
| `5f594722` | fix: share absolute timeout diagnostic deadline across processes |
| `ac4e1c18` | docs: map all 244 baseline failures to source evidence |
| `d57822ab` | test: exercise real background policy in admission fixtures |
| `38593bc8` | test: validate strict module bindings with current fixtures |
| `239339f2` | test: make timeout case parsing independent of startup scheduling |
| `a28ab156` | perf: avoid rebuilding module name indexes for each selector |

对应证据：[超时绝对截止时间](all-scope-timeout-20261203.md)、[244 项失败账本](all-scope-failure-map-20261203.md)、[执行准入 fixture](all-scope-admission-fixtures-20261203.md)、[严格模块 fixture](all-scope-module-fixtures-20261203.md)、[确定性名称解析测试](all-scope-timeout-parser-20261203.md)、[模块名称局部优化](all-scope-module-lookup-20261203.md)。

## 全量实际结果与失败差异

运行命令：`C:/Python313/python.exe tools/dev_check.py full --timeout 900`。

| 口径 | 首阶段完整基线 | 本检查点 |
|---|---:|---:|
| unittest testsRun | 9,216 | 9,230 |
| FAIL | 70 | 64 |
| ERROR | 174 | 154 |
| skip | 287 | 287 |
| unittest 自报耗时 | 449.108 s | 391.978 s |
| tests 驱动阶段耗时 | 454.408 s | 396.170 s |
| imports | 退出 0 | 退出 0，0.288 s |
| tests | 退出 1 | 退出 1 |
| compile 阶段 | 未执行 | 未执行 |

结果来源 `.tmp/test-logs/dev-check-full-1796290085244677600-tests.log` 和同批 JSON。compile 没有执行是测试阶段失败后的原 fail-fast 行为，不是编译通过。每批相关验证曾运行编译，也不替代此处的全量结果。

按完整 kind + test/subtest 标题比对：**244 → 218，218 个共同标题、26 个移除、0 个新增**。FAIL 减 6、ERROR 减 20。保留完整 subtest 参数，不把一个父测试下的多个失败子标题当成多个独立产品 bug。下面的 26 个稳定 ID 可在已提交初始 JSON 账本中逐项查回：

| 移除的稳定 ID | 原状态 | 父测试 / 子案例标记 |
|---|---|---|
| `failure-2993afbc0230560b` | ERROR | `test_busy_player_leaves_active_guard_registration_and_callback_alone` |
| `failure-a8be94a77a65186d` | ERROR | `test_direct_python_binding_passes_the_current_entry_to_playback` |
| `failure-8e835fbb3cac5bb1` | ERROR | `test_disabling_globals_does_not_register_or_poll_standalone_guards` |
| `failure-442c66bc420f2b58` | ERROR | `test_empty_or_busy_round_reports_failure` |
| `failure-9a05efcd61fb9f23` | ERROR | `test_finished_round_reports_success` |
| `failure-7981585fb4017cae` | ERROR | `test_forwards_repeats_and_activation_settings` |
| `failure-f4bb9c199068961c` | ERROR | `test_interrupted_round_is_not_success` |
| `failure-a1eef179919cf381` | ERROR | `test_module_binding_overrides_template_and_region` |
| `failure-c4995bbce76de178` | ERROR | `test_module_wait_precedes_first_detection` |
| `failure-dafe91f87737d26c` | ERROR | `test_non_game_workflow_leaves_the_idle_standalone_game_open` |
| `failure-f0451036c0d20278` | ERROR | `test_only_manual_workflow_start_resets_the_supervisor_checkpoint` |
| `failure-2ce856e32c7417dc` | ERROR | `test_open_workflow_guards_are_polled_inside_plugin_then_removed` |
| `failure-15417964ee0e0873` | ERROR | `test_plugin_round_leaves_a_workflow_restart_hook_alone` |
| `failure-79a10d4376192f7c` | ERROR | `test_recognition_condition_rejects_non_image_or_deleted_modules` |
| `failure-d06e699d0b06f832` | ERROR | `test_standalone_cannot_reenter_workflow_start_before_playback_worker_exists` |
| `failure-7f4fa68dcb7e9ff9` | ERROR | `test_text_binding_and_detection_use_module_text_rules` |
| `failure-1e84f6217623234a` | ERROR | `test_without_workflow_or_with_globals_disabled_plugin_still_runs [globals-disabled subtest]` |
| `failure-4b6ec81068ef691e` | ERROR | `test_without_workflow_or_with_globals_disabled_plugin_still_runs [globals-disabled subtest]` |
| `failure-e8121705c9993c3f` | ERROR | `test_workflow_preserves_f12_generation_during_standalone_handoff` |
| `failure-3cc8308df48f8133` | ERROR | `test_workflow_waits_for_standalone_retirement_before_arming_or_starting` |
| `failure-0bf1ec19b7f47231` | FAIL | `test_a_run_cancelled_before_it_starts_does_not_start` |
| `failure-bac98273674c0de7` | FAIL | `test_failure_reports_the_error` |
| `failure-5e7e279b699a4337` | FAIL | `test_recording_blocks_the_bound_script` |
| `failure-719b28e02628b5f6` | FAIL | `test_stopped_script_is_not_reported_as_finished` |
| `failure-0ced5b76f0952bcc` | FAIL | `test_success_reports_completion` |
| `failure-9a0b6397be88f8d2` | FAIL | `test_tests_timeout_reports_last_case_and_thread_stack` |

其中 20 个后台策略缺字段标题、1 个同根因的快捷键后续索引错误、4 个严格模块 fixture 标题，以及 1 个超时诊断栈断言，共 26 个。比对仅证明本次全量未再报告这些同名失败；测试自身通过状态和相关专项结果另见各批报告。

**391.978 秒不是应用运行更快的证据。** 两次套件包含不同测试数、诊断和故障路径；测试耗时不作为产品 100 倍指标，也不据此计算端到端加速。

### 新增 14 项测试在全量中的状态

通过对比 `680d363e..a28ab156` 的测试 AST 得到 14 个新增 test 方法；逐个关联本次完整日志，**14/14 均为 ok**，没有把测试数量差值直接当成已验证通过。超时测试会在测试标题和最终 `ok` 之间输出阶段诊断，因此解析了整个 case 区间，而非只看标题行末。

| 新测试 selector | 状态 |
|---|---|
| `tests.test_dev_validation.DevValidationTests.test_startup_delay_counts_toward_thread_dump_deadline` | `ok` |
| `tests.test_dev_validation.DevValidationTests.test_thread_dump_deadline_includes_arbitrary_startup` | `ok` |
| `tests.test_dev_validation.DevValidationTests.test_tests_timeout_before_runner_start_does_not_invent_a_case` | `ok` |
| `tests.test_dev_validation.DevValidationTests.test_timeout_selects_last_started_case_with_generated_descriptions` | `ok` |
| `tests.test_module_binding_properties.ModuleBindingProperties.test_execution_uses_one_snapshot_for_action_and_recognition` | `ok` |
| `tests.test_module_binding_properties.ModuleBindingProperties.test_triggers_accept_recognition_but_executable_rows_require_actions` | `ok` |
| `tests.test_module_binding_properties.ModuleBindingProperties.test_invalid_or_disabled_definitions_never_build_executable_references` | `ok` |
| `tests.test_module_name_properties.ModuleNameProperties.test_exact_keys_errors_and_exported_names_match_grouped_model` | `ok` |
| `tests.test_module_name_properties.ModuleNameProperties.test_bare_unique_selector_does_not_format_unrelated_qualified_names` | `ok` |
| `tests.test_module_name_properties.ModuleNameProperties.test_lookup_observes_renames_and_category_changes_without_cache` | `ok` |
| `tests.test_module_name_properties.ModuleNameProperties.test_benchmark_import_preserves_module_search_path` | `ok` |
| `tests.test_module_name_properties.ModuleNameProperties.test_benchmark_rejects_output_difference_before_reporting_speed` | `ok` |
| `tests.test_module_name_properties.ModuleNameProperties.test_interleaved_name_groups_and_literal_qualified_collision` | `ok` |
| `tests.test_qt_hotkey_script.HotkeyScriptResultTests.test_background_policy_updates_both_players_on_every_settings_change` | `ok` |

首次汇总器只检查标题行末，将四个带 stdout 的已通过超时测试误识为无通过状态；断言立即终止，没有据此生成报告。诊断日志 `.tmp/test-logs/all-scope-stage2-build.log`、`all-scope-stage2-build-diagnostic.log` 保留；改为 case 区间终止状态后，完整结构检查通过，结果在 `all-scope-stage2-build-final.log`。这是汇总器诊断修正，不是本轮测试失败或重跑。

### 当前 218 个标题的原分类投影

以下沿用已提交旧账本分类，不是重新确认了 218 个根因，更不是 218 个已证产品缺陷。`behavior_pending` 仍保留待定位状态。

| 原账本组 | 当前标题数 |
|---|---:|
| `qt_fixture` | 53 |
| `behavior_pending` | 39 |
| `module_contract` | 28 |
| `background_contract` | 23 |
| `optional_dependency` | 17 |
| `minimap_fixture` | 14 |
| `missing_script` | 13 |
| `literal_ui` | 10 |
| `call_signature` | 9 |
| `cancel_mock` | 6 |
| `process_close` | 3 |
| `native_qt_mock` | 2 |
| `git_environment` | 1 |

## 性能与精简：实际进展

阶段 2D 对当前真实输入的五个 fresh 进程成对比较：

| 工作负载 | before 每操作中位数 | current 每操作中位数 | 比值 |
|---|---:|---:|---:|
| 38 次模块名称查找整批 | 2.348230 ms | 0.866365 ms | **2.71044×** |
| 47 行完整静态预览 | 6.036065 ms | 3.257570 ms | **1.85293×** |

使用同一当前调用方/输入和 Git 旧 owner，完整输出及警告核对一致；静态预览仅为稳定比较注入确定性唯一 ID。没有跨调用缓存，没有执行 handler、source builder、插件或游戏。原始配对 SHA 与独立 FAIL/返工记录见 2D 报告；本文未重新采样。这些数字不代表 GUI、游戏、全产品或所有操作。

固定初始分母：412 个跟踪应用 Python 文件，143,068 物理行、127,412 非空非整行注释行。本检查点为 **412 / 143,066 / 127,412**；仅少 2 个分隔空行，非空代码净变化 **0**。因此实质减半进展记 **0**，不把压行、空行、迁移或新增测试混入收益。目标参考仍是 71,534 物理行 / 63,706 非空非整行注释行；这些计数本身不证明语义复杂度减少。

保留语义等待的时间线路径反例继续有效；必要等待和可避免开销保持分开，不能为达到 100 倍改变时序功能。

## 既有 dirty Python 保留检查

仅选择首阶段清单 `inventory.json` 中标为 dirty 的 **38 个跟踪 Python 文件**，逐一比较初始 SHA-256 与当前内容：**38/38 一致，漂移 0**。不把本任务从 clean 开始的测试/产品编辑混入这组检查，也不扩大为所有类型文件或全部未跟踪资产都已验证。

逐项路径、初始/current 哈希和比较结果位于 `.tmp/all-scope/stage2/delta.json`。该文件同时保留 26 个移除标题、14 项测试状态证据、剩余分组、六提交完整哈希及源行数；SHA-256 为 **`d99e174e1d32504d27e5ce5c3827cd0f0fae6c55317ac5a53e2f6ec07ac5bccb`**。

## 功能矩阵：发现记录，不是覆盖完成

已读取 `.tmp/all-scope/feature-map/registries.json`，SHA-256 **`00fe010e17598847ee5925e64953c5ceb2b78200e39f17d2cb846f02e68f9740`**；来源为当时的实际 parser/注册表：

| 来源 / 拥有者 | 发现数 |
|---|---:|
| `macroflow.cli` 的 argparse 叶命令及实际 handler 来源 | 48 |
| `macroflow.services.actions.ACTION_SPECS` | 46 |
| `macroflow.services.plugin_settings.PLUGIN_KEYS` | 8 |
| `macroflow.core.external_plugins.PLUGIN_TYPES` | 2 |

另有 `macroflow.core.workflow_plugins.BACKGROUND_GAME_PLUGINS` 四个后台游戏插件键，与上表工作流插件存在交集，不相加成独立功能数。actions 包含隐藏旧动作组；parser 只发现入口，没有执行 handlers。动态本地插件未发现/执行，工作流 step kinds 不是这个中央注册表，命令参数组合、UI 协调入口和真实资源/测试关联尚未清账。上述数字只是发现起点，**不是 48/46/8/2 个功能已测或已优化**。拥有者源码哈希随 delta 保存，未把旧 graphify 报告当作当前覆盖证据。

## 下一批与仍未完成项

- **G，三个 clean 测试文件，旧账本 7 个标题**：原生 active-battle/native-runner 用实际 Event 代替 truthy Mock；冒险 TCP fixture 使用具名地址及非 loopback 的战斗连接。增加预置取消阻止新操作、loopback/HTTP 不冒充战斗连接的性质。只是计划，尚未作为本检查点结果。
- **H，四个 clean 文件，旧账本 13 个标题**：运行次数使用真实 ScriptSession；关闭时绑定真实提交屏障；interval/preview 用明确播放器和日志依赖，保留真实策略及焦点恢复断言。
- **I，两个 clean 文件，旧账本 4 个标题**：post-gate 样本补当前 yaw 契约，通知源码断言改为 context 绑定的语义检查。dirty course/all-map/unified-surface 仍隔离，未盲目合并。
- 218 个失败标题尚未清零；可选 luaparser 缺口、退役脚本/生成资产、旧行为契约和 39 个待诊断断言继续保留。
- 首阶段 584 条标题候选仍不是穷尽历史 bug 表；仅已落地的少量修复契约拥有性质/反例及敏感性证据，没有逐条完成全部历史审阅。
- 全库隐式不变量没有完整枚举，也没有机器证明；有限生成、条件人工证明、反例与未证明保持区分。
- 真实 GUI、游戏、协议、所有端到端操作和全功能资源矩阵仍未验证。整体目标维持进行中，不以六个阶段 PASS 宣告完成。

本文与计划勾选修订待 fresh reviewer。没有在本次汇总中自行提交、重跑或改变测试验收标准。
