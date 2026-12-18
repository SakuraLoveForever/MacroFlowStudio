<p align="center">
  <a href="docs/assets/readme/navmesh-3d.png"><img src="docs/assets/readme/studio.png" width="100%" alt="MacroFlow Studio · 龙岭迷窟 3 的三维导航网格和 A* 路线"></a>
</p>

<p align="center"><strong>生死狙击自动化与 Windows 脚本工作台</strong></p>
<p align="center">
  <a href="#快速开始"><strong>快速开始</strong></a> · <a href="#交互架构">交互架构</a> · <a href="docs/user-guide.md">使用指南</a> · <a href="README_EN.md">English</a>
</p>

**跑图与战斗**　[三维寻路](#自动寻路) · [算法实测](#算法对照) · [锁敌与校正](#自动锁敌) · [战斗结算](#战斗与结算)

**大厅与资源**　[原生通信](#大厅通信) · [裂隙派遣](#裂隙派遣) · [资源管理](#资源管理) · [后台恢复](#后台与恢复)

**桌面与开发**　[视觉识别](#计算机视觉) · [脚本编排](#桌面自动化) · [技术栈](#技术栈) · [界面预览](#界面预览)

## 交互架构

点图进入 Archify。按 `/` 搜索节点，按 `R` 追踪路径，按 `M` 打开全图。带「来源」的节点可以直接打开 GitHub 上对应的代码行。

<p align="center">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html"><img width="49%" alt="Archify · 桌面架构 / DESKTOP" src="docs/assets/readme/atlas/architecture.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/lobby.html"><img width="49%" alt="Archify · 大厅通信 / LOBBY" src="docs/assets/readme/atlas/lobby.svg"></a><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/"><img width="49%" alt="Archify · 对局感知 / PERCEPTION" src="docs/assets/readme/atlas/index.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/battle.html"><img width="49%" alt="Archify · 战斗与结算 / BATTLE" src="docs/assets/readme/atlas/battle.svg"></a><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html"><img width="49%" alt="Archify · 裂隙派遣 / DISPATCH" src="docs/assets/readme/atlas/dispatch.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/resources.html"><img width="49%" alt="Archify · 资源管理 / INVENTORY" src="docs/assets/readme/atlas/resources.svg"></a><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html"><img width="49%" alt="Archify · 后台恢复 / RECOVERY" src="docs/assets/readme/atlas/recovery.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/modular-scripting.html"><img width="49%" alt="Archify · 脚本编排 / WORKFLOWS" src="docs/assets/readme/atlas/modular-scripting.svg"></a>
</p>

<details>
<summary><strong>从一个具体问题开始</strong> · 直接定位到架构图中的判断节点</summary>

- [工作流从哪一行开始执行？](https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html#focus=run_orchestration) 选择「工作流编排」查看 `run_workflow`。
- [为什么界面还显示上一次的任务进度？](https://sakuraloveforever.github.io/MacroFlowStudio/lobby.html#focus=view) 对照本地快照与本轮同步结果。
- [为什么打完一局，周任务没加一？](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=progress) 先看自然结算，再核对服务端刷新后的计数。
- [为什么有空位却没有派出枪灵？](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=team) 检查队伍人数、枪灵占用和任务条件。
- [为什么开箱前需要刷新库存？](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html#focus=version) 检查选择物品后库存版本是否变化。
- [为什么窗口关了，仍显示清理中？](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html#focus=retry) 检查任务是否还持有进程或桌面资源。

</details>

## 大厅通信

一次周任务查询从确认账号和区服开始。程序在已登录的客户端上建立会话，收到本期任务数据后更新本地快照，界面再显示进度。三个常用入口的行为不同。

| 入口 | 会做什么 | 何时算完成 |
| --- | --- | --- |
| [单次同步](https://sakuraloveforever.github.io/MacroFlowStudio/lobby.html#focus=session) | 查询本期任务，不进房、不领奖 | 本轮同步成功，快照与当前账号一致 |
| [持续同步与领奖](docs/features/weekly-participation.md) | 反复检查进度，领取达标奖励，默认不进房 | 收到领取结果，刷新后确认领取状态 |
| [普通房参战](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=prepare) | 按支持的模式选择任务、匹配并跟踪本局 | 参战、结算、计数和领奖分别确认 |

[通信接口索引](docs/game-communication/README.md)列出项目内的 Python 服务入口和判断依据。部分大厅业务通过 Frida 在客户端内调用原生接口，部分入口依赖窗口消息或识图。对局数据读取、后台输入和原生通信各有独立的运行条件。

## 自动寻路

**封面路线**　[龙岭迷窟 3 的三维视图](docs/assets/readme/navmesh-3d.png)按高度给 2,189 个可通行多边形着色。沿青线可以追踪 A* 返回的 75 个路点，包括俯视时被上层遮挡的路段。

![摸金地图 109000 全图与门洞局部放大，青线为寻路结果，橙线为实际走位](docs/assets/readme/mojin-route.png)

**摸金 · 同一组起终点，两条路线。** 左图是游戏小地图，右图放大了门洞。青线由寻路器根据本局回放的起终点重新计算，共 17 个点。橙线来自玩家坐标记录。穿过门洞后，玩家向下绕了一段，再回到目标附近。回放只记录了走位，无法据此判断当时由谁控制角色。

执行时，程序会根据实时坐标检查角色是否到达路点、是否偏离路线。下图将三维路线投影到游戏小地图上。

![通讯室和龙岭迷窟 3 的原始小地图、实际寻路结果与沿途高度曲线](docs/assets/readme/rift-routes.png)

**从青色圆点出发，到白色菱形结束。** 下方曲线按累计路程绘制高度 Z，两图的纵轴独立缩放。

| 地图 | 规划点 | 沿途高度 Z | 从图上能看到什么 |
| --- | ---: | ---: | --- |
| 通讯室 · 126002 | 99 | 105.0–193.3 | 从右侧房间出发，沿上方走廊向左，途中有四次短距离起伏。 |
| 龙岭迷窟 3 · 121107 | 75 | 325.0–830.0 | 从左下圆形区域出发，先下行，再绕过中央区域，接近终点时回升。 |

三张底图均来自游戏导出的小地图。两张裂隙图采用[关卡样例](src/macroflow/execution/ssjj_rift_maps.json)的起终点，三条青线均由[项目寻路器](tools/ssjj_navmesh/query.mjs)离线生成，通过[地图坐标投影](src/macroflow/execution/ssjj_rift_maps.py)叠加。可下载[原图校验值、查询参数和全部 191 个三维路点](docs/assets/readme/routes.json)。这些结果验证了本地算路，实际撤离仍要看本局结算。

### 三种移动方式

| 场景 | 程序如何执行 |
| --- | --- |
| [指定终点](docs/ssjj-rift-navigation.md) | 从当前位置算路。在次元裂隙中，程序等本局发布撤离点，再根据开放的目标规划。 |
| [动态跟随队友](src/macroflow/execution/ssjj_teammate_follow.py) | 选择队友后持续更新目标位置。队友转移时，程序根据新位置调整路线。 |
| [实走路线录制](docs/ssjj-navigation.md) | 记录拐角、高差和操作位置。回放按已走路程触发跳跃、交互和切枪，保留按住时长。到达定点后可等待落地、对齐视角再操作。 |

## 算法对照

**Recast** 把碰撞几何烘焙成导航网格。A* 通过 Detour 查询起点到终点的多边形通道。**Dijkstra** 在可通行多边形的邻接图上，用最小堆按累计距离扩展节点。两条分支都调用 `findStraightPath` 提取转角，再根据地形补充三维路点。

| 地图 | 路点数 | 三维折线长度 | A* 中位耗时 | Dijkstra 中位耗时 |
| --- | ---: | ---: | ---: | ---: |
| 摸金 | 17 | 5,684 | 0.27 ms | 0.31 ms |
| 通讯室 | 99 | 13,084 | 0.56 ms | 0.64 ms |
| 龙岭迷窟 3 | 75 | 16,535 | 0.89 ms | 0.81 ms |

这三组起终点下，两种算法的输出坐标逐点一致。长度为相邻路点的三维欧氏距离之和，单位沿用游戏坐标。测试使用 i7-12700H、Node.js 24.19.0 和常驻查询进程，每图每算法预热 10 次后交替测量 40 次。计时从发出请求到收到完整结果，包含进程通信，不含启动和烘焙。不同地图上的耗时排序会变化。

[查看查询逻辑](tools/ssjj_navmesh/query.mjs) · [查看邻接图与最小堆](tools/ssjj_navmesh/walking-graph.mjs)

## 自动锁敌

以冒险清怪为例，脚本需要分别判断瞄准谁、准星是否跟上、何时可以继续跑图。

1. **选择目标。** 从对局数据中区分小怪与 Boss，按动作配置筛选距离和目标类型，选择脚部、身体中心或估算头部等瞄准点。
2. **跟踪与校正。** 根据相机朝向和目标位置计算转向量。转向后重新读取视角，核对目标身份和剩余角度误差，按配置执行长按、点射或连射。
3. **判断何时离开。** 可在接战后插入「等待小怪消失」。例如设为 5 秒，期间刷出新怪就重新计时。读取失败或数据过期时，脚本继续等待。Boss 需单独判断。

[锁敌执行逻辑](src/macroflow/execution/ssjj_aim.py) · [小怪计数规则](docs/ssjj-mob-wait.md) · [目标信息图解](docs/readme-features/monster-information.svg) · [寻路与跟随图解](docs/readme-features/automatic-navigation.svg)

**角度解算**　目标相对相机的位移为 (Δx, Δy, Δz)。水平角由 `atan2(Δy, Δx)` 求得，俯仰角由 `atan2(Δz, hypot(Δx, Δy))` 求得。[转向逻辑](src/macroflow/execution/motion_geometry.py)把角度差归到 [−180°, 180°)，因此从 179° 转到 −179° 只需转动 2°。

## 战斗与结算

[查看周成就完整流程](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html)　·　[定位参战确认](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=init)　·　[定位自然结算](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=report)

**匹配进房 → 开局回执 → 战斗端初始化 → 自然结算 → 返厅离房 → 刷新计数 → 领取奖励**

例如一局很快结束，客户端可能正常返回大厅，任务值却没有变化。程序会检查是否进入本轮房间、当前角色是否完成有效战斗，再读取任务值。同一模式的一场和三场任务分别核对。

| 场景 | 自动化处理 | 复核重点 |
| --- | --- | --- |
| [冒险与次元裂隙](docs/ssjj-rift-navigation.md) | 查询次数，筛选房间，按开放的撤离点算路 | 走到目标后仍需等待服务器结算 |
| [摸金连续匹配](src/macroflow/execution/mojin_loop.py) | 接续对局、按路线移动、处理掉线和返厅 | 已返厅但缺少结算时保留「未确认」 |
| [冒险扫荡](src/macroflow/services/unified_adventure_sweep.py)与[普通竞技场](src/macroflow/services/normal_arena.py) | 查询可用次数并调度扫荡 | 分开记录查询失败、次数耗尽和成功回执 |

## 裂隙派遣

[查看派遣循环](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html)　·　[次数预算](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=quota)　·　[配队算法](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=team)　·　[完成时间](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=clock)

程序按任务编号从高到低检查，跳过未解锁、尚未通关或已有队伍执行的任务。计算可派遣次数后，再从空闲枪灵中找出满足条件的组合。

**示例 · 为什么钥匙够用 48 次，却只派遣 32 次？**

![派遣次数示例，行动点将本次派遣限制为 32 次](docs/assets/readme/atlas/budget.svg)

示例中，任务单批上限为 100，剩余挑战 60 次，钥匙够用 48 次，银币够用 80 次，行动点够用 32 次。取最小值后，本批可派 **32 次**。图中使用示例预算，与实际账号库存无关。

<details>
<summary><strong>展开算法</strong> · 次数上限、最小可行队伍与到期调度</summary>

1. **资源约束**　对支持的银币任务，先取 100 和任务单批上限中的较小值。若有关卡次数限制，再比较剩余次数。对每项非零消耗，按 `库存 ÷ 单次消耗` 向下取整。带钥匙任务还要比较钥匙可支持的次数，无钥匙任务仅在可派满 100 次时执行。
2. **组合搜索**　先剔除已占用的枪灵，按模板去重。检查等级、指定枪灵、阵营或属性条件后，按队伍人数从少到多枚举组合，找到第一组满足所有条件的成员。
3. **回执复核**　派遣提交的是库存实例，任务列表按模板标识成员。程序映射两种标识，确认服务端记录，再按开始时间、任务时长、次数和加速倍率计算预计完成时间。
4. **到期调度**　优先处理已到期任务，领取后刷新队伍。有空位时重新评估可派遣任务。

[配队与时间计算源码](src/macroflow/execution/rift_dispatch.py) · [派遣说明](docs/rift-dispatch.md)

</details>

## 资源管理

[查看三条独立业务流程](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html)　·　[库存版本检查](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html#focus=version)　·　[家园到期判断](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html#focus=due)

| 业务 | 可以自动处理 | 结果核对 |
| --- | --- | --- |
| [大厅奖励](src/macroflow/services/rewards.py) | 签到、补签卡、神器精华和选定奖励 | 每项回执及重新查询后的状态 |
| [仓库](src/macroflow/services/warehouse.py) | 读取库存、筛选可开物品、按版本核对选择 | 开箱前后的数量与新产物 |
| [角色外观](src/macroflow/services/role_outfit.py) | 预览、应用和重新检查 | 实际装备是否符合选择 |
| [家园](src/macroflow/services/homeland.py) | 配方生产、收取产物、宝箱任务 | 配方到期时间与领取结果 |
| [永久之地](src/macroflow/services/forever_land.py) | 按优先级选择采集点，按需重新选择 | 点位可用性与冷却状态 |
| [工坊](src/macroflow/services/workshop.py) | 核心升级与超能强化 | 核对材料消耗和升级后的状态 |

[核心升级计划](src/macroflow/execution/core_upgrade.py)优先选低等级的可用碎片，按冒险等级和当前经验上限筛选核心，计算本次所需材料。升级后按回执更新核心状态，再计算下一次用量。

## 后台与恢复

[查看隔离与恢复架构](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html)　·　[检查停滞条件](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html#focus=stalled)　·　[查看待清理状态](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html#focus=retry)

- **启动**　支持的战斗流程可在 Windows 私有桌面运行。分别核对客户端进程、角色区服、大厅就绪状态和战斗进程归属。
- **运行**　遇到加载停滞时，按所处阶段和等待时长判断。允许恢复的工作流可从第一步重启，账号变化或业务结果未知时先重新核对。
- **退出**　暂停或停止时释放受控输入。返厅后重新同步任务，退出时另查进程及桌面资源。清理未完成时保留状态，方便通过日志追踪。

> [!NOTE]
> 对局感知需要受支持的客户端与本机读取插件，寻路还需要匹配的地图资源。源码仓库未附读取插件实现或完整地图包。实走路线回放要求游戏保持前台。交互图说明源码中的执行逻辑，各模式的实机完成情况需分别验证。

## 计算机视觉

**视觉识别**　[OpenCV 模板匹配](src/macroflow/core/image_match.py)使用 `TM_CCOEFF_NORMED`，比较模板与候选区域去均值后的归一化相关系数。文字和数字交给 RapidOCR 与 ONNX Runtime 在本机识别。

## 桌面自动化

例如，录制一段窗口操作后，可以让脚本先等按钮出现，再读取指定区域的数字。满足条件时执行下一步，遇到弹窗时调用共享处理模块，最后在日志中核对执行到哪一步。

| 能力 | 用法 |
| --- | --- |
| 键鼠录制 | 记录按键、鼠标轨迹和相对转向，在动作表中修改顺序、位置与等待时间。 |
| 识图与离线文字识别 | 按模板相似度匹配图像，用 RapidOCR 读取局部文字或数字。可先用静态截图检查匹配结果。 |
| 脚本与插件 | 用 `build_script()` 定义动作表，或在 `main(ctx)` 中编写 Python 逻辑。支持单文件插件与 `plugin.json`。 |
| 工作流与恢复 | 多个脚本共享识别条件和处理动作，按次数编排执行，用全局检测处理异常，暂停或急停时释放输入。 |

## 技术栈

| 领域 | 算法与实现 |
| --- | --- |
| 三维导航 | Recast 烘焙 · Detour 查询 · A* · Dijkstra · 最小堆 |
| 空间与运动 | 三维欧氏距离 · 坐标投影 · 角度归一化 · 按路程触发动作 |
| 计算机视觉 | OpenCV 归一化相关系数 · RapidOCR · ONNX Runtime |
| 调度 | 状态机 · 任务优先级 · 约束筛选与组合枚举 |
| 状态同步 | 账号一致性 · 库存版本校验 · 回执与快照复核 |
| Windows 集成 | Win32 API · Raw Input · 私有桌面 |
| 桌面工作台 | Python · PySide6 · Qt 信号与槽 |

[返回交互架构](#交互架构)

## 快速开始

当前提供源码，旧发布仓已下线。Windows x64 环境使用 Python 3.13，安装依赖后从项目根目录启动。

```powershell
git clone https://github.com/SakuraLoveForever/MacroFlowStudio.git
cd MacroFlowStudio
$Python = 'C:\Python313\python.exe'
& $Python -m pip install --target .deps -r requirements.txt
& $Python -m pip install --target .deps --no-deps -r requirements-qt.txt
& $Python -m pip install --target .deps --no-deps -r requirements-ocr.txt
.\run.bat
```

- [run.bat](run.bat) 自动加载 `.deps` 与 `src`（Windows x64 / Python 3.13），改码后重启即生效。以下命令用于校验脚本和运行工作流，请将示例路径替换为自己的文件。

```powershell
.\run.bat script validate .\my-script.py
.\run.bat workflow run .\workflows\我的工作流.json --headless
```

> [!TIP]
> **全局快捷键：** `F8` 开始/结束录制（运行中暂停/继续） · `F9` 运行脚本 · `F10` 运行工作流 · `F12` 随时急停并释放所有输入。

---

## 界面预览

> 以下为六大工作台页面历史示例截图（示例数据），点击任意缩略图查看原图。

<table>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/workflows.png"><img src="docs/screenshots/pages/workflows.png" width="100%" alt="工作流"></a><sub><b>工作流</b> · 编排、次数与全局检测</sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/scripts.png"><img src="docs/screenshots/pages/scripts.png" width="100%" alt="脚本编辑"></a><sub><b>脚本编辑</b> · 动作表与 Python 源码</sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/modules.png"><img src="docs/screenshots/pages/modules.png" width="100%" alt="模块管理"></a><sub><b>模块管理</b> · 识图/OCR 条件复用</sub></td>
</tr>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/plugins.png"><img src="docs/screenshots/pages/plugins.png" width="100%" alt="插件"></a><sub><b>插件</b> · 本地与内置任务卡片</sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/logs.png"><img src="docs/screenshots/pages/logs.png" width="100%" alt="运行日志"></a><sub><b>运行日志</b> · 执行轨迹与诊断</sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/settings.png"><img src="docs/screenshots/pages/settings.png" width="100%" alt="设置"></a><sub><b>设置</b> · 窗口绑定、路径与热键</sub></td>
</tr>
</table>

---

## 源码地图与自定义

| 所属层 | 核心源码入口 | 职责与修改边界 |
| --- | --- | --- |
| 生死狙击与导航 | [ssjj_navigation.py](src/macroflow/execution/ssjj_navigation.py) · [ssjj_rift_navigation.py](src/macroflow/execution/ssjj_rift_navigation.py) · [normal_arena_sweep.py](src/macroflow/execution/normal_arena_sweep.py) · [execution/](src/macroflow/execution) | 只读感知、3D NavMesh 寻路、锁敌、私有桌面与协议扫荡 |
| 脚本与动作内核 | [ScriptContext](src/macroflow/execution/python_script.py) · [动作目录](src/macroflow/services/actions.py) · [player/](src/macroflow/execution/player) | 保持动作往返解析与暂停/急停按键释放 |
| 识图与离线 OCR | [image_match.py](src/macroflow/core/image_match.py) · [ocr.py](src/macroflow/core/ocr.py) | 校验截图坐标系与缩放，区分引擎异常与未匹配 |
| 模块与工作流 | [modules.py](src/macroflow/core/modules.py) · [workflow.py](src/macroflow/services/workflow.py) · [guards.py](src/macroflow/services/guards.py) | 维护稳定 ID、执行进度与初始定义隔离 |
| 输入、时序与坐标 | [input/](src/macroflow/input) · [timeline.py](src/macroflow/execution/timeline.py) · [display_dpi.py](src/macroflow/core/display_dpi.py) | 隔离全局热键、录制与回放事件，兼顾多 DPI |
| Qt 工作台 UI | [ui/qt/](src/macroflow/ui/qt) · [设计系统](design-system/macro/MASTER.md) | 遵循先蓝图确认再改 UI 规则与语义主题色 |
| 插件、存储与 CLI | [external_plugins.py](src/macroflow/core/external_plugins.py) · [storage.py](src/macroflow/core/storage.py) · [cli.py](src/macroflow/cli.py) | 保留引用与原子写入，CLI 复用桌面执行服务 |

> **需要逐模块改码细节、数据位置与对应测试清单？** 请查阅 **[12 模块源码自定义深度指南 →](docs/source-customization.md)**

<details>
<summary><strong>开发验证命令与构建发行入口</strong>（维护命令参考，非当前运行声明）</summary>

```powershell
$Python = 'C:\Python313\python.exe'
& $Python -m pip install --target .tmp/dev-deps -r requirements-dev.txt
& $Python tools/dev_check.py quick
& $Python tools/dev_check.py related tests.test_python_scripts tests.test_cli_script
& $Python tools/dev_check.py full --timeout 180
```

- **构建与发行脚本**（日常源码开发仅用 `run.bat`）：[build.ps1](build.ps1) / [MacroFlowStudio.spec](MacroFlowStudio.spec)（含 [release_protection.py](tools/release_protection.py)）、[verify_build.py](verify_build.py)、[pack.ps1](pack.ps1)、[build-installer.ps1](build-installer.ps1)、[release.ps1](release.ps1)。

</details>

## 深入文档

| 主题 | 文档链接 |
| --- | --- |
| 生死狙击技术专题 | [次元裂隙与 3D NavMesh](docs/ssjj-rift-navigation.md) · [实走路线录制](docs/ssjj-navigation.md) · [裂隙派遣](docs/rift-dispatch.md) · [后台插件](docs/background-game-plugins.md) |
| 日常操作与源码指南 | [使用指南](docs/user-guide.md) · [12 模块源码自定义指南](docs/source-customization.md) · [代码执行指南](docs/code-execution.md) |
| 开发、目录与历史 | [开发指南](docs/development.md) · [项目目录](docs/project-layout.md) |

<p align="center">
  <sub>MacroFlow Studio · Windows x64 · Python 3.13</sub>
</p>
