# 节点脚本编写路径性能基线（2026-12-03）

## 结论

只测量，未修改产品、正式测试或 UI。当前工作树存在既有未提交改动；本报告不是 HEAD-only 性能，也不是优化前后收益证明。
三个独立 Python 进程测量同一份五动作脚本；确认动作编辑有三次完整解析，第三次发生于已得到验证结果后的 synchronize_source。
最小候选是单操作内复用已验证结果；本阶段没有实现它。跨操作缓存、mtime-only 缓存和跳过资源内容校验均不推荐。

## 范围、环境与采样

- Git HEAD：`bfe68af25bb46383cb3169d699b180cd4bec6072`；实际工作树身份见 `.tmp/node-authoring-performance-20261203/run-a/protected-before.json`。
- Python：`3.13.2 (tags/v3.13.2:4f8bb39, Feb  4 2025, 15:23:48) [MSC v.1942 64 bit (AMD64)]`；解释器 `C:\Python313\python.exe`。
- 系统：Windows-11-10.0.26300-SP0；CPU：Intel64 Family 6 Model 154 Stepping 3, GenuineIntel；逻辑核 20。
- 每进程、每地图、每操作 2 次预热 + 30 次计时；三进程共 1,080 次计时、72 次预热。36 次 cProfile 另跑，不混入计时统计。
- wall 使用 perf_counter_ns，CPU 使用 process_time_ns。报告中位数、nearest-rank p90、完整范围及原始样本。
- CPU 是进程 CPU，Windows 短样本可显示 0 或 15.625 ms 等量化值；同时给出全部样本 CPU 均值，勿将单样本 0 解读为无 CPU 工作。
- RSS 是操作前后进程驻留集；peak_wset 是进程终身高水位，不是该操作独立峰值。后台其他进程、GC、文件缓存和安全软件未隔离；不同进程中位数的波动全部保留。
- 首次解析已导入服务并枚举、读取节点资源，不代表进程冷启动或冷磁盘；本阶段不测应用启动。

## 真实工作负载

原文取自 `docs/node-script-authoring.md` 第一段 Python：寻路、自瞄、红门射击、再寻路、Boss 加成。只替换地图编号；没有合成大脚本或恢复旧脚本。
地图从有绑定路网、实际 mesh/geometry、至少四节点的集合中，选择指南地图、资源字节数中位地图、最大地图。三张图均无已保存源槽覆盖。

| 地图 | 选择 | 节点/边 | graph 字节 | mesh 字节 | geometry 字节 |
|---|---|---:|---:|---:|---:|
| 100001 工业区01 | 指南 | 11/10 | 5823 | 463260 | 1123 |
| 100009 工业区09 | 资源中位 | 8/5 | 5238 | 755908 | 1122 |
| 103002 泰坦试验场 | 资源最大 | 67/66 | 16581 | 4937900 | 1125 |

## 完整服务操作耗时

- parse_source：完整 AST、compile、计划解析、节点/资源验证、动作 span。
- open_session_with_action_spans：实际 ScriptSession.load + source_actions；包含读脚本与两次计划解析。
- replace_source_action：已打开并持有有效 span 的会话，修改 Boss 超时 600→601 秒；计时包含源码改写、后续动作一致性和同步。会话打开不计入此项。
- save_dirty_action_source：实际 session.save，包含验证、真实原子替换、磁盘重载与 saved 状态更新；准备/编辑不计入此项。所有写入仅在本任务 .tmp 文档副本。

| 地图 | 操作 | wall 中位 / p90 / 范围 ms | A/B/C 中位 ms | CPU 均值 ms | RSS delta 中位 / 最大 KiB |
|---|---|---|---|---:|---:|
| 100001 | `parse_source` | 8.11 / 9.46 / 6.36–14.23 | 7.27/8.44/7.78 | 7.81 | 0 / 64 |
| 100001 | `open_session_with_action_spans` | 17.55 / 20.54 / 13.34–28.53 | 15.34/17.94/17.89 | 17.36 | 0 / 64 |
| 100001 | `replace_source_action` | 67.93 / 92.38 / 20.16–128.80 | 34.34/86.39/74.53 | 43.75 | 0 / 64 |
| 100001 | `save_dirty_action_source` | 45.91 / 60.43 / 37.84–122.65 | 43.35/48.16/44.69 | 46.01 | 0 / 0 |
| 100009 | `parse_source` | 14.55 / 17.74 / 12.23–46.05 | 13.66/15.61/14.84 | 14.58 | 0 / 64 |
| 100009 | `open_session_with_action_spans` | 30.34 / 36.41 / 24.28–43.31 | 32.57/33.30/26.12 | 29.69 | 0 / 0 |
| 100009 | `replace_source_action` | 40.51 / 48.27 / 33.70–63.74 | 41.76/41.99/37.56 | 40.28 | 0 / 0 |
| 100009 | `save_dirty_action_source` | 43.60 / 53.83 / 36.66–122.23 | 41.86/42.19/50.99 | 44.44 | 0 / 1876 |
| 103002 | `parse_source` | 18.31 / 21.22 / 15.74–41.52 | 18.64/16.98/18.91 | 18.58 | 0 / 64 |
| 103002 | `open_session_with_action_spans` | 35.62 / 42.07 / 32.19–55.42 | 34.88/36.54/35.31 | 33.85 | 0 / 0 |
| 103002 | `replace_source_action` | 53.22 / 100.10 / 45.36–136.18 | 53.71/49.49/90.25 | 55.73 | 0 / 64 |
| 103002 | `save_dirty_action_source` | 62.05 / 91.83 / 50.84–186.99 | 60.75/62.47/55.68 | 57.99 | 0 / 0 |

