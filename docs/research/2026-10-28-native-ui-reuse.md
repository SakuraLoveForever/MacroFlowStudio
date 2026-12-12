# 原生界面复用调研

核验日期：2026-10-28。推荐继续使用已有 PySide6、QFormLayout、QDateTimeEdit、QCalendarWidget、QTableView 与现有布局组件。它们直接满足本次需求，引入整套主题库并不能解决字段布局、作用域、日志与房间规则，反而需要重新适配既有产品。

| 候选 | 本次查询的 Star / 维护信息 | 许可证 | 可复用能力与取舍 |
|---|---|---|---|
| [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) | 8150；最近推送 2026-10-24，非归档；实质代码/发布日期未单独核实 | GPLv3 / 商业许可 | 原生 Qt 组件丰富，但会替换现有主题和组件体系，集成与许可成本较高，本次不引入。 |
| [qt-material](https://github.com/UN-GCPDS/qt-material) | 2869；最近推送 2024-05-16，非归档；发布日期未核实 | BSD-2-Clause | 提供 Qt 主题样式，不能替代具体布局和交互修复，已有主题可直接修改，不引入。 |
| [QDarkStyleSheet](https://github.com/ColinDuquesnoy/QDarkStyleSheet) | 原仓库页面约 3.1k；API 元数据未成功取得，维护/发布日期未核实 | MIT；其图片 CC-BY | 覆盖 Qt 控件暗色样式，但会更换现有配色并引入主题依赖；本次只参考控件一致性思路，不复制素材。 |

以上信息以本次 GitHub API、原仓库 README/许可说明为依据，未下载或执行候选代码。现有依赖方案改造成本低；整套主题迁移成本中到高且与需求不符。

VIP 等级范围依据 [4399 官方 8 月 21 日维护公告](https://news.4399.com/gonglue/ssjj/gonggao/1006140.html)，公告明确新增 VIP11～VIP18。具体玩家 VIP 数据读取依据本机已归档客户端 `UiIEventCondition.Get_OneKillInfoData_VipLevel` 与 `PlayerLoginHandler`，不从玩家名称或图片猜测等级。
