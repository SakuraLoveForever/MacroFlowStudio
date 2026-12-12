# 藏品大全后台性能修复（2026-11-29）

## 定位结果

本轮只修复藏品面板卡顿，不包含加成别名、脚本语法或详情展示。

使用当前资源的 2217 个藏品、100 个目录离线复现，不连接游戏、不发送合成或激活请求。

1. 面板每 500 ms 在 Qt 主线程调用 `CollectionVouchersService.snapshot()`。
   旧实现为每个目录重新扫描全部藏品并逐级检查祖先。15 次快照的性能剖析中，
   `select()` 占累计时间约 98%，产生 359 万次祖先归属检查。
2. 首次刷新用当前 Py3AMF 0.9.1 解码完整 GameData。原始离线解析约 60.76 秒，
   同进程后台 20 ms 心跳的最大间隔约 453.96 ms。放在线程中仍会争用 Python GIL。

已有 `update_history()` 会跳过内容未变化的表格。本次没有重复封装该逻辑，
也没有调大轮询间隔或改变窗口布局、样式。

## 最小修复

- `CollectionCatalog` 按原生排序建立目录及其祖先的静态成员索引。
  `select()` 保留分类过滤、无效目录检查、原有顺序及独立返回列表。
  索引随 catalog 实例创建，不缓存账号、激活状态、库存或操作台账。
- 快照在没有待隔离材料组时跳过材料依赖图；存在未确认操作时保留原有隔离计算。
- 继续使用既有资源文件名 MD5 校验、内容 SHA-256 和 Py3AMF 解码器，不增加依赖。
  首次解码使用项目已有的 stdlib `multiprocessing` spawn + Pipe 模式。
  子进程只接收资源路径、摘要、派生文件路径及结果管道，不接收游戏连接或库存。
- 派生 JSON 只保存当前需要的六表和 `source`。文件名
  `collection-catalog-v1-<key>.json` 明确格式版本；key 绑定有序源路径和已验证 SHA-256。
  热加载仍校验当前资源及派生来源，不再重复 AMF 解码。
  当前清单或内容变化会选择新 key；损坏资源、错误来源、解码错误直接报告，不使用旧配置。
- 派生结果先写临时文件，验证后原子发布。停止时父线程以 20 ms 间隔检查事件，
  终止并 join 解码子进程、关闭管道并删除未发布临时文件。
  热缓存读取后及客户端最终发布前也检查停止事件。
  原有登录和连接上下文复核仍在发布 catalog 前执行。

## 快照测量

同机、同一真实资源、三个范围分别预热一次后测 10 次，中位数；不含 profiler 开销：

| 范围 | 修复前 | 修复后 |
| --- | ---: | ---: |
| 全部 | 64.56 ms | 1.08 ms |
| 工业目录 | 58.99 ms | 0.83 ms |
| 叶目录 | 51.67 ms | 0.78 ms |

三个范围的完整快照 JSON 与基线逐字段一致，包括目录、范围、计数、日志和状态。
这些结果证明离线快照计算的改善，不代表运行中游戏或可见界面的端到端验收。

## 真实资源冷／热加载

使用当前两份 GameData 缓存文件，将本轮派生缓存隔离至任务诊断目录。
真实 AMF 六表直接 JSON 序列化成功：

| 测量 | 原实现 | 修复后冷加载 | 修复后热加载 |
| --- | ---: | ---: | ---: |
| 总耗时 | 60.76 s | 52.01 s | 0.165 s |
| 宿主 20 ms 心跳最大间隔 | 453.96 ms | 84.89 ms | 73.57 ms |
| 宿主 CPU 时间 | 未测 | 0.719 s | 0.172 s |
| 宿主采样峰值工作集 | 未测 | 50.75 MiB | 53.55 MiB |

冷加载仍需完成全量 AMF 解码，主要改善是将该 CPU 和内存开销移出宿主；
不是将首次等待时间降至毫秒。热加载不再解码完整资源。
两种加载结果的藏品、目录与分类全部等价，测量结束无残留子进程。
原始记录位于 `.tmp/collection-lag-20261128/after-resource.json`。

## 回归与后台检查

先观察失败回归，再实施修复：

- 重复选择子目录访问了 40 次无关全表成员，修复后为 0。
- 无未确认材料组仍调用依赖遍历，修复后跳过。
- 热加载仍进行 AMF 解码，修复后读取已验证六表派生缓存。
- 缓存读取或资源加载期间停止后仍返回／发布 catalog，修复后中断。

增加祖先与深层目录、空目录、分类与顺序、返回列表隔离、新 catalog 隔离、
账号切换、激活集合和待确认操作变化、源摘要更新／损坏、派生来源错误、
子进程取消回收和解码失败的回归。资源测试使用真实 Py3AMF 编解码 fixture，
没有用 `default=str` 改写不支持的字段类型。

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
& C:/Python313/python.exe tests/run_headless.py tests.test_collection_catalog tests.test_collection_client tests.test_collection_service tests.test_collection_resources tests.test_collection_requests tests.test_collection_ui_binding tests.test_collection_vouchers_ui
& C:/Python313/python.exe tools/dev_check.py related tests.test_collection_catalog tests.test_collection_client tests.test_collection_service tests.test_collection_resources tests.test_collection_requests tests.test_collection_ui_binding tests.test_collection_vouchers_ui
```

关联测试运行 105 项，通过，1 组界面构造检查按 headless 规则跳过。
`dev_check.py related` 的导入契约、130 项后台测试（1 组跳过）和源码编译检查退出码均为 0。
日志位于 `.tmp/test-logs/collection-lag-related.log` 及
`.tmp/test-logs/dev-check-related-1795881868623302600*.log`。
初始失败证据保留在同目录 `collection-lag-red*.log`，没有将其计作通过。

本轮没有启动 GUI、截屏、发送真实游戏写请求或构建 EXE。源码仍通过 `run.bat` 使用。

## 最终验收与全量检查

独立 reviewer 对上述七个实现／测试文件及本文档给出 **PASS（仅限本轮修复范围）**。
独立执行的关联测试、导入契约和编译均通过；再次对真实资源的全部目录与分类组合
逐项比较旧选择算法，结果相同。异常进程与启动失败的额外诊断确认错误能向上传播，
没有残留临时缓存或子进程。未将这些结果扩称为可见界面或全项目验收。

协调者执行 `C:/Python313/python.exe tests/run_headless.py`：
8747 项，耗时 484.759 秒，**70 failures、151 errors、278 skipped**，
另记录 9 次 headless 进程边界拦截，退出码 1。
完整日志为 `.tmp/test-logs/collection-lag-full.log`。
失败标题没有藏品测试，reviewer 检查的失败栈未涉及本轮候选；
抽查包括其它组件的缺失依赖、fixture 字段与资产引用问题。
没有逐项证明所有失败均为历史问题，**全量测试未通过**，本轮不扩展修改这些组件。

已把本轮真实资源验证产生的六表派生缓存原样预热到默认资源缓存目录，
复制前后 SHA-256 一致，没有修改账号、库存或操作台账。
默认路径再次热加载耗时 0.0904 秒，返回 2217 个藏品、100 个目录。
后续源资源更新仍会根据新摘要重新解析，首次冷加载仍有后台等待时间。
