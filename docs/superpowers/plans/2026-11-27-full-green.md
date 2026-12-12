# Full-Suite Green Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** 按共性根因消除全量94失败和203错误，直到标准后台全量通过，独立验收后只提交本次改动、不推送。

**Architecture:** 从现有297个失败区块归类为Qt/UI、执行与模块存储、脚本/原生路线/CLI三个不重叠责任域。先修共享根因，保持现行业务契约、进程隔离、后台限制和用户本地参数。全绿后再提出分域模块化路线，本轮不全仓重写。

**Tech Stack:** Windows / Python3.13 / unittest.mock / Import Linter / Hypothesis；复用现有依赖。

**Spec:** 用户最新直接请求，2026-11-27。

## Global Constraints
- 保护所有任务开始时已有脏改动和用户脚本设置，只暂存任务增量。
- 不开界面、不截图、不发送真实输入、不启动/终止实际游戏、不构建EXE。
- 不通过跳过、删断言、批量忽略、放宽输入或恢复废弃接口来变绿。
- 只修复已证明问题；行为需求以当前源码、历史明确决策和已有通过测试交叉核验。
- 任何UI布局/样式改动先蓝图确认；本轮优先修错误测试夹具/纯逻辑，不动布局。
- 日志 .tmp/test-logs/；中间结果 .tmp/full-green-20261127/。

## Review Focus
- 共享模块注册/解析夹具必须仍验证实际存储与绑定行为。
- Qt namespace替身和信号生命周期匹配当前API，不向生产代码加兼容空属性。
- 所有期望失败路径都有断言，原本通过的业务路径不回归。
- 不增加skip数或去除真实进程保护来隐藏失败。
- 至少一次未过滤标准full完整通过，合同和编译通过，最终新reviewer独立验收。

### Task1: 批量根因修复
- [x] 保存当前完整失败区块和原始源码/测试哈希；按责任域分组。
- [ ] 三个责任域分别复现、根因修复、范围回归。
- [ ] 集成后标准full；按剩余根因继续修到零失败、零错误。
- [ ] 标准related、合同、编译；副本变更与回滚验证。
- [ ] 独立reviewer验收PASS，再仅提交任务改动，不推送。

## 模块化后续方向
先绿后拆：稳定数据模型/模块目录；执行内核；游戏适配器；应用服务；Qt呈现。每拆一个边界增加Import Linter契约和状态/协议回放，单独验收。保留单体部署，不增加微服务或多套兼容API。
