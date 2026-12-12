<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/hero-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/hero-light.svg">
  <img src="docs/assets/readme/hero-dark.svg" width="100%" alt="MacroFlow Studio — SSJJ Tech Suite & Windows Automation Engine">
</picture>

**Two core engines: SSJJ read-only perception &amp; background tech × Windows recording, offline vision &amp; modular workflows.**

<p>
  <a href="#01--ssjj-tech-suite--engineering-principles">01 SSJJ Tech Suite</a> ·
  <a href="#02--recording-action-scripts--workflows">02 Recording &amp; Workflows</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#interface-previews">Previews</a> ·
  <a href="docs/user-guide.en.md">User Guide</a> ·
  <a href="README_CN.md">简体中文</a>
</p>

![Windows 10 / 11](https://img.shields.io/badge/Windows-10%20%2F%2011-0284C7?style=flat-square&labelColor=0F172A)
![Python 3.13](https://img.shields.io/badge/Python-3.13-0891B2?style=flat-square&labelColor=0F172A)
![PySide6 / Qt](https://img.shields.io/badge/UI-PySide6%20%2F%20Qt-0D9488?style=flat-square&labelColor=0F172A)
![Offline OCR](https://img.shields.io/badge/OCR-Offline%20RapidOCR-55D6BE?style=flat-square&labelColor=0F172A)

</div>

## 01 · SSJJ Tech Suite &amp; Engineering Principles

Non-intrusive background perception, local 3D navigation, closed-loop aiming, and protocol automation built for supported 生死狙击 (SSJJ) clients, sharing the same execution runtime as general workflows.

<table>
<tr>
<td width="52%" valign="middle">
  <img src="docs/flows/background-capabilities.svg" width="100%" alt="Archify flow: local plugin, state reading, target selection and map planning, navigation/following/combat and task integration">
</td>
<td width="48%" valign="top">
  <p><strong>Core Architecture · Sense → Plan → Execute → Verify</strong></p>
  <p>A local read-only reader plugin captures player, enemy, teammate, and extraction states in live matches. Combined with route graphs and Recast 3D navigation meshes, it drives auto-navigation, teammate following, skeletal/bounds aiming, and protocol tasks under unified pause, stop, and diagnostic controls.</p>
</td>
</tr>
</table>

<table>
<tr>
<td width="33.3%" valign="top">
  <h4>🧠 Read-Only Memory Sensing (SSJJReader)</h4>
  Cross-process read-only parsing of Unity / Mono runtime state with checksum-stripped PE verification and multi-frame consistency checks; extracts coordinates, yaw/pitch, teammates, enemies, and match outcomes <strong>without memory writes or injection</strong>.
</td>
<td width="33.3%" valign="top">
  <h4>🧭 3D NavMesh &amp; Teammate Following</h4>
  Offline-baked <strong>Recast / Detour (WASM)</strong> meshes from SCE106 collision geometry paired with local <strong>Dijkstra / A*</strong> planning; handles corner collision detours, multi-tier drop physics checks, and dynamic teammate replanning.
</td>
<td width="33.3%" valign="top">
  <h4>🎯 Skeletal &amp; Bounds Aim Loop</h4>
  PvE targets use <code>CareerInfo</code> scaled body bounds; competitive mode resolves <code>HitBoxList</code> (<code>Bip01_Head</code>) through <code>BonetTransform</code> parent chains, reads live sensitivity/FOV, and applies closed-loop relative mouse corrections.
</td>
</tr>
<tr>
<td width="33.3%" valign="top">
  <h4>📍 Spatial-Distance Route Recording</h4>
  Samples walking waypoints (~50 ms) and triggers jumps, swaps, and interactions by <strong>path distance</strong> (immune to speed buffs); includes stationary actions, landing alignment, and off-path/reverse-motion guards.
</td>
<td width="33.3%" valign="top">
  <h4>🖥️ Private Desktop &amp; Background Isolation</h4>
  Runs Unity combat clients on an isolated <strong>Windows private desktop</strong> without stealing foreground focus; lobby plugins target <code>ApolloRuntimeContentWindow</code> via offscreen capture and window messages.
</td>
<td width="33.3%" valign="top">
  <h4>⚡ Zero-Click Protocol Automation</h4>
  Reuses native lobby connections with server receipt validation for Dimensional Rift, Arena/Adventure sweeps (<code>raidRpgBattleField</code> floor inference, ~2s/floor), Brawl hosting, Rift dispatch, Homeland, and Warehouse.
</td>
</tr>
</table>

<details>
<summary><strong>Expand mechanism diagrams</strong> · Monster engagement &amp; automatic navigation</summary>
<table>
<tr>
<td width="50%" valign="top">
  <a href="docs/readme-features/monster-information.svg"><img src="docs/readme-features/monster-information.svg" width="100%" alt="Monster information reading and automatic engagement diagram"></a>
  <p><strong>Monster info &amp; engagement:</strong> A local reader plugin supplies enemy IDs, normal/Boss categories, feet positions, and body centers (not OCR on labels) to compute distance and drive feet/body/inferred-head aiming with hold, tap, or burst fire; door and Boss steps track break evidence and settlement.</p>
</td>
<td width="50%" valign="top">
  <a href="docs/readme-features/automatic-navigation.svg"><img src="docs/readme-features/automatic-navigation.svg" width="100%" alt="Automatic navigation and teammate following diagram"></a>
  <p><strong>Navigation &amp; teammate following:</strong> Plans routes via Dijkstra / A* over map route graphs or NavMesh using live coordinates, checks arrival/state continuously, releases input on pause/stop, and dynamically replans when following a moving teammate (distinct from recorded walking paths).</p>
</td>
</tr>
</table>
</details>

> [!NOTE]
> **Requirements &amp; boundaries:** SSJJ-specific features target supported 生死狙击 clients and require a logged-in battle, a separately configured local reader plugin, and matching map assets (neither the reader nor all map assets are bundled in source). Diagrams illustrate architecture rather than live completion evidence; check Release notes for installer contents.

## 02 · Recording, Action Scripts &amp; Workflows

<table>
<tr>
<td width="52%" valign="middle">
  <img src="docs/flows/modular-scripting.svg" width="100%" alt="Archify flow: recorded input and actions/Python, image/OCR conditions, reusable modules, workflows and execution feedback">
</td>
<td width="48%" valign="top">
  <p><strong>General Automation Pipeline · Record → Vision → Module → Workflow</strong></p>
  <p>Capture keyboard, mouse, and relative camera actions, combine them with template matching and offline OCR branches in action tables or Python scripts, package repeatable steps into modules, and orchestrate workflows with global guards.</p>
</td>
</tr>
</table>

<table>
<tr>
<td width="50%" valign="top">
  <h4>⌨️ Recording &amp; Dual-Mode Scripting</h4>
  Capture keyboard, mouse, and relative camera movement with multi-monitor DPI scaling; combine clicks, delays, and jumps with <code>main(ctx)</code> Python logic and node scripts under one unified executor.
</td>
<td width="50%" valign="top">
  <h4>👁️ Image Matching &amp; Offline OCR</h4>
  Branch execution based on template matching, recognized text, or numbers via local RapidOCR — zero cloud OCR dependency required.
</td>
</tr>
<tr>
<td width="50%" valign="top">
  <h4>🧩 Reusable Modules &amp; Workflows</h4>
  Package recognition conditions and response actions into stable-ID modules across scripts, then sequence workflows with repeat counts, waits, and global guards.
</td>
<td width="50%" valign="top">
  <h4>🔌 Plugins &amp; Unified Controls</h4>
  Extend via single-file <code>.py</code> or <code>plugin.json</code> directory plugins; unified pause, emergency stop, live run logs, and CLI diagnostics.
</td>
</tr>
</table>

## Quick start

- **Installer:** The former release repository is offline. No installer download is currently available.
- **Running from source:** After installing dependencies, double-click `run.bat` in the project root. Core workflow: **Select target window → Record actions → Run script → Build workflow**.

> [!TIP]
> **Global hotkeys:** `F8` start / stop recording (or pause / resume playback) · `F9` run script · `F10` run workflow · `F12` emergency stop anytime. Hiding to the tray keeps tasks running; closing the window exits.

## Interface previews

> Historical page screenshots with demo data across all six Studio views. Click any preview to open the full-resolution image.

<table>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/workflows.png?raw=true"><img src="docs/screenshots/pages/workflows.png" width="100%" alt="Workflows"></a><sub><b>Workflows</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/scripts.png?raw=true"><img src="docs/screenshots/pages/scripts.png" width="100%" alt="Script editor"></a><sub><b>Script editor</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/modules.png?raw=true"><img src="docs/screenshots/pages/modules.png" width="100%" alt="Module manager"></a><sub><b>Module manager</b></sub></td>
</tr>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/plugins.png?raw=true"><img src="docs/screenshots/pages/plugins.png" width="100%" alt="Plugins"></a><sub><b>Plugins</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/logs.png?raw=true"><img src="docs/screenshots/pages/logs.png" width="100%" alt="Run logs"></a><sub><b>Run logs</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/settings.png?raw=true"><img src="docs/screenshots/pages/settings.png" width="100%" alt="Settings"></a><sub><b>Settings</b></sub></td>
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
