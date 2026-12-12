# 动作编辑已验证结果复用（2026-12-03）

## 修改与收益范围

仅修改 `ScriptSession.replace_source_action`：接收 `_replace_action` 已给出的最终验证结果，按原同步逻辑保留会话名称并更新 model/snapshot；不再重复解析相同重写源码。
main(ctx) 的无 validated 路径仍调用真实 synchronize_source。公共 replace_action 两值返回、旧/新源码验证、过期 span 拒绝、模块引用、metadata、资源内容哈希、真实保存均保留。
没有 UI 改动、新依赖、跨操作缓存、固定等待、假进度、Rust 或技术栈迁移。基线方法与开源取舍见 `docs/performance/node-authoring-baseline-20261203.md`。

## 实测方法

- 基线 HEAD `bfe68af25bb46383cb3169d699b180cd4bec6072`；计时比较复用同一当前工作树依赖，仅切换冻结的原 session.py 与候选 session.py。未把既有 dirty 纳入候选。
- 5 对 fresh Python 进程，顺序 AB / BA / AB / BA / AB；每张实际地图、每个完整服务操作 2 次预热 + 10 次计时，即每版本每格 50 样本。
- 共 1,200 次完整操作计时、240 次预热；120 次 cProfile 另跑，不混入计时样本。指南/资源中位/最大地图为 100001/100009/103002，均使用同一真实五动作源码。
- 所有进程使用相同 Python313、同一资源文件/源码、相同保存路径和数据；计时外校验结果。资源/源码 SHA 与原始 wall/CPU/RSS/终身 peak_wset 均保留。
- 基线通过当前服务模块内加载冻结字节，候选加载当前字节；没有替换磁盘产品文件。`runtime_session_sha256` 记录实际执行版本，避免把磁盘文件身份冒充基线运行字节。
- 不清 OS 文件缓存；没有测进程冷启动、UI 帧、键盘延迟或游戏。短 CPU 样本有 Windows 量化，表中使用全部样本 CPU 均值。RSS 是端点，peak_wset 不是每操作峰值。

## 完整动作编辑

| 地图 | wall 中位 before→after ms | p90 before→after ms | 中位绝对节省 ms | 配对降幅中位（范围） | CPU 均值 before→after ms |
|---|---:|---:|---:|---:|---:|
| 100001 | 17.98→11.84 | 22.38→13.36 | 6.13 | 34.0%（25.7–46.2%） | 17.81→12.50 |
| 100009 | 31.82→21.32 | 35.04→23.52 | 10.50 | 32.7%（28.5–59.2%） | 31.25→18.75 |
| 103002 | 44.30→29.72 | 49.32→32.61 | 14.57 | 31.0%（28.2–34.9%） | 42.19→26.88 |

15/15 个地图×配对的编辑中位数下降。收益只是该服务操作的毫秒级减少，不是整应用、秒级卡顿或帧率收益。

独立 profile 全部确认：完整验证解析 3→2，graph load 3→2，索引 spec 12→8，SHA 文件读取 6→4。减少的是同一次操作重复工作，不是减少校验种类或保留跨操作结果。

## 不变路径与资源对照（全部保留，含退步）

这些服务路径没有产品代码改动，计时仍有环境波动；不以局部有利样本宣称额外收益，也不把负样本删除。

