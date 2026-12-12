# 藏品大全单行实时日志实施记录

## 验收约定

- 沿原生目录完整父链显示分类、藏品、合成 / 激活结果；省略「全部」。
- 成功只由已确认回调记录。明确拒绝显示失败和返回码；超时、验证、停止保持未确认，不改变事务与材料规则。
- 应用服务持有最近 500 条会话日志和递增序号，快照独立复制，不写账本。
- 已批准第三页单行蓝图：`.tmp/collection-runtime-20261128/blueprint.png`。保留两个既有页签及底部动作。
- 只读 `QPlainTextEdit`，NoWrap、水平滚动，500 ms 增量追加，无重复，向上阅读不强制跳底；重开复用服务日志。
- 仅本地 fixture / 协议模拟 / 后台测试；不登录或启动游戏、不发实机请求，不创建 QApplication 或实际控件。

## 实施顺序

1. 新增服务与目录 RED：缺少日志和目录路径 API，27 tests / errors=8，exit 1。
2. 复用标准库 `deque(maxlen=500)`、现有确认回调和原生日志回调，生成路径与单行文本；27 tests OK。
3. UI RED：缺少日志输出工厂和增量绑定，10 tests / errors=6，exit 1。按蓝图复用现有 Qt 控件，无新依赖。
4. 补充连接切换路径保留、明确拒绝失败语义的 RED：18 tests / failures=2，exit 1。服务仅缓存待确认操作的会话路径，完成后释放，账本不变。
5. 联合后台回归、fixture replay、编译检查；交还协调者独立验收，不由实现者作独立验收结论。

## 复用依据

Qt 官方现有能力：[`QPlainTextEdit`](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QPlainTextEdit.html) 的 `appendPlainText`、`NoWrap`、`maximumBlockCount`。选择项目已有 PySide6 和标准库，不添加日志模型、依赖或协议重构。

