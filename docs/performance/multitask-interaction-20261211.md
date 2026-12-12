# 多任务交互：私有桌面 HUD 背压检查（2026-12-11）

## 已确认与未确认

本次生产会话 `MacroFlow_00-08-14-499_37592.log` 仅 62 行、6288 字节，执行明细仅 12 行、1212 字节。现有日志表已具备 60 ms 批量插入、有限历史、滚动锚点与选择保护，因此没有改造日志模型，也没有删除日志以减少负载。

确认的阻塞边界是 `MainWindow._on_playback_event -> PrivateMiniBridge.handle_event -> socket.sendall`。旧实现同步发送，并在发送期间持有 GUI 调用需要的共享锁；停读 HUD 会同时阻塞当前状态事件和后续停止事件。受控测试在修复前确实失败。

这证明该路径存在阻塞缺陷，不证明历史会话中的全部打字、拖动、滚动问题均由它造成。崩溃栈中的 `workspace_io._window_snapshot -> get_window_info` 原生访问冲突没有确定根因，也没有声称被本次修复。

## 最小修复与语义

- 单个后台发送线程承担 JSON 编码和 socket 写等待；网络 I/O 不持有事件接收所用共享锁。
- HUD 待发送队列上限 64 条，另最多 1 条正在发送。仅接收小窗实际使用的事件；其余日志仍走原来的落盘和展示通路。
- 同一生命周期段、同一工作流及运行编号内，可覆盖的同类进度只保留最新值。普通进度不能覆盖 `paused`、`workflow_recovery`、`finished`、`stopped`。
- 队列满时优先淘汰旧 HUD 进度；若 64 条全是生命周期事件，记录警告并断开显示通道，而不是阻塞 GUI 或无限积压。执行状态、日志和主程序控制不由该显示队列承载。
- 认证后 socket 写截止时间 0.5 秒。读取使用可恢复的 `recv` 分片缓冲；空闲读取超时继续等待，分片暂停/停止命令不会因此丢弃。不复用已超时的 `makefile` 读取器。
- 断开时记录警告并关闭传输；旧连接失败不能清理后来建立的新连接。关闭桥接会唤醒发送线程并关闭 socket，不等待网络发送完成。

沿用 Python 标准库、现有协议和已有 loopback 连接，不引入依赖，不更换 UI，不改游戏输入或执行结果。参考 [Python socket 文档](https://docs.python.org/3/library/socket.html) 的阻塞与超时语义。

## 受控基准，不是实机 UI 延迟

工作量：100 条 `status` 后跟一条 `finished`，HUD 发送端受控停顿 250 ms；调用真实 `handle_event`。测试没有创建 Qt 窗口、注册输入钩子或启动游戏。

- 修前事件调用耗时：270.366 ms。
- 修后多次运行：1.954–2.930 ms。
- 最终冻结前定向运行：2.054 ms；原始记录 `.tmp/multitask-interaction/hud-final.json`。
- 只表示受控网络背压不再占用事件调用线程；不表示真实帧率或用户实际打字延迟。
- 原始记录：`.tmp/multitask-interaction/hud-before.json`、`hud-after.json`、`hud-current.json`。

## 验证及保留的失败

- RED：`tests/run_headless.py tests.test_private_mini_backpressure`，最初 2 项均按预期失败，分别捕获状态调用阻塞和后续停止事件等待共享锁。
- 最终定向命令：`tests/run_headless.py tests.test_private_mini_backpressure tests.test_private_desktop_execution_setting.PrivateDesktopFloatingUITests`，实际 19 项、0 跳过、0 失败（0.385 秒），记录 `multitask-interaction-final.log`。
- 后台检查：`tools/dev_check.py related tests.test_private_mini_backpressure tests.test_private_desktop_execution_setting.PrivateDesktopFloatingUITests tests.test_log_store_performance tests.test_qt_log_store tests.test_qt_logs_clear --timeout 180`，实际 75 项、3 项 GUI 策略跳过，导入契约和源码编译退出码均为 0。
- 执行生命周期、分辨率、工作流状态、日志跟随和滚动入口：实际 29 项、8 项 GUI 策略跳过，无失败。
- 加入整个 `LogConsoleTests` 的检查实际 91 项、1 个错误、3 项跳过。唯一错误为旧夹具向 `QButtonGroup` 传入 `Mock` 而不是 `QObject`；精确单测复验仍失败。生产日志文件与对应测试文件的工作区 Git 对象均与 HEAD 相同，未修改该夹具或弱化断言。
- 本机真实 socketpair 在小缓冲设置下仍接受了测试的 1 MB / 8 MB 数据，未产生所假设的背压，相关试验失败日志已保留。超时分支改用确定性的受控 `socket.timeout` 验证，真实 socket 另验证关闭后的传输错误；不将该试验描述为真实慢客户端超时验证成功。

测试记录在 `.tmp/test-logs/multitask-interaction-*.log` 与对应 `dev-check-related-*.json`。未运行实际 GUI、游戏操作、真实输入捕获、截图、EXE 构建或打包；GUI 策略跳过不等于界面验收通过。
