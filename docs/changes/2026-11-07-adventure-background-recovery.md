# 冒险后台保护与战斗端重叠恢复

## 问题与修复

- 本机只读核查确认 `user32.dll` 的 `SetCursorPos` 与 `SetPhysicalCursorPos` 导出同一函数地址；保存的异常栈定位到 `AdventureBackgroundGuard.protect()` 的 ready RPC。原脚本按名称分别 replaceFast，第二次触发 `already replaced this function`。现按实际地址去重，每个地址只替换和释放一次，保留后台鼠标／窗口保护。
- 同一大厅归属下出现两个战斗端时，原进程选择器抛出普通 RuntimeError，被冒险轮询当成必须立即停止的错误。现用专用 `BattleProcessPending` 表示尚未确认的进程状态，在工作轮询中使用已有的有界等待；状态恢复后继续，持续到既有 `stall_seconds` 时限则请求工作流从第一行重新执行。
- 进程归属不明确时不选择任意 PID、不发送进房或退房命令。其他 RuntimeError／参数错误及明确停止操作保持原处理。

## 验证

- 先运行回归测试复现：导出别名导致重复替换、短暂双战斗端导致停止、持续双战斗端未转工作流恢复，共 3 项预期失败；修复后通过。
- 相关 182 项后台单元测试通过，覆盖游标／窗口保护、导出别名、进程归属、停止／退房、生命周期及工作流；修改文件的 Python 编译检查和 `git diff --check` 通过。只读代码复查未发现阻塞问题。
- 全量后台测试：4202 项，35 failures、94 errors，未全绿。将本次三个源码文件替换为 HEAD 原版本的内存模块后，在独立进程重跑对应 123 个测试方法，同样产生 35 failures、94 errors；两份日志的全部 129 条失败／错误标题多重集合完全一致。本轮不扩展修复这些基线问题。
- 日志：`.tmp/test-logs/adventure-background-recovery-red.log`、`adventure-background-recovery-focused.log`、`adventure-background-recovery-full.log`、`adventure-background-recovery-baseline.log`。基线对比脚本及摘要位于 `.tmp/adventure-background-recovery/`。
- 测试使用后台命令，全量及基线复测设置 `QT_QPA_PLATFORM=offscreen`；未启动应用进行可见检查、未操作游戏界面、未附着游戏或发送业务请求，未构建或打包。真实游戏进房的运行结果尚未实机验证。

源码交付入口仍是根目录 `run.bat`，重启 Macro 后加载修复。
