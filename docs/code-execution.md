# 从代码使用 MacroFlow

日常脚本可以直接写成 `.py`，入口是 `main(ctx)`。用 `ctx.action("动作类型", 参数=值)` 调用编辑器动作，用 `ctx.run_module` 和 `ctx.run_script` 组合已保存的模块和脚本。工作流支持 Python 和 JSON。

下列命令中的 `my-script.py` 指你编写的脚本，可将本节的 `main(ctx)` 示例保存为该文件。

```powershell
.\run.bat action list
.\run.bat script validate .\my-script.py
.\run.bat script run .\my-script.py
.\run.bat script run .\recorded.py --rows 2:5 --trace --no-globals
.\run.bat action run '{\"type\":\"delay\",\"ms\":500}'
.\run.bat mojin position
.\run.bat workflow run .\workflows\我的工作流.json --headless
.\run.bat plugin list
.\run.bat bundle export script .\my-script.py .\my-script.zip
.\run.bat window list
.\run.bat record start .\recorded.py --seconds 30
```

`script run` 接受 Python 和 JSON。要添加自定义逻辑，可以在自己的 `.py` 里写函数并直接运行。需要复用现有动作时，从 `action list` 获取动作的 `type` 和默认字段。涉及键鼠的动作依旧由播放器处理，按各动作要求绑定窗口或保持目标在前台。

```python
def main(ctx):
    for attempt in range(3):
        ctx.log(f"第 {attempt + 1} 轮")
        ctx.wait(ms=250)
```

脚本运行退出码为 `0` 完成、`1` 执行失败或忙、`2` 参数或文件无效、`124` 超时、`130` 手动停止。`--headless` 关闭工作流的执行小窗。纯计算、日志和等待脚本可以用 `--no-window-binding` 跳过保存的目标窗口设置。

命令行工作流默认启用工作流全局模块与脚本全局检测。`--no-workflow-globals` 只关闭工作流级检测，`--no-script-globals` 只关闭脚本级检测，`--no-globals` 同时关闭两项。工作流中的「重新执行工作流」动作会使用本次检测选项，从指定步骤继续或恢复初始次数后重跑，并输出重启原因。`--headless` 适用于后台执行，检测与重启仍由同一播放器运行。

摸金脚本可从 [mojin_actions.py](../scripts/python/mojin_actions.py) 开始。站到目标位置后，用 `mojin position` 读出坐标，再改文件开头的 `PLATFORM`。开火时长由 `AIM_SECONDS` 控制。需要同局复活后从第一条重跑时，加 `--restart-on-respawn`。

## 自动跑图与途中接战

受支持地图的坐标导航、编号路线、`ctx.follow_route` 录制坐标路线、整关挑战和裂隙导航共用完整转向与即时索敌。现有脚本自动继承；新脚本直接调用导航，无需另外启动自瞄循环。

```python
def main(ctx):
    # 换成当前地图编号和目标坐标；A*、Dijkstra 都支持途中接战。
    ctx.navigate(100, 200, 30, map_id=47, algorithm="dijkstra",
                 attack_on_route=True, attack_at_goal=False)
```

`attack_on_route` 默认 `True`，设为 `False` 关闭途中接战；`attack_at_goal` 默认 `True`，设为 `False` 到点结束。两个开关独立。`ctx.navigate_mojin` 使用相同设置并固定地图 109000。声明式脚本沿用 `navigate`、`navigate_to`、`寻路到` 和 `ssjj_route`，其中 `navigate_to` 默认到点结束。

探测到的有效怪物帧会直接进入攻击：一次发送当前剩余的完整双轴转向，确认角度后首次开火。暂停、菜单、停止和对局变化沿原入口释放或恢复；战斗结束后接续未完成路点。课程开门、跳跃和跨层动作继续按原顺序执行，保护动作期间保持其输入。裂隙仍以服务器胜负与既有撤离条件为准。地图导航资源缺失会保留原有错误提示。

## 用 Python 写工作流

