<p align="center">
  <a href="docs/assets/readme/navmesh-3d.png"><img src="docs/assets/readme/studio.png" width="100%" alt="MacroFlow Studio · 龙岭迷窟 3 的三维导航网格和 A* 路线"></a>
</p>

<p align="center"><strong>生死狙击自动化与 Windows 脚本工作台</strong></p>
<p align="center">
  <a href="#快速开始"><strong>快速开始</strong></a> · <a href="#算法对照">算法实测</a> · <a href="docs/user-guide.md">使用指南</a> · <a href="README_EN.md">English</a>
</p>

## 系统架构

点击图卡进入交互版。在**桌面架构**中选择「运行编排层 → 工作流编排」，可直达 GitHub 上的 `run_workflow` 定义。

<table>
<tr>
<td width="33%" align="center" valign="top">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html"><strong>桌面架构 ↗</strong></a><br>
  <sub>窗口与回放</sub><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html"><img width="100%" src="docs/architecture/macroflow-studio-architecture.visual-check.2048x1320.dark.png" alt="Archify · 桌面架构"></a>
</td>
<td width="33%" align="center" valign="top">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/"><strong>对局任务 ↗</strong></a><br>
  <sub>选敌与寻路</sub><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/"><img width="100%" src="docs/flows/background-capabilities.png" alt="Archify · 对局任务"></a>
</td>
<td width="33%" align="center" valign="top">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/modular-scripting.html"><strong>脚本编排 ↗</strong></a><br>
  <sub>录制与识别</sub><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/modular-scripting.html"><img width="100%" src="docs/flows/modular-scripting.png" alt="Archify · 脚本工作流"></a>
</td>
</tr>
</table>

**对局**　[自动寻路](#自动寻路)　/　[自动锁敌](#自动锁敌)　/　[后台任务](#后台任务)

**桌面**　[工作流](#桌面自动化)　/　[界面预览](#界面预览)　/　[命令行](docs/code-execution.md)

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

## 后台任务

| 任务 | 自动执行的操作 | 如何判断结果 |
| --- | --- | --- |
| [冒险与次元裂隙](docs/ssjj-rift-navigation.md) | 查询关卡次数、筛选房间、确认进房，在支持的流程中用 Windows 私有桌面运行战斗端 | 进房、参战、结算和返厅分别确认。走到撤离点后仍需等待服务器结果。 |
| [摸金连续匹配](src/macroflow/execution/mojin_loop.py) | 接续当前对局或开始匹配，执行路线，处理断线和返回匹配页 | 已返厅但未取得结算时，日志单独记录「结算未确认」。 |
| [冒险与普通竞技场扫荡](docs/game-communication/README.md) | 查询可用次数，调度扫荡并处理回包 | 区分查询失败、次数耗尽和扫荡成功。 |
| [周成就与奖励](docs/features/weekly-participation.md) | 可只同步进度，也可持续同步并领取达标奖励 | 分别核对任务计数变化与领取回执。 |
| [家园、派遣与工坊](docs/game-communication/README.md) | 管理家园工作台、宝箱、裂隙派遣和工坊强化 | 按对应任务的返回结果及刷新后的状态核对。 |

> **运行条件**　对局感知依赖受支持的客户端和本机读取插件，寻路还需要对应版本的地图资源。源码仓库未附读取插件实现和完整地图包。部分大厅任务通过 Frida 注入进程调用原生接口，另一些入口使用窗口消息或识图。私有桌面只适用于支持它的战斗流程，实走路线回放需要游戏保持前台。

## 桌面自动化

例如，录制一段窗口操作后，可以让脚本先等按钮出现，再读取指定区域的数字。满足条件时执行下一步，遇到弹窗时调用共享处理模块，最后在日志中核对执行到哪一步。

| 能力 | 用法 |
| --- | --- |
| 键鼠录制 | 记录按键、鼠标轨迹和相对转向，在动作表中修改顺序、位置与等待时间。 |
| 识图与离线文字识别 | 按模板相似度匹配图像，用 RapidOCR 读取局部文字或数字。可先用静态截图检查匹配结果。 |
| 脚本与插件 | 用 `build_script()` 定义动作表，或在 `main(ctx)` 中编写 Python 逻辑。支持单文件插件与 `plugin.json`。 |
| 工作流与恢复 | 多个脚本共享识别条件和处理动作，按次数编排执行，用全局检测处理异常，暂停或急停时释放输入。 |

**视觉识别**　[OpenCV 模板匹配](src/macroflow/core/image_match.py)使用 `TM_CCOEFF_NORMED`，比较模板与候选区域去均值后的归一化相关系数。文字和数字交给 RapidOCR 与 ONNX Runtime 在本机识别。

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