## 运行命令

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:PYTHONIOENCODING='utf-8'
& C:/Python313/python.exe tests/run_headless.py tests.test_collection_service tests.test_collection_catalog tests.test_collection_client tests.test_collection_ui_binding tests.test_collection_vouchers_ui tests.test_collection_voucher_preview tests.test_collection_voucher_planner
& C:/Python313/python.exe .tmp/collection-runtime-20261128/collection-replay.py
& C:/Python313/python.exe -m py_compile src/macroflow/services/collection_vouchers.py src/macroflow/execution/collection_catalog.py src/macroflow/ui/qt/collection_vouchers_dialog.py
```

后台日志：`.tmp/test-logs/collection-runtime-log-*.log`。界面渲染、游戏实际回包和账号实机状态不作为本次已执行验收。


## 第一轮独立复查返工

- 原诊断 `.tmp/collection-runtime-review/test_review_edges.py` 保留不变。两组独立材料操作超时后同时收到明确拒绝，RED 输出 `REJECTIONS=2; PENDING=0; FAILURE_LINES=1`，exit 1。
- 项目新增服务回归和 client 事件回归先失败：2 tests / failures=2，exit 1。另补立即拒绝只记一条和重复刷新不重记检查。
- 根因是服务只消费可被连续覆盖的 `last_rejection`。复用既有 `on_confirm` 模式新增最小 `on_reject`：每笔意图解除后发独立结果副本，服务逐笔记录路径、名称、数量、失败码，不增加成功计数。既有 `last_rejection` / `rejection_seq`、wire、账本和材料组语义保持不变。
- 隔离 `LOCALAPPDATA=.tmp/collection-runtime-20261128/rework-localappdata`，联合原诊断及项目相关测试：90 tests / `OK (skipped=1)`，exit 0；输出 `REJECTIONS=2; PENDING=0; FAILURE_LINES=2`。无需创建任何 QApplication 或实际控件。
- 证据：`.tmp/test-logs/collection-runtime-log-rework-review-red.log`、`collection-runtime-log-rework-project-red.log`、`collection-runtime-log-rework-green.log`。


## 第二轮独立复查返工

- 原并发诊断 `.tmp/collection-runtime-review-r2/test_review_concurrency.py` 保留不变。原样 RED：2 tests，其中日志序号压力通过，拒绝回调发布窗口失败，exit 1；失败行只有名称，没有原分类。
- 新项目回归先复现确认 / 拒绝发布窗口：2 tests / failures=2，未发送取消清理原本通过。中间仅按 `attempted` 保留引用的方案在 validate 后、实际 post 前的 `SendContextChanged` 回归中失败（1 test / failures=1）；该中间方案已移除。
- 实际重建服务、恢复 `attempted=True / unknown=False / ack=None` 意图后首刷即可确认的同一窗口另行 RED：1 test / failures=1。仅 publication ID 保留既有缓存仍不足，故该中间标记方案也已移除。
- 最终复用现有 callback 结果副本，在解除意图前附加当时解析的 `directory_path`，服务优先使用事件路径。该字段不进入原操作、`last_rejection` 或持久账本。待确认路径缓存继续按 pending 清理，无 publication 集合或 operation 引用长期保留。
- 事件路径契约另行 RED：2 tests / errors=2（缺少 `directory_path`），实现后通过。客户端回归同时断言事件含路径、账本快照和 `last_rejection` 不含该字段。
- 最终联合两份原诊断及相关项目测试：96 tests / `OK (skipped=1)`，exit 0。包括确认、拒绝、恢复首刷三个发布窗口，重复刷新不重复、多笔失败不漏记，以及 validate 前 / 后两种未发送取消清理。
- 20 轮并发和确定性调度压力：120 tests / `OK`，exit 0。每轮 1200 条并发日志保留 500 条唯一序号；每轮两笔拒绝恰有两条结果；发送前取消不保留路径缓存。
- 全部使用隔离 `LOCALAPPDATA=.tmp/collection-runtime-20261128/rework-r2-localappdata` 和纯本地 fixture，不启动界面、QApplication 或游戏，不发送实机请求。
- 证据日志：`.tmp/test-logs/collection-runtime-log-rework-r2-{review-red,project-red,postvalidate-red,restored-red,eventpath-red,green,stress}.log`。


## 最终空路径分支核对

- 已缓存原生路径、随后目录失效的可信拒绝事件会携带空 `directory_path`。定向 RED：1 test / failures=1，旧分支用空事件路径覆盖已知分类。
- 最小修正：仅优先非空事件路径，然后使用既有会话路径缓存，最后解析当前目录；不增加生命周期机制或账本字段。
- 新增单项回归断言完整分类、名称、数量、返回码、单条失败、零成功计数及结果消费后释放缓存。最终两份 reviewer 诊断和同范围联合回归：97 tests / `OK (skipped=1)`，exit 0。
- 证据：`.tmp/test-logs/collection-runtime-log-empty-path-red.log`、`collection-runtime-log-final-green.log`。

## 第三轮独立复查后：用户追加一轮验收前的根因返工

### 根因与本轮边界

- 保留前轮记录。第三轮原诊断揭示前述「结果生成时解析目录，再由服务补空路径」方案仍依赖两个可被并发清空的状态：目录在 `_result_event` 前失效，服务标签在 `_discard_operation` 后因停止清空，最终失败行丢失分类。
- 原样运行 `.tmp/collection-runtime-review-r3/test_review_publication_order.py`：`Ran 1 test`、`FAILED (failures=1)`，exit 1，输出 `EVENT_PATH=''` 和 `合成失败：藏品1 ×1；返回码 -3；该笔未计成功`。日志：`.tmp/test-logs/collection-log-concurrency-implement-baseline.log`。
- 本轮只修改目录正规化、客户端结果上下文、相关三份测试及本说明和使用文档。服务最终保持本轮 baseline 内容；UI、选服、server、既有独立诊断及无关 dirty 保留原样。不提交，由协调者执行唯一追加独立验收。

### 最小根因实现

- 已完成的上游复用检索参考 Python 官方 `logging.handlers.QueueHandler.prepare` 的交付前复制上下文思路；实际沿用现有 `copy.deepcopy`、`dict`、`condition`，不接入 logging 框架或安装依赖。
- `CollectionCatalog` 为正规化后的 favorite 行附加 derived `directory_path`。新操作从已规划行取得路径，不在 `_execute` 重查易失的 `self.catalog`。
- 客户端以 `_operation_paths[id]` 保存会话上下文。新 operation 与路径在同一 `condition` 短临界区发布；旧 ACK 触发的 `_save` 在同一锁下读取 pending ID、原位清理已解除路径，外部持久化回调留在锁外，不以重建字典覆盖并发新记录。
- 恢复的 pending 在 refresh 发布已核对 candidate 的同一锁区、reconcile 之前补齐路径；先核对 `account_uid`，`setdefault` 保留已知原路径。invalidate 不释放仍 pending 的上下文。
- `_result_event` 只复制操作和已绑定路径；事件复制发生在 discard 之前。终态 discard 与未实际 post 的取消通过 `_save` 释放不再 pending 的路径。路径不进入 operation、`last_rejection` 或持久账本；ACK、成功计数、材料组与 server pending detach 规则不变。

### TDD 与实际结果

- 新增 7 项项目回归先 RED：`Ran 7 tests`、`FAILED (failures=12, errors=6)`，exit 1。12 个失败来自确认 / 拒绝、同会话 / 恢复首刷、停止前后次序的捕获窗口子场景；其余报错指出尚无路径上下文。日志：`collection-log-concurrency-project-red.log`。
- 首次实现后运行 8 项检查，7 通过、1 error：恢复账号测试采用默认库存，恰好已满足旧意图的成功条件，refresh 正常解除意图后测试又访问 `None`。调整该 fixture 为明确仍保有原材料的 `stock={(3,950):5}`，保留原断言。未改成功判定，也未放宽测试。随后 8 tests `OK`、exit 0。
- 12 个捕获前失效子场景覆盖可信拒绝和 `ack=None / unknown=False` 的已知库存成功；恢复场景从新服务的空标签缓存开始，通过真实 refresh 的 candidate 发布区补路径。每个场景验证停止 / 失效次序、完整单行结果、零重复刷新、正确计数和终态缓存释放。
- 其余检查覆盖：规划行独立于当前目录；只为同账号恢复路径、不覆盖旧路径；多个独立 pending 及拒绝事件副本；账本和 last_rejection 无路径字段；validate 前后各 30 次未 post 取消；旧 ACK 与新 operation/path 发布的定向线程交错。4 个线程共写 1200 条日志，最终 500 条唯一递增序号。
- 最终联合回归：`Ran 152 tests in 3.278s`、`OK (skipped=1)`，exit 0。输出 `REJECTIONS=2; PENDING=0; FAILURE_LINES=2`、`CONCURRENT_LOGS=1200; RETAINED=500; UNIQUE=500`、`EVENT_PATH='工业区 / 专家'`。日志：`collection-log-concurrency-integrated-final.log`。
- 最终代码 30 轮重复压力：`Ran 330 tests in 15.450s`、`OK`，exit 0。每轮包含新增项目回归及三份未修改原诊断；其中取消测试各自重复 30 次。日志：`collection-log-concurrency-stress-final.log`。
- 6 个相关 Python 文件 `py_compile` 无输出错误，exit 0。日志：`collection-log-concurrency-compile.log`。未构建 EXE、未启动 BAT / 软件 / 游戏、未登录、未发实机请求、未创建 QApplication 或操作界面。

### 精确命令

以下命令均在仓库根目录执行，日志位于 `.tmp/test-logs/`：

```powershell
$env:LOCALAPPDATA=(Join-Path $PWD '.tmp/collection-log-concurrency-20261128/implement-localappdata')
$env:PYTHONPATH='.tmp/collection-runtime-review;.tmp/collection-runtime-review-r2;.tmp/collection-runtime-review-r3;.tmp/dev-deps;.deps;src;.'
# Baseline（exit 1）
& C:/Python313/python.exe tests/run_headless.py test_review_publication_order.ReviewPublicationOrder
# 项目 RED（exit 1）
& C:/Python313/python.exe tests/run_headless.py tests.test_collection_service.CollectionOperationSnapshotTests tests.test_collection_client.CollectionOperationPathTests
# 项目 GREEN + 原诊断（exit 0）
& C:/Python313/python.exe tests/run_headless.py tests.test_collection_service.CollectionOperationSnapshotTests tests.test_collection_client.CollectionOperationPathTests test_review_publication_order.ReviewPublicationOrder
# 最终联合回归（exit 0）
& C:/Python313/python.exe tests/run_headless.py tests.test_collection_service tests.test_collection_client tests.test_collection_catalog tests.test_collection_ui_binding tests.test_collection_vouchers_ui tests.test_collection_voucher_preview tests.test_collection_voucher_planner tests.test_game_server test_review_edges.ReviewEdges test_review_concurrency.ReviewConcurrency test_review_publication_order.ReviewPublicationOrder
# 最终压力（exit 0）
$checks=@('tests.test_collection_service.CollectionOperationSnapshotTests','tests.test_collection_client.CollectionOperationPathTests','test_review_edges.ReviewEdges','test_review_concurrency.ReviewConcurrency','test_review_publication_order.ReviewPublicationOrder')
$repeated=@(); 1..30 | ForEach-Object {$repeated += $checks}
& C:/Python313/python.exe tests/run_headless.py @repeated
# 编译（exit 0）
& C:/Python313/python.exe -m py_compile src/macroflow/execution/collection_catalog.py src/macroflow/execution/collection_vouchers.py src/macroflow/services/collection_vouchers.py tests/test_collection_catalog.py tests/test_collection_client.py tests/test_collection_service.py
```

交付冻结：`.tmp/collection-log-concurrency-20261128/implementation-sha256.json` 包含原 14 个候选文件的最终哈希；`implementation-delta.patch` 与 `implementation-delta.json` 仅记录相对本轮 baseline 的增量。协调者统一补充更广的纯 fixture 回归、独立验收和提交证据。

## 追加独立检查 FAIL 后的 journal 局部快照返工

- 新独立诊断发现 `_journal` 在 non-None guard 与第二次 `self.client.catalog.by_id` 读取间遭遇 invalidate。第一笔意图已解除，保存剩余意图时抛出 `AttributeError`，使该笔 `on_reject` 没有发布。正式 FAIL 后才开始本节返工，不提交。
- 原样 RED：`test_review_journal_invalidation.ReviewJournalInvalidation`，1 failure、exit 1；`JOURNAL_ERRORS=[('refresh', 'AttributeError("\'NoneType\' object has no attribute \'by_id\'")')]`、`REJECTIONS=1; PENDING=1; FAILURE_LINES=0`。日志：`collection-log-concurrency-journal-baseline.log`。原诊断文件未改。
- 对协调者指出的两个相邻读取点进行窄核，并先补真实线程 RED：`pending_operations` 的两次 operation 读取间 discard 会返回 `[None]`；`blocked_items` 的 catalog guard 与取值间 invalidate 会出现同类 `None.by_id`。三项项目回归原样运行均失败：`Ran 3 tests`、`FAILED (failures=3)`，exit 1，日志 `collection-log-concurrency-journal-project-red.log`。
- 最小修改：`_journal` 只捕获一次 catalog，后续 guard、目录路径格式化均使用该引用，不调用会重读当前目录的 `_operation_label`；以 `setdefault` 保留已知标签。`pending_operations` 只读一次 operation；`blocked_items` 每笔账号核对后只捕获一次 catalog，并用于 by_id 和 dependencies。没有新锁、service 到 client.condition 的反向锁序、生命周期标记或账本 / wire 字段。
- 项目回归采用「第一次 LOAD_ATTR 后的下一条 opcode」作为暂停点，不限定后续读取次数。journal 用例清空已有服务标签，强制检查从同一目录引用生成剩余操作的标签；在失效后重新刷新，验证两笔完整分类和返回码的独立单行失败、零成功、零重复及双缓存清理。
- 归档上一交付的全部 14 文件到 `journal-rework-baseline/`，逐个匹配原冻结哈希；服务原件在返工前另行复制并核对一致。`run-journal-baseline.py` 仅在测试进程载入这份原件的三个方法，然后通过 `tests/run_headless.py` 运行最终版项目回归，磁盘候选不替换。结果仍为 3 failures、exit 1，日志 `collection-log-concurrency-journal-replayed-red.log`；同一项目回归在修复方法上全部通过。
- 原新诊断的结构耦合另行如实保留：修复后原样运行仍 exit 1，但失败点变为其第 34 行硬要求恰有两次 `LOAD_ATTR catalog`，实际单次快照为 `1 != 2`，业务调度尚未开始。日志：`collection-log-concurrency-journal-original-afterfix.log`。该结果不列为通过；项目新增的同一边界调度保留原错误和结果断言，并额外要求两笔失败完整记录。
- 最终联合回归（沿用上一节完整命令）：`Ran 155 tests in 3.228s`、`OK (skipped=1)`，exit 0；包含全部相关模块及原三轮未修改诊断。日志 `collection-log-concurrency-journal-integrated-final.log`。输出仍有 `REJECTIONS=2; PENDING=0; FAILURE_LINES=2`、`CONCURRENT_LOGS=1200; RETAINED=500; UNIQUE=500`、`EVENT_PATH='工业区 / 专家'`。
- 最终 30 轮压力（沿用上一节 `$checks` / `$repeated` 命令）：`Ran 420 tests in 17.611s`、`OK`，exit 0，日志 `collection-log-concurrency-journal-stress-final.log`。六文件 py_compile 与相关路径 `git diff --check` 均 exit 0，编译日志 `collection-log-concurrency-journal-compile-final.log`。
- 本阶段相对前次冻结只改服务、客户端、两份测试和本计划；UI、server、账号账本和四份原始诊断均未改。隔离 LOCALAPPDATA、不登录、不发实机请求、不创建 QApplication 的约束保持不变。冻结更新后交回协调者 fresh 复验。

新增定向命令（其它环境和整合 / 压力 / 编译命令沿用上一节；运行原新诊断时 PYTHONPATH 另加入 `.tmp/collection-log-concurrency-review`）：

```powershell
# 原新诊断：修前业务失败 / 修后结构断言失败，均 exit 1，如实保留
& C:/Python313/python.exe tests/run_headless.py test_review_journal_invalidation.ReviewJournalInvalidation
# 最终项目回归对原件重放：3 failures，exit 1
& C:/Python313/python.exe .tmp/collection-log-concurrency-20261128/run-journal-baseline.py
# 同一项目回归对修复版本：OK，exit 0
& C:/Python313/python.exe tests/run_headless.py tests.test_collection_service.CollectionOperationSnapshotTests.test_journal_snapshot_keeps_both_rejections_when_catalog_is_invalidated tests.test_collection_client.CollectionOperationPathTests.test_pending_snapshot_does_not_return_none_when_operation_is_discarded tests.test_collection_client.CollectionOperationPathTests.test_blocked_dependencies_use_one_catalog_when_invalidation_clears_current
```

更新的 `implementation-sha256.json` 覆盖全部 14 候选；`implementation-delta.*` 仍相对最初 baseline，`journal-rework-delta.*` 单独记录本阶段相对前次冻结的 5 文件增量。重新打开并核对后停止修改。
