# 生命周期 fixture 与实际入口性质（2026-12-03）

## 范围和根因

仅修改四个初始 clean 测试文件及本文，没有产品/UI 修改，不触碰已有 dirty 文件。旧完整账本中对应 13 个失败标题：运行次数 4、窗口关闭 4、interval 焦点 3、preview 焦点 2；subtest 标题不冒充独立产品 bug。

原样重放四模块共 **55 tests、13 ERROR、0 skip**。根因分别是：

- 运行次数 fixture 用 `script=object()` 的简化 session，缺当前入口要求的 `is_text_source` 等真实会话语义。
- 四个窗口关闭 fixture 缺新增的 `reject_script_reference_commit`，尚未进入原 owner/编辑器关闭逻辑便异常。
- interval/preview fixture 未初始化策略所需播放器及日志管线；真实策略分别在 `_append_log` 和 `playback.player` 处异常。

这些是本批已确认的 fixture 漂移，未借此修改产品来迎合旧对象或恢复过时路径。

## 最小修正与保留的原业务断言

| 文件 | 修正 |
|---|---|
| `tests/test_script_run_count.py` | 使用真实 `ScriptSession(MacroScript(...))`，保留默认/单动作/分段一次及显式次数原断言；新增生成次数/模式转发性质。 |
| `tests/test_qt_shutdown.py` | fixture 绑定真实 `AppContext.reject_script_reference_commit`，给出明确 `_reference_preparation.committing` 状态及通知边界；原 owner 延迟退出、编辑器取消、正常关闭四项断言保留。新增实际 MainWindow/RunnerWindow closeEvent 的提交屏障性质。 |
| `tests/test_qt_interval_plugins.py` | 保留真实 AppContext 后台策略，提供明确播放器及列表日志接收器；仅隔离平台 focus hook，核对策略标记、hook 参数和日志，原插件不接管/正确恢复专注锁断言保留。 |
| `tests/test_qt_preview_focus.py` | 同样运行真实策略，补播放器和日志接收器；保留预览后的焦点设置及恢复阻断断言，新增精确边界检查。 |

没有空策略 lambda、固定 False 的提交谓词、万能 Mock 或产品 fallback。`set_game_focus_protection` 是唯一新增隔离的平台 hook 边界，并断言真实策略向其发送 `False`；不修改全局真实钩子。原类 docstring 保留在类首。没有删除断言或新增 skip。

## 历史修复与生成性质

### 运行次数：实际历史 bug

已阅读 `3e556b7921330228d0f3b9a1fba687e2f2d1760f` 的实际 diff：旧行从保存设置 `repeat` 继承次数；修复改为 `max(1, int(repeats)) if repeats is not None else 1`。

`test_run_modes_ignore_saved_count_and_only_clamp_explicit_repeats` 使用 100 个确定性生成例：保存的任意整数次数、显式 None/整数、默认/单动作/分段、分段次数。每次运行真实 `AppContext.start_script` 和真实 session 验证，只把实际播放边界作为 spy。断言默认次数始终 1，显式次数 `max(1,n)`，原 script 身份及模式参数准确转发，不继承旧设置。

把当前方法中的次数表达式在独立内存副本恢复为上述真实旧行，性质得到 **1 assertion failure**，缩减例为 `stored=-1, repeats=None, mode='default', segment_repeats=1`，旧结果 -1 而期望 1。原固定用例仍覆盖已保存正大数 232322，不以生成器的负数反例代替用户实际场景。

### 提交屏障：当前入口不变量

`5e1c6b563592172e6b28e91021e68fb37485a84c` 在引用迁移分片提交时为 MainWindow/RunnerWindow 关闭入口增加该屏障；这是实际引入契约的性能提交，不冒充额外历史 bug 修复。

