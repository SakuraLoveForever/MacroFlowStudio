# 后台冒险入口：点击发送前拒绝恢复

## 日志与原因

用户报告的会话为 `logs/2026-10-31/MacroFlow_00-42-33-618_8308.log`。
00:44:31 聊天收起插件收到后续帧并完成，随即执行冒险入口；00:44:32 抛出「冒险模式后台操作未发送：准备进入游戏冒险板块」。这是点击发送前拒绝被当成致命错误，并非检测超时。

该异常只能由匹配到入口后 `_click()` 返回 False 产生。在后台模式下，窗口已失效、截图后的窗口位置/尺寸变化，或识别坐标越界都会拒绝发送。旧实现不更新状态，日志沿用构造时的「准备进入游戏冒险板块」，无法从这份日志确定具体是哪一种拒绝。

## 修改

- 为各项点击前拒绝写入实际原因。
- 冒险插件尚未发送点击时，拒绝后等待并重新采集、重新识别；不复用过期截图坐标。
- 仅成功发送后进入确认阶段；已发送的操作不会重发，原生发送异常继续上报。
- 阻塞模式持续等待，停止与全局处理检查继续有效；有限等待仍使用现有检测时限。
- 复用现有执行循环和窗口检查，无新增依赖或 UI 改动。

## 验证

- 测试先行：4 项新回归在旧实现产生 2 个错误、3 个子测试失败，精确复现相同的误报异常及缺失原因。
- 聚焦检查：59 项全部通过。
- 扩展相关检查：131 项，130 项通过、1 项已确认的旧无限循环测试跳过。
- 修改的 4 个 Python 文件通过编译检查，`git diff --check` 通过。独立只读复查未发现引入的问题。
- 全量安全测试预先排除前次已证实的 3 个无限循环用例，推进到第 2849 项，在 `tests.test_run_bat.RunBatTests.test_launcher_runs_cleanly_under_windows_codepages` 的子进程等待期间达到整体 180 秒诊断时限，退出码 1。该测试运行临时空模块，无实际应用界面。全量未完成，不宣称通过。
- 此前出现的 116 个失败/错误用例均在修改前 HEAD `ccead28` 源码上复现（116 项，29 个失败、93 个错误，含子测试）。多数名称已记录于 `docs/module-no-detection-limit-verification.md`；本次另有 `tests.test_homeland_crafting.HomelandCraftingTests.test_persists_resume_intent_and_restores_due_claim_on_restart`。完整本次名称及基线结果分别保存在 `.tmp/adventure-entry-stale/failing-names.json`、`.tmp/adventure-entry-stale/baseline-report.json`。
- 日志：`.tmp/test-logs/adventure-entry-stale-red.log`、`adventure-entry-stale-focused.log`、`adventure-entry-stale-related.log`、`adventure-entry-stale-full.log`、`adventure-entry-stale-baseline.log`。

未启动或操作可见应用界面，未构建、打包或推送。实际游戏窗口当时的变化无法仅凭旧日志还原，修复依据代码路径和受控窗口变化回归；新日志将给出具体拒绝原因。
