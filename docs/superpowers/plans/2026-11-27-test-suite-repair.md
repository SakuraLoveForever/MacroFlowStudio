# Existing Test Failures and Hang Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** 修复两项已复现失败，定位并消除全量测试中的挂起，按已接入的开发流程验证并仅提交本任务改动。

**Architecture:** 先区分生产逻辑缺陷、测试替身失真与本地偏好污染。保留真实登录确认、旧任务资源隔离与工作流重启语义；测试使用明确的状态和受控输入。

**Tech Stack:** Python 3.13 / unittest.mock / faulthandler / Import Linter / Hypothesis。

**Spec:** 用户 2026-11-27 的直接修复请求。

## Global Constraints
- 当前 checkout 已有大量未提交改动，保留原文件与内容，不混入提交。
- 保留用户工业1脚本中保存的难度、密码与导航设置。
- 全部验证后台执行；不创建界面、不截图、不发送输入、不构建 EXE、不推送。
- 日志 .tmp/test-logs/；中间材料 .tmp/test-suite-repair-20261127/。

## Review Focus
- 不通过删除断言、跳过用例或取消实际登录/清理确认来变绿。
- 已保存的脚本参数不作为固定默认值断言的输入。
- 恢复循环里的测试断言失败必须能显现，而非反复被业务重试吞掉。
- 重启前旧资源隔离、清理与停止语义保持。
- 全量结果真实记录；旧脏文件的任务增量需单独提交。

### Task 1: 根因、最小修复与回归
- [x] 保存原始哈希和文件，复现两项失败；8 秒堆栈定位挂起在恢复等待循环。
- [x] 诊断并修复焦点问题及同类恢复夹具，保留用户偏好与业务约束。
- [x] 运行焦点测试及关联回归，验证失败/修改/回滚副本。
- [x] 运行 dev_check related 和 full，检查编译与契约。
- [x] 第二轮新 reviewer 独立验收 PASS；Git 提交由主智能体在 PASS 后执行。

## 范围增量与验收记录
- 同类测试挂起扩展至 CLI 恢复与纯规划 namespace 夹具；修复均限定测试和后台入口。
- 后台入口仅在中心故障记录边界重抛 AssertionError，普通运行异常保持原重试。
- 并行聊天提交954ad304，保留该提交；已提交的重叠夹具排除本次差异。
- 第一轮独立验收 FAIL：namespace 缺重启生命周期方法。已按根因修复并增加回归；未把该失败隐藏。
- 修复后 Qt 模块和后台策略38项通过，新流程关联17项、两条契约、编译通过。
- 最终正式未过滤全量已完成8363项，未超时；94失败、203错误、267跳过，退出1。修复模块无失败／错误，其他问题完整保留。

第二轮独立关联检查150项通过；新流程17项、两契约、编译通过。全量原始日志 dev-check-full-1795716450525888100-tests.log，摘要 .tmp/test-suite-repair-20261127/full-suite-summary.json。

最终独立验收 PASS：150项关联测试、新流程17项、两契约、编译及策略生命周期探针通过；全量完整结束但其余94失败/203错误/267跳过保持如实报告。
