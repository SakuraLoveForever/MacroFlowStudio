# Macro 开发验证闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** 接入 Import Linter 与 Hypothesis；通过真实增量改动基准决定是否正式接入 pytest-testmon。

**Architecture:** 保留 unittest 后台约束，增加小型开发检查入口与依赖契约。状态性质测试直接覆盖已有 WorkflowRunState，不创建窗口、不发送输入。试验依赖与快照保存在 .tmp。

**Tech Stack:** Windows / Python 3.13，Import Linter 2.17，Hypothesis 6.170.17；pytest-testmon 2.4.1 仅先试验。

**Spec:** 本聊天中用户确认的三库接入提示词，2026-11-27 最新请求明确先正式接入前两库。

## Global Constraints
- 复用当前 checkout；已有未提交改动留在原处，不混入本任务提交。
- 禁止可见界面、真实截图与输入；保留 tests/run_headless.py 的既有约束。
- 不修改 UI、不构建 EXE、不推送。
- 日志 .tmp/test-logs/；中间产物 .tmp/dev-validation-20261127/。
- 简单实现；保持运行时依赖清单不含开发工具。

## Review Focus
- 依赖契约要真实捕获新增违规，不使用批量忽略掩盖。
- 状态测试覆盖暂停/恢复、恢复等待、停止/清理、超时失败、重启与旧事件隔离。
- 开发入口传递失败退出码；最小、关联、全量入口含义清晰。
- testmon 比较相同工作负载，包含建库、无改动与真实局部改动，保留跳过/选择/失败数。
- 原始文件 SHA-256、复制样本的变更与回滚都需可验证。

### Task 1: 实现一个可独立验收的轻量验证闭环
- [x] 保存相关基线与原始哈希，运行已有后台基线。
- [x] 先添加开发入口/契约的失败验证，再实现最小配置和入口。
- [x] 为现有 WorkflowRunState 添加 Hypothesis 连续序列测试，验证人为变异会被捕获。
- [x] 添加少量真实可满足的 Import Linter 契约，复制样本中注入依赖后验证失败。
- [x] 用隔离依赖与代码副本测 testmon，按实测决定是否加入正式依赖及入口。
- [x] 文档列出安装、最小/关联/全量命令、三库状态、实际测量及未验证项。
- [x] 运行相关回归、全量后台测试与编译检查，区分已有失败。
- [x] 新的只读 reviewer 独立验收候选，结论 PASS；Git 提交由主智能体在 PASS 后执行。

## Evidence
原始哈希与日志位于 .tmp/dev-validation-20261127/ 及 .tmp/test-logs/。

## 实测结果
- 相关验证通过：17 项检查、2 条依赖契约、编译检查，退出码均为 0。
- testmon 局部真实改动中位数 3.788s，原生定向 unittest 1.594s；选择正确但无速度收益，仅保留试验。
- 全量测试 180s 超时（124），已观察 272 项通过、2 项现有失败。两项失败在不加载开发依赖时同样复现。
- 副本变异：依赖违规、重复启动缺陷均被捕获；恢复原始副本后重新通过。

独立验收：PASS；复跑 17 项关联检查、2 条契约、编译；实际超时探针返回 124。独立报告 .tmp/test-logs/dev-check-related-1795713867212144200.json。
