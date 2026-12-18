<p align="center">
  <a href="docs/assets/readme/navmesh-3d.png"><img src="docs/assets/readme/studio.png" width="100%" alt="MacroFlow Studio · Dragon Cavern 3 navigation mesh and A* route"></a>
</p>

<p align="center"><strong>SSJJ navigation and target tracking · Windows recording, computer vision and workflows</strong></p>
<p align="center">
  <a href="#quick-start"><strong>Quick start</strong></a> · <a href="#algorithms">Benchmarks</a> · <a href="docs/user-guide.en.md">User guide</a> · <a href="README_CN.md">简体中文</a>
</p>

## Architecture

Select a diagram to explore it in Archify. To find the workflow entry point, open **Desktop**, select 运行编排层 and follow 工作流编排 to the `run_workflow` definition on GitHub.

<table>
<tr>
<td width="33%" align="center" valign="top">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html"><strong>Desktop ↗</strong></a><br>
  <sub>Qt and playback</sub><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/architecture.html"><img width="100%" src="docs/architecture/macroflow-studio-architecture.visual-check.2048x1320.dark.png" alt="Archify · Desktop"></a>
</td>
<td width="33%" align="center" valign="top">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/"><strong>Battle ↗</strong></a><br>
  <sub>Targets and routes</sub><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/"><img width="100%" src="docs/flows/background-capabilities.png" alt="Archify · Battle"></a>
</td>
<td width="33%" align="center" valign="top">
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/modular-scripting.html"><strong>Workflows ↗</strong></a><br>
  <sub>Recording and guards</sub><br>
  <a href="https://sakuraloveforever.github.io/MacroFlowStudio/modular-scripting.html"><img width="100%" src="docs/flows/modular-scripting.png" alt="Archify · Workflows"></a>
</td>
</tr>
</table>

**SSJJ**　[Navigation](#navigation) · [Target tracking](#target-tracking) · [Background tasks](#background-tasks)

**Windows**　[Automation](#windows-automation) · [Interface](#interface-previews) · [CLI](docs/code-execution.md)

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

## Background tasks

| Task | Execution and result checks |
| --- | --- |
| Adventure and Rift | Check quotas, select a room and confirm entry. Supported battles run on a private Windows desktop. Entry, settlement and return are separate stages. |
| [Mojin](src/macroflow/execution/mojin_loop.py) | Match, navigate and handle reconnects. A return without a settlement remains unconfirmed. |
| Adventure and arena sweeps | Check quotas and responses. Missing data and exhausted quotas have distinct states. |
| [Weekly achievements](docs/features/weekly-participation.md) | Sync progress or claim eligible rewards. Progress changes and claim receipts are separate checks. |
| Home, dispatch and workshop | Check task responses and refreshed state for collection, dispatch and upgrades. |

> Supported clients, a local reader and matching map resources are required for the relevant features. This repository omits the reader implementation and full map collection. Some [lobby operations](docs/game-communication/README.md) use Frida injection. Others use window messages or image matching. Recorded runs require foreground focus.

## Windows automation

Record keys, mouse movement and relative turns. Edit the action list with `build_script()` or write Python in `main(ctx)`. Match image templates, read regions with offline RapidOCR and reuse popup handlers across workflows. Global checks handle interruptions. Pause and emergency stop release held inputs.

[OpenCV template matching](src/macroflow/core/image_match.py) uses `TM_CCOEFF_NORMED` to compare normalized, mean-centered patches. RapidOCR and ONNX Runtime recognize text locally.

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
