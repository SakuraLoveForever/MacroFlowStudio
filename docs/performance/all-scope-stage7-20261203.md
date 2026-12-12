# 全范围阶段七完整回归检查点（2026-12-03）

## 冻结范围与结论

冻结 HEAD：**`55fa933e52458d5b1a4f3272842a01746b03655f`**。比较基线为 full6 的 **`e3c08fe8f8dff8bde189167356f2512eaeb3e526`**。本次只新增本文并复核既有 Git 对象、快照和日志；没有重跑套件、产品导入或性能采样，也没有补做阶段六整体验收。

这里的运行源码范围是 full7 前后 inventory 固定的工作树 SHA，**不是干净 HEAD**。原有 dirty / untracked 项仍在；并发后续候选不属于本次冻结结论，不用 live 文件替换历史证据。

| full6 后提交 | 范围与专项记录 | 真正新增测试方法 |
|---|---|---:|
| `1849470b` | [八模块环境读取边界](all-scope-environment-readers-20261203.md) | 2 |
| `eaea68a8` | [headless / Qt 环境边界](all-scope-environment-boundaries-20261203.md) | 5 |
| `1e44b5ee` | [历史等待、快照与垂直瞄准](all-scope-history-first20-20261203.md) | 3 |
| `91ce87cf` | [按键名称与窗口句柄去重](all-scope-small-duplicates-20261203.md) | 10 |
| `2fbcaafd` | [Aim 编辑器环境隔离及 dirty 保全](all-scope-aim-environment-20261203.md) | 3 |
| `4e2846c3` | [远程奖励 readiness 的真实产品修复](all-scope-reward-readiness-20261203.md) | 10 |
| `55fa933e` | [五项历史子问题与 review 返工](all-scope-history-next5-20261203.md) | 11 |

另有 `f62b0bef` / `5cc7a89f` 两个测量文档提交，分别记录[离线队列与回放](all-scope-offline-operations-20261203.md)、[保存图片 CLI](all-scope-saved-image-20261203.md)的现状 baseline；不是新旧优化对照。各专项的原 RED、review FAIL / MISS、返工及边界继续有效，本文不替代其独立验收。

## 完整后台回归：仍有 152 个故障标题

既有执行命令：`C:/Python313/python.exe tools/dev_check.py full --timeout 900`。原驱动 JSON 保存实际 imports / headless 子命令、退出码和耗时。

| 口径 | full6 `e3c08fe8` | full7 `55fa933e` |
|---|---:|---:|
| testsRun | 9,270 | 9,314 |
| FAIL | 46 | 45 |
| ERROR | 107 | 107 |
| skip | 287 | 287 |
| unittest 自报耗时 | 351.687 s | 421.696 s |
| tests 驱动阶段耗时 | 355.259 s | 427.643 s |
| imports 退出码 / 耗时 | 0 / 0.309 s | 0 / 0.512 s |

两轮 tests 都退出 **1**；compile 都因 fail-fast **未执行**。full7 imports 为 3 kept / 0 broken。测试内容和故障路径不同，以上耗时不是应用速度，也不是加速或回归的 A/B 证明。

- full6 原日志：`.tmp/test-logs/dev-check-full-1796298130644957500-tests.log`；SHA-256 `6270c5cd661e43321444e1ba9a8cbc651db6258f72784a94f3f3842f211fd2d5`。
- full7 原日志：`.tmp/test-logs/dev-check-full-1796304302391114100-tests.log`；SHA-256 `0b211a481e1ec7693163ed3bbad363bcd8288a1d46b28791e2d6dfe700d82b67`。
- 各自同前缀 `.json` / `-imports.log` 与外层 `.tmp/test-logs/all-scope-full7.log` 一并固定在证据 manifest 中。

