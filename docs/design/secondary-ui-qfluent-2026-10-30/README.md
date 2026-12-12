# 二级窗口 Fluent 统一蓝图

状态：2026-10-30 用户确认按本版实施。沿用主界面的冰蓝主题，只统一二级窗口。

| 图片 | 逻辑像素尺寸 | 展示内容 |
| --- | --- | --- |
| dialog-detail.png | 680 × 680 | 识图动作；模块引用关闭，独立识图可编辑 |
| overview.png | 640 × 620 | 动作模块；启用前置识别，成功/超时动作分别分页 |
| recognition-image.png | 480 × 540 | 图像识别模块，保留选图、截图新建和框选入口 |
| recognition-text.png | 480 × 540 | 文字识别模块，保留区域、期望文字、匹配方式 |
| simple-form.png | 440 × 300 | 简单坐标表单；少量字段不增加侧栏 |
| list-picker.png | 640 × 460 | 窗口选择器空状态，刷新与选择按钮 |
| capture-overlay.png | 600 × 300 | 框选提示层示意，并非目标屏幕截图 |

尺寸为参考值，不要求所有二级窗口强制等宽。表格窗口可以更宽，内容超出可用屏幕时滚动。字体不做整图缩放；控件高 32px；长选择框独占一行，短字段才并排；复选框在文字前，不增加数值 `+ / −`。

范围为 28 个自定义 QDialog 类及 1 个内联工作流库窗口，见 `docs/superpowers/specs/2026-10-30-secondary-ui-inventory.md`。图片是代表性布局，并非宣称所有窗口已经完成源码迁移。

生成与验证：`python tools/design/secondary_dialog_blueprints.py`。只使用 Pillow 和 AST，不导入 Qt、不打开应用。`verification.json` 记录平级元素重叠、文字宽度及窗口边界检查；不能替代后续源码的 offscreen 回归测试。
