# 全范围阶段 2F：确定性验证超时用例名称解析（2026-12-03）

## 范围与实际根因

仅修改 `tests/test_dev_validation.py` 与本文，不修改 `tools/dev_check.py` 或应用实现。父子进程绝对诊断时钟修复继续保留；本批不延长 timeout，不跳过断言，也不将完整产品目标标记完成。

已有 `test_timeout_names_the_current_docstring_test_not_the_previous_case` 将“unittest 格式的最后已开始用例解析”与“新 Python 进程在一秒内导入并开始两个测试”混在一起。独立验收日志 `.tmp/test-logs/dev-check-related-1796289330805334100-tests.log` 已显示：子进程仍在导入 `pkgutil`，尚未打印任何 case，父进程正确返回 124 和启动线程栈。此时要求 `LAST TEST: test_b_hang` 属于测试自身的错误前提。

冻结原测试文件后，在真实子进程 wrapper 前注入 1.05 秒启动延迟，原一秒预算稳定结束且尚无 case；原断言失败。日志 `.tmp/test-logs/all-scope-timeout-parser-red-frozen.log`：1 test，`FAILED (failures=1)`。首次诊断脚本直接导入了原 TestCase，unittest 还发现并运行其余测试，共 19 tests、1 FAIL；该日志 `.tmp/test-logs/all-scope-timeout-parser-red.log` 保留，最终诊断入口改为从快照模块加载，避免混入额外测试。

## 最小测试修正

- 使用真实标准库 `unittest.TextTestRunner` 的流与 `TextTestResult.startTest/addSuccess/stopTest` 生成当前 Python 版本的 verbosity=2 输出，不复制生产正则或手写固定输出格式。
- 前面的用例实际登记成功，最后一个只登记 started；最后用例带 docstring，保留真实的跨行名称/描述格式。
- 仅替换 `subprocess.run` 边界：将上述输出写入原日志流并抛出 `TimeoutExpired`。真实 `run_stage` 继续执行超时处理、最后名称解析与 124 返回。
- 原固定断言保留：要求当前 `test_b_hang`，排除前一 `test_a_control`，并确认描述确实进入日志。
- 新增 Hypothesis 30 组确定性案例：2–5 个唯一测试名、描述文本与换行，要求选中最后已开始用例而不是任何此前已完成用例，且超时说明与 124 保留。描述生成域是普通中文/英文字母、空格、括号与换行，不声称覆盖任意伪造测试标题的描述。

本测试只验证已存在输出的解析，不声称真实子进程已经开始目标 case。原有真实进程的线程栈、受控启动延迟、参数传递/退出码、非法字节日志等测试全部保留；未用此确定性检查替代它们。

复用现有 `unittest`、`unittest.mock` 和 Hypothesis，无依赖安装。标准库依据：[unittest.TextTestResult](https://docs.python.org/3.13/library/unittest.html#unittest.TextTestResult)、[subprocess.TimeoutExpired](https://docs.python.org/3.13/library/subprocess.html#subprocess.TimeoutExpired)。协调者已经核对上游文档；本批没有新增计时或日志解析库。

## 缺陷敏感性与后台验证

- 原测试受控启动 RED：1 test、1 assertion failure，原因是尚未开始的 case 被错误期待；不是导入错误。
- 修正后 `C:/Python313/python.exe tests/run_headless.py tests.test_dev_validation`：19 tests，OK，3.775 秒；日志 `.tmp/test-logs/all-scope-timeout-parser-green.log`。
- 隔离加载真实 `run_stage` 源码，仅将 `cases[-1]` 变为 `cases[0]`，不改应用文件。新生成性质失败，缩减到 `names=['test__', 'test_a'], description='a'`；1 test，`FAILED (failures=1)`。日志 `.tmp/test-logs/all-scope-timeout-parser-mutant.log`。说明测试会抓住选错前一 case 的缺陷，不是证明所有日志格式普遍正确。
- 最终命令：`C:/Python313/python.exe tools/dev_check.py related tests.test_dev_validation tests.test_all_scope_properties --timeout 180`；imports/tests/compile 均退出 0，35 tests OK。报告 `.tmp/test-logs/dev-check-related-1796289778255704600.json`；阶段耗时 0.398 / 5.917 / 0.248 秒。

诊断脚本与原测试快照位于 `.tmp/all-scope/timeout-parser/`；后台日志按项目规则写入 `.tmp/test-logs/`。尚未重跑全量、UI、游戏、网络协议、构建或打包；候选交由新的独立 reviewer 验收，不自行提交。