逐个 **kind + 完整 test/subtest 标题**比较：**153 → 152；152 共同、1 移除、0 新增**。唯一移除的是 `failure-557314518150a783`：`tests.test_reward_startup.RewardStartupTests.test_warehouse_failure_before_remote_initialization_does_not_prevent_later_claims`；full7 第 **6507** 行实际为 **ok**。专项已证明它单独运行也失败，故不把此次改进归为 fixture/order 修复。

对两冻结版本的改动测试文件做 AST 方法集合差，再逐个查完整日志：**44 个新增、0 个删除，44/44 实际 ok**。其中两个方法在标题后输出诊断、下一行才为 ok，已按完整输出块核实，未仅靠 testsRun 增量推断。44 个 selector、冻结源码行号及 blob SHA、full7 日志行号和输出块全部留在证据 JSON；13 个模块的计数与上表一致。287 skip 未减少，不能把受 guard 跳过的真实 UI 当作通过。

## 同标题不等于同根因：编译器已推进到缺资产

152 个共同标题中，换行归一后的完整 failure body 有 **5** 个变化，另外 **147** 个相同。五个变化逐项核实：

- **真实路径推进 1 个**：`failure-e5cfa67c745e7338` / `CompilerTests.test_generated_bytes_survive_autocrlf_checkout`。full6 第 **11259** 行标题下在测试源码第 217 行 `git init --quiet` 返回 **128**；full7 第 **11305** 行标题下已执行到源码第 219 行 `shutil.copyfile`，因缺 `scripts/自动跑图/原生/工业/工业1/工业1.py` 抛 `FileNotFoundError`。这证明该次调用的 Git 初始化不再阻塞，但该测试仍是 ERROR，未证明后续编译、checkout 或全部原生环境恢复。
- `test_every_public_ctx_method_is_documented`：相同的缺文档方法集合，仅 set 展示顺序变化。
- `test_existing_workspace_lobby_is_reused_and_foreign_process_is_ignored`、`test_server_cold_launch_and_lobby_binding_use_the_same_workspace`：相同断言和列表差异，仅 Mock 对象地址变化。
- `test_slow_surface_discovery_cannot_send_after_the_deadline`：相同多余 `_capture` 调用，仅 Mock / function 地址变化。

不据其余 4 个文本变化新增 bug 或宣称修复。完整 body 哈希、两轮行号与逐项 diff 均保留。

沿初始账本原分类投影，剩余 152 标题为：模块契约 28、待定位行为 23、后台契约 23、Qt fixture 22、可选依赖 17、历史资产 13、小地图 12、源码/文本断言 7、关闭进程 3、真实 Qt 参数 2、Git 环境 1、调用形状 1。**这是旧分类投影，不是重新验证 152 个根因**；其中 Git 环境的 1 个就是上面已推进到缺资产的编译器标题，当前不得继续以旧分类解释它。

## 快照稳定、dirty 保全与源码分母

`.tmp/all-scope/inventory-full7-before.json` / `inventory-full7-after.json` 均指向上述 HEAD。逐路径比较其 SHA：**全部 1,264 个现存跟踪 Python 文件相同**，包括 **412 个 `src/`** 和 **753 个 `tests/`**；没有在完整回归期间换掉这些源码/测试。结论只针对捕获前后，不声称以后 live 工作树未变。

与最初 `.tmp/all-scope/inventory.json` 的 **38 个 dirty Python** 比较：**37 个字节 SHA 相同**；唯一差异为有所有权的 `tests/test_ssjj_aim.py` fixture 小块。用既存 `aim-environment/after-working.bin` 逆替换该块，**恰一次**恢复 `before-working.bin` 的完整原字节；两个快照 SHA 又分别匹配 full7 和初始 inventory。不是把该文件整体重置到 HEAD，也没有吞掉用户原 dirty hunk。

应用分母保持原口径：只计现存跟踪 `src/**/*.py`，docstring 计入有效行，排除空行/整行注释；测试、报告、未跟踪源码另计。

