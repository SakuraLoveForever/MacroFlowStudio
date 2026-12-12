# 资料库路径热点优化：Task 1 候选与证据

日期：2026-12-02。状态：**实现、定向后台验证及独立审查 PASS；不代表整体升级或全量测试通过。**

## 范围与复用

- 接口仍为 `discover_library(settings=None, *, studio_scripts=False)`，没有修改 UI、依赖或用户脚本，没有构建或推送。
- 复用 Python 3.13 标准库路径组件。依据 [pathlib 官方文档](https://docs.python.org/3.13/library/pathlib.html#pathlib.PurePath.is_relative_to)、[CPython 3.13 实现](https://github.com/python/cpython/blob/3.13/Lib/pathlib/_local.py)及本机 `C:/Python313/Lib/pathlib/_local.py`：`is_relative_to` 会检查相等或遍历父路径；Windows 路径比较使用 `lower()`，不是 `casefold()`。
- `core/script_paths.py` 是实际分类 owner。每个 `ScriptCategoryIndex` 一次构建分类根的 parts 快照；每个候选只做一次大小写正规化及有目录边界的 tuple 前缀比较。`library.py` 同样按本次发现构建保留目录与直接源目录的 parts。
- 没有增加跨扫描缓存，没有跳过文件读取、AST 或路径 `resolve()`。目录和文件的解析前后保留目录检查、顺序、去重、分类及失败处理保持原调用链。没有执行发现的用户源码。
- 未引入第三方库：标准库现有组件已经满足热点优化，不需要额外依赖或兼容层。

## 冻结对照

采样所在分支为 `private-work`，HEAD `71175428cb15291ad57560f91af1f8903f11383c`；工作树已有业务修改，HEAD 不是完整被测源码。原文件在任何产品修改前复制，业务脏改动保留。

| 文件 | 冻结 SHA-256 |
|---|---|
| library.before.py | `afde09c01e78bd41b764040b7bf11bcd55c94534c4ba2338b0c114873e4c5432` |
| script_paths.before.py | `b80bd31480357224239ba647c91ba21238ec78930774135cba0014e609f56eea` |
| test_workflow_run_state.before.py（本地诊断） | `e7e34c9b5ca091cb18e72b1a659a21c05b23c34aabfb966d04e4b026d0a70ac4` |
| library.after.py | `5702ffe684385504bf02f63fcb0c4bbe7755ed0f84c1393f849f640f0dced160` |
| script_paths.after.py | `787d5ad17a0641e917dd4d945af9c12089d03d303ad572dfc1f6d0f9a54e9a9d` |

附件目录：[macro-library-optimization-20261202](macro-library-optimization-20261202/)。包含前后源码、实际运行的 benchmark 脚本、完整逐样本 JSON（含输入清单和全部输出）及前后 profile。原始运行文件另保留于 `.tmp/macro-upgrade-20261202/library-opt/`；日志在 `.tmp/test-logs/library-opt-*` 和下列 dev-check 文件中。

## 同负载交错测量

环境：Windows 11 build 26300，64-bit CPython 3.13.2，`C:/Python313/python.exe`，psutil 7.2.2。协调者暂停其它主动测试和实现，采样与 profile 顺序运行，不与主动测试或渲染并行。

同一个受 `tests/run_headless.py` 保护的进程中，加载冻结 before 和 after 实现，每次在计时外切换 `storage.ScriptCategoryIndex` owner。实际设置和资料库完整发现，不用合成负载替换。5 对，共 10 样本，首样本保留，没有删去不利样本。每次完整结果 `(kind, path, name, category, detail)` 在计时外逐项与首样本比较并计算 hash。

- 输入清单：699 个 `src/`、脚本、工作流、imports、实际分类目录和设置文件；读取内容 SHA-256 聚合指纹 `a41ed1274ab3da2970534fd73ec899414c9fe9db8e3ed83e7f8a5220fb61f89c`，测前测后完全一致。
- 所有样本均为 258 项，完整输出 SHA-256 `0131ef35c88bdb8ce1108f09a0a5a572af6fd499100a8df8b6af09f75ad10d35`。路径使用原始绝对路径，比较保持原列表次序。

| 对 | 实际先后 | before wall ms | after wall ms | before CPU ms | after CPU ms |
|---|---|---:|---:|---:|---:|
| 0 | before / after | 711.550 | 546.268 | 703.125 | 546.875 |
| 1 | after / before | 680.370 | 543.635 | 640.625 | 546.875 |
| 2 | before / after | 675.780 | 541.230 | 656.250 | 515.625 |
| 3 | after / before | 681.985 | 522.721 | 640.625 | 531.250 |
| 4 | before / after | 665.602 | 548.544 | 656.250 | 546.875 |
| 中位数 | | **680.370** | **543.635** | **656.250** | **546.875** |

本轮 wall 中位数减少 **20.10%（136.735 ms）**，CPU 中位数减少 **16.67%**。before 范围 665.602–711.550 ms，after 522.721–548.544 ms。历史 1.371 秒未参与任何收益计算。

每样本 RSS before/after、delta、进程累计 peak working set 均在 JSON。首样本 RSS 98,992,128→107,540,480 bytes；末样本为 110,874,624→111,190,016 bytes；全进程累计 peak 122,753,024 bytes。共用进程、模块导入、分配器及首轮文件缓存会影响 RSS，因此不宣称独立内存收益。CPU 计时约 15.625 ms 量化。未锁频、未清空 OS 文件缓存、未控制系统后台服务；这不是冷启动、真实窗口阻塞或 UI 帧率测量。

独立插桩 profile 仅用于解释热点，不混入以上计时：

- `is_relative_to`：7129→258 次。余下调用用于原有 detail 格式化。
- `_is_reserved`：前后均 1501 次，累计约 0.399→0.022 秒。
- `read_python_entry`：前后均 257 次；`ast.parse`：前后均 259 次。没有用减少验证来制造提速。
- 插桩总时间约 1.193→0.643 秒，不把此差值当未插桩端到端收益。

### 复现

从本次候选 checkout 根目录运行。先暂停其它主动测试/实现；原始冻结 helper 与当前 `core/script_paths.py` 应具有上表 after hash，因为冻结 library 的 import 复用当前 helper。复制报告附件后所有新输出仅写 `.tmp/`，不会覆盖报告快照：

```powershell
$out = '.tmp/macro-upgrade-20261202/library-opt-reproduce'
New-Item -ItemType Directory -Force $out, '.tmp/test-logs' | Out-Null
Copy-Item docs/performance/macro-library-optimization-20261202/*.py -Destination $out
$env:PYTHONPATH = "$PWD/$out;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
& C:/Python313/python.exe tests/run_headless.py test_library_benchmark.PairedDiscoveryBenchmark.test_paired_complete_discovery *> .tmp/test-logs/library-opt-reproduce-paired.log
& C:/Python313/python.exe tests/run_headless.py test_library_benchmark.PairedDiscoveryBenchmark.test_profile *> .tmp/test-logs/library-opt-reproduce-profile.log
```

输入或源码已变化时，新绝对性能和输出 hash 可能改变；新脚本仍会断言同轮 before/after 输出、扫描前后输入完全相等。复现默认仍是 Studio 脚本库的当前真实负载，不执行业务或创建窗口。

## 红绿测试与后台验收

所有测试通过现有 guarded runner，没有创建 QApplication/QWidget/Tk，没有截图、游戏输入或外部业务。

1. **先复现 fixture**：设置 `PYTHONPATH=.tmp/dev-deps;.deps;src;.` 后执行 `C:/Python313/python.exe tests/run_headless.py tests.test_workflow_run_state tests.test_library_category_index`。22 项，21 通过、1 ERROR。`WorkflowRunPageWiringTests.test_finished_worker_does_not_allow_restart_while_adventure_cleanup_is_pending` 缺少真实 `_sync_run_controls` 会调用的 `_sync_global_selection`；只给 `SimpleNamespace` 补 `Mock()`，保留所有原有停止清理和重启断言。日志 `library-opt-baseline-tests.log`。
2. **优化先红**：`C:/Python313/python.exe tests/run_headless.py tests.test_library_discovery_performance`。7 项，6 通过、1 FAIL：24 个 JSON 候选触发 312 次 ancestry 调用，超过允许的每条 detail 一次预算。日志 `library-opt-red.log`。
3. **最小实现后绿**：`C:/Python313/python.exe tests/run_headless.py tests.test_library_discovery_performance tests.test_library_category_index tests.test_workflow_run_state`。29/29 通过。日志 `library-opt-green.log`。
4. 新测试覆盖 Windows 大小写、UNC、盘符、目录边界、lower/casefold 区别、POSIX 区别、import 分类名称仍区分大小写、保留目录解析别名、配置变化、编辑/改名/新增/删除、扫描中删除、重复根顺序以及每轮 Python 校验。解析别名通过 `Path.resolve` double 验证，未创建真实 Windows junction/symlink。
5. 一次定向命令误用了不存在的 `tests.test_script_categories`、`tests.test_script_references`：imports exit 0，tests 74 项中 2 个导入 ERROR；compile 未运行。该失败没有隐藏。报告 `.tmp/test-logs/dev-check-related-1796148935527330000.json`。修正为实际模块后执行：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_library_category_index tests.test_process_library tests.test_module_library_performance tests.test_library_discovery_performance tests.test_workflow_run_state tests.test_studio_script_categories tests.test_named_script_references
```

观察结果：**imports exit 0；tests 87/87 通过（exit 0）；compile exit 0**。报告 `.tmp/test-logs/dev-check-related-1796148952533107800.json`；对应三个 stage 日志同前缀。该命令同时涵盖脚本类别和命名引用等调用者。

6. `git diff --check -- src/macroflow/services/library.py src/macroflow/core/script_paths.py tests/test_workflow_run_state.py` exit 0；Git 有本机 LF→CRLF 提示，不是 diff-check 错误。
7. 曾启动 `C:/Python313/python.exe tools/dev_check.py full --timeout 180`，随后协调者要求等待综合候选稳定后再做全量；明确终止 dev_check PID 33952 及其 guarded 测试直接子进程，exec session 47867 exit -1。没有重新启动。imports exit 0，测试与 compile 未完成，不算通过。部分测试日志 `.tmp/test-logs/dev-check-full-1796148986574795800-tests.log:648` 已出现 `tests.test_adventure_private_battle.AdventurePrivateBattleTests.test_loading_tcp_disconnect_requires_uninterrupted_confirmed_absence` 的 `interruption=ESTABLISHED 127.0.0.1:5024` 子测试 ERROR；因中止未打印最终 traceback，保留日志交协调者核查，不在本任务越界修改。

## 验收边界

fresh reviewer 已独立核查实现、全部附件及边界，结论 PASS；独立 related 87/87、imports/compile exit 0，报告 `.tmp/test-logs/dev-check-related-1796149188647291500.json`。独占复跑5对，wall中位694.313→565.3274 ms（减少18.58%），CPU687.5→562.5 ms；全部258项输出摘要与原报告相同，同轮输入前后不变。该轮因UI源码已变化，输入指纹不同，不与原轮混算。日志 `.tmp/test-logs/library-review-reproduce-paired.log`，数据 `.tmp/macro-upgrade-20261202/library-review-reproduce/paired-results.json`。

整个资料库实测收益仅适用于本轮完整发现负载；没有声称所有 Macro 路径提速。真实 UI、视觉、交互/帧率、游戏端执行、真实 OS junction/symlink 创建及综合全量 suite 仍未验收；未构建 EXE/ZIP。协调者单独复现中止全量中的冒险错误：测试用普通 tuple 充当 psutil 的命名地址，访问 `.ip` 时报 AttributeError，日志 `.tmp/test-logs/macro-upgrade-adventure-existing-error.log`；本性能改动未触及该业务或测试。
