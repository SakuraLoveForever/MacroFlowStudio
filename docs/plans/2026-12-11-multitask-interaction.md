# 多任务交互卡顿：私有桌面 HUD 传输

## 范围与证据

- 基线 `7a841b53`。不改 UI 布局、样式、游戏输入、账号启动和执行结果。
- 本次会话事件日志仅 62 行 / 6288 字节，执行明细仅 12 行 / 1212 字节，不支持“日志洪水”假设。
- 日志表已有 60 ms 批量更新、窗口行数限制、滚动锚点与选择保护，不重复改造。
- 私有桌面开启时，`MainWindow._on_playback_event` 同步调用 `PrivateMiniBridge.handle_event`，后者在共享锁内调用无超时的 `socket.sendall`。先用受控停读端与生产状态更新方法确认其阻塞，不将该测试冒充真实界面延迟。
- 崩溃栈经过 `workspace_io._window_snapshot -> get_window_info`，尚未证实原生访问冲突根因。本改动不宣称修复该崩溃。

## 最小方案

1. 新增后台测试，RED 证明 HUD 停读时状态事件处理不能及时返回。
2. 使用标准库线程和有界队列隔离 HUD 发送；网络等待不持有 UI 共享锁。合并过时 HUD 进度，不丢弃完成/停止事件。日志落盘与表格接收路径保持不变。
3. 覆盖正常顺序、阻塞端、暂停/停止命令、清理、队列上界与关键事件。
4. 用 `tests/run_headless.py` 运行定向回归，记录耗时与调用次数。所有中间结果放 `.tmp/multitask-interaction/`，测试日志放 `.tmp/test-logs/`。

## 复用取舍

沿用已有 loopback 协议与 Python `socket` / `threading`，不引入依赖，不另建执行系统。Python 官方 socket 文档确认阻塞 socket 的 `sendall` 可以等待至全部发送完成；pynput 官方也强调事件回调中不能做阻塞工作，现有热键仅发信号，暂不改动。

- https://docs.python.org/3/library/socket.html
- https://pynput.readthedocs.io/en/latest/keyboard.html
- https://github.com/moses-palmer/pynput （已有依赖，LGPL-3.0；未引入或修改其代码）

## 未验证边界

不启动可见或离屏 GUI，不截图，不执行游戏业务命令，不注册真实输入钩子。真实交互延迟、历史崩溃与生产会话的唯一根因仍需分别验证。