## 热点证据与取舍

profile 是单独一次带探针操作，绝对时间受探针影响；cum 时间存在嵌套，不相加，也不直接等同可节省耗时。

| 地图 | 编辑 profile 总中位 ms | 完整解析次数 | graph 次数 | spec 次数 | SHA 文件次数 | 同步解析 cum 中位 ms |
|---|---:|---:|---:|---:|---:|---:|
| 100001 | 62.02 | 3 | 3 | 12 | 6 | 19.80 |
| 100009 | 45.04 | 3 | 3 | 12 | 6 | 15.20 |
| 103002 | 77.48 | 3 | 3 | 12 | 6 | 24.49 |

1. **可验证的窄候选**：`_replace_action` 已返回最终 validated tuple，而公共 `replace_action` 丢弃它；会话随后重新完整解析。可研究只在该次操作中复用，保留 main(ctx) 无 validated 分支的编译/同步、过期 span 拒绝、其他动作一致性、真实资源变化检查。预期只是毫秒级收益；尚未 A/B 实测，不能宣称已加速。
2. **次级候选，不先做**：每 graph load 读取同一资源索引四次。标准库 JSON/I/O 已覆盖需求；若后续处理，限单次调用内一致 spec，仍校验 mesh/geometry 内容。不要用跨操作缓存隐藏资源变更。
3. **NoGo**：不因本数据迁移 Rust/框架、引入行为树库、安装基准框架、减工作、加固定等待或装饰动画；没有证据证明存在秒级卡顿。

## 输出正确性与保护

- 每计时操作之后做断言；解析五动作、红门完成类型与目标 +80Z、站位 #2、Boss 站位 #4、动作参数验证、未编辑动作相等。
- 编辑后重新解析与会话动作完全相等；保存后真实 load_script(strict=True) 与会话动作相等，源码仍为紧凑 Boss战 语法，dirty 正确清零。
- 三轮均比较 2085 份既有受保护文件和 10 份选中资源 SHA-256；全部相等。未回退或暂存任何既有 dirty。
- 第一次 pilot 1 ERROR：诊断脚手架误以为导航动作 waypoints 已展开；实际它保留节点解析形式。改用 numbered_route_slot 的真实节点验证期望后，pilot2、A、B、C 均 1 test / OK。原失败日志保留，没有修改产品消除该错误。

## 开源与官方能力

- 采用 Python 已有 [perf_counter/process_time](https://docs.python.org/3.13/library/time.html) 与 [cProfile](https://docs.python.org/3.13/library/profile.html)，PSF 许可，不新增依赖。
- [psf/pyperf](https://github.com/psf/pyperf)，MIT，查询时 966 stars、未归档；release 2.11.0 / 2026-11-08、实质 system tune 修复 2026-11-24。仅参考独立进程、预热、保留波动的方法，未安装，未声称完成 pyperf 显著性检验。
- 复用已有 [psutil](https://github.com/giampaolo/psutil)，BSD-3-Clause，查询时 11,340 stars、未归档；最近 push 2026-12-01 为 CI，最近实质代码日期/官方 release 本轮未核实。只读取本进程 RSS/峰值，不采集游戏或发送输入。
- CPython 仓库查询时 78,563 stars、未归档，实质 I/O 修复 d9d8cb4 / 2026-12-02；不为了本微基准自行替换运行时。以上仓库元信息来自协调者本轮实时调研，非性能因果证据。

## 命令与证据

```powershell
$env:PYTHONPATH="$PWD/.tmp/node-authoring-performance-20261203;$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
$env:PYTHONIOENCODING='utf-8'
$env:NODE_PERF_REPETITIONS='30'
& C:/Python313/python.exe tests/run_headless.py measure_node_authoring
& C:/Python313/python.exe tests/run_headless.py summarize_baseline
```

- 日志：`.tmp/test-logs/node-authoring-performance-{pilot,pilot2,baseline-a,baseline-b,baseline-c,summary}.log`。
- 原始样本、profile、保护与资源清单：`.tmp/node-authoring-performance-20261203/run-{a,b,c}/`。
- 汇总：`.tmp/node-authoring-performance-20261203/combined-summary.json`。
- 冻结 SHA：同目录 `baseline-manifest.json`。

## 未验证

没有 UI、事件循环、可见/离屏窗口、真实输入、游戏、冷启动、帧率或实战通关验证。本阶段没有优化后候选、全量重跑或性能收益。当前全仓已知失败状态不受本报告改变；后台服务数据不等于运行时视觉验收。
