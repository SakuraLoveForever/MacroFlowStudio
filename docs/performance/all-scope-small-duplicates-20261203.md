# 小规模等价去重：按键名称与 Tk 窗口句柄（2026-12-03）

## 实现与范围

- `ui/dialogs/base.py` 直接从现有 `input/hotkey_bindings.py` 导入 `VK_NAMES` / `vk_to_key_name`，删除重复 mapping / inverse；未加 wrapper/cache/新抽象，原调用方的模块导入路径仍可用。
- 保留 Tk `key_to_vk` 原实现，AST 与旧源码逐项相同。它与 hotkey owner 对非 str 输入确有差异：Tk `None` 为 AttributeError、canonical owner 为 ValueError；带 `.strip()` 的对象也不同，未强行合并。
- 删除 `RuntimeHelpersMixin._resolution_monitor_hwnd`，将 `runtime/shell.py` 的 MacroPlayer resolution callback 绑定既有 `_app_window_hwnd`。不加旧名 alias；没有改布局、样式或实际执行窗口选择。
- `input/hotkey_bindings.py` 字节未改；仅三个原 clean 产品文件、新专用测试与本报告属于本候选。其余 412 文件快照中，只有这三个源 SHA 改变，原 dirty 源码保留。

## 先核实复用与等价前提

