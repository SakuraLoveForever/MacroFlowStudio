# 桌面 UI 选型（2026-10-26）

最终约束：用户已选择 PySide6/Qt、先只做雷姆主题；重点为观感、响应速度与资源占用。推荐 **PySide6 + 原生 Qt Widgets + 统一 QPalette/QSS**，不使用网页内核，不引入停更样式库。现有 Tk 的换色方案已撤回。

| 方案 | 本次核验的 Star / 最新提交 / GitHub Release | 许可与维护 | 适配与部署取舍 |
| --- | --- | --- | --- |
| [Qt for Python / PySide6](https://doc.qt.io/qtforpython-6/) + [Qt Widgets](https://github.com/qt/qtbase) | Star/提交/Release 未核实，官方文档已读取 | 官方 Qt 组件；使用和分发依据所选模块的 LGPL/GPL/商业条款 | 采用原生表格、布局、菜单、弹窗与 QSS，视觉需要实现统一设计系统。迁移成本高，Qt 运行库增加安装体积；内存与 CPU 必须实际测量，不能据库名保证。 |
| [PyQt/PySide Fluent Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) | 8140 / 2026-10-17 / 2024-10-20 | [GPL-3.0](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/LICENSE)，未归档；最新提交涉及 SwitchButton 动画接口 | 现成 Fluent 导航、卡片、表单观感好，PySide6 分支可用；整层仍须迁移。额外许可和发布约束，当前不据此更改项目授权或购买商业许可证，不作为默认依赖。 |
| [qt-material](https://github.com/UN-GCPDS/qt-material) | 2870 / 2023-02-07 / 无 GitHub Release | [BSD-2-Clause](https://github.com/UN-GCPDS/qt-material/blob/master/LICENSE)，未归档 | 可直接使用主题样式，适配成本中，但长期无新提交；品牌细节仍要调整，不采用为长期核心。 |

以上维护日期均为本次 GitHub API 的最新提交元数据；不将发版/README 更新冒充最近实质代码维护。PySide6 官方部署、模块和许可说明见 [Qt for Python considerations](https://doc.qt.io/qtforpython-6/considerations.html)。

初期也检索了现有 [ttkbootstrap](https://github.com/israel-dryer/ttkbootstrap)（2662 Star，MIT，最新提交/Release 2026-10-25）、[Sun Valley ttk](https://github.com/rdbende/Sun-Valley-ttk-theme)（2590 Star，MIT，最新提交/Release 2025-06-08）、[CustomTkinter](https://github.com/TomSchimansky/CustomTkinter)（13584 Star，MIT，最新提交 2026-06-24、无 GitHub Release），并读取了 LICENSE。它们的 Tk 复用成本较低，但用户已选择更高视觉上限的 Qt 路线，不再继续 Tk 主题试改。

具体设计与验收范围见 [迁移设计](../superpowers/specs/2026-10-26-qt-rem-ui-design.md)。当前交付是选型、设计和素材，不能声称 Qt 软件已实现或性能已验证。
