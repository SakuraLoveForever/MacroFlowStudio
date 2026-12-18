<p align="center">
  <a href="docs/assets/readme/navmesh-3d.png"><img src="docs/assets/readme/studio.png" width="100%" alt="MacroFlow Studio · Dragon Cavern 3 navigation mesh and A* route"></a>
</p>

<p align="center"><strong>SSJJ automation and a Windows scripting workspace</strong></p>
<p align="center">
  <a href="#quick-start"><strong>Quick start</strong></a> · <a href="#architecture">Architecture</a> · <a href="docs/user-guide.en.md">User guide</a> · <a href="README_CN.md">简体中文</a>
</p>

**Battle**　[Navigation](#navigation) · [Benchmarks](#algorithms) · [Tracking](#target-tracking) · [Settlement](#battle-lifecycle)

**Lobby**　[Communication](#lobby-communication) · [Dispatch](#rift-dispatch) · [Resources](#resources) · [Recovery](#background-recovery)

**Windows**　[Vision](#computer-vision) · [Automation](#windows-automation) · [Stack](#technology) · [Screenshots](#interface-previews)

## Architecture

Select a card to open its Chinese Archify viewer. Press `/` to search, `R` to trace paths and `M` to see the map. Source badges open the relevant definitions on GitHub.

<p align="center">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html"><img width="49%" alt="Archify · 桌面架构 / DESKTOP" src="docs/assets/readme/atlas/architecture.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/lobby.html"><img width="49%" alt="Archify · 大厅通信 / LOBBY" src="docs/assets/readme/atlas/lobby.svg"></a><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/"><img width="49%" alt="Archify · 对局感知 / PERCEPTION" src="docs/assets/readme/atlas/index.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/battle.html"><img width="49%" alt="Archify · 战斗与结算 / BATTLE" src="docs/assets/readme/atlas/battle.svg"></a><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html"><img width="49%" alt="Archify · 裂隙派遣 / DISPATCH" src="docs/assets/readme/atlas/dispatch.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/resources.html"><img width="49%" alt="Archify · 资源管理 / INVENTORY" src="docs/assets/readme/atlas/resources.svg"></a><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html"><img width="49%" alt="Archify · 后台恢复 / RECOVERY" src="docs/assets/readme/atlas/recovery.svg"></a> <a href="https://sakuraloveforever.github.io/MacroFlowStudio/modular-scripting.html"><img width="49%" alt="Archify · 脚本编排 / WORKFLOWS" src="docs/assets/readme/atlas/modular-scripting.svg"></a>
</p>

<details>
<summary><strong>Jump to a decision inside a diagram</strong></summary>

- [Where does a workflow start?](https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html#focus=run_orchestration) Follow 工作流编排 to `run_workflow`.
- [Why is progress stale?](https://sakuraloveforever.github.io/MacroFlowStudio/lobby.html#focus=view) Check the latest successful refresh against the local snapshot.
- [Why did a completed round not count?](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=progress) Compare settlement with refreshed progress.
- [Why is a team slot empty?](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=team) Check occupancy, team size and eligibility.
- [Why refresh before opening items?](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html#focus=version) Compare the selected inventory revision with the current one.
- [Why is cleanup pending?](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html#focus=retry) Check for remaining process or desktop resources.

</details>

## Lobby communication

A weekly query checks the account and server, attaches to the signed-in session and updates the local snapshot when the response arrives.

| Entry | Action | Confirmation |
| --- | --- | --- |
| [Sync once](https://sakuraloveforever.github.io/MacroFlowStudio/lobby.html#focus=session) | Read progress without joining or claiming | Fresh data for the active account |
| [Continuous sync](docs/features/weekly-participation.md) | Claim eligible rewards without joining by default | Receipt and refreshed claim state |
| [Supported public matches](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=prepare) | Select a mode, match and track the round | Entry, settlement, progress and reward checked separately |

The [communication index](docs/game-communication/README.md) documents internal Python services. Some lobby operations depend on Frida injection. Others use window messages or image recognition. Requirements vary by flow.

## Navigation

**Cover route** · [Dragon Cavern 3 in 3D](docs/assets/readme/navmesh-3d.png) shows 2,189 walkable polygons shaded by elevation. The mint line traces all 75 A* waypoints, including segments hidden by upper floors.

![Mojin map 109000 and a close-up of the doorway](docs/assets/readme/mojin-route.png)

**Mojin · Two paths between the same endpoints.** The 17-point mint line is an offline plan calculated from the endpoints of a recorded match. The orange line traces the player's actual movement. The close-up shows a detour after the doorway. The recording does not identify who controlled the player.

Recast builds a navigation mesh from level geometry. Detour finds a traversable path. During movement the player position is checked against waypoints and the route. The map shows the XY projection of a 3D path.

![Extracted Rift minimaps with calculated routes and elevation profiles](docs/assets/readme/rift-routes.png)

Follow the mint circle to the white diamond. Each profile plots elevation against distance traveled and uses its own vertical scale.

| Map | Points | Z range | Terrain |
| --- | ---: | ---: | --- |
| Communications Room · 126002 | 99 | 105.0–193.3 | Four short rises along a route through the upper corridor. |
| Dragon Cavern 3 · 121107 | 75 | 325.0–830.0 | A descent from the circular area, then a climb near the destination. |

All three backgrounds are extracted minimaps. The two Rift routes use [catalog endpoints](src/macroflow/execution/ssjj_rift_maps.json). The [local planner](tools/ssjj_navmesh/query.mjs) generated all three routes, displayed using the [map projection](src/macroflow/execution/ssjj_rift_maps.py). [Image hashes, requests and all 191 route points](docs/assets/readme/routes.json) are available for inspection. Successful extraction still requires a match result.

### Movement modes

- **Navigate** to a coordinate or a published [Rift exit](docs/ssjj-rift-navigation.md).
- **[Follow a teammate](src/macroflow/execution/ssjj_teammate_follow.py)** and replan as their position changes.
- **[Replay a recorded run](docs/ssjj-navigation.md)** with jumps, weapon changes and interactions triggered by distance along the path. At marked stops, wait for landing and align the camera.

## Algorithms

Recast bakes level geometry into a mesh. A* uses Detour to find a polygon corridor. Dijkstra uses a min-heap and cumulative distance on the polygon adjacency graph. Both branches use `findStraightPath` to extract turns before sampling terrain.

| Map | Points | 3D length | A* median | Dijkstra median |
| --- | ---: | ---: | ---: | ---: |
| Mojin | 17 | 5,684 | 0.27 ms | 0.31 ms |
| Communications Room | 99 | 13,084 | 0.56 ms | 0.64 ms |
| Dragon Cavern 3 | 75 | 16,535 | 0.89 ms | 0.81 ms |

Both algorithms returned identical coordinates for these endpoints. Length sums the 3D distances in game units. On an i7-12700H with Node.js 24.19.0, each map and algorithm had 10 warmups and 40 timed requests in alternating order. Round trips include worker communication and exclude startup and baking. Rankings varied by map.

[Query implementation](tools/ssjj_navmesh/query.mjs) · [Graph and heap](tools/ssjj_navmesh/walking-graph.mjs)

## Target tracking

The [aim action](src/macroflow/execution/ssjj_aim.py) selects enemies by class and distance, tracks a configured aim point and rechecks target identity and angular error after turning. Firing modes include hold, tap and burst.

A separate [clearance check](docs/ssjj-mob-wait.md) can require five continuous seconds without regular enemies. New spawns reset the timer. Stale readings cannot clear the check. Bosses are counted separately.

The [steering code](src/macroflow/execution/motion_geometry.py) calculates yaw with `atan2(Δy, Δx)` and pitch with `atan2(Δz, hypot(Δx, Δy))`. Wrapping the error to [−180°, 180°) makes a turn from 179° to −179° just 2°.

## Battle lifecycle

[Explore weekly rounds](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html) · [Entry checks](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=init) · [Settlement](https://sakuraloveforever.github.io/MacroFlowStudio/battle.html#focus=report)

**Match → Start receipt → Battle initialization → Natural settlement → Lobby return → Progress refresh → Claim**

A short round can end normally without increasing progress. The client checks the current room and player, then compares refreshed values for one-round and three-round goals separately.

| Scenario | Automation | Outcome |
| --- | --- | --- |
| [Adventure and Rift](docs/ssjj-rift-navigation.md) | Check quotas, select rooms and plan to open exits | Wait for server settlement |
| [Mojin](src/macroflow/execution/mojin_loop.py) | Resume a round, navigate and handle reconnects | Keep returns without settlement unconfirmed |
| [Adventure](src/macroflow/services/unified_adventure_sweep.py) and [arena](src/macroflow/services/normal_arena.py) | Schedule sweeps | Separate query failure, exhausted quotas and confirmed results |

## Rift dispatch

[Dispatch cycle](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html) · [Budget](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=quota) · [Team selection](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=team) · [Finish time](https://sakuraloveforever.github.io/MacroFlowStudio/dispatch.html#focus=clock)

Tasks are checked in descending ID order. Locked, incomplete or busy stages are skipped. The scheduler calculates the batch size, then searches available members for a feasible team.

**Example · Why do 48 runs worth of keys yield only 32 dispatches?**

![Illustrative dispatch budget limited to 32 runs by action points](docs/assets/readme/atlas/budget.svg)

The example limits are 100 per batch, 60 remaining challenges, 48 runs from keys, 80 from silver and 32 from action points. The smallest cap wins. These numbers illustrate the calculation.

<details>
<summary><strong>Inspect the algorithm</strong> · Constraints, team search and scheduling</summary>

1. For supported silver tasks, cap the batch at 100 and the task limit. Apply any remaining challenge limit and divide each resource by its nonzero cost, rounding down. Keyless tasks require a full batch of 100.
2. Remove busy members and duplicate templates. Enumerate groups from smallest to largest until level, identity, group and element requirements are satisfied.
3. Match inventory instances against returned template IDs. Estimate completion from server start time, duration, count and speed modifiers.
4. Claim due tasks, refresh teams and evaluate available slots again.

[Selection and timing code](src/macroflow/execution/rift_dispatch.py) · [Dispatch guide](docs/rift-dispatch.md)

</details>

## Resources

[Three independent flows](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html) · [Inventory version](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html#focus=version) · [Recipe timing](https://sakuraloveforever.github.io/MacroFlowStudio/resources.html#focus=due)

| Service | Automation | Confirmation |
| --- | --- | --- |
| [Rewards](src/macroflow/services/rewards.py) | Sign-in and selected rewards | Receipt and refreshed state |
| [Inventory](src/macroflow/services/warehouse.py) | Filter eligible items and check revisions | Quantities and new items |
| [Outfits](src/macroflow/services/role_outfit.py) | Preview and apply selections | Recheck equipped items |
| [Home](src/macroflow/services/homeland.py) | Schedule recipes and chests | Due times and receipts |
| [Gathering](src/macroflow/services/forever_land.py) | Choose and reselect points by priority | Availability and cooldowns |
| [Workshop](src/macroflow/services/workshop.py) | Core upgrades and enhancements | Material changes and updated state |

The [core planner](src/macroflow/execution/core_upgrade.py) selects the lowest eligible fragment grade, checks level and experience caps and calculates material requirements before execution.

## Background recovery

[Isolation and cleanup](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html) · [Stall detection](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html#focus=stalled) · [Pending cleanup](https://sakuraloveforever.github.io/MacroFlowStudio/recovery.html#focus=retry)

- **Startup** · Supported battles use a private Windows desktop. Check client startup, account, server, lobby readiness and process ownership separately.
- **Runtime** · Evaluate delays by stage and elapsed time. Eligible workflows can restart at step one. Recheck changed accounts and uncertain outcomes.
- **Exit** · Release held inputs and refresh tasks after returning. Track pending process and desktop cleanup separately.

> [!NOTE]
> Supported clients, a reader and matching map resources are required for the relevant features. The repository omits the reader implementation and full map collection. Recorded runs require foreground focus. The diagrams document implementation. Live results must be verified per mode.

## Computer vision

[OpenCV template matching](src/macroflow/core/image_match.py) uses `TM_CCOEFF_NORMED` to compare normalized, mean-centered patches. RapidOCR and ONNX Runtime recognize text locally.

## Windows automation

Record keys, mouse movement and relative turns. Edit the action list with `build_script()` or write Python in `main(ctx)`. Match image templates, read regions with offline RapidOCR and reuse popup handlers across workflows. Global checks handle interruptions. Pause and emergency stop release held inputs.

## Technology

| Area | Implementation |
| --- | --- |
| Navigation | Recast · Detour · A* · Dijkstra · min-heap |
| Motion | 3D distances · coordinate projection · yaw and pitch · distance-based actions |
| Vision | OpenCV · RapidOCR · ONNX Runtime |
| Scheduling | State transitions · priority ordering · constrained combination search |
| Synchronization | Account checks · inventory revisions · receipt reconciliation |
| Windows | Win32 · Raw Input · private desktops |
| Desktop | Python · PySide6 · Qt signals and slots |

[Back to diagrams](#architecture)

## Quick start

- **Installer:** The former release repository is offline. No installer download is currently available.
- **Running from source:** After installing dependencies, double-click `run.bat` in the project root. Core workflow: **Select target window → Record actions → Run script → Build workflow**.

> [!TIP]
> **Global hotkeys:** `F8` start / stop recording (or pause / resume playback) · `F9` run script · `F10` run workflow · `F12` emergency stop anytime. Hiding to the tray keeps tasks running; closing the window exits.

## Interface previews

> Historical page screenshots with demo data across all six Studio views. Click any preview to open the full-resolution image.

<table>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/workflows.png"><img src="docs/screenshots/pages/workflows.png" width="100%" alt="Workflows"></a><sub><b>Workflows</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/scripts.png"><img src="docs/screenshots/pages/scripts.png" width="100%" alt="Script editor"></a><sub><b>Script editor</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/modules.png"><img src="docs/screenshots/pages/modules.png" width="100%" alt="Module manager"></a><sub><b>Module manager</b></sub></td>
</tr>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/plugins.png"><img src="docs/screenshots/pages/plugins.png" width="100%" alt="Plugins"></a><sub><b>Plugins</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/logs.png"><img src="docs/screenshots/pages/logs.png" width="100%" alt="Run logs"></a><sub><b>Run logs</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/settings.png"><img src="docs/screenshots/pages/settings.png" width="100%" alt="Settings"></a><sub><b>Settings</b></sub></td>
</tr>
</table>

## Explore as needed

| Learn about | Documentation |
| --- | --- |
| Actions, recognition, modules, and workflows | [User guide](docs/user-guide.en.md) |
| Dependencies, tests, and build entry points | [Development guide](docs/development.md) |
| Source &amp; runtime data / Source homepage | [Project layout (中文)](docs/project-layout.md) · [Source README](README.md) |

<details>
<summary><strong>First-time source setup</strong> · Windows / Python 3.13</summary>

```powershell
python -m pip install -r requirements.txt
C:\Python313\python.exe -m pip install --target .deps --no-deps -r requirements-qt.txt
C:\Python313\python.exe -m pip install --target .deps --no-deps -r requirements-ocr.txt
.\run.bat
```

`run.bat` loads `.deps` and `src`. Scripts, workflows, settings, and logs live in the project root; OCR loads local models on first use.

</details>

<p align="center">
  <sub>MacroFlow Studio · <a href="README_CN.md">简体中文</a></sub>
</p>
