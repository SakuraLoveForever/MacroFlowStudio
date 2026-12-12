# Engagement Circle Toggle Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** 接战圈作为范围显示开关，与测试寻路成功及终点选择解耦。

**Architecture:** 保持布局样式和现有绘图入口；地图加载后开关可用。有终点时显示终点范围，无终点且有测试起点时显示起点范围；无任何点只保留显示偏好。不开启GUI或真实输入。

**Tech Stack:** Python3.13 / PySide6原生按钮状态和信号 / unittest.mock后台验证。

**Spec:** 用户截图“测试规划失败，请检查起点与节点动作”及接战圈应仅显示攻击范围的修复请求。

## Constraints and review focus
- 不修改路网、实际终点、动作保存值或战斗参数。
- 圈开关不要求寻路成功，不因缺终点被取消；不触发重复规划。
- 原终点圆心行为保留，圈关闭不额外制造起点目标标记。
- 不改布局、样式和交互排版；只修改启用条件与绘图数据。
- 旧全量归零工作不混入本提交；日志.tmp/test-logs/engage-circle-*，副本.tmp/engage-circle-20261127/。

## Execution
- [x] 新纯headless回归RED，最小修复GREEN。
- [x] 相关导航测试、新工具检查与编译；复制源文件验证原版/修改/回滚。
- [x] 独立只读reviewer验收PASS；Git提交由主智能体随后执行，不推送。

验证：新增10项后台回归；相关65项（8项GUI按既有约束跳过）通过；新流程17项、两条契约及编译通过。扩展检查的既有on_progress Mock签名错误单独保留，不混改。独立reviewer复跑并确认PASS。