| 指标 | 最初 inventory | full7 捕获 | 净变化 |
|---|---:|---:|---:|
| 文件数 | 412 | 412 | 0 |
| 物理行 | 143,068 | 143,038 | −30 |
| 非空非整行注释行 | 127,412 | 127,386 | −26 |

局部去重本身减少 31 / 28 行，奖励修复及此前变化影响净值；**不能将局部减少或文件排除算作应用代码减半**。本次只重算冻结 manifest 汇总，没有重新统计后续 live 源码。

## 性能、历史覆盖与全局缺口

新加入的测量只有现状 baseline：真实 79 行完整队列首次/重复中位约 **119.01 / 107.76 ms**；真实保存回放 46/885 样本约 **0.66 / 2.13 ms**；真实保存图片完整 CLI 检测约 **141.28 ms**。这些均受专项冻结输入、guard、预加载、缓存和计时边界约束，不是冷启动、游戏端到端或新旧 A/B。既有 2D 名称查找、静态预览、4K 派生的局部倍数仍只在原报告前提下成立；没有全应用 100 倍证据，也没有新的 Rust 迁移依据。

历史 next3 / next5 只覆盖分配的子问题；初始 **584 个关键词候选不是全部 bug 清单**。生成性质、有限归约和 mutation 敏感性不等于覆盖全部输入或形式化证明；next5 已记录的旧性质 MISS / review FAIL 不因本轮 44 ok 被抹除。

四项全局目标仍开放：**152 个回归标题未清零；全功能/资源/端到端覆盖未完成；全部历史 bug 未逐项性质化；隐式不变量未全部枚举/证明**。真实 GUI、输入、游戏、协议、DPI、原生 retirement 与完整端到端仍未验；既存 IPv6 loopback / 4K 序列化反例继续保留。没有宣告整体目标完成。

## 本次证据检查与交接

复用中断前已有 `.tmp/all-scope/stage7/investigate.py`、`new-methods-ast.json`、`failure-bodies.json`，没有重做专项调查。stdlib 复核入口及结果：

```powershell
$env:PYTHONIOENCODING='utf-8'
C:/Python313/python.exe .tmp/all-scope/stage7/investigate.py
C:/Python313/python.exe .tmp/all-scope/stage7/checkpoint.py
git diff --no-index --check -- /dev/null docs/performance/all-scope-stage7-20261203.md
```

`investigate.py` 退出 0；基线中尚不存在的四个新测试文件产生预期 `git show` 缺路径诊断，按空方法集合处理。首轮临时读取使用 Windows 默认 GBK 失败；checkpoint 首轮又因完整日志含混合编码而 strict UTF-8 解码失败，退出 1，原日志 `.tmp/test-logs/all-scope-stage7-checkpoint.log` 保留。修正为原始 bytes 哈希、仅显示使用 UTF-8 `backslashreplace` 后，r2 / r3 复核均退出 **0**；不修改原日志或测试结果。成功记录在 `.tmp/test-logs/all-scope-stage7-checkpoint-r3.log`。

新文件 `git diff --no-index --check` 退出 1，输出仅 LF→CRLF warning；不将该退出码称为通过。另用 stdlib 检查无行尾空格、9 个链接均存在于冻结 Git 树、20 个 artifact SHA 与 manifest 相同、本文引用的 evidence SHA 正确，退出 0。初稿一个历史报告链接不存在，已修正并重验。

完整证据 `.tmp/all-scope/stage7/checkpoint-evidence.json` SHA-256：**`64251737cf55c7b2e5a6a5af20c5ea9a30b9235f0f134699fec2676bb242b105`**。包含 44 方法实际结果、唯一移除稳定 ID、152 剩余稳定 ID/旧分类、5 个 body diff、两轮原日志及快照 SHA、dirty 逆变换和分母。其输入来自冻结证据，不随并发 live 源码刷新。

本次未执行 full/related/unit tests、应用/GUI/native/network 探针、构建、安装或提交。没有修改产品、测试或旧文档。本文及证据交 fresh reviewer；本次检查不充当独立验收 verdict。