| 地图 | 操作 | wall 中位 / p90 before→after ms | 配对降幅中位 %（负数为更慢） | RSS delta 中位 before→after KiB | 终身 peak_wset 中位 before→after MiB |
|---|---|---|---:|---:|---:|
| 100001 | `parse_source` | 6.21→6.60 / 7.47→7.20 | -11.9 | 0→0 | 105.88→105.18 |
| 100001 | `open_session_with_action_spans` | 12.60→13.53 / 13.73→15.16 | -4.0 | 2→0 | 105.88→105.18 |
| 100001 | `replace_source_action` | 17.98→11.84 / 22.38→13.36 | 34.0 | 0→0 | 105.88→105.18 |
| 100001 | `save_dirty_action_source` | 20.33→18.53 / 25.01→20.22 | 6.5 | 0→0 | 105.88→105.18 |
| 100009 | `parse_source` | 6.61→6.35 / 11.99→7.20 | 0.1 | 0→0 | 105.88→105.18 |
| 100009 | `open_session_with_action_spans` | 13.63→13.20 / 24.45→15.66 | 5.3 | 0→0 | 105.88→105.18 |
| 100009 | `replace_source_action` | 31.82→21.32 / 35.04→23.52 | 32.7 | 0→0 | 105.88→105.18 |
| 100009 | `save_dirty_action_source` | 36.40→36.46 / 39.78→41.66 | -2.2 | 0→0 | 105.88→105.18 |
| 103002 | `parse_source` | 14.79→15.51 / 17.57→18.98 | -2.4 | 0→0 | 105.88→105.18 |
| 103002 | `open_session_with_action_spans` | 29.85→32.26 / 34.04→37.98 | -8.8 | 0→0 | 105.88→105.18 |
| 103002 | `replace_source_action` | 44.30→29.72 / 49.32→32.61 | 31.0 | 0→0 | 105.88→105.18 |
| 103002 | `save_dirty_action_source` | 46.37→47.09 / 52.71→51.43 | -1.0 | 0→0 | 105.88→105.18 |

原始样本的完整 min/max、CPU median/p90、RSS 最大值在 comparison-summary.json 与各 pair results.json；进程高水位不作为应用峰值内存改善声明。

## 正确性与验证

- 新增 10 个源码级单元合同：重复解析预算、名称/IDs/注释/snapshot/history/dirty、连续编辑保存、公共二值接口、stale span、非法模块、非法 ID、legacy 隐藏 metadata、main(ctx) 编译与既有异常变更边界、四类跨操作资源变更。
- 资源单元合同自建四节点临时图、索引、mesh/geometry 字节；真实 graph 解析与 file_hash，无本机文件依赖、无缺文件 skip、无哈希 mock。
- 第一次红灯 10 tests / 1 FAIL（原解析 3 次，预算 2 次）；候选 10 OK。自包含 fixture 修订后的同范围基线仍仅该预算 FAIL，候选通过。
- 独立精确输出检查 3 张图：parse/open/edit/save 全部 model、source 字节、metadata、snapshot、history、dirty 在基线/候选相等。
- 当前工作树核心四模块：79 tests / OK。HEAD-only 同范围：72 tests / OK。138/131 的广相关范围均完整运行，见下方未通过项。
- HEAD-only 快照逐份核对 2,057 个 Git blob，只覆盖产品 session.py 与新增测试。新 10 合同先在零 ignored 导航资料下 10 OK；随后仅给原有指南集成测试复制同一 10 份真实资源。
- 当前/HEAD-only 广相关范围：基线分别 138/131 tests，2 FAIL / 4 ERROR；候选分别 138/131 tests，1 FAIL / 4 ERROR。消失的唯一失败是新解析次数预算；没有新增失败/错误身份。
- HEAD-only 当前广范围 192 个已加载项目模块、核心 109 个、新合同 100 个全部来自隔离快照；不是从当前 dirty 代码补缺。
- 原基线 2084 份非本任务文件首尾 SHA 相同；10 份选中资源与全部计时输入未变。原基线报告、manifest 与 harness 字节不变。
- 工作树与 HEAD-only 的全部 src Python 及新增测试共 831 文件静态编译通过；旧 dpi_compat.py 的 `invalid escape sequence '\L'` SyntaxWarning 保留。产品 `git diff --check` 退出 0，新文件额外逐行检查无尾随空白。

七个工作树额外测试来自已有 dirty，未纳入新提交；实际发现差异清单为 `.tmp/node-authoring-performance-20261203/related-discovery-comparison.json`：

