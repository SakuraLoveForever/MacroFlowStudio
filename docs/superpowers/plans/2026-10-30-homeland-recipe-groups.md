# 荣光号配方分组 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 将荣光号工作台配方分为已解锁和未解锁两个区块，并默认选择可制作的已解锁配方。

**Architecture:** 在现有 `HomelandWindow` 中保留服务端状态同步，把单个配方选择控件拆成已解锁与未解锁两个下拉框。已解锁控件驱动详情和制作按钮，未解锁控件只展示解锁条件。

**Tech Stack:** Python、PySide6、unittest。

**Spec:** `docs/superpowers/specs/2026-10-30-homeland-recipe-groups-design.md`

## Global Constraints

- 未解锁配方不能发起制作请求。
- 默认选择已解锁配方；已解锁列表为空时禁用开始按钮。
- 不修改后台制作、领取和冷却逻辑。

## Review Focus

- 状态首次同步前，两个区块都能安全刷新。
- 解锁状态变化后，当前已解锁选择不会错误地切到未解锁配方。
- 没有已解锁配方时，详情和开始按钮不会触发无效制作。

### Task 1: 配方分组界面

**Files:**
- Modify: `src/macroflow/execution/homeland.py`
- Modify: `src/macroflow/ui/qt/homeland_dialog.py`
- Test: `tests/test_homeland_plugin.py`, `tests/test_homeland_crafting.py`

- [x] 写测试覆盖默认选择已解锁和未解锁只读。
- [x] 运行测试确认当前单下拉实现失败。
- [x] 实现两个区块及状态刷新选择逻辑。
- [x] 运行测试确认通过。
- [x] 运行相关回归测试和编译检查。
- [x] 提交本次改动。