```python
from macroflow.workflow_code import action, script, workflow

def build_workflow():
    return workflow(
        script("prepare.py", step_id="prepare"),
        action("delay", ms=100, step_id="wait"),
        name="调试",
    )
```

把上面的工作流保存为 `my-workflow.py`，并将它引用的 `prepare.py` 放在同一目录。`plugin("插件 ID")` 可添加已支持的工作流插件步骤。Studio 和命令行都可直接运行 Python 工作流，也可按需编译成 JSON。

```powershell
.\run.bat workflow run .\my-workflow.py --headless --trace --no-globals
.\run.bat workflow compile .\my-workflow.py .\my-workflow.json
```

`--trace` 输出动作行号、类型和耗时。`--rows 2:5` 只运行动作表脚本的第 2 到 5 行，`--no-globals` 跳过全局检测。Python 工作流每次手动运行从源码读取初始次数。Studio 自动重跑复用已生成的步骤，按现有恢复规则处理次数。工作流代码以本机权限执行，只运行自己编写或信任的文件。

## 离线诊断

Studio、Runner 和命令行共用播放器。执行失败时，运行日志显示故障编号，故障文件保存最近的工作流行、动作和已有的源码位置。自动重试的工作流也会保存触发重试的故障，同一轮的相同故障只保存一次。已接入的独立后台服务使用同一目录。日常奖励的故障文件还可交给 `workflow replay-daily-reward` 复现已收到的回执。

```powershell
.\run.bat diagnose latest
.\run.bat diagnose inspect RUN_ID
.\run.bat diagnose ocr .\frame.png --expected 目标文字
.\run.bat diagnose navigation .\logs\last_battle_replay.json --target 60 0 0
.\run.bat diagnose aim .\aim-frames.json
```

OCR 读取保存的图片，使用实际运行时的识别引擎和匹配规则。`--region LEFT TOP WIDTH HEIGHT` 选原图区域，输出的识别框仍使用原图坐标。识图、取色和行条件判断沿用 `script detect-image`、`script detect-color` 和 `action diagnose`。

导航读取战斗回放中的位置和朝向，用同一套转向和到达公式检查指定坐标。采样断点保留在结果中。瞄准回放需要本地帧文件，`frames` 中每帧包含 `camera`、`angles`、`candidates`，候选包含 `identity`、`boss`、`feet` 和可选的 `center`。结果报告所选目标和角度误差。

`diagnose latest` 和 `diagnose inspect` 读取保存的故障。OCR、导航、瞄准命令直接计算本地输入，并可用 `--save-logs` 保存步骤日志。任意脚本的外部行为需要由相应组件提供回放输入。

## 终端工作流自动恢复

```powershell
.\run.bat workflow run .\my-workflow.json --headless --recover --save-logs
```

`--recover` 启用与 Studio 共用的心跳和屏幕检查。发生故障时先等原任务释放资源，再从第 1 步按剩余次数继续，次数已耗尽的步骤会跳过。看门狗重启进程时沿用快照，保留原来的运行时限。用 `--save-logs` 可在重启后查看新的会话。连续恢复没有进展时保留快照供检查。F12、Ctrl+C 和超时会取消恢复。

终端工作流默认静默。需要在工作流最终失败时收到一条飞书通知，可以加 `--notify-feishu`。看门狗接管后会沿用这次运行的选择。

## 用截图调试列表识别

```powershell
.\run.bat action diagnose .\recorded.json --row 4 --image .\screen.png
```

`--row` 从 1 开始，指向脚本里的「列表行条件点击」动作。命令读取指定截图，返回每个列表行左右条件的识别区域、文字和命中状态。结果可以用 `ConvertFrom-Json` 读取。

## 录制与绑定窗口

`window list` 返回当前可见窗口的 `hwnd`、标题、类名和进程路径。用 `window bind <HWND>` 保存目标，`window unbind` 清除绑定。录制可用 `--window <HWND>` 只为本次选择坐标参照窗口。录制监听全局键鼠，期间只操作想录入脚本的内容。

`record start` 到时或按 F8 保存为可直接运行的单文件 `.py`，也接受 `.json` 输出路径。F12 或 Ctrl+C 取消。已有文件和空录制均不会被覆盖或写出。