- `tests.test_script_authoring.ScriptAuthoringTests.test_action_plan_constants_do_not_execute_expressions`
- `tests.test_script_authoring.ScriptAuthoringTests.test_named_literal_points_and_timing_expand_to_native_rows`
- `tests.test_script_authoring.ScriptAuthoringTests.test_numbered_route_uses_existing_minimap_slot_and_timed_aim`
- `tests.test_script_authoring.ScriptAuthoringTests.test_renaming_a_named_script_reference_preserves_other_use_of_constant`
- `tests.test_script_authoring.ScriptAuthoringTests.test_route_shorthand_requires_same_map_and_no_intervening_logic`
- `tests.test_script_authoring.ScriptAuthoringTests.test_route_shorthand_uses_one_map_and_the_preceding_stop`
- `tests.test_script_authoring.ScriptAuthoringTests.test_station_aim_requires_exactly_one_finish_condition`

### 原有未通过项

- test_script_source_gutter 两个旧 SimpleNamespace page 缺 `_source_window`，同前同后 ERROR；未改 UI/断言。
- test_python_scripts 两例依赖用户已删除的摸金业务脚本，文件缺失 ERROR；未恢复退役脚本。
- test_python_scripts 创建房间默认密码期望空串，但当前值 132，同前同后 FAIL；未改业务参数或弱化断言。
- 实现者冻结原五文件候选时未重跑全量，当时最近结果为 9,194 tests，71 FAIL / 174 ERROR / 287 skip。这是实现阶段历史快照；协调者随后完成的新全量见下节，仍非全仓绿色。

### 独立验收与协调者补充全量

- 原五文件候选 manifest `33d88d5be8802a9cacd735721ce329fa03b92614e9e6363347e1329b5a982e74` 获第一轮 fresh reviewer **PASS**，首尾哈希一致。完整只读审查见 `.tmp/node-authoring-performance-20261203/review/review.md`。该结论限原五文件候选，不是整体 GUI/游戏或全仓通过。
- 审查者独立重跑工作树 79 OK、HEAD-only 72 OK、两版本广范围的既有错误对照；新增空资源探针真实运行 10 合同、零跳过；最终 8 项独立边界/证据审计通过。原审查脚手架首轮别名探针误用不存在的动作类型，其失败日志与修正均保留。
- 协调者执行 `C:/Python313/python.exe tools/dev_check.py full --timeout 900`，批次 `1796239125764407200`：**9,204 tests，69 FAIL / 174 ERROR / 287 skip，退出 1**。imports 退出 0；tests 阶段失败后驱动按既定规则没有继续编译，前文 831 文件静态编译是独立检查。
- unittest 记录测试耗时 **400.909 秒**，驱动 tests 阶段 **405.4727 秒**；两者不是应用性能。报告 `.tmp/test-logs/dev-check-full-1796239125764407200.json` 与同批 `-tests.log` 保留。
- 与上一 9,194 项全量逐条身份比较：**243 个共同失败/错误身份，0 新增身份**；新增 10 项为本次正式合同。两个旧 FAIL 本轮未复现：`tests.test_strict_no_focus.StrictNoFocusTests.test_foreground_action_switches_when_needed_then_workflow_continues`、`tests.test_workflow_step_timeout.WorkflowStepTimeoutTests.test_due_interval_action_finishes_before_the_row_is_skipped`。没有修改相关生产/测试路径，不将其消失归功于本优化，也不宣称这两个问题已修复。
- 协调者通过原后台运行器执行 `test_delivery_evidence`，1 test OK，核对原五文件、2,084 保护文件、10 资源及原始全量日志；日志 `.tmp/test-logs/node-authoring-coordinator-full-audit.log`。比较清单 `coordinator/full-comparison.json` SHA-256 为 `c0dba9c8a3d18127017441c4e9f6b7ac2676a93e6e7bb73a82b7aa47065eb3b0`。
- 本次封口仅补充报告、计划与[整体源码交付审计](macro-current-delivery-20261203.md)。原五文件候选快照、原 reviewer 结论和原始性能数据不覆盖；产品与新测试字节保持原 PASS 版本。扩展为六文件的文档范围仍需 fresh reviewer 最终审计，不能把原五文件 PASS 外推为新文档已验。

