# README 功能图与事实依据

本目录的两张 SVG 为原创文档示意图，不是界面蓝图、游戏截图或实机验证记录。图中不含个人账号、真实对局标识或内部文件路径。公开发行仓库使用相同图片的独立副本，所有图片链接均可在该仓库独立访问。

## 核对基线

已提交源码：`7e1023f0d99eeade370f32f16ab0058da6ebf701`（2026-12-05 核对）。本次只补文档和功能图，没有修改应用或插件实现。没有以本地尚未提交的其他任务改动作为功能承诺。

| README 描述 | 已有依据 |
| --- | --- |
| 本机读取插件为可选条件，不在仓库分发读取实现 | [`memory_plugin.py`](../../src/macroflow/execution/memory_plugin.py)：模块说明、`import_plugin` |
| 地图、本人状态与怪物集合 | [`ssjj_aim.py`](../../src/macroflow/execution/ssjj_aim.py)：`AimFrame`、`read_aim_frame`，调用插件 `read_enemies(include_centers=True, include_feet=True)` |
| 标识、Boss 分类、脚部与身体中心；头部为估算点 | [`motion_geometry.py`](../../src/macroflow/execution/motion_geometry.py)：`navigation_aim_point`、`aim_target_point`、`select_target` |
| 最近普通怪优先，再选 Boss | [`motion_geometry.py`](../../src/macroflow/execution/motion_geometry.py)：`select_target`；Boss 专用策略见 `ssjj_aim.run_aim_action` |
| 长按、点射、连射；红门 / Boss 完成规则 | [`ssjj_aim.py`](../../src/macroflow/execution/ssjj_aim.py)：`FIRE_MODES`、`FireCycle`、`run_aim_action`；[节点脚本说明](../node-script-authoring.md) |
| 地图绑定路网 / NavMesh、Dijkstra / A* | [`ssjj_navigation_planner.py`](../../src/macroflow/execution/ssjj_navigation_planner.py)：`navigation_query`、`plan_navigation_path`；[`actions.py`](../../src/macroflow/services/actions.py)：`ssjj_mojin_navigate` 参数校验 |
| 小地图节点与连线编辑 | [`navigation_route_editing.py`](../../src/macroflow/ui/qt/navigation_route_editing.py)、[`navigation_minimap.py`](../../src/macroflow/ui/qt/navigation_minimap.py) |
| 实时本人位置、轨迹与队友坐标 | [`ssjj_battle_map.py`](../../src/macroflow/execution/ssjj_battle_map.py)：`BattleMapState`；[`ssjj_battle_teammates.py`](../../src/macroflow/execution/ssjj_battle_teammates.py) |
| 队友位置变化后重规划跟随 | [`ssjj_teammate_follow.py`](../../src/macroflow/execution/ssjj_teammate_follow.py)：`run_teammate_follow`，使用 A* 与 `_Replan` |
| 实走路线录制与自动规划分开 | [已有路线录制说明](../ssjj-navigation.md)；[`ssjj_navigation.py`](../../src/macroflow/execution/ssjj_navigation.py) |
| 选服、进房、仓库、断线等插件入口 | [插件入口说明](../plugin-entry-points.md) |

## 表达边界

- 怪物字段描述的是应用消费的插件数据，不是宣称应用有一个完整怪物数据库浏览器。
- 没有把名称、血量、伤害、掉落、精确头部骨骼等未核实字段写成功能。
- 没有把头部估算称为精确骨骼读取；没有把开火、结算称为击杀或胜利。
- 导航依赖匹配地图资源，不是任意地图自由探索。
- 旧安装包不会随着 README 变更自动获得新功能；具体收录范围以对应 Release 为准。
- 仓库已有六页图片保留为历史界面示例，不作为本次 UI 或实机验收证据。
