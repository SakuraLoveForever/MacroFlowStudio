# 全范围阶段 3I：门后路线与通知上下文回归（2026-12-03）

## 范围与原始失败

仅修改 `tests/test_post_gate_span.py`、`tests/test_bottom_notices.py` 和本文。没有改 UI 布局/样式/实现、游戏、协议或输入代码，没有碰已有 dirty 的课程/全地图测试及工具，也未改变阶段 3G 候选。

原样后台运行两个模块，**17 tests，2 FAIL / 2 ERROR**：

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_post_gate_span tests.test_bottom_notices
```

日志 `.tmp/test-logs/all-scope-route-notice-original-red.log`。两个 ERROR 来自 pose fixture 缺少 yaw；两个 FAIL 是 modules/plugins 的合法 `NoticeReporter(self.context)` 被固定字符串 `NoticeReporter(context)` 误判。

## 路线样本与历史性质

`c699219a6` 的实际 diff 在 `follow_combat_route` 增加 minimap overlay 发布；`navigation_minimap._RouteOverlay.track` 读取 sample.yaw。fixture 现在显式提供 yaw，而非绕过 overlay 或给产品加缺字段兼容。

原 `test_real_combat_entry_and_resume_keep_the_completed_anchor_consumed` 转成 30 个确定性 Hypothesis 样本：yaw 为 None 或 [-360,360] 的有限浮点数；每例重新设置 DOOR 起始位置和 yaw，保留真实 `follow_combat_route`、战斗/恢复过程，以及已消费门锚点、跟随起点和后续强制点的原断言。另一条 literal visit 回归仍保留原起点不重访断言。

`219980b6` 的实际修复引入 after_gate 分段并将门锚点标为已消费（`start_index=1`）。本轮将当前方法中的这一赋值回退为 0，仅在独立测试进程内存替换方法：新性质以 `yaw=None` 缩减反例捕获 `0 != 1`，退出 1，`FAILED (failures=1)`。这表明能捕获该具体回退，不是证明全部角度、真实导航或整个历史提交。

探针 `.tmp/all-scope/route-notice/gate_mutation.py`；日志 `.tmp/test-logs/all-scope-route-notice-gate-mutant.log`。没有执行真实键鼠输入或导航；实际 follower 和 aim 的外部效果仍由原 inert fixture 代替。

## 通知语义检查，不再匹配固定拼写

保留原“主页面不能实例化 NoticeBanner”的 AST 断言；将固定文本检查替换为当前六页的明确接线检查：

- scripts/workflows/settings：constructor 参数 context 直接交给 NoticeReporter。
- modules/plugins：constructor 先执行 `self.context = context`，再调用 `_build_console`；helper 使用 `NoticeReporter(self.context)`。
- logs：同一 constructor/helper 路径，helper 的局部 `context = self.context` 再传给 NoticeReporter。

测试只处理这两个已存在的方法和 context/self.context 两个明确接收形式，不建立通用别名分析框架。按语句先后记录显式赋值，在 constructor 调用处带入已绑定状态；错误的 None 或 other.context 不是同一上下文。新增两个有限检查各枚举 12 组 constructor/helper 形式，并在六个真实页面 AST 上分别将参数变异为 None/other.context，确认全部被拒绝。没有编辑这些页面文件。

第一次测试实现只检查 constructor，遗漏真实 `_build_console` 路径，**19 tests、9 FAIL**；原日志 `.tmp/test-logs/all-scope-route-notice-green.log` 保留。读取实际调用方法后修正为上述有限路径，两个模块 **20 tests，OK**，日志 `.tmp/test-logs/all-scope-route-notice-green2.log`。没有将错误归咎于产品或放宽 context 条件。

复用项目已有标准库 AST 能力，无安装：[Python AST Call/Assign/Attribute](https://docs.python.org/3.13/library/ast.html)。这些是当前直线 constructor/helper 的静态接线合同，**不是任意 Python 控制流的形式证明，也不是 UI 视觉/交互验收**。原 reporter→共享 sink 完整文本/单次发送、context→日志和信号、dock tooltip/绘制范围检查继续运行。`c07970f2` 是底部通知功能引入提交，不把它重新计成一个已修历史 bug。

## 最终后台验证

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_post_gate_span tests.test_bottom_notices tests.test_navigation_minimap tests.test_native_route_observability tests.test_navigation_annotation_view --timeout 180
```

**79 tests，OK，0 skip**；imports/tests/compile 全部退出 0，阶段耗时 **0.352 / 6.368 / 0.202 秒**。报告 `.tmp/test-logs/dev-check-related-1796291717889658600.json`。两个改动测试文件额外 `py_compile`、限定 `git diff --check` 均退出 0。

未运行全量套件、真实游戏/协议/输入、可见 UI 或构建打包。本阶段只处理这组已复现的四条失败；全局四项目标保持未完成。未提交，候选待 fresh reviewer 独立验收。
