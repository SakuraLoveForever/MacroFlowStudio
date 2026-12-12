# 后台验证环境隔离

## 范围与现状

基线 `5198afc1ec93ed48d3a11753ea2f95abe7d77129`。当前全量后台运行 9,178 tests，73 failures、173 errors、406 skips；导入契约通过，测试退出 1，驱动按原规则未继续编译。日志为 `.tmp/test-logs/dev-check-full-1796236017278286300-tests.log`。历史全量的失败对比只用于定位，不作为当前问题的归因证明。

已复现两处同一根因：`tests/test_qt_models.py` 导入时设置全进程 `QT_QPA_PLATFORM=offscreen`；`AimEditorTests.setUpClass` 在 GUI 构造被后台守卫跳过后仍遗留该变量。两个纯后台进程合同单独运行 2 tests OK；加入 Qt models 后 16 tests / 2 failures；先执行 AimEditorTests 后 2 tests / 2 failures / 1 skip。原失败日志保留。

## 最小方案

- 纯 QtCore 模型测试移除无用的全局平台设置。
- 自瞄编辑器测试仅在应用构造的词法作用域内设置平台，正常返回、异常及 SkipTest 后恢复原环境，保留原有已设置值的语义。
- 复用 Python 3.13 标准库 `unittest.mock.patch.dict`，不改后台守卫、不放开 GUI、不创建新测试框架、不改生产或 UI 代码。
- 新回归覆盖真实模块执行、设置阶段跳过/异常后的恢复、已有环境值和测试顺序。真实窗口仍由原运行器阻止，不用离屏启动证明修复。

官方依据：[Python patch.dict](https://docs.python.org/3.13/library/unittest.mock.html#patch-dict)、[CPython 3.13 实现](https://github.com/python/cpython/blob/3.13/Lib/unittest/mock.py)、[QtCore 非 GUI 应用](https://doc.qt.io/qt-6/qcoreapplication.html)。现有依赖已覆盖，无额外包或复制上游代码。

## 验证与提交

实现者负责上述两份测试文件、新独立回归模块、验证报告及临时证据；`tests/test_ssjj_aim.py` 已有无关修改，先留原始字节，最后仅暂存本阶段方法差异。所有验证经 `tests/run_headless.py`；日志写 `.tmp/test-logs/`，其他中间材料写 `.tmp/macro-current-validation-20261203/`。不提交、不恢复旧业务脚本、不操作游戏或窗口。

先保留红灯，再执行原复现的两种组合与新增隔离回归，覆盖原 headless GUI/process guards、日志偏好、Qt 模型、自瞄及节点脚本测试；工作树和仅 HEAD 加本任务的自足候选分别验证。检查生产/守卫及无关脏文件字节不变，完成编译和差异检查。重新运行全量并准确报告仍失败、跳过及新增问题，不把更少的假失败说成产品性能提升。

冻结实际候选后启动 fresh reviewer。只有独立 PASS 才由协调者提交当前范围；不 push、不打包。全项目目标继续，优先按新全量证据处理真实回归。
