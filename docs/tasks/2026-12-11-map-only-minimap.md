# 自动寻路纯地图浮层

## 授权与范围

用户已确认[纯地图蓝图](../design/navigation-minimap-20261211/README.md)：仅自动寻路脚本执行时，在左下角显示一张小地图，不要任何文字和卡片。

- 240×240 逻辑像素，实际执行屏幕工作区左/下各 8px。
- 图形仅保留地图、路线、位置及门/接战点；无标题、状态、标签、图例、坐标、编号、进度和额外控件。
- 其他任务、仅武器同步及空数据不显示；暂停保留最后帧；结束、取消、停止、异常后隐藏。
- 日志页与普通执行小窗不重复显示。普通执行小窗禁用或主窗最小化/托盘，不应妨碍实际寻路地图。
- 仅调整 Qt 源码显示，复用既有快照、绘制与窗口能力，不新增依赖，不改变寻路、武器同步、登录或全局守卫逻辑。

## 工作区隔离

本轮开始时已有 44 个未验收/已停止任务文件，哈希保存在 `.tmp/navigation-minimap-map-only/preserved-pending.json`。这些文件不修改、不恢复、不提交；本次功能完成不代表先前全局模块/60秒任务通过验收。

## 实现与验证

已完成本次源码实现，第二轮独立只读验收 **PASS**。独立纯地图浮层挂接 Qt Studio、Qt Runner 及既有 CLI 显示小窗路径，日志页与普通执行小窗不再挂载地图。复用现有 started/stopped 信号清理，不修改冻结后端。

测试先行，返工后完整相关选择：`tools/dev_check.py related … --timeout 180`，**289 项，261 通过、28 项 GUI 检查按无界面规则跳过**；导入分层、测试及编译检查均退出 0。最新报告 `.tmp/test-logs/dev-check-related-1796974490687913500.json`；早期 168 项结果及失败/返工过程保留。精确命令见 `.tmp/navigation-minimap-map-only/rework1-commands.json`，迁移覆盖表 `rework1-coverage.json`。累计候选 21 个源码/测试文件及 SHA-256 位于 `candidate-manifest.json`；44 个原有待验文件哈希保持一致。

扩展检查保留两项原有分辨率准备断言失败：缺少 `mode` 事件、启动 HUD 前 `display_prepared=False`。在内存恢复任务前 CLI helper 与原测试、保留任务前工作流后端后仍同样复现；证据 `.tmp/test-logs/dev-check-related-1796973340506908400.json`。未修改冻结后端或弱化断言；最终定向运行明确选择范围，不代表整模块或全量测试通过。

不创建可见或离屏 GUI，不启动/退出/操作游戏，不构建 EXE 或推送。测试日志 `.tmp/test-logs/`，操作台账 `.tmp/navigation-minimap-map-only/operations.jsonl`。

首轮独立验收 **FAIL**：遗漏了 9 项旧嵌入地图测试的职责迁移，以及 4 个宿主假对象的必要浮层字段（5 条错误）；精确基线对比确认共 13 个新增失效测试方法。另有 1 项旧 `_door_card` 假对象错误及上述 2 项分辨率失败，不计新增回归。未证实额外生产功能缺陷；报告 `.tmp/navigation-minimap-map-only/review1-report.md`，精确命令 `review1-commands.json`。本次只补相关测试协议/新职责，不恢复旧控件或添加生产兼容层，随后重新独立验收。

返工仅修改 4 个额外相关测试文件；原 17 项候选（含 7 个生产源码）字节未变。旧嵌入地图及 `_door_card` 职责迁移为纯地图/单浮层/无卡片/武器状态不触发显示，宿主补真实事件转发与停止前清理、关闭断言。RED（87 项、2 失败/13 错误/2 跳过）及 GREEN 证据均保留。

第二轮独立验收 **PASS**：两次复跑相关选择均为 289 项（261 通过、28 GUI 跳过），导入/测试/编译均退出 0；21 个候选、原始 17 个候选和 44 个保留文件哈希全部匹配。报告 `.tmp/navigation-minimap-map-only/review2-report.md`，精确命令 `review2-commands.json`，最后独立复测 `.tmp/test-logs/dev-check-related-1796975177148716800.json`。主智能体在提交前再次运行同一相关选择，三阶段退出 0，报告 `.tmp/test-logs/dev-check-related-1796975301933138900.json`。

第二轮扩展检查还保留了原生异常退出证据：完整 policy/CLI 45 项运行仅含上述两条旧断言失败，但 unittest 摘要后重复出现原生 `0xC0000005`。审阅者在导入前完整恢复本任务前的 6 个既有生产模块及原 policy/CLI 测试（`PRELOADED []`），仍复现相同 45 项/两失败/原生退出；没有把崩溃记作成功或推定为本次新增回归。证据 `.tmp/test-logs/dev-check-related-1796975132743168300.json`、`.tmp/navigation-minimap-map-only/review2_pretask_probe.py`。该扩展范围不属于全绿声明；明确选择的 289 项仍退出 0。

实际桌面叠加、显示器/DPI、焦点和输入穿透行为尚未实机验收，不能把后台模拟称为实测游戏成功。本次仅本地提交本任务改动，不推送、不构建，默认由 `run.bat` 下次启动加载源码。此前其他任务的待验改动仍保留在工作区，不混入本次提交；本次完成不代表整个工作区已全部通过验证。

## 复用与取舍

沿用现有设计系统及地图图层，以原生 [QScreen.availableGeometry](https://doc.qt.io/qt-6/qscreen.html#availableGeometry-prop) 计算任务栏以外工作区，使用 [Qt 窗口标志](https://doc.qt.io/qt-6/qt.html#WindowType-enum) 实现无焦点工具浮层。保持原有 Qt/Python 技术栈，不引入新的悬浮窗库或 UI 框架。
