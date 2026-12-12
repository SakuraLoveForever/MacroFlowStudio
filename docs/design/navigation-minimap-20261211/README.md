# 寻路小地图：纯地图修订蓝图

状态：2026-12-11 用户明确确认后已实施，后台验证及第二轮独立验收 PASS；未启动 Qt 界面或游戏做实机验收。

- 只显示一张地图：保留地图画布、计划/实走路线、当前位置、门与接战点的图形标记。
- 不显示任何文字：无标题、地图名、寻路状态、坐标、终点文字、节点编号、进度数字或图例；无红门/武器冷却卡片及额外控件。
- 自动寻路实际执行且有地图数据才显示。平时、其他脚本、单独武器同步及等待数据时隐藏，不显示空白占位。
- 暂停保留最后一帧，不加暂停文字；完成、停止、取消、异常后隐藏。
- 改为 240×240 逻辑像素，实际执行屏幕工作区左下角，左/下各 8px；不遮任务栏，不改变普通执行小窗位置。
- 日志页不再常驻地图，执行小窗不重复展示。仅调整显示，不修改寻路、门判断或武器同步功能本身。
- 沿用 `design-system/macro/MASTER.md` 与现有地图颜色；无新依赖、无动画、不抢焦点、不移动鼠标。

`map-only-preview.png` 为 2 倍采样的纯地图窗口细节；`map-only-position.png` 为 1920×1080 示例桌面的摆放比例。均为合成蓝图，不是真实游戏截图；地图形状/路线仅用于示意。`map-only-manifest.json` 保存状态规则、几何与源码摘要。

旧 `preview.png` / `manifest.json` 保留为历史证据；其中 240×350、文字与卡片方案已被本修订替代，未实施。

设计参考：[UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill)；实现继续复用原生 [QScreen availableGeometry](https://doc.qt.io/qt-6/qscreen.html#availableGeometry-prop) 计算工作区，不迁移技术栈。

操作台账：`.tmp/navigation-minimap-map-only/operations.jsonl`。实现遵循已确认蓝图并做无界面测试；其他未验收任务保持原状。
