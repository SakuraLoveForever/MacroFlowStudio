# 全范围阶段 2A：统一超时诊断时钟（2026-12-03）

## 范围与根因

本阶段仅修改 `tools/dev_check.py`、`tests/test_dev_validation.py` 和本文。没有修改应用、UI、输入或游戏功能；不代表全量回归、全产品提速、减半或全部历史性质已经完成。

全量基线 `.tmp/test-logs/dev-check-full-1796286498793542700-tests.log` 中，既有 `test_tests_timeout_reports_last_case_and_thread_stack` 没有看到预期线程栈。原父进程将 `timeout` 传入 `subprocess.run`；子进程启动并导入模块后，才开始一个新的 `timeout * .9` 计时器。两者起点不同：例如 1 秒预算、启动用去 0.25 秒，原线程栈要到约 1.15 秒才输出，父进程已经终止它。

用测试在真实子进程 wrapper 前注入 0.25 秒启动延迟，稳定复现原缺陷：测试仍打印当前 case，返回 124，但日志没有 `Timeout (`。没有延长预算、移除断言或跳过测试。

## 最小修复与契约

父进程生成绝对单调时钟诊断截止时间 `monotonic() + timeout * .9`。子进程用同一单调时钟计算剩余量：正值交给 `faulthandler.dump_traceback_later`，截止时间已过则立即 `dump_traceback`。传给 `subprocess.run` 的原始 timeout 不变；参数、guarded runner、退出码、原始日志和最后 case 提取不变。

- 当子进程及时进入目标脚本，启动延迟不再把诊断时刻向后推。
- 若诊断截止时间在 wrapper 开始前已过，立即输出的是当时的启动/wrapper 栈；不声称它是尚未进入的目标脚本栈。
- 若进程还没有开始执行 Python，父进程仍报告 124；没有日志 case 就不捏造 `LAST TEST`。操作系统进程创建本身不一定可中断，因此不宣称墙钟严格等于 timeout。
- 这仍是尽力诊断，不保证极端调度延迟下线程栈总能赶在终止前落盘。

直接复用 Python 标准库；无新增运行依赖。官方依据：[faulthandler 计时器](https://docs.python.org/3.13/library/faulthandler.html#faulthandler.dump_traceback_later)、[跨进程单调时钟](https://docs.python.org/3.13/library/time.html#time.monotonic)、[subprocess 超时与进程创建限制](https://docs.python.org/3.13/library/subprocess.html#subprocess.run)。没有引入其他计时或进程框架。

## 性质与回归

新增三项检查：

1. 真实进程 0.25 秒启动延迟，1 秒总预算内保留当前 case、线程栈和 124。
2. Hypothesis 30 组确定性生成：启动耗时为预算的 0–2 倍、预算为 1/5/180 秒。执行真实生成的 wrapper（只替换时钟、线程栈输出和目标 runner），验证剩余绝对预算、过期立即输出、原参数和父 timeout 不变。浮点比较以实际单调时间戳相减为准。
3. 子进程未启动即超时的固定案例，验证 124 和超时说明，且没有虚构 case/线程栈。

条件性质：设父子使用同一单调时钟、父诊断截止时间为 T、子进入 wrapper 的时间为 S，且诊断计时调用没有外部调度延迟。S<T 时新计时量为 T-S，故计划诊断时间为 T；S>=T 时立即诊断。不对操作系统调度或尚未执行的进程作无条件保证。这是源码代数推导和有限生成检查，非机器证明。

## 验证证据

- RED：`tests/run_headless.py` 运行新增启动延迟与生成性质两项。旧 runner 退出 1，`Ran 2 tests`，`failures=1, errors=1`。前者缺线程栈断言失败；后者是 Hypothesis 汇总多个预期断言反例的异常组，不是导入或工具错误。日志 `.tmp/test-logs/all-scope-timeout-red.log`。
- GREEN：`tests/run_headless.py tests.test_dev_validation`，17 tests，OK（第三项固定案例添加前）。日志 `.tmp/test-logs/all-scope-timeout-green.log`。
- 重复检查：原线程栈案例和受控启动延迟案例各五次，同一 guarded runner 共 10 tests，OK，10.262 秒。日志 `.tmp/test-logs/all-scope-timeout-repeated.log`。
- 最终 `C:/Python313/python.exe tools/dev_check.py related tests.test_dev_validation --timeout 180`：28 tests，OK；imports/tests/compile 全部退出 0，阶段耗时 0.437 / 7.508 / 0.424 秒。报告 `.tmp/test-logs/dev-check-related-1796288062482994000.json`。
- `C:/Python313/python.exe -m py_compile tools/dev_check.py tests/test_dev_validation.py`、`git diff --check`（仅本阶段文件）均退出 0。

没有重新运行全量套件，未做可见 UI、游戏、协议、EXE/ZIP 或端到端验证。候选待独立验收；没有自行提交。
