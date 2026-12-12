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
  <a href="docs/user-guide.md">使用指南</a> ·
  <a href="README_EN.md">English</a>
</p>

![Windows 10 / 11](https://img.shields.io/badge/Windows-10%20%2F%2011-0284C7?style=flat-square&labelColor=0F172A)
![Python 3.13](https://img.shields.io/badge/Python-3.13-0891B2?style=flat-square&labelColor=0F172A)
![PySide6 / Qt](https://img.shields.io/badge/UI-PySide6%20%2F%20Qt-0D9488?style=flat-square&labelColor=0F172A)
![Offline OCR](https://img.shields.io/badge/OCR-Offline%20RapidOCR-55D6BE?style=flat-square&labelColor=0F172A)

</div>

## 01 · 生死狙击专属科技与实现原理

围绕受支持的生死狙击客户端构建非侵入式后台感知、本地 3D 导航、闭环锁敌与协议任务体系，并与通用工作流共用一套执行内核。

<table>
<tr>
<td width="52%" valign="middle">
  <img src="docs/flows/background-capabilities.svg" width="100%" alt="生死狙击后台黑科技：只读感知、3D NavMesh 寻路、锁敌与任务联动 Archify 流程图">
</td>
<td width="48%" valign="top">
  <p><strong>核心架构链路 · 感知 → 规划 → 执行 → 反馈</strong></p>
  <p>通过本机只读插件接入已登录对局，采集角色、怪物、队友与结算圈状态；结合地图路网与 Recast 3D 导航网格规划路线，驱动自动寻路、队友跟随、骨骼/包围盒锁敌与专用协议任务，并全程受统一暂停、急停与日志约束。</p>
</td>
</tr>
</table>

<table>
<tr>
<td width="33.3%" valign="top">
  <h4>🧠 只读内存感知（SSJJReader）</h4>
  跨进程只读解析 Unity / Mono 运行时状态，剥离校验和与证书段验签并做跨帧一致性复核；实时读取坐标、朝向、队友、怪物与结算，<strong>不写内存、不注入代码</strong>。
</td>
<td width="33.3%" valign="top">
  <h4>🧭 3D NavMesh 寻路与跟随</h4>
  基于地图 SCE106 碰撞几何离线烘焙 <strong>Recast / Detour（WASM）</strong> 网格并本地算路；支持贴墙转角碰撞绕行、跨层走落/跳落验证与队友动态重规划。
</td>
<td width="33.3%" valign="top">
  <h4>🎯 骨骼 / 包围盒锁敌闭环</h4>
  小怪与 BOSS 解析姿态包围盒中心；竞技头部解析 <code>Bip01_Head</code> 碰撞盒与骨骼父级变换链，直读游戏灵敏度与 FOV，经标准相对鼠标输入完成闭环纠正。
</td>
</tr>
<tr>
<td width="33.3%" valign="top">
  <h4>📍 空间距离实走录制</h4>
  约 50ms 采样实走轨迹拐点，跳跃、切枪与交互按<strong>通路空间距离</strong>触发（免疫移速波动），支持定点操作与偏离/反向移动异常保护。
</td>
<td width="33.3%" valign="top">
  <h4>🖥️ 私有桌面与纯后台隔离</h4>
  Unity 战斗端运行于独立 <strong>Windows 私有桌面</strong>，不抢占主桌面键鼠；大厅插件经离屏抓图与后台消息完成清弹窗、收聊天与进冒险，不切前台。
</td>
<td width="33.3%" valign="top">
  <h4>⚡ 协议直连零点击任务</h4>
  复用大厅连接直发业务协议并校验真实回执，覆盖次元裂隙、角斗场/冒险扫荡（自动推算当前层，单层约 2 秒）、乱斗托管、派遣及仓库周常。
</td>
</tr>
</table>

<details>
<summary><strong>展开机制图解</strong> · 怪物信息自动接战 &amp; 自动寻路规划边界</summary>
<table>
<tr>
<td width="50%" valign="top">
  <a href="docs/readme-features/monster-information.svg"><img src="docs/readme-features/monster-information.svg" width="100%" alt="怪物信息读取与自动接战机制图"></a>
  <p><strong>怪物信息与自动接战：</strong>专用读取插件提供怪物标识、普通怪/Boss 分类、脚部与身体中心（非 OCR 猜测），驱动脚部/身体/估算头部瞄准与长按/点射/连射；红门与 Boss 步骤按击破证据与同局结算推进。</p>
</td>
<td width="50%" valign="top">
  <a href="docs/readme-features/automatic-navigation.svg"><img src="docs/readme-features/automatic-navigation.svg" width="100%" alt="自动寻路与队友跟随机制图"></a>
  <p><strong>自动寻路与队友跟随：</strong>基于实时坐标与地图路网 / NavMesh 使用 Dijkstra / A* 规划路线，边走边校验到站与状态并支持急停释放；选择队友时随新坐标动态重规划（区别于实走路线录制回放）。</p>
</td>
</tr>
</table>
</details>

> [!NOTE]
> **专属能力条件与边界：** 游戏专用能力面向受支持的生死狙击客户端，需已登录对局、本机读取插件及对应地图资源（源码仓库不包含读取插件实现与全量地图资产）。流程图与机制图仅说明功能原理，不代表实机通关证明；安装包内置范围以公开 Release 说明为准。

## 02 · 录制、动作脚本与工作流引擎

<table>
<tr>
<td width="52%" valign="middle">
  <img src="docs/flows/modular-scripting.svg" width="100%" alt="自定义模块化脚本制作：录制与动作/Python、识图OCR、模块复用、工作流及执行反馈的 Archify 流程图">
</td>
<td width="48%" valign="top">
  <p><strong>通用自动化链路 · 录制 → 识别 → 模块 → 工作流</strong></p>
  <p>从键鼠与相对转向录制起步，在动作表或 Python 脚本中叠加模板识图与离线 OCR 分支，将常用判断封装为可复用模块，再由工作流编排循环次数、全局守卫与异常恢复。</p>
</td>
</tr>
</table>

<table>
<tr>
<td width="50%" valign="top">
  <h4>⌨️ 录制与脚本编辑</h4>
  记录键盘、鼠标与游戏相对转向并适配多屏 DPI；组合点击、按键、输入、延时、跳转及 <code>main(ctx)</code> Python 逻辑与节点脚本。
</td>
<td width="50%" valign="top">
  <h4>👁️ 识图与离线 OCR</h4>
  按模板图像、文字或数字判定画面状态并执行分支；全部识别在本地通过 RapidOCR 离线完成，无需连接云端服务。
</td>
</tr>
<tr>
<td width="50%" valign="top">
  <h4>🧩 模块复用与工作流</h4>
  将识别条件与响应动作沉淀为模块跨脚本复用；在工作流中编排执行顺序、循环次数、等待与全局检测。
</td>
<td width="50%" valign="top">
  <h4>🔌 插件扩展与统一控制</h4>
  支持单文件 <code>.py</code> 与 <code>plugin.json</code> 目录插件；统一暂停、急停、运行日志与故障诊断。
</td>
</tr>
</table>

## 快速开始

- **安装包：** 旧发布仓已下线，暂不提供安装包下载。
- **已有源码：** 安装依赖后双击根目录 `run.bat` 启动；日常操作四步走：**选择目标窗口 → 录制动作 → 运行脚本 → 编排工作流**。

> [!TIP]
> **全局快捷键：** `F8` 开始/结束录制（运行中暂停/继续） · `F9` 回放脚本 · `F10` 运行工作流 · `F12` 随时急停。最小化到托盘可继续执行，关闭窗口退出软件。

## 界面预览

> 以下为六大页面历史示例截图（示例数据），点击任意预览图查看原图。

<table>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/workflows.png?raw=true"><img src="docs/screenshots/pages/workflows.png" width="100%" alt="工作流"></a><sub><b>工作流</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/scripts.png?raw=true"><img src="docs/screenshots/pages/scripts.png" width="100%" alt="脚本编辑"></a><sub><b>脚本编辑</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/modules.png?raw=true"><img src="docs/screenshots/pages/modules.png" width="100%" alt="模块管理"></a><sub><b>模块管理</b></sub></td>
</tr>
<tr>
  <td width="33%" align="center"><a href="docs/screenshots/pages/plugins.png?raw=true"><img src="docs/screenshots/pages/plugins.png" width="100%" alt="插件"></a><sub><b>插件</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/logs.png?raw=true"><img src="docs/screenshots/pages/logs.png" width="100%" alt="运行日志"></a><sub><b>运行日志</b></sub></td>
  <td width="33%" align="center"><a href="docs/screenshots/pages/settings.png?raw=true"><img src="docs/screenshots/pages/settings.png" width="100%" alt="设置"></a><sub><b>设置</b></sub></td>
</tr>
</table>

## 按需深入

| 你想了解 | 文档 |
| --- | --- |
| 编辑动作、设置识别、复用模块、编排工作流 | [使用指南](docs/user-guide.md) |
| 配置开发环境、运行测试、了解构建入口 | [开发指南](docs/development.md) |
| 查找源码与数据位置 / 源码首页 | [项目目录](docs/project-layout.md) · [源码自定义指南](README.md) |

<details>
<summary><strong>首次从源码运行</strong> · Windows / Python 3.13</summary>

```powershell
python -m pip install -r requirements.txt
C:\Python313\python.exe -m pip install --target .deps --no-deps -r requirements-qt.txt
C:\Python313\python.exe -m pip install --target .deps --no-deps -r requirements-ocr.txt
.\run.bat
```

`run.bat` 会加载 `.deps` 与 `src`。脚本、工作流、设置和日志保存在项目根目录；OCR 首次使用时加载本地模型。

</details>

<p align="center">
  <sub>MacroFlow Studio · <a href="README_EN.md">English</a></sub>
</p>
