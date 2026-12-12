<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/hero-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/hero-light.svg">
  <img src="docs/assets/readme/hero-dark.svg" width="100%" alt="MacroFlow Studio — SSJJ Tech Suite & Windows Automation Engine">
</picture>

**两大核心引擎驱动：生死狙击（SSJJ）只读感知与后台科技矩阵 × 键鼠录制与离线视觉工作流。**

<p>
  <a href="#01--生死狙击专属科技与实现原理">01 生死狙击科技</a> ·
  <a href="#02--录制动作脚本与工作流引擎">02 录制与工作流</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#界面预览">界面预览</a> ·
  <a href="#源码地图与自定义">源码地图</a> ·
  <a href="README_EN.md">English</a>
</p>

![Windows 10 / 11](https://img.shields.io/badge/Windows-10%20%2F%2011-0284C7?style=flat-square&labelColor=0F172A)
![Python 3.13](https://img.shields.io/badge/Python-3.13-0891B2?style=flat-square&labelColor=0F172A)
![PySide6 / Qt](https://img.shields.io/badge/UI-PySide6%20%2F%20Qt-0D9488?style=flat-square&labelColor=0F172A)
![Offline OCR](https://img.shields.io/badge/OCR-Offline%20RapidOCR-55D6BE?style=flat-square&labelColor=0F172A)

</div>

> [!IMPORTANT]
> **源码仓库：** 本仓库维护应用源码和文档。旧发布仓已下线，暂不提供安装包下载。

---

## 01 · 生死狙击专属科技与实现原理

围绕受支持的生死狙击客户端构建非侵入式后台感知、本地 3D 导航、闭环锁敌与协议任务体系，并与通用工作流共用一套执行内核。

<table>
<tr>
<td width="52%" valign="middle">
  <img src="docs/flows/background-capabilities.svg" width="100%" alt="生死狙击后台黑科技：只读感知、3D NavMesh 寻路、锁敌与任务联动 Archify 流程图">
</td>
<td width="48%" valign="top">
  <p><strong>核心架构链路 · 感知 → 规划 → 执行 → 反馈</strong></p>
  <p>通过本机只读插件接入已登录对局，采集角色、怪物、队友与结算圈状态；结合地图路网与 Recast 3D 导航网格规划路线，驱动自动寻路、队友跟随、骨骼/包围盒锁敌与专用协议任务，并全程受统一暂停、急停与日志诊断约束。</p>
</td>
</tr>
</table>

<table>
<tr>
<td width="33.3%" valign="top">
  <h4>🧠 只读内存感知（SSJJReader）</h4>
  跨进程只读解析 Unity / Mono 运行时状态，剥离 PE 校验和与证书段验签并做跨帧对象一致性复核；实时提取坐标、朝向、队友、怪物清单与对局结算，<strong>不写内存、不注入代码</strong>。
</td>
<td width="33.3%" valign="top">
  <h4>🧭 3D NavMesh 寻路与跟随</h4>
  基于地图 SCE106 碰撞几何离线烘焙 <strong>Recast / Detour（WASM）</strong> 导航网格，结合 <strong>Dijkstra / A*</strong> 本地算路；支持贴墙转角碰撞修正、跨层走落/跳落验证与队友移动动态重规划。
</td>
<td width="33.3%" valign="top">
  <h4>🎯 骨骼 / 包围盒锁敌闭环</h4>
  小怪与 BOSS 解析 <code>CareerInfo</code> 姿态包围盒中心；竞技头部解析 <code>HitBoxList</code>（<code>Bip01_Head</code>）与 <code>BonetTransform</code> 父级变换链，直读游戏灵敏度与 FOV，经标准相对鼠标输入完成毫秒级闭环纠正。
</td>
</tr>
<tr>
<td width="33.3%" valign="top">
  <h4>📍 空间距离实走录制</h4>
  约 50ms 采样实走轨迹拐点，跳跃、切枪与交互按<strong>通路空间距离</strong>触发（免疫移速波动）；支持定点操作与落地对齐，内置偏离与反向移动异常保护。
</td>
<td width="33.3%" valign="top">
  <h4>🖥️ 私有桌面与纯后台隔离</h4>
  Unity 战斗端运行于独立 <strong>Windows 私有桌面</strong>，不抢占主桌面键鼠；大厅插件锁定 <code>ApolloRuntimeContentWindow</code>，通过离屏抓图与后台消息完成清弹窗、收聊天与进冒险。
</td>
<td width="33.3%" valign="top">
  <h4>⚡ 协议直连零点击任务</h4>
  复用大厅原生网络连接直发业务协议并校验服务端真实回执，覆盖次元裂隙、普通角斗场/冒险扫荡（<code>raidRpgBattleField</code> 自动推算当前层，单层约 2 秒）、乱斗托管、派遣及仓库周常。
</td>
</tr>
</table>

<details>
<summary><strong>展开机制图解</strong> · 怪物信息自动接战 &amp; 自动寻路规划边界</summary>
<table>
<tr>
<td width="50%" valign="top">
  <a href="docs/readme-features/monster-information.svg"><img src="docs/readme-features/monster-information.svg" width="100%" alt="怪物信息读取与自动接战机制图"></a>
  <p><strong>怪物信息与自动接战：</strong>专用读取插件提供怪物标识、普通怪/Boss 分类、脚部与身体中心（非 OCR 猜测），驱动距离筛选、脚部/身体/估算头部瞄准及长按/点射/连射；红门与 Boss 步骤按击破证据与同局结算推进。</p>
</td>
<td width="50%" valign="top">
  <a href="docs/readme-features/automatic-navigation.svg"><img src="docs/readme-features/automatic-navigation.svg" width="100%" alt="自动寻路与队友跟随机制图"></a>
  <p><strong>自动寻路与队友跟随：</strong>基于实时坐标与地图路网 / NavMesh 规划路线，边移动边核验到站与偏离并在急停/异常时释放输入；跟随队友时随新坐标动态重规划，区别于实走路线录制回放。</p>
</td>
</tr>
</table>
</details>

> [!NOTE]
> **专属能力前提与边界：** 游戏科技功能面向受支持的生死狙击客户端，需已登录对局、另行配置的本机读取插件及对应地图资产（源码仓库不含读取插件实现与全量地图资源）。流程图与机制图用于说明工程原理，不代表实机通关证明。

---

## 02 · 录制、动作脚本与工作流引擎

面向任意 Windows 桌面应用的通用自动化工作台：从零配置键鼠录制到可视化动作编排、离线视觉分支与插件扩展，全链路统一调度。

<table>
<tr>
<td width="52%" valign="middle">
  <img src="docs/flows/modular-scripting.svg" width="100%" alt="自定义模块化脚本制作：录制与动作/Python、识图OCR、模块复用、工作流及执行反馈的 Archify 流程图">
</td>
<td width="48%" valign="top">
  <p><strong>通用自动化链路 · 录制 → 识别 → 模块 → 工作流</strong></p>
  <p>通过键鼠与相对转向录制捕获操作序列，在动作表或 Python 脚本中插入图像模板与离线 OCR 判断，将高频逻辑沉淀为可复用模块，最终由工作流统一编排次数、全局守卫与故障诊断。</p>
</td>
</tr>
</table>

<table>
<tr>
<td width="50%" valign="top">
  <h4>⌨️ 键鼠与相对转向录制</h4>
  精确采集键盘按键、鼠标轨迹与游戏相对转向，内置多屏 DPI 坐标适配；全局热键、录制采集与回放注入事件严格隔离，杜绝串录与死循环。
</td>
<td width="50%" valign="top">
  <h4>📜 动作表 &amp; Python 双模脚本</h4>
  声明式动作表 (<code>build_script()</code>)、普通 Python (<code>main(ctx)</code>) 与节点路线脚本共用同一执行内核与 CLI，保证暂停、急停时已按下键鼠安全释放。
</td>
</tr>
<tr>
<td width="50%" valign="top">
  <h4>👁️ 模板识图与离线 RapidOCR</h4>
  支持模板图相似度匹配与区域文字/数字离线 OCR 识别，完全本地运行、零云端依赖；提供静态图片匹配诊断工具，无需反复操作真实目标。
</td>
<td width="50%" valign="top">
  <h4>🧩 模块复用、工作流与插件</h4>
  将识别条件与处理动作保存为带稳定 ID 的模块跨脚本复用；工作流控制循环次数、全局检测与恢复，支持单文件 <code>.py</code> 与 <code>plugin.json</code> 插件扩展。
</td>
</tr>
</table>

---

## 快速开始

```powershell
git clone https://github.com/SakuraLoveForever/MacroFlowStudio.git
cd MacroFlowStudio
$Python = 'C:\Python313\python.exe'
& $Python -m pip install --target .deps -r requirements.txt
& $Python -m pip install --target .deps --no-deps -r requirements-qt.txt
& $Python -m pip install --target .deps --no-deps -r requirements-ocr.txt
.\run.bat
```

- **[run.bat](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/run.bat)** 自动加载 `.deps` 与 `src`（Windows x64 / Python 3.13），改码后重启即生效；支持通过 CLI 直接校验或无头运行脚本与工作流：

```powershell
.\run.bat script validate .\scripts\python\hello.py
.\run.bat workflow run .\workflows\我的工作流.py --headless --trace
```

> [!TIP]
> **全局快捷键：** `F8` 开始/结束录制（运行中暂停/继续） · `F9` 运行脚本 · `F10` 运行工作流 · `F12` 随时急停并释放所有输入。

---

## 界面预览

> 以下为六大工作台页面历史示例截图（示例数据），点击任意缩略图查看原图。

<table>
<tr>
  <td width="33%" align="center"><a href="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/workflows.png"><img src="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/workflows.png?raw=true" width="100%" alt="工作流"></a><sub><b>工作流</b> · 编排、次数与全局检测</sub></td>
  <td width="33%" align="center"><a href="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/scripts.png"><img src="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/scripts.png?raw=true" width="100%" alt="脚本编辑"></a><sub><b>脚本编辑</b> · 动作表与 Python 源码</sub></td>
  <td width="33%" align="center"><a href="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/modules.png"><img src="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/modules.png?raw=true" width="100%" alt="模块管理"></a><sub><b>模块管理</b> · 识图/OCR 条件复用</sub></td>
</tr>
<tr>
  <td width="33%" align="center"><a href="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/plugins.png"><img src="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/plugins.png?raw=true" width="100%" alt="插件"></a><sub><b>插件</b> · 本地与内置任务卡片</sub></td>
  <td width="33%" align="center"><a href="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/logs.png"><img src="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/logs.png?raw=true" width="100%" alt="运行日志"></a><sub><b>运行日志</b> · 执行轨迹与诊断</sub></td>
  <td width="33%" align="center"><a href="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/settings.png"><img src="https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/screenshots/pages/settings.png?raw=true" width="100%" alt="设置"></a><sub><b>设置</b> · 窗口绑定、路径与热键</sub></td>
</tr>
</table>

---

## 源码地图与自定义

| 所属层 | 核心源码入口（`main`） | 职责与修改边界 |
| --- | --- | --- |
| 生死狙击科技与导航 | [ssjj_navigation.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/ssjj_navigation.py) · [ssjj_rift_navigation.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/ssjj_rift_navigation.py) · [normal_arena_sweep.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/normal_arena_sweep.py) · [execution/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/execution) | 只读感知、3D NavMesh 寻路、锁敌、私有桌面与协议扫荡 |
| 脚本与动作内核 | [ScriptContext](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/python_script.py) · [动作目录](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/actions.py) · [player/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/execution/player) | 保持动作往返解析与暂停/急停按键释放 |
| 识图与离线 OCR | [image_match.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/image_match.py) · [ocr.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/ocr.py) | 校验截图坐标系与缩放，区分引擎异常与未匹配 |
| 模块与工作流 | [modules.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/modules.py) · [workflow.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/workflow.py) · [guards.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/guards.py) | 维护稳定 ID、执行进度与初始定义隔离 |
| 输入、时序与坐标 | [input/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/input) · [timeline.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/timeline.py) · [display_dpi.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/display_dpi.py) | 隔离全局热键、录制与回放事件，兼顾多 DPI |
| Qt 工作台 UI | [ui/qt/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/ui/qt) · [设计系统](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/design-system/macro/MASTER.md) | 遵循先蓝图确认再改 UI 规则与语义主题色 |
| 插件、存储与 CLI | [external_plugins.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/external_plugins.py) · [storage.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/storage.py) · [cli.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/cli.py) | 保留引用与原子写入，CLI 复用桌面执行服务 |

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

- **构建与发行脚本**（日常源码开发仅用 `run.bat`）：[build.ps1](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/build.ps1) / [MacroFlowStudio.spec](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/MacroFlowStudio.spec)（含 [release_protection.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/tools/release_protection.py)）、[verify_build.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/verify_build.py)、[pack.ps1](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/pack.ps1)、[build-installer.ps1](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/build-installer.ps1)、[release.ps1](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/release.ps1)。

</details>

## 深入文档

| 主题 | 文档链接 |
| --- | --- |
| 生死狙击技术专题 | [次元裂隙与 3D NavMesh](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/ssjj-rift-navigation.md) · [实走路线录制](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/ssjj-navigation.md) · [裂隙派遣](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/rift-dispatch.md) · [后台插件](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/background-game-plugins.md) |
| 日常操作与源码指南 | [使用指南](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/user-guide.md) · [12 模块源码自定义指南](docs/source-customization.md) · [代码执行指南](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/code-execution.md) |
| 开发、目录与历史 | [开发指南](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/development.md) · [项目目录](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/project-layout.md) |

<p align="center">
  <sub>MacroFlow Studio · Private Development Repository</sub>
</p>