## 从代码管理模块和插件配置

```powershell
.\run.bat module list
.\run.bat module show my-module
.\run.bat module put my-module .\module.json
.\run.bat module probe my-module
.\run.bat module probe my-module --image .\screen.png
.\run.bat module references my-module
.\run.bat module references my-module .\scripts\my-script.json
.\run.bat module images --status unused
.\run.bat config plugin
.\run.bat config plugin lobby_popup_cleanup .\cleanup.json
```

`module show` 输出可直接编辑的模块 JSON。`module put` 校验后仅保存指定 ID。`module probe` 只运行模块的识别条件，输出 `matched` 和 `detail`。命中返回 `0`，未命中返回 `1`，输入无效返回 `2`。Python 脚本可用 `ctx.run_module("my-module")` 执行动作模块。

加 `--image` 可用本地截图测试图片、文字和数字识别。识别区域以截图左上角为 `(0, 0)`，模板使用原始像素尺寸。进程识别使用实时进程列表。图片无法读取、区域完全超出截图或识别引擎报错时，命令在标准错误输出原因并返回 `2`。

```python
from macroflow.core.storage import load_module_objects
from macroflow.services.module_probe import recognize_module_once

module = load_module_objects()["my-module"]
matched, detail = recognize_module_once(module, image_path="screen.png")
```

`module references KEY [SCRIPT ...]` 接受模块 ID 或唯一名称，默认扫描 Studio 配置的脚本目录。每条结果包含绝对路径 `path`、编辑器里从 1 开始的行号 `row` 和动作 ID `action_id`。范围是脚本的顶层模块动作行。显式传入的脚本路径可相对于工作区，文件无效时返回 `2`。

`module images` 默认查看模块管理器配置的图片目录。用 `--directory DIR` 指定目录，用 `--status all|adopted|unused` 筛选。结果包含图片路径 `path`、采用状态 `status` 和关联识别模块 ID 列表 `module_keys`。这两个命令只读本地文件，Python 也可以从 `macroflow.services.module_library` 调用 `find_module_references()` 和 `image_inventory()`。

`config plugin` 列出工作流插件和可写字段。指定插件 ID 查询配置，加 JSON 文件更新配置。冒险自动进房与次元裂隙使用各自的配置。

## 从代码管理应用设置

`config get` 输出支持的设置和当前值，指定键只读取一项。`config set` 读取一个 JSON 值，保存后输出生效的值。关闭 Studio 后修改，下次启动时会读取新设置。

```powershell
.\run.bat config get
.\run.bat config get repeat
'3' | Set-Content -Encoding utf8 .\value.json
.\run.bat config set repeat .\value.json
```

| 设置 | JSON 值 |
| --- | --- |
| `repeat` | 1 到 999999 的整数 |
| `sound_enabled`、`mini_window_enabled`、`execution_mini_enabled`、`execution_mini_edge_hide` | 布尔值 |
| `activate_target_enabled`、`park_cursor_after_click`、`partial_script_globals`、`partial_workflow_globals`、`focus_mode_enabled`、`switch_english_input_enabled` | 布尔值 |
| `close_action`、`execution_mini_corner`、`record_mode` | 分别使用 `"exit"` / `"tray"`、`"bottom_left"` / `"bottom_right"`、`"auto"` / `"absolute"` / `"relative"` |
| `ui_font_scale` | 90、95、100、105 或 110 |
| `game_setup_note` | 字符串或 `null` |
| `level_pack_scripts_dir`、`switch_scripts_dir`、`direction_scripts_dir`、`level_scripts_dir` | 绝对路径或相对于工作区的目录字符串 |
| `hotkey_scripts` | 例如 `[{"key":"F2","script":"scripts/daily.py"}]`。用 `config set` 可直接绑定有 `main(ctx)` 的 Python 入口，也支持已有的 JSON 脚本。保存绑定时只校验源码，每次触发时读取最新文件。可选 `enabled`，默认 `true`。用 `[]` 清空绑定。 |
| `resolution_styles` | 例如 `[{"name":"调试","width":1280,"height":720,"scale_percent":100}]`。可选 `refresh_rate`，默认 `0`。用 `[]` 恢复内置样式。 |
| `log_display_limit`、`log_cleanup_days`、`log_auto_scroll` | 分别使用 100 / 500 / 1000、1 / 3 / 7、布尔值 |

