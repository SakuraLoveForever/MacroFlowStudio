# F12 收尾卡死：跨线程修改 Qt 窗口

## 现场证据

2026-12-12 02:57:55–56（北京时间）对运行中的 MacroFlow PID 38032 做连续三次非阻塞只读采样。首先核对进程名称、创建时间、启动模块和工作目录，未导出命令行、线程局部变量、屏幕内容、输入或会话数据。`IsHungAppWindow` 三次均为真，窗口所属 UI 线程为 35340；后台播放线程 33448 三次都停在同一处：

```text
PlaybackService._run_job / _emit
→ AppContext._on_playback_event(finished)
→ AppContext._restore_execution_resolution
→ restore_execution_resolution
→ AppContext._fit_windows_to_screen
→ widget.setGeometry()
```

前一份进房记录是 02:54 第 6 步角色/战队资料确认超时；当前主窗挂起发生在另一轮 02:56:09 紧急停止后的显示恢复收尾。两个问题不能合并解释。

## 修复原则

分辨率恢复仍按原规则执行；窗口收边只能由 GUI 线程执行。采用 [Qt 对象线程归属与队列连接](https://doc.qt.io/qt-6/threads-qobject.html)，不在播放线程同步访问 QWidget，不阻塞等待主线程。保留原有应用时机、恢复一次、失败提示和开始时收边行为，不改游戏登录、进房、全局守卫与焦点策略。

## 状态与限制

已修复并通过独立后台验收：`context.py` 用绑定 `@Slot` 的 `QueuedConnection` 接收窗口收边请求，恢复回调只发信号。用真实 Python 播放线程及无 GUI 的 Qt Core 事件队列重现错误并验证分线程、一次性、发生异常不排队；启动阶段仍直接在 UI 线程收边。

- RED：37 项、2 个预期失败，`.tmp/test-logs/dev-check-related-1797015678967022300.json`。
- 最新独立复测：220 项，216 通过、4 个 GUI 检查跳过；导入/测试/编译退出 0，另有定向 `py_compile`、差异检查通过；完整报告 `.tmp/current-ui-hang-20261212/review1-report.md`，阶段报告 `.tmp/test-logs/dev-check-related-1797015887102531600.json`。主智能体复跑 `.tmp/test-logs/dev-check-related-1797015866302974200.json` 同结果。
- 旧 PID 在 03:04:58 再次只读检查时已不存在；本轮未结束或重启它，未启动界面或游戏。通过 `run.bat` 启动时加载修复；实际 UI、DPI 与停止后实机恢复未验证。
- 采样和操作台账 `.tmp/current-ui-hang-20261212/`。44 个其他待验文件保留，本次仅本地提交相关修改，不构建、不推送。
