# 软件设置统一排版

用户已确认 `.tmp/settings-redesign/recording.png`、`execution.png` 蓝图，并授权其余设置分类一起统一排版、保留现有功能。

1. 将“录制与执行”拆为“录制与显示”和“执行行为”；其他六类保留，私有桌面入口使用动态索引。
2. 使用设置页专属行控件：名称和帮助文字在左，动作/值/开关在右；行高至少48，允许文字缩放、控制组换行和正文滚动。沿用现有 Card、ToggleSwitch、FlowLayout，不新增依赖、不改变全局主题。
3. 保留所有设置键、默认值、即时持久化、原信号/刷新与失败回退；设置弹窗和快捷键表格行为不改。
4. 先运行无窗口 RED 回归，覆盖导航、行结构、开关持久化/副作用、各类功能清单；最小修改后 GREEN。适配已知失效的旧 fake，但不删除原功能断言。
5. 运行后台设置相关测试、导入契约和编译检查。禁止创建可见或离屏 Qt 应用，不绕过 `tests/run_headless.py`；被策略跳过的 Qt 检查不能称为实际GUI通过。
6. 保存批准蓝图与功能映射到 `docs/design/settings-20261210/`，追加设计系统规则，冻结后交独立 reviewer 验收。实现者不提交、不推送、不打包。

已知修前基线：77 tests，2 errors、17 skipped；旧 `test_settings_height` 的坐标卡 fake 被传给真实 FlowLayout，以及分类 fake 缺新建默认值 builder。主线程已记录 `.tmp/test-logs/dev-check-related-1796900952512716600.json`。

复用依据：已有 Qt/PySide6 布局、项目 FlowLayout(BSD-3-Clause)与 ToggleSwitch；UI UX Pro Max 的标签/辅助文字/层级/间距规则。没有引入外部组件，未迁移技术栈。
