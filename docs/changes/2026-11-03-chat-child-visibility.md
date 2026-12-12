# 收起聊天依据真实子窗状态确认

按用户要求用后台命令对真实大厅执行插件，发现聊天点击后仍超时。只读窗口
元数据证明：游戏最大化外壳为 1920×1080，大厅内容子窗为 1024×650，实际
聊天 AirAloneChat.exe 的 AIR 子窗为 361×650。聊天收起后外壳宽度不变，旧的
“外壳宽度减内容宽度”启发式永远判断展开；先前仅按宽度模拟的测试没覆盖
这种真实最大化结构。

删除宽度推断：先确认绑定的 SSJJ_MainWnd 与当前内容帧仍有效，再枚举其子窗，
用游戏安装目录下 chat/AirAloneChat.exe 的完整路径及 AIR 类名唯一识别聊天窗，
读取其自己的 WS_VISIBLE 样式。父窗最小化或隐藏不等于用户收起聊天；找不到
或多个匹配、原生读取失败均返回未知。仍需连续两次确认收起，切换点击仍只发
一次，不激活窗口、不移动鼠标、不关闭进程。

新回归用例在旧实现下 6 failed、1 passed，覆盖最大化隐藏、窄外壳展开、父窗
隐藏/最小化、缺失/多个及另一安装路径。旧的两项宽度断言改为真实状态断言及
绑定校验，没有保留宽度回退。最终相关 180 passed、78 subtests passed；日志
`.tmp/test-logs/chat-child-before.log`、`.tmp/test-logs/desktop-live-worker-focused.log`。
独立只读复查未发现实质问题。

真实串行插件执行：聊天确认收起，冒险入口确认首页，两个插件返回 True。
记录 `.tmp/desktop-thread-race/live-plugins-configured-budget.log`。前一次冒险
入口仅等待 20 秒时未确认；按配置的 50 秒预算再次核对时已在首页。不把这次
局部链验证当作完整八行工作流或进房/战后返回验收。没有启动应用界面、执行
computer use、构建、打包或推送；当前运行中的 Python 程序需重启才能加载修改。

最终完整后台回归 3758 passed、1085 subtests passed；仍有与修前基线相同的
167 项失败，无新增失败，真实退出码 1。日志仍含原生访问冲突诊断，未据此
宣称全量通过或既有原生崩溃已解决。结果文件
`.tmp/test-logs/desktop-live-worker-project-final.log`、
`.tmp/desktop-thread-race/final-comparison.json`。