先用旧 graphify 图导航，再读实际 owner / callers；图不是当前证明。采用已有项目 owner 与 Python 标准导入，不增依赖或重新实现键盘命名。[CPython import 语义](https://docs.python.org/3.13/reference/simple_stmts.html#import)、[dict 插入顺序/可变性](https://docs.python.org/3.13/library/stdtypes.html#mapping-types-dict)作为上游依据。

当前 `src/tests/plugins/tools` 显式引用核查只发现两份表的构建写入，无消费者修改/反射依赖；HWND 旧名只有 shell 一处 caller，无 production class override。现有 ui_shell/hotkey_toggle 的 `_app_window_hwnd=Mock(...)` 位于绕过初始化的 `__new__` fixture，不依赖旧 resolution callback；原测试状态在前后对照中保留。

共享后 mapping 对象身份、inverse 的定义模块/docstring 与旧私有方法可反射信息不同；本合同针对当前只读常量消费，不对任意外部 monkeypatch、表突变或自定义 `__int__` 副作用承诺全域等价。没有增加兼容层以维持这些未发现的使用方式。

**有前提的有限归约：** 对内建整数 z，inverse 先取 `z & 255`，结果只依赖 0..255 及固定有序 map；48 个名称/值及顺序相同，256 个 residue 已逐一穷举，因此所有内建整数归约到这些等价分支。负/大整数性质另验证 mask 周期；普通转换异常由真实旧函数差分检查。不是形式化工具认证或所有 Python 对象证明。

两个 HWND helper 去掉名称/docstring 后 body AST 相同，解析同一 root / `winfo_id` / `is_window`。差分覆盖 root 缺失/None、句柄 int 转换、有效/失效、TclError/ValueError 捕获与 TypeError/RuntimeError 传播；真实 shell keyword expression 被提取并求值，仅使用 fake root 与 patched is_window，不创建 UI。

额外 AST 断言证明：base 除删表/inverse并加 import 外不变，helpers 除删旧方法外不变，shell 仅一个 callback attribute 改名；记录 `.tmp/all-scope/small-duplicates/owner-contract.json`。

## 规模：不是减半或性能优化

基线 `1849470b267934d5be166c134fc7113473e6ec1b` 的工作树现存跟踪 `src/**/*.py`：**412 文件，143,065→143,034 物理行，127,411→127,383 非空非整行注释行；本批净减少 31 / 28 行**。docstring 与内联注释所在行计入后者，非语义复杂度/SLOC。未跟踪源码不混入分母；测试/报告另计，不靠压行、挪文件或删功能。距离应用减半仍很远。

| 产品 owner | physical | effective | 当前原字节 SHA-256 |
|---|---:|---:|---|
| `src/macroflow/ui/app/runtime/helpers.py` | 691→680 | 604→594 | `8991ad707dd47517c85b95bfd7b20b76f74a4ef421569fac514857010e6d04ef` |
| `src/macroflow/ui/app/runtime/shell.py` | 619→619 | 548→548 | `f3406c3abdcd73a063bcdd966a742f36c34345cafb847531a62b59ee142eb6df` |
| `src/macroflow/ui/dialogs/base.py` | 767→747 | 639→621 | `c3bea8cb16071c1442516e7484b987f1192c63243faf6d4b06f427fe87cb1be1` |

import footprint 的两个 fresh 进程只新增现有 `input.hotkey_bindings` / `input.input_guard`；后者初始化 ctypes prototype 声明，但不启动线程/监听器。无新 PySide6/qfluentwidgets/numpy/cv2/pynput，窗口/输入/hook/thread startup guard 为 0。单样本 exec/import 为 14.6179/15.5209 ms（源码编译、Tk/标准测试模块预加载在计时外），**既不支持速度收益，也不支持实际启动回归结论**；仅作依赖成本检查。未测 UI/游戏速度，不承诺全产品加速。

## TDD、生成性质与缺陷敏感性

新 `tests/test_shared_key_and_window_contracts.py` 使用实际改前 owner 的最小源码 snapshot（mapping / parser / inverse / HWND method），不依赖运行时 git。10 个测试：256 residue + 异常输入、48 名称顺序/解析、保留 Tk 非 str parser 合同、真实 callback wiring、无旧 alias；三项生成性质各 `max_examples=100` 上限、derandomize，不伪称覆盖所有对象。单字符 parser 的 VkKeyScanW 使用明确假边界，没有真实键盘输入。

- 原产品 RED：10 tests / 3 FAIL / 0 ERROR（复用身份、旧方法移除、callback 绑定）；其余旧/新行为差分已通过。将 fixture 改为可读 literal 后重跑同样 3 FAIL，原日志均保留。
- 最小实现后 GREEN：同一最终测试 SHA `72d7e263bdd85d96643b7d41edfc09265980d7b0a7999be8995a1dc1a74567bb`，10 tests OK。
- 隔离 mutant，不改磁盘：去除 inverse mask，性质以 z=-1 捕获（1 FAIL）；绕过 is_window，性质以 value=1/valid=False 捕获（1 FAIL）；错误合并 Tk parser 至 canonical owner，7 个非 str subcase + identity 共 8 个断言失败（1 test / 8 FAIL，不计作 8 个 bug）。

## 相关验证及保留的红项

- `tools/dev_check.py related … --timeout 180`：imports exit0；234 tests / **4 FAIL / 3 skip**，不是 green。新 10 tests 全部 ok；compile 被 fail-fast 跳过后已单独执行，exit0。
- 用真实改前的三个完整 owner 快照经临时 import hook 载入原 `tests/run_headless.py`，未改工作树；相同既有 224 tests / **同 4 FAIL / 同 3 skip**。224 个 status 逐项相同，四份 failure body 的 UTF-8/换行解码文本完全相同；原始日志字节和 SHA 分别保存，不混称整个 raw 日志相同。两份涉事测试源码 SHA 未变。

同四个 FAIL（范围外，未弱化/跳过/修理）：

- `test_module_image_directory_round_trip_and_inventory_status (tests.test_storage_and_bindings.StorageTests.test_module_image_directory_round_trip_and_inventory_status)`
- `test_display_is_read_back_after_settling_before_first_row (tests.test_window_display_barrier.WindowDisplayBarrierTests.test_display_is_read_back_after_settling_before_first_row)`
- `test_driver_success_without_readback_blocks_first_workflow_row (tests.test_window_display_barrier.WindowDisplayBarrierTests.test_driver_success_without_readback_blocks_first_workflow_row)`
- `test_scale_failure_blocks_first_workflow_row (tests.test_window_display_barrier.WindowDisplayBarrierTests.test_scale_failure_blocks_first_workflow_row)`

临时归因 `.tmp/all-scope/small-duplicates/related-attribution.json` 含身份、计数、原日志 SHA；source-reduction.json 含 412 文件前后范围与三文件差值。`evidence-manifest.json` 保存本阶段日志/诊断 SHA，SHA-256：`caf765f8dd563c230754e41fe0a6676adcf78da2fa2ceee53b4dfb78087fa745`。

实际主要命令（项目根目录，环境 PYTHONPATH 含 `.tmp/dev-deps;.deps;src;.`）：

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_shared_key_and_window_contracts
C:/Python313/python.exe tools/dev_check.py related tests.test_shared_key_and_window_contracts tests.test_input_and_focus tests.test_ui_shell tests.test_hotkey_toggle tests.test_storage_and_bindings tests.test_window_display_barrier tests.test_hotkey_enabled tests.test_tk_emergency_hotkey --timeout 180
C:/Python313/python.exe .tmp/all-scope/small-duplicates/run_prechange_related.py
C:/Python313/python.exe .tmp/all-scope/small-duplicates/compare_related.py
C:/Python313/python.exe -m compileall -q src tests/test_shared_key_and_window_contracts.py
```

日志统一 `.tmp/test-logs/all-scope-small-duplicates-*`；dev driver 实际结果/子命令见 `.tmp/test-logs/dev-check-related-1796299655468749700.json`。编译 exit0；限定 source diff-check exit0。没有 full、build、UI、输入、游戏、协议或 commit。

保留调查失败：首次 patch 因后续函数注解 context 未匹配而未写文件；旧 owner runner 首次误读 report schema 的 stages key、初版状态计数忽略 -u stdout 交错，均在正式归因前按实际结构修正；初版将终端 suite summary 混入 failure body 的文本比较也已修正。原失败日志/初始归因记录保留，不作为通过证据。
