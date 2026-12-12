# 后台策略与执行准入 fixture 回归修复（2026-12-03）

## 范围与根因

本批只修改五个初始 clean 测试文件，不修改产品/UI。对应全量失败账本中的 20 个 `_apply_background_policy` 标题，以及同根因导致快捷键没有启动记录、随后抛 `IndexError` 的一个标题。它们不是 21 个独立产品缺陷。

实际调用路径已要求执行开始前调用 `AppContext._apply_background_policy`；旧 `SimpleNamespace` fixture 只复制了较早的一组字段，没有真实策略方法及其播放器、设置、日志依赖。四类异常直接暴露缺字段，快捷键 worker 则捕获异常后写入错误日志，导致完成/取消等业务断言失败。首次原样重放五模块共 51 tests，5 FAIL / 16 ERROR，与这 21 个失败标题吻合。

当前真实策略遍历主播放器和存在时的快捷键播放器，逐个调用既有 `background_policy.apply_policy`，更新私有桌面、后台优先、游戏窗口不抢焦点与运行中激活状态，并记录实际输入方式。`git blame` 显示方法来自 `c13ec53a3`，播放器列表/输入方式日志于 `fb82807cb` 调整；这些仅是代码演变背景，不将 fixture 漂移伪称为本次修复了该提交的产品 bug。

## 修改

| 文件 | 真实复用及新增检查 |
|---|---|
| `tests/test_qt_adventure_admission.py` | 为现有 workflow fixture 提供简单播放器，并绑定真实策略和执行分辨率适配方法；保留准入、F12 generation、owner 清理和恢复原断言。成功准入后核对真实后台标记、hook 边界参数，未配置分辨率时不触碰窗口。 |
| `tests/test_plugin_perform_result.py` | fixture 绑定真实策略，政策日志单列，不扰动原插件 scope/guards/play/succeeded 调用序列。新增后台标记、日志及 hook 参数断言。 |
| `tests/test_qt_external_plugin_guards.py` | 沿用真实 `PlaybackService`，补真实策略、设置和日志依赖；原全局守卫注册、轮询、失败收尾、busy 隔离断言保留，增加真实后台策略结果检查。 |
| `tests/test_qt_referenced_script.py` | 原 `create_autospec(PlaybackService)` 保留，补明确播放器状态，绑定真实策略/默认分辨率方法；保留 repeats、activation、globals 和准入断言。 |
| `tests/test_qt_hotkey_script.py` | fixture 提供主/快捷键两个明确播放器，绑定真实策略；原完成/失败/取消/录制/F12/输入锁断言全部保留。增加设置序列性质，检查每次设置变化都更新两个播放器。 |

仅在真实平台边界 patch `macroflow.execution.background_policy.set_game_focus_protection`，并断言参数/次数；不以空策略 lambda、万能 Mock 或额外产品 fallback 绕过策略逻辑。默认执行分辨率也运行真实方法，只有未被调用的窗口 fit 边界用 Mock 明确隔离，并断言没有调用。未创建可见窗口或发送真实输入。

复用现有标准库 [unittest.mock](https://docs.python.org/3.13/library/unittest.mock.html) 的精确 patch / autospec，以及既有 [Hypothesis 生成测试](https://hypothesis.readthedocs.io/en/latest/quickstart.html)；没有安装依赖或新增框架。

## 新性质与缺陷敏感性

`HotkeyScriptResultTests.test_background_policy_updates_both_players_on_every_settings_change`：100 个确定性生成例，每例为 1–6 步三个布尔设置的序列，另生成运行/激活请求/私有目标状态。每一步调用真实方法并检查：

- 两个播放器的四个策略标记均对应当前设置，不能残留上一轮值。
- 运行中的激活请求在后台/游戏防抢焦点模式下关闭，非运行播放器的激活字段保持原值。
- 平台 hook 边界各收一个准确的游戏开关值。
- 私有桌面与目标身份不匹配时恰好多一条提示，最后一条为执行输入方式日志。

在内存中的独立方法副本删除 `players.append(hotkey.player)`，通过原后台运行器单独执行该性质，结果为预期 `FAILED (failures=1)`，并缩减到 `policies=[(False, False, False)]`。断言为 `None is not False`，不是导入或环境错误。诊断入口 `.tmp/all-scope/admission/admission_policy_mutant.py`，日志 `.tmp/test-logs/all-scope-admission-policy-mutant.log`。这是受控变异，不冒充真实历史版本，也未改动产品文件。

此性质限定播放器目标为 None、私有身份通过显式字段给出，平台 hook 被隔离；不证明真实 Win32 hook、目标窗口识别或全产品普遍正确。

## 实际验证

项目根目录，沿用 `.tmp/dev-deps;.deps;src;.` 的 `PYTHONPATH` 和 `.tmp/hypothesis`：

1. RED：`C:/Python313/python.exe tests/run_headless.py tests.test_qt_adventure_admission tests.test_plugin_perform_result tests.test_qt_external_plugin_guards tests.test_qt_referenced_script tests.test_qt_hotkey_script`：51 tests，5 FAIL / 16 ERROR，退出 1。日志 `.tmp/test-logs/all-scope-admission-red.log`。
2. 修复 fixture 后同命令：原 51 tests 全通过，退出 0。日志 `.tmp/test-logs/all-scope-admission-green1.log`。
3. 新性质单独运行：1 test OK；受控变异单独运行：1 failure（预期）。日志分别为 `.tmp/test-logs/all-scope-admission-property.log`、`all-scope-admission-policy-mutant.log`。
4. 五模块最终 related：80 tests OK，imports/tests/compile 均退出 0。报告 `.tmp/test-logs/dev-check-related-1796288801858853200.json`。
5. 扩展真实策略与分辨率适配回归：

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_qt_adventure_admission tests.test_plugin_perform_result tests.test_qt_external_plugin_guards tests.test_qt_referenced_script tests.test_qt_hotkey_script tests.test_background_policy tests.test_execution_resolution tests.test_qt_execution_resolution --timeout 180
```

结果 **105 tests OK，0 skip**；imports/tests/compile 全部退出 0，阶段耗时 0.267 / 8.691 / 0.302 秒。报告 `.tmp/test-logs/dev-check-related-1796288844324280900.json`；总入口日志 `.tmp/test-logs/all-scope-admission-related-final.log`。

6. 五个变更测试文件 `-m py_compile` 及定向 `git diff --check` 均退出 0。现有 LF/CRLF 警告保留，不改无关文件。三个产品 owning source（context/background_policy/execution_resolution）与首阶段清单 SHA-256 一致。

没有在本批重跑全量，不能从 105 项推导新的全仓失败总数；旧全量 70 FAIL / 174 ERROR 仍是最近完整运行记录。没有运行 GUI、游戏、协议、EXE 或性能基准。候选等待 fresh reviewer，未提交；本批通过也不表示四项全局目标完成。
