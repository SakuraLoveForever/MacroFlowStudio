# 修复桌面归属检查期间线程退出导致工作流中止

用户 00:34:39 的日志指出 `GetThreadDesktop`、PID 11808、TID 28064、Win32 0。
精彩活动在此前已确认关闭，缩放也已确认 1920×1080、100%；本次中止不发生在
这些步骤，而发生在下一次插件绑定大厅的桌面检查。

后台原生复现：创建并等待 50 个普通线程退出，再查询各 TID 的桌面，50 次
均得到 pywintypes.error(0)。线程在 psutil 快照之后退出时，原代码会把这个
竞态当作致命归属错误。没有创建或操作可见窗口，也没有终止游戏。

修改仅限 `GetThreadDesktop` 的错误 0：重新枚举同一进程的线程，确认失败 TID
已消失才跳过，继续检查其他线程。活线程错误 0、权限失败及读取桌面名称失败
仍报错，不会直接假定 Default，也没有放宽关闭游戏进程的归属检查。

新增测试包含普通/私有桌面快照竞态、活线程错误 0 和真实 Windows 线程退出。
旧版 3 failed、1 passed；修后相关 149 passed、65 subtests passed。
日志 `.tmp/test-logs/desktop-thread-race-before.log`、
`.tmp/test-logs/desktop-thread-race-focused.log`。

实际进程验证：当前大厅 PID 11808 连续 100 次调用真实 AdventureRecovery.bind
全部成功，仍在运行。数据 `.tmp/desktop-thread-race/live-bind-after.json`；
原生退出线程诊断 `.tmp/desktop-thread-race/readonly.json`。独立只读复查未发现
实质问题。没有启动 GUI、构建、打包或推送。

真实后续插件验证还发现：聊天操作后，实际聊天子窗已隐藏，但最大化外壳仍为
1920×1080，旧的外壳宽度判断继续认为聊天展开。日志
`.tmp/desktop-thread-race/live-plugins.log`、元数据
`.tmp/desktop-thread-race/window-metadata.json`。这属于另一处状态判断缺陷；
本提交不宣称完整工作流已通过。

## 后续真实进程证据：存活线程同样返回空句柄

用户于 00:45:36 在已重启的程序中再次遇到 Win32 0。只修“退出线程竞态”不足。
对当前大厅 PID 36764，每次清空 LastError 再调用原生 GetThreadDesktop：8 个
线程返回 Default，41 个仍在运行的线程返回空句柄且错误码 0。证据文件
`.tmp/desktop-thread-race/reset-error-probe.json`。因此不能把错误 0 等同于退出，
也不能据此声称仍存活的线程必有致命权限错误。

最终修改：每次查询前清空原生错误码，避免无错误的空句柄携带上一次 API 的
错误；错误 0 延后处理。同一进程已有明确桌面信息时，不被空句柄线程阻断；
完全没有可确认桌面时仍报错，不猜测 Default。真实权限错误、桌面名称查询
错误及多个私有桌面的拒绝逻辑保留。补充两项用例，第一版上 3 failed、5 passed；
最终相关测试 180 passed、78 subtests passed。独立只读复查确认生成器完整消费
及 owns_process 短路不会将全为空句柄误判为可接管。

实际最新大厅 PID 36764 再次 100 次真实 bind 全部成功且仍存活，数据
`.tmp/desktop-thread-race/live-worker-bind-after.json`。真实插件串行运行结果：
聊天连续两次确认收起，冒险入口连续两帧确认首页，均返回 True；日志
`.tmp/desktop-thread-race/live-plugins-configured-budget.log`。聊天状态判断的
独立修复见 `2026-11-03-chat-child-visibility.md`。没有执行完整八行工作流、
实际战斗进房或战后返回，因此不将局部链成功写成完整工作流验收。

最终完整后台回归：3758 passed、1085 subtests passed、167 failed，进程退出码
1；失败标识与修前基线完全相同，没有新增或消失。日志
`.tmp/test-logs/desktop-live-worker-project-final.log`，逐项比较结果
`.tmp/desktop-thread-race/final-comparison.json`。日志仍含原生访问冲突诊断，
本次进程最终正常返回测试失败码 1，不代表既有原生崩溃已修复。