`test_current_reference_commit_blocks_all_close_side_effects` 使用最多 60 个确定性生成例：两个窗口入口、exit/tray 设置、下游 owner 是否 pending、连续 1–6 次关闭轮询。每次调用实际 closeEvent 及真实提交谓词，要求 event.ignore、拒绝 accept，且不保存几何、不进入 quit guard、不关闭编辑器、不 shutdown、不隐藏/发托盘消息、不保存设置或释放 mini/owner。通知次数与轮询数一致，committing 状态不被关闭尝试改写。committing=False 的原关闭测试全部保留。

分别在隔离 MainWindow 和 RunnerWindow 方法副本移除首部提交 guard，生成性质各抓到多个 **AssertionError**：误进入 defer、误 accept/未 ignore、漏通知等。Hypothesis 汇总为 ExceptionGroup，因此 unittest 原始结果分别为 `FAILED (errors=1)`，包含 3 / 2 个真实断言反例，非导入或工具错误；不得改写成单个 FAIL 以美化结果。

三个隔离探针均通过原后台运行器，退出 1（预期），没有改动产品文件。入口 `.tmp/all-scope/lifecycle/lifecycle_mutants.py`，日志 `.tmp/test-logs/all-scope-lifecycle-mutant-{count,main,runner}.log`。

### 条件证明与边界

对非 text-source、验证成功且未被保存准入拦截的 session，次数分支在 repeats=None 时为常数 1，保存设置不参与该表达式；否则为整数转换后与 1 的最大值。该证明不扩大为所有源码加载、验证或真实播放成功。

对 `_reference_preparation.committing=True` 且通知/event 接口正常返回的模型，真实提交谓词返回 True，两个 closeEvent 首个分支调用 ignore 后立即返回；因此后续退出操作均不可到达。连续轮询的归纳前提是外部没有改变 committing，测试同时检查了这个字段。本证明是源码分支推导配合有限生成，不是机器证明或真实 Qt 事件循环/异步持久化验收。

复用项目现有 session/模型、[unittest.mock](https://docs.python.org/3.13/library/unittest.mock.html) 和已安装 Hypothesis，没有依赖安装或新增框架。

## 后台验证

项目根目录，原后台 runner 与开发环境：

1. RED：`C:/Python313/python.exe tests/run_headless.py tests.test_script_run_count tests.test_qt_shutdown tests.test_qt_interval_plugins tests.test_qt_preview_focus`，55 tests、13 ERROR、0 skip，退出 1；日志 `.tmp/test-logs/all-scope-lifecycle-red.log`。
2. 修复 fixture 并加次数性质：56 tests OK，退出 0；日志 `all-scope-lifecycle-green1.log`。
3. 加关闭屏障性质：57 tests OK、0 skip，退出 0；日志 `all-scope-lifecycle-properties.log`。
4. 加保存身份、引用准备及真实策略回归的首次 related：96 tests OK；imports/tests/compile 全部 0，报告 `.tmp/test-logs/dev-check-related-1796291198359794000.json`。
5. 保留类首原 docstring 后最终重跑：

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_script_run_count tests.test_qt_shutdown tests.test_qt_interval_plugins tests.test_qt_preview_focus tests.test_qt_save_guard_identity tests.test_script_reference_prepare tests.test_background_policy --timeout 180
```

结果 **96 tests OK、0 skip**，imports/tests/compile 全部退出 0；阶段耗时 0.281 / 5.940 / 0.134 秒。报告 `.tmp/test-logs/dev-check-related-1796291231111528200.json`，入口日志 `.tmp/test-logs/all-scope-lifecycle-related-final.log`。所有简名日志均位于 `.tmp/test-logs/`。

四个变更测试文件显式 `-m py_compile`、定向 `git diff --check` 均退出 0；已有换行警告保留，不为消除警告改无关文件。未自行提交，待 fresh reviewer。

本批没有全量重跑，不从 96 项推导新全仓失败总数；没有运行可见 UI、真实键盘/鼠标、游戏、协议、性能基准、构建或安装。阶段二完整 218 个失败标题仍是最近完整检查点；少量性质和条件证明不代表四项全局目标完成。