### 保留的诊断失败

- 第一轮测量脚手架误以为导航 waypoints 已展开，1 ERROR；改为实际编号节点断言后 pilot2 与三轮正式基线通过，未改产品绕过。
- HEAD 新单元合同首次因嵌套诊断目录超过 Windows 路径限制而 1 ERROR；仅把正式测试临时目录缩短到 `.tmp/source-edit-reuse`，相同断言在无本机地图资料下通过。失败日志保留。

## 复跑命令与产物

```powershell
$env:PYTHONPATH="$PWD/.tmp/node-authoring-performance-20261203;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
$env:PYTHONIOENCODING='utf-8'
$env:NODE_SESSION_VARIANT='current'
& C:/Python313/python.exe tests/run_headless.py tests.test_source_action_edit_reuse tests.test_node_script_authoring tests.test_source_action_reconcile_performance tests.test_script_authoring
& C:/Python313/python.exe tests/run_headless.py related_suite
& C:/Python313/python.exe .tmp/node-authoring-performance-20261203/head_guarded_entry.py related_suite
# NODE_SESSION_VARIANT=baseline 使用冻结基线；广相关范围预期保留上述旧错误。
# 计时 NODE_PERF_REPETITIONS=10；执行 measure_node_comparison；原始运行顺序见五对日志。
```

- `.tmp/test-logs/node-authoring-performance-*.log`：所有红绿、旧错误、五对、HEAD-only、保护审计原日志。
- `.tmp/node-authoring-performance-20261203/pair-{1..5}-{baseline,current}/`：原始 samples、profile、资源/源码身份。
- `comparison-summary.json`、`exact-output-comparison.json`、`head-blob-manifest.json`、`head-package-origins-*.json`：配对摘要、结果精确相等和来源证明。
- `candidate.json`：交给独立验收的精确候选；本报告不代替独立 reviewer 的结论。

## 未验证与交付边界

没有启动可见或 offscreen UI、游戏、真实输入。没有 UI 帧、实战、冷启动、执行结果通关、GUI/DPI 视觉验收。没有构建 EXE/ZIP、暂存、提交或 push。默认仍通过 run.bat 使用源码。原广目标继续，不能把本阶段结果当作整个应用已完成。

## 提交格式检查补记

第二轮六文件独立 PASS 后，主协调实际暂存的 `git diff --cached --check` 发现新增测试末尾多一空行，退出 2；未提交，已仅撤销本次六文件暂存，原日志 `.tmp/test-logs/node-authoring-coordinator-staging-initial.log` 保留。

仅删除 `tests/test_source_action_edit_reuse.py` 最后的一个 LF 字节，保留正常文件末尾换行，11,490→11,489 字节；代码、断言、含位置的 AST 与忽略空白行 NL 后的 token 类型/文本完全相同。原 PASS 对应旧字节及快照保留，最终版本以 v2 manifest 为准，不再把测试称为与旧版逐字相同。

通过原后台运行器实跑 1 项机械证据 + 原 10 项正式测试，共 11 tests OK、无跳过。对空文件的 `git diff --no-index --check` 修正前退出 3 并报告 EOF 空行，修正后退出 1、无空白错误；1 表示文件内容有差异，不写成退出 0。日志 `.tmp/test-logs/node-authoring-eof-mechanical-fix.log`，原/新字节及 AST/token 证据见 `.tmp/node-authoring-performance-20261203/eof-mechanical-proof.json`。

本补记不改变原始性能、全量或独立审查记录。`candidate-final-v2.json` / `final-v2-files/` 单独冻结这次机械修正与两份报告补记，交第三轮 fresh reviewer 核查后再由主协调提交；未重新运行 UI、游戏或性能采样。
