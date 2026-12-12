# Playback.wait 完成与 worker 退出合同（2026-11-29）

本阶段是正确性修复，不是提速/Rust 候选；整体目标仍 ACTIVE、全项目非 green。基线 HEAD `9ffb0435fa774c9840b39965164b7020f8f772aa`。最终签收以将产生的 `.tmp/perf-remaining-20261129/playback-wait-completion-review1/REPORT.md` 为准，本文不预填独立结论。

## 问题与最小变更

原 worker 返回前 `_finished.set()`；`_join_current_thread` 跳过自身 join，所以 Event 不等于原生线程退出。此前原四方法纯 fake 模型曾确定化观察 wait=True 而同一 worker 仍 alive；不是历史 full 实际调度/频率或全部失败因果证明。本阶段冻结原源的指定旧 scope 中，目标 guard_restart_pending_owner 在475行的 running 断言也实际失败，原始证据保留。

- wait 入口捕获 A=`self._thread`，保留原 Event.wait→stop/deadline 循环。
- Event 成功后，外部 waiter 仅 join 捕获的 A，使用同一 monotonic deadline 的剩余预算，再查 `is_alive()`；None 仍不限时，耗尽预算 join(0)，不额外给第二段完整 timeout。
- 无 thread 仍实际等 Event；自身 worker 按原 identity 判据不 join、保留 Event 语义。已 stop 但 Event 成功仍可 wait=True；执行是否成功仍由 succeeded/last_ok/error 判断。
- A 被 B 替换后不 join B；wait=True 针对捕获 worker，不保证后来 B 的 service.running=False。
- 同步 finished 回调仍在 worker 内，可能看见 alive=True；外部 wait 的 join 不表示回调前原生线程已退出。焦点/输入锁仍先释放，事件顺序不变。

不改 running/_start/stop/shutdown/_finished 用途、owner replay、焦点或事件发送；无 monitor thread、run token、缓存、兼容层或新依赖。除 wait 外所有函数 AST 相同，仅更正相关原注释。

## 实际验证

新 `tests/test_playback_wait_lifecycle.py` 共9项，无真实 Thread/sleep，只用 fake Event/worker/clock、PlaybackService.__new__ 最小状态和 playback 自身 time/threading binding。覆盖 join完成/仍活、remaining/耗尽、A→B、no-thread Event 成功/超时、stop+完成、None、自线程。

| 实际检查 | 结果 |
|---|---|
| 冻结原源运行新 unit（真实 RED） | 9项，7FAIL/2PASS，exit1；缺 join/liveness/remaining/captured-A 行为，非 helper 缺失 |
| 候选同新 unit（GREEN） | 9项通过，exit0 |
| 原11旧模块 before/current 相同 scope | 各108项：2FAIL/6ERROR → 1FAIL/6ERROR；无新增，保留7个身份/次数/raw trace逐字相同，目标475行本次通过 |
| 原 dev_check related，固定25+新9+旧108 | 142项，1FAIL/6ERROR，exit1；imports 3 kept/exit0；driver跳过compile，另实际compileall exit0 |
| 唯一授权 full | **8876项，62FAIL/151ERROR/278SKIP，exit1**；tests402.378s/driver405.658s，无timeout；imports3 kept/exit0，driver跳过compile后另实际compileall exit0 |

旧窄 scope 的六ERROR为四个 `_apply_background_policy` 缺失、一个 `_sync_global_selection` 缺失和一个 `enemy.boss` 缺失；另一FAIL为CLI保存的no-focus policy返回0而期望1。这些均由本次真实 before/current 原trace对照确认仍存在，没有修改旧fixture/断言或用“mock过时”略过。

原源/候选窄 scope 都经原 headless、正常 SourceFileLoader、真实 file/origin/BASE_DIR，精确 playback pyc 强制 miss；before仅对精确source读取返回冻结原字节。原11旧模块包含真实 owned worker/Timer 和 mock job，不称其为“纯fake无线程”。新9项才是无真实线程合同。全部验证未启动可见UI/实际游戏/账户/网络操作。

### full 相对最新真实8863基线

基线为 `.tmp/test-logs/dev-check-full-1795960785549006800-tests.log`（63FAIL/151ERROR/278SKIP）。当前新增13测试为前阶段typed-wire4+本次9；新9在full实际全部ok。精确identity+次数：**无新增失败、保留213身份/213次，仅目标guard_restart_pending_owner FAIL1本轮未出现**。这是本轮结果，不声称历史full精确因果或窗口发生频率已证明。

保留213项raw trace中204项逐字节相同；9项具体差异：4处原start_script相同statement行789→794（wait+6行、相关注释-1行），1处compiler git-init-owned-tmp随机目录（仍exit128），1处plugin Mock/function地址，1处相同3元素set打印序，2处workspace Mock ID。保留原字节/偏移/SHA及完整diff，**没有全局canonical或业务字段normalize**。

raw：`.tmp/test-logs/dev-check-full-1795966316192312900-tests.log`；controller：`playback-wait-completion-full-controller.log`；另compile：`playback-wait-completion-full-compile.log`。实际argv及继承TEMP/TMP记录在owned full-start.json，两者均原默认 `C:\Users\10524\AppData\Local\Temp`，未覆盖深owned TEMP。仅一次full，无重跑/benchmark/build。

## 交接与边界

源 before SHA `ca77cb444e6156f636d7ff3a7ca946432b13a0b70ab1f4a0c9850fee8cf70a47`；候选 `72bf7df9d8ebb2388472e4add9d2ab25298d18c3a320c0b56af9bef119f9ecf4`；新test `7d199230abb2c4a94a0c69bda3084d31b9f32bdb3c4af75d44fb9401bc2f79f3`。完整命令/loader身份/44项无关dirty哈希、比较与原始错误在 `.tmp/perf-remaining-20261129/playback-wait-completion-implementation/`；日志均在 `.tmp/test-logs/`。

复用官方已核Python3.13标准库join/Event/current_thread能力，无依赖安装。Thread.join返回None，因此另查is_alive。未修改旧测试、生产其它模块、index或提交。全套仍有213个FAIL/ERROR及278skip，实际平台/游戏/自定义回调行为不以本阶段后台结果替代；整体仍ACTIVE。Root负责独立验收与隔离提交，本文不是自评签收。