设置脚本目录时会创建目录。Studio 和 `library list` 都会查找自定义脚本目录。

Python 可以直接调用同一个设置服务。直接调用服务时，请让各进程依次写入。终端命令使用工作区命令锁。

```python
from macroflow.services.app_preferences import get_preference, set_preference

set_preference("repeat", 3)
print(get_preference("repeat"))
```

## 定时插件

把下面的内容存成 `interval.json`，将 `my-module` 改成已有的图片或文字识别模块 ID。示例每 5 秒检查一次，命中时执行一条等待动作。

```json
{
  "id": "debug",
  "name": "定时调试",
  "interval_ms": 5000,
  "recheck_ms": 5000,
  "condition": {"module_key": "my-module"},
  "actions": [{"type": "delay", "ms": 100}]
}
```

```powershell
.\run.bat interval put .\interval.json
.\run.bat interval list
.\run.bat interval run debug --timeout 30 --save-logs
```

`interval put` 按 ID 保存整条配置，省略 ID 时生成新 ID。用 `interval delete debug` 删除。运行时读取一次配置，退出保留启用状态。省略 ID 会运行全部已启用且配置完整的定时插件。用 F12 或 Ctrl+C 停止，正在进行的识别会先返回。识别期间短按 F12 可能被漏过。运行时避免同时在 Studio 执行会使用同一目标窗口的任务。

## 查找脚本与查看日志

```powershell
.\run.bat library list --kind workflow
.\run.bat library preview script .\my-script.py
.\run.bat script run .\my-script.py --no-window-binding --no-globals --save-logs
.\run.bat logs list
.\run.bat logs tail --stream trace --lines 20
```

`library preview` 输出与 Runner 相同的行摘要。Python 脚本预览为一条源码引用，Python 工作流可先编译成 JSON 再预览。`logs tail` 默认读取最近的事件日志，可用 `--session ID` 选择指定会话。CLI 执行日志由 `--save-logs` 启用，执行明细只记录动作类型、行号和耗时。

## 当前入口覆盖

| 功能 | 代码入口 |
| --- | --- |
| 动作编排、模板识别、OCR、键鼠和模块调用 | `main(ctx)` 或脚本 JSON |
| 列表条件离线诊断 | `action diagnose SCRIPT --row N --image SCREENSHOT` |
| 工作流编写、运行与导出 | Python `build_workflow()`、`workflow run --headless`、`workflow compile` |
| 终端工作流自动恢复 | `workflow run --headless --recover` |
| 自定义 Python 与本地脚本插件 | `run.bat script run <path.py>` |
| 脚本和工作流的读写 | `macroflow.core.storage`，供项目内代码复用 |
| 脚本和工作流目录、行预览 | `library list`、`library preview` |
| 模块库与识别测试 | `module list`、`module show`、`module put`、`module probe [--image SCREENSHOT]` |
| 模块引用与图片采用情况 | `module references`、`module images` |
| 工作流插件配置 | `config plugin` |
| Studio 应用设置与日志偏好 | `config get`、`config set`、`get_preference()`、`set_preference()` |
| 脚本插件 | 放入 `plugins/`，使用 `plugin list` 列出或 `plugin run <name>` 执行 |
| 脚本包和工作流包 | `bundle import`、`bundle export` |
| 键鼠录制与窗口绑定 | `record start`、`window list`、`window bind`、`window unbind` |
| 定时插件配置和独立运行 | `interval list`、`interval put`、`interval delete`、`interval run` |
| 日志查询与 CLI 保存 | `logs list`、`logs tail`、`--save-logs` |
| 其他常驻插件管理 | 部分已有服务函数，统一命令行入口仍待接入 |

动作与 Python 接口见 [Python 逻辑脚本](python-scripts.md)。
