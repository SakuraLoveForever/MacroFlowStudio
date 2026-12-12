# 战斗端断线检测

通过根目录 `run.bat` 启动 Macro，在「插件 → 战斗端断线检测」管理开关。
首次运行默认开启，已保存的开关选择会在下次启动恢复。取消勾选或退出 Macro 后停止检测。
功能独立于脚本播放，启用后空闲、暂停和托盘运行时都会检查。

## 4399 大厅 FlashPlayer 崩溃

微端的本机 DevTools 接口可用时，Macro 校验连接是否归属 4399 微端，再读取大厅
`LobbyCrashCallBack` 设置的 `airNotLoad` 状态。启用断线插件且空闲时，确认崩溃后
调用原「重新登陆」按钮使用的 `wdapp.backToLogin()`。同一次崩溃只调用一次。

工作流中的「冒险自动进房」在等待 AIR 大厅时也读取对应安装目录的微端状态。
确认 Flash 崩溃后直接请求从第 1 行重跑。缺少明确崩溃证据时，按冒险设置继续等待大厅。

## 战斗端 TCP 检测

按照用户提供的检测仪的静态分析结果实现：

- 每 5 秒检查一次 `SSJJ_BattleClient_Unity.exe`，进程名不区分大小写。
- 战斗进程启动满 60 秒后开始检查连接。
- 读取目标进程的 TCP 连接，排除远端地址 `127.0.0.1`、远端端口 `80`。
- 观察到至少一条远端 `ESTABLISHED` 连接后，当前没有任何远端 `ESTABLISHED` 连接时记为一次异常。
- 若采样从未观察到连接，宽限期后仍需先确认没有有效的 `ESTABLISHED`。此时可用与当前进程启动参数一致的 Unity 日志，
  确认最近一次登录收到初始化数据，随后在地图加载中收到 TCP EOF。同安装目录有另一战斗进程、EOF 后重新连通，
  或日志无法归属时，均不计异常。
  每次重新读取证据。日志显示新的连接时，前一次连接的异常计数清零。
- **连续 3 次异常（约 15 秒）才强制结束该战斗进程**；中途任一次恢复正常、
  战斗端重启或退出，连续计数清零。单次抖动（加载、切图、服务器瞬断）不再误杀。
- 检测对象始终是战斗端进程本身，不改为检查启动器或其它游戏端进程。
- 不结束其子进程，不启动游戏，不执行重连脚本；后续行为由游戏决定。
- 连接读取失败不会视为断线；权限不足时记录错误，进程已退出时跳过。
- 结束进程前使用 psutil 的进程身份校验，避免 PID 被复用后误杀其他程序。

「创建并加入房间」等待战斗时也检查同一类加载 EOF。确认属于本次开局或匹配，且三次间隔采样均未恢复，
才结束已断线的战斗端并确认退出。普通房间还要等原房间的释放确认，才会创建下一局。

## 开源复用调研

大厅崩溃检测复用 psutil 校验连接归属，并使用 [websocket-client 1.9.2](https://github.com/websocket-client/websocket-client)
连接客户端自带的本机接口。选择纯 Python 同步客户端，便于沿用监控线程和超时控制。
[websockets](https://github.com/python-websockets/websockets) 也提供同步接口。
[chrome-devtools-mcp](https://github.com/ChromeDevTools/chrome-devtools-mcp) 需要额外运行时和服务。

核验日期：2026-10-10。范围限定为 Windows/Python 进程连接监控；离线运行，
沿用项目依赖，不要求抓包、驱动或额外软件。

| 候选 | Star / 核验状态 | 维护与发布 | 许可证 | 可复用能力 / 接入成本 | 取舍与风险 |
|---|---|---|---|---|---|
| [psutil](https://github.com/giampaolo/psutil) | 页面约 11.3k | 最近实质维护和最新发布日期未核实 | [BSD-3-Clause](https://github.com/giampaolo/psutil/blob/master/LICENSE) | 已有依赖 7.2.2；进程枚举、创建时间、TCP 状态及终止；低 | 采用；读取受系统权限限制，失败只记日志 |
| [pywin32](https://github.com/mhammond/pywin32) | 页面约 5.6k | 最近实质维护和最新发布日期未核实 | [仓库说明为多种许可证](https://github.com/mhammond/pywin32#licenses)，逐组件授权未核实 | 已有依赖；提供 Windows 进程接口；中 | 不增加此方向实现；完整 TCP/PID 监控封装能力未核实，psutil 已满足需求 |
| [Scapy](https://github.com/secdev/scapy) | 未核实 | 最近实质维护和最新发布日期未核实 | [GPL-2.0](https://github.com/secdev/scapy/blob/master/LICENSE) | [Python 抓包与协议分析](https://github.com/secdev/scapy/blob/master/README.md)；高 | 不采用；抓包不能直接替代进程连接状态查询，也无需引入其分发授权义务 |

GitHub API 本次返回 403 rate limit exceeded，页面未提供可靠的最新提交/发布日期，
因此未把近期维护、归档状态或精确 Star 数写成已核实事实。
所选方案复用已安装的 psutil API，不复制上述项目源码，不新增包；其 BSD 分发声明仍需保留。
Windows 适配依据：[psutil Windows 后端](https://github.com/giampaolo/psutil/blob/master/psutil/_pswindows.py)。

## 后台验证

使用 `run.bat` 相同的 Python 3.13 与 `.deps;src` 导入路径运行：

```powershell
$env:PYTHONPATH="$PWD\.deps;$PWD\src"
& C:\Python313\python.exe tests/run_headless.py tests.test_disconnect_monitor tests.test_adventure_battle_exit
```

测试替换进程读取与结束接口，覆盖宽限边界、连接筛选、混合状态、读取失败、
进程消失、宽限期内的 TCP EOF、共享日志归属、连续异常计数（第三次结束、重新连接清零）、
启停及窗口销毁回调。测试不创建窗口、不终止真实进程。
