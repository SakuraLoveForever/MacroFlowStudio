# 紧凑页面 UI Implementation Plan

**Goal:** 修复整个 Qt 前端的公共排版与插件页面结构，并为六个主页面设置独立雷姆素材。

**Architecture:** 复用 Qt 原生布局和官方 FlowLayout 示例，集中修复公共组件；插件条目使用清晰的文字区与操作区。沿用已有业务服务。

**Tech Stack:** PySide6 Essentials、Qt Widgets、unittest、内置 imagegen。

**Spec:** docs/superpowers/specs/2026-10-27-compact-page-ui-design.md

## 执行步骤

- [x] 添加后台几何回归，先确认长描述和窄工具栏问题。
- [x] 适配带许可说明的 Qt FlowLayout，更新共享页头、卡片和密集工具栏。
- [x] 重排后台入口、本地插件和条件表格；调整全局视觉密度与颜色。
- [x] 生成并保存五张新增素材，接入六页面角色映射与缓存。
- [x] 后台相关测试、全量回归及静态资源校验，完成只读审查；全量既有失败与测试进程崩溃见 `docs/design/2026-10-27-compact-ui-validation.md`。

交付遵守 AGENTS.md：仅提交本任务文件，不 push。

## 检查重点

长插件路径不能撑宽整页；多行按钮不能互相重叠；两列卡片收缩后应回到单列；高 DPI/大字体不截断按钮；所有原有菜单/回调仍然可达。测试不能调用 show、截图或输入模拟。
